"""
db.py: where the database lives and what tables it has.

Everything is kept in one SQLite file (a database stored as a single ordinary
file; Python reads and writes it with no database server to run).

Where the file lives
--------------------
  By default:   ~/.local/share/balance-budget/balance.db, outside the code
                folder. Budget data never goes into git.
  In Docker:    /data/balance.db inside the container (Dockerfile).
  Anywhere:     set BALANCE_DB to override, e.g. for a throwaway test copy:
                    BALANCE_DB=/tmp/balance-test.db python3 app.py

How the budget is stored
------------------------
  Money is always INTEGER cents, signed like a bank statement: -3147 is a
  $31.47 purchase, 240000 a $2,400.00 paycheck (money.py explains why).
  Dates are 'YYYY-MM-DD' text, so they sort and compare correctly.

  What's stored is what someone decided or what the bank said: the
  categories, the plans, the transactions, the rules. What's calculated is
  everything else: how much each envelope has spent, whether a bill is paid,
  Amount Left, the carry-forward (budget.py). Those can't go stale, because
  they're never stored.

  sections          the expense groups + INCOME, in display order
  subcategories     the rows of the budget: 'Grocery', 'Mortgage', 'Paycheck', ...
  plans             planned amount per pay period per subcategory
  accounts          Checking and the credit cards (names only, never numbers)
  transactions      every purchase, deposit and transfer (a split or spread
                    charge is an ignored parent plus counted child rows)
  actual_adjustments  amounts that count as actuals with no transactions
                    behind them (totals carried over from old spreadsheets)
  merchant_rules    the Merchant Map: bank text -> category
  imports           one row per bank file or paste, to spot a re-upload
  balance_snapshots the bank's own balance figure at a moment in time
  settings          a few key/value facts (where the carry-forward starts)
  users, login_failures, audit_log   sign-in and who-did-what
  api_tokens        fingerprints of the JSON API's access tokens (api.py)
"""

import pathlib
import sqlite3
from datetime import datetime

import config

DB_PATH = config.DB_PATH


# ── schema ────────────────────────────────────────────────────────────────────
# "CREATE TABLE IF NOT EXISTS" makes this safe to run on every start: it
# creates missing tables and leaves existing ones (and their data) alone.

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username      TEXT PRIMARY KEY,         -- lowercase login name, e.g. 'sam'
    display_name  TEXT NOT NULL,            -- shown in the top bar and the audit log
    password_hash TEXT NOT NULL,            -- never the password itself (see auth.py)
    created_at    TEXT NOT NULL
);

-- Failed sign-ins, so repeated guessing gets locked out (auth.py). Rows older
-- than the lockout window are deleted as new attempts come in.
CREATE TABLE IF NOT EXISTS login_failures (
    username  TEXT NOT NULL,
    ip        TEXT,
    at        TEXT NOT NULL
);

-- Who did what, and when. Every change the app makes adds a row here, so
-- "who re-categorized this?" always has an answer. Never edited or deleted.
CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY,
    at        TEXT NOT NULL,
    username  TEXT,                         -- NULL for failed sign-ins with an unknown name
    action    TEXT NOT NULL,                -- e.g. 'sign-in', 'transaction-added', 'plan-set'
    detail    TEXT
);

-- ── the budget's shape ──────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS sections (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL UNIQUE,         -- 'FOOD', 'INCOME', ...
    sort      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS subcategories (
    id           INTEGER PRIMARY KEY,
    section_id   INTEGER NOT NULL REFERENCES sections(id),
    name         TEXT NOT NULL,             -- 'Grocery', 'Credit Card', 'Paycheck'
    -- envelope: money set aside for spending (groceries, gas, the mortgage); shows
    --           the plan until spending passes it, and once the period ends it
    --           counts exactly what was spent
    -- income:   money in (paycheck, deposits)
    -- ('bill' was a third kind until 2026-11; migrate() turned those into
    -- recurring envelopes. The CHECK still lists it only because SQLite can't
    -- change a CHECK without rebuilding the table. Nothing writes it now.)
    kind         TEXT NOT NULL CHECK (kind IN ('bill', 'envelope', 'income')),
    -- recurring: a charge that comes on its own schedule (mortgage, Netflix).
    -- It's an envelope like any other; the flag puts it on the Recurring list
    -- and tells Fill Plans to plan it only in the period its due day falls in.
    recurring    INTEGER NOT NULL DEFAULT 0,
    due_day      INTEGER CHECK (due_day BETWEEN 1 AND 31),   -- recurring: the day it usually posts, if fixed
    due_note     TEXT,                      -- the old "Due / Notes" text: '14th', 'Quarterly'
    detail_group TEXT,                      -- Quick Add group: Groceries / Gas / Restaurant / Other
    sort         INTEGER NOT NULL DEFAULT 0,
    active       INTEGER NOT NULL DEFAULT 1, -- 0 = retired; kept so history still has its name
    UNIQUE (section_id, name)
);

