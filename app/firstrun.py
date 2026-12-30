"""
firstrun.py: the questions start.py asks before a brand-new budget opens.

It writes your family.toml (the pay schedule), makes your sign-in, sets the
checking balance everything counts on from, and offers a starter set of budget
lines. Once someone can sign in it does nothing, so start.py runs it every time.
"""

import importlib
import os
import re
import sqlite3
import sys
from datetime import date

import config


def already_set_up():
    if not config.DB_PATH.exists():
        return False
    conn = sqlite3.connect(config.DB_PATH)
    try:
        return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None
    except sqlite3.OperationalError:              # a database with no tables yet
        return False
    finally:
        conn.close()


def ask(question, check):
    """Ask until `check` accepts the answer (it returns the value, or raises ValueError saying what's wrong)."""
    while True:
        try:
            return check(input(question).strip())
        except ValueError as e:
            print(f"  {e}")


def _payday(text):
    try:
        d = date.fromisoformat(text)
    except ValueError:
        raise ValueError("Write it as year-month-day, like 2027-01-08.") from None
    if d > date.today():
        raise ValueError("Use the most recent payday, not a coming one.")
    return d


def _how_often(text):
    if text in ("", "1", "2", "3", "4"):
        return text or "2"
    raise ValueError("Answer 1, 2, 3 or 4.")


def _month_days(count):
    """A check for `count` days of the month: '15' or '1, 15' ('last' works too)."""
    def check(text):
        found = [31 if t == "last" else int(t) for t in re.findall(r"\d+|last", text.lower())]
        if len(found) != count or not all(1 <= d <= 31 for d in found):
            raise ValueError("Write one day, like 25, or last." if count == 1 else "Write both days, like 1, 15 or 15, last.")
        if count == 2 and not 7 <= min(max(found), 28) - min(found) <= 21:
            raise ValueError("Those are too close together.")
        return sorted(found)
    return check


def _weekend(text):
    if text in ("", "1", "2", "3"):
        return {"2": "after", "3": "same"}.get(text, "before")
    raise ValueError("Answer 1, 2 or 3.")


def ask_pay():
    """The [pay] table of the new family.toml, as text."""
    print("Pay periods run from one payday to the next. How often are you paid?\n"
          "    1  Every week\n    2  Every two weeks\n    3  Twice a month, on set days (the 1st and 15th, say)\n"
          "    4  Once a month")
    how = ask("  1, 2, 3 or 4? [2] ", _how_often)
    if how in "12":
        payday = ask("  Your most recent payday (year-month-day): ", _payday)
        return f"[pay]\nfirst_payday = {payday}\nperiod_days = {7 if how == '1' else 14}\n"
    if how == "3":
        days = ask("  Which two days of the month? (like 1, 15 or 15, last) ", _month_days(2))
    else:
        days = ask("  Which day of the month? (like 25, or last) ", _month_days(1))
    weekend = ask("  When that's a weekend, you're paid: 1 the Friday before, 2 the Monday after, 3 that same day? [1] ", _weekend)
    return (f"[pay]\nfirst_payday = {date.today()}      # periods are counted from the one this falls in\n"
            f"month_days = {days}\nweekend = \"{weekend}\"\n")


def _name(text):
    if not re.sub(r"[^a-z0-9]", "", text.lower()):
        raise ValueError("Enter a name (letters or numbers).")
    return text


def main():
    if already_set_up():
        return
    print("\nA new budget. A few questions, and all of it stays on this computer.\n")
    settings, draft = config.FAMILY_FILE, None
    if not settings.exists():
        pay = ask_pay()
        # A draft until everything's answered, so quitting halfway doesn't
        # leave a mistyped payday behind.
        draft = settings.with_name("family.toml.draft")
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text(
            "# Your household's settings. app/family.toml in the code folder lists everything\n"
            "# you can set here, such as your credit card's payment wording. Restart Balance\n"
            "# after a change, and leave [pay] alone once there's data.\n"
            + pay, encoding="utf-8")

        os.environ["BALANCE_CONFIG"] = str(draft)
        importlib.reload(config)

    # These read the pay schedule as they load, so they wait until it's written.
    import clock
    import db
    import manage
    import periods
    import store
    from money import parse_cents

    now = periods.period_for(clock.today())
    print(f"\nThis pay period is {now.label}.")
    balance = ask(f"  What was in checking the morning of {now.start:%b} {now.start.day}, before that paycheck? $",
                  parse_cents)
    print("\nYour sign-in for this budget:")
    shown = ask("  Your name: ", _name)
    username = re.sub(r"[^a-z0-9]", "", shown.lower())
    password = manage._ask_password()
    starter = input("\nStart with a set of common budget lines you can change later? [Y/n] ").strip().lower() != "n"

    # Everything is saved in one go at the end, so stopping halfway leaves
    # nothing behind and the questions simply come again next time.
    if draft:
        draft.replace(settings)
    conn = db.connect()
    store.set_carry_forward_start(conn, now.index, balance, username)
    if starter:
        add_starter_lines(conn, store, username)
    manage.add_user(conn, username, shown, password=password)       # commits
    print(f"\nDone. Sign in as {username}. First steps: More > Budget lines, then More > Plans, then Upload.")


def add_starter_lines(conn, store, username):
    groups = {"Grocery": "Groceries", "Gas": "Gas", "Restaurants": "Restaurant"}
    for table, recurring in (("starter_lines", False), ("starter_recurring", True)):
        for section, names in config.FAMILY.get(table, {}).items():
            for name in names:
                if store.subcategory_id(conn, section, name) is None:
                    group = None if recurring else groups.get(name, "Other")
                    store.add_subcategory(conn, section, name, "envelope", username,
                                          detail_group=group, recurring=recurring)


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Nothing was set up; run it again when you're ready.")
        sys.exit(1)
