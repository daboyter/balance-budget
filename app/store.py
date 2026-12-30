"""
store.py: every change to the budget data goes through here.

Pages, the importer and (later) the API call these functions instead of
writing SQL themselves, so each rule lives in one place:

  - money arrives as integer cents (money.parse_cents turns text into cents)
  - a transaction's pay period always matches its date
  - every change adds an audit_log row naming who made it
  - nothing that a bank re-import would bring back can be deleted (a bank
    row can be marked "ignore" instead)

The functions don't commit; the caller commits once its whole change is
done, so a failure halfway leaves nothing half-written.
"""

from datetime import date

import config
import db
import periods
from ledger import Existing


class StoreError(ValueError):
    """A change that isn't allowed, with a message a person can act on."""


def _iso(d):
    return d.isoformat() if isinstance(d, date) else str(d)


def _period(d):
    return periods.period_for(d if isinstance(d, date) else date.fromisoformat(d)).index


# ── categories and plans ─────────────────────────────────────────────────────

def add_subcategory(conn, section, name, kind, username, due_day=None, due_note=None,
                    detail_group=None, sort=None, recurring=False):
    """A new budget line. `recurring` (envelopes only): it comes on its own schedule, see db.py."""
    sid = db.section_id(conn, section)
    if sid is None:
        raise StoreError(f"no section named {section!r}")
    if kind not in ("envelope", "income"):
        raise StoreError(f"kind must be envelope or income, not {kind!r}")
    recurring = bool(recurring) and kind == "envelope"
    if (kind == "income") != (section == config.SECTION_INCOME):
        raise StoreError("income subcategories belong in INCOME, and only there")
    if detail_group and detail_group not in config.DETAIL_GROUPS:
        raise StoreError(f"detail group must be one of {', '.join(config.DETAIL_GROUPS)}")
    if conn.execute("SELECT 1 FROM subcategories WHERE section_id = ? AND name = ?", (sid, name)).fetchone():
        raise StoreError(f"{section} already has a line called {name}.")
    if not name:
        raise StoreError("A budget line needs a name.")
    if sort is None:
        sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM subcategories WHERE section_id = ?",
                            (sid,)).fetchone()[0]
    cur = conn.execute(
        "INSERT INTO subcategories (section_id, name, kind, recurring, due_day, due_note, detail_group, sort) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (sid, name, kind, int(recurring), due_day, due_note, detail_group, sort))
    db.audit(conn, username, "subcategory-added",
             f"{section} / {name} ({'recurring ' if recurring else ''}{kind})")
    return cur.lastrowid


def add_section(conn, name, username):
    """A new expense section, placed last (before INCOME, which isn't shown with the others)."""
    name = " ".join(name.split()).upper()
    if not name:
        raise StoreError("A section needs a name.")
    if db.section_id(conn, name) is not None:
        raise StoreError(f"There's already a section called {name}.")
    top = conn.execute("SELECT COALESCE(MAX(sort), 0) FROM sections WHERE name != ?",
                       (config.SECTION_INCOME,)).fetchone()[0]
    # Keep INCOME after everything.
    conn.execute("UPDATE sections SET sort = ? WHERE name = ?", (top + 2, config.SECTION_INCOME))
    cur = conn.execute("INSERT INTO sections (name, sort) VALUES (?, ?)", (name, top + 1))
    db.audit(conn, username, "section-added", name)
    return cur.lastrowid


def rename_section(conn, section_id, name, username):
    old = conn.execute("SELECT name FROM sections WHERE id = ?", (section_id,)).fetchone()
    if old is None:
        raise StoreError("No such section.")
    if old["name"] == config.SECTION_INCOME:
        raise StoreError("INCOME can't be renamed.")
    if any(sec == old["name"] for sec, _ in config.PROTECTED_LINES):
        raise StoreError(f"{old['name']} holds a line Balance looks up by name "
                         f"({', '.join(n for sec, n in config.PROTECTED_LINES if sec == old['name'])}), so it keeps its name.")
    name = " ".join(name.split()).upper()
    if not name:
        raise StoreError("A section needs a name.")
    other = db.section_id(conn, name)
    if other is not None and other != section_id:
        raise StoreError(f"There's already a section called {name}.")
    conn.execute("UPDATE sections SET name = ? WHERE id = ?", (name, section_id))
    db.audit(conn, username, "section-renamed", f"{old['name']} -> {name}")


def move_section(conn, section_id, direction, username):
    """Swap a section with its neighbour above (direction -1) or below (+1). INCOME stays last."""
    order = [r["id"] for r in conn.execute("SELECT id FROM sections WHERE name != ? ORDER BY sort, id",
                                           (config.SECTION_INCOME,))]
    if section_id not in order:
        raise StoreError("That section can't be moved.")
    i = order.index(section_id)
    j = i + direction
    if 0 <= j < len(order):
        order[i], order[j] = order[j], order[i]
        for sort, sid in enumerate(order):
            conn.execute("UPDATE sections SET sort = ? WHERE id = ?", (sort, sid))
        db.audit(conn, username, "section-moved", f"#{section_id} {'up' if direction < 0 else 'down'}")


def update_subcategory(conn, sub_id, username, *, name, section_id, kind, due_day=None, due_note=None,
                       detail_group=None, active=True, recurring=False):
    """
    Change a budget line. Its transactions, plans and rules point at it by id,
    so a rename or a move to another section takes its whole history along.
    """
    old = conn.execute("SELECT s.*, x.name AS section FROM subcategories s JOIN sections x ON x.id = s.section_id "
                       "WHERE s.id = ?", (sub_id,)).fetchone()
    if old is None:
        raise StoreError("No such budget line.")
    sec = conn.execute("SELECT name FROM sections WHERE id = ?", (section_id,)).fetchone()
    if sec is None:
        raise StoreError("No such section.")
    name = " ".join((name or "").split())
    if not name:
        raise StoreError("A budget line needs a name.")
    if (old["section"], old["name"]) in config.PROTECTED_LINES and (name != old["name"] or section_id != old["section_id"]):
        raise StoreError(f"{old['section']}/{old['name']} is looked up by name (card payments, or Trends' one-offs), "
                         f"so it keeps its name and section. Its other settings can change.")
    if (old["kind"] == "income") != (kind == "income") or (kind == "income") != (sec["name"] == config.SECTION_INCOME):
        raise StoreError("Income lines stay income, in INCOME; spending lines stay out of it.")
    if kind not in ("envelope", "income"):
        raise StoreError("Choose envelope or recurring.")
    recurring = bool(recurring) and kind == "envelope"
    if due_day is not None and not 1 <= due_day <= 31:
        raise StoreError("The due day is a day of the month, 1 to 31.")
    if detail_group and detail_group not in config.DETAIL_GROUPS:
        raise StoreError(f"Quick Add group must be one of {', '.join(config.DETAIL_GROUPS)}.")
    clash = conn.execute("SELECT id FROM subcategories WHERE section_id = ? AND name = ? AND id != ?",
                         (section_id, name, sub_id)).fetchone()
    if clash:
        raise StoreError(f"{sec['name']} already has a line called {name}.")
    sort = old["sort"]
    if section_id != old["section_id"]:                    # moved: goes to the end of its new section
        sort = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM subcategories WHERE section_id = ?",
                            (section_id,)).fetchone()[0]
    conn.execute("UPDATE subcategories SET name = ?, section_id = ?, kind = ?, recurring = ?, due_day = ?, "
                 "due_note = ?, detail_group = ?, active = ?, sort = ? WHERE id = ?",
                 (name, section_id, kind, int(recurring), due_day, due_note or None, detail_group or None,
                  1 if active else 0, sort, sub_id))
    changes = [f"{k}: {a!r} -> {b!r}" for k, a, b in (
        ("name", old["name"], name), ("section", old["section"], sec["name"]), ("kind", old["kind"], kind),
        ("recurring", bool(old["recurring"]), recurring),
        ("due_day", old["due_day"], due_day), ("due_note", old["due_note"], due_note or None),
        ("quick_add", old["detail_group"], detail_group or None), ("active", bool(old["active"]), bool(active)))
        if a != b]
    if changes:
        db.audit(conn, username, "subcategory-changed", f"#{sub_id} " + "; ".join(changes))


