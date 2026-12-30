"""
pages.py: the budget pages (Period, Transactions, Review).

Every page reads through budget.py (the calculated numbers) or plain
SELECTs, and every change goes through store.py, so the rules live in one
place. Each change is a normal form post followed by a redirect back, so
reloading a page never submits twice. Filters live in the URL query string.

Pages
-----
  /                          the current pay period
  /period/<index>            any pay period (periods.py numbers them)
  /transactions              one period's transactions, or a search (?q=) across all
  /transaction/<id>          one transaction: category, name, date, note
  /transaction/<id>/split, /transaction/<id>/unsplit   (form posts) one charge across budget lines, and undo
  /recurring                 every recurring line (bills): due day, usual amount, last paid
  /review                    what needs a person: uncategorized merchants,
                             possible duplicates, pending charges that never posted
  /review/group, /review/duplicate/<id>, /review/pending/<id>   (form posts)
"""

from collections import defaultdict
from datetime import date, timedelta

from flask import (Blueprint, abort, current_app, flash, g, redirect, render_template, request,
                   url_for)

import clock
import bankcheck
import budget
import config
import db
import importer
import periods
import store
from auth import is_local_path
from merchants import normalize, suggest_pattern
from money import fmt, parse_cents

bp = Blueprint("pages", __name__)

SPLIT_ROWS = 4                                  # rows on the Split form (more when a split already has more)
TRANSFER, IGNORE = "transfer", "ignore"         # the two category choices that aren't subcategories


def conn():
    return current_app.get_db()


def who():
    return g.user["username"]


def back(default):
    """Where a form should return to: its ?next=, if it's a page on this site."""
    nxt = request.values.get("next", "")
    return nxt if is_local_path(nxt) else default


# ── shared lookups ───────────────────────────────────────────────────────────

def category_choices(c, include=None):
    """
    [(section, [(id, name), ...]), ...] for a category <select>: active
    subcategories in display order, plus `include` (a retired one a
    transaction already has, so the form can show it).
    """
    out = defaultdict(list)
    order = []
    for r in c.execute("SELECT s.id, s.name, s.active, x.name AS section FROM subcategories s "
                       "JOIN sections x ON x.id = s.section_id ORDER BY x.sort, s.sort, s.name"):
        if r["active"] or r["id"] == include:
            if r["section"] not in out:
                order.append(r["section"])
            out[r["section"]].append((r["id"], r["name"]))
    return [(s, out[s]) for s in order]


def review_counts(c, today=None):
    """How many things are waiting in Review (the nav badge and the Period page use this)."""
    today = today or clock.today()
    stale_before = (today - timedelta(days=config.PENDING_STALE_DAYS)).isoformat()
    q = lambda sql, *a: c.execute(sql, a).fetchone()[0]
    return {
        "uncategorized": q("SELECT COUNT(*) FROM transactions WHERE kind = 'spend' AND subcategory_id IS NULL "
                           "AND possible_duplicate_of IS NULL"),
        "duplicates": q("SELECT COUNT(*) FROM transactions WHERE possible_duplicate_of IS NOT NULL"),
        "stale": q("SELECT COUNT(*) FROM transactions WHERE status = 'pending' AND date < ? "
                   "AND (review_snoozed_until IS NULL OR review_snoozed_until <= ?)",
                   stale_before, today.isoformat()),
    }


@bp.app_context_processor
def nav_counts():
    """Puts the Review badge number on every signed-in page."""
    if g.get("user") is None:
        return {}
    counts = review_counts(conn())
    return {"review_total": sum(counts.values())}


# ── Period ───────────────────────────────────────────────────────────────────

@bp.route("/")
def index():
    return period_page(periods.period_for(clock.today()).index)


@bp.route("/period/<int(signed=True):index>")
def period(index):
    return period_page(index)


