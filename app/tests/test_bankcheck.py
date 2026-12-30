"""
test_bankcheck.py: the bank's checking balance against Balance's records (bankcheck.py).
"""

from datetime import date

import bankcheck
import config
import db
import importer
import periods
import store
from conftest import USER


def _chk(conn):
    return db.account_id(conn, config.ACCOUNT_CHECKING)


def _add(conn, cents, status="posted", on="2026-11-10", **kw):
    return store.add_transaction(conn, account_id=_chk(conn), on=on, merchant=kw.pop("merchant", "Shop"),
                                 cents=cents, status=status, source=kw.pop("source", "bank"),
                                 username=USER, **kw)


def _snap(conn, cents, as_of="2026-11-12", source="bank-file"):
    conn.execute("INSERT INTO balance_snapshots (account_id, as_of, cents, source) VALUES (?, ?, ?, ?)",
                 (_chk(conn), as_of, cents, source))


def test_no_bank_balance_yet(conn):
    assert bankcheck.check(conn) is None


def test_matches_posted_rows_and_leaves_out_typed_entries(conn):
    _add(conn, 300000, merchant="Paycheck")
    _add(conn, -4120)
    _add(conn, -2500, status="manual", source="chat")        # typed: the bank doesn't know yet
    _add(conn, -999, on="2026-11-13")                        # after the snapshot
    _snap(conn, 295880)
    c = bankcheck.check(conn)
    assert (c.bank_cents, c.balance_cents, c.diff_cents, c.level) == (295880, 295880, 0, "match")
    assert "to the cent" in c.explain()


def test_pending_rows_count_only_against_a_pending_list(conn):
    _add(conn, 100000)
    _add(conn, -5000, status="pending", source="pending-paste")
    _snap(conn, 100000, source="bank-file")
    assert bankcheck.check(conn).diff_cents == 0             # the ledger balance leaves pending out
    _snap(conn, 95000, as_of="2026-11-12T14:25:36", source="pending-paste")
    c = bankcheck.check(conn)                                # the latest snapshot wins
    assert (c.diff_cents, c.pending_counted) == (0, 1)


def test_split_charge_counts_once_and_duplicates_not_at_all(conn):
    _add(conn, 100000)
    parent = _add(conn, -6000, fitid="F1")
    a = store.add_subcategory(conn, "FOOD", "Grocery", "envelope", USER)
    b = store.add_subcategory(conn, "HOUSING", "Household Goods", "envelope", USER)
    store.split_transaction(conn, parent, [(a, 4000), (b, 2000)], USER)
    first = _add(conn, -1500)
    _add(conn, -1500, possible_duplicate_of=first)
    _snap(conn, 92500)
    assert bankcheck.check(conn).diff_cents == 0


def test_levels(conn):
    _add(conn, 100000)
    for bank, level in ((100500, "match"), (99000, "close"), (101499, "close"), (101500, "off"), (97000, "off")):
        _snap(conn, bank)
        assert bankcheck.check(conn).level == level, bank
    c = bankcheck.check(conn)
    assert c.diff_cents == -3000 and "missing here" in c.explain()


# ── a starting balance, and rows from before it ──────────────────────────────

def _history(conn):
    """A year of rows, a starting balance for the period with Nov 10 in it, and one file's balance."""
    start = periods.period_for(date(2026, 11, 10))
    for m in range(1, 11):
        _add(conn, 200000, on=f"2026-{m:02}-03", merchant="Paycheck")
        _add(conn, -150000, on=f"2026-{m:02}-05")
    assert start.start > date(2026, 10, 5)
    store.set_carry_forward_start(conn, start.index, 100000 + 10 * 50000, USER)     # $1,000 before any of it
    _add(conn, -4120, on=start.start.isoformat())                                   # the first day counts
    _snap(conn, 600000 - 4120)
    return start


def test_rows_from_before_the_starting_balance_arent_counted_twice(conn):
    _history(conn)
    assert bankcheck.check(conn).diff_cents == 0


def test_moving_the_start_back_to_the_beginning_still_matches(conn):
    _history(conn)
    store.set_carry_forward_start(conn, periods.period_for(date(2026, 1, 3)).index, 100000, USER)
    assert bankcheck.check(conn).diff_cents == 0


def test_a_real_gap_after_the_start_is_still_found(conn):
    _history(conn)
    _snap(conn, 600000 - 4120 - 2500)                        # a $25 charge that never got imported
    c = bankcheck.check(conn)
    assert (c.diff_cents, c.level) == (-2500, "off")


def test_a_balance_from_before_the_start_has_nothing_to_compare(conn):
    start = periods.period_for(date(2026, 11, 10))
    store.set_carry_forward_start(conn, start.index, 100000, USER)
    _add(conn, -5000, on="2026-09-01")
    _snap(conn, 95000, as_of="2026-09-02")
    assert bankcheck.check(conn) is None


def test_an_old_file_imported_later_doesnt_become_the_latest(conn):
    _history(conn)
    _snap(conn, 123, as_of="2026-06-30")
    assert bankcheck.check(conn).date == "2026-11-12"


def test_a_dry_run_import_reports_the_check(conn):
    qfx = """OFXHEADER:100
<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKACCTFROM><ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261110<TRNAMT>-41.20<FITID>A1<NAME>WALMART</STMTTRN>
</BANKTRANLIST>
<LEDGERBAL><BALAMT>958.80<DTASOF>20261112</LEDGERBAL>
</STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>"""
    _add(conn, 100000, on="2026-11-01")
    conn.commit()
    r = importer.import_bank_file(conn, qfx, "test.qfx", USER, commit=False)
    assert r.bank_check is not None and r.bank_check.diff_cents == 0
    assert conn.execute("SELECT COUNT(*) FROM balance_snapshots").fetchone()[0] == 0   # rolled back


def test_period_page_shows_the_check(client):
    c = db.connect(db.DB_PATH)
    chk = db.account_id(c, config.ACCOUNT_CHECKING)
    # the client fixture's rows: -41.20, -15.00, -9.00 today
    c.execute("INSERT INTO balance_snapshots (account_id, as_of, cents, source) VALUES (?, ?, ?, 'bank-file')",
              (chk, date.today().isoformat(), -6520))
    c.commit()
    page = client.get("/").get_data(as_text=True)
    assert "Bank Check: matches" in page
    c.execute("INSERT INTO balance_snapshots (account_id, as_of, cents, source) VALUES (?, ?, ?, 'bank-file')",
              (chk, date.today().isoformat(), -2520))
    c.commit()
    c.close()
    page = client.get("/").get_data(as_text=True)
    assert "Bank Check: $40.00 apart." in page
