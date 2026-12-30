"""
test_api.py: the JSON API (api.py) that the MCP server uses. Tokens
are the only way in, browser sessions are refused, dry runs save nothing,
and changes land in the audit log under the token's owner.
"""

from datetime import date

import pytest

import db
import periods
from conftest import USER

TOKEN = "bal_test-token-for-the-api-tests-only"


@pytest.fixture
def api(client):
    """The signed-in test client, plus an API token for USER."""
    import api as apimod
    c = db.connect()
    c.execute("INSERT INTO api_tokens (name, username, token_sha256, created_at) VALUES (?, ?, ?, ?)",
              ("tests", USER, apimod.token_hash(TOKEN), db.now()))
    c.commit()
    client.auth = {"Authorization": f"Bearer {TOKEN}"}
    return client


def get(api, url):
    r = api.get(url, headers=api.auth)
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def post(api, url, payload, status=200):
    r = api.post(url, json=payload, headers=api.auth)
    assert r.status_code == status, r.get_data(as_text=True)
    return r.get_json()


def test_no_token_no_access_and_browser_session_refused(api):
    assert api.get("/api/summary").status_code == 401                         # signed-in browser, no token
    assert api.get("/api/summary", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert api.get("/", headers=api.auth).status_code == 200                   # (the page still works by session)


def test_revoked_token_stops_working(api):
    c = db.connect()
    c.execute("UPDATE api_tokens SET revoked_at = ?", (db.now(),))
    c.commit()
    assert api.get("/api/summary", headers=api.auth).status_code == 401


def test_reading(api):
    s = get(api, "/api/summary")
    assert "$" in s["amount_left"]["text"] and any(l["name"] == "Grocery" for l in s["lines"])
    assert get(api, "/api/categories")[0]["category_id"]
    t = get(api, "/api/transactions?q=caseys")
    assert t["count"] == 2 and all(x["amount"]["cents"] < 0 for x in t["transactions"])
    assert get(api, "/api/review")["counts"]["uncategorized"] == 2
    for view in ("sections", "plans", "yoy", "flow"):
        get(api, f"/api/trends?view={view}")
    now = periods.period_for(date.today()).index
    assert len(get(api, f"/api/periods?from={now - 2}&to={now}")) == 3


def test_import_dry_run_saves_nothing(api):
    today = date.today()
    qfx = (f"<OFX><BANKMSGSRSV1><STMTTRN><DTPOSTED>{today:%Y%m%d}<TRNAMT>-9.99<FITID>API1"
           f"<NAME>SOMEWHERE NEW</STMTTRN></BANKMSGSRSV1></OFX>")
    r = post(api, "/api/import/bank", {"filename": "a.qfx", "text": qfx, "dry_run": True})
    assert r["dry_run"] and r["summary"]["added"] == 1
    assert get(api, "/api/transactions?q=SOMEWHERE")["count"] == 0
    r = post(api, "/api/import/bank", {"filename": "a.qfx", "text": qfx})
    assert get(api, "/api/transactions?q=SOMEWHERE")["count"] == 1


def test_changes_go_under_the_tokens_owner(api):
    grocery = api.ids["grocery"]
    t = get(api, "/api/transactions?q=caseys")["transactions"][0]
    out = post(api, f"/api/transactions/{t['id']}", {"category_id": grocery, "merchant": "Casey's", "remember": True})
    assert out["category"] == "FOOD/Grocery" and out["rule_saved"] and out["rule_applied_to_others"] == 1
    added = post(api, "/api/transactions", {"amount": "12.50", "category_id": grocery, "merchant": "Greenleaf"}, 201)
    assert added["amount"]["cents"] == -1250 and added["status"] == "manual"
    now = periods.period_for(date.today()).index
    post(api, "/api/plans", {"period": now + 1, "category_id": grocery, "amount": "650"})
    who = {r[0] for r in db.connect().execute(
        "SELECT username FROM audit_log WHERE action IN ('transaction-categorized', 'transaction-added', 'plan-set', 'rule-added')")}
    assert who == {USER}


def test_bad_requests_say_why(api):
    r = api.post("/api/transactions", json={"amount": "abc", "category_id": 1, "merchant": "X"}, headers=api.auth)
    assert r.status_code == 400 and "isn't an amount" in r.get_json()["errors"][0]
    r = api.post("/api/rules", json={"pattern": "x | sometimes", "kind": "ignore"}, headers=api.auth)
    assert r.status_code == 400
    r = api.post("/api/transactions/999999", json={"note": "x"}, headers=api.auth)
    assert r.status_code == 404


def test_funds_move_undo_and_rollover(api):
    import store
    c = db.connect()
    p = periods.period_for(date.today()).index
    xmas = store.add_subcategory(c, "EVENTS + HOLIDAYS", "Christmas", "envelope", USER)
    vac = store.add_subcategory(c, "EVENTS + HOLIDAYS", "Vacation", "envelope", USER)
    store.set_plan(c, p, xmas, 40000, USER)
    store.make_fund(c, xmas, p, USER)
    store.make_fund(c, vac, p, USER)
    c.commit()
    f = get(api, "/api/funds")
    assert f["in_funds"]["cents"] == 40000 and {x["name"] for x in f["funds"]} == {"Christmas", "Vacation"}
    r = post(api, "/api/funds/move", {"from_category_id": xmas, "to_category_id": vac, "amount": "150.00"})
    holds = {x["name"]: x["holds"]["cents"] for x in r["funds"]}
    assert holds == {"Christmas": 25000, "Vacation": 15000}
    move_id = r["moves_this_period"][0]["id"]
    r = post(api, "/api/funds/move", {"from_category_id": xmas, "to_category_id": None})   # empty it
    assert r["moved"]["cents"] == 25000
    post(api, "/api/funds/move", {"from_category_id": vac, "to_category_id": None, "amount": "999.00"}, status=400)
    r = post(api, f"/api/funds/move/{move_id}/undo", {})
    assert len(r["moves_this_period"]) == 1
    grocery = api.ids["grocery"]
    r = post(api, "/api/funds/rollover", {"category_id": grocery, "targets": [{"category_id": vac, "percent": 100}]})
    assert r["rollovers"][0]["targets"][0]["name"] == "Vacation"
    post(api, "/api/funds/rollover", {"category_id": grocery, "targets": [{"category_id": vac, "percent": 60}]},
         status=400)
    actions = [r[0] for r in c.execute("SELECT action FROM audit_log WHERE username = ?", (USER,))]
    assert "fund-move" in actions and "rollover-set" in actions
    c.close()
