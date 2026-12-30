"""
periods.py: pay-period arithmetic.

Every pay period is the same number of days long. Period 0 starts on the
payday in family.toml ([pay] first_payday); periods simply keep going forward
from there, and backward too (negative numbers), so history can start as far
back as you like. Pages show periods by their dates, never by index.

The index is what the database stores beside each transaction and plan, so
the payday can't be changed once a budget has data in it.
"""

from dataclasses import dataclass
from datetime import date, timedelta

import config

ANCHOR = config.FIRST_PAYDAY      # first day of period 0
PERIOD_DAYS = config.PERIOD_DAYS


@dataclass(frozen=True)
class Period:
    index: int          # 0 = the period starting ANCHOR; earlier ones are negative
    start: date
    end: date           # inclusive

    @property
    def label(self):
        """'Oct 23 – Nov 5' (year left out)."""
        return f"{_short(self.start)} – {_short(self.end)}"

    def contains(self, d):
        return self.start <= d <= self.end


def _short(d):
    return f"{d:%b} {d.day}"


def period_at(index):
    start = ANCHOR + timedelta(days=PERIOD_DAYS * index)
    return Period(index, start, start + timedelta(days=PERIOD_DAYS - 1))


def period_for(d):
    """The period containing date d. Floor division keeps dates before ANCHOR right."""
    return period_at((d - ANCHOR).days // PERIOD_DAYS)
