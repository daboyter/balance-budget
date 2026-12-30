"""
api.py: the JSON API, for the MCP server (mcp/server.py) or your own scripts.

Every request needs `Authorization: Bearer <token>` (a token from
`manage.py api-token`). Browser sessions don't work here and API tokens don't
work on the pages, so a web page can never call the API with your sign-in.
Each token acts as the person it was made for: changes go through store.py
and the audit log names them, exactly as if they'd used the page.

Amounts in and out are integer cents (and also dollars, as text, where that
helps a reader). Dates are 'YYYY-MM-DD'.

Reading
  GET  /api/summary?date=YYYY-MM-DD | ?period=N     one pay period: totals, every line, sections
  GET  /api/periods?from=N&to=N                     Amount Left etc. for a range of periods
  GET  /api/transactions?period=N&q=&category=&limit=   transactions (newest first)
  GET  /api/review                                  what needs a person
  GET  /api/categories                              budget lines and their ids
  GET  /api/rules?q=                                the Merchant Map
  GET  /api/recurring                               every recurring line
  GET  /api/trends?view=sections|plans|yoy|flow&months=&periods=&section=
  GET  /api/funds                                   funds now, this period's moves, rollover rules, on-pace lines

Changing (JSON bodies)
  POST /api/import/bank        {filename, text, account?, dry_run?}
  POST /api/import/pending     {text, dry_run?}
  POST /api/transactions       {amount, category_id, merchant, date?, account?, note?, money_in?}   (Quick Add)
  POST /api/transactions/<id>  {category_id? | kind?: transfer/ignore, merchant?, note?, date?, remember?: bool}
  POST /api/plans              {period, category_id, amount | null}
  POST /api/rules              {pattern, category_id? | kind?, display?}
  POST /api/review/duplicate/<id>   {same: bool}
  POST /api/review/pending/<id>     {delete: bool}
  POST /api/funds/move         {from_category_id | null, to_category_id | null, amount?, note?}
                               (null = Amount Left; no amount = everything the fund holds)
  POST /api/funds/move/<id>/undo
  POST /api/funds/rollover     {category_id, targets: [{category_id, percent}]}  ([] stops it)
There's deliberately no API to delete rules, plans' history or bank rows.
"""

import clock
import hashlib
from datetime import date, datetime, timedelta

from flask import Blueprint, current_app, g, jsonify, request

import bankcheck
import budget
import config
import db
import importer
import periods
import store
import trends
from merchants import parse_pattern, suggest_pattern
from money import fmt, parse_cents
from pages import _group_key, review_counts

bp = Blueprint("api", __name__, url_prefix="/api")


def conn():
    return current_app.get_db()


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@bp.errorhandler(ApiError)
def api_error(e):
    return jsonify({"errors": [str(e)]}), e.status


@bp.errorhandler(store.StoreError)
@bp.errorhandler(importer.BankFileError)
@bp.errorhandler(ValueError)
def bad_request(e):
    return jsonify({"errors": [str(e)]}), 400


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def authenticate():
    """
    Runs before every /api request (auth.require_login hands /api over to this).
    Sets g.user from the token's owner, or answers 401.
    """
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return jsonify({"errors": ["This needs an API token (Authorization: Bearer ...)."]}), 401
    c = conn()
    row = c.execute("SELECT t.id, t.username, u.display_name FROM api_tokens t JOIN users u ON u.username = t.username "
                    "WHERE t.token_sha256 = ? AND t.revoked_at IS NULL", (token_hash(header[7:].strip()),)).fetchone()
    if row is None:
        return jsonify({"errors": ["That API token isn't valid (or was revoked)."]}), 401
    c.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (db.now(), row["id"]))
    c.commit()
    g.user = {"username": row["username"], "display_name": row["display_name"]}
    return None


def user():
    return g.user["username"]


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError("Send a JSON object.")
    return data


def money(cents):
    return None if cents is None else {"cents": cents, "text": fmt(cents)}


