#!/usr/bin/env python3
"""
build.py: makes the sample budget. Every name, store and amount is invented.

    python3 start.py demo                  the normal way to run it
    python3 demo/build.py --write-files    rewrite demo/files/ after changing the story

The Harpers: two adults, two kids and a dog, paid every other Friday. Two
years of banking are generated, written out as QFX text and brought in through
the real importer, so the sample budget is made exactly the way a real one is.
History stops on Jan 7, 2027. What happens after that is in demo/files/, for
you to import by hand (demo/README.md is the walkthrough).

The numbers come out the same on every computer: they use a seeded random
generator, and only its random() method, which Python promises not to change.
"""

import calendar
import os
import pathlib
import random
import sys
from datetime import date, timedelta

HERE = pathlib.Path(__file__).resolve().parent
FILES = HERE / "files"
os.environ.setdefault("BALANCE_CONFIG", str(HERE / "family.toml"))
sys.path.insert(0, str(HERE.parent / "app"))

import auth  # noqa: E402  (these come after the settings above, which they read)
import budget  # noqa: E402
import config  # noqa: E402
import db  # noqa: E402
import demomode  # noqa: E402
import importer  # noqa: E402
import periods  # noqa: E402
import store  # noqa: E402

USER, PASSWORD = "demo", "sample-budget"        # only ever guards made-up data
FIRST = periods.period_for(date(2025, 1, 10)).index
NOW = periods.period_for(demomode.DATES[0]).index
LAST_PLANNED = periods.period_for(date(2027, 12, 31)).index - 1
HISTORY_ENDS = date(2027, 1, 7)
OPENING = 185000                                # checking on the first morning, cents

# ── the budget ───────────────────────────────────────────────────────────────
# (section, line, plan per pay period, Quick Add group)
ENVELOPES = [
    ("GIVE", "Giving", 10000, None),
    ("SAVE + INVEST", "Emergency Fund", 10000, None),
    ("HOUSING", "Household Goods", 6000, "Other"),
    ("FOOD", "Grocery", 34000, "Groceries"),
    ("FOOD", "Restaurants", 11000, "Restaurant"),
    ("TRANSPORTATION", "Gas", 9000, "Gas"),
    ("TRANSPORTATION", "Car Repairs", 3000, None),
    ("HEALTH + MEDICAL", "Doctor and Pharmacy", 3000, "Other"),
    ("CHILDREN", "Clothing", 4000, "Other"),
    ("CHILDREN", "Activities", 2000, "Other"),
    ("ADULTS", "Jordan's Spending Money", 3000, "Other"),
    ("ADULTS", "Casey's Spending Money", 3000, "Other"),
    ("PETS", "Pet Food", 2500, "Other"),
    ("PETS", "Vet", 1500, None),
    ("FUN + SUBSCRIPTIONS", "Entertainment", 4500, "Other"),
    ("EVENTS + HOLIDAYS", "Birthdays", 1000, "Other"),
    ("EVENTS + HOLIDAYS", "Christmas", 2500, "Other"),
    ("EVENTS + HOLIDAYS", "Vacation", 4000, "Other"),
]
# (section, line, amount, day of the month, bank text, how much it varies, on the card?)
BILLS = [
    ("HOUSING", "Mortgage", 142500, 1, "LAKEVIEW HOME LOANS MTG PMT", 0, False),
    ("UTILITIES", "Electric", 11800, 18, "TRI-COUNTY ELECTRIC COOP", 3400, False),
    ("UTILITIES", "Natural Gas", 6200, 20, "PRAIRIE GAS CO BILL PMT", 2600, False),
    ("UTILITIES", "Water", 4700, 12, "CITY OF FAIRMONT WATER", 500, False),
    ("UTILITIES", "Internet", 6500, 8, "BLUEJAY FIBER INTERNET", 0, False),
    ("UTILITIES", "Phone", 9400, 22, "CLEARTONE WIRELESS", 0, False),
    ("TRANSPORTATION", "Car Insurance", 12800, 5, "GRANITE MUTUAL AUTO INS", 0, False),
    ("CHILDREN", "Swim Lessons", 5500, 6, "FAIRMONT AQUATIC CENTER", 0, False),
    ("FUN + SUBSCRIPTIONS", "Movie Streaming", 1799, 15, "RECURRING FLICKERBOX TV", 0, True),
    ("FUN + SUBSCRIPTIONS", "Music Streaming", 1199, 3, "RECURRING TUNEHARBOR", 0, True),
    ("DEBT", "Car Loan", 26900, 10, "FIRST SAMPLE BANK AUTO LOAN", 0, False),
]
PAYCHECK, PART_TIME = 187200, 52000
FUNDS = [("TRANSPORTATION", "Car Repairs", 20000), ("PETS", "Vet", 5000), ("EVENTS + HOLIDAYS", "Birthdays", 0),
         ("EVENTS + HOLIDAYS", "Christmas", 0), ("EVENTS + HOLIDAYS", "Vacation", 15000)]