def period_page(index):
    c = conn()
    s = budget.summary(c, index)
    # ?envelopes=all lists every envelope, including the ones with no plan and
    # nothing spent this period, which are otherwise left off to keep it short.
    all_envelopes = request.args.get("envelopes") == "all"
    # Recurring envelopes (mortgage, Netflix) get their own list on the left
    # as well as a row in their section's card; funds stay with the funds.
    groups = {"income": [], "recurring": [], "envelope": []}
    quiet_envelopes = 0
    for line in s.lines:
        if line.recurring and not line.plan and not line.activity:
            continue                                      # recurring, not expected this period
        if line.state == "none" and line.plan is None:   # nothing planned, nothing happened
            if line.kind == "envelope" and not line.recurring:
                quiet_envelopes += 1
                if all_envelopes:
                    groups["envelope"].append(line)
            continue
        if line.kind == "income":
            groups["income"].append(line)
        elif line.recurring and not line.fund:
            groups["recurring"].append(line)
        else:
            groups["envelope"].append(line)
    for k in ("recurring", "envelope"):
        groups[k].sort(key=lambda l: s.order.index(l.section) if l.section in s.order else 99)
    # One card per section on the right: the section's budget (spent of
    # planned, recurring envelopes included, as section_budgets() counts it)
    # as the heading, its envelopes underneath. A section shows when it has a
    # plan, any spending, or an envelope on the list (the "All" view).
    budgets = s.section_budgets()
    sections = {name: {"name": name, "spent": spent, "planned": planned, "envelopes": [], "recurring_lines": []}
                for name, spent, planned in budgets}
    for l in groups["envelope"]:
        sections.setdefault(l.section, {"name": l.section, "spent": 0, "planned": None,
                                        "envelopes": [], "recurring_lines": []})["envelopes"].append(l)
    for l in groups["recurring"]:
        if l.section in sections:
            sections[l.section]["recurring_lines"].append(l)
    section_cards = sorted(sections.values(),
                           key=lambda x: s.order.index(x["name"]) if x["name"] in s.order else 99)
    current = periods.period_for(clock.today()).index
    return render_template(
        "period.html", s=s, groups=groups, current=current,
        all_envelopes=all_envelopes, quiet_envelopes=quiet_envelopes,
        prev=periods.period_at(index - 1), next=periods.period_at(index + 1),
        budgets=budgets, section_cards=section_cards,
        safe=budget.safe_to_spend(c, index) if s.is_open else None,
        day=(clock.today() - s.period.start).days + 1 if index == current else None,
        bank=bankcheck.check(c) if index == current else None,
        pace=budget.pace_outlook(c, s) if index == current else None,
        counts=review_counts(c))


# ── Transactions ─────────────────────────────────────────────────────────────

TXN_SELECT = ("SELECT t.*, s.name AS sub_name, x.name AS section, a.name AS account FROM transactions t "
              "LEFT JOIN subcategories s ON s.id = t.subcategory_id LEFT JOIN sections x ON x.id = s.section_id "
              "JOIN accounts a ON a.id = t.account_id ")


@bp.route("/transactions")
def transactions():
    c = conn()
    q = request.args.get("q", "").strip()
    cat = request.args.get("cat", "")
    if "period" in request.args or not q:
        try:
            index = int(request.args.get("period", periods.period_for(clock.today()).index))
        except ValueError:
            abort(404)
        p = periods.period_at(index)
    else:
        p = None                                          # a search looks across every period
    where, args = [], []
    if p is not None:
        where.append("t.period_index = ?")
        args.append(p.index)
    if q:
        where.append("(t.merchant LIKE ? OR t.bank_description LIKE ? OR t.note LIKE ?)")
        args += [f"%{q}%"] * 3
    if cat == "uncategorized":
        where.append("t.kind = 'spend' AND t.subcategory_id IS NULL")
    elif cat in (TRANSFER, IGNORE):
        where.append("t.kind = ?")
        args.append(cat)
    elif cat.isdigit():
        where.append("t.subcategory_id = ?")
        args.append(int(cat))
    sql = TXN_SELECT + ("WHERE " + " AND ".join(where) if where else "") + " ORDER BY t.date DESC, t.id DESC LIMIT 500"
    rows = c.execute(sql, args).fetchall()
    by_day = defaultdict(list)
    for r in rows:
        by_day[r["date"]].append(r)
    return render_template("transactions.html", rows=rows, by_day=sorted(by_day.items(), reverse=True),
                           p=p, q=q, cat=cat, choices=category_choices(c),
                           total_out=-sum(r["cents"] for r in rows if r["cents"] < 0 and r["kind"] == "spend"),
                           total_in=sum(r["cents"] for r in rows if r["cents"] > 0 and r["kind"] == "spend"),
                           capped=len(rows) == 500)


