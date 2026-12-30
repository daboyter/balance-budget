"""
pending.py: read the transaction list copied off the bank's website.

The paste comes out as groups of lines per transaction:

    DAIRY QUEEN #12345        <- merchant
    Pending                   <- status  ("Pending" or "Posted")
    Sep 4                     <- date, no year
    $29.23                    <- amount (purchases positive; deposits may show "+$50.00")
    $1,000.00                 <- running balance after this item (sometimes missing)

The list is newest-first, so the FIRST balance line is the current balance.

Real pastes are messy: blank lines, a header row, a trailing "Load more", a
status that isn't Pending/Posted. So instead of counting to five, the parser
walks the lines anchored on the status line, the one line that's always
recognizable.

The pending paste always comes from the checking account's page. A list laid
out some other way is read by pastelayout.py, once somebody has shown Balance
what its parts are.
"""

import clock
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

import config
from ledger import Incoming
from money import parse_cents

_STATUS_WORDS = {"pending": config.STATUS_PENDING, "posted": config.STATUS_POSTED}
_MONEY_RE = re.compile(r"^[+\-]?\$?\s?\(?[\d,]+(?:\.\d{1,2})?\)?$")


@dataclass
class PendingPaste:
    items: list                          # Incoming, oldest first
    current_balance_cents: Optional[int]
    skipped_lines: list                  # anything we couldn't place, for the report


def parse_date_no_year(text, today):
    """
    'Sep 4' -> the most recent Sep 4 that is not more than a few days in the
    future (banks show scheduled transfers dated a few days ahead).
    'Sep 4, 2026' works too. Handles the year boundary: a 'Dec 30' pasted on
    Jan 2 is last year; a 'Jan 2' pasted on Dec 30 is next year.
    """
    text = text.strip()
    if "," in text or re.search(r"\d{4}$", text):
        for f in ("%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y"):
            try:
                return datetime.strptime(text, f).date()
            except ValueError:
                pass
        raise ValueError(f"bad date {text!r}")
    md = None
    for f in ("%b %d %Y", "%B %d %Y"):
        try:
            md = datetime.strptime(f"{text} 2000", f)     # 2000 is a leap year, so 'Feb 29' parses
            break
        except ValueError:
            pass
    if md is None:
        raise ValueError(f"bad date {text!r}")
    ahead = timedelta(days=config.PENDING_FUTURE_DAYS)
    for year in range(today.year + 1, today.year - 5, -1):   # far enough back to reach a Feb 29
        try:
            candidate = date(year, md.month, md.day)
        except ValueError:                                     # Feb 29 in a non-leap year
            continue
        if candidate <= today + ahead:
            return candidate
    raise ValueError(f"bad date {text!r}")


def parse_pending_text(text, today=None):
    today = today or clock.today()
    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    items, skipped, balances = [], [], []

    i = 0
    while i < len(lines):
        status_key = lines[i].lower()
        if status_key in _STATUS_WORDS and i >= 1:
            merchant = lines[i - 1]
            status = _STATUS_WORDS[status_key]
            try:
                d = parse_date_no_year(lines[i + 1], today)
                raw_amt = lines[i + 2].strip()
                cents = abs(parse_cents(raw_amt))
                # The bank prints purchases as plain positive numbers and deposits
                # with a leading '+'. Make the sign explicit.
                signed = cents if raw_amt.startswith("+") else -cents
                balance, consumed = None, 3
                if i + 3 < len(lines) and _MONEY_RE.match(lines[i + 3]) \
                        and lines[i + 3].lower() not in _STATUS_WORDS:
                    balance, consumed = parse_cents(lines[i + 3]), 4
                items.append(Incoming(
                    date=d, description=merchant, cents=signed,
                    source=config.SOURCE_PENDING, status=status, balance_after_cents=balance,
                ))
                if balance is not None:
                    balances.append(balance)
                i += 1 + consumed
                continue
            except (ValueError, IndexError) as e:
                skipped.append(f"{merchant} / {lines[i]}: {e}")
                i += 1
                continue
        i += 1

    # Use the running balance to get the sign right whatever the bank printed:
    # the list is newest-first, so balance[i] - balance[i+1] is item i's effect.
    # A deposit shows up as the balance going up.
    for a, b in zip(items, items[1:]):
        if a.balance_after_cents is not None and b.balance_after_cents is not None:
            delta = a.balance_after_cents - b.balance_after_cents
            if abs(delta) == abs(a.cents):
                a.cents = abs(a.cents) if delta > 0 else -abs(a.cents)

    current = balances[0] if balances else None
    items.reverse()                      # oldest first, nicer for reports
    return PendingPaste(items=items, current_balance_cents=current, skipped_lines=skipped)