ROLLOVERS = [(("TRANSPORTATION", "Gas"), ("TRANSPORTATION", "Car Repairs")),
             (("FOOD", "Restaurants"), ("EVENTS + HOLIDAYS", "Vacation"))]
# Merchant rules: (bank text, budget line, friendly name)
RULES = [
    ("harbor point mfg", ("INCOME", "Paycheck"), "Harbor Point Manufacturing"),
    ("fairmont library", ("INCOME", "Part-time Job"), "Fairmont Library"),
    ("grace street", ("GIVE", "Giving"), "Grace Street Food Bank"),
    ("transfer to sav", ("SAVE + INVEST", "Emergency Fund"), "To savings"),
    ("greenleaf market", ("FOOD", "Grocery"), "Greenleaf Market"),
    ("pennywise foods", ("FOOD", "Grocery"), "Pennywise Foods"),
    ("meadowlark superstore", ("FOOD", "Grocery"), "Meadowlark Superstore"),
    ("copper kettle", ("FOOD", "Restaurants"), "The Copper Kettle"),
    ("luigis brick oven", ("FOOD", "Restaurants"), "Luigi's Brick Oven"),
    ("taco wagon", ("FOOD", "Restaurants"), "Taco Wagon"),
    ("quikstop fuel", ("TRANSPORTATION", "Gas"), "QuikStop"),
    ("bright hardware", ("HOUSING", "Household Goods"), "Bright Hardware"),
    ("parcelbarn", ("HOUSING", "Household Goods"), "ParcelBarn"),
    ("little sprouts", ("CHILDREN", "Clothing"), "Little Sprouts"),
    ("second chapter books", ("ADULTS", "Jordan's Spending Money"), "Second Chapter Books"),
    ("yarn and thread", ("ADULTS", "Casey's Spending Money"), "Yarn & Thread"),
    ("happy tails", ("PETS", "Pet Food"), "Happy Tails"),
    ("fairmont vet", ("PETS", "Vet"), "Fairmont Vet"),
    ("orpheum", ("FUN + SUBSCRIPTIONS", "Entertainment"), "Orpheum Cinema"),
    ("corner pharmacy", ("HEALTH + MEDICAL", "Doctor and Pharmacy"), "Corner Pharmacy"),
    ("dale's garage", ("TRANSPORTATION", "Car Repairs"), "Dale's Garage"),
    ("pinewood lake cabins", ("EVENTS + HOLIDAYS", "Vacation"), "Pinewood Lake Cabins"),
    ("toy attic", ("EVENTS + HOLIDAYS", "Christmas"), "The Toy Attic"),
    ("party corner", ("EVENTS + HOLIDAYS", "Birthdays"), "Party Corner"),
    ("state tax refund", ("INCOME", "Tax Return"), "State tax refund"),
]
# Things that don't happen every month: (date, bank text, cents, on the card?)
ONE_TIME = [
    (date(2025, 2, 27), "STATE TAX REFUND", 46100, False), (date(2025, 4, 16), "DALE'S GARAGE", -31240, False),
    (date(2025, 5, 9), "FAIRMONT VET CLINIC", -9800, False), (date(2025, 5, 17), "PARTY CORNER", -5460, True),
    (date(2025, 7, 18), "PINEWOOD LAKE CABINS", -61000, False), (date(2025, 9, 20), "PARTY CORNER", -4890, True),
    (date(2025, 11, 5), "DALE'S GARAGE", -14875, False), (date(2025, 11, 28), "THE TOY ATTIC", -21360, True),
    (date(2025, 12, 13), "THE TOY ATTIC", -17925, True), (date(2026, 3, 2), "STATE TAX REFUND", 52300, False),
    (date(2026, 5, 11), "FAIRMONT VET CLINIC", -10450, False), (date(2026, 5, 16), "PARTY CORNER", -6120, True),
    (date(2026, 6, 24), "DALE'S GARAGE", -42680, False), (date(2026, 7, 17), "PINEWOOD LAKE CABINS", -68500, False),
    (date(2026, 9, 19), "PARTY CORNER", -5275, True), (date(2026, 11, 27), "THE TOY ATTIC", -24510, True),
    (date(2026, 12, 12), "THE TOY ATTIC", -19840, True),
]


