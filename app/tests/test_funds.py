"""
test_funds.py: envelopes that keep their unspent money (budget.py header, "fund rows").
"""

from datetime import date, timedelta

import pytest

import budget
import config
import db
import periods
import store
from conftest import USER

P = 7                                   # Nov 6 - Nov 19, 2026


def _setup(conn, opening=0):
    pay = store.subcategory_id(conn, config.SECTION_INCOME, "Paycheck")
    xmas = store.add_subcategory(conn, "EVENTS + HOLIDAYS", "Christmas", "envelope", USER)
    food = store.add_subcategory(conn, "FOOD", "Grocery", "envelope", USER)
    store.set_carry_forward_start(conn, P, 100000, USER)                 # $1,000 in checking
    for p in range(P, P + 4):
        store.set_plan(conn, p, pay, 200000, USER)
        store.set_plan(conn, p, food, 50000, USER)
    store.set_plan(conn, P, xmas, 40000, USER)                           # $400 this period only
    store.make_fund(conn, xmas, P, USER, opening)
    return pay, xmas, food


def _spend(conn, sub, period, cents, day=1):
    on = periods.period_at(period).start + timedelta(days=day)
    store.add_transaction(conn, account_id=db.account_id(conn, config.ACCOUNT_CHECKING), on=on, merchant="Shop",
                          cents=-cents, status="posted", source="bank", username=USER, subcategory_id=sub)


def _line(s, sub):
    return next(l for l in s.lines if l.subcategory_id == sub)


def _at(period):
    """A day inside `period`, so it and later ones are open and earlier ones ended."""
    return periods.period_at(period).start + timedelta(days=3)


def test_unspent_fund_money_stays_out_of_amount_left(conn):
    pay, xmas, food = _setup(conn)
    _spend(conn, xmas, P, 10000)                                         # gifts
    for p in range(P, P + 2):
        _spend(conn, food, p, 50000)
        _spend(conn, pay, p, -200000)                                    # paycheck in (negative spend = money in)
    s7, s8 = budget.summaries(conn, P, P + 1, today=_at(P + 1))          # period 7 has ended
    x7 = _line(s7, xmas)
    assert (x7.counted, x7.fund_start, x7.fund_end, x7.overflow) == (40000, 0, 30000, 0)
    # Before funds, an ended envelope counted only what was spent ($100.00)
    # and the other $300.00 went back into Amount Left. Now it stays in the fund.
    assert s7.amount_left == 100000 + 200000 - 50000 - 40000
    x8 = _line(s8, xmas)
    assert (x8.plan, x8.counted, x8.fund_start, x8.fund_end) == (None, 0, 30000, 30000)
    assert s8.in_funds == 30000


def test_spending_from_a_fund_later_doesnt_touch_amount_left(conn):
    pay, xmas, food = _setup(conn)
    _spend(conn, xmas, P + 1, 25000)                                     # craft fair, next period
    s8 = budget.summaries(conn, P + 1, P + 1, today=_at(P + 2))[0]
    x = _line(s8, xmas)
    assert (x.counted, x.fund_start, x.fund_end, x.state) == (0, 40000, 15000, "partial")


def test_section_heading_counts_what_a_fund_carried_in(conn):
    # Saved in an earlier period and spent now, with no plan this period: the
    # section heading measures it against the $400 the fund held, like its
    # row does, instead of showing spending against no plan.
    pay, xmas, food = _setup(conn)
    _spend(conn, xmas, P + 1, 25000)
    s8 = budget.summaries(conn, P + 1, P + 1, today=_at(P + 2))[0]
    assert _line(s8, xmas).budget_target == 40000
    b = {name: (spent, planned) for name, spent, planned in s8.section_budgets()}
    assert b["EVENTS + HOLIDAYS"] == (25000, 40000)
    assert b["FOOD"] == (0, 50000)                                       # plain envelopes: still just the plan


def test_overspending_a_fund_counts_the_extra_and_stops_at_zero(conn):
    pay, xmas, food = _setup(conn)
    _spend(conn, xmas, P, 30000)
    _spend(conn, xmas, P + 1, 15000)                                     # $50 more than the fund has left
    s7, s8 = budget.summaries(conn, P, P + 1, today=_at(P + 1))          # 8 open: its plans count
    x = _line(s8, xmas)
    assert (x.counted, x.overflow, x.fund_end, x.state) == (5000, 5000, 0, "over")
    assert s8.amount_left == s7.amount_left + 200000 - 50000 - 5000


