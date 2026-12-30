"""
ledger.py: is this incoming transaction new, or one we already have?

Two matching problems, both answered by classify():

  1. dedupe:   is this bank/pending/typed item already in the database?
  2. upgrade:  is this posted bank item the settled version of a pending
               or typed row? (Then that row is updated, not duplicated.)

Nothing here touches the database; it works on plain Python objects so it
can be tested on its own. store.py loads rows into `Existing` objects and
acts on the answer.

Ground rules:
  - Amounts are signed cents, so a purchase never matches a deposit.
  - Matching happens within one account: checking rows never match card rows.
  - A "Posted" line from the pending paste (no bank id yet) is upgraded by
    the QFX like a pending one, instead of becoming a question.
"""

from dataclasses import dataclass
from datetime import date
from typing import Optional

import config
from merchants import normalize, same_merchant
from money import pct_of


@dataclass
class Incoming:
    """
    A transaction arriving from outside: a QFX line, a pending-paste line, a
    Quick Add entry. `cents` is signed: negative = money out.
    """
    date: date
    description: str                     # raw text from the source
    cents: int
    source: str                          # config.SOURCE_*
    fitid: Optional[str] = None
    memo: str = ""
    status: str = config.STATUS_POSTED
    balance_after_cents: Optional[int] = None   # running balance from the pending paste

    @property
    def is_credit(self):
        return self.cents > 0

    @property
    def spend(self):
        return abs(self.cents)


@dataclass
class Existing:
    """The parts of a stored transaction that matching needs (store.py builds these)."""
    id: int
    date: date
    merchant: str
    cents: int
    status: str
    source: str
    fitid: str = ""
    bank_description: str = ""
    subcategory: str = ""                # name, for the restaurant tip rule

    def names_match(self, description):
        """Does `description` plausibly name this row's merchant? Checks the friendly name AND the raw bank text."""
        return same_merchant(self.merchant, description) or \
            (bool(self.bank_description) and same_merchant(self.bank_description, description))

    @property
    def is_restaurant(self):
        return self.subcategory in config.RESTAURANT_SUBCATEGORIES

    @property
    def awaiting_bank(self):
        """Pending, or a 'Posted' paste line the QFX hasn't confirmed yet: the bank file should upgrade it."""
        return self.status == config.STATUS_PENDING or \
            (self.source == config.SOURCE_PENDING and not self.fitid)


@dataclass
class Match:
    kind: str                            # 'duplicate' | 'upgrade' | 'pending-update' | 'uncertain' | 'new'
    existing: Optional[Existing] = None
    reason: str = ""


def _same_direction(a, b):
    return (a < 0) == (b < 0)


def _with_tip(base_cents):
    """The most a restaurant charge may grow from pending to posted (the tip)."""
    return base_cents + pct_of(base_cents, config.RESTAURANT_TIP_TOLERANCE)


