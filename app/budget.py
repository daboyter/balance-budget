"""
budget.py: the numbers on the budget, calculated from what's stored.

Nothing here is saved. Every time a page asks, it adds up the plans,
transactions and adjustments for the periods it needs and applies these
rules:

  income rows     what came in; until something does, the plan
  envelope rows   while the period is open: the plan, or the spending once
                  it passes the plan. Once the period
                  has ended: exactly what was spent, 0 if nothing.
                  Recurring charges (mortgage, Netflix) are envelopes too,
                  flagged `recurring` with the day they usually post: plan
                  them in the period they post in.
  uncategorized   counts as spent (or received) right away, as its own line
  fund rows       an envelope whose unspent money is kept for it instead of
                  rolling back into Amount Left (Christmas, Vacation, the two
                  spending-money lines; the `funds` table, from the period it
                  became a fund). Each period's plan is a contribution and
                  counts in full, open or ended, spent or not. Spending is paid
                  out of the fund's balance (its balance at the start of the
                  period plus this period's contribution); money coming in on
                  the line (a gift, a refund) adds to the balance. Spending past
                  what the fund holds counts against Amount Left as well
                  ("overflow"), and the fund stops at $0.00 rather than going
                  negative. So: counted = plan + overflow, and
                  balance at end = start + plan - spent (+ money in), never < 0.
  fund moves      money moved by hand (the Move / Empty button, `fund_moves`):
                  fund to fund changes only the two balances; fund to Amount
                  Left gives the money back to this period's Amount Left;
                  Amount Left to fund sets more aside.
  rollovers       when a period ends, an envelope with a rollover rule
                  (`rollovers`: Gas -> 100% Car Replacement Fund) sends its
                  unspent plan to those funds instead of back into Amount Left.
                  The envelope then counts its whole plan (state "rolled").

  Checking (start of period) = the previous period's Amount Left
  Available                  = Checking + income
  Amount Left                = Available - everything counted as spent

The chain of Amount Lefts starts at the period and balance stored in
settings (store.set_carry_forward_start). Periods before it have no checking
balance, only their own income and spending.

Which rows count: kind 'spend' only (transfers and ignored rows count
nowhere), and not rows flagged as a possible duplicate (until answered in
Review). Pending and typed rows count.

Spending is shown as positive cents: a $31.47 purchase is 3147 spent; a
$10.00 refund in the same subcategory brings that to 2147.
"""

import clock
import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

import config
import db
import periods

# Line states:
#   planned  nothing yet, the plan counts
#   partial  envelope spending under the plan
#   done     paid / received / spent, actual counts
#   over     envelope spending past the plan          
#   unspent  period ended, envelope planned, nothing spent (0;
#            for a recurring charge: it didn't post, worth a look)
#   rolled   period ended, the unspent plan went to funds (rollover rule)
#   unseen   period ended, planned income never arrived (worth a look)
#   none     no plan and no activity


@dataclass
class Line:
    subcategory_id: int
    section: str
    name: str
    kind: str                       # envelope / income
    due_note: str
    plan: Optional[int]             # cents, None = no plan
    actual: int                     # cents: spent (expenses) or received (income); adjustments included
    activity: int                   # number of transactions + adjustments behind `actual`
    counted: int                    # what this line contributes to the period's totals
    state: str
    recurring: bool = False         # on the Recurring list (comes on its own schedule)
    due_day: Optional[int] = None   # recurring: the day of the month it usually posts
    # Funds only (see the header): the fund's balance before and after this
    # period, and spending past the balance that counted against Amount Left.
    fund: bool = False
    fund_start: int = 0
    fund_end: int = 0
    overflow: int = 0
    moved_in: int = 0               # into this fund: moves from other funds or Amount Left, rolled-in leftovers
    moved_out: int = 0              # out of this fund: moves to other funds or back to Amount Left
    # An envelope whose unspent money rolled into funds when the period closed.
    rolled_out: int = 0
    rolled_to: list = field(default_factory=list)   # [(fund name, cents)]

    @property
    def budget_target(self):
        """
        What this line's spending is measured against on the period page:
        its plan, or for a fund what it had to spend this period (the balance
        carried in plus this period's plan). None when there is nothing to
        measure against. The fund rows and the section headings both use it,
        so a heading adds up the same "of" figures as the rows under it.
        """
        if self.fund:
            target = self.fund_start + (self.plan or 0)
            return target if (target or self.plan is not None) else None
        return self.plan


