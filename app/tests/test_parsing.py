"""
test_parsing.py: money, pay periods, merchant names and rules, bank files,
the pending paste, and duplicate matching. No database needed.

"""

from datetime import date

import pytest

import config
import periods
from ledger import Existing, Incoming, classify, History
from merchants import MerchantMap, Rule, normalize, parse_pattern, same_merchant, suggest_pattern
from money import fmt, parse_cents
from ofx import parse_ofx, parse_csv
from pending import parse_date_no_year, parse_pending_text

TODAY = date(2026, 9, 5)


# ── money ────────────────────────────────────────────────────────────────────

def test_parse_cents_forms():
    assert parse_cents("$1,234.56") == 123456
    assert parse_cents("(12.34)") == -1234
    assert parse_cents("-31.47") == -3147
    assert parse_cents("+$50") == 5000
    assert parse_cents("0.29") == 29
    assert parse_cents("1,234") == 123400
    with pytest.raises(ValueError):
        parse_cents("abc")
    with pytest.raises(ValueError):
        parse_cents("1.234")


def test_fmt():
    assert fmt(123450) == "$1,234.50"
    assert fmt(-1234) == "-$12.34"
    assert fmt(5) == "$0.05"


# ── pay periods ──────────────────────────────────────────────────────────────

def test_periods_from_the_first_payday():
    assert periods.period_for(date(2026, 9, 4)).index == 2           # Aug 28 - Sep 10
    assert periods.period_for(date(2026, 10, 23)).label == "Oct 23 – Nov 5"
    assert periods.period_at(11).start == date(2027, 1, 1)


def test_periods_go_back_before_the_anchor():
    p = periods.period_for(date(2026, 7, 30))
    assert p.index == -1 and p.start == date(2026, 7, 17) and p.end == date(2026, 7, 30)
    june = periods.period_for(date(2024, 6, 14))
    assert june.contains(date(2024, 6, 14)) and june.start.weekday() == 4      # a Friday


# ── merchants ────────────────────────────────────────────────────────────────

def test_normalize_strips_noise():
    assert normalize("SQ *JAVA HUT  SPRINGFIELD IL") == "JAVA HUT"
    assert normalize("DAIRY QUEEN #12345 SPRINGFIELD IL") == "DAIRY QUEEN"
    assert normalize("RECURRING CLOUDBOX PHOTO SUB") == "CLOUDBOX PHOTO"


def test_same_merchant():
    assert same_merchant("DAIRY QUEEN #12345", "DAIRY QUEEN #12345 SPRINGFIELD IL")
    assert same_merchant("WM SUPERCENTER #100", "WM SUPERCENTER #100 SPRINGFIELD IL")
    assert same_merchant("Walmart", "WALMART.COM WALMART.COM BENTONVI")
    assert not same_merchant("DOLLAR TREE", "DOLLAR GENERAL")
    assert not same_merchant("McDonald's", "DAISY'S COFFEEHOUSE")


def _rule(text, sub, display=""):
    pattern, amount, day = parse_pattern(text)
    return Rule(pattern=pattern, amount_cents=amount, day=day, subcategory_id=sub, display=display)


def test_merchant_map_longest_pattern_wins():
    m = MerchantMap([_rule("state farm", 1), _rule("state farm billg", 2), _rule("transfer to sav", 3)])
    assert m.match("STATE FARM BILLG 123").subcategory_id == 2
    assert m.match("STATE FARM RO 99").subcategory_id == 1
    assert m.match("nothing") is None
    assert suggest_pattern("SOME NEW PLACE LLC SPRINGFIELD IL") == "some new place"


