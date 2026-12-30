"""
demomode.py: the sample budget's banner and its "Skip ahead" button.

Only loaded when BALANCE_DEMO=1 (app.py), so none of this exists in a real
budget. The demo pretends it's another day (clock.py). The button moves the
pretend date to the next stop in DATES, so you can import a bank file, skip
past the end of the pay period, and watch the period close. demo/README.md is
the script that goes with it.
"""

import os
import pathlib
from datetime import date

from flask import Blueprint, flash, redirect, url_for

import clock

bp = Blueprint("demomode", __name__)

# The stops, in order. The pay period on screen first is Jan 8 - Jan 21, 2027,
# so the last stop is just after it ends.
DATES = [date(2027, 1, 12), date(2027, 1, 16), date(2027, 1, 25)]


def _text(d):
    return f"{d:%a %b} {d.day}, {d.year}"


def next_stop():
    return next((d for d in DATES if d > clock.today()), None)


def banner():
    """What base.html shows: today's pretend date, and the next stop if there is one."""
    stop = next_stop()
    return {"today": _text(clock.today()), "next": f"{stop:%b} {stop.day}" if stop else None}


@bp.route("/demo/advance", methods=["POST"])
def advance():
    stop = next_stop()
    if stop:
        pathlib.Path(os.environ["BALANCE_SIM_TODAY_FILE"]).write_text(stop.isoformat())
        flash(f"It's now {_text(stop)}.")
    return redirect(url_for("pages.index"))