def classify(inc, rows, already_claimed=()):
    """
    Decide what an incoming item is, compared with the stored rows of the
    same account. `already_claimed` holds ids that an earlier item in the
    same import already matched, so two posted charges can't both upgrade one
    pending row.

    Checks, first hit wins:
      1. bank id already stored             -> duplicate
      2. the same pending item pasted again -> duplicate (or, for a restaurant
         now showing the tip, pending-update: same row, new amount)
      3. a pending/paste row it settles     -> upgrade
      4. a typed row it confirms            -> upgrade
      5. exact twin with no bank id         -> duplicate (CSV re-import)
      6. same amount within a few days      -> uncertain (ask in Review)
      7. otherwise                          -> new
    """
    spend = inc.spend

    # 1. The bank's id is authoritative.
    if inc.fitid:
        for t in rows:
            if t.fitid and t.fitid == inc.fitid:
                return Match("duplicate", t, "bank id already stored")

    # 2. A pending item pasted again is the same item, whether it is still
    #    pending or a QFX has upgraded it in between (the bank keeps showing
    #    it for a day or two).
    #    Two real charges can look alike (two $9.99 Apple subscriptions a few
    #    days apart, or on one day), so an exact-amount repeat must be within
    #    a day of the stored row and not a row this import already matched.
    if inc.source == config.SOURCE_PENDING:
        for t in rows:
            if t.id in already_claimed:
                continue
            days = abs((t.date - inc.date).days)
            if days > config.PENDING_MATCH_WINDOW_DAYS:
                continue
            if not (_same_direction(t.cents, inc.cents) and t.names_match(inc.description)):
                continue
            if abs(t.cents) == spend:
                if days <= 1:
                    return Match("duplicate", t, "pending item already stored")
                continue
            if t.status == config.STATUS_POSTED and t.is_restaurant and spend < abs(t.cents) <= _with_tip(spend):
                return Match("duplicate", t, "pending restaurant item already posted with tip")
            # Still pending, but the bank now shows it with the tip added (and
            # often the next day's date): the same charge, a bigger amount.
            if t.awaiting_bank and t.is_restaurant and t.id not in already_claimed \
                    and abs(t.cents) < spend <= _with_tip(abs(t.cents)):
                return Match("pending-update", t, f"pending restaurant charge now shows the tip "
                                                  f"(+{(spend - abs(t.cents)) / 100:.2f})")

    # 3-6 only consider rows close in date, nearest first.
    window = max(config.DEDUPE_DATE_WINDOW_DAYS, config.PENDING_MATCH_WINDOW_DAYS)
    candidates = sorted(
        ((abs((t.date - inc.date).days), t) for t in rows
         if t.id not in already_claimed and _same_direction(t.cents, inc.cents)),
        key=lambda x: x[0])
    candidates = [(d, t) for d, t in candidates if d <= window]

    if inc.source == config.SOURCE_BANK:
        # 3. Posted bank item settling a pending (or pasted-as-posted) row.
        for days, t in candidates:
            if not t.awaiting_bank or days > config.PENDING_MATCH_WINDOW_DAYS:
                continue
            if not t.names_match(inc.description):
                continue
            if abs(t.cents) == spend:
                return Match("upgrade", t, "pending item posted")
            if t.is_restaurant and abs(t.cents) < spend <= _with_tip(abs(t.cents)):
                return Match("upgrade", t, f"pending restaurant item posted with tip "
                                           f"(+{(spend - abs(t.cents)) / 100:.2f})")
            # Same merchant, amount off in a non-tip way: a person decides.
            return Match("uncertain", t, f"pending {t.merchant} {abs(t.cents) / 100:.2f} "
                                         f"vs posted {spend / 100:.2f}")

        # 4. Bank item confirming something typed in by hand.
        for days, t in candidates:
            if t.status != config.STATUS_MANUAL or days > config.DEDUPE_DATE_WINDOW_DAYS:
                continue
            if abs(t.cents) == spend:
                # Typed rows often have friendly names ("Aldi"): accept on amount
                # and date when the name is plausible or it's the same/next day.
                if t.names_match(inc.description) or days <= 1:
                    return Match("upgrade", t, "matches a typed entry")
                return Match("uncertain", t, f"typed '{t.merchant}' {spend / 100:.2f} on {t.date} "
                                             f"vs bank '{inc.description}'")

    # 5. Exact twin with no bank id on at least one side (e.g. a CSV re-import).
    for days, t in candidates:
        if days == 0 and abs(t.cents) == spend and t.names_match(inc.description):
            if not (inc.fitid and t.fitid):
                return Match("duplicate", t, "same date, merchant and amount already stored")

    # 6. Same amount, close date, different-looking merchant: ask.
    for days, t in candidates:
        if days <= config.DEDUPE_DATE_WINDOW_DAYS and abs(t.cents) == spend and not t.fitid:
            return Match("uncertain", t, f"same amount as '{t.merchant}' on {t.date}")

    return Match("new")


class History:
    """
    "How did we categorize this merchant last time?" Over two years of
    history a plain search would compare every new transaction with every
    old one, so rows are grouped by their first identifying word (which
    same_merchant requires to agree anyway).
    """

    def __init__(self, rows):
        # rows: (date, merchant, bank_description, subcategory_id, is_income), categorized ones only
        self._by_word = {}
        for r in rows:
            for text in {r[1], r[2] or ""}:
                t = normalize(text).split()
                if t:
                    self._by_word.setdefault(t[0], []).append(r)

    def latest(self, description, income):
        """The most recent categorized row naming this merchant, on the same side (income or not)."""
        t = normalize(description).split()
        if not t or config.NO_HISTORY_WORDS & set(t):
            return None
        best = None
        for r in self._by_word.get(t[0], ()):
            if r[4] != income:
                continue
            if same_merchant(r[1], description) or (r[2] and same_merchant(r[2], description)):
                if best is None or r[0] > best[0]:
                    best = r
        return best


def stale_pending(rows, today):
    """Pending rows old enough that they probably never posted."""
    return [t for t in rows
            if t.status == config.STATUS_PENDING and (today - t.date).days > config.PENDING_STALE_DAYS]