# ── two years of banking ─────────────────────────────────────────────────────

def _bill_day(y, m, day):
    """The day a bill posts: weekends move to Monday, as banks do."""
    d = date(y, m, min(day, calendar.monthrange(y, m)[1]))
    return d + timedelta(days={5: 2, 6: 1}.get(d.weekday(), 0))


def _months(start, end):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def history():
    """(checking lines, card lines), each [(date, bank text, cents)], from the first period through HISTORY_ENDS."""
    rng = random.Random(20270108)

    def between(lo, hi):
        return lo + int(rng.random() * (hi - lo + 1))

    start = periods.period_at(FIRST).start
    checking, card = [], []
    for p in range(FIRST, NOW):
        first = periods.period_at(p).start
        on = lambda: first + timedelta(days=between(0, 13))
        checking += [(first, "HARBOR POINT MFG PAYROLL", PAYCHECK),
                     (first + timedelta(days=2), "GRACE STREET FOOD BANK", -10000),
                     (first + timedelta(days=1), "ONLINE TRANSFER TO SAV", -10000)]
        for _ in range(between(3, 4)):
            checking.append((on(), "GREENLEAF MARKET #12", -between(5200, 11800)))
        checking.append((on(), "PENNYWISE FOODS 044", -between(1900, 5200)))
        for _ in range(between(2, 3)):
            place = ("THE COPPER KETTLE", "TST* LUIGIS BRICK OVEN", "TACO WAGON")[between(0, 2)]
            checking.append((on(), place, -between(2100, 5400)))
        for _ in range(2):
            checking.append((on(), "QUIKSTOP FUEL 208", -between(3300, 4700)))
        checking.append((on(), "HAPPY TAILS PET SUPPLY", -between(1900, 2900)))
        card.append((on(), "PARCELBARN.COM ORDER", -between(1800, 6100)))
        if rng.random() < 0.6:
            card.append((on(), "BRIGHT HARDWARE", -between(900, 4200)))
        if rng.random() < 0.6:
            card.append((on(), "LITTLE SPROUTS KIDS", -between(2200, 7800)))
        if rng.random() < 0.8:
            card.append((on(), "SECOND CHAPTER BOOKS", -between(900, 3600)))
        if rng.random() < 0.8:
            card.append((on(), "YARN AND THREAD CO", -between(1100, 3700)))
        if rng.random() < 0.8:
            card.append((on(), "ORPHEUM CINEMA", -between(2400, 6200)))
        if rng.random() < 0.5:
            checking.append((on(), "CORNER PHARMACY", -between(1000, 8200)))
    for y, m in _months(start, HISTORY_ENDS):
        checking.append((_bill_day(y, m, 15), "FAIRMONT LIBRARY PAYROLL", PART_TIME))
        for _section, _name, cents, day, text, varies, on_card in BILLS:
            line = (_bill_day(y, m, day), text, -(cents + between(-varies, varies) if varies else cents))
            (card if on_card else checking).append(line)
    for on_date, text, cents, on_card in ONE_TIME:
        (card if on_card else checking).append((on_date, text, cents))
    keep = lambda rows: sorted((r for r in rows if start <= r[0] <= HISTORY_ENDS), key=lambda r: (r[0], r[1], r[2]))
    checking, card = keep(checking), keep(card)
    # The card is paid in full on the 11th: everything bought through the end of the month before.
    for y, m in _months(start, HISTORY_ENDS):
        pay = card_payment(card, y, m)
        on_date = _bill_day(y, m, 11)
        if pay and on_date <= HISTORY_ENDS:
            checking.append((on_date, "REWARDS CARD AUTOPAY", -pay))
            card.append((on_date, "AUTOMATIC PAYMENT - THANK YOU", pay))
    return keep(checking), keep(card)