def cents_of(value, field="amount"):
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        return parse_cents(value)
    except ValueError:
        raise ApiError(f"{field}: {value!r} isn't an amount (send cents as a number, or text like '12.34')") from None


def period_index():
    if request.args.get("period") is not None:
        return int(request.args["period"])
    on = date.fromisoformat(request.args["date"]) if request.args.get("date") else clock.today()
    return periods.period_for(on).index


def period_info(p):
    return {"index": p.index, "label": p.label, "start": p.start.isoformat(), "end": p.end.isoformat()}


def summary_json(s):
    return {
        "period": period_info(s.period), "open": s.is_open,
        "checking_start": money(s.checking_start), "income": money(s.income), "spent": money(s.spent),
        "amount_left": money(s.amount_left),
        "uncategorized_spent": money(s.uncategorized_spent), "uncategorized_received": money(s.uncategorized_received),
        "possible_duplicates_waiting": s.pending_review,
        "lines": [{"category_id": l.subcategory_id, "section": l.section, "name": l.name, "kind": l.kind,
                   "due": l.due_note or None, "plan": money(l.plan), "actual": money(l.actual),
                   "counted": money(l.counted), "state": l.state}
                  for l in s.lines if not (l.state == "none" and l.plan is None)],
        "sections": [{"section": sec, "spent": money(sp), "planned": money(pl)} for sec, sp, pl in s.section_budgets()],
        # Funds (budget.py header): what each holds at the end of this period. Not part of amount_left.
        "in_funds": money(s.in_funds),
        "funds": [{"category_id": l.subcategory_id, "name": l.name, "section": l.section,
                   "at_start": money(l.fund_start), "added": money(l.plan or 0), "spent": money(l.actual),
                   "holds": money(l.fund_end), "over_from_amount_left": money(l.overflow)} for l in s.funds],
    }


TXN_SQL = ("SELECT t.*, s.name AS category, x.name AS section, a.name AS account FROM transactions t "
           "LEFT JOIN subcategories s ON s.id = t.subcategory_id LEFT JOIN sections x ON x.id = s.section_id "
           "JOIN accounts a ON a.id = t.account_id ")


def txn_json(r):
    return {"id": r["id"], "date": r["date"], "merchant": r["merchant"], "amount": money(r["cents"]),
            "kind": r["kind"], "category_id": r["subcategory_id"],
            "category": f"{r['section']}/{r['category']}" if r["category"] else None,
            "account": r["account"], "status": r["status"], "source": r["source"],
            "bank_text": r["bank_description"], "note": r["note"],
            "possible_duplicate_of": r["possible_duplicate_of"], "part_of": r["parent_id"]}


def resolve_category(data):
    """category_id (spend) or kind 'transfer'/'ignore' -> (kind, subcategory id)."""
    kind = data.get("kind")
    if kind in (config.KIND_TRANSFER, config.KIND_IGNORE):
        return kind, None
    sid = data.get("category_id")
    if sid is None:
        raise ApiError("Send category_id (see /api/categories), or kind 'transfer' or 'ignore'.")
    if not conn().execute("SELECT 1 FROM subcategories WHERE id = ?", (sid,)).fetchone():
        raise ApiError(f"No budget line with category_id {sid}.")
    return config.KIND_SPEND, int(sid)


# ── reading ──────────────────────────────────────────────────────────────────

@bp.route("/summary")
def summary():
    c, p = conn(), period_index()
    out = summary_json(budget.summary(c, p))
    safe = budget.safe_to_spend(c, p) if out["open"] else None
    if safe:
        out["safe_to_spend"] = {"amount": money(safe.cents), "lowest_point": period_info(safe.low),
                                "looked_ahead_through": period_info(safe.through),
                                "note": "lowest Amount Left from this period through the next few: "
                                        "spend more than this and a later period ends below zero"}
    if p == periods.period_for(clock.today()).index:
        check = bankcheck.check(c)
        out["bank_check"] = check.as_json() if check else None
    return jsonify(out)


