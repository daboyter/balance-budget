"""
outlook.py: the Outlook page. Where the money has been and where the plans
take it: up to two years of pay periods, the next six paychecks, and Amount
Left through December of next year, with what-if payments beside it.

Pages
-----
  /outlook                 everything, worked out from the database on each load
  /outlook?a=350&b=272.22&from=2027-01
                           try other monthly amounts for the two what-if lines
                           (blank removes one), starting in another month

Everything here is calculated, nothing is stored: change a plan or import a
bank file and the page follows. Amounts are integer cents throughout.

What the lines mean
-------------------
  As planned       Amount Left at the end of each future period, exactly as
                   the Period page would show it (budget.summaries).
  What-if          As planned, minus a monthly amount in the first paycheck of
                   each month from `from` on. Plans already on the lines
                   family.toml lists ([outlook] what_if_lines) count toward
                   it, so once the real payments are planned the what-if adds
                   only the rest.
  Like last year   Today's Amount Left, then each period repeats the income
                   minus spending of the same weeks a year earlier. It stops where that period hasn't ended yet.

Charts are SVG drawn on the server with preserveAspectRatio="none", so they
stretch to any width; their axis labels are HTML positioned by percentage
(outlook.html), so text stays phone-sized. static/outlook.js adds tap and
hover tooltips from each column's data-tip; without it, <title> still works.
"""

import clock
import math
from datetime import date

from flask import Blueprint, current_app, render_template, request

import budget
import config
import periods
import trends
from money import fmt as fmt_cents, parse_cents

bp = Blueprint("outlook", __name__)

SERIES = 7                                                # chart colors --c1..--c7 in style.css
LIKE_LAST_YEAR = periods.PER_YEAR                         # periods back to the same weeks a year earlier
HISTORY = 2 * LIKE_LAST_YEAR                              # the most periods the history charts go back
VB = 1000                                                 # every chart's viewBox is VB x VB


def conn():
    return current_app.get_db()


def fmt(cents, whole=False):
    """'$1,234.56', or '$1,235' with whole=True (axis labels and headline figures)."""
    if cents is None:
        return ""
    if not whole:
        return fmt_cents(cents)
    sign = "-" if cents < 0 else ""
    return f"{sign}${round(abs(cents) / 100):,}"


# ── chart geometry ───────────────────────────────────────────────────────────

def nice_ticks(lo, hi, n=5):
    """Round tick values (cents) covering lo..hi, about n of them."""
    lo, hi = min(lo, 0), max(hi, 0)
    if hi == lo:
        hi = lo + 100_00
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    first = math.floor(lo / step) * step
    ticks, t = [], first
    while t < hi + step * 0.999:
        ticks.append(int(round(t)))
        t += step
    return ticks


class Frame:
    """Maps values (cents) to the 0..VB viewBox, top = VB*0.03 so the top tick has room."""

    def __init__(self, values):
        vals = [v for v in values if v is not None] or [0]
        self.ticks = nice_ticks(min(vals), max(vals))
        self.lo, self.hi = self.ticks[0], self.ticks[-1]

    def y(self, v):
        return round(VB - (v - self.lo) / (self.hi - self.lo) * VB, 1)

    def yticks(self):
        return [{"pct": round(self.y(t) / VB * 100, 2), "label": fmt(t, whole=True), "y": self.y(t), "zero": t == 0}
                for t in self.ticks]


def line_path(xs, ys):
    """SVG path through the points where y isn't None, broken at gaps."""
    out, pen = [], False
    for x, y in zip(xs, ys):
        if y is None:
            pen = False
            continue
        out.append(f"{'L' if pen else 'M'}{x:.1f},{y:.1f}")
        pen = True
    return " ".join(out)


def tip(title, rows):
    """Tooltip text for outlook.js: title, then 'name|value' rows, separated by newlines."""
    return "\n".join([title] + [f"{n}|{v}" for n, v in rows])


