"""
trends.py: the long view. Where the money goes month by month, which
lines run over plan, this year against last, the biggest merchants, and
income against spending.

Pages
-----
  /trends?view=sections&months=12[&section=FOOD]   spending per section (or per line in one section)
  /trends?view=plans&periods=12                    lines that run over plan, worst first
  /trends?view=yoy                                 this year to date against the same months last year
  /trends?view=flow&months=12                      top merchants; income vs spending per month

What counts as spending: kind 'spend', expense lines (not income), not
waiting as a possible duplicate, uncategorized included (as
"Uncategorized"). Positive = spent; refunds bring a month down. One-offs in
config.ONE_OFFS (a new roof, say) are left out so they don't flatten every
chart; the page says so.

Months here are calendar months, which read better over a long span than
pay periods. Plan vs actual stays in pay periods, because that's how plans
are set (budget.py does the per-period work).
"""

from collections import Counter, defaultdict
from datetime import date

from flask import Blueprint, current_app, render_template, request

import clock
import budget
import config
import db
import periods

bp = Blueprint("trends", __name__)

UNCATEGORIZED = "Uncategorized"


LONG_VIEW = periods.PER_YEAR if periods.PER_YEAR > 12 else 24      # the plans view's longer choice: a year, or two if paid monthly


def conn():
    return current_app.get_db()


def card_gap_ends(c):
    """
    The first day of card history when it starts well after checking's: card
    spending before it is missing, and the charts say so. None when the two
    start within a month of each other, or there's no card history.
    """
    first = {r[0]: r[1] for r in c.execute("SELECT a.kind, MIN(t.date) FROM transactions t "
                                           "JOIN accounts a ON a.id = t.account_id GROUP BY a.kind")}
    if "checking" not in first or "credit_card" not in first:
        return None
    checking, card = (date.fromisoformat(first[k]) for k in ("checking", "credit_card"))
    return card if (card - checking).days > 31 else None


def month_list(today, n):
    """The last n calendar months ending with today's, oldest first, as 'YYYY-MM'."""
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out[::-1]


def month_label(ym, short=False):
    """'2026-10' -> 'Oct 2026', or 'Oct ’26' where space is tight."""
    d = date(int(ym[:4]), int(ym[5:]), 1)
    return f"{d:%b} ’{d:%y}" if short else d.strftime("%b %Y")


def load(c, since):
    """Every counted row since `since`: (month, section, line, merchant, cents signed, is_income)."""
    rows = c.execute(
        "SELECT substr(t.date, 1, 7) AS ym, t.cents, t.merchant, x.name AS section, s.name AS line, s.kind "
        "FROM transactions t LEFT JOIN subcategories s ON s.id = t.subcategory_id "
        "LEFT JOIN sections x ON x.id = s.section_id "
        "WHERE t.kind = 'spend' AND t.possible_duplicate_of IS NULL AND t.date >= ?", (since,)).fetchall()
    out = []
    for r in rows:
        section, line = r["section"] or UNCATEGORIZED, r["line"] or UNCATEGORIZED
        if (section, line) in config.ONE_OFFS:
            continue
        income = r["kind"] == "income" or (r["kind"] is None and r["cents"] > 0)
        out.append((r["ym"], section, line, r["merchant"], r["cents"], income))
    return out


def bars(values, height=46, width=None, gap=2):
    """Bar geometry for a tiny inline SVG chart: [(x, y, w, h, value)], scaled to the largest value."""
    n = len(values)
    width = width or n * 14
    top = max(values) if values and max(values) > 0 else 1
    w = (width - gap * (n - 1)) / n if n else 0
    out = []
    for i, v in enumerate(values):
        h = max(0.0, v) / top * (height - 2)
        out.append((round(i * (w + gap), 2), round(height - h, 2), round(w, 2), round(h, 2), v))
    return {"bars": out, "width": width, "height": height, "top": top}


def trend(values):
    """Last 3 months' average against the 3 before, as a percentage change (None if there's nothing to compare)."""
    if len(values) < 6:
        return None
    recent, before = sum(values[-3:]) / 3, sum(values[-6:-3]) / 3
    if before <= 0:
        return None
    return round((recent - before) / before * 100)


# ── views ────────────────────────────────────────────────────────────────────

def sections_view(c, today, n, section=None):
    months = month_list(today, n)
    data = defaultdict(lambda: defaultdict(int))
    for ym, sec, line, _m, cents, income in load(c, months[0] + "-01"):
        if income or ym not in months:
            continue
        key = line if section else sec
        if section and sec != section:
            continue
        data[key][ym] += -cents
    order = db.section_order(c) + [UNCATEGORIZED] if not section else None
    keys = sorted(data, key=lambda k: (order.index(k) if order and k in order else 99, -sum(data[k].values())))
    rows = []
    for k in keys:
        vals = [data[k].get(m, 0) for m in months]
        if not any(vals):
            continue
        rows.append({"name": k, "values": vals, "total": sum(vals), "avg": sum(vals) // len(vals),
                     "trend": trend(vals), "chart": bars(vals)})
    totals = [sum(r["values"][i] for r in rows) for i in range(len(months))]
    return {"months": months, "rows": rows, "total_chart": bars(totals, height=70), "totals": totals,
            "grand": sum(totals)}