def test_merchant_map_amount_and_day_conditions():
    m = MerchantMap([
        _rule("apple.com", 1, "Apple.com"),
        _rule("apple.com | $14.95 | day 1", 2, "Music App"),
        _rule("Apple.com | $14.95 | day 21st", 1, "Cloud Storage"),
        _rule("apple.com | 9.99 | day 1", 3, "Fitness App"),
        _rule("apple.com | $0.99", 1, "News App"),
    ])
    qfx = "APPLE.COM/B  CUPERTINO CA"
    assert m.match(qfx, -1495, date(2026, 9, 1)).display == "Music App"
    assert m.match(qfx, -1495, date(2026, 8, 3)).display == "Music App"     # 1st on a Saturday, posted Monday
    assert m.match(qfx, -1495, date(2026, 9, 21)).display == "Cloud Storage"
    assert m.match(qfx, -1495, date(2026, 9, 30)).display == "Music App"    # a day early, across the month end
    assert m.match(qfx, -1495, date(2026, 9, 10)).display == "Apple.com"        # neither day: plain rule
    assert m.match(qfx, -999, date(2026, 11, 1)).display == "Fitness App"
    assert m.match(qfx, -999, date(2026, 9, 15)).display == "Apple.com"
    assert m.match("RECURRING APPLE.COM/BILL ONE APPLE PARK WAY CUPERTINO CA", -99,
                   date(2026, 9, 22)).display == "News App"
    assert m.match(qfx).display == "Apple.com"                                   # no amount/date known
    assert m.rules[2].text == "apple.com | $14.95 | day 21"


def test_rule_bad_condition_is_an_error():
    with pytest.raises(ValueError):
        parse_pattern("apple.com | around the first")
    with pytest.raises(ValueError):
        parse_pattern(" | $5")


# ── bank files ───────────────────────────────────────────────────────────────

QFX = """OFXHEADER:100
<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKACCTFROM><BANKID>123<ACCTID>99998888<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST><DTSTART>20260901<DTEND>20260905
<STMTTRN>
<TRNTYPE>DEBIT
<DTPOSTED>20260904120000.000[-5:CDT]
<TRNAMT>-31.47
<FITID>TEST-0001
<NAME>WM SUPERCENTER #100
<MEMO>SPRINGFIELD IL
</STMTTRN><STMTTRN>
<TRNTYPE>CREDIT
<DTPOSTED>20260904
<TRNAMT>2400.00
<FITID>X1
<NAME>ACME PAYROLL
</STMTTRN></BANKTRANLIST>
<LEDGERBAL><BALAMT>1000.00<DTASOF>20260905120000</LEDGERBAL><AVAILBAL><BALAMT>1100.00<DTASOF>20260905</AVAILBAL>
</STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>"""


def test_parse_ofx():
    f = parse_ofx(QFX)
    assert len(f.items) == 2
    wm, pay = f.items
    assert wm.date == date(2026, 9, 4) and wm.cents == -3147 and wm.fitid == "TEST-0001"
    assert wm.description == "WM SUPERCENTER #100" and wm.memo == "SPRINGFIELD IL"
    assert pay.is_credit and pay.spend == 240000


def test_parse_ofx_account_kind_and_balance_but_never_the_number():
    f = parse_ofx(QFX)
    assert f.account_kind == "checking"
    assert f.ledger_balance_cents == 100000 and f.ledger_balance_as_of == "2026-09-05"
    assert (f.start, f.end) == ("2026-09-01", "2026-09-05")
    assert "99998888" not in repr(f)                      # the account number goes nowhere
    card = parse_ofx(QFX.replace("BANKMSGSRSV1", "CREDITCARDMSGSRSV1").replace("BANKACCTFROM", "CCACCTFROM"))
    assert card.account_kind == "credit_card"


def test_parse_csv_debit_credit_columns():
    f = parse_csv("Transaction Date,Description,Debit,Credit\n10/02/2026,AMAZON MKTPL,25.10,\n"
                  "10/05/2026,PAYMENT THANK YOU,,100.00\n")
    assert [(i.date, i.cents) for i in f.items] == [(date(2026, 10, 2), -2510), (date(2026, 10, 5), 10000)]
    assert f.account_kind is None


# ── pending paste ────────────────────────────────────────────────────────────

PASTE = """DAIRY QUEEN #12345
Pending
Sep 4
$29.23
$1,000.00
WM SUPERCENTER #100
Pending
Sep 4
$31.47
$1,029.23
PAYROLL DEPOSIT
Posted
Sep 3
$100.00
$1,060.70
DAISY'S COFFEEHOUSE
Pending
Sep 3
$9.39
$960.70
"""