def card_payment(card, y, m):
    """What the payment in month (y, m) comes to: the purchases of the month before."""
    py, pm = (y - 1, 12) if m == 1 else (y, m - 1)
    return -sum(c for d, _t, c in card if c < 0 and (d.year, d.month) == (py, pm))


# ── what happens next: the files you import by hand ──────────────────────────

def story():
    """
    {file name: text} for demo/files/. Checking files overlap (each starts a
    few days before the last one ended), as real downloads do.
    """
    checking, card = history()
    balance = OPENING + sum(c for _d, _t, c in checking)
    jan = lambda day: date(2027, 1, day)
    payment = card_payment(card, 2027, 1)
    first = [
        (jan(8), "HARBOR POINT MFG PAYROLL", PAYCHECK), (jan(8), "BLUEJAY FIBER INTERNET", -6500),
        (jan(8), "GREENLEAF MARKET #12", -9634), (jan(9), "ONLINE TRANSFER TO SAV", -10000),
        (jan(9), "SQ *MAPLE LANE POTTERY", -4200), (jan(10), "GRACE STREET FOOD BANK", -10000),
        # Groceries, a lamp and a pair of kid's boots on one receipt: the one to split.
        (jan(10), "MEADOWLARK SUPERSTORE 31", -8640), (jan(10), "TST* LUIGIS BRICK OVEN", -3850), (jan(11), "FIRST SAMPLE BANK AUTO LOAN", -26900),
        (jan(11), "REWARDS CARD AUTOPAY", -payment), (jan(11), "QUIKSTOP FUEL 208", -3918),
        (jan(12), "CITY OF FAIRMONT WATER", -4655), (jan(12), "NORTHSIDE SKATE CLUB", -3600),
    ]
    second = [
        (jan(14), "GREENLEAF MARKET #12", -8817), (jan(15), "FAIRMONT LIBRARY PAYROLL", PART_TIME),
        (jan(15), "THE COPPER KETTLE", -6240), (jan(16), "BRIGHT HARDWARE", -7185),
        (jan(18), "TRI-COUNTY ELECTRIC COOP", -13460), (jan(19), "PENNYWISE FOODS 044", -4123),
        (jan(20), "PRAIRIE GAS CO BILL PMT", -8340), (jan(20), "QUIKSTOP FUEL 208", -3575),
        (jan(21), "NORTHSIDE SKATE CLUB", -3600), (jan(22), "HARBOR POINT MFG PAYROLL", PAYCHECK),
        (jan(22), "CLEARTONE WIRELESS", -9400), (jan(23), "ONLINE TRANSFER TO SAV", -10000),
        (jan(23), "GREENLEAF MARKET #12", -10288), (jan(24), "GRACE STREET FOOD BANK", -10000),
    ]
    card_first = [
        (jan(8), "PARCELBARN.COM ORDER", -3347), (jan(9), "TRAILHEAD OUTFITTERS", -8995),
        (jan(10), "ORPHEUM CINEMA", -3150), (jan(11), "AUTOMATIC PAYMENT - THANK YOU", payment),
    ]
    card_second = [
        (jan(13), "SECOND CHAPTER BOOKS", -2175), (jan(15), "RECURRING FLICKERBOX TV", -1799),
        (jan(17), "LITTLE SPROUTS KIDS", -4460), (jan(19), "PARCELBARN.COM ORDER", -2289),
        (jan(23), "YARN AND THREAD CO", -1890),
    ]
    after_first = balance + sum(c for _d, _t, c in first)
    # The bank's website on Jan 16: three pending charges. The restaurant's tip
    # and the hardware store's final amount aren't in yet, so both will post
    # for more than this.
    pending, running = [], after_first + second[1][2]
    for on_date, text, cents in [(jan(14), "GREENLEAF MARKET #12", -8817), (jan(15), "THE COPPER KETTLE", -5240),
                                 (jan(16), "BRIGHT HARDWARE", -6420)]:
        running += cents
        pending.append((on_date, text, cents, "Pending", running))
    paid_in = (jan(15), "FAIRMONT LIBRARY PAYROLL", PART_TIME, "Posted", after_first + PART_TIME)
    listed = list(reversed([paid_in] + pending))
    paste = "\n".join(f"{t}\n{status}\n{d:%b} {d.day}\n{'+' if c > 0 else ''}${abs(c) / 100:,.2f}\n${b / 100:,.2f}"
                      for d, t, c, status, b in listed) + "\n"
    # The same four charges the way another bank might show them, for trying
    # the "teach it your bank's list" form: dates as headings, a category under
    # each store, purchases with a minus sign and no running balance.
    other = []
    for heading, group in (("Pending transactions", list(reversed(pending))), ("Posted transactions", [paid_in])):
        other.append(heading)
        for d, t, c, _status, _b in group:
            kind = {"BRIGHT HARDWARE": "Home improvement", "THE COPPER KETTLE": "Restaurants",
                    "GREENLEAF MARKET #12": "Groceries"}.get(t, "Income")
            other += [f"{d:%A}, {d:%B} {d.day}", t, kind, f"{'-' if c < 0 else ''}${abs(c) / 100:,.2f}"]
    overlap = [r for r in checking if r[0] >= jan(4)]
    return {
        "1-checking-jan-12.qfx": qfx(overlap + first, after_first, jan(4), jan(12)),
        "2-card-jan-12.qfx": qfx(card_first, 0, jan(8), jan(12), card=True),
        "3-pending-list-jan-16.txt": paste,
        "other-bank-list-jan-16.txt": "\n".join(other) + "\n",
        "4-checking-jan-25.qfx": qfx(first[-3:] + second, after_first + sum(c for _d, _t, c in second), jan(11), jan(25)),
        "5-card-jan-25.qfx": qfx(card_first[-1:] + card_second, 0, jan(11), jan(25), card=True),
    }


