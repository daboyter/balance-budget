"""
planning.py: the pages that shape the budget: Plans and Rules (and More,
the menu that links to them).

Pages
-----
  /more              links to the pages that don't fit in the tab bar
  /plans/<index>     the plan for every budget line in one pay period, with
                     the period before's plan and actual beside each, to
                     copy from at a glance
  /plans/<index>/fill   (form post) fill every empty plan in that period:
                     envelopes and undated bills from the period before,
                     bills with a due day only in the period that day falls in
  /rules             the Merchant Map: search, add, delete
  /lines             budget lines and sections: add, rename, move, retire; section order
  /lines/<id>        edit one budget line
"""

import clock

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

import budget
import config
import db
import importer
import periods
import store
from merchants import parse_pattern
from money import fmt, parse_cents
from pages import category_choices, remember

bp = Blueprint("planning", __name__)


def conn():
    return current_app.get_db()


@bp.route("/more")
def more():
    return render_template("more.html")


# ── Plans ────────────────────────────────────────────────────────────────────

@bp.route("/plans")
def plans_now():
    return redirect(url_for("planning.plans", index=periods.period_for(clock.today()).index))


@bp.route("/plans/<int(signed=True):index>", methods=["GET", "POST"])
def plans(index):
    c = conn()
    if request.method == "POST":
        changed = 0
        for key, value in request.form.items():
            if not key.startswith("plan-"):
                continue
            sid = int(key[5:])
            old = c.execute("SELECT cents FROM plans WHERE period_index = ? AND subcategory_id = ?",
                            (index, sid)).fetchone()
            value = value.strip()
            try:
                new = None if value == "" else abs(parse_cents(value))
            except ValueError:
                flash(f"“{value}” isn't an amount; that line wasn't changed.", "error")
                continue
            if (old["cents"] if old else None) != new:
                store.set_plan(c, index, sid, new, g.user["username"])
                changed += 1
        c.commit()
        flash(f"Saved {changed} plan{'s' if changed != 1 else ''}." if changed else "Nothing changed.")
        return redirect(url_for("planning.plans", index=index))

    this, before = budget.summary(c, index), budget.summary(c, index - 1)
    prev = {l.subcategory_id: l for l in before.lines}
    subs = c.execute("SELECT s.id, s.name, s.kind, s.due_note, s.due_day, x.name AS section FROM subcategories s "
                     "JOIN sections x ON x.id = s.section_id WHERE s.active = 1 "
                     "ORDER BY x.sort, s.sort, s.name").fetchall()
    lines = {l.subcategory_id: l for l in this.lines}
    rows = []
    for s in subs:
        l, p = lines.get(s["id"]), prev.get(s["id"])
        rows.append({"id": s["id"], "name": s["name"], "section": s["section"], "kind": s["kind"],
                     "due": s["due_note"] or "", "plan": l.plan if l else None,
                     "actual": l.actual if l else 0,
                     "prev_plan": p.plan if p else None, "prev_actual": p.actual if p else 0})
    planned_out = sum(r["plan"] or 0 for r in rows if r["kind"] != "income")
    # Income already received has no plan left, so count it as received.
    planned_in = sum(r["plan"] if r["plan"] is not None else r["actual"] for r in rows if r["kind"] == "income")
    sections = []                                        # [(section, [rows])], in budget order
    for r in rows:
        if not sections or sections[-1][0] != r["section"]:
            sections.append((r["section"], []))
        sections[-1][1].append(r)
    return render_template("plans.html", p=this.period, s=this, sections=sections, planned_out=planned_out,
                           planned_in=planned_in, current=periods.period_for(clock.today()).index,
                           prev=periods.period_at(index - 1), next=periods.period_at(index + 1))


@bp.route("/plans/<int(signed=True):index>/fill", methods=["POST"])
def plans_fill(index):
    """
    Fill the empty plans of one period. Envelopes, income and recurring lines
    without a fixed day copy the period before; a recurring line with a due
    day gets its most recent plan, but only if that day falls in this period
    (so a monthly charge lands in one pay period of each month). Plans already there are never changed.
    """
    c = conn()
    p = periods.period_at(index)
    have = {r[0] for r in c.execute("SELECT subcategory_id FROM plans WHERE period_index = ?", (index,))}
    filled = 0
    for s in c.execute("SELECT id, recurring, due_day FROM subcategories WHERE active = 1").fetchall():
        if s["id"] in have:
            continue
        if s["recurring"] and s["due_day"]:
            if not budget.due_in(s["due_day"], p):
                continue
            last = c.execute("SELECT cents FROM plans WHERE subcategory_id = ? AND period_index < ? "
                             "ORDER BY period_index DESC LIMIT 1", (s["id"], index)).fetchone()
        else:
            last = c.execute("SELECT cents FROM plans WHERE subcategory_id = ? AND period_index = ?",
                             (s["id"], index - 1)).fetchone()
        if last is not None:
            store.set_plan(c, index, s["id"], last["cents"], g.user["username"])
            filled += 1
    c.commit()
    flash(f"Filled {filled} empty plan{'s' if filled != 1 else ''}. Check them, then change any that are different this time.")
    return redirect(url_for("planning.plans", index=index))


