"""
test_public_setup.py: the parts that make Balance work for any household:
settings, an empty budget, the first-run questions, the sample budget, and
the sign-in's safety checks.
"""

import os
import pathlib
import re
import subprocess
import sys
from datetime import date

import pytest

import auth
from conftest import APP, form_token

DEMO = APP.parent / "demo"


def run(code, tmp_path, stdin="", **env):
    """Run a snippet in its own Python, because settings load once per process."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("BALANCE_")}
    return subprocess.run([sys.executable, "-c", code], cwd=str(APP), input=stdin, capture_output=True, text=True,
                          env={**clean, "BALANCE_DB": str(tmp_path / "balance.db"),
                               "BALANCE_INSECURE_COOKIES": "1", "PYTHONPATH": str(APP), **env})


# ── settings ─────────────────────────────────────────────────────────────────

def test_a_family_file_only_needs_what_differs(tmp_path):
    (tmp_path / "family.toml").write_text('[pay]\nfirst_payday = 2027-01-06\nperiod_days = 7\n[card]\nname = "Blue card"\n')
    r = run("import config, periods\nfrom datetime import date\n"
            "print(config.CARDS[0].name, periods.period_for(date(2027, 1, 14)).index, config.SECTIONS[0], "
            "len(config.CARDS[0].on_card))", tmp_path)
    assert r.stdout.split() == ["Blue", "card", "1", "GIVE", "2"], r.stderr


def test_a_bad_setting_says_which(tmp_path):
    (tmp_path / "family.toml").write_text('[pay]\nfirst_payday = "January 6"\n')
    r = run("import config", tmp_path)
    assert r.returncode and "first_payday must be a plain date" in r.stderr


# ── an empty budget ──────────────────────────────────────────────────────────

EVERY_PAGE = ("/", "/transactions", "/add", "/review", "/more", "/trends", "/trends?view=plans", "/trends?view=yoy",
              "/trends?view=flow", "/outlook", "/recurring", "/upload", "/funds", "/plans", "/lines", "/rules")
VISIT = """
import app, re
c = app.app.test_client()
page = c.get('/login').get_data(as_text=True)
token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
assert c.post('/login', data=dict(username=NAME, password=WORD, csrf_token=token)).status_code == 302
for url in PAGES:
    r = c.get(url, follow_redirects=True)
    print(url, r.status_code)
"""


def visit(tmp_path, name, word, **env):
    r = run(f"NAME, WORD, PAGES = {name!r}, {word!r}, {EVERY_PAGE!r}\n" + VISIT, tmp_path, **env)
    assert r.returncode == 0, r.stderr
    assert [line.split()[-1] for line in r.stdout.splitlines()] == ["200"] * len(EVERY_PAGE), r.stdout


def test_first_run_then_every_page_opens_on_an_empty_budget(tmp_path):
    ask = ("import manage\nmanage._ask_password = lambda: 'a long test phrase'\n"
           "import firstrun\nfirstrun.main()")
    r = run(ask, tmp_path, stdin=f"2\nnot a date\n{date.today()}\n$1,250.00\nSam O'Neil\ny\n")
    assert r.returncode == 0 and "Sign in as samoneil" in r.stdout, r.stderr + r.stdout
    assert f"first_payday = {date.today()}" in (tmp_path / "family.toml").read_text()
    visit(tmp_path, "samoneil", "a long test phrase")
    assert run(ask, tmp_path).stdout == ""                    # the second time it asks nothing


def test_stopping_the_first_run_halfway_leaves_no_sign_in(tmp_path):
    r = run("import runpy; runpy.run_path('firstrun.py', run_name='__main__')", tmp_path, stdin=f"2\n{date.today()}\n")
    assert r.returncode == 1 and "Nothing was set up" in r.stdout
    assert not (tmp_path / "family.toml").exists()             # so a mistyped payday is asked again


def test_sorting_old_history_from_the_command_line(tmp_path):
    """AGENTS.md's steps: list what's waiting, then apply a plan that uses the same keys."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("BALANCE_")}
    env.update(BALANCE_DB=str(tmp_path / "balance.db"))
    manage = lambda *a: subprocess.run([sys.executable, "manage.py", *a], cwd=str(APP), env=env, capture_output=True, text=True)
    (tmp_path / "old.csv").write_text("Date,Description,Amount\n01/05/2026,HYVEE 123,-20.00\n01/06/2026,HYVEE 456,-30.00\n"
                                      "01/07/2026,SHELL OIL 55,-40.00\n")
    r = manage("import-bank", str(tmp_path / "old.csv"), "--account", "Checking")
    assert "added 3" in r.stdout, r.stderr + r.stdout
    listed = manage("uncategorized").stdout
    assert "2       -$50.00  HYVEE " in listed and "3 waiting for a category, 2 stores" in listed
    (tmp_path / "plan.json").write_text('{"new_subcategories": [{"section": "FOOD", "name": "Grocery", "kind": "envelope"}],'
                                        ' "groups": [{"key": "HYVEE", "category": "FOOD/Grocery", "rule": true}]}')
    assert "Dry run" in manage("apply-categories", str(tmp_path / "plan.json"), "--dry-run").stdout
    assert "3 waiting" in manage("uncategorized").stdout
    r = manage("apply-categories", str(tmp_path / "plan.json"))
    assert "transactions categorized: 2" in r.stdout and "rules saved: 1" in r.stdout, r.stderr + r.stdout
    assert "1 waiting for a category, 1 store" in manage("uncategorized").stdout


