"""
test_bankcheck.py: the bank's checking balance against Balance's records (bankcheck.py).
"""

from datetime import date

import bankcheck
import config
import db
import importer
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