def test_pending_date_year_inference():
    today = date(2026, 10, 25)
    assert parse_date_no_year("Oct 26", today) == date(2026, 10, 26)     # scheduled, dated tomorrow
    assert parse_date_no_year("Oct 24", today) == date(2026, 10, 24)
    assert parse_date_no_year("Nov 10", today) == date(2025, 11, 10)     # too far ahead: last year
    assert parse_date_no_year("Dec 30", date(2027, 1, 2)) == date(2026, 12, 30)
    assert parse_date_no_year("Jan 2", date(2026, 12, 30)) == date(2027, 1, 2)
    assert parse_date_no_year("Feb 29", date(2028, 3, 1)) == date(2028, 2, 29)
    assert parse_date_no_year("Feb 29", date(2027, 3, 1)) == date(2024, 2, 29)


def test_parse_pending_paste():
    paste = parse_pending_text(PASTE, today=TODAY)
    assert paste.current_balance_cents == 100000
    assert [i.description for i in paste.items] == \
        ["DAISY'S COFFEEHOUSE", "PAYROLL DEPOSIT", "WM SUPERCENTER #100", "DAIRY QUEEN #12345"]
    dq = paste.items[-1]
    assert dq.date == date(2026, 9, 4) and dq.cents == -2923 and dq.status == config.STATUS_PENDING
    # The running balance rose by 100 across PAYROLL: a credit, though printed without '+'.
    payroll = paste.items[1]
    assert payroll.cents == 10000 and payroll.status == config.STATUS_POSTED


# ── matching ─────────────────────────────────────────────────────────────────

def _t(**kw):
    base = dict(id=5, date=date(2026, 9, 4), merchant="Dairy Queen", cents=-2923,
                status=config.STATUS_PENDING, source=config.SOURCE_PENDING,
                bank_description="DAIRY QUEEN #12345", subcategory="Restaurants")
    base.update(kw)
    return Existing(**base)


def _bank(on, text, cents, fitid):
    return Incoming(on, text, cents, config.SOURCE_BANK, fitid=fitid)


def test_classify_fitid_duplicate():
    rows = [_t(status="posted", source="bank", fitid="F1")]
    assert classify(_bank(date(2026, 9, 5), "DAIRY QUEEN #12345 SPRINGFIELD IL", -2923, "F1"), rows).kind == "duplicate"


def test_classify_pending_upgrade_with_tip():
    m = classify(_bank(date(2026, 9, 6), "DAIRY QUEEN #12345 SPRINGFIELD IL", -3423, "F2"), [_t()])
    assert m.kind == "upgrade" and "tip" in m.reason


def test_classify_pending_tip_too_big_asks():
    assert classify(_bank(date(2026, 9, 6), "DAIRY QUEEN #12345", -6000, "F3"), [_t()]).kind == "uncertain"


def test_classify_non_restaurant_amount_change_asks():
    rows = [_t(merchant="Walmart", subcategory="Grocery", bank_description="WM SUPERCENTER #100", cents=-3147)]
    assert classify(_bank(date(2026, 9, 5), "WM SUPERCENTER #100 SPRINGFIELD IL", -3347, "F4"), rows).kind == "uncertain"


def test_classify_repasted_pending_is_duplicate_even_after_posting():
    rows = [_t(status="posted", source="bank", fitid="F2", cents=-3423)]
    inc = Incoming(date(2026, 9, 4), "DAIRY QUEEN #12345", -2923, config.SOURCE_PENDING, status=config.STATUS_PENDING)
    assert classify(inc, rows).kind == "duplicate"


def test_classify_lookalike_pending_charges_are_not_repeats():
    posted = _t(id=7, date=date(2026, 11, 7), merchant="Apple.com", cents=-999, status="posted", source="bank",
                fitid="A7", bank_description="APPLE.COM/BILL", subcategory="Apple")
    inc = Incoming(date(2026, 11, 11), "APPLE.COM/BILL", -999, config.SOURCE_PENDING, status=config.STATUS_PENDING)
    assert classify(inc, [posted]).kind == "new"                          # four days apart: a different charge
    same_day = _t(id=8, date=date(2026, 11, 11), merchant="Apple.com", cents=-999,
                  bank_description="APPLE.COM/BILL", subcategory="Apple")
    assert classify(inc, [same_day]).kind == "duplicate"                  # pasted again
    assert classify(inc, [same_day], {8}).kind == "new"                   # second $9.99 in the same paste