@dataclass
class PeriodSummary:
    period: periods.Period
    is_open: bool                   # the period hasn't ended yet (today or later)
    checking_start: Optional[int]   # carried in from the previous period; None before the chain starts
    lines: list = field(default_factory=list)
    uncategorized_spent: int = 0
    uncategorized_received: int = 0
    pending_review: int = 0         # possible duplicates waiting, not counted
    order: list = field(default_factory=lambda: list(config.SECTIONS))   # expense sections, in the family's order

    @property
    def income(self):
        return sum(l.counted for l in self.lines if l.kind == "income") + self.uncategorized_received

    @property
    def available(self):
        return (self.checking_start or 0) + self.income

    @property
    def spent(self):
        return sum(l.counted for l in self.lines if l.kind != "income") + self.uncategorized_spent

    @property
    def amount_left(self):
        return self.available - self.spent

    @property
    def funds(self):
        """The fund lines, in budget order."""
        return [l for l in self.lines if l.fund]

    @property
    def in_funds(self):
        """Money set aside in funds at the end of this period (not part of Amount Left)."""
        return sum(l.fund_end for l in self.lines if l.fund)

    def section_totals(self):
        """Counted spending per expense section, in display order."""
        totals = {s: 0 for s in self.order}
        for l in self.lines:
            if l.kind != "income":
                totals[l.section] = totals.get(l.section, 0) + l.counted
        return totals

    def section_budgets(self):
        """
        How much of each expense section's budget is used: [(section, spent,
        planned or None)] in display order, for sections with a plan or any
        spending. `spent` is what really happened (transactions and
        adjustments), not the counted figure, so a half-spent envelope shows
        half; `planned` adds up each line's budget_target (its plan, or for
        a fund the balance carried in plus its plan), so money a fund saved in
        earlier periods doesn't read as overspending.
        """
        spent = {s: 0 for s in self.order}
        planned = {s: None for s in self.order}
        for l in self.lines:
            if l.kind == "income":
                continue
            spent[l.section] = spent.get(l.section, 0) + l.actual
            if l.budget_target is not None:
                planned[l.section] = (planned.get(l.section) or 0) + l.budget_target
        return [(s, spent[s], planned[s]) for s in spent if spent[s] or planned[s]]


def due_in(due_day, period):
    """Does a due day (1-31, clamped to short months) fall inside this pay period?"""
    y, m = period.start.year, period.start.month
    while (y, m) <= (period.end.year, period.end.month):       # a monthly period can touch three months (Jan 30 - Mar 1)
        if period.contains(date(y, m, min(due_day, calendar.monthrange(y, m)[1]))):
            return True
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)
    return False


def _line(sub, plan, actual, activity, is_open):
    kind = sub["kind"]
    if kind == "income":
        if activity:
            counted, state = actual, "done"
        elif plan is not None:
            counted, state = plan, "planned" if is_open else "unseen"
        else:
            counted, state = 0, "none"
    else:  # envelope (a 'bill' row not yet migrated is treated the same)
        if not is_open:
            counted = actual            # ended: exactly what was spent; the unspent plan carries forward
            if plan is not None and actual > plan:
                state = "over"
            elif activity:
                state = "done"
            else:
                state = "unspent" if plan else "none"
        elif plan is None:
            counted, state = actual, "done" if activity else "none"
        elif actual > plan:
            counted, state = actual, "over"
        elif actual == plan and activity:
            counted, state = actual, "done"
        else:
            counted, state = plan, "partial" if activity else "planned"
    return Line(sub["id"], sub["section"], sub["name"], kind, sub["due_note"] or "",
                plan, actual, activity, counted, state,
                recurring=bool(sub["recurring"]), due_day=sub["due_day"])