def subcategory_id(conn, section, name):
    row = conn.execute(
        "SELECT s.id FROM subcategories s JOIN sections x ON x.id = s.section_id "
        "WHERE x.name = ? AND s.name = ?", (section, name)).fetchone()
    return row["id"] if row else None


def set_plan(conn, period_index, sub_id, cents, username):
    """Plan `cents` (>= 0) for one subcategory in one period; None removes the plan."""
    if cents is None:
        conn.execute("DELETE FROM plans WHERE period_index = ? AND subcategory_id = ?", (period_index, sub_id))
    else:
        if cents < 0:
            raise StoreError("a plan can't be negative")
        conn.execute(
            "INSERT INTO plans (period_index, subcategory_id, cents, updated_by, updated_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (period_index, subcategory_id) "
            "DO UPDATE SET cents = excluded.cents, updated_by = excluded.updated_by, "
            "updated_at = excluded.updated_at",
            (period_index, sub_id, cents, username, db.now()))
    db.audit(conn, username, "plan-set", f"period {period_index}, subcategory {sub_id}: {cents}")


def make_fund(conn, sub_id, start_period, username, opening_cents=0):
    """
    Turn an envelope into a fund from `start_period` on (budget.py header):
    its unspent money stays with it. `opening_cents` is what it already holds.
    Calling it again changes the start or the opening balance.
    """
    row = conn.execute("SELECT kind, name FROM subcategories WHERE id = ?", (sub_id,)).fetchone()
    if row is None:
        raise StoreError("no such budget line")
    if row["kind"] != "envelope":
        raise StoreError(f"only an envelope can be a fund ({row['name']} is a {row['kind']})")
    if not isinstance(opening_cents, int) or opening_cents < 0:
        raise StoreError("a fund's opening balance can't be negative")
    conn.execute("INSERT INTO funds (subcategory_id, start_period, opening_cents, created_by, created_at) "
                 "VALUES (?, ?, ?, ?, ?) ON CONFLICT (subcategory_id) DO UPDATE SET "
                 "start_period = excluded.start_period, opening_cents = excluded.opening_cents",
                 (sub_id, start_period, opening_cents, username, db.now()))
    db.audit(conn, username, "fund-made", f"subcategory {sub_id} from period {start_period}, opening {opening_cents}")


