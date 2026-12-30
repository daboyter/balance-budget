"""
periods.py: pay-period arithmetic.

A pay period runs from one payday to the day before the next. family.toml
([pay]) says when paydays are, one of two ways:

  period_days   every so many days, counted from first_payday (weekly, every
                two weeks)
  month_days    on set days of the month ([1, 15], or [25] for monthly), moved
                off the weekend if that's when the money comes

Period 0 is the one first_payday falls in; periods keep going forward from
there, and backward too (negative numbers), so history can start as far back
as you like. Pages show periods by their dates, never by index.

The index is what the database stores beside each transaction and plan, so the
schedule can't be changed once a budget has data in it.
"""

import calendar
from dataclasses import dataclass
from datetime import date, timedelta

import config

ANCHOR = config.FIRST_PAYDAY                # falls in period 0
PERIOD_DAYS = config.PERIOD_DAYS            # not used when month_days is set
MONTH_DAYS = config.MONTH_DAYS
PER_YEAR = config.PERIODS_PER_YEAR          # also how many periods back the same weeks last year are


@dataclass(frozen=True)
class Period:
    index: int          # 0 = the period ANCHOR falls in; earlier ones are negative
    start: date
    end: date           # inclusive
    month: str          # 'YYYY-MM', the month its payday belongs to: a Nov 1 paycheck paid
                        # early on Oct 30 is still November's, so monthly amounts land once a month

    @property
    def label(self):
        """'Oct 23 – Nov 5' (year left out)."""
        return f"{_short(self.start)} – {_short(self.end)}"

    @property
    def days(self):
        return (self.end - self.start).days + 1

    def contains(self, d):
        return self.start <= d <= self.end


def _short(d):
    return f"{d:%b} {d.day}"


# ── paydays on set days of the month ─────────────────────────────────────────
# These are counted by "slot": every payday since year 0 in order, so slot
# arithmetic is plain integer division. A period's index is its slot minus
# the slot ANCHOR falls in.

def _slot_payday(slot):
    """(the day the money comes, the 'YYYY-MM' it belongs to)."""
    months, which = divmod(slot, len(MONTH_DAYS))
    y, m = divmod(months, 12)
    m += 1
    d = date(y, m, min(MONTH_DAYS[which], calendar.monthrange(y, m)[1]))
    month = f"{y}-{m:02}"
    if d.weekday() >= 5 and config.WEEKEND != "same":
        d += timedelta(days=7 - d.weekday() if config.WEEKEND == "after" else 4 - d.weekday())
    return d, month


def _slot_for(d):
    """The slot whose period contains date d: the last payday on or before it."""
    slot = (d.year * 12 + d.month) * len(MONTH_DAYS)        # the first payday of NEXT month, which may come early
    while _slot_payday(slot)[0] > d:
        slot -= 1
    return slot


_ANCHOR_SLOT = _slot_for(ANCHOR) if MONTH_DAYS else None


def period_at(index):
    if MONTH_DAYS:
        start, month = _slot_payday(_ANCHOR_SLOT + index)
        return Period(index, start, _slot_payday(_ANCHOR_SLOT + index + 1)[0] - timedelta(days=1), month)
    start = ANCHOR + timedelta(days=PERIOD_DAYS * index)
    return Period(index, start, start + timedelta(days=PERIOD_DAYS - 1), f"{start:%Y-%m}")


def period_for(d):
    """The period containing date d. Floor division keeps dates before ANCHOR right."""
    if MONTH_DAYS:
        return period_at(_slot_for(d) - _ANCHOR_SLOT)
    return period_at((d - ANCHOR).days // PERIOD_DAYS)
