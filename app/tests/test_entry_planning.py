"""
test_entry_planning.py: Quick Add, Upload, Plans, Rules and More, through
the test client against a temporary budget (the `client` fixture in
conftest.py).
"""

import io
from datetime import date, timedelta

import db
import periods
from conftest import form_token


def rows(sql, *args):
    return db.connect().execute(sql, args).fetchall()


def test_more_and_pages_render(client):
    for url in ("/more", "/add", "/upload", "/plans", "/rules", "/recurring"):
        r = client.get(url, follow_redirects=True)
        assert r.status_code == 200, url
    html = client.get("/").get_data(as_text=True)
    assert "Budget by Section" in html and "of $600.00" in html and ">7%<" in html   # Food: $41.20 of $600.00
    assert "recurring lines" in client.get("/recurring").get_data(as_text=True)


def test_quick_add_then_bank_confirms_it(client):
    today = date.today()
    r = client.post("/add", data={"csrf_token": form_token(client, "/add"), "amount": "$64.18",
                                  "quick": str(client.ids["grocery"]), "merchant": "Greenleaf",
                                  "date": today.isoformat()})
    assert r.status_code == 302
    (t,) = rows("SELECT * FROM transactions WHERE merchant = 'Greenleaf'")
    assert (t["cents"], t["status"], t["source"], t["detail_group"]) == (-6418, "manual", "quick-add", "Groceries")
    # The bank file brings the same charge the next day: it confirms the typed row.
    qfx = (f"<OFX><BANKMSGSRSV1><STMTTRN><DTPOSTED>{(today + timedelta(days=1)):%Y%m%d}<TRNAMT>-64.18"
           f"<FITID>HV1<NAME>GREENLEAF SPRINGFIELD IL</STMTTRN></BANKMSGSRSV1></OFX>")
    r = client.post("/upload", data={"csrf_token": form_token(client, "/upload"), "kind": "file",
                                     "file": (io.BytesIO(qfx.encode()), "test.qfx")},
                    content_type="multipart/form-data")
    assert r.status_code == 200 and "1 pending or typed entry posted or updated" in r.get_data(as_text=True)
    (t,) = rows("SELECT * FROM transactions WHERE merchant = 'Greenleaf'")
    assert (t["status"], t["fitid"]) == ("posted", "HV1")


def test_quick_add_needs_amount_and_category(client):
    r = client.post("/add", data={"csrf_token": form_token(client, "/add"), "amount": "abc", "merchant": "X"})
    assert "doesn&#39;t look like money" in r.get_data(as_text=True)
    r = client.post("/add", data={"csrf_token": form_token(client, "/add"), "amount": "5", "merchant": "X"})
    assert "Choose a category" in r.get_data(as_text=True)


def test_upload_pending_paste(client):
    today = date.today()
    paste = f"SONIC DRIVE IN\nPending\n{today:%b} {today.day}\n$8.50\n$1,000.00\n"
    r = client.post("/upload", data={"csrf_token": form_token(client, "/upload"), "kind": "paste", "paste": paste})
    assert r.status_code == 200 and "$1,000.00" in r.get_data(as_text=True)
    assert rows("SELECT status FROM transactions WHERE merchant = 'SONIC DRIVE IN'")[0]["status"] == "pending"


def test_upload_csv_without_account_is_refused(client):
    r = client.post("/upload", data={"csrf_token": form_token(client, "/upload"), "kind": "file",
                                     "file": (io.BytesIO(b"Date,Description,Amount\n10/01/2026,X,-1\n"), "a.csv")},
                    content_type="multipart/form-data", follow_redirects=True)
    assert "doesn&#39;t say which account" in r.get_data(as_text=True)


def test_plans_save_and_fill(client):
    now = periods.period_for(date.today()).index
    sid = client.ids["grocery"]
    r = client.post(f"/plans/{now + 1}", data={"csrf_token": form_token(client, f"/plans/{now + 1}"),
                                               f"plan-{sid}": "650"})
    assert r.status_code == 302
    assert rows("SELECT cents FROM plans WHERE period_index = ? AND subcategory_id = ?", now + 1, sid)[0][0] == 65000
    # Fill the period after from it.
    client.post(f"/plans/{now + 2}/fill", data={"csrf_token": form_token(client, f"/plans/{now + 2}")})
    assert rows("SELECT cents FROM plans WHERE period_index = ? AND subcategory_id = ?", now + 2, sid)[0][0] == 65000
    # Blank removes a plan.
    client.post(f"/plans/{now + 2}", data={"csrf_token": form_token(client, f"/plans/{now + 2}"), f"plan-{sid}": ""})
    assert not rows("SELECT cents FROM plans WHERE period_index = ? AND subcategory_id = ?", now + 2, sid)


def test_rules_add_applies_and_delete(client):
    r = client.post("/rules", data={"csrf_token": form_token(client, "/rules"), "pattern": "caseys",
                                    "category": str(client.ids["grocery"]), "display": "Casey's"})
    assert r.status_code == 302
    assert {t["subcategory_id"] for t in rows("SELECT subcategory_id FROM transactions WHERE bank_description LIKE 'CASEYS%' "
                                               "OR merchant LIKE 'CASEYS%'")} == {client.ids["grocery"]}
    (rule,) = rows("SELECT id FROM merchant_rules WHERE pattern = 'caseys'")
    client.post(f"/rules/{rule['id']}/delete", data={"csrf_token": form_token(client, "/rules")})
    assert not rows("SELECT id FROM merchant_rules")
    r = client.post("/rules", data={"csrf_token": form_token(client, "/rules"), "pattern": "x | around noon",
                                    "category": "ignore"}, follow_redirects=True)
    assert "don&#39;t understand" in r.get_data(as_text=True)
