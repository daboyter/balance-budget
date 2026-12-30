"""
test_budget.py: imports into a real (temporary) database, and the budget
numbers calculated from it: envelopes, recurring envelopes, carry-forward,
transfers, possible duplicates.

"""

from datetime import date, timedelta

import pytest

import budget
import config
import db
import importer
import periods
import store

USER = "tester"
P = periods.period_for(date(2026, 9, 4)).index       # Aug 28 - Sep 10, 2026 (index 2)
IN_P = date(2026, 9, 4)
OPEN = date(2026, 9, 5)                               # "today" inside P: P is open
LATER = date(2026, 9, 20)                             # "today" in the next period: P has ended


@pytest.fixture
def subs(conn):
    """A small budget: two envelopes, two recurring envelopes, the card payment rule."""
    ids = {
        "grocery": store.add_subcategory(conn, "FOOD", "Grocery", "envelope", USER, detail_group="Groceries"),
        "restaurants": store.add_subcategory(conn, "FOOD", "Restaurants", "envelope", USER,
                                             detail_group="Restaurant"),
        "phone": store.add_subcategory(conn, "UTILITIES", "Phone", "envelope", USER, due_day=6, due_note="6th",
                                       recurring=True),
        "insurance": store.add_subcategory(conn, "TRANSPORTATION", "Car Insurance", "envelope", USER,
                                           recurring=True),
        "paycheck": store.subcategory_id(conn, "INCOME", "Paycheck"),
    }
    store.add_rule(conn, "wm supercenter", None, None, config.RULE_CATEGORIZE, ids["grocery"], USER,
                   display="Walmart")
    store.add_rule(conn, "acme", None, None, config.RULE_CATEGORIZE, ids["paycheck"], USER, display="Paycheck")
    store.add_rule(conn, "syf paymnt", None, None, config.RULE_TRANSFER, None, USER, display="Store card")
    conn.commit()
    return ids


def qfx(*lines, card=False):
    """A minimal QFX file; each line is (yyyymmdd, amount text, fitid, name)."""
    msg, acct = ("CREDITCARDMSGSRSV1", "CCACCTFROM") if card else ("BANKMSGSRSV1", "BANKACCTFROM")
    body = "".join(f"<STMTTRN><TRNTYPE>X<DTPOSTED>{d}<TRNAMT>{a}<FITID>{f}<NAME>{n}</STMTTRN>"
                   for d, a, f, n in lines)
    return f"<OFX><{msg}><{acct}><ACCTID>123</{acct}>{body}</{msg}></OFX>"


def line(s, name):
    return next(l for l in s.lines if l.name == name)


# ── importing ────────────────────────────────────────────────────────────────

def test_rules_categorize_and_reimport_is_harmless(conn, subs):
    text = qfx(("20260904", "-31.47", "F1", "WM SUPERCENTER #100"),
               ("20260904", "2400.00", "F2", "ACME PAYROLL"),
               ("20260905", "-12.00", "F3", "SOMEWHERE NEW"))
    r = importer.import_bank_file(conn, text, "a.qfx", USER)
    assert r.account == config.ACCOUNT_CHECKING
    assert len(r.added) == 3 and r.uncategorized == 1
    walmart = conn.execute("SELECT * FROM transactions WHERE fitid = 'F1'").fetchone()
    assert walmart["merchant"] == "Walmart" and walmart["cents"] == -3147
    assert walmart["bank_description"] == "WM SUPERCENTER #100" and walmart["period_index"] == P

    again = importer.import_bank_file(conn, text, "a.qfx", USER)
    assert again.already_imported and again.duplicates == 3 and not again.added
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 3


def test_pending_then_posted_with_tip(conn, subs):
    store.add_rule(conn, "dairy queen", None, None, config.RULE_CATEGORIZE, subs["restaurants"], USER,
                   display="Dairy Queen")
    importer.import_pending_paste(conn, "DAIRY QUEEN #12345\nPending\nSep 4\n$29.23\n$1,000.00\n", USER, today=OPEN)
    row = conn.execute("SELECT * FROM transactions").fetchone()
    assert row["status"] == "pending" and row["cents"] == -2923

    r = importer.import_bank_file(conn, qfx(("20260906", "-34.23", "F9", "DAIRY QUEEN #12345 SPRINGFIELD IL")),
                                  "b.qfx", USER)
    assert len(r.upgraded) == 1 and not r.added
    row = conn.execute("SELECT * FROM transactions").fetchone()
    assert (row["status"], row["cents"], row["fitid"], row["date"]) == ("posted", -3423, "F9", "2026-09-04")
    # Pasting the same pending list again changes nothing.
    r = importer.import_pending_paste(conn, "DAIRY QUEEN #12345\nPending\nSep 4\n$29.23\n", USER, today=OPEN)
    assert r.duplicates == 1