def month_ticks(dates, every_months=(1, 7)):
    """x positions (0..100%) for the first column in each January and July, labelled 'Jan ’25'."""
    out, seen = [], set()
    n = len(dates)
    for i, d in enumerate(dates):
        key = (d.year, d.month)
        pct = round((i + 0.5) / n * 100, 2)
        if d.month in every_months and key not in seen and 4 <= pct <= 96:
            seen.add(key)
            out.append({"pct": pct, "label": trends.month_label(d.strftime("%Y-%m"), short=True)})
    return out


# ── the numbers ──────────────────────────────────────────────────────────────

def _valid_month(text):
    try:
        return len(text) == 7 and bool(date.fromisoformat(text + "-01"))
    except ValueError:
        return False


def what_ifs(args, today):
    """
    The what-if lines from the query string, or else the ones in family.toml
    ([outlook]): [(name, cents per month)], and the start month.
    """
    start = config.WHAT_IF_START
    if not _valid_month(start):
        start = f"{today.year + (today.month == 12)}-{today.month % 12 + 1:02d}"      # next month
    if not any(k in args for k in ("a", "b", "from")):
        return list(config.WHAT_IFS), start
    out = []
    for k, key in enumerate(("a", "b"), 1):
        raw = args.get(key, "").strip()
        if raw:
            try:
                out.append((f"What-if {k}", abs(parse_cents(raw))))
            except ValueError:
                pass
    asked = args.get("from", "")
    return out, asked if _valid_month(asked) else start


def groups_for(order, totals):
    """The six biggest sections by `totals` keep their own color, in budget order; the rest are 'Everything else'."""
    big = sorted((s for s in totals if totals[s] > 0), key=lambda s: -totals[s])[:SERIES - 1]
    keep = [s for s in order if s in big] + [s for s in big if s not in order]
    return keep