def test_money_in_on_a_fund_adds_to_it(conn):
    pay, xmas, food = _setup(conn)
    _spend(conn, xmas, P, -5000)                                         # a $50 gift, deposited
    x = _line(budget.summary(conn, P, today=_at(P + 1)), xmas)
    assert (x.counted, x.fund_end) == (40000, 45000)


def test_opening_balance_and_open_period(conn):
    pay, xmas, food = _setup(conn, opening=12000)
    _spend(conn, xmas, P, 2000)
    x = _line(budget.summary(conn, P, today=_at(P)), xmas)              # still open: same rule
    assert (x.counted, x.fund_start, x.fund_end) == (40000, 12000, 50000)


def test_before_the_fund_started_the_old_rules_apply(conn):
    pay, xmas, food = _setup(conn)
    store.make_fund(conn, xmas, P + 1, USER)                             # starts a period later instead
    _spend(conn, xmas, P, 10000)
    s7, s8 = budget.summaries(conn, P, P + 1, today=_at(P + 2))
    assert not _line(s7, xmas).fund and _line(s7, xmas).counted == 10000
    assert _line(s8, xmas).fund and _line(s8, xmas).fund_start == 0


def test_only_envelopes_can_be_funds(conn):
    pay = store.subcategory_id(conn, config.SECTION_INCOME, "Paycheck")
    with pytest.raises(store.StoreError):
        store.make_fund(conn, pay, P, USER)


def test_ending_a_fund_puts_it_back(conn):
    pay, xmas, food = _setup(conn)
    store.end_fund(conn, xmas, USER)
    assert not _line(budget.summary(conn, P, today=_at(P + 1)), xmas).fund


# ── moving money and rolling leftovers over ─────────────────────────────────

def _fund(conn, section, name):
    sid = store.add_subcategory(conn, section, name, "envelope", USER)
    store.make_fund(conn, sid, P, USER)
    return sid


def test_emptying_a_fund_into_amount_left(conn):
    pay, xmas, food = _setup(conn)
    _spend(conn, xmas, P, 10000)
    before = budget.summary(conn, P + 1, today=_at(P + 1))
    store.move_fund_money(conn, P + 1, xmas, None, 30000, USER, "Christmas is over")
    after = budget.summary(conn, P + 1, today=_at(P + 1))
    x = _line(after, xmas)
    assert (x.fund_start, x.moved_out, x.fund_end, x.counted) == (30000, 30000, 0, -30000)
    assert after.amount_left == before.amount_left + 30000


def test_moving_between_funds_leaves_amount_left_alone(conn):
    pay, xmas, food = _setup(conn)
    vac = _fund(conn, "EVENTS + HOLIDAYS", "Vacation")
    before = budget.summary(conn, P, today=_at(P))
    store.move_fund_money(conn, P, xmas, vac, 15000, USER)
    after = budget.summary(conn, P, today=_at(P))
    assert after.amount_left == before.amount_left
    assert (_line(after, xmas).fund_end, _line(after, vac).fund_end) == (25000, 15000)
    later = budget.summary(conn, P + 2, today=_at(P))
    assert _line(later, vac).fund_end == 15000                          # it stays there


def test_a_fund_cant_give_more_than_it_holds(conn):
    pay, xmas, food = _setup(conn)
    with pytest.raises(store.StoreError):
        store.move_fund_money(conn, P, xmas, None, 40001, USER)
    with pytest.raises(store.StoreError):
        store.move_fund_money(conn, P, food, None, 100, USER)            # not a fund


def test_leftover_rolls_into_funds_when_the_period_ends(conn):
    pay, xmas, food = _setup(conn)
    car = _fund(conn, "TRANSPORTATION", "Car Replacement Fund")
    vac = _fund(conn, "EVENTS + HOLIDAYS", "Vacation")
    store.set_rollover(conn, food, [(car, 50), (vac, 50)], P, USER)
    _spend(conn, food, P, 40001)                                         # $99.99 of $500 left
    open_ = budget.summary(conn, P, today=_at(P))                        # still open: nothing rolls yet
    assert _line(open_, food).rolled_out == 0 and _line(open_, car).fund_end == 0
    ended, nxt = budget.summaries(conn, P, P + 1, today=_at(P + 1))
    f = _line(ended, food)
    assert (f.state, f.rolled_out, f.counted) == ("rolled", 9999, 50000)
    assert (_line(ended, car).fund_end, _line(ended, vac).fund_end) == (4999, 5000)   # rounding to the last
    # Without the rule, the $99.99 would have gone back into Amount Left.
    store.set_rollover(conn, food, [], P, USER)
    assert budget.summary(conn, P, today=_at(P + 1)).amount_left == ended.amount_left + 9999