def test_history_categorizes_a_known_merchant(conn, subs):
    importer.import_bank_file(conn, qfx(("20260904", "-40.00", "H1", "CASEYS #1234 SPRINGFIELD IL")), "c.qfx", USER)
    first = conn.execute("SELECT id FROM transactions").fetchone()["id"]
    store.categorize(conn, first, USER, subcategory_id=subs["grocery"], merchant="Casey's")
    conn.commit()
    r = importer.import_bank_file(conn, qfx(("20260920", "-15.00", "H2", "CASEYS #1234 SPRINGFIELD IL")), "d.qfx", USER)
    assert r.added[0][4] == "history"
    row = conn.execute("SELECT * FROM transactions WHERE fitid = 'H2'").fetchone()
    assert row["subcategory_id"] == subs["grocery"] and row["merchant"] == "Casey's"


def test_card_file_goes_to_the_card_and_payment_is_a_transfer(conn, subs):
    r = importer.import_bank_file(conn, qfx(("20260904", "-25.10", "C1", "AMAZON MKTPL"), card=True), "e.qfx", USER)
    assert r.account == config.CARDS[0].name
    importer.import_bank_file(conn, qfx(("20260905", "-200.00", "P1", "AMAZON CORP SYF PAYMNT")), "f.qfx", USER)
    pay = conn.execute("SELECT * FROM transactions WHERE fitid = 'P1'").fetchone()
    assert pay["kind"] == "transfer" and pay["subcategory_id"] is None
    s = budget.summary(conn, P, today=OPEN)
    assert s.uncategorized_spent == 2510            # the card purchase counts; the payment doesn't


def test_csv_needs_an_account_and_wrong_account_is_refused(conn, subs):
    with pytest.raises(importer.BankFileError):
        importer.import_bank_file(conn, "Date,Description,Amount\n09/04/2026,X,-1.00\n", "g.csv", USER)
    with pytest.raises(importer.BankFileError):
        importer.import_bank_file(conn, qfx(("20260904", "-1.00", "Z", "X")), "h.qfx", USER,
                                  account=config.CARDS[0].name)


def test_uncertain_match_waits_in_review_and_merges(conn, subs):
    importer.import_pending_paste(conn, "WM SUPERCENTER #100\nPending\nSep 4\n$31.47\n", USER, today=OPEN)
    r = importer.import_bank_file(conn, qfx(("20260905", "-33.47", "U1", "WM SUPERCENTER #100 SPRINGFIELD IL")),
                                  "i.qfx", USER)
    (new_id, old_id, _), = r.uncertain
    s = budget.summary(conn, P, today=OPEN)
    assert line(s, "Grocery").actual == 3147 and s.pending_review == 1     # the flagged row isn't counted
    store.resolve_possible_duplicate(conn, new_id, True, USER)
    conn.commit()
    row = conn.execute("SELECT * FROM transactions").fetchall()
    assert len(row) == 1 and row[0]["id"] == old_id and row[0]["cents"] == -3347 and row[0]["fitid"] == "U1"
    # Re-importing the bank file now finds the bank id on the merged row.
    assert importer.import_bank_file(conn, qfx(("20260905", "-33.47", "U1", "WM SUPERCENTER #100 SPRINGFIELD IL")),
                                     "i.qfx", USER).duplicates == 1


def test_bank_rows_cannot_be_deleted_but_pending_can(conn, subs):
    importer.import_bank_file(conn, qfx(("20260904", "-1.00", "D1", "X")), "j.qfx", USER)
    bank_id = conn.execute("SELECT id FROM transactions").fetchone()["id"]
    with pytest.raises(store.StoreError):
        store.delete_transaction(conn, bank_id, USER)
    importer.import_pending_paste(conn, "SOMEPLACE\nPending\nAug 20\n$5.00\n", USER, today=OPEN)
    pid = conn.execute("SELECT id FROM transactions WHERE status = 'pending'").fetchone()["id"]
    store.delete_transaction(conn, pid, USER)
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1