# ── the sample budget ────────────────────────────────────────────────────────

def demo_env(tmp_path):
    return {"BALANCE_DEMO": "1", "BALANCE_CONFIG": str(DEMO / "family.toml"),
            "BALANCE_SIM_TODAY_FILE": str(tmp_path / "today")}


def test_the_demo_story_works_from_start_to_finish(tmp_path):
    env = demo_env(tmp_path)
    r = subprocess.run([sys.executable, str(DEMO / "build.py")], capture_output=True, text=True,
                       env={**os.environ, **env, "BALANCE_DB": str(tmp_path / "balance.db")})
    assert r.returncode == 0, r.stderr
    visit(tmp_path, "demo", "sample-budget", **env)
    r = run(f"FILES = {str(DEMO / 'files')!r}\nTODAY = {str(tmp_path / 'today')!r}\n" + """
import pathlib, bankcheck, db, importer, store
c = db.connect()
files = {p.name[0]: p for p in pathlib.Path(FILES).iterdir()}
bank = lambda n: importer.import_bank_file(c, files[n].read_text(), files[n].name, 'demo')
r = bank('1')
assert len(r.upgraded) == 1 and r.uncategorized == 2 and r.duplicates == 4 and r.bank_check.diff_cents == 0
r = bank('2')
assert r.card_payments['unpaired_checking'] == 0 and r.uncategorized == 1
pathlib.Path(TODAY).write_text('2027-01-16')
r = importer.import_pending_paste(c, files['3'].read_text(), 'demo')
assert len(r.added) == 4 and r.bank_check.diff_cents == 0
import pastelayout                                                 # the same four charges, laid out another bank's way
other = files['o'].read_text()
pieces = pastelayout.pieces(other)
r = importer.import_pending_paste(c, other, 'demo', layout=pastelayout.guess(pieces))
assert len(r.added) == 0 and r.duplicates == 4 and not r.skipped
pathlib.Path(TODAY).write_text('2027-01-25')
r = bank('4')
assert len(r.uncertain) == 1 and r.bank_check.level == 'off'      # the hardware store's changed amount
store.resolve_possible_duplicate(c, r.uncertain[0][0], True, 'demo')
assert bankcheck.check(c).diff_cents == 0                         # answered: matches to the cent
bank('5')
print('all good')
""", tmp_path, **env)
    assert r.stdout.strip() == "all good", r.stderr


def test_demo_files_are_what_the_builder_makes(tmp_path):
    r = run(f"import sys; sys.path.insert(0, {str(DEMO)!r})\nimport build\n"
            "for name, text in build.story().items():\n"
            "    assert (build.FILES / name).read_text() == text, name\nprint('same')",
            tmp_path, BALANCE_CONFIG=str(DEMO / "family.toml"))
    assert r.stdout.strip() == "same", r.stderr


def test_demo_controls_dont_exist_in_a_real_budget(client):
    page = client.get("/").get_data(as_text=True)
    assert "Sample budget" not in page
    assert client.post("/demo/advance", data={"csrf_token": form_token(client, "/add")}).status_code == 404


# ── safety ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("target", ["//other.example", "/\\other.example", "/\t/other.example", "https://other.example",
                                    "javascript:alert(1)", "", None])
def test_links_after_sign_in_never_leave_the_site(target):
    assert not auth.is_local_path(target)


def test_ordinary_paths_still_work():
    assert auth.is_local_path("/review?show=5")


def test_every_page_needs_a_sign_in(client):
    import app as appmod
    stranger = appmod.app.test_client()
    for rule in appmod.app.url_map.iter_rules():
        if rule.endpoint in ("auth.login", "static", "favicon"):
            continue
        url = re.sub(r"<[^>]+>", "1", rule.rule)
        r = stranger.open(url, method="POST" if "POST" in rule.methods and "GET" not in rule.methods else "GET")
        assert r.status_code in (302, 401), (url, r.status_code)
        assert r.status_code == 401 or "/login" in r.headers["Location"], url


def test_text_from_a_bank_file_cant_become_page_code(client):
    today = date.today()
    qfx = (f"<OFX><BANKMSGSRSV1><STMTTRN><DTPOSTED>{today:%Y%m%d}<TRNAMT>-9.99<FITID>XSS1"
           f"<NAME>&lt;b&gt;BOLD&lt;/b&gt; \"' onload=x</STMTTRN></BANKMSGSRSV1></OFX>")
    import db
    import importer
    c = db.connect()
    importer.import_bank_file(c, qfx, "x.qfx", "tester")
    c.execute("UPDATE transactions SET merchant = ? WHERE fitid = 'XSS1'", ("<script>alert(1)</script>",))
    c.commit()
    for url in ("/transactions", "/review", "/", "/trends?view=flow"):
        assert "<script>alert(1)" not in client.get(url).get_data(as_text=True), url


def test_secret_key_is_private(tmp_path):
    r = run("import app, db; print(oct((db.DB_PATH.parent / 'secret_key').stat().st_mode & 0o777))", tmp_path)
    if os.name != "nt":
        assert r.stdout.strip() == "0o600", r.stderr
