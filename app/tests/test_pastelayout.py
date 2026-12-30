"""Teaching Balance a bank's pending list: the guess, the reading, and the form."""

import json
import re
from datetime import date

import pytest

import db
import importer
import pastelayout as pl
from conftest import USER, form_token

TODAY = date(2026, 9, 6)

# One made-up list the way different banks' pages copy out. Each must be
# guessed without help and come out as the same four charges.
TABLE = """Date\tDescription\tStatus\tAmount\tBalance
09/05/2026\tCORNER MARKET #12\tPending\t-$29.23\t$1,470.77
09/04/2026\tFUEL STOP 881\tPending\t-$40.00\t$1,500.00
09/04/2026\tPAYROLL ACME\tPosted\t$500.00\t$1,540.00
09/03/2026\tTHE NOODLE BAR\tPosted\t-$18.50\t$1,040.00
"""
IN_AND_OUT = """Date\tDescription\tWithdrawals\tDeposits\tBalance
Sep 5\tCORNER MARKET #12\t29.23\t\t1,470.77
Sep 4\tFUEL STOP 881\t40.00\t\t1,500.00
Sep 4\tPAYROLL ACME\t\t500.00\t1,540.00
Sep 3\tTHE NOODLE BAR\t18.50\t\t1,040.00
"""
HEADINGS = """Pending transactions
Saturday, September 5
CORNER MARKET #12
Groceries
−$29.23
Friday, September 4
FUEL STOP 881
Gas
−$40.00
Posted transactions
PAYROLL ACME
Income
$500.00
Thursday, September 3
THE NOODLE BAR
Restaurants
−$18.50
Load more
"""
ONE_LINE = """Sep 5  CORNER MARKET #12  $29.23
Sep 4  FUEL STOP 881  $40.00
Sep 4  PAYROLL ACME  +$500.00
Sep 3  THE NOODLE BAR  $18.50
"""
STACKED = """9/5/26
CORNER MARKET #12
($29.23)
9/4/26
FUEL STOP 881
($40.00)
9/4/26
PAYROLL ACME
$500.00
9/3/26
THE NOODLE BAR
($18.50)
"""
CATEGORY_LAST = """CORNER MARKET #12
Sep 5
-$29.23
Groceries
FUEL STOP 881
Sep 4
-$40.00
Gas
PAYROLL ACME
Sep 4
$500.00
Income
THE NOODLE BAR
Sep 3
-$18.50
Dining
"""
OLDEST_FIRST = "\n".join(reversed(ONE_LINE.strip().splitlines()))
WANT = [(date(2026, 9, 3), "THE NOODLE BAR", -1850), (date(2026, 9, 4), "PAYROLL ACME", 50000),
        (date(2026, 9, 4), "FUEL STOP 881", -4000), (date(2026, 9, 5), "CORNER MARKET #12", -2923)]


def rows(reading):
    return [(i.date, i.description, i.cents) for i in reading.items]


@pytest.mark.parametrize("text", [TABLE, IN_AND_OUT, HEADINGS, ONE_LINE, STACKED, CATEGORY_LAST, OLDEST_FIRST],
                         ids=["table", "in-and-out", "headings", "one-line", "stacked", "category-last", "oldest-first"])
def test_common_layouts_are_guessed(text):
    ps = pl.pieces(text)
    layout = pl.guess(ps, TODAY)
    r = pl.read(ps, layout, TODAY)
    assert rows(r) == WANT and r.good and r.money_missed == 0
    # The labels the form would show give back the same reading.
    labels = {n: role for _p, n, role in pl.window(ps, layout, TODAY)}
    assert rows(pl.read(ps, pl.from_labels(ps, labels, layout["signs"]), TODAY)) == WANT
    assert pl.loads(pl.dumps(layout)) == json.loads(pl.dumps(layout))


def test_balance_and_status_are_read():
    r = pl.read(pl.pieces(TABLE), pl.guess(pl.pieces(TABLE), TODAY), TODAY)
    assert r.balance_cents == 147077 and [i.status for i in r.items] == ["posted", "posted", "pending", "pending"]
    r = pl.read(pl.pieces(HEADINGS), pl.guess(pl.pieces(HEADINGS), TODAY), TODAY)
    assert r.balance_cents is None and [i.status for i in r.items] == ["posted", "posted", "pending", "pending"]