# ── Rules ────────────────────────────────────────────────────────────────────

@bp.route("/rules", methods=["GET", "POST"])
def rules():
    c = conn()
    if request.method == "POST":
        try:
            pattern, amount, day = parse_pattern(request.form.get("pattern", ""))
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("planning.rules"))
        category = request.form.get("category", "")
        if not category:
            flash("Choose what the rule does.", "error")
            return redirect(url_for("planning.rules"))
        before = c.execute("SELECT COUNT(*) FROM merchant_rules").fetchone()[0]
        if amount is None and day is None:
            remember(c, pattern, category, request.form.get("display", "").strip(), g.user["username"])
        else:
            kind, sid = (config.KIND_SPEND, int(category)) if category.isdigit() else (category, None)
            action = {config.KIND_SPEND: config.RULE_CATEGORIZE, "transfer": config.RULE_TRANSFER,
                      "ignore": config.RULE_IGNORE}[kind]
            store.add_rule(c, pattern, amount, day, action, sid, g.user["username"],
                           display=request.form.get("display", "").strip() or None)
            importer.apply_rules_to_uncategorized(c, g.user["username"])
        c.commit()
        if c.execute("SELECT COUNT(*) FROM merchant_rules").fetchone()[0] > before:
            flash(f"Added the rule for “{request.form.get('pattern')}”.")
        return redirect(url_for("planning.rules", q=pattern))
    q = request.args.get("q", "").strip().lower()
    rows = c.execute(
        "SELECT r.*, s.name AS sub_name, x.name AS section FROM merchant_rules r "
        "LEFT JOIN subcategories s ON s.id = r.subcategory_id LEFT JOIN sections x ON x.id = s.section_id "
        + ("WHERE r.pattern LIKE ? OR r.display LIKE ? OR s.name LIKE ? " if q else "")
        + "ORDER BY r.pattern", ((f"%{q}%",) * 3 if q else ())).fetchall()
    return render_template("rules.html", rows=rows, q=q, choices=category_choices(c), fmt=fmt)


@bp.route("/rules/<int:rule_id>/delete", methods=["POST"])
def rule_delete(rule_id):
    c = conn()
    r = c.execute("SELECT pattern FROM merchant_rules WHERE id = ?", (rule_id,)).fetchone()
    if r is None:
        abort(404)
    c.execute("DELETE FROM merchant_rules WHERE id = ?", (rule_id,))
    db.audit(c, g.user["username"], "rule-deleted", f"{r['pattern']!r}")
    c.commit()
    flash(f"Deleted the rule for “{r['pattern']}”. Transactions it already sorted keep their category.")
    return redirect(url_for("planning.rules", q=request.form.get("q") or None))


# ── Budget lines and sections ────────────────────────────────────────────────

def _line_form(form):
    """
    The fields shared by the add and edit forms -> keyword arguments for store.
    The form's "kind" choice is Envelope or Recurring; both are envelopes, and
    Recurring keeps a due day and note (see db.py, `recurring`).
    """
    choice = form.get("kind", "envelope")
    recurring = choice == "recurring"
    kind = "income" if choice == "income" else "envelope"
    raw_day = form.get("due_day", "").strip()
    try:
        due_day = int(raw_day) if raw_day else None
    except ValueError:
        raise store.StoreError("The due day is a number, 1 to 31.") from None
    return dict(kind=kind, recurring=recurring, due_day=due_day if recurring else None,
                due_note=(form.get("due_note", "").strip() or (f"{due_day}{_suffix(due_day)}" if due_day else None))
                if recurring else None,
                detail_group=form.get("detail_group") or None)


def _suffix(n):
    return "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")