@bp.route("/periods")
def periods_range():
    now = periods.period_for(clock.today()).index
    first, last = int(request.args.get("from", now - 6)), int(request.args.get("to", now))
    if last - first > 80:
        raise ApiError("Ask for at most 80 periods at a time.")
    return jsonify([{"period": period_info(s.period), "open": s.is_open, "checking_start": money(s.checking_start),
                     "income": money(s.income), "spent": money(s.spent), "amount_left": money(s.amount_left)}
                    for s in budget.summaries(conn(), first, last)])


@bp.route("/transactions")
def transactions():
    where, args = [], []
    if request.args.get("period"):
        where.append("t.period_index = ?")
        args.append(int(request.args["period"]))
    if request.args.get("from"):
        where.append("t.date >= ?")
        args.append(request.args["from"])
    if request.args.get("to"):
        where.append("t.date <= ?")
        args.append(request.args["to"])
    if request.args.get("q"):
        where.append("(t.merchant LIKE ? OR t.bank_description LIKE ? OR t.note LIKE ?)")
        args += [f"%{request.args['q']}%"] * 3
    cat = request.args.get("category", "")
    if cat == "uncategorized":
        where.append("t.kind = 'spend' AND t.subcategory_id IS NULL")
    elif cat in ("transfer", "ignore"):
        where.append("t.kind = ?")
        args.append(cat)
    elif cat.isdigit():
        where.append("t.subcategory_id = ?")
        args.append(int(cat))
    limit = min(int(request.args.get("limit", 200)), 2000)
    rows = conn().execute(TXN_SQL + ("WHERE " + " AND ".join(where) if where else "")
                          + " ORDER BY t.date DESC, t.id DESC LIMIT ?", args + [limit]).fetchall()
    return jsonify({"count": len(rows), "limit": limit, "transactions": [txn_json(r) for r in rows]})


@bp.route("/review")
def review():
    c = conn()
    groups = {}
    for r in c.execute(TXN_SQL + "WHERE t.kind = 'spend' AND t.subcategory_id IS NULL "
                                 "AND t.possible_duplicate_of IS NULL ORDER BY t.date DESC"):
        groups.setdefault(_group_key(r["bank_description"] or r["merchant"]), []).append(txn_json(r))
    today = clock.today()
    stale = c.execute(TXN_SQL + "WHERE t.status = 'pending' AND t.date < ? AND (t.review_snoozed_until IS NULL "
                      "OR t.review_snoozed_until <= ?)", ((today - timedelta(days=config.PENDING_STALE_DAYS)).isoformat(),
                                                           today.isoformat())).fetchall()
    dups = []
    for r in c.execute(TXN_SQL + "WHERE t.possible_duplicate_of IS NOT NULL"):
        other = c.execute(TXN_SQL + "WHERE t.id = ?", (r["possible_duplicate_of"],)).fetchone()
        dups.append({"new": txn_json(r), "existing": txn_json(other) if other else None})
    return jsonify({"counts": review_counts(c),
                    "uncategorized_by_merchant": [{"merchant_key": k, "count": len(v), "transactions": v}
                                                  for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))],
                    "possible_duplicates": dups, "stale_pending": [txn_json(r) for r in stale]})


@bp.route("/categories")
def categories():
    rows = conn().execute("SELECT s.id, s.name, s.kind, s.recurring, s.due_note, s.due_day, s.detail_group, s.active, "
                          "x.name AS section FROM subcategories s JOIN sections x ON x.id = s.section_id "
                          "ORDER BY x.sort, s.sort, s.name")
    return jsonify([{"category_id": r["id"], "section": r["section"], "name": r["name"], "kind": r["kind"],
                     "recurring": bool(r["recurring"]),
                     "due": r["due_note"], "due_day": r["due_day"], "quick_add_group": r["detail_group"],
                     "active": bool(r["active"])} for r in rows])


