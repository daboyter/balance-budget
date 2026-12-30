"""
test_lines.py: the Budget lines page and the store functions behind it:
adding lines and sections, editing a line (its history follows), retiring,
section order, and the lines the code looks up by name staying put.
"""

from datetime import date

import pytest

import budget
import config
import db
import periods
import store
from conftest import USER, form_token


def sid(conn, name):
    return db.section_id(conn, name)


def test_add_line_and_section_through_the_page(client):
    c = db.connect()
    r = client.post("/lines/new", data={"csrf_token": form_token(client, "/lines"), "section_id": sid(c, "CHILDREN"),
                                        "name": "Swim lessons", "kind": "recurring", "due_day": "14"})
    assert r.status_code == 302
    line = db.connect().execute("SELECT * FROM subcategories WHERE name = 'Swim lessons'").fetchone()
    assert (line["kind"], line["recurring"], line["due_day"], line["due_note"]) == ("envelope", 1, 14, "14th")
    # Switched back to a plain envelope, it drops off the Recurring list and loses its due day.
    client.post(f"/lines/{line['id']}", data={"csrf_token": form_token(client, f"/lines/{line['id']}"),
                                              "name": "Swim lessons", "section_id": line["section_id"],
                                              "kind": "envelope", "due_day": "14", "active": "1"})
    line = db.connect().execute("SELECT * FROM subcategories WHERE name = 'Swim lessons'").fetchone()
    assert (line["recurring"], line["due_day"]) == (0, None)
    assert "Swim lessons" not in client.get("/recurring").get_data(as_text=True)
    client.post("/sections/new", data={"csrf_token": form_token(client, "/lines"), "name": "education"})
    order = db.section_order(db.connect())
    assert order[-1] == "EDUCATION" and "INCOME" not in order
    html = client.get("/lines").get_data(as_text=True)
    assert "Swim lessons" in html and "Education" in html
    # The same name twice in one section is refused, with a reason.
    r = client.post("/lines/new", data={"csrf_token": form_token(client, "/lines"), "section_id": sid(c, "CHILDREN"),
                                        "name": "Swim lessons", "kind": "envelope"}, follow_redirects=True)
    assert "already has a line" in r.get_data(as_text=True)


def test_edit_moves_history_and_retires(client):
    c = db.connect()
    grocery = client.ids["grocery"]
    r = client.post(f"/lines/{grocery}", data={"csrf_token": form_token(client, f"/lines/{grocery}"),
                                               "name": "Groceries", "section_id": sid(c, "HOUSING"), "kind": "envelope",
                                               "detail_group": "Groceries", "active": "1"})
    assert r.status_code == 302
    c = db.connect()
    line = c.execute("SELECT s.name, x.name AS section, s.active FROM subcategories s JOIN sections x "
                     "ON x.id = s.section_id WHERE s.id = ?", (grocery,)).fetchone()
    assert tuple(line) == ("Groceries", "HOUSING", 1)
    # Its transactions and plan came along (they point at the line).
    s = budget.summary(c, periods.period_for(date.today()).index)
    g = next(l for l in s.lines if l.subcategory_id == grocery)
    assert (g.section, g.name, g.actual, g.plan) == ("HOUSING", "Groceries", 4120, 60000)
    # Retire it: gone from the choices, history kept.
    client.post(f"/lines/{grocery}", data={"csrf_token": form_token(client, f"/lines/{grocery}"), "name": "Groceries",
                                           "section_id": sid(c, "HOUSING"), "kind": "envelope"})
    assert db.connect().execute("SELECT active FROM subcategories WHERE id = ?", (grocery,)).fetchone()[0] == 0
    assert "Groceries" not in client.get("/add").get_data(as_text=True)
    assert db.connect().execute("SELECT COUNT(*) FROM transactions WHERE subcategory_id = ?", (grocery,)).fetchone()[0] == 1


def test_section_order_moves_and_shows(conn):
    give, debt = sid(conn, "GIVE"), sid(conn, "DEBT")
    store.move_section(conn, debt, -1, USER)                       # DEBT up one, above EVENTS + HOLIDAYS
    order = db.section_order(conn)
    assert order.index("DEBT") == order.index("EVENTS + HOLIDAYS") - 1
    store.move_section(conn, give, -1, USER)                       # already first: no change
    assert db.section_order(conn)[0] == "GIVE"
    new = store.add_section(conn, "Education", USER)
    assert db.section_order(conn)[-1] == "EDUCATION"
    assert conn.execute("SELECT MAX(sort) FROM sections").fetchone()[0] == \
        conn.execute("SELECT sort FROM sections WHERE name = 'INCOME'").fetchone()[0]     # INCOME stays last
    sub = store.add_subcategory(conn, "EDUCATION", "Tutoring", "envelope", USER)
    store.set_plan(conn, 0, sub, 5000, USER)
    s = budget.summary(conn, 0, today=date(2026, 8, 1))
    assert s.order == db.section_order(conn) and ("EDUCATION", 0, 5000) in s.section_budgets()


def test_protected_lines_keep_name_and_section(conn):
    card = store.add_subcategory(conn, *config.CARD_UNPAIRED_PAYMENT, "envelope", USER, recurring=True)
    with pytest.raises(store.StoreError):
        store.update_subcategory(conn, card, USER, name="Card", section_id=sid(conn, "DEBT"), kind="envelope",
                                 recurring=True)
    with pytest.raises(store.StoreError):
        store.rename_section(conn, sid(conn, "DEBT"), "LOANS", USER)
    # Other settings can still change.
    store.update_subcategory(conn, card, USER, name="Credit Card", section_id=sid(conn, "DEBT"), kind="envelope",
                             recurring=True, due_day=6, due_note="6th")
    with pytest.raises(store.StoreError):                          # the old kind is gone
        store.add_subcategory(conn, "DEBT", "Old style", "bill", USER)
    with pytest.raises(store.StoreError):
        store.rename_section(conn, sid(conn, "INCOME"), "MONEY IN", USER)


def test_income_lines_stay_income(conn):
    paycheck = store.subcategory_id(conn, "INCOME", "Paycheck")
    with pytest.raises(store.StoreError):
        store.update_subcategory(conn, paycheck, USER, name="Paycheck", section_id=sid(conn, "FOOD"), kind="envelope")