def build(c, today, args):
    cur = periods.period_for(today).index
    # History starts where the data does (with the card's, if that came later),
    # skipping the first period because it's usually only partly there.
    oldest = c.execute("SELECT MIN(date) FROM transactions").fetchone()[0]
    since = trends.card_gap_ends(c) or (date.fromisoformat(oldest) if oldest else today)
    first = max(min(periods.period_for(since).index + 1, cur), cur - HISTORY)
    horizon_end = date(today.year + 1 if today.month >= 2 else today.year, 12, 31)
    last = periods.period_for(horizon_end).index
    if periods.period_at(last).end > horizon_end:     # only pay periods that finish by Dec 31
        last -= 1
    all_s = {s.period.index: s for s in budget.summaries(c, first, last, today)}
    now = all_s[cur]
    order = now.order
    ws, wstart = what_ifs(args, today)

    # Last year: the ended periods of the 12 months before this one, or as many
    # as there are. A brand-new budget has none.
    yr = [all_s[i] for i in range(max(first, cur - LIKE_LAST_YEAR), cur)]
    avg_in = sum(s.income for s in yr) // len(yr) if yr else 0
    avg_out = sum(s.spent for s in yr) // len(yr) if yr else 0

    # ── history ─────────────────────────────────────────────────────────────
    hist = [all_s[i] for i in range(first, cur + 1)]
    hdates = [s.period.start for s in hist]
    n = len(hist)
    fr = Frame([s.checking_start or 0 for s in hist])
    xs = [round((i + 0.5) / n * VB, 1) for i in range(n)]
    ys = [fr.y(s.checking_start or 0) for s in hist]
    cushion = {"yticks": fr.yticks(), "xticks": month_ticks(hdates), "zero": fr.y(0),
               "line": line_path(xs, ys),
               "area": line_path(xs, ys) + f" L{xs[-1]},{fr.y(max(fr.lo, 0))} L{xs[0]},{fr.y(max(fr.lo, 0))} Z",
               "cols": [{"x": round(i / n * VB, 1), "w": round(VB / n, 1),
                         "tip": tip(f"{s.period.label}, {s.period.start.year}", [("Carried in", fmt(s.checking_start or 0))])}
                        for i, s in enumerate(hist)]}

    fr = Frame([max(s.income, s.spent) for s in hist])
    step = VB / n
    bw = step * 0.8 / 2
    inout = {"yticks": fr.yticks(), "xticks": month_ticks(hdates), "cols": []}
    for i, s in enumerate(hist):
        x0 = i * step + step * 0.1
        inout["cols"].append({
            "x": round(i * step, 1), "w": round(step, 1),
            "bars": [{"x": round(x0, 1), "w": round(bw * 0.92, 1), "y": fr.y(max(s.income, 0)), "h": round(fr.y(0) - fr.y(max(s.income, 0)), 1), "c": 1},
                     {"x": round(x0 + bw, 1), "w": round(bw * 0.92, 1), "y": fr.y(max(s.spent, 0)), "h": round(fr.y(0) - fr.y(max(s.spent, 0)), 1), "c": 2}],
            "tip": tip(f"{s.period.label}, {s.period.start.year}", [("Income", fmt(s.income)), ("Spending", fmt(s.spent))])})

    # Monthly spending by section: calendar months from the first full card month to last month.
    start_m = date(since.year + (since.month == 12), since.month % 12 + 1, 1)
    n_months = max(1, min(25, (today.year - start_m.year) * 12 + today.month - start_m.month + 1))
    sv = trends.sections_view(c, today, n_months)
    months = sv["months"][:-1]                                   # leave out this month, still going
    sec_tot = {r["name"]: sum(r["values"][:-1]) for r in sv["rows"]}
    keep = groups_for(order, sec_tot)
    labels = [s.title() for s in keep] + ["Everything else"]
    stacks = []
    for mi, ym in enumerate(months):
        parts = [0] * len(labels)
        for r in sv["rows"]:
            g = keep.index(r["name"]) if r["name"] in keep else len(keep)
            parts[g] += max(0, r["values"][mi])
        stacks.append((ym, parts))
    monthly = stack_chart([(trends.month_label(ym), trends.month_label(ym, short=True), parts) for ym, parts in stacks],
                          labels, tick_every=lambda i, ym=months: ym[i][5:] in ("01", "07"))
    monthly["legend"] = labels

    # ── next six paychecks ──────────────────────────────────────────────────
    six = [all_s[i] for i in range(cur + 1, min(cur + 7, last + 1))]
    six_tot = {}
    for s in six:
        for l in s.lines:
            if l.kind != "income" and l.plan:
                six_tot[l.section] = six_tot.get(l.section, 0) + l.plan
    keep6 = groups_for(order, six_tot)
    labels6 = [s.title() for s in keep6] + ["Everything else"]
    cols6, table6 = [], []
    for s in six:
        parts = [0] * len(labels6)
        planned_out = planned_in = 0
        for l in s.lines:
            if l.plan is None:
                continue
            if l.kind == "income":
                planned_in += l.plan
            else:
                parts[keep6.index(l.section) if l.section in keep6 else len(keep6)] += l.plan
                planned_out += l.plan
        ly = all_s.get(s.period.index - LIKE_LAST_YEAR)
        cols6.append((s.period.label, s.period.label.split(" – ")[0], parts, {"Paycheck": planned_in or None,
                      "Same weeks last year": ly.spent if ly else None}))
        table6.append({"label": s.period.label, "income": planned_in, "planned": planned_out,
                       "last_year": ly.spent if ly else None, "left": s.amount_left})
    nextsix = stack_chart(cols6, labels6, marks=[("Paycheck", False), ("Same weeks last year", True)])
    nextsix["legend"] = labels6
    six_avg = sum(r["planned"] for r in table6) // len(table6) if table6 else 0
    six_ly = sum(r["last_year"] or 0 for r in table6) // len(table6) if table6 else 0

    # ── through December ────────────────────────────────────────────────────
    counts_toward = {l.subcategory_id for s in all_s.values() for l in s.lines
                     if (l.section, l.name) in config.WHAT_IF_LINES}
    ahead = [all_s[i] for i in range(cur, last + 1)]
    planned_through = max((s for s in ahead if any(l.kind == "income" and l.plan for l in s.lines)),
                          key=lambda s: s.period.index, default=now)
    rows, extra, seen, like = [], [0] * len(ws), set(), now.amount_left
    month_planned = {}
    for s in ahead:
        m = s.period.month
        month_planned[m] = month_planned.get(m, 0) + sum(l.plan or 0 for l in s.lines if l.subcategory_id in counts_toward)
    for s in ahead:
        m = s.period.month
        if s.period.index > cur and m >= wstart and m not in seen:
            seen.add(m)
            for k, (_n, cents) in enumerate(ws):
                extra[k] += max(0, cents - month_planned.get(m, 0))
        ly = all_s.get(s.period.index - LIKE_LAST_YEAR)
        if s.period.index > cur:
            if like is not None and ly and ly.period.index < cur:
                like += ly.income - ly.spent      # the same weeks last year, already ended
            else:
                like = None                       # no year-earlier match yet: the line stops
        planned = s.amount_left if s.period.index <= planned_through.period.index else None
        rows.append({"s": s, "planned": planned,
                     "whatif": [None if planned is None else planned - e for e in extra],
                     "like": like})
    series = [("As planned", [r["planned"] for r in rows], 1, False)]
    series += [(name, [r["whatif"][k] for r in rows], k + 2, False) for k, (name, _c) in enumerate(ws)]
    series.append(("Like last year", [r["like"] for r in rows], 4, True))
    year = line_chart([r["s"] for r in rows], series)

    # Like last year, with each what-if taken out.
    like_rows, like, extra, seen = [], now.amount_left, [0] * len(ws), set()
    for s in ahead:
        ly = all_s.get(s.period.index - LIKE_LAST_YEAR)
        if s.period.index > cur:
            if not ly or ly.period.index >= cur:
                break
            like += ly.income - ly.spent
            m = s.period.month
            if m >= wstart and m not in seen:
                seen.add(m)
                extra = [e + cents for e, (_n, cents) in zip(extra, ws)]
        like_rows.append((s, like, [like - e for e in extra]))
    lseries = [("Like last year", [r[1] for r in like_rows], 4, False)]
    lseries += [(name, [r[2][k] for r in like_rows], k + 2, False) for k, (name, _c) in enumerate(ws)]
    compare = line_chart([r[0] for r in like_rows], lseries)

    future = [s for s in ahead[1:] if s.period.index <= planned_through.period.index]
    plan_avg = sum(s.spent for s in future) // len(future) if future else None
    counts = {}
    for s in ahead[1:]:
        k = date(int(s.period.month[:4]), int(s.period.month[5:]), 1).strftime("%B %Y")
        counts[k] = counts.get(k, 0) + 1
    end = next((r for r in reversed(rows) if r["planned"] is not None), rows[0])
    return {
        "now": now, "avg_in": avg_in, "avg_out": avg_out, "avg_net": avg_in - avg_out,
        "cushion": cushion, "inout": inout, "monthly": monthly,
        "nextsix": nextsix, "table6": table6, "six_avg": six_avg, "six_ly": six_ly,
        "year": year, "compare": compare, "whatifs": ws, "wstart": wstart,
        "wstart_label": date(int(wstart[:4]), int(wstart[5:]), 1).strftime("%B %Y"),
        "horizon": horizon_end, "planned_through": planned_through,
        "end_planned": end["planned"], "end_whatif": end["whatif"],
        "end_like": like_rows[-1][1] if like_rows else None,
        "end_like_whatif": like_rows[-1][2] if like_rows else [],
        "like_until": like_rows[-1][0] if like_rows else None,
        "plan_avg": plan_avg, "have_year": bool(yr), "three": [k for k, v in counts.items() if v >= 3 and periods.PER_YEAR == 26],
        "form": {"a": args["a"] if "a" in args else _default_amount(0),
                 "b": args["b"] if "b" in args else _default_amount(1),
                 "from": wstart},
    }