@bp.route("/rules")
def rules():
    q = request.args.get("q", "").lower()
    rows = conn().execute("SELECT r.*, s.name AS category, x.name AS section FROM merchant_rules r "
                          "LEFT JOIN subcategories s ON s.id = r.subcategory_id LEFT JOIN sections x ON x.id = s.section_id "
                          "ORDER BY r.pattern").fetchall()
    out = []
    for r in rows:
        text = r["pattern"] + (f" | {fmt(r['amount_cents'])}" if r["amount_cents"] else "") + (f" | day {r['day']}" if r["day"] else "")
        if q and q not in text.lower() and q not in (r["display"] or "").lower() and q not in (r["category"] or "").lower():
            continue
        out.append({"id": r["id"], "rule": text, "action": r["action"], "category_id": r["subcategory_id"],
                    "category": f"{r['section']}/{r['category']}" if r["category"] else None, "display": r["display"]})
    return jsonify(out)


@bp.route("/recurring")
def recurring():
    c = conn()
    now = periods.period_for(clock.today()).index
    this = {l.subcategory_id: l for l in budget.summary(c, now).lines}
    out = []
    for s in c.execute("SELECT s.id, s.name, s.due_note, x.name AS section FROM subcategories s JOIN sections x "
                       "ON x.id = s.section_id WHERE s.recurring = 1 AND s.active = 1 ORDER BY x.sort, s.sort"):
        last = c.execute("SELECT date, cents FROM transactions WHERE subcategory_id = ? AND kind = 'spend' "
                         "ORDER BY date DESC LIMIT 1", (s["id"],)).fetchone()
        l = this.get(s["id"])
        out.append({"category_id": s["id"], "section": s["section"], "name": s["name"], "due": s["due_note"],
                    "last_paid": {"date": last["date"], "amount": money(-last["cents"])} if last else None,
                    "this_period": l.state if l else "none"})
    return jsonify(out)


@bp.route("/trends")
def trends_view():
    c, today = conn(), clock.today()
    view = request.args.get("view", "sections")
    months = 24 if request.args.get("months") == "24" else 12
    if view == "plans":
        d = trends.plans_view(c, today, trends.LONG_VIEW if request.args.get("periods") in ("26", str(trends.LONG_VIEW)) else 12)
        d["first"] = period_info(d["first"]) if d["first"] else None
    elif view == "yoy":
        d = trends.yoy_view(c, today)
    elif view == "flow":
        d = trends.flow_view(c, today, months)
        d.pop("in_chart"), d.pop("out_chart")
    else:
        d = trends.sections_view(c, today, months, request.args.get("section"))
        d.pop("total_chart")
        for r in d["rows"]:
            r.pop("chart")
    d["note"] = "Amounts in cents. One-time lines (family.toml, trends.one_offs) are left out."
    return jsonify(d)


# ── changing ─────────────────────────────────────────────────────────────────

def import_result(r, dry_run):
    return {"dry_run": dry_run, "account": r.account, "summary": r.summary(), "already_imported": r.already_imported,
            "bank_check": r.bank_check.as_json() if r.bank_check else None,
            "added": [{"id": i, "date": str(d), "merchant": m, "amount": money(c), "categorized_by": how}
                      for i, d, m, c, how in r.added],
            "confirmed": [{"id": i, "merchant": m, "was": money(a), "now": money(b), "why": why}
                          for i, m, a, b, why in r.upgraded],
            "corrected": [{"id": i, "merchant": m, "was": money(a), "now": money(b)} for i, m, a, b in r.corrected],
            "waiting_same_purchase": [{"new_id": n, "existing_id": e, "why": why} for n, e, why in r.uncertain],
            "skipped_lines": r.skipped}


@bp.route("/import/bank", methods=["POST"])
def import_bank():
    data = body()
    if not data.get("text"):
        raise ApiError("Send the file's contents as 'text' (and its name as 'filename').")
    dry = bool(data.get("dry_run"))
    r = importer.import_bank_file(conn(), data["text"], data.get("filename") or "upload.qfx", user(),
                                  account=data.get("account") or None, commit=not dry)
    return jsonify(import_result(r, dry))


