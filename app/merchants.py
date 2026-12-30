"""
merchants.py: making sense of merchant names.

Two jobs:

  normalize / same_merchant
      Bank descriptions are noisy: "SQ *JAVA HUT  SPRINGFIELD IL", "DAIRY QUEEN
      #12345", "RECURRING CLOUDBOX PHOTO SUB". The pending paste and the
      posted QFX often describe the SAME purchase with different suffixes.
      normalize() strips the noise down to the words that identify the
      business; same_merchant() compares two of those.

  MerchantMap
      The family's rules: bank text contains a pattern -> category. Longest
      matching pattern wins, so "state farm billg" beats "state farm".

      A rule may add conditions, for merchants that bill several different
      things under one name (every App Store subscription is
      "APPLE.COM/BILL"):

          apple.com | $14.95 | day 1     -> only $14.95 charges near the 1st
          apple.com | $0.99              -> only $0.99 charges

      A rule whose conditions all hold beats any rule without conditions.
      When the amount or date isn't known (a typed store name), conditional
      rules don't match and the plain rule applies.

Amounts are cents. Rules live in the merchant_rules table.
"""

import calendar
import re
from dataclasses import dataclass
from datetime import date as _date
from typing import Optional

import config
from money import fmt, parse_cents

# Processor prefixes and generic words that carry no identity.
_PREFIXES = re.compile(r"^(sq\s*\*|tst\*|pp\*|paypal\s*\*|cke\s*\*?|sp\s+|recurring\s+|pos\s+|debit\s+card\s+purchase\s+"
                       r"|purchase\s+authorized\s+on\s+\d{2}/\d{2}\s+)", re.I)
_STORE_NUMBER = re.compile(r"#\s*\d+")
_LONG_DIGITS = re.compile(r"\b\d{3,}\b")
_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY",
    "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND",
    "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
}
_NOISE_WORDS = {"THE", "INC", "LLC", "CO", "CORP", "STORE", "SUB", "SUBSCRIPTION", "PAYMENT", "PMT",
                "ONLINE", "COM", "WWW"}


def normalize(text):
    """
    'SQ *JAVA HUT  SPRINGFIELD IL'       -> 'JAVA HUT'
    'DAIRY QUEEN #12345 SPRINGFIELD IL' -> 'DAIRY QUEEN'
    """
    s = (text or "").strip()
    s = _PREFIXES.sub("", s)
    s = _STORE_NUMBER.sub(" ", s)
    s = _LONG_DIGITS.sub(" ", s)
    s = s.replace("'", "")                          # CASEY'S == CASEYS
    s = re.sub(r"[^A-Za-z0-9& ]+", " ", s)        # other punctuation -> space
    words = [w.upper() for w in s.split() if w]
    # Drop a trailing "CITY ST" pair: if the last word is a state code, drop it and the word before.
    if len(words) >= 3 and words[-1] in _STATES:
        words = words[:-2]
    return " ".join(w for w in words if w not in _NOISE_WORDS)


def tokens(text):
    return normalize(text).split()


def same_merchant(a, b):
    """
    True when two descriptions plausibly name the same business: after
    normalizing, the shorter word list is the start of the longer one, or
    the first two words match. Catches 'WM SUPERCENTER' vs 'WM SUPERCENTER
    #100 SPRINGFIELD IL' without matching 'DOLLAR TREE' to 'DOLLAR GENERAL'.
    """
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return False
    if ta[0] != tb[0] and not (ta[0].startswith(tb[0]) or tb[0].startswith(ta[0])):
        return False
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if long_[:len(short)] == short:
        return True
    if len(short) >= 2 and short[:2] == long_[:2]:
        return True
    # Banks split or join words differently ("ROSE S" in the download, "ROSES
    # GARDEN GRILL" in the pending list): compare with the spaces taken out.
    a, b = "".join(short), "".join(long_)
    return len(a) >= 5 and b.startswith(a)


def suggest_pattern(description):
    """A sensible default rule pattern for an unknown merchant: its first three identifying words."""
    t = tokens(description)
    return " ".join(t[:3]).lower() if t else (description or "").lower().strip()


# ── the Merchant Map ─────────────────────────────────────────────────────────

