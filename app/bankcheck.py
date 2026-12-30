"""
bankcheck.py: does Balance agree with the bank about what's in checking?

Every bank file (its <LEDGERBAL>) and every pending paste (the balance on
its first line) tells Balance how much the bank says is in checking. The
importer keeps that figure in `balance_snapshots`. This file adds up what
Balance's own records say should be there at the same moment and compares
the two. A gap means something is missing, doubled or the wrong amount:
a charge that never got imported, a pending charge that dropped off at the
bank but is still here, a typed entry the bank never saw, a deleted row.

What "Balance's records" means here, for one account:

  the carry-forward starting balance (settings; manage.py set-start)
  + every row the bank itself reported, dated from the start of that period
    up to the snapshot:
      - posted rows, for a bank file (its ledger balance leaves out pending)
      - posted and pending rows, for a pending paste (the website's balance
        already has the pending charges taken out)
    A split or spread charge is counted once, as the bank's own line (the
    parent); its pieces are budget bookkeeping and are left out, unless a
    piece is itself a bank line (a payment that posted, with its own bank id).
    Rows waiting as a possible duplicate are left out, as everywhere else.
    Typed entries the bank hasn't confirmed yet are left out: the bank
    doesn't know about them either.

Rows from before the starting period are left out, because the starting
balance already has them in it. That's normal: a first download reaches back
a month or more, and older history can be imported any time. With no starting
balance set, every row counts.

This is deliberately NOT Amount Left. Amount Left also counts plans that
haven't happened yet and the credit card's purchases, so it is never equal
to checking in the middle of a period. This check is about the records
being right; Amount Left is about the budget.

Only the latest snapshot is checked: the latest by the bank's date, so
importing an old file after a new one changes nothing. Older ones can't be checked after the
fact: a charge dated before a snapshot may have posted after it, so the
records "then" can't be rebuilt exactly.

Only checking is checked for now. A card's download usually starts with
something already owed, so the card would need its own opening balance before
it could be checked the same way.
"""

from dataclasses import dataclass
from datetime import date
from typing import Optional

import config
import db
import periods
from money import fmt


@dataclass
class BankCheck:
    account: str
    as_of: str                  # when the bank said it: 'YYYY-MM-DD' or with a time
    source: str                 # 'bank-file' or 'pending-paste'
    bank_cents: int             # what the bank said
    balance_cents: int          # what Balance's records add up to at that moment
    pending_counted: int        # how many pending rows went into balance_cents (pending paste only)

    @property
    def diff_cents(self):
        """Bank minus Balance: positive = the bank has more than Balance thinks."""
        return self.bank_cents - self.balance_cents

    @property
    def level(self):
        """
        'match' within a few dollars (nothing to do), 'close' a bit more
        (worth a glance), 'off' past the point where it's worth finding out
        why (config.BANK_CHECK_* has the limits).
        """
        gap = abs(self.diff_cents)
        if gap <= config.BANK_CHECK_MATCH_CENTS:
            return "match"
        if gap < config.BANK_CHECK_OFF_CENTS:
            return "close"
        return "off"

    @property
    def date(self):
        return self.as_of[:10]

    @property
    def short_date(self):
        """'Nov 12', for the page."""
        d = date.fromisoformat(self.date)
        return f"{d:%b} {d.day}"

    @property
    def source_label(self):
        return "bank download" if self.source == "bank-file" else "pending list"

    def explain(self):
        """One sentence for a person, saying which way the gap goes."""
        if self.diff_cents == 0:
            return "Balance matches the bank to the cent."
        gap = fmt(abs(self.diff_cents))
        if self.diff_cents > 0:
            return (f"The bank has {gap} more than Balance's records: something Balance counts as money out "
                    f"isn't at the bank (a pending charge that dropped off, a doubled row), or a deposit "
                    f"or refund is missing here.")
        return (f"Balance's records have {gap} more than the bank: a charge at the bank is missing here, "
                f"or one here is the wrong amount.")

    def as_json(self):
        return {"account": self.account, "as_of": self.as_of, "from": self.source_label,
                "bank": {"cents": self.bank_cents, "text": fmt(self.bank_cents)},
                "balance_records": {"cents": self.balance_cents, "text": fmt(self.balance_cents)},
                "difference": {"cents": self.diff_cents, "text": fmt(self.diff_cents)},
                "level": self.level, "explain": self.explain()}


def check(conn, account=config.ACCOUNT_CHECKING) -> Optional[BankCheck]:
    """
    The latest bank balance for `account` against Balance's records. None if
    the bank never gave one, or only gave one from before the starting
    balance: there's nothing to compare that with.
    """
    acct = db.account_id(conn, account)
    snap = conn.execute("SELECT * FROM balance_snapshots WHERE account_id = ? "
                        "ORDER BY substr(as_of, 1, 10) DESC, id DESC LIMIT 1",
                        (acct,)).fetchone()
    if snap is None:
        return None
    start, since = 0, ""                     # every date sorts after ""
    if account == config.ACCOUNT_CHECKING:
        start = int(db.get_setting(conn, db.SETTING_START_BALANCE, "0") or 0)
        first = db.get_setting(conn, db.SETTING_START_PERIOD)
        if first is not None:
            since = periods.period_at(int(first)).start.isoformat()
            if snap["as_of"][:10] < since:
                return None
    statuses = [config.STATUS_POSTED]
    if snap["source"] == "pending-paste":
        statuses.append(config.STATUS_PENDING)
    marks = ",".join("?" * len(statuses))
    row = conn.execute(
        f"SELECT COALESCE(SUM(cents), 0) AS cents, "
        f"       COALESCE(SUM(status = ?), 0) AS pending "
        f"FROM transactions "
        f"WHERE account_id = ? AND date >= ? AND date <= ? AND status IN ({marks}) "
        f"  AND possible_duplicate_of IS NULL "
        f"  AND (parent_id IS NULL OR (fitid IS NOT NULL AND fitid != ''))",
        (config.STATUS_PENDING, acct, since, snap["as_of"][:10], *statuses)).fetchone()
    return BankCheck(account=account, as_of=snap["as_of"], source=snap["source"], bank_cents=snap["cents"],
                     balance_cents=start + row["cents"], pending_counted=row["pending"])