def test_account_number_is_not_stored_anywhere(conn, subs):
    importer.import_bank_file(conn, qfx(("20260904", "-1.00", "N1", "X")).replace("123", "77776666"), "k.qfx", USER)
    conn.commit()
    dump = "\n".join(conn.iterdump())
    assert "77776666" not in dump


# ── the budget numbers ───────────────────────────────────────────────────────

def _spend(conn, sub, on, cents, name="X"):
    store.add_transaction(conn, account_id=db.account_id(conn, config.ACCOUNT_CHECKING), on=on, merchant=name,
                          cents=-cents, status="posted", source="bank", username=USER, subcategory_id=sub)


def test_envelope_partial_then_over_then_closed(conn, subs):
    store.set_plan(conn, P, subs["grocery"], 60000, USER)
    _spend(conn, subs["grocery"], IN_P, 41200)
    g = line(budget.summary(conn, P, today=OPEN), "Grocery")
    assert (g.state, g.counted) == ("partial", 60000)            # the plan still counts (yellow)
    _spend(conn, subs["grocery"], IN_P, 25000)
    g = line(budget.summary(conn, P, today=OPEN), "Grocery")
    assert (g.state, g.counted) == ("over", 66200)
    g = line(budget.summary(conn, P, today=LATER), "Grocery")
    assert (g.state, g.counted) == ("over", 66200)


def test_unspent_envelope_counts_zero_once_the_period_ends(conn, subs):
    store.set_plan(conn, P, subs["restaurants"], 20000, USER)
    assert line(budget.summary(conn, P, today=OPEN), "Restaurants").counted == 20000
    r = line(budget.summary(conn, P, today=LATER), "Restaurants")
    assert (r.state, r.counted) == ("unspent", 0)


def test_refund_reduces_spending(conn, subs):
    _spend(conn, subs["grocery"], IN_P, 5000)
    _spend(conn, subs["grocery"], IN_P, -1000)                     # a $10 refund
    assert line(budget.summary(conn, P, today=OPEN), "Grocery").actual == 4000


def test_recurring_envelope_paid_and_slipped(conn, subs):
    store.set_plan(conn, P, subs["phone"], 8500, USER)
    store.set_plan(conn, P, subs["insurance"], 12000, USER)
    s = budget.summary(conn, P, today=OPEN)
    phone = line(s, "Phone")
    assert (phone.state, phone.counted, phone.recurring, phone.due_day) == ("planned", 8500, True, 6)
    _spend(conn, subs["phone"], IN_P, 8712)
    _spend(conn, subs["insurance"], date(2026, 9, 12), 12000)      # slipped into the next period
    s, nxt = budget.summaries(conn, P, P + 1, today=LATER)
    assert (line(s, "Phone").state, line(s, "Phone").counted) == ("over", 8712)
    # Plain envelope rules, no guessing: nothing posted in P, so P counts 0 once
    # it ends, and the next period counts what posted there.
    assert (line(s, "Car Insurance").state, line(s, "Car Insurance").counted) == ("unspent", 0)
    assert (line(nxt, "Car Insurance").state, line(nxt, "Car Insurance").counted) == ("done", 12000)


def test_recurring_envelope_that_never_posts(conn, subs):
    store.set_plan(conn, P, subs["insurance"], 12000, USER)
    assert line(budget.summary(conn, P, today=OPEN), "Car Insurance").counted == 12000   # open: its plan counts
    ins = line(budget.summary(conn, P, today=LATER), "Car Insurance")
    assert (ins.state, ins.counted) == ("unspent", 0)                                    # ended: nothing did


def test_bills_become_recurring_envelopes(tmp_path):
    # A database from before 2026-11: no `recurring` column, lines of kind 'bill'.
    import sqlite3
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.executescript(db.SCHEMA.replace("    recurring    INTEGER NOT NULL DEFAULT 0,\n", ""))
    raw.execute("INSERT INTO sections (name, sort) VALUES ('UTILITIES', 0)")
    raw.execute("INSERT INTO subcategories (section_id, name, kind, due_day, due_note) "
                "VALUES (1, 'Phone', 'bill', 12, '12th'), (1, 'Water', 'envelope', NULL, NULL)")
    raw.commit()
    raw.close()
    c = db.connect(path)
    rows = {r["name"]: (r["kind"], r["recurring"], r["due_day"]) for r in c.execute("SELECT * FROM subcategories")}
    assert rows["Phone"] == ("envelope", 1, 12) and rows["Water"] == ("envelope", 0, None)
    c.close()