def _fund_name(conn, sub_id, period_index):
    """The line's name if it's a fund in that period, else a StoreError."""
    row = conn.execute("SELECT s.name, f.start_period FROM funds f JOIN subcategories s ON s.id = f.subcategory_id "
                       "WHERE f.subcategory_id = ?", (sub_id,)).fetchone()
    if row is None or row["start_period"] > period_index:
        raise StoreError("that line isn't a fund in this period")
    return row["name"]


def move_fund_money(conn, period_index, from_id, to_id, cents, username, note=None):
    """
    Move money in `period_index`: from a fund (or None = Amount Left) to a
    fund (or None = back to Amount Left). Emptying a fund is moving all it
    holds. A fund can't give more than it holds at the end of the period.
    """
    import budget                       # here, not at the top: budget doesn't need store
    if from_id is None and to_id is None:
        raise StoreError("choose where the money comes from or goes to")
    if from_id is not None and from_id == to_id:
        raise StoreError("choose a different fund to move it to")
    if not isinstance(cents, int) or cents <= 0:
        raise StoreError("the amount must be more than $0.00")
    for sid in (from_id, to_id):
        if sid is not None:
            _fund_name(conn, sid, period_index)
    if from_id is not None:
        holds = next(l.fund_end for l in budget.summary(conn, period_index).funds if l.subcategory_id == from_id)
        if cents > holds:
            raise StoreError(f"that fund holds only {_money(holds)}")
    conn.execute("INSERT INTO fund_moves (period_index, from_id, to_id, cents, note, created_by, created_at) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)", (period_index, from_id, to_id, cents, note, username, db.now()))
    db.audit(conn, username, "fund-move", f"period {period_index}: {from_id or 'Amount Left'} -> "
                                          f"{to_id or 'Amount Left'} {cents}")


def undo_fund_move(conn, move_id, username):
    conn.execute("DELETE FROM fund_moves WHERE id = ?", (move_id,))
    db.audit(conn, username, "fund-move-undone", f"#{move_id}")