@bp.route("/lines")
def lines():
    c = conn()
    sections = c.execute("SELECT id, name, sort FROM sections ORDER BY (name = ?), sort, id",
                         (config.SECTION_INCOME,)).fetchall()
    counts = {r[0]: r[1] for r in c.execute("SELECT subcategory_id, COUNT(*) FROM transactions "
                                            "WHERE subcategory_id IS NOT NULL GROUP BY subcategory_id")}
    rows = c.execute("SELECT s.*, x.name AS section FROM subcategories s JOIN sections x ON x.id = s.section_id "
                     "ORDER BY (x.name = ?), x.sort, s.active DESC, s.sort, s.name", (config.SECTION_INCOME,)).fetchall()
    by_section = {s["id"]: [] for s in sections}
    for r in rows:
        by_section[r["section_id"]].append(dict(r, uses=counts.get(r["id"], 0),
                                                protected=(r["section"], r["name"]) in config.PROTECTED_LINES))
    protected_sections = {sec for sec, _ in config.PROTECTED_LINES}
    return render_template("lines.html", sections=sections, by_section=by_section,
                           groups=config.DETAIL_GROUPS, income=config.SECTION_INCOME,
                           protected_sections=protected_sections)


@bp.route("/lines/new", methods=["POST"])
def line_new():
    c = conn()
    f = request.form
    try:
        sec = c.execute("SELECT name FROM sections WHERE id = ?", (int(f.get("section_id") or 0),)).fetchone()
        if sec is None:
            raise store.StoreError("Choose a section.")
        fields = _line_form(f)
        if sec["name"] == config.SECTION_INCOME:
            fields.update(kind="income", recurring=False, due_day=None, due_note=None)
        elif fields["kind"] == "income":
            raise store.StoreError("Income lines go in INCOME.")
        sid = store.add_subcategory(c, sec["name"], " ".join(f.get("name", "").split()), fields["kind"],
                                    g.user["username"], due_day=fields["due_day"], due_note=fields["due_note"],
                                    detail_group=fields["detail_group"], recurring=fields["recurring"])
    except (store.StoreError, ValueError) as e:
        c.rollback()
        flash(str(e), "error")
        return redirect(url_for("planning.lines"))
    c.commit()
    flash(f"Added {f.get('name').strip()} to {sec['name'].title()}. Give it a plan on the Plans page.")
    return redirect(url_for("planning.lines") + f"#line-{sid}")


@bp.route("/lines/<int:sub_id>", methods=["GET", "POST"])
def line_edit(sub_id):
    c = conn()
    line = c.execute("SELECT s.*, x.name AS section FROM subcategories s JOIN sections x ON x.id = s.section_id "
                     "WHERE s.id = ?", (sub_id,)).fetchone()
    if line is None:
        abort(404)
    if request.method == "POST":
        f = request.form
        try:
            fields = _line_form(f)
            if line["kind"] == "income":
                fields.update(kind="income", recurring=False, due_day=None, due_note=None)
            store.update_subcategory(c, sub_id, g.user["username"], name=f.get("name", ""),
                                     section_id=int(f.get("section_id") or line["section_id"]),
                                     active=bool(f.get("active")), **fields)
        except (store.StoreError, ValueError) as e:
            c.rollback()
            flash(str(e), "error")
            return redirect(url_for("planning.line_edit", sub_id=sub_id))
        c.commit()
        flash("Saved.")
        return redirect(url_for("planning.lines") + f"#line-{sub_id}")
    sections = c.execute("SELECT id, name FROM sections WHERE (name = ?) = ? ORDER BY sort",
                         (config.SECTION_INCOME, line["kind"] == "income")).fetchall()
    stats = c.execute("SELECT COUNT(*), MIN(date), MAX(date) FROM transactions WHERE subcategory_id = ?",
                      (sub_id,)).fetchone()
    plans = c.execute("SELECT COUNT(*) FROM plans WHERE subcategory_id = ? AND period_index >= ?",
                      (sub_id, periods.period_for(clock.today()).index)).fetchone()[0]
    return render_template("line.html", line=line, sections=sections, groups=config.DETAIL_GROUPS, stats=stats,
                           future_plans=plans, protected=(line["section"], line["name"]) in config.PROTECTED_LINES)


@bp.route("/sections/new", methods=["POST"])
def section_new():
    c = conn()
    try:
        store.add_section(c, request.form.get("name", ""), g.user["username"])
    except store.StoreError as e:
        c.rollback()
        flash(str(e), "error")
        return redirect(url_for("planning.lines"))
    c.commit()
    flash("Section added. Add lines to it with the form above; move it with the arrows.")
    return redirect(url_for("planning.lines"))


@bp.route("/sections/<int:section_id>", methods=["POST"])
def section_change(section_id):
    c = conn()
    try:
        if request.form.get("move") in ("up", "down"):
            store.move_section(c, section_id, -1 if request.form["move"] == "up" else 1, g.user["username"])
        else:
            store.rename_section(c, section_id, request.form.get("name", ""), g.user["username"])
            flash("Renamed.")
    except store.StoreError as e:
        c.rollback()
        flash(str(e), "error")
        return redirect(url_for("planning.lines"))
    c.commit()
    return redirect(url_for("planning.lines") + f"#section-{section_id}")