def test_carry_forward_chain(conn, subs):
    store.set_carry_forward_start(conn, P, 100000, USER)           # $1,000.00 in checking on Aug 28
    store.set_plan(conn, P, subs["paycheck"], 240000, USER)
    store.set_plan(conn, P, subs["grocery"], 60000, USER)
    store.add_adjustment(conn, P, subs["phone"], 8500, "from the old sheet", USER)
    first, second = budget.summaries(conn, P, P + 1, today=OPEN)
    assert first.checking_start == 100000
    assert first.income == 240000 and first.spent == 60000 + 8500
    assert first.amount_left == 100000 + 240000 - 68500
    assert second.checking_start == first.amount_left
    before = budget.summary(conn, P - 1, today=OPEN)
    assert before.checking_start is None                           # before the chain starts


def test_section_totals_and_uncategorized(conn, subs):
    _spend(conn, subs["grocery"], IN_P, 1000)
    _spend(conn, None, IN_P, 250)
    s = budget.summary(conn, P, today=OPEN)
    assert s.section_totals()["FOOD"] == 1000 and s.uncategorized_spent == 250 and s.spent == 1250


def test_due_in_handles_both_months_and_short_months():
    p = periods.period_for(date(2027, 1, 30))                      # Jan 29 - Feb 11, 2027
    assert budget.due_in(30, p) and budget.due_in(5, p) and not budget.due_in(20, p)
    feb = periods.period_for(date(2027, 2, 26))                    # Feb 26 - Mar 11: the 31st means Feb 28
    assert budget.due_in(31, feb)


def test_card_payments_pair_into_transfers_and_leftovers_stay_expenses(conn, subs):
    store.add_subcategory(conn, "DEBT", "Credit Card", "envelope", USER, recurring=True)
    importer.import_bank_file(conn, qfx(("20240808", "-200.00", "K0", "BLUEBANK CREDIT CRD AUTOPAY"),
                                        ("20260120", "-500.00", "K1", "BLUEBANK CREDIT CRD EPAY")), "k.qfx", USER)
    r = importer.import_bank_file(conn, qfx(("20260116", "500.00", "K2", "Payment Thank You - Web"),
                                            ("20260110", "-25.10", "K3", "AMAZON MKTPL"), card=True), "l.qfx", USER)
    assert r.card_payments == {"paired": 1, "unpaired_checking": 1, "unpaired_card": 0}
    kinds = {row["fitid"]: (row["kind"], row["subcategory_id"]) for row in conn.execute("SELECT * FROM transactions")}
    credit_card_line = store.subcategory_id(conn, "DEBT", "Credit Card")
    assert kinds["K1"] == ("transfer", None) and kinds["K2"] == ("transfer", None)   # 4 days apart, web payment
    assert kinds["K0"] == ("spend", credit_card_line)        # paid for purchases from before the card file
    assert kinds["K3"] == ("spend", None)               # the purchase itself counts


def test_bank_amount_wins_over_a_stored_amount_with_the_same_bank_id(conn, subs):
    store.add_transaction(conn, account_id=db.account_id(conn, config.ACCOUNT_CHECKING), on=date(2026, 10, 13),
                          merchant="Walmart", cents=-3277, status="posted", source="bank", username=USER,
                          subcategory_id=subs["grocery"], fitid="W1")
    r = importer.import_bank_file(conn, qfx(("20261013", "32.77", "W1", "WAL-MART  0  SPRINGFIELD IL")), "m.qfx", USER)
    assert r.duplicates == 1 and r.corrected and \
        conn.execute("SELECT cents FROM transactions WHERE fitid = 'W1'").fetchone()[0] == 3277


def test_backup_copies_checks_and_prunes(conn, subs, tmp_path, monkeypatch):
    import backup
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    root = tmp_path / "backups"
    for day in range(1, 17):                                   # 16 nights in October
        backup.backup(today=date(2026, 10, day), root=root)
    backup.backup(today=date(2026, 11, 1), root=root)
    daily = sorted(p.name for p in (root / "daily").glob("*.db"))
    assert len(daily) == backup.KEEP_DAILY and daily[-1] == "balance-2026-11-01.db"
    assert sorted(p.name for p in (root / "monthly").glob("*.db")) == ["balance-2026-10.db", "balance-2026-11.db"]
    copy = db.connect(root / "daily" / "balance-2026-11-01.db")
    assert copy.execute("SELECT COUNT(*) FROM subcategories WHERE name = 'Grocery'").fetchone()[0] == 1


