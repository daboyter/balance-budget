"""
funds.py: the Funds page. Envelopes that keep their unspent money
(budget.py header, "fund rows"), moving money between them and Amount
Left, and where other envelopes' leftovers roll when a period ends.

Pages
-----
  /funds                     every fund and what it holds now; the Move form
                             (?from=<id> fills it in to empty that fund);
                             this period's moves, with Undo; rollover rules
  /funds/move                (form post) move money this period
  /funds/move/<id>/undo      (form post) take a move back
  /funds/rollover            (form post) set or stop one envelope's rollover

Moves always happen in the current pay period: that's where the money is
now. Rollover rules apply from the current period on, so the numbers of
periods that already ended don't change under you.
"""

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for

import budget
import clock
import periods
import store
from money import fmt, parse_cents

bp = Blueprint("funds", __name__)


def conn():
    return current_app.get_db()


def _current():
    return periods.period_for(clock.today()).index


@bp.route("/funds")
def funds_page():
    c = conn()
    p = _current()
    s = budget.summary(c, p)
    fund_ids = {l.subcategory_id for l in s.funds}
    envelopes = [r for r in c.execute(
        "SELECT s.id, s.name, x.name AS section FROM subcategories s JOIN sections x ON x.id = s.section_id "
        "WHERE s.kind = 'envelope' AND s.active = 1 ORDER BY x.sort, s.sort, s.name") if r["id"] not in fund_ids]
    names = {l.subcategory_id: l.name for l in s.funds}
    moves = c.execute("SELECT * FROM fund_moves WHERE period_index = ? ORDER BY id", (p,)).fetchall()
    rules = {}
    for r in c.execute("SELECT r.*, s.name AS source FROM rollovers r JOIN subcategories s ON s.id = r.source_id "
                       "ORDER BY s.name, r.percent DESC"):
        rules.setdefault((r["source_id"], r["source"]), []).append((names.get(r["target_id"], "?"), r["percent"]))
    pick = request.args.get("from", type=int)
    return render_template("funds.html", s=s, envelopes=envelopes, names=names, moves=moves,
                           rules=sorted(rules.items(), key=lambda kv: kv[0][1]),
                           pick=pick, pick_line=next((l for l in s.funds if l.subcategory_id == pick), None))


def _side(value):
    """'' or 'left' -> None (Amount Left); otherwise a fund id."""
    return int(value) if value and value.isdigit() else None


@bp.route("/funds/move", methods=["POST"])
def move():
    c = conn()
    f = request.form
    frm, to = _side(f.get("from")), _side(f.get("to"))
    try:
        cents = parse_cents(f.get("amount", ""))
    except ValueError:
        cents = None
    if not cents and frm is not None:
        # No amount: move everything the fund holds (the Empty button).
        s = budget.summary(c, _current())
        cents = next((l.fund_end for l in s.funds if l.subcategory_id == frm), 0)
    try:
        store.move_fund_money(c, _current(), frm, to, abs(cents or 0), g.user["username"],
                              f.get("note", "").strip() or None)
    except store.StoreError as e:
        flash(str(e), "error")
        return redirect(url_for("funds.funds_page", **({"from": frm} if frm else {})))
    c.commit()
    flash(f"Moved {fmt(abs(cents))}.")
    return redirect(url_for("funds.funds_page"))


@bp.route("/funds/move/<int:move_id>/undo", methods=["POST"])
def undo(move_id):
    c = conn()
    store.undo_fund_move(c, move_id, g.user["username"])
    c.commit()
    flash("Move taken back.")
    return redirect(url_for("funds.funds_page"))


@bp.route("/funds/rollover", methods=["POST"])
def rollover():
    c = conn()
    f = request.form
    source = f.get("source", type=int)
    targets = []
    if not f.get("stop"):
        for n in (1, 2):
            t, pct = f.get(f"fund{n}", type=int), f.get(f"pct{n}", type=int)
            if t and pct:
                targets.append((t, pct))
    try:
        store.set_rollover(c, source, targets, _current(), g.user["username"])
    except store.StoreError as e:
        flash(str(e), "error")
        return redirect(url_for("funds.funds_page"))
    c.commit()
    flash("Rollover saved." if targets else "Rollover stopped.")
    return redirect(url_for("funds.funds_page"))