def _with_ids(lines, prefix):
    """Each line with the bank's id for it: the date plus a count within that day, so overlapping files agree."""
    out, seen = [], {}
    for on_date, text, cents in lines:
        key = (on_date, text, cents)
        seen[key] = seen.get(key, 0) + 1
        slug = "".join(ch for ch in text if ch.isalnum())[:12]
        out.append((on_date, text, cents, f"{prefix}{on_date:%Y%m%d}{slug}{abs(cents)}{seen[key]}"))
    return out


def qfx(lines, balance, start, end, card=False):
    """A QFX file as a bank writes it. The card file leaves the balance out: Balance only checks checking."""
    message, wrapper, account = ("CREDITCARDMSGSRSV1", "CCSTMTRS", "<CCACCTFROM>\n<ACCTID>SAMPLE-CARD\n</CCACCTFROM>") if card \
        else ("BANKMSGSRSV1", "STMTRS", "<BANKACCTFROM>\n<BANKID>000000000\n<ACCTID>SAMPLE-CHECKING\n<ACCTTYPE>CHECKING\n</BANKACCTFROM>")
    body = "".join(f"<STMTTRN>\n<TRNTYPE>{'CREDIT' if c > 0 else 'DEBIT'}\n<DTPOSTED>{d:%Y%m%d}120000\n"
                   f"<TRNAMT>{c / 100:.2f}\n<FITID>{fid}\n<NAME>{t}\n</STMTTRN>\n"
                   for d, t, c, fid in _with_ids(lines, "R" if card else "C"))
    ledger = "" if card else f"<LEDGERBAL>\n<BALAMT>{balance / 100:.2f}\n<DTASOF>{end:%Y%m%d}120000\n</LEDGERBAL>\n"
    return (f"OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\n\n<OFX>\n<{message}>\n<{wrapper}>\n<CURDEF>USD\n{account}\n"
            f"<BANKTRANLIST>\n<DTSTART>{start:%Y%m%d}\n<DTEND>{end:%Y%m%d}\n{body}</BANKTRANLIST>\n{ledger}"
            f"</{wrapper}>\n</{message}>\n</OFX>\n")