def test_recurring_envelopes_are_left_out_of_the_pace_tracker(conn, subs):
    # A mortgage paid on day 3 isn't a pace: 14 days of it would be absurd.
    day3 = periods.period_at(P).start + timedelta(days=2)
    store.set_plan(conn, P, subs["phone"], 100000, USER)
    store.set_plan(conn, P, subs["restaurants"], 15000, USER)
    _spend(conn, subs["phone"], day3, 100000)
    _spend(conn, subs["restaurants"], day3, 1500)
    pace = budget.pace_outlook(conn, budget.summary(conn, P, today=day3), today=day3)
    assert [row[0] for row in pace.lines] == ["Restaurants"]


def test_section_budgets_compare_spent_with_plans(conn, subs):
    store.set_plan(conn, P, subs["grocery"], 60000, USER)
    store.set_plan(conn, P, subs["restaurants"], 20000, USER)
    _spend(conn, subs["grocery"], IN_P, 41200)
    _spend(conn, subs["insurance"], IN_P, 12000)             # spent with no plan
    b = {name: (spent, planned) for name, spent, planned in budget.summary(conn, P, today=OPEN).section_budgets()}
    assert b["FOOD"] == (41200, 80000)                       # real spending, not the counted plan
    assert b["TRANSPORTATION"] == (12000, None)
    assert "GIVE" not in b


def test_pending_restaurant_repasted_with_tip_then_posted(conn, subs):
    store.add_rule(conn, "garden grill", None, None, config.RULE_CATEGORIZE, subs["restaurants"], USER,
                   display="Rose's Garden Grill")
    importer.import_pending_paste(conn, "CKEROSE'S GARDEN GRILL SHELBYVILLE IL\nPending\nSep 4\n$120.54\n", USER, today=OPEN)
    r = importer.import_pending_paste(conn, "CKEROSE'S GARDEN GRILL 100 MAIN ST SHELBYVILLE IL\nPending\nSep 5\n$146.54\n",
                                      USER, today=OPEN)
    assert not r.added and len(r.upgraded) == 1
    rows = conn.execute("SELECT * FROM transactions").fetchall()
    assert len(rows) == 1 and (rows[0]["cents"], rows[0]["status"], rows[0]["date"]) == (-14654, "pending", "2026-09-04")
    # The same paste again changes nothing; the bank file then posts it.
    assert importer.import_pending_paste(conn, "CKEROSE'S GARDEN GRILL 100 MAIN ST SHELBYVILLE IL\nPending\nSep 5\n$146.54\n",
                                         USER, today=OPEN).duplicates == 1
    importer.import_bank_file(conn, qfx(("20260906", "-146.54", "CH1", "CKE*ROSE'S GARDEN GRILL SHELBYVILLE IL")), "c.qfx", USER)
    rows = conn.execute("SELECT * FROM transactions").fetchall()
    assert len(rows) == 1 and (rows[0]["status"], rows[0]["fitid"]) == ("posted", "CH1")


def test_safe_to_spend_is_the_lowest_point_ahead(conn, subs):
    # P ends with $1,000 + 2,400 - 2,000 = $1,400; the next period plans $3,000
    # against a $2,400 paycheck, so it ends $600 lower: that's the real cushion.
    store.set_carry_forward_start(conn, P, 100000, USER)
    store.set_plan(conn, P, subs["paycheck"], 240000, USER)
    store.set_plan(conn, P, subs["grocery"], 200000, USER)
    store.set_plan(conn, P + 1, subs["paycheck"], 240000, USER)
    store.set_plan(conn, P + 1, subs["grocery"], 300000, USER)
    first, second = budget.summaries(conn, P, P + 1, today=OPEN)
    assert (first.amount_left, second.amount_left) == (140000, 80000)
    safe = budget.safe_to_spend(conn, P, today=OPEN)
    assert safe.cents == 80000 and safe.low.index == P + 1 and not safe.this_period
    # a later period that never dips below this period's cushion leaves it as the limit
    assert budget.safe_to_spend(conn, P + 1, today=OPEN).this_period


def test_safe_to_spend_goes_negative_when_a_shortfall_is_coming(conn, subs):
    store.set_carry_forward_start(conn, P, 10000, USER)
    store.set_plan(conn, P, subs["paycheck"], 240000, USER)
    store.set_plan(conn, P + 1, subs["grocery"], 400000, USER)
    assert budget.safe_to_spend(conn, P, today=OPEN).cents < 0
    assert budget.safe_to_spend(conn, P - 5, today=OPEN) is None       # chain hasn't started there