@bp.route("/transaction/<int:txn_id>", methods=["GET", "POST"])
def transaction(txn_id):
    c = conn()
    t = c.execute(TXN_SELECT + "WHERE t.id = ?", (txn_id,)).fetchone()
    if t is None:
        abort(404)
    if request.method == "POST":
        try:
            save_transaction(c, t, request.form)
        except (ValueError, store.StoreError) as e:
            flash(str(e), "error")
            return redirect(request.full_path)
        c.commit()
        flash("Saved.")
        return redirect(back(url_for("pages.transactions", period=t["period_index"])))
    return transaction_page(c, t)


def transaction_page(c, t, split_rows=None):
    """
    One transaction's page. `split_rows` is what someone just typed into the
    Split form, [(category id, amount text)], when it couldn't be saved: the
    page comes back with it filled in and the form open.
    """
    txn_id = t["id"]
    dup = c.execute(TXN_SELECT + "WHERE t.id = ?", (t["possible_duplicate_of"],)).fetchone() \
        if t["possible_duplicate_of"] else None
    pieces = c.execute(TXN_SELECT + "WHERE t.parent_id = ? ORDER BY t.date, t.id", (txn_id,)).fetchall()
    parent = c.execute(TXN_SELECT + "WHERE t.id = ?", (t["parent_id"],)).fetchone() if t["parent_id"] else None
    is_split = bool(pieces) and all(r["source"] == config.SOURCE_SPLIT for r in pieces)
    # Offered on a counted transaction that's whole, or already split (to change it).
    can_split = is_split or (t["kind"] == config.KIND_SPEND and not pieces and not parent and not dup)
    retry = split_rows is not None
    if not retry:
        split_rows = [(str(r["subcategory_id"]), fmt(abs(r["cents"])).lstrip("$")) for r in pieces] if is_split \
            else [(str(t["subcategory_id"] or ""), "")]
    split_rows = split_rows + [("", "")] * (SPLIT_ROWS - len(split_rows))
    return render_template("transaction.html", t=t, dup=dup, pieces=pieces, parent=parent,
                           is_split=is_split, can_split=can_split, split_rows=split_rows, split_open=retry,
                           choices=category_choices(c, t["subcategory_id"]),
                           suggested=suggest_pattern(t["bank_description"] or t["merchant"]),
                           next=request.args.get("next", ""))


def split_parts(rows, total):
    """
    The Split form's rows, [(category id, amount text)], as the (id, cents)
    pieces store.split_transaction wants. Empty rows are skipped. One amount
    may be left blank: that piece gets whatever the others don't use, so
    nobody has to do the subtraction (or work out the sales tax).
    """
    parts, blank = [], None
    for category, amount in rows:
        if not category and not amount:
            continue
        if not category.isdigit():
            raise ValueError("Choose a category for each amount.")
        if not amount:
            if blank is not None:
                raise ValueError("Only one amount can be left blank.")
            blank = len(parts)
            parts.append((int(category), 0))
            continue
        try:
            cents = parse_cents(amount)
        except ValueError:
            raise ValueError(f"“{amount}” isn't an amount.") from None
        if cents <= 0:
            raise ValueError("Each amount must be more than $0.00.")
        parts.append((int(category), cents))
    if len(parts) < 2:
        raise ValueError("Choose at least two categories to split between.")
    if blank is not None:
        rest = total - sum(cents for _, cents in parts)
        if rest <= 0:
            raise ValueError(f"The amounts already use up the whole {fmt(total)}, so nothing is left for the blank one.")
        parts[blank] = (parts[blank][0], rest)
    return parts


@bp.route("/transaction/<int:txn_id>/split", methods=["POST"])
def split(txn_id):
    """Split one charge between budget lines, or replace its split with a new one."""
    c = conn()
    t = c.execute(TXN_SELECT + "WHERE t.id = ?", (txn_id,)).fetchone()
    if t is None:
        abort(404)
    rows = [(a.strip(), b.strip()) for a, b in
            zip(request.form.getlist("part_category"), request.form.getlist("part_amount"))]
    try:
        store.split_transaction(c, txn_id, split_parts(rows, abs(t["cents"])), who())
    except (ValueError, store.StoreError) as e:
        c.rollback()                        # changing a split removes the old one first; put it back
        message = str(e)
        flash(message[:1].upper() + message[1:], "error")
        return transaction_page(c, t, split_rows=rows), 400
    c.commit()
    flash("Split. The pieces count now, instead of the whole charge.")
    return _to_transaction(txn_id)