def plans_view(c, today, n):
    """Lines that ran over plan in the last n ended pay periods, worst total overspend first."""
    cur = periods.period_for(today).index
    sums = budget.summaries(c, cur - n, cur - 1, today=today)
    stats = defaultdict(lambda: {"periods": 0, "over": 0, "over_cents": 0, "under_cents": 0, "planned": 0,
                                 "actual": 0, "section": "", "kind": ""})
    for s in sums:
        for l in s.lines:
            if l.kind == "income" or l.plan is None or (l.section, l.name) in config.ONE_OFFS:
                continue
            st = stats[l.name + "|" + l.section]
            st.update(section=l.section, kind=l.kind, name=l.name)
            st["periods"] += 1
            st["planned"] += l.plan
            st["actual"] += l.actual
            if l.actual > l.plan:
                st["over"] += 1
                st["over_cents"] += l.actual - l.plan
            else:
                st["under_cents"] += l.plan - l.actual
    rows = sorted(stats.values(), key=lambda st: -(st["actual"] - st["planned"]))
    # Lines with real spending and no plan at all in those periods.
    unplanned = Counter()
    for s in sums:
        for l in s.lines:
            if l.kind != "income" and l.plan is None and l.actual > 0 and (l.section, l.name) not in config.ONE_OFFS:
                unplanned[(l.section, l.name)] += l.actual
    return {"rows": rows, "n": len(sums), "first": sums[0].period if sums else None,
            "unplanned": [(sec, name, cents, cents // max(1, len(sums))) for (sec, name), cents in unplanned.most_common(15)]}


def yoy_view(c, today):
    """Jan 1 to today, this year against the same span last year, per section."""
    this_start, last_start = date(today.year, 1, 1), date(today.year - 1, 1, 1)
    try:
        last_end = today.replace(year=today.year - 1)
    except ValueError:                                     # Feb 29
        last_end = today.replace(year=today.year - 1, day=28)
    rows = c.execute(
        "SELECT t.date, t.cents, x.name AS section, s.name AS line, s.kind FROM transactions t "
        "LEFT JOIN subcategories s ON s.id = t.subcategory_id LEFT JOIN sections x ON x.id = s.section_id "
        "WHERE t.kind = 'spend' AND t.possible_duplicate_of IS NULL AND t.date >= ?", (last_start.isoformat(),)).fetchall()
    now, before = defaultdict(int), defaultdict(int)
    for r in rows:
        sec, line = r["section"] or UNCATEGORIZED, r["line"] or UNCATEGORIZED
        if (sec, line) in config.ONE_OFFS or r["kind"] == "income" or (r["kind"] is None and r["cents"] > 0):
            continue
        d = date.fromisoformat(r["date"])
        if this_start <= d <= today:
            now[sec] += -r["cents"]
        elif last_start <= d <= last_end:
            before[sec] += -r["cents"]
    gap = card_gap_ends(c)
    keys = [s for s in db.section_order(c) + [UNCATEGORIZED] if now[s] or before[s]]
    out = []
    for k in keys:
        change = now[k] - before[k]
        out.append({"name": k, "now": now[k], "before": before[k], "change": change,
                    "pct": round(change / before[k] * 100) if before[k] > 0 else None})
    return {"rows": out, "this_year": today.year, "span": f"Jan 1 – {today:%b} {today.day}",
            "total_now": sum(now.values()), "total_before": sum(before.values()),
            "card_gap": bool(gap) and last_start < gap}


def flow_view(c, today, n):
    months = month_list(today, n)
    spent, earned = defaultdict(int), defaultdict(int)
    merchants = defaultdict(lambda: [0, 0])
    for ym, sec, line, merchant, cents, income in load(c, months[0] + "-01"):
        if ym not in months:
            continue
        if income:
            earned[ym] += cents
        else:
            spent[ym] += -cents
            name = merchant.split(":")[0].strip() if merchant.startswith("Amazon") else merchant
            merchants[name][0] += -cents
            merchants[name][1] += 1
    flow = []
    for m in months:
        left = earned[m] - spent[m]
        flow.append({"month": m, "in": earned[m], "out": spent[m], "left": left,
                     "rate": round(left / earned[m] * 100) if earned[m] > 0 else None})
    top = sorted(merchants.items(), key=lambda kv: -kv[1][0])[:25]
    tin, tout = sum(earned.values()), sum(spent.values())
    return {"months": months, "flow": flow, "top": top, "in": tin, "out": tout,
            "rate": round((tin - tout) / tin * 100) if tin > 0 else None,
            "in_chart": bars([earned[m] for m in months], height=60),
            "out_chart": bars([spent[m] for m in months], height=60)}


@bp.route("/trends")
def trends_page():
    c = conn()
    today = clock.today()
    view = request.args.get("view", "sections")
    months = 24 if request.args.get("months") == "24" else 12
    n_periods = LONG_VIEW if request.args.get("periods") == str(LONG_VIEW) else 12
    section = request.args.get("section") or None
    ctx = {"view": view, "months": months, "n_periods": n_periods, "long_view": LONG_VIEW, "section": section,
           "month_label": month_label, "card_start": card_gap_ends(c), "today": today,
           "one_offs": sorted(name for _section, name in config.ONE_OFFS)}
    if view == "plans":
        ctx["d"] = plans_view(c, today, n_periods)
    elif view == "yoy":
        ctx["d"] = yoy_view(c, today)
    elif view == "flow":
        ctx["d"] = flow_view(c, today, months)
    else:
        ctx["view"] = "sections"
        ctx["d"] = sections_view(c, today, months, section)
    gap = ctx["card_start"]
    ctx["covers_card_gap"] = bool(gap) and month_list(today, months)[0] < gap.strftime("%Y-%m")
    return render_template("trends.html", **ctx)