# ── putting it in a database ─────────────────────────────────────────────────

def build(conn):
    """Fill an empty database with the sample budget as it stands on the first pretend date."""
    conn.execute("INSERT INTO users (username, display_name, password_hash, created_at) VALUES (?, ?, ?, ?)",
                 (USER, "The Harpers", auth.hash_password(PASSWORD), db.now()))
    ids = {(config.SECTION_INCOME, n): store.subcategory_id(conn, config.SECTION_INCOME, n)
           for n in config.INCOME_SUBCATEGORIES}
    for section, name, _plan, group in ENVELOPES:
        ids[section, name] = store.add_subcategory(conn, section, name, "envelope", USER, detail_group=group)
    for section, name, _cents, day, *_ in BILLS:
        suffix = "th" if 11 <= day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
        ids[section, name] = store.add_subcategory(conn, section, name, "envelope", USER, due_day=day,
                                                   due_note=f"{day}{suffix}", recurring=True)
    for pattern, line, name in RULES:
        store.add_rule(conn, pattern, None, None, config.RULE_CATEGORIZE, ids[line], USER, display=name)
    for section, name, _cents, _day, text, *_ in BILLS:
        store.add_rule(conn, text.replace("RECURRING ", "").lower(), None, None, config.RULE_CATEGORIZE,
                       ids[section, name], USER, display=name)
    store.set_carry_forward_start(conn, FIRST, OPENING, USER)
    for section, name, opening in FUNDS:
        store.make_fund(conn, ids[section, name], FIRST, USER, opening)
    for source, target in ROLLOVERS:
        store.set_rollover(conn, ids[source], [(ids[target], 100)], FIRST, USER)
    for p in range(FIRST, LAST_PLANNED + 1):
        store.set_plan(conn, p, ids["INCOME", "Paycheck"], PAYCHECK, USER)
        if budget.due_in(15, periods.period_at(p)):
            store.set_plan(conn, p, ids["INCOME", "Part-time Job"], PART_TIME, USER)
        for section, name, cents, _group in ENVELOPES:
            store.set_plan(conn, p, ids[section, name], cents, USER)
        for section, name, cents, day, *_ in BILLS:
            if budget.due_in(day, periods.period_at(p)):
                store.set_plan(conn, p, ids[section, name], cents, USER)
    conn.commit()

    checking, card = history()
    start = periods.period_at(FIRST).start
    importer.import_bank_file(conn, qfx(checking, OPENING + sum(c for _d, _t, c in checking), start, HISTORY_ENDS),
                              "checking-history.qfx", USER)
    importer.import_bank_file(conn, qfx(card, 0, start, HISTORY_ENDS, card=True), "card-history.qfx", USER)
    # Typed on a phone at the table. File 1 has the bank's version of it.
    store.add_transaction(conn, account_id=db.account_id(conn, config.ACCOUNT_CHECKING), on=date(2027, 1, 10),
                          merchant="Pizza with the cousins", cents=-3850, status=config.STATUS_MANUAL,
                          source=config.SOURCE_QUICK_ADD, username=USER,
                          subcategory_id=ids["FOOD", "Restaurants"], detail_group="Restaurant")
    conn.commit()


def write_files():
    FILES.mkdir(exist_ok=True)
    for name, text in story().items():
        (FILES / name).write_text(text, encoding="utf-8", newline="\n") if sys.version_info >= (3, 10) \
            else (FILES / name).write_bytes(text.encode())
        print(f"wrote demo/files/{name}")


def main():
    if "--write-files" in sys.argv:
        return write_files()
    if os.environ.get("BALANCE_DEMO") != "1":
        sys.exit("Run it with: python3 start.py demo")      # so this can never fill a real database
    db.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = db.connect()
    if conn.execute("SELECT 1 FROM users").fetchone():
        sys.exit("That database already has a budget in it.")
    build(conn)
    pathlib.Path(os.environ["BALANCE_SIM_TODAY_FILE"]).write_text(demomode.DATES[0].isoformat())


if __name__ == "__main__":
    main()