-- Planned amounts, per pay period. Stored, because a plan is a decision. Positive
-- cents for both spending and income ("plan to spend $600", "expect $2,400.00").
-- A plan of 0 means "decided: nothing", which is different from no plan at all.
CREATE TABLE IF NOT EXISTS plans (
    period_index    INTEGER NOT NULL,       -- periods.py: 0 = the one starting on first_payday
    subcategory_id  INTEGER NOT NULL REFERENCES subcategories(id),
    cents           INTEGER NOT NULL CHECK (cents >= 0),
    updated_by      TEXT,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (period_index, subcategory_id)
);

-- ── money that moved ────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS accounts (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE,             -- 'Checking', 'Credit card'
    kind  TEXT NOT NULL CHECK (kind IN ('checking', 'credit_card'))
);

CREATE TABLE IF NOT EXISTS transactions (
    id               INTEGER PRIMARY KEY,
    account_id       INTEGER NOT NULL REFERENCES accounts(id),
    date             TEXT NOT NULL,          -- purchase date, 'YYYY-MM-DD'
    period_index     INTEGER NOT NULL,       -- which pay period the date falls in (kept in step by store.py)
    merchant         TEXT NOT NULL,          -- the friendly name: 'Walmart', "Daisy's Coffeehouse"
    cents            INTEGER NOT NULL,       -- signed: negative = money out
    kind             TEXT NOT NULL DEFAULT 'spend' CHECK (kind IN ('spend', 'transfer', 'ignore')),
    subcategory_id   INTEGER REFERENCES subcategories(id),   -- NULL = not categorized yet
    detail_group     TEXT,                   -- Groceries / Gas / Restaurant / Other, when it came from Quick Add
    status           TEXT NOT NULL CHECK (status IN ('posted', 'pending', 'manual')),
    source           TEXT NOT NULL,          -- config.SOURCE_*
    fitid            TEXT,                   -- the bank's own id for the transaction, when it has one
    bank_description TEXT,                   -- raw bank text, when it differs from merchant
    note             TEXT,
    -- Set when an import couldn't tell whether this is the same purchase as
    -- another row (a pending charge that posted for a different amount, say).
    -- Until someone answers in Review, this row doesn't count anywhere, so
    -- nothing is counted twice.
    possible_duplicate_of INTEGER REFERENCES transactions(id),
    review_snoozed_until  TEXT,              -- a stale pending row someone said to keep waiting on
    -- Set on the pieces of a split charge, or the payments of a charge spread
    -- over time: the row they came from. That parent is kept (so the bank's
    -- own line still matches on a re-import) but marked 'ignore'; its pieces
    -- are what count. store.split_transaction / spread_charge make them.
    parent_id        INTEGER REFERENCES transactions(id),
    import_id        INTEGER REFERENCES imports(id),
    created_by       TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS transactions_by_period ON transactions (period_index, subcategory_id);
CREATE INDEX IF NOT EXISTS transactions_by_date ON transactions (date);
-- The bank never reuses an id within one account, so a second import of the
-- same file can't add the same transaction twice.
CREATE UNIQUE INDEX IF NOT EXISTS transactions_fitid ON transactions (account_id, fitid)
    WHERE fitid IS NOT NULL AND fitid != '';

-- Amounts that count as actuals without transactions behind them: per-period
-- totals carried over from an old spreadsheet, say. Positive cents, same
-- meaning as a plan.
CREATE TABLE IF NOT EXISTS actual_adjustments (
    id              INTEGER PRIMARY KEY,
    period_index    INTEGER NOT NULL,
    subcategory_id  INTEGER NOT NULL REFERENCES subcategories(id),
    cents           INTEGER NOT NULL,
    note            TEXT NOT NULL,          -- where it came from
    created_by      TEXT,
    created_at      TEXT NOT NULL
);

-- The Merchant Map. A rule matches when `pattern` appears in the bank text
-- (lowercase) and its optional conditions hold: an exact amount, and/or a
-- charge near a day of the month ("apple.com | $14.95 | day 1" is the
-- Music App, not an App Store subscription). merchants.py has the details.
CREATE TABLE IF NOT EXISTS merchant_rules (
    id              INTEGER PRIMARY KEY,
    pattern         TEXT NOT NULL,          -- lowercase substring
    amount_cents    INTEGER CHECK (amount_cents > 0),   -- only charges of exactly this size
    day             INTEGER CHECK (day BETWEEN 1 AND 31),
    action          TEXT NOT NULL DEFAULT 'categorize' CHECK (action IN ('categorize', 'transfer', 'ignore')),
    subcategory_id  INTEGER REFERENCES subcategories(id),   -- required when action = 'categorize'
    display         TEXT,                   -- friendly merchant name to use
    notes           TEXT,
    created_by      TEXT,
    created_at      TEXT NOT NULL,
    CHECK (action != 'categorize' OR subcategory_id IS NOT NULL)
);

-- One row per bank file or pending paste brought in. The file itself is not
-- kept (it holds the account number); its fingerprint is, so uploading the
-- same file twice can be recognized.
CREATE TABLE IF NOT EXISTS imports (
    id           INTEGER PRIMARY KEY,
    at           TEXT NOT NULL,
    username     TEXT,
    kind         TEXT NOT NULL,             -- 'bank-file', 'pending-paste'
    file_name    TEXT,
    file_sha256  TEXT,
    account_id   INTEGER REFERENCES accounts(id),
    summary      TEXT                       -- counts, for the record
);

-- The bank's own balance: from a QFX file's ledger balance or the first line
-- of a pending paste. Used to check that Balance agrees with the bank.
CREATE TABLE IF NOT EXISTS balance_snapshots (
    id          INTEGER PRIMARY KEY,
    account_id  INTEGER NOT NULL REFERENCES accounts(id),
    as_of       TEXT NOT NULL,              -- 'YYYY-MM-DD' (or with a time)
    cents       INTEGER NOT NULL,
    source      TEXT NOT NULL,              -- 'bank-file' or 'pending-paste'
    import_id   INTEGER REFERENCES imports(id)
);

-- Access tokens for the JSON API (api.py), used by the MCP server (mcp/).
-- Only a SHA-256 fingerprint is stored: the token itself is shown once
-- when it's made (manage.py api-token). Each
-- token acts as one person, so the audit log still names who did what.
CREATE TABLE IF NOT EXISTS api_tokens (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,            -- what it's for: 'my-assistant'
    username      TEXT NOT NULL REFERENCES users(username),
    token_sha256  TEXT NOT NULL UNIQUE,
    created_at    TEXT NOT NULL,
    last_used_at  TEXT,
    revoked_at    TEXT                      -- set by manage.py api-token-revoke; never deleted
);

CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT
);