def _fund_line(sub, plan, actual, activity, balance, moved_in=0, moved_out=0, from_left=0, to_left=0):
    """
    A fund's line for one period, given its balance coming in (see the
    header). `actual` is net spending: purchases minus gifts and refunds.
    moved_in / moved_out: money moved between this fund and others or Amount
    Left, plus leftovers rolled in from envelopes (fund_moves, rollovers).
    from_left / to_left: the part of those that came from or went back to
    Amount Left, which is what changes this line's counted figure: putting
    money into a fund counts as spending it, emptying a fund back gives it back.
    """
    contribution = plan or 0
    holds = balance + contribution + moved_in - moved_out
    end = holds - actual
    overflow = max(0, -end)
    end = max(0, end)
    if actual > holds:
        state = "over"
    elif activity:
        state = "partial"
    else:
        state = "planned" if contribution else "none"
    return Line(sub["id"], sub["section"], sub["name"], sub["kind"], sub["due_note"] or "",
                plan, actual, activity, contribution + overflow + from_left - to_left, state,
                fund=True, fund_start=balance, fund_end=end, overflow=overflow,
                moved_in=moved_in, moved_out=moved_out)


def _rollover_shares(leftover, targets):
    """Split `leftover` cents by [(target id, percent)]; the last target gets the rounding."""
    shares, given = [], 0
    for n, (tid, pct) in enumerate(targets):
        cents = leftover - given if n == len(targets) - 1 else leftover * pct // 100
        shares.append((tid, cents))
        given += cents
    return shares


def rollover_rules(conn):
    """{source envelope id: (start period, [(target fund id, percent), ...])}"""
    out = {}
    for r in conn.execute("SELECT source_id, target_id, percent, start_period FROM rollovers "
                          "ORDER BY source_id, percent DESC, target_id"):
        out.setdefault(r[0], (r[3], []))[1].append((r[1], r[2]))
    return out