@dataclass
class Rule:
    pattern: str                            # lowercase substring
    action: str = config.RULE_CATEGORIZE    # categorize / transfer / ignore
    subcategory_id: Optional[int] = None
    display: str = ""                       # friendly merchant name ("Walmart", "Music App")
    notes: str = ""
    amount_cents: Optional[int] = None      # "| $14.95": only charges of exactly this size
    day: Optional[int] = None               # "| day 1": only charges near this day of the month
    id: Optional[int] = None                # merchant_rules.id

    @property
    def conditional(self):
        return self.amount_cents is not None or self.day is not None

    @property
    def text(self):
        """The rule as people write it: 'apple.com | $14.95 | day 1'."""
        parts = [self.pattern]
        if self.amount_cents is not None:
            parts.append(fmt(self.amount_cents))
        if self.day is not None:
            parts.append(f"day {self.day}")
        return " | ".join(parts)

    def conditions_hold(self, cents, on):
        if self.amount_cents is not None:
            if cents is None or abs(cents) != self.amount_cents:
                return False
        if self.day is not None:
            if on is None or not _near_day(on, self.day):
                return False
        return True


_AMOUNT_COND = re.compile(r"^\$?\s*(\d+(?:\.\d{1,2})?)$")
_DAY_COND = re.compile(r"^day\s*(\d{1,2})(?:st|nd|rd|th)?$", re.I)


def parse_pattern(text):
    """
    'Apple.com | $14.95 | day 1' -> ('apple.com', 1495, 1).
    A condition it doesn't understand raises ValueError, rather than being
    silently dropped and making the rule match more than intended.
    """
    parts = [p.strip() for p in str(text).split("|")]
    pattern, amount, day = parts[0].lower(), None, None
    for cond in parts[1:]:
        if not cond:
            continue
        m = _DAY_COND.match(cond)
        if m and 1 <= int(m.group(1)) <= 31:
            day = int(m.group(1))
            continue
        m = _AMOUNT_COND.match(cond)
        if m:
            amount = parse_cents(m.group(1))
            continue
        raise ValueError(f"rule {text!r}: don't understand {cond!r} (use '$12.34' or 'day 15')")
    if not pattern:
        raise ValueError(f"rule {text!r}: the part before the first | can't be empty")
    return pattern, amount, day


def _near_day(on, day):
    """Is `on` within RULE_DAY_EARLY before / RULE_DAY_LATE after day `day` of a month, across month ends?"""
    for y, m in ((on.year, on.month), _prev_month(on.year, on.month), _next_month(on.year, on.month)):
        target = _date(y, m, min(day, calendar.monthrange(y, m)[1]))
        if -config.RULE_DAY_EARLY <= (on - target).days <= config.RULE_DAY_LATE:
            return True
    return False


def _prev_month(y, m):
    return (y - 1, 12) if m == 1 else (y, m - 1)


def _next_month(y, m):
    return (y + 1, 1) if m == 12 else (y, m + 1)


class MerchantMap:
    def __init__(self, rules):
        self.rules = list(rules)

    @classmethod
    def load(cls, conn):
        return cls(Rule(pattern=r["pattern"], action=r["action"], subcategory_id=r["subcategory_id"],
                        display=r["display"] or "", notes=r["notes"] or "",
                        amount_cents=r["amount_cents"], day=r["day"], id=r["id"])
                   for r in conn.execute("SELECT * FROM merchant_rules"))

    def match(self, description, cents=None, on=None):
        """
        Among rules whose pattern appears in the (lowercased) description and
        whose conditions hold: conditional rules first, then the one with more
        conditions, then the longest pattern.
        """
        # Patterns are matched against the raw text ("wm supercenter", "apple.com",
        # rules written by hand) and against its normalized form ("caseys", "wal mart",
        # the way rules saved from a page are written), so either kind matches.
        d = (description or "").lower()
        n = normalize(description).lower()
        best, best_key = None, None
        for rule in self.rules:
            if rule.pattern and (rule.pattern in d or rule.pattern in n) and rule.conditions_hold(cents, on):
                key = (rule.conditional, (rule.amount_cents is not None) + (rule.day is not None),
                       len(rule.pattern))
                if best is None or key > best_key:
                    best, best_key = rule, key
        return best