@bp.route("/import/pending", methods=["POST"])
def import_pending():
    data = body()
    if not data.get("text"):
        raise ApiError("Send the pasted pending list as 'text'.")
    dry = bool(data.get("dry_run"))
    r = importer.import_pending_paste(conn(), data["text"], user(), commit=not dry)
    return jsonify(import_result(r, dry))


@bp.route("/transactions", methods=["POST"])
def add_transaction():
    data = body()
    c = conn()
    cents = abs(cents_of(data.get("amount")) or 0)
    if not cents:
        raise ApiError("amount is required.")
    kind, sid = resolve_category(data)
    if kind != config.KIND_SPEND:
        raise ApiError("Quick Add needs a budget line (category_id).")
    merchant = (data.get("merchant") or "").strip()
    if not merchant:
        raise ApiError("merchant (where it was) is required.")
    account = data.get("account") or config.ACCOUNT_CHECKING
    aid = db.account_id(c, account)
    if aid is None:
        raise ApiError(f"account must be one of: {', '.join(n for n, _ in config.ACCOUNTS)}")
    on = date.fromisoformat(data["date"]) if data.get("date") else clock.today()
    group = c.execute("SELECT detail_group FROM subcategories WHERE id = ?", (sid,)).fetchone()["detail_group"]
    tid = store.add_transaction(c, account_id=aid, on=on, merchant=merchant,
                                cents=cents if data.get("money_in") else -cents, status=config.STATUS_MANUAL,
                                source=config.SOURCE_CHAT, username=user(), subcategory_id=sid,
                                detail_group=group, note=(data.get("note") or "").strip() or None)
    c.commit()
    return jsonify(txn_json(c.execute(TXN_SQL + "WHERE t.id = ?", (tid,)).fetchone())), 201


@bp.route("/transactions/<int:txn_id>", methods=["POST"])
def update_transaction(txn_id):
    data = body()
    c = conn()
    t = c.execute(TXN_SQL + "WHERE t.id = ?", (txn_id,)).fetchone()
    if t is None:
        raise ApiError("No such transaction.", 404)
    merchant = (data.get("merchant") or "").strip() or None
    rules_added = applied = 0
    if "category_id" in data or "kind" in data:
        kind, sid = resolve_category(data)
        store.categorize(c, txn_id, user(), subcategory_id=sid, kind=kind, merchant=merchant)
        if data.get("remember"):
            pattern = data.get("pattern") or suggest_pattern(t["bank_description"] or t["merchant"])
            action = {config.KIND_SPEND: config.RULE_CATEGORIZE, config.KIND_TRANSFER: config.RULE_TRANSFER,
                      config.KIND_IGNORE: config.RULE_IGNORE}[kind]
            store.add_rule(c, pattern, None, None, action, sid, user(), display=merchant)
            rules_added = 1
            applied = importer.apply_rules_to_uncategorized(c, user())
    elif merchant:
        store.rename(c, txn_id, merchant, user())
    if "note" in data:
        store.set_note(c, txn_id, (data.get("note") or "").strip(), user())
    if data.get("date"):
        store.change_date(c, txn_id, date.fromisoformat(data["date"]), user())
    c.commit()
    out = txn_json(c.execute(TXN_SQL + "WHERE t.id = ?", (txn_id,)).fetchone())
    out["rule_saved"] = bool(rules_added)
    out["rule_applied_to_others"] = applied
    return jsonify(out)


@bp.route("/plans", methods=["POST"])
def set_plan():
    data = body()
    c = conn()
    if "period" not in data or "category_id" not in data:
        raise ApiError("Send period (index) and category_id, and amount (null removes the plan).")
    sid = int(data["category_id"])
    if not c.execute("SELECT 1 FROM subcategories WHERE id = ?", (sid,)).fetchone():
        raise ApiError(f"No budget line with category_id {sid}.")
    cents = cents_of(data.get("amount"))
    store.set_plan(c, int(data["period"]), sid, None if cents is None else abs(cents), user())
    c.commit()
    return jsonify({"period": period_info(periods.period_at(int(data["period"]))), "category_id": sid,
                    "plan": money(None if cents is None else abs(cents))})