def _default_amount(n):
    """family.toml's nth what-if as text for the form ('325.00'), or blank."""
    return f"{config.WHAT_IFS[n][1] / 100:.2f}" if n < len(config.WHAT_IFS) else ""


def line_chart(pers, series):
    """Lines over pay periods: series [(name, [cents or None], color 1..7, dashed)]."""
    n = len(pers)
    fr = Frame([v for _n, vals, _c, _d in series for v in vals])
    xs = [round(i / max(1, n - 1) * VB, 1) for i in range(n)]
    cols = []
    for i, s in enumerate(pers):
        x = xs[i] - VB / max(1, n - 1) / 2
        cols.append({"x": round(max(0, x), 1), "w": round(VB / max(1, n - 1), 1),
                     "tip": tip(f"End of {s.period.label}, {s.period.end.year}",
                                [(name, fmt(vals[i])) for name, vals, _c, _d in series if vals[i] is not None])})
    # Quarter starts, short ("Jan ’27"), kept clear of the edges so a phone's narrow chart doesn't crowd them.
    xt, seen = [], set()
    for i, s in enumerate(pers):
        d = s.period.start
        pct = round(xs[i] / VB * 100, 2)
        if d.month in (1, 4, 7, 10) and (d.year, d.month) not in seen and 6 <= pct <= 94:
            seen.add((d.year, d.month))
            xt.append({"pct": pct, "label": trends.month_label(d.strftime("%Y-%m"), short=True)})
    return {"yticks": fr.yticks(), "xticks": xt, "zero": fr.y(0) if fr.lo < 0 else None,
            "lines": [{"name": name, "c": col, "dashed": dashed, "d": line_path(xs, [None if v is None else fr.y(v) for v in vals])}
                      for name, vals, col, dashed in series],
            "cols": cols}


