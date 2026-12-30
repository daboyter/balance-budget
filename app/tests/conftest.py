"""
conftest.py: shared setup for the tests (pytest reads this file first).

Run the tests from the app folder:
    pip install -r requirements-dev.txt
    python -m pytest -q

The tests use their own settings (tests/family.toml), never yours.

Each test that needs a database gets a fresh, empty one in a temporary
folder (the `conn` fixture), so tests never touch real data or each other.
"""

import os
import pathlib
import re
import sys
from datetime import date

import pytest

APP = pathlib.Path(__file__).resolve().parent.parent
os.environ["BALANCE_CONFIG"] = str(pathlib.Path(__file__).with_name("family.toml"))   # before config loads
sys.path.insert(0, str(APP))          # so `import db` etc. work as they do in the app

import config  # noqa: E402  (these must come after the path change above)
import db  # noqa: E402
import periods  # noqa: E402
import store  # noqa: E402

USER = "tester"


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    yield c
    c.close()


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A test client signed in as USER, against a small temporary budget."""
    monkeypatch.setenv("BALANCE_INSECURE_COOKIES", "1")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "pages.db")
    import app as appmod
    import auth
    c = db.connect(tmp_path / "pages.db")
    c.execute("INSERT INTO users VALUES (?,?,?,?)", (USER, "Tester", auth.hash_password("pw-for-tests"), db.now()))
    grocery = store.add_subcategory(c, "FOOD", "Grocery", "envelope", USER, detail_group="Groceries")
    today = date.today()
    store.set_plan(c, periods.period_for(today).index, grocery, 60000, USER)
    chk = db.account_id(c, config.ACCOUNT_CHECKING)
    for cents, name in ((-4120, "Walmart"), (-1500, "CASEYS #1234 SPRINGFIELD IL"), (-900, "CASEYS #1234 SPRINGFIELD IL")):
        store.add_transaction(c, account_id=chk, on=today, merchant=name, cents=cents, status="posted",
                              source="bank", username=USER, subcategory_id=grocery if name == "Walmart" else None)
    c.commit()
    c.close()
    client = appmod.app.test_client()
    page = client.get("/login").get_data(as_text=True)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    assert client.post("/login", data={"username": USER, "password": "pw-for-tests",
                                       "csrf_token": token}).status_code == 302
    client.ids = {"grocery": grocery}
    return client




def form_token(client, url):
    return re.search(r'name="csrf_token" value="([^"]+)"', client.get(url).get_data(as_text=True)).group(1)
