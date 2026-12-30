"""
test_trends.py: the Trends numbers on a small made-up history, and the
four views rendering through the test client.
"""

from datetime import date

import config
import db
import periods
import store
import trends

USER = "tester"


def _setup(conn):
    grocery = store.add_subcategory(conn, "FOOD", "Grocery", "envelope", USER)
    roof = store.add_subcategory(conn, "HOUSING", "New Roof", "envelope", USER)
    paycheck = store.subcategory_id(conn, "INCOME", "Paycheck")
    chk = db.account_id(conn, config.ACCOUNT_CHECKING)
    add = lambda on, cents, sid, name="X": store.add_transaction(
        conn, account_id=chk, on=on, merchant=name, cents=cents, status="posted", source="bank",
        username=USER, subcategory_id=sid)
    for m, cents in ((5, 40000), (6, 40000), (7, 40000), (8, 60000), (9, 60000), (10, 60000)):
        add(date(2026, m, 3), -cents, grocery, "Greenleaf")
        add(date(2026, m, 5), 250000, paycheck, "Paycheck")
    add(date(2025, 6, 3), -30000, grocery, "Greenleaf")
    add(date(2026, 6, 20), -10000000, roof, "Roofing company")            # a one-off: left out
    add(date(2026, 10, 10), 1000, grocery, "Greenleaf refund")          # a refund lowers October
    conn.commit()
    return grocery


def test_sections_trend_and_one_offs(conn):
    _setup(conn)
    d = trends.sections_view(conn, date(2026, 10, 26), 12)
    food = next(r for r in d["rows"] if r["name"] == "FOOD")
    assert food["values"][-6:] == [40000, 40000, 40000, 60000, 60000, 59000]
    assert food["trend"] == 49                                        # (59666 - 40000) / 40000
    assert all(r["name"] != "HOUSING" for r in d["rows"])             # the roof isn't charted


def test_year_over_year(conn):
    _setup(conn)
    d = trends.yoy_view(conn, date(2026, 10, 26))
    food = next(r for r in d["rows"] if r["name"] == "FOOD")
    assert (food["before"], food["now"]) == (30000, 299000)


def test_money_flow(conn):
    _setup(conn)
    d = trends.flow_view(conn, date(2026, 10, 26), 12)
    october = d["flow"][-1]
    assert (october["in"], october["out"], october["left"]) == (250000, 59000, 191000)
    assert d["top"][0][0] == "Greenleaf"


def test_plan_vs_actual(conn):
    grocery = _setup(conn)
    cur = periods.period_for(date(2026, 10, 26)).index
    for p in range(cur - 12, cur):
        store.set_plan(conn, p, grocery, 25000, USER)
    d = trends.plans_view(conn, date(2026, 10, 26), 12)
    g = next(r for r in d["rows"] if r["name"] == "Grocery")
    assert g["periods"] == 12 and g["over"] == 5 and g["planned"] == 300000 and g["actual"] == 259000


def test_pages_render(client):
    for q in ("", "?view=sections&months=24", "?view=sections&section=FOOD", "?view=plans", "?view=plans&periods=26",
              "?view=yoy", "?view=flow", "?view=flow&months=24", "?view=nonsense"):
        r = client.get("/trends" + q)
        assert r.status_code == 200, q