def test_an_old_balance_isnt_taken_for_todays():
    text = TABLE.replace("\t$1,470.77", "\t")                 # the newest charge has no balance yet
    ps = pl.pieces(text)
    assert pl.read(ps, pl.guess(pl.pieces(TABLE), TODAY), TODAY).balance_cents is None


def test_a_date_above_one_charge_today_covers_two_tomorrow():
    ps = pl.pieces("Sep 5\nCORNER MARKET\n-$29.23\nSep 4\nFUEL STOP\n-$40.00\n")
    layout = pl.guess(ps, TODAY)
    r = pl.read(pl.pieces("Sep 5\nCORNER MARKET\n-$29.23\nBOOK NOOK\n-$10.00\nSep 4\nFUEL STOP\n-$40.00\n"), layout, TODAY)
    assert [(i.date.day, i.cents) for i in r.items] == [(4, -4000), (5, -1000), (5, -2923)] and not r.left_over


def test_a_balance_only_posted_charges_have_is_still_found():
    text = "".join(f"{s}\n{st}\nSep {d}\n{a}\n{b}" for s, st, d, a, b in [
        ("CORNER MARKET", "Pending", 5, "$29.23", ""), ("FUEL STOP", "Pending", 5, "$40.00", ""),
        ("NOODLE BAR", "Posted", 4, "$18.50", "$1,040.00\n"), ("BOOK NOOK", "Posted", 3, "$10.00", "$1,058.50\n")])
    ps = pl.pieces(text)
    layout = pl.guess(ps, TODAY)
    labels = {n: role for _p, n, role in pl.window(ps, layout, TODAY)}
    assert "balance" in labels.values()
    r = pl.read(ps, pl.from_labels(ps, labels, layout["signs"]), TODAY)
    assert [i.cents for i in r.items] == [-1000, -1850, -4000, -2923] and r.balance_cents is None


def test_the_running_balance_settles_the_sign():
    ps = pl.pieces(TABLE.replace("-$", "$"))                  # no signs at all
    assert rows(pl.read(ps, pl.guess(ps, TODAY), TODAY))[1:] == WANT[1:]


@pytest.mark.parametrize("text, want", [
    ("Sep 4", date(2026, 9, 4)), ("Sept. 4, 2026", date(2026, 9, 4)), ("4 Sep", date(2026, 9, 4)),
    ("Fri, Sep 4", date(2026, 9, 4)), ("12/30", date(2025, 12, 30)), ("9/4/26", date(2026, 9, 4)),
    ("2026-09-04", date(2026, 9, 4)), ("Today", TODAY), ("Yesterday", date(2026, 9, 5))])
def test_dates(text, want):
    assert pl.shape_of(text) == "date" and pl.read_date(text, TODAY) == want


@pytest.mark.parametrize("text, want", [("$1,234.56", (123456, "")), ("-$5", (500, "-")), ("$-5.10", (510, "-")),
                                        ("(12.34)", (1234, "-")), ("+ $50.00", (5000, "+")), ("$.99", (99, ""))])
def test_money(text, want):
    assert pl.shape_of(text) == "money" and pl.read_money(text) == want


def test_store_names_arent_money_or_dates():
    for text in ("CHECK 1234", "7-ELEVEN 33012", "MAY FLOWERS", "$", "24 HOUR GYM", "MARCH 5 CAFE"):
        assert pl.shape_of(text) == "text", text


def test_nothing_that_repeats_gives_no_guess():
    assert pl.guess(pl.pieces("Welcome back\nYour accounts\nSee offers"), TODAY) is None


@pytest.mark.parametrize("labels, says", [
    ({2: "amount"}, "store"), ({1: "store"}, "amount"), ({1: "store", 2: "amount", 5: "amount"}, "2 times"),
    ({1: "amount", 2: "store"}, "can't be read"), ({1: "store", 2: "amount", 99: "skip"}, "come through")])
def test_labels_that_cant_work_say_why(labels, says):
    with pytest.raises(pl.LayoutError, match=says):
        pl.from_labels(pl.pieces(STACKED), labels, "minus")


# ── importing ────────────────────────────────────────────────────────────────

