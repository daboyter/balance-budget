"""More than one credit card."""

import pytest

import config
import db
import importer
from conftest import USER
from test_budget import qfx
from test_public_setup import run


# ── several cards ────────────────────────────────────────────────────────────

CARDS = [config.Card("Blue card", ("bluebank crd",), ("payment - thank",)),
         config.Card("Green card", ("bluebank crd", "green epay"), ("payment - thank",)),
         config.Card("Store card", ("store card epay",), ("payment received",))]


@pytest.fixture
def cards(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CARDS", CARDS)
    monkeypatch.setattr(config, "ACCOUNTS", [("Checking", "checking")] + [(c.name, "credit_card") for c in CARDS])
    c = db.connect(tmp_path / "cards.db")
    yield c
    c.close()


def bring(conn, account, *lines, card=True):
    return importer.import_bank_file(conn, qfx(*lines, card=card), "f.qfx", USER, account=account)


def test_a_card_file_needs_to_say_which_card(cards):
    with pytest.raises(importer.BankFileError, match="choose the card"):
        bring(cards, None, ("20260904", "-25.10", "A1", "BOOKS"))
    with pytest.raises(importer.BankFileError, match="not Checking"):
        bring(cards, "Checking", ("20260904", "-25.10", "A1", "BOOKS"))
    assert bring(cards, "Green card", ("20260904", "-25.10", "A1", "BOOKS")).account == "Green card"
    # Checking is still the only one of its kind, so its files go straight in.
    assert bring(cards, None, ("20260904", "-5.00", "C1", "COFFEE"), card=False).account == "Checking"


def test_payments_go_to_the_right_card(cards):
    bring(cards, None, ("20260904", "-100.00", "C1", "BLUEBANK CRD AUTOPAY"), ("20260905", "-70.00", "C2", "BLUEBANK CRD AUTOPAY"),
          ("20260906", "-40.00", "C3", "STORE CARD EPAY"), ("20260907", "-55.00", "C4", "STORE CARD EPAY"), card=False)
    bring(cards, "Blue card", ("20260904", "100.00", "B1", "PAYMENT - THANK YOU"))
    bring(cards, "Green card", ("20260905", "70.00", "G1", "PAYMENT - THANK YOU"), ("20260907", "55.00", "G2", "PAYMENT - THANK YOU"))
    r = bring(cards, "Store card", ("20260906", "40.00", "S1", "PAYMENT RECEIVED"))
    # $55 left for the store card but only the green card has a $55 credit: not the same payment.
    assert r.card_payments == {"paired": 3, "unpaired_checking": 1, "unpaired_card": 1}
    kinds = {row["fitid"]: row["kind"] for row in cards.execute("SELECT fitid, kind FROM transactions")}
    assert [k for k, v in kinds.items() if v == "spend"] == ["C4"]


def test_the_wrong_cards_file_is_refused(cards):
    lines = [("20260904", "-25.10", "A1", "BOOKS"), ("20260905", "-9.00", "A2", "LUNCH")]
    bring(cards, "Blue card", *lines)
    with pytest.raises(importer.BankFileError, match="looks like it's from Blue card"):
        bring(cards, "Green card", *lines, ("20260906", "-3.00", "A3", "SNACK"))
    assert bring(cards, "Blue card", *lines, ("20260906", "-3.00", "A3", "SNACK")).duplicates == 2
    # Another bank numbering its charges alike isn't the same file.
    assert len(bring(cards, "Green card", ("20260910", "-12.00", "A1", "SHOES")).added) == 1


def test_a_card_added_later_shows_up(tmp_path):
    setup = "import config, db\nc = db.connect()\nprint([r['name'] for r in c.execute('SELECT name FROM accounts ORDER BY id')])"
    (tmp_path / "family.toml").write_text('[card]\nname = "Blue card"\n')
    assert run(setup, tmp_path).stdout.strip() == "['Checking', 'Blue card']"
    (tmp_path / "family.toml").write_text(
        '[card]\nname = "Blue card"\n[[another_card]]\nname = "Store card"\npayment_in_checking = ["Store Card EPAY"]\n')
    r = run(setup + "\nprint(config.CARDS[1].in_checking, config.CARDS[1].on_card == config.CARDS[0].on_card)", tmp_path)
    assert r.stdout.splitlines() == ["['Checking', 'Blue card', 'Store card']", "('store card epay',) True"], r.stderr


@pytest.mark.parametrize("text, says", [
    ('[[another_card]]\nname = "Credit card"\npayment_in_checking = ["x"]', "its own name"),
    ('[[another_card]]\nname = "Two"', "payment_in_checking must be a list"),
    ('[another_card]\nname = "Two"', "two square brackets"), ('[[another_card]]\n', "needs a name")])
def test_a_card_that_cant_work_says_why(tmp_path, text, says):
    (tmp_path / "family.toml").write_text(text)
    assert says in run("import config", tmp_path).stderr