def stack_chart(cols, labels, marks=(), tick_every=None):
    """Stacked bars: cols [(title, tick, parts [cents per label], {mark name: cents})]."""
    n = len(cols)
    fr = Frame([sum(p) for _t, _k, p, *_ in cols] +
               [v for c in cols if len(c) > 3 for v in c[3].values() if v is not None])
    step = VB / n if n else VB
    bw = step * 0.62
    out = []
    for i, c in enumerate(cols):
        title, _tick, parts = c[0], c[1], c[2]
        mk = c[3] if len(c) > 3 else {}
        x = i * step + (step - bw) / 2
        segs, acc = [], 0
        for g, v in enumerate(parts):
            if v <= 0:
                continue
            y1, y2 = fr.y(acc), fr.y(acc + v)
            segs.append({"x": round(x, 1), "w": round(bw, 1), "y": y2, "h": round(max(0, y1 - y2 - 3), 1), "c": g + 1})
            acc += v
        lines = [{"y": fr.y(mk[name]), "x1": round(i * step + step * 0.06, 1), "x2": round((i + 1) * step - step * 0.06, 1),
                  "dashed": dashed} for name, dashed in marks if mk.get(name) is not None]
        rows = [(labels[g], fmt(v)) for g, v in reversed(list(enumerate(parts))) if v > 0]
        rows.append(("Total", fmt(acc)))
        rows += [(name, fmt(mk[name])) for name, _d in marks if mk.get(name) is not None]
        out.append({"x": round(i * step, 1), "w": round(step, 1), "segs": segs, "marks": lines, "tip": tip(title, rows)})
    every = max(1, math.ceil(n / 8))
    xt = [{"pct": round((i + 0.5) / n * 100, 2), "label": c[1]} for i, c in enumerate(cols)
          if (tick_every(i) if tick_every else i % every == 0)]
    return {"yticks": fr.yticks(), "xticks": xt, "cols": out}


@bp.route("/outlook")
def outlook_page():
    today = clock.today()
    return render_template("outlook.html", o=build(conn(), today, request.args), today=today)