@bp.route("/transaction/<int:txn_id>/unsplit", methods=["POST"])
def unsplit(txn_id):
    """Undo a split, or a charge spread over payments: it counts as one purchase again."""
    c = conn()
    try:
        store.undo_split(c, txn_id, who())
    except store.StoreError as e:
        c.rollback()
        flash(str(e), "error")
        return _to_transaction(txn_id)
    c.commit()
    flash("Undone. It counts as one purchase again, in the biggest piece's category.")
    return _to_transaction(txn_id)


def _to_transaction(txn_id):
    """Back to the transaction's own page, which keeps where its Back link leads."""
    return redirect(url_for("pages.transaction", txn_id=txn_id, next=back("") or None))


def _category(value):
    """A category <select> value -> (kind, subcategory id)."""
    if value == TRANSFER:
        return config.KIND_TRANSFER, None
    if value == IGNORE:
        return config.KIND_IGNORE, None
    if value.isdigit():
        return config.KIND_SPEND, int(value)
    raise ValueError("Choose a category.")


def save_transaction(c, t, form):
    user = who()
    merchant = form.get("merchant", "").strip() or t["merchant"]
    if form.get("category"):
        kind, sid = _category(form["category"])
        store.categorize(c, t["id"], user, subcategory_id=sid, kind=kind, merchant=merchant)
    elif merchant != t["merchant"]:
        store.rename(c, t["id"], merchant, user)
    note = form.get("note", "").strip()
    if note != (t["note"] or ""):
        store.set_note(c, t["id"], note, user)
    on = form.get("date", "")
    if on and on != t["date"]:
        store.change_date(c, t["id"], date.fromisoformat(on), user)
    if form.get("remember") and form.get("category"):
        remember(c, form.get("pattern") or suggest_pattern(t["bank_description"] or t["merchant"]),
                 form["category"], merchant, user)


def remember(c, pattern, category, display, user):
    """Save a Merchant Map rule and apply it to everything else still uncategorized."""
    kind, sid = _category(category)
    action = {config.KIND_SPEND: config.RULE_CATEGORIZE, config.KIND_TRANSFER: config.RULE_TRANSFER,
              config.KIND_IGNORE: config.RULE_IGNORE}[kind]
    store.add_rule(c, pattern, None, None, action, sid, user, display=display or None)
    n = importer.apply_rules_to_uncategorized(c, user)
    if n:
        flash(f"Saved a rule for “{pattern}” and used it on {n} more uncategorized transaction"
              f"{'s' if n != 1 else ''}.")


# ── Review ───────────────────────────────────────────────────────────────────

def _group_key(merchant):
    """Group uncategorized rows by their first two identifying words: 'CASEYS', 'WM SUPERCENTER'."""
    return " ".join(normalize(merchant).split()[:2]) or merchant


@bp.route("/review")
def review():
    c = conn()
    groups = defaultdict(list)
    for r in c.execute(TXN_SELECT + "WHERE t.kind = 'spend' AND t.subcategory_id IS NULL "
                                    "AND t.possible_duplicate_of IS NULL ORDER BY t.date DESC"):
        groups[_group_key(r["bank_description"] or r["merchant"])].append(r)
    ordered = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    show = int(request.args.get("show", 40))
    dups = []
    for r in c.execute(TXN_SELECT + "WHERE t.possible_duplicate_of IS NOT NULL ORDER BY t.date DESC"):
        dups.append((r, c.execute(TXN_SELECT + "WHERE t.id = ?", (r["possible_duplicate_of"],)).fetchone()))
    today = clock.today()
    stale = c.execute(TXN_SELECT + "WHERE t.status = 'pending' AND t.date < ? AND "
                      "(t.review_snoozed_until IS NULL OR t.review_snoozed_until <= ?) ORDER BY t.date",
                      ((today - timedelta(days=config.PENDING_STALE_DAYS)).isoformat(), today.isoformat())).fetchall()
    return render_template("review.html", groups=ordered[:show], more=max(0, len(ordered) - show),
                           total=sum(len(v) for v in groups.values()), show=show,
                           dups=dups, stale=stale, choices=category_choices(c))