def set_rollover(conn, source_id, targets, start_period, username):
    """
    When a period ends, `source_id`'s unspent plan goes to `targets`
    ([(fund id, percent)], adding up to 100). An empty list stops rolling it over.
    Applies from `start_period` on, so earlier periods keep their numbers.
    """
    src = conn.execute("SELECT kind, name FROM subcategories WHERE id = ?", (source_id,)).fetchone()
    if src is None or src["kind"] != "envelope":
        raise StoreError("only an envelope's leftovers can roll over")
    if conn.execute("SELECT 1 FROM funds WHERE subcategory_id = ?", (source_id,)).fetchone():
        raise StoreError(f"{src['name']} is a fund: its leftovers already stay with it")
    if targets:
        if sum(p for _, p in targets) != 100:
            raise StoreError("the percents must add up to 100")
        if len({t for t, _ in targets}) != len(targets):
            raise StoreError("each fund only once")
        for t, p in targets:
            if not isinstance(p, int) or p <= 0:
                raise StoreError("each percent must be more than 0")
            if not conn.execute("SELECT 1 FROM funds WHERE subcategory_id = ?", (t,)).fetchone():
                raise StoreError("leftovers can only roll into funds")
    conn.execute("DELETE FROM rollovers WHERE source_id = ?", (source_id,))
    for t, p in targets:
        conn.execute("INSERT INTO rollovers (source_id, target_id, percent, start_period, created_by, created_at) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (source_id, t, p, start_period, username, db.now()))
    db.audit(conn, username, "rollover-set", f"{source_id} -> {targets} from period {start_period}")


def end_fund(conn, sub_id, username):
    """Make a fund an ordinary envelope again: what it held goes back into Amount Left."""
    conn.execute("DELETE FROM funds WHERE subcategory_id = ?", (sub_id,))
    db.audit(conn, username, "fund-ended", f"subcategory {sub_id}")


def add_adjustment(conn, period_index, sub_id, cents, note, username):
    """An amount that counts as an actual with no transactions behind it (old spreadsheet totals)."""
    conn.execute("INSERT INTO actual_adjustments (period_index, subcategory_id, cents, note, created_by, "
                 "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                 (period_index, sub_id, cents, note, username, db.now()))
    db.audit(conn, username, "adjustment-added", f"period {period_index}, subcategory {sub_id}: {cents} ({note})")


def set_setting(conn, key, value, username):
    conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                 "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, str(value)))
    db.audit(conn, username, "setting-changed", f"{key} = {value}")


def set_carry_forward_start(conn, period_index, checking_cents, username):
    """Where the carry-forward chain starts: this period opened with this checking balance."""
    set_setting(conn, db.SETTING_START_PERIOD, period_index, username)
    set_setting(conn, db.SETTING_START_BALANCE, checking_cents, username)


# ── Merchant Map ─────────────────────────────────────────────────────────────

def add_rule(conn, pattern, amount_cents, day, action, sub_id, username, display=None, notes=None):
    if action not in (config.RULE_CATEGORIZE, config.RULE_TRANSFER, config.RULE_IGNORE):
        raise StoreError(f"unknown rule action {action!r}")
    if action == config.RULE_CATEGORIZE and sub_id is None:
        raise StoreError("a categorize rule needs a subcategory")
    pattern = pattern.strip().lower()
    if not pattern:
        raise StoreError("a rule needs a pattern")
    cur = conn.execute(
        "INSERT INTO merchant_rules (pattern, amount_cents, day, action, subcategory_id, display, notes, "
        "created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (pattern, None if amount_cents is None else abs(amount_cents), day, action,
         sub_id if action == config.RULE_CATEGORIZE else None, display, notes, username, db.now()))
    db.audit(conn, username, "rule-added", f"{pattern!r} -> {action} {sub_id or ''}")
    return cur.lastrowid


# ── transactions ─────────────────────────────────────────────────────────────

def add_transaction(conn, *, account_id, on, merchant, cents, status, source, username,
                    subcategory_id=None, kind=config.KIND_SPEND, fitid=None, bank_description=None,
                    detail_group=None, note=None, possible_duplicate_of=None, import_id=None,
                    parent_id=None):
    if status not in (config.STATUS_POSTED, config.STATUS_PENDING, config.STATUS_MANUAL):
        raise StoreError(f"unknown status {status!r}")
    if kind not in (config.KIND_SPEND, config.KIND_TRANSFER, config.KIND_IGNORE):
        raise StoreError(f"unknown kind {kind!r}")
    if not isinstance(cents, int):
        raise StoreError("amounts must be whole cents")
    stamp = db.now()
    cur = conn.execute(
        "INSERT INTO transactions (account_id, date, period_index, merchant, cents, kind, subcategory_id, "
        "detail_group, status, source, fitid, bank_description, note, possible_duplicate_of, import_id, "
        "created_by, created_at, updated_at, parent_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (account_id, _iso(on), _period(on), merchant.strip(), cents, kind,
         subcategory_id if kind == config.KIND_SPEND else None, detail_group, status, source,
         fitid or None, bank_description or None, note, possible_duplicate_of, import_id,
         username, stamp, stamp, parent_id))
    db.audit(conn, username, "transaction-added", f"#{cur.lastrowid} {_iso(on)} {merchant.strip()!r} {cents}")
    return cur.lastrowid


