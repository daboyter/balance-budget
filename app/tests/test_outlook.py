"""
test_outlook.py: the Outlook page (outlook.py): it renders on a small budget,
the what-if lines take the monthly amount out once a month, and a payment
already planned on a loan line counts toward the what-if.
"""

from datetime import date

import db
import outlook
import periods
import store
from conftest import USER


def plan_ahead(c, sub, cents, n):
    cur = periods.period_for(date.today()).index
    for i in range(cur + 1, cur + n + 1):
        store.set_plan(c, i, sub, cents, USER)


def next_month(d):
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def months(start, end):
    return (end.year - start.year) * 12 + end.month - start.month + 1


def test_outlook_page_renders(client):
    html = client.get("/outlook").get_data(as_text=True)
    assert "Outlook" in html and "The next six paychecks" in html and "Compared with last year" in html
    assert "data-tip=" in html and "outlook.js" in html
    assert client.get("/outlook?a=100&b=&from=2027-03").status_code == 200
    assert client.get("/outlook?a=nonsense&from=bad").status_code == 200        # bad input falls back, no error


def test_what_if_comes_out_once_a_month(client):
    c = db.connect()
    pay = store.subcategory_id(c, "INCOME", "Paycheck")
    plan_ahead(c, pay, 100000, 60)
    c.commit()
    today = date.today()
    start = next_month(today)
    o = outlook.build(c, today, {"a": "100", "from": start.strftime("%Y-%m")})
    assert o["whatifs"] == [("What-if 1", 10000)]
    # One $100 payment for every month from the start through the horizon.
    assert o["end_planned"] - o["end_whatif"][0] == months(start, o["horizon"]) * 10000


def test_planned_loan_counts_toward_the_what_if(client):
    c = db.connect()
    pay = store.subcategory_id(c, "INCOME", "Paycheck")
    loan = store.add_subcategory(c, "DEBT", "Student Loan", "envelope", USER, recurring=True)
    plan_ahead(c, pay, 100000, 60)
    today = date.today()
    start = next_month(today)
    # Plan $60 on Student Loan in the first period of every month from the start.
    seen = set()
    cur = periods.period_for(today).index
    for i in range(cur + 1, cur + 60):
        p = periods.period_at(i)
        key = (p.start.year, p.start.month)
        if p.start >= start and key not in seen:
            seen.add(key)
            store.set_plan(c, i, loan, 6000, USER)
    c.commit()
    o = outlook.build(c, today, {"a": "100", "from": start.strftime("%Y-%m")})
    assert o["end_planned"] - o["end_whatif"][0] == months(start, o["horizon"]) * 4000      # only the $40 not already planned