-- Envelopes that keep their unspent money (budget.py header, "fund rows").
-- From start_period on, each period's plan is set aside for the line and what
-- isn't spent stays with it instead of rolling back into Amount Left.
-- opening_cents is what the fund already held when it started.
CREATE TABLE IF NOT EXISTS funds (
    subcategory_id  INTEGER PRIMARY KEY REFERENCES subcategories(id),
    start_period    INTEGER NOT NULL,
    opening_cents   INTEGER NOT NULL DEFAULT 0 CHECK (opening_cents >= 0),
    created_by      TEXT,
    created_at      TEXT NOT NULL
);

-- Money moved by hand in a period (the Move / Empty button on the Funds
-- page): between two funds, or between a fund and Amount Left (NULL side).
CREATE TABLE IF NOT EXISTS fund_moves (
    id            INTEGER PRIMARY KEY,
    period_index  INTEGER NOT NULL,
    from_id       INTEGER REFERENCES subcategories(id),   -- NULL = from Amount Left
    to_id         INTEGER REFERENCES subcategories(id),   -- NULL = back to Amount Left
    cents         INTEGER NOT NULL CHECK (cents > 0),
    note          TEXT,
    created_by    TEXT,
    created_at    TEXT NOT NULL,
    CHECK (from_id IS NOT NULL OR to_id IS NOT NULL),
    CHECK (from_id IS NULL OR to_id IS NULL OR from_id != to_id)
);

