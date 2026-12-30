"""
clock.py: what day it is, as far as Balance is concerned.

Normally that's simply today. The demo pretends it's another day, so you can
walk through pay periods: import a made-up bank file, look, move the date past
the end of the period so it closes, import the next one. The pretend date is in
the file named by BALANCE_SIM_TODAY_FILE; the app reads it on every request, so
moving the date needs no restart. For a real budget the variable isn't set and
this is date.today().
"""

import os
import pathlib
from datetime import date


def today():
    path = os.environ.get("BALANCE_SIM_TODAY_FILE")
    if path:
        try:
            text = pathlib.Path(path).read_text().strip()
            if text:
                return date.fromisoformat(text)
        except FileNotFoundError:
            pass
    return date.today()


def simulated():
    """The pretend date, or None when Balance runs on the real calendar."""
    d = today()
    return d if d != date.today() or os.environ.get("BALANCE_SIM_TODAY_FILE") else None