@bp.route("/rules", methods=["POST"])
def add_rule():
    data = body()
    c = conn()
    pattern, amount, day = parse_pattern(data.get("pattern", ""))
    kind, sid = resolve_category(data)
    action = {config.KIND_SPEND: config.RULE_CATEGORIZE, config.KIND_TRANSFER: config.RULE_TRANSFER,
              config.KIND_IGNORE: config.RULE_IGNORE}[kind]
    rid = store.add_rule(c, pattern, amount, day, action, sid, user(), display=(data.get("display") or "").strip() or None)
    applied = importer.apply_rules_to_uncategorized(c, user())
    c.commit()
    return jsonify({"id": rid, "applied_to_uncategorized": applied}), 201


@bp.route("/review/duplicate/<int:txn_id>", methods=["POST"])
def review_duplicate(txn_id):
    data = body()
    if "same" not in data:
        raise ApiError("Send same: true (it's the same purchase) or false (two purchases).")
    c = conn()
    store.resolve_possible_duplicate(c, txn_id, bool(data["same"]), user())
    c.commit()
    return jsonify({"ok": True})


@bp.route("/review/pending/<int:txn_id>", methods=["POST"])
def review_pending(txn_id):
    data = body()
    c = conn()
    if data.get("delete"):
        store.delete_transaction(c, txn_id, user())
    else:
        store.snooze_review(c, txn_id, clock.today() + timedelta(days=config.PENDING_STALE_DAYS), user())
    c.commit()
    return jsonify({"ok": True})


def _txn_with_pieces(c, txn_id):
    out = txn_json(c.execute(TXN_SQL + "WHERE t.id = ?", (txn_id,)).fetchone())
    out["pieces"] = [txn_json(r) for r in c.execute(TXN_SQL + "WHERE t.parent_id = ? ORDER BY t.date, t.id", (txn_id,))]
    return out


def _category_of(data, field="category_id"):
    sid = data.get(field)
    if sid is None or isinstance(sid, bool) or not isinstance(sid, int):
        raise ApiError(f"{field} must be a budget line id (see /api/categories).")
    return sid


@bp.route("/transactions/<int:txn_id>/split", methods=["POST"])
def split_transaction(txn_id):
    """Split one charge between budget lines: {parts: [{category_id, amount}, ...]}, adding up to the charge."""
    data = body()
    c = conn()
    parts = []
    for p in data.get("parts") or []:
        if not isinstance(p, dict):
            raise ApiError("Each part is {category_id, amount}.")
        cents = abs(cents_of(p.get("amount"), "a part's amount") or 0)
        parts.append((_category_of(p), cents))
    if not parts:
        raise ApiError("Send parts: [{category_id, amount}, ...].")
    store.split_transaction(c, txn_id, parts, user())
    c.commit()
    return jsonify(_txn_with_pieces(c, txn_id))


@bp.route("/transactions/<int:txn_id>/spread", methods=["POST"])
def spread_charge(txn_id):
    """Count a charge as payments: {payments: [{date, amount}, ...], category_id (optional)}."""
    data = body()
    c = conn()
    payments = []
    for p in data.get("payments") or []:
        if not isinstance(p, dict) or not p.get("date"):
            raise ApiError("Each payment is {date: 'YYYY-MM-DD', amount}.")
        try:
            on = date.fromisoformat(p["date"])
        except ValueError:
            raise ApiError(f"{p['date']!r} isn't a date (YYYY-MM-DD).") from None
        payments.append((on, abs(cents_of(p.get("amount"), "a payment's amount") or 0)))
    if not payments:
        raise ApiError("Send payments: [{date, amount}, ...].")
    sid = _category_of(data) if data.get("category_id") is not None else None
    store.spread_charge(c, txn_id, payments, user(), subcategory_id=sid)
    c.commit()
    return jsonify(_txn_with_pieces(c, txn_id))