def fund_starts(conn):
    """{subcategory id: (first period as a fund, opening balance cents)}"""
    return {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT subcategory_id, start_period, opening_cents FROM funds")}


def summaries(conn, first, last, today=None):
    """
    PeriodSummary for every period index from `first` to `last` inclusive,
    with the carry-forward chain worked out from its start (which may be
    before `first`). One pass over the data, however many periods.
    """
    today = today or clock.today()
    current = periods.period_for(today).index
    start_raw = db.get_setting(conn, db.SETTING_START_PERIOD)
    chain_start = int(start_raw) if start_raw is not None else None
    start_cents = int(db.get_setting(conn, db.SETTING_START_BALANCE, "0"))
    lo = min(first, chain_start) if chain_start is not None and chain_start <= last else first
    funds = fund_starts(conn)
    # A fund's balance builds up from the period it started, so start there
    # if that's earlier than anything else asked for.
    lo = min([lo] + [start for start, _ in funds.values() if start <= last])
    hi, before = last, lo

    subs = conn.execute(
        "SELECT s.id, s.name, s.kind, s.recurring, s.due_note, s.due_day, s.active, x.name AS section, "
        "x.sort AS ssort, s.sort "
        "FROM subcategories s JOIN sections x ON x.id = s.section_id ORDER BY x.sort, s.sort, s.name").fetchall()
    plans = {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT period_index, subcategory_id, cents FROM plans WHERE period_index BETWEEN ? AND ?", (before, hi))}

    actual = defaultdict(int)           # (period, sub) -> signed cents as stored
    activity = defaultdict(int)
    uncategorized = defaultdict(lambda: [0, 0])   # period -> [spent, received]
    waiting = defaultdict(int)
    for r in conn.execute(
            "SELECT period_index, subcategory_id, cents, kind, possible_duplicate_of FROM transactions "
            "WHERE period_index BETWEEN ? AND ?", (before, hi)):
        p, sid, cents, kind, dup = r
        if dup is not None:
            waiting[p] += 1
            continue
        if kind != config.KIND_SPEND:
            continue
        if sid is None:
            if cents < 0:
                uncategorized[p][0] += -cents
            else:
                uncategorized[p][1] += cents
            continue
        actual[(p, sid)] += cents
        activity[(p, sid)] += 1
    adjustments = defaultdict(int)
    for p, sid, cents in conn.execute(
            "SELECT period_index, subcategory_id, cents FROM actual_adjustments "
            "WHERE period_index BETWEEN ? AND ?", (before, hi)):
        adjustments[(p, sid)] += cents
        activity[(p, sid)] += 1

    def amount(p, sub):
        """Spent (expenses, positive) or received (income) in period p, adjustments included."""
        raw = actual.get((p, sub["id"]), 0)
        signed = raw if sub["kind"] == "income" else -raw
        return signed + adjustments.get((p, sub["id"]), 0)

    order = db.section_order(conn)
    # Money moved by hand between funds and Amount Left (the Move / Empty
    # button), per period: None on either side means Amount Left.
    moves = defaultdict(list)
    for p, frm, to, cents in conn.execute(
            "SELECT period_index, from_id, to_id, cents FROM fund_moves WHERE period_index BETWEEN ? AND ?",
            (lo, last)):
        moves[p].append((frm, to, cents))
    rules = rollover_rules(conn)
    names = {sub["id"]: sub["name"] for sub in subs}
    by_id = {sub["id"]: sub for sub in subs}

    def is_fund(sid, p):
        f = funds.get(sid)
        return bool(f) and p >= f[0] and by_id.get(sid) is not None and by_id[sid]["kind"] == "envelope"

    out = []
    carry = None
    fund_balance = {}                   # subcategory id -> balance carried into the next period
    for p in range(lo, last + 1):
        is_open = p >= current
        # Per fund this period: [moved in, moved out, from Amount Left, to Amount Left].
        flow = defaultdict(lambda: [0, 0, 0, 0])
        for frm, to, cents in moves[p]:
            if frm is not None:
                flow[frm][1] += cents
                if to is None:
                    flow[frm][3] += cents
            if to is not None:
                flow[to][0] += cents
                if frm is None:
                    flow[to][2] += cents
        # Rollovers: once a period has ended, a source envelope's unspent plan
        # goes to its funds instead of back into Amount Left. Only from the
        # period the rule started, and only into lines that are funds by then.
        rolled = {}                     # source id -> [(target id, cents)]
        if not is_open:
            for sid, (start, targets) in rules.items():
                if p < start or sid not in by_id or is_fund(sid, p):
                    continue
                plan = plans.get((p, sid))
                leftover = (plan or 0) - amount(p, by_id[sid])
                live = [(t, pct) for t, pct in targets if is_fund(t, p)]
                if leftover <= 0 or not live:
                    continue
                total = sum(pct for _, pct in live)
                shares = _rollover_shares(leftover, [(t, pct * 100 // total) for t, pct in live])
                rolled[sid] = shares
                for t, cents in shares:
                    flow[t][0] += cents
        lines = []
        for sub in subs:
            plan = plans.get((p, sub["id"]))
            n = activity.get((p, sub["id"]), 0)
            if is_fund(sub["id"], p):
                if p == funds[sub["id"]][0]:
                    fund_balance[sub["id"]] = funds[sub["id"]][1]
                line = _fund_line(sub, plan, amount(p, sub), n, fund_balance[sub["id"]], *flow[sub["id"]])
                fund_balance[sub["id"]] = line.fund_end
                lines.append(line)       # a fund shows even with nothing this period: it holds money
                continue
            if not sub["active"] and plan is None and not n:
                continue                 # retired and nothing here: leave it out
            line = _line(sub, plan, amount(p, sub), n, is_open)
            if sub["id"] in rolled:
                # The unspent part still counts (it went to the funds), so the
                # line counts its whole plan, as it did while the period was open.
                line.rolled_to = [(names[t], c) for t, c in rolled[sub["id"]]]
                line.rolled_out = sum(c for _, c in rolled[sub["id"]])
                line.counted += line.rolled_out
                line.state = "rolled"
            lines.append(line)
        if chain_start is not None and p == chain_start:
            carry = start_cents
        s = PeriodSummary(periods.period_at(p), is_open, carry if chain_start is not None and p >= chain_start
                          else None, lines, uncategorized[p][0], uncategorized[p][1], waiting[p], order)
        if s.checking_start is not None:
            carry = s.amount_left
        if p >= first:
            out.append(s)
    return out


def summary(conn, period_index, today=None):
    return summaries(conn, period_index, period_index, today)[0]


@dataclass
class PaceOutlook:
    day: int                        # day of the period it was worked out on (1 = payday)
    to_funds: int                   # leftovers on pace to roll into funds (rollover envelopes)
    to_left: int                    # leftovers on pace to go back into Amount Left
    lines: list                     # [(name, plan, spent, projected, leftover, 'funds' | 'left')]


def pace_outlook(conn, s, today=None):
    """
    If spending in the current period keeps its pace, what will its envelopes
    leave over when it ends? Split into what rolls into funds (envelopes with
    a rollover rule) and what goes back into Amount Left (the rest). Pace =
    spent so far stretched over the whole period: $30 spent by day 3 of 14 is $140.
    Only envelopes where spending less is a choice count (config.PACE_*);
    funds keep their own leftovers, so they're left out. None for a period
    that isn't the current one, or before config.PACE_START_DAY.
    """
    today = today or clock.today()
    if not (s.period.start <= today <= s.period.end):
        return None
    day = (today - s.period.start).days + 1
    if day < config.PACE_START_DAY:
        return None
    sources = set(rollover_rules(conn))
    out = PaceOutlook(day, 0, 0, [])
    for l in s.lines:
        # Recurring charges post all at once, so a pace means nothing for them.
        if l.kind != "envelope" or l.fund or l.recurring or not l.plan:
            continue
        if l.section in config.PACE_EXCLUDE_SECTIONS or (l.section, l.name) in config.PACE_EXCLUDE_LINES:
            continue
        projected = max(0, l.actual) * s.period.days // day
        leftover = max(0, l.plan - projected)
        where = "funds" if l.subcategory_id in sources else "left"
        if where == "funds":
            out.to_funds += leftover
        else:
            out.to_left += leftover
        out.lines.append((l.name, l.plan, l.actual, projected, leftover, where))
    return out


@dataclass
class SafeToSpend:
    cents: int                      # the lowest Amount Left ahead; negative = a shortfall coming
    low: periods.Period             # the period that ends at that low point
    through: periods.Period         # the last period looked at
    this_period: bool               # the low point is the period on screen


def safe_to_spend(conn, period_index, today=None, ahead=None):
    """
    How much more can be spent from this period on before checking runs short.

    Amount Left is the cushion at the END of a period, and one period's
    shortfall (its plans exceed its paycheck) is paid for out of the one
    before. So the money that's really free is the LOWEST Amount Left from
    this period through the next few: spend more than that and some later
    period ends below zero. Negative means a shortfall is already coming.
    None when the carry-forward chain hasn't reached this period.
    """
    ahead = config.SAFE_TO_SPEND_PERIODS if ahead is None else ahead
    ss = [s for s in summaries(conn, period_index, period_index + ahead, today) if s.checking_start is not None]
    if not ss:
        return None
    low = min(ss, key=lambda s: s.amount_left)            # the earliest wins a tie
    return SafeToSpend(low.amount_left, low.period, ss[-1].period, low.period.index == period_index)
