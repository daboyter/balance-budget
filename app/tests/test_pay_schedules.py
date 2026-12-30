"""Pay schedules on set days of the month."""

from datetime import date, timedelta

import pytest

import budget
import config
import periods
from test_public_setup import run, visit


# ── pay schedules ────────────────────────────────────────────────────────────

def paid_on(monkeypatch, days, weekend="before", anchor=date(2026, 9, 10)):
    monkeypatch.setattr(periods, "MONTH_DAYS", days)
    monkeypatch.setattr(config, "WEEKEND", weekend)
    monkeypatch.setattr(periods, "_ANCHOR_SLOT", periods._slot_for(anchor))


@pytest.mark.parametrize("weekend", ["before", "after", "same"])
@pytest.mark.parametrize("days", [[1, 15], [15, 31], [7, 22], [5, 20], [1], [25], [31]], ids=str)
def test_every_day_is_in_exactly_one_period(monkeypatch, days, weekend):
    paid_on(monkeypatch, days, weekend)
    d, last = date(2023, 12, 25), None
    while d < date(2028, 4, 1):                             # leap years and every weekday a payday can fall on
        p = periods.period_for(d)
        assert p.contains(d) and periods.period_at(p.index) == p
        if last and p != last:
            assert p.index == last.index + 1 and p.start == last.end + timedelta(days=1)
            assert p.month > last.month if len(days) == 1 else p.month >= last.month
            if weekend != "same":
                assert p.start.weekday() < 5
        last, d = p, d + timedelta(days=1)
    assert periods.period_for(date(2026, 9, 10)).index == 0


def test_a_payday_moves_off_the_weekend(monkeypatch):
    # Nov 1, 2026 is a Sunday; Nov 15 is too.
    paid_on(monkeypatch, [1, 15])
    p = periods.period_for(date(2026, 10, 31))
    assert (p.start, p.end, p.month, p.days) == (date(2026, 10, 30), date(2026, 11, 12), "2026-11", 14)
    paid_on(monkeypatch, [1, 15], "after")
    assert periods.period_for(date(2026, 11, 5)).start == date(2026, 11, 2)
    paid_on(monkeypatch, [15, 31])
    assert periods.period_for(date(2027, 2, 27)).start == date(2027, 2, 26)      # Feb 28 is a Sunday


def test_a_due_day_is_found_in_a_period_touching_three_months(monkeypatch):
    paid_on(monkeypatch, [30], "after")
    p = periods.period_for(date(2026, 2, 10))
    assert (p.start, p.end) == (date(2026, 1, 30), date(2026, 3, 1))
    assert budget.due_in(14, p) and budget.due_in(1, p) and not budget.due_in(29, periods.Period(0, date(2026, 3, 2), date(2026, 3, 28), ""))


@pytest.mark.parametrize("pay, says", [
    ("month_days = [1, 4]", "too close"), ("month_days = [1, 31]", "too close"), ("month_days = [0]", "one or two days"),
    ("month_days = [1, 10, 20]", "one or two days"), ("weekend = 'friday'", "weekend must be")])
def test_a_schedule_that_cant_work_says_why(tmp_path, pay, says):
    (tmp_path / "family.toml").write_text(f"[pay]\n{pay}\n")
    assert says in run("import config", tmp_path).stderr


ASK = ("import manage\nmanage._ask_password = lambda: 'a long test phrase'\nimport firstrun\nfirstrun.main()\n")


@pytest.mark.parametrize("answers, wrote, per_year", [
    ("3\n1, 4\n1st and 15th\n\n", "month_days = [1, 15]\nweekend = \"before\"", 24),
    ("3\n15, last\n2\n", "month_days = [15, 31]\nweekend = \"after\"", 24),
    ("4\n25\n3\n", "month_days = [25]\nweekend = \"same\"", 12)])
def test_first_run_with_set_days_then_every_page_opens(tmp_path, answers, wrote, per_year):
    r = run(ASK, tmp_path, stdin=answers + "$1,250.00\nSam\ny\n")
    assert r.returncode == 0, r.stderr + r.stdout
    assert wrote in (tmp_path / "family.toml").read_text(encoding="utf-8")
    visit(tmp_path, "sam", "a long test phrase")
    r = run("import periods, outlook, trends; print(periods.PER_YEAR, outlook.LIKE_LAST_YEAR, trends.LONG_VIEW)", tmp_path)
    assert r.stdout.split() == [str(per_year), str(per_year), "24"], r.stderr


def test_the_period_page_counts_its_own_days(tmp_path):
    (tmp_path / "family.toml").write_text("[pay]\nmonth_days = [1]\nweekend = 'same'\n")
    r = run("""
import calendar, app, auth, clock, db
c = db.connect()
c.execute("INSERT INTO users VALUES ('sam', 'Sam', ?, ?)", (auth.hash_password('a long test phrase'), db.now()))
c.commit()
import re
web = app.app.test_client()
token = re.search(r'name="csrf_token" value="([^"]+)"', web.get('/login').get_data(as_text=True)).group(1)
web.post('/login', data=dict(username='sam', password='a long test phrase', csrf_token=token))
today = clock.today()
print(f"Day {today.day} of {calendar.monthrange(today.year, today.month)[1]}<" in web.get('/').get_data(as_text=True))
""", tmp_path)
    assert r.stdout.strip() == "True", r.stderr


def test_monthly_what_ifs_come_out_once_a_month(tmp_path):
    """Nov 1 falls on a weekend, so its paycheck lands in October; November's what-if still counts once."""
    (tmp_path / "family.toml").write_text("[pay]\nmonth_days = [1]\n")
    r = run("""
from datetime import date
import periods
start = periods.period_for(date(2026, 1, 15)).index
print(len({periods.period_at(start + n).month for n in range(24)}))
""", tmp_path)
    assert r.stdout.strip() == "24", r.stderr