@bp.route("/transactions/<int:txn_id>/unsplit", methods=["POST"])
def undo_split(txn_id):
    """Undo a split or spread: the charge counts again as one purchase (category_id optional)."""
    data = body()
    c = conn()
    sid = _category_of(data) if data.get("category_id") is not None else None
    store.undo_split(c, txn_id, user(), subcategory_id=sid)
    c.commit()
    return jsonify(_txn_with_pieces(c, txn_id))


# ── funds (budget.py header: fund rows, fund moves, rollovers) ──────────────

def funds_json(c):
    p = periods.period_for(clock.today()).index
    s = budget.summary(c, p)
    pace = budget.pace_outlook(c, s)
    names = {sub["id"]: sub["name"] for sub in c.execute("SELECT id, name FROM subcategories")}
    return {
        "period": period_info(s.period),
        "in_funds": money(s.in_funds),
        "funds": [{"category_id": l.subcategory_id, "name": l.name, "section": l.section,
                   "at_start": money(l.fund_start), "added": money(l.plan or 0), "moved_in": money(l.moved_in),
                   "moved_out": money(l.moved_out), "spent": money(l.actual), "holds": money(l.fund_end),
                   "over_from_amount_left": money(l.overflow)} for l in s.funds],
        "moves_this_period": [{"id": m["id"], "from": names.get(m["from_id"], "Amount Left") if m["from_id"] else "Amount Left",
                               "to": names.get(m["to_id"], "Amount Left") if m["to_id"] else "Amount Left",
                               "amount": money(m["cents"]), "note": m["note"], "by": m["created_by"]}
                              for m in c.execute("SELECT * FROM fund_moves WHERE period_index = ? ORDER BY id", (p,))],
        "rollovers": [{"category_id": sid, "name": names.get(sid),
                       "from_period": period_info(periods.period_at(start)),
                       "targets": [{"category_id": t, "name": names.get(t), "percent": pct} for t, pct in targets]}
                      for sid, (start, targets) in budget.rollover_rules(c).items()],
        "on_pace": None if pace is None else {
            "day": pace.day, "to_funds": money(pace.to_funds), "back_to_amount_left": money(pace.to_left),
            "note": "if spending keeps its pace (spent so far stretched to the whole period); choice envelopes only"},
    }


@bp.route("/funds")
def funds():
    return jsonify(funds_json(conn()))


@bp.route("/funds/move", methods=["POST"])
def fund_move():
    data = body()
    c = conn()
    p = periods.period_for(clock.today()).index
    frm, to = data.get("from_category_id"), data.get("to_category_id")
    frm, to = (int(frm) if frm is not None else None), (int(to) if to is not None else None)
    cents = cents_of(data.get("amount"))
    if not cents:
        if frm is None:
            raise ApiError("Send an amount when moving money out of Amount Left.")
        cents = next((l.fund_end for l in budget.summary(c, p).funds if l.subcategory_id == frm), 0)
    try:
        store.move_fund_money(c, p, frm, to, abs(cents), user(), data.get("note") or None)
    except store.StoreError as e:
        raise ApiError(str(e))
    c.commit()
    return jsonify({"moved": money(abs(cents)), **funds_json(c)})


@bp.route("/funds/move/<int:move_id>/undo", methods=["POST"])
def fund_move_undo(move_id):
    c = conn()
    if not c.execute("SELECT 1 FROM fund_moves WHERE id = ?", (move_id,)).fetchone():
        raise ApiError(f"No move #{move_id}.", 404)
    store.undo_fund_move(c, move_id, user())
    c.commit()
    return jsonify(funds_json(c))


@bp.route("/funds/rollover", methods=["POST"])
def fund_rollover():
    data = body()
    c = conn()
    if "category_id" not in data:
        raise ApiError("Send category_id (the envelope) and targets: [{category_id, percent}] ([] stops it).")
    targets = [(int(t["category_id"]), int(t["percent"])) for t in data.get("targets") or []]
    try:
        store.set_rollover(c, int(data["category_id"]), targets, periods.period_for(clock.today()).index, user())
    except store.StoreError as e:
        raise ApiError(str(e))
    c.commit()
    return jsonify(funds_json(c))