def upgrade_from_bank(conn, txn_id, inc, username, import_id=None):
    """
    A pending or typed row has turned up in the bank file: make it the posted,
    bank-confirmed version. Keeps the purchase date and the friendly merchant
    name, records the raw bank text, and takes the bank's amount (restaurant
    tips settle later than the pending charge).
    """
    row = conn.execute("SELECT merchant, bank_description, cents FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    _unwind_split_if_amount_changed(conn, txn_id, row["cents"], inc.cents, username)
    bank_text = inc.description if inc.description.strip() != row["merchant"].strip() else row["bank_description"]
    conn.execute(
        "UPDATE transactions SET cents = ?, status = 'posted', source = ?, fitid = COALESCE(?, fitid), "
        "bank_description = ?, import_id = COALESCE(?, import_id), updated_at = ? WHERE id = ?",
        (inc.cents, config.SOURCE_BANK, inc.fitid, bank_text, import_id, db.now(), txn_id))
    db.audit(conn, username, "transaction-posted", f"#{txn_id} now {inc.cents} from the bank")


def correct_amount(conn, txn_id, cents, username, why):
    """Set a transaction's amount to what the bank says (same bank id, different amount)."""
    old = conn.execute("SELECT cents FROM transactions WHERE id = ?", (txn_id,)).fetchone()["cents"]
    _unwind_split_if_amount_changed(conn, txn_id, old, cents, username)
    conn.execute("UPDATE transactions SET cents = ?, updated_at = ? WHERE id = ?", (cents, db.now(), txn_id))
    db.audit(conn, username, "transaction-amount-corrected", f"#{txn_id} {old} -> {cents} ({why})")


def update_pending(conn, txn_id, cents, username, why):
    """A pending charge the bank now shows for a different amount (a restaurant tip): new amount, still pending."""
    old = conn.execute("SELECT cents FROM transactions WHERE id = ?", (txn_id,)).fetchone()["cents"]
    _unwind_split_if_amount_changed(conn, txn_id, old, cents, username)
    conn.execute("UPDATE transactions SET cents = ?, updated_at = ? WHERE id = ?", (cents, db.now(), txn_id))
    db.audit(conn, username, "pending-amount-updated", f"#{txn_id} {old} -> {cents} ({why})")


def categorize(conn, txn_id, username, subcategory_id=None, kind=config.KIND_SPEND, merchant=None):
    """Put a transaction in a subcategory (kind 'spend'), or mark it a transfer or ignored."""
    if kind == config.KIND_SPEND and subcategory_id is None:
        raise StoreError("choose a subcategory, or mark it a transfer or ignored")
    if _children(conn, txn_id):
        raise StoreError("this charge is split or spread over payments, and its pieces are what count. "
                         "Undo the split first (undo_split), then change it.")
    # Renaming to a friendly name keeps the raw bank text, if it wasn't kept
    # already: the importer reuses a name only when it can see it was friendly.
    conn.execute(
        "UPDATE transactions SET kind = ?, subcategory_id = ?, "
        "bank_description = CASE WHEN ? IS NOT NULL AND ? != merchant AND bank_description IS NULL "
        "                        THEN merchant ELSE bank_description END, "
        "merchant = COALESCE(?, merchant), updated_at = ? WHERE id = ?",
        (kind, subcategory_id if kind == config.KIND_SPEND else None, merchant, merchant, merchant,
         db.now(), txn_id))
    db.audit(conn, username, "transaction-categorized", f"#{txn_id} -> {kind} {subcategory_id or ''}")


def rename(conn, txn_id, merchant, username):
    """Give a transaction a friendlier name; the raw bank text is kept if it wasn't already."""
    conn.execute(
        "UPDATE transactions SET bank_description = COALESCE(bank_description, merchant), merchant = ?, "
        "updated_at = ? WHERE id = ? AND merchant != ?", (merchant, db.now(), txn_id, merchant))
    db.audit(conn, username, "transaction-renamed", f"#{txn_id} -> {merchant!r}")


def set_note(conn, txn_id, note, username):
    conn.execute("UPDATE transactions SET note = ?, updated_at = ? WHERE id = ?", (note or None, db.now(), txn_id))
    db.audit(conn, username, "transaction-note", f"#{txn_id}")


def snooze_review(conn, txn_id, until, username):
    """'Keep waiting' on a pending charge that hasn't posted: Review skips it until `until`."""
    conn.execute("UPDATE transactions SET review_snoozed_until = ?, updated_at = ? WHERE id = ?",
                 (_iso(until), db.now(), txn_id))
    db.audit(conn, username, "pending-kept", f"#{txn_id} until {_iso(until)}")


def change_date(conn, txn_id, on, username):
    """Move a transaction to another date (its pay period follows)."""
    conn.execute("UPDATE transactions SET date = ?, period_index = ?, updated_at = ? WHERE id = ?",
                 (_iso(on), _period(on), db.now(), txn_id))
    db.audit(conn, username, "transaction-redated", f"#{txn_id} -> {_iso(on)}")


def resolve_possible_duplicate(conn, txn_id, same, username):
    """
    Answer a "same purchase?" question from Review.
      same=True:  the incoming row was the bank's version of the existing one.
                  The existing row takes the bank's amount and id, and the
                  incoming row is removed. (A re-import now finds the bank id
                  on the existing row, so it stays removed.)
      same=False: they're different purchases; the incoming row starts counting.
    """
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    if row is None or row["possible_duplicate_of"] is None:
        raise StoreError("that transaction isn't waiting on a same-or-different answer")
    if not same:
        conn.execute("UPDATE transactions SET possible_duplicate_of = NULL, updated_at = ? WHERE id = ?",
                     (db.now(), txn_id))
        db.audit(conn, username, "duplicate-rejected", f"#{txn_id} is not #{row['possible_duplicate_of']}")
        return
    other = row["possible_duplicate_of"]
    conn.execute("DELETE FROM transactions WHERE id = ?", (txn_id,))   # before the update: frees the fitid
    if row["source"] == config.SOURCE_BANK:
        conn.execute(
            "UPDATE transactions SET cents = ?, status = 'posted', source = ?, fitid = COALESCE(?, fitid), "
            "bank_description = COALESCE(bank_description, ?), updated_at = ? WHERE id = ?",
            (row["cents"], config.SOURCE_BANK, row["fitid"], row["bank_description"] or row["merchant"],
             db.now(), other))
    db.audit(conn, username, "duplicate-merged", f"#{txn_id} merged into #{other}")


def delete_transaction(conn, txn_id, username):
    """
    Only for rows the bank never sent: a pending item that never posted, a
    mistaken Quick Add. A bank row would come back on the next import, so
    mark it ignored instead.
    """
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    if row is None:
        raise StoreError("no such transaction")
    if row["fitid"] or row["source"] == config.SOURCE_BANK:
        raise StoreError("this came from a bank file and would come back on the next import; "
                         "mark it ignored instead")
    conn.execute("UPDATE transactions SET possible_duplicate_of = NULL WHERE possible_duplicate_of = ?",
                 (txn_id,))
    conn.execute("DELETE FROM transactions WHERE id = ?", (txn_id,))
    db.audit(conn, username, "transaction-deleted",
             f"#{txn_id} {row['date']} {row['merchant']!r} {row['cents']} ({row['status']})")


def existing_rows(conn, account_id, start, end):
    """Stored rows of one account dated between start and end (dates), as ledger.Existing objects."""
    rows = conn.execute(
        "SELECT t.*, s.name AS subcategory FROM transactions t "
        "LEFT JOIN subcategories s ON s.id = t.subcategory_id "
        "WHERE t.account_id = ? AND t.date BETWEEN ? AND ? AND t.source != ?",
        (account_id, _iso(start), _iso(end), config.SOURCE_SPLIT))   # split pieces aren't bank lines
    return [Existing(id=r["id"], date=date.fromisoformat(r["date"]), merchant=r["merchant"],
                     cents=r["cents"], status=r["status"], source=r["source"], fitid=r["fitid"] or "",
                     bank_description=r["bank_description"] or "", subcategory=r["subcategory"] or "")
            for r in rows]


# ── splitting a charge, and spreading one over payments ─────────────────────
#
# Both work the same way, so nothing else in the app had to learn about them:
# the original row stays (its bank id keeps a re-import from adding it again)
# but becomes 'ignore', which counts nowhere, and new child rows (parent_id
# points at it) carry the amounts that count.
#
#   split:   the pieces add up to the charge, same date, each in its own
#            budget line. "Walmart $60 = $45 Grocery + $15 Household Goods".
#   spread:  the payments are dated when they will come out, and wait for the
#            bank like typed entries do (a payment plan on a big card charge:
#            what matters is the checking account, not the day of the swipe).
#            They needn't add up to the charge: a plan fee makes the total bigger.

def _children(conn, txn_id):
    return conn.execute("SELECT * FROM transactions WHERE parent_id = ? ORDER BY date, id", (txn_id,)).fetchall()


def _money(cents):
    return f"${abs(cents) / 100:,.2f}"


def _check_splittable(conn, txn_id):
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    if row is None:
        raise StoreError("no such transaction")
    if row["parent_id"] is not None:
        raise StoreError("this is already one piece of a split or payment plan; split the original instead "
                         f"(#{row['parent_id']})")
    if row["possible_duplicate_of"] is not None:
        raise StoreError("answer the same-purchase question in Review before splitting this")
    return row


def _check_sub(conn, sub_id, label):
    sub = conn.execute("SELECT kind FROM subcategories WHERE id = ?", (sub_id,)).fetchone()
    if sub is None:
        raise StoreError(f"{label}: no budget line with that id")
    return sub


def _park_parent(conn, row, note, username):
    """The original stops counting (kind 'ignore'); its note says where the amounts went."""
    new_note = f"{row['note']} | {note}" if row["note"] else note
    conn.execute("UPDATE transactions SET kind = ?, subcategory_id = NULL, note = ?, updated_at = ? WHERE id = ?",
                 (config.KIND_IGNORE, new_note, db.now(), row["id"]))


def split_transaction(conn, txn_id, parts, username):
    """
    Split one charge between budget lines. `parts` is [(subcategory_id, cents)],
    cents positive, adding up exactly to the charge. Splitting again replaces
    an earlier split. Returns the new piece ids.
    """
    row = _check_splittable(conn, txn_id)
    old = _children(conn, txn_id)
    if old and any(c["source"] != config.SOURCE_SPLIT for c in old):
        raise StoreError("this charge is being paid over time; undo that first (undo_split)")
    if old:
        undo_split(conn, txn_id, username)
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    if row["kind"] != config.KIND_SPEND:
        raise StoreError("only a counted purchase can be split (this one is a transfer or ignored)")
    if len(parts) < 2:
        raise StoreError("a split needs at least two pieces")
    total = abs(row["cents"])
    sign = -1 if row["cents"] < 0 else 1
    for sub_id, cents in parts:
        _check_sub(conn, sub_id, "a piece")
        if not isinstance(cents, int) or cents <= 0:
            raise StoreError("each piece must be more than $0.00")
    got = sum(c for _, c in parts)
    if got != total:
        raise StoreError(f"the pieces add up to {_money(got)} but the charge is {_money(total)} "
                         f"({_money(abs(total - got))} {'short' if got < total else 'over'})")
    ids = []
    for sub_id, cents in parts:
        ids.append(add_transaction(
            conn, account_id=row["account_id"], on=row["date"], merchant=row["merchant"], cents=sign * cents,
            status=config.STATUS_POSTED, source=config.SOURCE_SPLIT, username=username, subcategory_id=sub_id,
            note=f"Part of #{txn_id} ({_money(total)} split)", parent_id=txn_id))
    _park_parent(conn, row, f"Split into " + ", ".join(f"#{i} {_money(c)}" for i, (_, c) in zip(ids, parts)), username)
    db.audit(conn, username, "transaction-split", f"#{txn_id} -> {ids}")
    return ids


def spread_charge(conn, txn_id, payments, username, subcategory_id=None):
    """
    Count a charge as payments instead of a lump sum. `payments` is
    [(date, cents)], cents positive, one per payment, each dated when it will
    come out. They go in the charge's budget line (or `subcategory_id`) as
    typed entries the bank confirms when each one posts. The total may be more
    than the charge (a plan fee); the note records the difference.
    """
    row = _check_splittable(conn, txn_id)
    if _children(conn, txn_id):
        raise StoreError("this charge is already split or spread; undo that first (undo_split)")
    if row["kind"] != config.KIND_SPEND or row["cents"] >= 0:
        raise StoreError("only a counted purchase (money out) can be spread over payments")
    sub_id = subcategory_id if subcategory_id is not None else row["subcategory_id"]
    if sub_id is None:
        raise StoreError("choose which budget line the payments belong in")
    _check_sub(conn, sub_id, "the payments")
    if len(payments) < 1:
        raise StoreError("give at least one payment")
    for on, cents in payments:
        if not isinstance(cents, int) or cents <= 0:
            raise StoreError("each payment must be more than $0.00")
    total, charge = sum(c for _, c in payments), abs(row["cents"])
    ids = []
    for n, (on, cents) in enumerate(payments, 1):
        ids.append(add_transaction(
            conn, account_id=row["account_id"], on=on, merchant=row["merchant"], cents=-cents,
            status=config.STATUS_MANUAL, source=config.SOURCE_PLAN, username=username, subcategory_id=sub_id,
            note=f"Payment {n} of {len(payments)} on #{txn_id} ({_money(charge)} charge)", parent_id=txn_id))
    fee = total - charge
    detail = f"Paid over time: {len(payments)} payments totaling {_money(total)}"
    if fee:
        detail += f" ({_money(fee)} {'more' if fee > 0 else 'less'} than the charge)"
    _park_parent(conn, row, detail + ". Payments: " + ", ".join(f"#{i}" for i in ids), username)
    db.audit(conn, username, "charge-spread", f"#{txn_id} -> {ids}")
    return ids


def undo_split(conn, txn_id, username, subcategory_id=None):
    """
    Put a split or spread charge back as one purchase in one budget line
    (`subcategory_id`, or the biggest piece's line). Pieces the bank has
    already confirmed (a payment that posted) can't be undone this way.
    """
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    if row is None:
        raise StoreError("no such transaction")
    kids = _children(conn, txn_id)
    if not kids:
        raise StoreError("this charge isn't split or spread")
    if any(k["fitid"] or k["status"] == config.STATUS_POSTED and k["source"] == config.SOURCE_PLAN for k in kids):
        raise StoreError("a payment on this plan has already posted at the bank, so it can't be undone "
                         "here; delete the payments that haven't posted by hand")
    sub_id = subcategory_id
    if sub_id is None:
        sub_id = max(kids, key=lambda k: abs(k["cents"]))["subcategory_id"]
    _check_sub(conn, sub_id, "the restored charge")
    for k in kids:
        conn.execute("DELETE FROM transactions WHERE id = ?", (k["id"],))
    conn.execute("UPDATE transactions SET kind = ?, subcategory_id = ?, updated_at = ? WHERE id = ?",
                 (config.KIND_SPEND, sub_id, db.now(), txn_id))
    # Drop the part _park_parent wrote (it lists pieces that are gone now); keep whatever a person wrote.
    kept = [n for n in (row["note"] or "").split(" | ") if not n.startswith(("Split into #", "Paid over time: "))]
    set_note(conn, txn_id, " | ".join(kept), username)
    db.audit(conn, username, "split-undone", f"#{txn_id}, {len(kids)} pieces removed")


def _unwind_split_if_amount_changed(conn, txn_id, old_cents, new_cents, username):
    """
    The bank settled a split charge for a different amount (a tip, say): the
    pieces no longer add up, so put it back as one purchase and say so in its
    note. Re-split it afterwards. (Spread payments are left alone: they were
    typed from a plan, not from the charge.)
    """
    if old_cents == new_cents:
        return
    kids = _children(conn, txn_id)
    if kids and all(k["source"] == config.SOURCE_SPLIT for k in kids):
        undo_split(conn, txn_id, username)
        set_note(conn, txn_id, f"Split removed: the bank amount changed to {_money(new_cents)}. Split it again.",
                 username)