-- Where an envelope's unspent plan goes when a period ends (budget.py,
-- "rollovers"): one row per target fund, percents adding up to 100.
CREATE TABLE IF NOT EXISTS rollovers (
    source_id     INTEGER NOT NULL REFERENCES subcategories(id),
    target_id     INTEGER NOT NULL REFERENCES subcategories(id),
    percent       INTEGER NOT NULL CHECK (percent BETWEEN 1 AND 100),
    start_period  INTEGER NOT NULL,
    created_by    TEXT,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (source_id, target_id)
);
"""

# Settings keys. The carry-forward chain (budget.py) starts at one period with
# a known checking balance; every later period's starting balance is the
# previous one's Amount Left.
SETTING_START_PERIOD = "carry_forward_start_period"      # period index, as text
SETTING_START_BALANCE = "carry_forward_start_cents"      # checking balance at its start, cents


def now():
    """Current local time as text, to the second (TZ is set in docker-compose)."""
    return datetime.now().isoformat(timespec="seconds")


def connect(path=None):
    """
    Open the database, creating the folder, tables and fixed rows if needed.
    Rows come back as sqlite3.Row, so columns can be read by name: row["username"].
    `path` overrides DB_PATH (tests use a temporary file).
    """
    path = pathlib.Path(path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    # WAL lets a page read while another request writes; foreign keys are off
    # in SQLite unless asked for.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    migrate(conn)
    seed_fixed_rows(conn)
    return conn


def migrate(conn):
    """
    Columns added after a database was first made. CREATE TABLE IF NOT EXISTS
    leaves an existing table alone, so a new column needs an ALTER here. Each
    step checks first, so this is safe to run on every start.
    """
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(transactions)")}
    if "parent_id" not in cols:
        conn.execute("ALTER TABLE transactions ADD COLUMN parent_id INTEGER REFERENCES transactions(id)")
    conn.execute("CREATE INDEX IF NOT EXISTS transactions_by_parent ON transactions (parent_id)")
    # 2026-11: bills became recurring envelopes (budget.py header). Once, when
    # the column arrives: every bill line becomes an envelope flagged recurring,
    # keeping its due day, note and plans.
    sub_cols = {r["name"] for r in conn.execute("PRAGMA table_info(subcategories)")}
    if "recurring" not in sub_cols:
        conn.execute("ALTER TABLE subcategories ADD COLUMN recurring INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE subcategories SET recurring = 1, kind = 'envelope' WHERE kind = 'bill'")
    conn.commit()


def seed_fixed_rows(conn):
    """
    The rows every budget has: the starting sections, the income subcategories
    and the accounts (a card added to family.toml later appears here). (Sections added later on the Budget lines page live
    only in the table; config.SECTIONS is just the starting set.) INSERT OR IGNORE makes this a no-op once they exist, so it
    runs on every start. The expense lines come from start.py's starter set or
    the Budget lines page, not from here.
    """
    for sort, name in enumerate(config.SECTIONS + [config.SECTION_INCOME]):
        conn.execute("INSERT OR IGNORE INTO sections (name, sort) VALUES (?, ?)", (name, sort))
    income_id = section_id(conn, config.SECTION_INCOME)
    for sort, name in enumerate(config.INCOME_SUBCATEGORIES):
        conn.execute("INSERT OR IGNORE INTO subcategories (section_id, name, kind, sort) "
                     "VALUES (?, ?, 'income', ?)", (income_id, name, sort))
    for name, kind in config.ACCOUNTS:
        conn.execute("INSERT OR IGNORE INTO accounts (name, kind) VALUES (?, ?)", (name, kind))
    conn.commit()


def section_order(conn):
    """Expense section names in the order the family set (sections.sort), INCOME left out."""
    return [r["name"] for r in conn.execute("SELECT name FROM sections WHERE name != ? ORDER BY sort, id",
                                            (config.SECTION_INCOME,))]


def section_id(conn, name):
    row = conn.execute("SELECT id FROM sections WHERE name = ?", (name,)).fetchone()
    return row["id"] if row else None


def account_id(conn, name):
    row = conn.execute("SELECT id FROM accounts WHERE name = ?", (name,)).fetchone()
    return row["id"] if row else None


def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def audit(conn, username, action, detail=None):
    """Add one row to the audit log. The caller commits."""
    conn.execute("INSERT INTO audit_log (at, username, action, detail) VALUES (?, ?, ?, ?)",
                 (now(), username, action, detail))