def test_classify_claimed_row_not_reused():
    assert classify(_bank(date(2026, 9, 5), "DAIRY QUEEN #12345", -2923, "F5"), [_t()], {5}).kind == "new"


def test_classify_purchase_never_matches_deposit():
    rows = [_t(cents=2923, status="posted", source="bank", fitid="")]
    assert classify(_bank(date(2026, 9, 4), "DAIRY QUEEN #12345", -2923, "F6"), rows).kind == "new"


def test_classify_paste_posted_line_is_upgraded_by_bank():
    rows = [_t(status="posted", source=config.SOURCE_PENDING, fitid="")]
    assert classify(_bank(date(2026, 9, 5), "DAIRY QUEEN #12345 SPRINGFIELD IL", -2923, "F7"), rows).kind == "upgrade"


def test_classify_typed_entry_confirmed_by_bank():
    rows = [_t(merchant="Aldi", bank_description="", status=config.STATUS_MANUAL, source=config.SOURCE_QUICK_ADD,
               subcategory="Grocery", cents=-6418)]
    assert classify(_bank(date(2026, 9, 5), "ALDI 12345 SPRINGFIELD IL", -6418, "F8"), rows).kind == "upgrade"


def test_history_latest_same_side_only():
    h = History([(  "2026-08-01", "Casey's", "CASEYS #1234 SPRINGFIELD IL", 7, False),
                 ("2026-09-01", "Casey's", "CASEYS #1234 SPRINGFIELD IL", 8, False),
                 ("2026-09-02", "CASEYS REFUND", None, 9, True)])
    assert h.latest("CASEY'S #1234 SPRINGFIELD IL", income=False)[3] == 8
    assert h.latest("CASEYS REFUND", income=True)[3] == 9
    assert h.latest("GREENLEAF 1234", income=False) is None


def test_rules_match_punctuated_names_by_their_normalized_form():
    m = MerchantMap([_rule("caseys", 1), _rule("wal mart", 2)])
    assert m.match("CASEY'S #1234 SPRINGFIELD IL").subcategory_id == 1
    assert m.match("WAL WAL-MAR 0100 WAL-MART SPRINGFIELD").subcategory_id == 2


def test_history_never_learns_from_paper_checks():
    h = History([("2026-10-14", "Check 101 (Pay First)", "PAY FIRST CHECK", 7, False)])
    assert h.latest("PAY FIRST CHECK", income=False) is None


def test_classify_repasted_pending_with_tip_updates_the_pending_row():
    rows = [_t(id=305, date=date(2026, 10, 24), merchant="Rose's Garden Grill", cents=-12054,
               bank_description="CKEROSE'S GARDEN GRILL CKEROSE'S GARDEN GRILL SHELBYVILLE IL")]
    inc = Incoming(date(2026, 10, 25), "CKEROSE'S GARDEN GRILL 100 MAIN ST SHELBYVILLE IL", -14654,
                   config.SOURCE_PENDING, status=config.STATUS_PENDING)
    m = classify(inc, rows)
    assert m.kind == "pending-update" and m.existing.id == 305 and "26.00" in m.reason
    too_big = Incoming(date(2026, 10, 25), "CKEROSE'S GARDEN GRILL", -30000, config.SOURCE_PENDING,
                       status=config.STATUS_PENDING)
    assert classify(too_big, rows).kind == "new"                          # not a tip: a different meal


def test_same_merchant_across_bank_spellings():
    assert normalize("CKEROSE'S GARDEN GRILL SHELBYVILLE IL") == "ROSES GARDEN GRILL"
    assert same_merchant("CKE*ROSE S  SHELBYVILLE IL", "CKEROSE'S GARDEN GRILL 100 MAIN ST SHELBYVILLE IL")
    assert same_merchant("Rose's Garden Grill", "CKE*ROSE S  SHELBYVILLE IL")
    assert not same_merchant("DOLLAR TREE", "DOLLAR GENERAL")
    assert not same_merchant("WAL", "WALGREENS")
