"""
test_split.py: splitting one charge between budget lines, and spreading a big
charge over the payments it will be paid in. Both leave the original row in
place but ignored, with child rows that count (store.py explains why).
"""

from datetime import date, timedelta

import pytest

import budget
import config
import db
import importer
import periods
import store
from conftest import USER
from ledger import Incoming
from test_api import api, get, post  # noqa: F401  (api fixture)


def _setup(conn):
    chk = db.account_id(conn, config.ACCOUNT_CHECKING)
    card = db.account_id(conn, config.ACCOUNT_CARD)
    grocery = store.add_subcategory(conn, "FOOD", "Grocery", "envelope", USER)
    house = store.add_subcategory(conn, "HOUSING", "Household Goods", "envelope", USER)
    vet = store.add_subcategory(conn, "PETS", "Vet", "envelope", USER)
    return chk, card, grocery, house, vet


def _spent(conn, on, sub):
    s = budget.summary(conn, periods.period_for(on).index)
    return next((l.actual for l in s.lines if l.subcategory_id == sub), 0)


def _charge(conn, acct, cents, sub, fitid="a", on=None):
    return store.add_transaction(conn, account_id=acct, on=on or date.today(), merchant="Walmart", cents=cents,
                                 status="posted", source="bank", username=USER, subcategory_id=sub, fitid=fitid)


def test_split_keeps_the_total_and_moves_it_between_lines(conn):
    chk, card, grocery, house, vet = _setup(conn)
    t = _charge(conn, chk, -6000, grocery)
    store.split_transaction(conn, t, [(grocery, 4500), (house, 1500)], USER)
    today = date.today()
    assert _spent(conn, today, grocery) == 4500 and _spent(conn, today, house) == 1500
    assert conn.execute("SELECT kind FROM transactions WHERE id = ?", (t,)).fetchone()["kind"] == "ignore"


def test_split_must_add_up_and_can_be_redone_or_undone(conn):
    chk, card, grocery, house, vet = _setup(conn)
    t = _charge(conn, chk, -6000, grocery)
    today = date.today()
    with pytest.raises(store.StoreError, match="short"):
        store.split_transaction(conn, t, [(grocery, 4500), (house, 1000)], USER)
    store.split_transaction(conn, t, [(grocery, 4500), (house, 1500)], USER)
    store.split_transaction(conn, t, [(grocery, 3000), (house, 3000)], USER)     # redo replaces
    assert _spent(conn, today, house) == 3000
    store.undo_split(conn, t, USER)
    assert _spent(conn, today, grocery) == 6000 and _spent(conn, today, house) == 0
    assert conn.execute("SELECT COUNT(*) FROM transactions WHERE parent_id = ?", (t,)).fetchone()[0] == 0


def test_a_split_charge_cant_be_recategorized_by_hand(conn):
    chk, card, grocery, house, vet = _setup(conn)
    t = _charge(conn, chk, -6000, grocery)
    store.split_transaction(conn, t, [(grocery, 4500), (house, 1500)], USER)
    with pytest.raises(store.StoreError, match="Undo the split"):
        store.categorize(conn, t, USER, subcategory_id=house)


def test_reimporting_the_bank_line_does_not_bring_the_charge_back(conn):
    chk, card, grocery, house, vet = _setup(conn)
    inc = Incoming(date=date.today(), description="WALMART 1", cents=-6000, source=config.SOURCE_BANK, fitid="f1")
    importer._run(conn, [inc], config.ACCOUNT_CHECKING, USER, "bank-file")
    t = conn.execute("SELECT id FROM transactions WHERE fitid = 'f1'").fetchone()["id"]
    store.categorize(conn, t, USER, subcategory_id=grocery)
    store.split_transaction(conn, t, [(grocery, 4500), (house, 1500)], USER)
    r = importer._run(conn, [inc], config.ACCOUNT_CHECKING, USER, "bank-file")
    assert r.duplicates == 1 and not r.added
    assert _spent(conn, date.today(), grocery) == 4500


def test_bank_changing_the_amount_unwinds_the_split(conn):
    chk, card, grocery, house, vet = _setup(conn)
    t = _charge(conn, chk, -6000, grocery)
    store.split_transaction(conn, t, [(grocery, 4500), (house, 1500)], USER)
    store.correct_amount(conn, t, -6100, USER, "test")
    row = conn.execute("SELECT kind, note FROM transactions WHERE id = ?", (t,)).fetchone()
    assert row["kind"] == "spend" and "Split it again" in row["note"]
    assert conn.execute("SELECT COUNT(*) FROM transactions WHERE parent_id = ?", (t,)).fetchone()[0] == 0


def test_spread_counts_payments_when_they_come_out(conn):
    chk, card, grocery, house, vet = _setup(conn)
    today = date.today()
    t = _charge(conn, card, -30000, vet, fitid="v1")
    dates = [today + timedelta(days=30 * n) for n in range(3)]
    ids = store.spread_charge(conn, t, [(d, 10400) for d in dates], USER)
    assert len(ids) == 3
    assert _spent(conn, dates[0], vet) == 10400 and _spent(conn, dates[2], vet) == 10400
    assert "12.00 more" in conn.execute("SELECT note FROM transactions WHERE id = ?", (t,)).fetchone()["note"]
    # the bank's line for a payment confirms the typed one (same amount, near its date)
    inc = Incoming(date=dates[1] + timedelta(days=1), description="MY CARD PLAN", cents=-10400,
                   source=config.SOURCE_BANK, fitid="p2")
    r = importer._run(conn, [inc], config.ACCOUNT_CARD, USER, "bank-file")
    assert not r.added and (len(r.upgraded) == 1 or len(r.uncertain) == 1)


def test_undo_refused_once_a_payment_has_posted(conn):
    chk, card, grocery, house, vet = _setup(conn)
    today = date.today()
    t = _charge(conn, card, -30000, vet, fitid="v1")
    ids = store.spread_charge(conn, t, [(today, 15000), (today + timedelta(days=30), 15000)], USER)
    conn.execute("UPDATE transactions SET status = 'posted', fitid = 'x' WHERE id = ?", (ids[0],))
    with pytest.raises(store.StoreError, match="already posted"):
        store.undo_split(conn, t, USER)


def test_api_split_and_undo(api):
    c = db.connect()
    chk = db.account_id(c, config.ACCOUNT_CHECKING)
    house = store.add_subcategory(c, "HOUSING", "Household Goods", "envelope", USER)
    t = _charge(c, chk, -3000, api.ids["grocery"])
    c.commit()
    out = post(api, f"/api/transactions/{t}/split",
               {"parts": [{"category_id": house, "amount": "10.00"},
                          {"category_id": api.ids["grocery"], "amount": "20.00"}]})
    assert [p["amount"]["cents"] for p in out["pieces"]] == [-1000, -2000]
    bad = api.post(f"/api/transactions/{t}/split", json={"parts": [{"category_id": house, "amount": "1.00"},
                   {"category_id": house, "amount": "2.00"}]}, headers=api.auth)
    assert bad.status_code == 400 and "add up" in bad.get_json()["errors"][0]
    back = post(api, f"/api/transactions/{t}/unsplit", {})
    assert back["kind"] == "spend" and back["pieces"] == []