def test_overspent_envelope_rolls_nothing(conn):
    pay, xmas, food = _setup(conn)
    car = _fund(conn, "TRANSPORTATION", "Car Replacement Fund")
    store.set_rollover(conn, food, [(car, 100)], P, USER)
    _spend(conn, food, P, 52000)
    ended = budget.summary(conn, P, today=_at(P + 1))
    assert _line(ended, food).rolled_out == 0 and _line(ended, car).fund_end == 0


def test_rollover_rules_are_checked(conn):
    pay, xmas, food = _setup(conn)
    car = _fund(conn, "TRANSPORTATION", "Car Replacement Fund")
    for targets in ([(car, 60)], [(food, 100)]):
        with pytest.raises(store.StoreError):
            store.set_rollover(conn, food, targets, P, USER)
    with pytest.raises(store.StoreError):
        store.set_rollover(conn, xmas, [(car, 100)], P, USER)            # a fund keeps its own leftovers


def test_funds_page_moves_and_rollovers(client):
    from conftest import form_token
    c = db.connect(db.DB_PATH)
    today = date.today()
    p = periods.period_for(today).index
    xmas = store.add_subcategory(c, "EVENTS + HOLIDAYS", "Christmas", "envelope", USER)
    vac = store.add_subcategory(c, "EVENTS + HOLIDAYS", "Vacation", "envelope", USER)
    store.set_plan(c, p, xmas, 40000, USER)
    store.make_fund(c, xmas, p, USER)
    store.make_fund(c, vac, p, USER)
    c.commit()
    page = client.get("/funds").get_data(as_text=True)
    assert "Christmas" in page and "$400.00" in page
    tok = form_token(client, "/funds")
    r = client.post("/funds/move", data={"csrf_token": tok, "from": str(xmas), "to": str(vac), "amount": ""})
    assert r.status_code == 302
    r = client.post("/funds/rollover", data={"csrf_token": tok, "source": str(client.ids["grocery"]),
                                             "fund1": str(vac), "pct1": "100"})
    assert r.status_code == 302
    page = client.get("/funds").get_data(as_text=True)
    assert "$400.00: Christmas" in page and "100% Vacation" in page
    assert "Funds" in client.get("/").get_data(as_text=True)
    c.close()


# ── the on-pace trackers ─────────────────────────────────────────────────────

def test_pace_outlook_splits_funds_and_amount_left(conn):
    pay, xmas, food = _setup(conn)                                       # Grocery: left out (a need)
    car = _fund(conn, "TRANSPORTATION", "Car Replacement Fund")
    gas = store.add_subcategory(conn, "TRANSPORTATION", "Gas", "envelope", USER)
    rest = store.add_subcategory(conn, "FOOD", "Restaurants", "envelope", USER)
    meds = store.add_subcategory(conn, "HEALTH + MEDICAL", "Prescriptions", "envelope", USER)
    for sid, cents in ((gas, 14000), (rest, 15000), (meds, 3000)):
        store.set_plan(conn, P, sid, cents, USER)
    store.set_rollover(conn, gas, [(car, 100)], P, USER)
    _spend(conn, gas, P, 3000, day=0)                                    # $30 by day 7 -> $60 pace
    _spend(conn, rest, P, 9000, day=0)                                   # $90 by day 7 -> $180: over, $0
    _spend(conn, food, P, 1000, day=0)
    day7 = periods.period_at(P).start + timedelta(days=6)
    s = budget.summary(conn, P, today=day7)
    o = budget.pace_outlook(conn, s, today=day7)
    assert (o.day, o.to_funds, o.to_left) == (7, 8000, 0)
    names = {n for n, *_ in o.lines}
    assert names == {"Gas", "Restaurants"}                               # not Grocery, Prescriptions, Christmas
    day2 = periods.period_at(P).start + timedelta(days=1)
    assert budget.pace_outlook(conn, budget.summary(conn, P, today=day2), today=day2) is None
    assert budget.pace_outlook(conn, budget.summary(conn, P - 1, today=day7), today=day7) is None


def test_info_buttons_explain_the_labels(client):
    import glossary
    page = client.get("/").get_data(as_text=True)
    assert 'class="info-btn"' in page and glossary.GLOSSARY["amount_left"][1][:40] in page
    assert "stretched to 14 days)</span>" not in page
    for url in ("/funds", "/review", "/upload"):
        assert client.get(url).status_code == 200