def test_leftovers_are_reported_only_when_money_is_among_them(conn):
    layout = pl.guess(pl.pieces(TABLE), TODAY)
    assert importer.import_pending_paste(conn, TABLE, USER, today=TODAY, layout=layout).skipped == []
    r = importer.import_pending_paste(conn, TABLE + "Rewards earned\t$3.00\n", USER, today=TODAY, layout=layout)
    assert "$3.00" in r.skipped


def test_an_unknown_list_is_refused_not_half_read(conn):
    with pytest.raises(importer.UnknownLayout):
        importer.import_pending_paste(conn, TABLE, USER, today=TODAY)
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0


# ── the form ─────────────────────────────────────────────────────────────────

def fields(page):
    """What the browser would send back from the form as it stands."""
    import html
    out = {"csrf_token": re.search(r'name="csrf_token" value="([^"]+)"', page).group(1),
           "shown": html.unescape(re.search(r'name="shown" value="([^"]*)"', page).group(1)),
           "paste": html.unescape(re.search(r'<textarea name="paste"[^>]*>\n(.*?)</textarea>', page, re.S).group(1)),
           "signs": re.search(r'name="signs" value="(\w+)" checked', page).group(1)}
    for n, options in re.findall(r'name="part-(\d+)">(.*?)</select>', page, re.S):
        got = re.search(r'value="(\w+)" selected', options)
        out[f"part-{n}"] = got.group(1) if got else ""
    return out


def count(app_db=None):
    c = db.connect(db.DB_PATH)
    try:
        return c.execute("SELECT COUNT(*) FROM transactions WHERE source = 'pending-paste'").fetchone()[0]
    finally:
        c.close()


def paste(client, text, **more):
    return client.post("/upload", data={"csrf_token": form_token(client, "/upload"), "kind": "paste",
                                        "paste": text, **more}).get_data(as_text=True)


def test_teach_once_then_it_knows(client):
    page = paste(client, HEADINGS)
    assert "Your bank&#39;s list" in page or "Your bank's list" in page
    assert "4 charges" in page and count() == 0                         # shown, not imported
    done = client.post("/upload/teach", data={**fields(page), "do": "save"}).get_data(as_text=True)
    assert "Checking: done" in done and count() == 4
    assert "using the layout you taught it" in client.get("/upload").get_data(as_text=True)
    # The next paste goes straight in, and the same list again adds nothing.
    assert "Checking: done" in paste(client, HEADINGS) and count() == 4
    # The built-in layout still works beside it.
    assert "Checking: done" in paste(client, "DAIRY QUEEN #12345\nPending\nSep 4\n$29.23\n$1,000.00\n") and count() == 5
    client.post("/upload/forget-layout", data={"csrf_token": form_token(client, "/upload")})
    assert "Nothing is imported yet" in paste(client, HEADINGS)


def test_a_changed_label_is_shown_before_it_imports(client):
    f = fields(paste(client, HEADINGS))
    page = client.post("/upload/teach", data={**f, "signs": "plain", "do": "save"}).get_data(as_text=True)
    assert "You changed something" in page and count() == 0
    client.post("/upload/teach", data={**fields(page), "do": "save"})
    assert count() == 4


def test_a_mistake_keeps_what_was_chosen(client):
    f = fields(paste(client, HEADINGS))
    store_part = next(k for k, v in f.items() if v == "store")
    page = client.post("/upload/teach", data={**f, store_part: "", "do": "save"}).get_data(as_text=True)
    assert "Choose which part is the store" in page and count() == 0
    assert {k: v for k, v in fields(page).items() if k.startswith("part-")} == \
        {k: v for k, v in {**f, store_part: ""}.items() if k.startswith("part-")}


def test_the_pasted_text_isnt_kept(client):
    client.post("/upload/teach", data={**fields(paste(client, HEADINGS)), "do": "save"})
    c = db.connect(db.DB_PATH)
    kept = " ".join(str(v) for t in ("settings", "audit_log") for r in c.execute(f"SELECT * FROM {t}") for v in tuple(r))
    c.close()
    assert "Load more" not in kept and "Groceries" not in kept


def test_teaching_by_choice_and_reloading(client):
    page = paste(client, "DAIRY QUEEN #12345\nPending\nSep 4\n$29.23\n$1,000.00\n", teach="1")
    assert "The parts of one charge" in page and count() == 0
    assert client.get("/upload/teach").status_code == 302
