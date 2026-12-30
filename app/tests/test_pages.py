"""
test_pages.py: the budget pages, through Flask's test client against a
temporary database: they need sign-in, they render with real-looking data,
and their forms change what they should (and refuse posts without the
form token).
"""

import re
from datetime import date

import pytest

import db
from conftest import USER


def token(client, url):
    return re.search(r'name="csrf_token" value="([^"]+)"', client.get(url).get_data(as_text=True)).group(1)


def test_pages_need_sign_in(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "x.db")
    import app as appmod
    c = appmod.app.test_client()
    for url in ("/", "/transactions", "/review", "/period/0", "/transaction/1"):
        assert c.get(url).status_code == 302


def test_period_page_shows_the_numbers(client):
    html = client.get("/").get_data(as_text=True)
    assert "Amount Left" in html and "Grocery" in html and "$41.20" in html and "of $600.00" in html
    assert "$24.00 spent here isn't categorized" in html
    assert client.get("/period/-60").status_code == 200       # history before the anchor


def test_transactions_and_search(client):
    html = client.get("/transactions").get_data(as_text=True)
    assert "Walmart" in html and "Uncategorized" in html
    assert "Walmart" not in client.get("/transactions?q=caseys").get_data(as_text=True)


def test_review_group_categorizes_and_remembers(client):
    html = client.get("/review").get_data(as_text=True)
    ids = re.search(r'name="ids" value="([\d,]+)"', html).group(1)
    assert len(ids.split(",")) == 2                            # both Casey's charges in one group
    r = client.post("/review/group", data={"csrf_token": token(client, "/review"), "ids": ids,
                                           "category": str(client.ids["grocery"]), "merchant": "Casey's",
                                           "remember": "1"})
    assert r.status_code == 302
    c = db.connect()
    rows = c.execute("SELECT merchant, subcategory_id FROM transactions WHERE bank_description LIKE 'CASEYS%'").fetchall()
    assert [tuple(r) for r in rows] == [("Casey's", client.ids["grocery"])] * 2
    assert c.execute("SELECT pattern FROM merchant_rules").fetchone()[0] == "caseys"
    assert "Nothing to review" in client.get("/review").get_data(as_text=True)


def test_transaction_edit_and_token_required(client):
    c = db.connect()
    tid = c.execute("SELECT id FROM transactions WHERE merchant = 'Walmart'").fetchone()[0]
    assert client.post(f"/transaction/{tid}", data={"category": "ignore"}).status_code == 400   # no token
    r = client.post(f"/transaction/{tid}", data={"csrf_token": token(client, f"/transaction/{tid}"),
                                                 "category": "ignore", "merchant": "Walmart", "note": "test"})
    assert r.status_code == 302
    row = db.connect().execute("SELECT kind, note FROM transactions WHERE id = ?", (tid,)).fetchone()
    assert tuple(row) == ("ignore", "test")


def test_period_page_can_list_every_envelope(client):
    # An envelope with no plan and nothing spent is left off unless All is chosen.
    c = db.connect()
    c.execute("INSERT INTO subcategories (section_id, name, kind, sort, active) "
              "SELECT section_id, 'Quiet Envelope', 'envelope', 99, 1 FROM subcategories WHERE id = ?",
              (client.ids["grocery"],))
    c.commit()
    short = client.get("/").get_data(as_text=True)
    assert "Quiet Envelope" not in short and "with no plan and nothing spent" in short
    assert 'class="subcard section-card"' in short           # envelopes grouped in section sub-cards
    full = client.get("/?envelopes=all").get_data(as_text=True)
    assert "Quiet Envelope" in full and "Grocery" in full
