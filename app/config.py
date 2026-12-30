"""
config.py: the budget's fixed vocabulary and matching tolerances, in one place.

Two kinds of values live here:

  - Household settings (pay periods, section names, the credit card's name and
    payment wording...). They're read from family.toml, never typed in here:
    first the defaults in app/family.toml, then your own copy on top of them.
    Your copy is the file BALANCE_CONFIG names, or else family.toml in the
    same folder as the database.
  - Everything else: status words and matching tolerances that suit most
    households. Change those here if yours differs.
"""

import os
import pathlib
from dataclasses import dataclass
from datetime import date

try:
    import tomllib                      # Python 3.11 and later
except ModuleNotFoundError:
    import tomli as tomllib             # the same reader for older Pythons (requirements.txt)

DEFAULTS_FILE = pathlib.Path(__file__).resolve().parent / "family.toml"
DB_PATH = pathlib.Path(os.environ.get(
    "BALANCE_DB", pathlib.Path.home() / ".local/share/balance-budget/balance.db"))
FAMILY_FILE = pathlib.Path(os.environ.get("BALANCE_CONFIG", DB_PATH.parent / "family.toml"))


class ConfigError(ValueError):
    """family.toml has a value Balance can't use; the message says which."""


def _load():
    """The defaults, with each table of the household's own family.toml laid over them."""
    out = tomllib.loads(DEFAULTS_FILE.read_text(encoding="utf-8"))
    if FAMILY_FILE.exists():
        try:
            mine = tomllib.loads(FAMILY_FILE.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{FAMILY_FILE} can't be read: {e}") from None
        for table, values in mine.items():
            # The starter lists are replaced whole; other tables merge key by key.
            if table.startswith("starter_") or table not in out:
                out[table] = values
            else:
                out[table].update(values)
    return out


FAMILY = _load()

# ── pay periods (periods.py does the arithmetic) ─────────────────────────────

FIRST_PAYDAY = FAMILY["pay"]["first_payday"]
PERIOD_DAYS = FAMILY["pay"]["period_days"]
if type(FIRST_PAYDAY) is not date:
    raise ConfigError("[pay] first_payday must be a plain date like 2026-01-09, without quotes")
if type(PERIOD_DAYS) is not int or not 7 <= PERIOD_DAYS <= 28:
    raise ConfigError("[pay] period_days must be a whole number of days from 7 to 28")
# Paid on set days of the month ([1, 15], or [25]): then period_days isn't used.
MONTH_DAYS = FAMILY["pay"]["month_days"]
WEEKEND = FAMILY["pay"]["weekend"]
if not isinstance(MONTH_DAYS, list) or len(MONTH_DAYS) > 2 \
        or any(type(d) is not int or not 1 <= d <= 31 for d in MONTH_DAYS):
    raise ConfigError("[pay] month_days must be one or two days of the month, like [1, 15] or [25]")
MONTH_DAYS = sorted(MONTH_DAYS)
# Two paydays need a week between them, counting around the end of a 28-day month too.
if len(MONTH_DAYS) == 2 and not (min(MONTH_DAYS[1], 28) - MONTH_DAYS[0] >= 7
                                 and MONTH_DAYS[0] + 28 - min(MONTH_DAYS[1], 28) >= 7):
    raise ConfigError("[pay] month_days are too close together; leave at least a week between them")
if WEEKEND not in ("before", "after", "same"):
    raise ConfigError('[pay] weekend must be "before", "after" or "same"')
PERIODS_PER_YEAR = 12 * len(MONTH_DAYS) or round(365 / PERIOD_DAYS)

# ── sections ─────────────────────────────────────────────────────────────────
# The expense groups in display order, plus the income pseudo-section. This is
# only the starting set: the lines inside them, and sections added later, are
# rows in the database (db.py), because a family adds and renames those.

SECTION_INCOME = "INCOME"
SECTIONS = list(FAMILY["budget"]["sections"])

# Income rows. "Checking" isn't one: it's calculated (the previous period's
# Amount Left), see budget.py.
INCOME_SUBCATEGORIES = list(FAMILY["income"]["lines"])

# The phone-entry groups. Quick Add offers these; a budget line may belong to one.
DETAIL_GROUPS = ["Groceries", "Gas", "Restaurant", "Other"]

# ── accounts ─────────────────────────────────────────────────────────────────
# Which bank account a transaction came from. Only a name and a kind are
# kept, never an account number: a QFX file says whether it's a bank or a
# credit card statement, which is enough to tell checking from a card. With
# more than one card, whoever uploads a file says which card it's from.

ACCOUNT_CHECKING = "Checking"


@dataclass(frozen=True)
class Card:
    """
    One credit card. The patterns are how its payment looks on each side
    (lowercase text the bank uses): in checking it's the money leaving, on the
    card it's the credit that pays the balance down.
    importer.pair_card_payments matches them up.
    """
    name: str
    in_checking: tuple
    on_card: tuple


def _cards():
    first = FAMILY["card"]
    others = FAMILY.get("another_card", [])
    if not isinstance(others, list):
        raise ConfigError("[[another_card]] needs two square brackets on each side")
    out = []
    for c in [first] + others:
        name = c.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("every [[another_card]] needs a name")
        if name.lower() in [ACCOUNT_CHECKING.lower()] + [o.name.lower() for o in out]:
            raise ConfigError(f"two accounts are called {name!r}; give each card its own name")
        words = {}
        for key in ("payment_in_checking", "payment_on_card"):
            words[key] = c.get(key, first[key] if key == "payment_on_card" else None)
            if not isinstance(words[key], list) or not all(isinstance(p, str) and p.strip() for p in words[key]):
                raise ConfigError(f'{name}: {key} must be a list of your bank\'s wording, like ["card autopay"]')
        out.append(Card(name, *(tuple(p.lower() for p in words[k]) for k in ("payment_in_checking", "payment_on_card"))))
    return out


CARDS = _cards()
ACCOUNTS = [(ACCOUNT_CHECKING, "checking")] + [(c.name, "credit_card") for c in CARDS]
CARD_PAYMENT_EARLY_DAYS = 5        # the card may post the credit up to this many days before checking...
CARD_PAYMENT_LATE_DAYS = 7         # ...or this many days after
# A checking payment with no card-side credit (it paid for purchases from
# before the card download starts) stays an expense here, so it still counts.
CARD_UNPAIRED_PAYMENT = tuple(FAMILY["card"]["unmatched_payment"])

# Words that make a bank description too generic to learn from: every paper
# check reads the same, whatever it paid for. The importer never categorizes
# these by "how was it categorized last time"; a rule or a person has to.
NO_HISTORY_WORDS = {"CHECK"}

# One-time lines Trends leaves out of its charts.
ONE_OFFS = {tuple(pair) for pair in FAMILY["trends"]["one_offs"]}

# Lines the code looks up by name. The Budget lines page won't rename or move
# these, or rename their sections, so that keeps working.
PROTECTED_LINES = {CARD_UNPAIRED_PAYMENT} | ONE_OFFS

# The Outlook page's what-if lines: [(name, cents a month)], when they start
# ("YYYY-MM", or "" for next month), and lines that already count toward them.
WHAT_IFS = [(name, round(dollars * 100)) for name, dollars in FAMILY["outlook"]["what_ifs"]][:2]
WHAT_IF_START = FAMILY["outlook"]["what_if_start"]
WHAT_IF_LINES = {tuple(pair) for pair in FAMILY["outlook"]["what_if_lines"]}

# ── transaction vocabulary ───────────────────────────────────────────────────

STATUS_POSTED = "posted"      # the bank has it
STATUS_PENDING = "pending"    # seen in the pending paste, not posted yet
STATUS_MANUAL = "manual"      # typed in (Quick Add, chat); waits for the bank to confirm it

SOURCE_BANK = "bank"                  # QFX / OFX / CSV download
SOURCE_PENDING = "pending-paste"      # the bank website's pending list
SOURCE_QUICK_ADD = "quick-add"        # typed on a phone
SOURCE_CHAT = "chat"                  # typed through an AI assistant (the API)
SOURCE_SPLIT = "split"                # one piece of a charge split between budget lines
SOURCE_PLAN = "payment-plan"          # one payment of a charge being paid off over time

# What a transaction counts as. A transfer moves money between your own
# accounts (a card payment from checking); counting it would
# double-count the card purchases it pays for. Ignored rows are kept for the
# record but count nowhere (a refund you've already netted, a test charge).
KIND_SPEND = "spend"          # counts toward its subcategory (or Uncategorized)
KIND_TRANSFER = "transfer"
KIND_IGNORE = "ignore"

# What a Merchant Map rule does when it matches.
RULE_CATEGORIZE = "categorize"
RULE_TRANSFER = "transfer"
RULE_IGNORE = "ignore"

# How many pay periods past the one on screen "safe to spend" looks at. Plans
# thin out further ahead (and a far-off dip is a guess), so it stops at about
# two months.
SAFE_TO_SPEND_PERIODS = max(2, round(PERIODS_PER_YEAR / 6.5))     # every two weeks: 4

# Heading colors (static/style.css, ".acc-*"): each section's sub-card on the
# period page gets its own, so they're easy to tell apart at a glance. Keyed
# by name; a section added later without one gets a color from its name.
SECTION_ACCENTS = {
    "FOOD": "green", "ADULTS": "blue", "CHILDREN": "pink", "TRANSPORTATION": "amber", "HOUSING": "brown",
    "HEALTH + MEDICAL": "teal", "FUN + SUBSCRIPTIONS": "purple", "EVENTS + HOLIDAYS": "orange", "PETS": "olive",
    "SAVE + INVEST": "green", "UTILITIES": "blue", "GIVE": "pink", "DEBT": "amber",
}
ACCENTS = ["green", "blue", "pink", "amber", "brown", "teal", "purple", "orange", "olive"]

# The "on pace" lines on the period page (budget.pace_outlook): what this
# period's envelopes would leave over if spending kept its pace. Only the
# envelopes where spending less is a choice count, so
# family.toml leaves some sections and lines out: needs, bulk buys, and rare
# big charges that make a pace meaningless. Bills, income and funds never count.
PACE_START_DAY = 3                 # day 1 and 2 of a period are too early to call a pace
PACE_EXCLUDE_SECTIONS = set(FAMILY["pace"]["leave_out_sections"])
PACE_EXCLUDE_LINES = {tuple(pair) for pair in FAMILY["pace"]["leave_out_lines"]}

# The bank check (bankcheck.py): the bank's checking balance against what
# Balance's records add up to. Within a few dollars is fine (a tip that
# settles later, a charge that posts a little different); from $15 it's
# worth finding out why.
BANK_CHECK_MATCH_CENTS = 500       # up to $5 apart: matches
BANK_CHECK_OFF_CENTS = 1500        # $15 or more apart: flagged on the period page and after an import

# ── matching tolerances ──────────────────────────────────────────────────────
DEDUPE_DATE_WINDOW_DAYS = 4        # same-amount transactions this close in date are candidates
PENDING_MATCH_WINDOW_DAYS = 5      # a posted txn may match a pending one up to this many days apart
PENDING_STALE_DAYS = 10            # pending rows older than this with no posting get flagged
PENDING_FUTURE_DAYS = 7            # a pasted 'Oct 26' up to this many days after today is this year
RESTAURANT_TIP_TOLERANCE = 0.35    # posted may be up to 35% above pending for restaurants (tips)
RESTAURANT_SUBCATEGORIES = {"Restaurants"}
RULE_DAY_EARLY = 1                 # a 'day N' rule matches a charge up to this many days before day N
RULE_DAY_LATE = 4                  # ...and up to this many days after (weekends, slow posting)