@bp.route("/review/group", methods=["POST"])
def review_group():
    c = conn()
    ids = [int(x) for x in request.form.get("ids", "").split(",") if x.isdigit()]
    try:
        kind, sid = _category(request.form.get("category", ""))
    except ValueError as e:
        flash(str(e), "error")
        return redirect(back(url_for("pages.review")))
    name = request.form.get("merchant", "").strip() or None
    rows = c.execute(f"SELECT id, bank_description, merchant FROM transactions WHERE id IN "
                     f"({','.join('?' * len(ids))}) AND subcategory_id IS NULL", ids).fetchall() if ids else []
    for r in rows:
        store.categorize(c, r["id"], who(), subcategory_id=sid, kind=kind, merchant=name)
    if request.form.get("remember") and rows:
        texts = [r["bank_description"] or r["merchant"] for r in rows]
        pattern = request.form.get("pattern") or suggest_pattern(max(set(texts), key=texts.count))
        remember(c, pattern, request.form["category"], name, who())
    c.commit()
    flash(f"Categorized {len(rows)} transaction{'s' if len(rows) != 1 else ''}.")
    return redirect(back(url_for("pages.review")))


@bp.route("/review/duplicate/<int:txn_id>", methods=["POST"])
def review_duplicate(txn_id):
    c = conn()
    same = request.form.get("answer") == "same"
    try:
        store.resolve_possible_duplicate(c, txn_id, same, who())
    except store.StoreError as e:
        flash(str(e), "error")
        return redirect(back(url_for("pages.review")))
    c.commit()
    flash("Merged into the earlier one." if same else "Kept as two separate purchases.")
    return redirect(back(url_for("pages.review")))


@bp.route("/review/pending/<int:txn_id>", methods=["POST"])
def review_pending(txn_id):
    c = conn()
    if request.form.get("answer") == "delete":
        try:
            store.delete_transaction(c, txn_id, who())
        except store.StoreError as e:
            flash(str(e), "error")
            return redirect(back(url_for("pages.review")))
        flash("Deleted the pending charge.")
    else:
        store.snooze_review(c, txn_id, clock.today() + timedelta(days=config.PENDING_STALE_DAYS), who())
        flash(f"Kept it; it'll come back here in {config.PENDING_STALE_DAYS} days if it still hasn't posted.")
    c.commit()
    return redirect(back(url_for("pages.review")))


# ── Recurring ────────────────────────────────────────────────────────────────

def _next_due(day, today):
    """The next date on or after today that falls on day-of-month `day` (the 31st becomes month-end)."""
    import calendar
    y, m = today.year, today.month
    for _ in range(2):
        d = date(y, m, min(day, calendar.monthrange(y, m)[1]))
        if d >= today:
            return d
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return None


@bp.route("/recurring")
def recurring():
    """
    Every recurring envelope in one list: when it usually posts, what it
    usually is, when it was last paid and how much, and this period's state.
    """
    c = conn()
    today = clock.today()
    now = periods.period_for(today).index
    this = {l.subcategory_id: l for l in budget.summary(c, now).lines}
    rows = []
    for s in c.execute("SELECT s.id, s.name, s.due_day, s.due_note, x.name AS section FROM subcategories s "
                       "JOIN sections x ON x.id = s.section_id WHERE s.recurring = 1 AND s.active = 1 "
                       "ORDER BY x.sort, s.sort, s.name"):
        last = c.execute("SELECT date, cents, merchant FROM transactions WHERE subcategory_id = ? AND kind = 'spend' "
                         "AND possible_duplicate_of IS NULL ORDER BY date DESC LIMIT 1", (s["id"],)).fetchone()
        plan = c.execute("SELECT cents, period_index FROM plans WHERE subcategory_id = ? AND period_index >= ? "
                         "AND cents > 0 ORDER BY period_index LIMIT 1", (s["id"], now)).fetchone()
        paid_year = c.execute("SELECT COALESCE(-SUM(cents), 0), COUNT(*) FROM transactions WHERE subcategory_id = ? "
                              "AND kind = 'spend' AND date >= ?", (s["id"], (today - timedelta(days=365)).isoformat())).fetchone()
        l = this.get(s["id"])
        rows.append({"id": s["id"], "name": s["name"], "section": s["section"], "due": s["due_note"] or "",
                     "next_due": _next_due(s["due_day"], today) if s["due_day"] else None,
                     "usual": plan["cents"] if plan else (-last["cents"] if last else None),
                     "next_plan_period": periods.period_at(plan["period_index"]) if plan else None,
                     "last": last, "year_total": paid_year[0], "year_count": paid_year[1],
                     "state": l.state if l else "none", "counted": l.counted if l else 0})
    sections = []
    for r in rows:
        if not sections or sections[-1][0] != r["section"]:
            sections.append((r["section"], []))
        sections[-1][1].append(r)
    return render_template("recurring.html", sections=sections, now=periods.period_at(now),
                           year_total=sum(r["year_total"] for r in rows))
