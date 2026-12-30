"""
importer.py: bring a bank file or a pending paste into the database.

    result = importer.import_bank_file(conn, text, filename, username)
    result = importer.import_pending_paste(conn, text, username)

For each incoming transaction (ledger.classify decides which):

    duplicate  -> skipped, counted
    upgrade    -> the stored pending/typed row becomes the posted bank version
    pending-update -> a pending restaurant charge re-pasted with the tip added:
                  the same row takes the new amount and stays pending
    uncertain  -> stored, but flagged "same purchase as #N?" and not counted
                  until someone answers in Review
    new        -> categorized, then stored:
                    1. a Merchant Map rule (which may say transfer or ignore)
                    2. otherwise how this merchant was categorized last time
                    3. otherwise left uncategorized for Review (it still
                       counts, as "Uncategorized")

Nothing waits for answers: everything goes in at once, in a single database
transaction, and the open questions wait in Review. Totals stay
honest meanwhile: uncategorized spending is counted, possible duplicates
aren't.

Stale pending items (older than 10 days, never posted) aren't handled here;
Review lists them, since they're a matter of time passing, not of an import.
"""

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

import bankcheck
import clock
import config
import db
import ofx
import pastelayout
import pending
import store
from ledger import History, classify
from merchants import MerchantMap
from money import fmt


class BankFileError(ValueError):
    """The file can't be imported as given; the message says why and what to do."""


class UnknownLayout(BankFileError):
    """A pending list Balance can't read yet. The Upload page answers this with the teaching form (entry.py)."""


@dataclass
class Result:
    import_id: int = 0
    account: str = ""
    added: list = field(default_factory=list)          # (id, date, merchant, cents, how it was categorized)
    upgraded: list = field(default_factory=list)       # (id, merchant, old cents, new cents, reason)
    duplicates: int = 0
    corrected: list = field(default_factory=list)      # (id, merchant, old cents, bank's cents): same bank id, amount fixed
    uncertain: list = field(default_factory=list)      # (new id, existing id, reason)
    uncategorized: int = 0
    transfers: int = 0
    ignored: int = 0
    balance_cents: object = None                       # the bank's balance, when the file/paste had one
    skipped: list = field(default_factory=list)
    already_imported: bool = False                     # the identical file was imported before
    bank_check: object = None                          # bankcheck.BankCheck, after a checking import with a balance
    card_payments: dict = field(default_factory=dict)  # pair_card_payments' counts, after this import

    def summary(self):
        return {"added": len(self.added), "upgraded": len(self.upgraded), "duplicates": self.duplicates,
                "corrected": len(self.corrected),
                "uncertain": len(self.uncertain), "uncategorized": self.uncategorized,
                "transfers": self.transfers, "ignored": self.ignored, "skipped": len(self.skipped),
                "balance": fmt(self.balance_cents) if self.balance_cents is not None else None,
                "card_payments": self.card_payments}


def import_bank_file(conn, text, filename, username, account=None, commit=True):
    """
    `account` is an account name (config.ACCOUNT_*). A QFX/OFX file says
    whether it's checking or a credit card, so it can be left out unless
    there are several cards; a CSV can't say, so it's required then. It must
    agree with the file if both are known.
    """
    parsed = ofx.parse_bank_text(text, filename)
    could_be = [name for name, kind in config.ACCOUNTS if parsed.account_kind in (None, kind)]
    if account and account not in could_be:
        raise BankFileError(f"{filename} is a {parsed.account_kind.replace('_', ' ')} statement, not {account}"
                            if parsed.account_kind else f"There's no account called {account}")
    if not account:
        if len(could_be) > 1:
            raise BankFileError(f"{filename} is from a credit card, but doesn't say which one; choose the card"
                                if parsed.account_kind else
                                f"{filename} doesn't say which account it's from; choose the account")
        account = could_be[0]
    _refuse_another_cards_file(conn, parsed.items, account, filename)
    sha = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
    result = _run(conn, parsed.items, account, username, kind="bank-file", filename=filename, sha=sha)
    result.skipped += parsed.skipped
    if parsed.ledger_balance_cents is not None:
        result.balance_cents = parsed.ledger_balance_cents
        conn.execute("INSERT INTO balance_snapshots (account_id, as_of, cents, source, import_id) "
                     "VALUES (?, ?, ?, 'bank-file', ?)",
                     (db.account_id(conn, account), parsed.ledger_balance_as_of, parsed.ledger_balance_cents,
                      result.import_id))
    _finish(conn, result, username, commit)
    return result


def _refuse_another_cards_file(conn, items, account, filename):
    """
    With several cards it's easy to pick the wrong one, and then every charge
    counts twice. The bank's own ids give it away: if most of this file is
    already in Balance under another account, stop. (Id, date and amount all
    have to match, because two banks can number their charges alike.)
    """
    ids = [i for i in items if i.fitid]
    if not ids:
        return
    here = db.account_id(conn, account)
    elsewhere = Counter()
    for i in ids:
        for r in conn.execute("SELECT a.name FROM transactions t JOIN accounts a ON a.id = t.account_id "
                              "WHERE t.fitid = ? AND t.date = ? AND t.cents = ? AND t.account_id != ?",
                              (i.fitid, i.date.isoformat(), i.cents, here)):
            elsewhere[r["name"]] += 1
    for name, n in elsewhere.most_common(1):
        if n * 2 > len(ids):
            raise BankFileError(f"{filename} looks like it's from {name}, not {account}: its charges are already there")


def _now_as_of(today=None):
    """This moment, on the day Balance thinks it is (the demo pretends; clock.py)."""
    return f"{today or clock.today()}T{db.now()[11:]}"


def _read_pending(conn, text, today, layout):
    """(charges, the bank's balance or None, what couldn't be read) from a pasted pending list."""
    if layout is None:
        # The layout somebody taught comes first: they've seen how it reads
        # their list. Then the one Balance has always known.
        taught = pastelayout.loads(db.get_setting(conn, pastelayout.SETTING))
        if taught:
            r = pastelayout.read(pastelayout.pieces(text), taught, today)
            if r.good:
                return _taught_reading(r)
        parsed = pending.parse_pending_text(text, today=today)
        if parsed.items and len(parsed.skipped_lines) <= len(parsed.items):
            return parsed.items, parsed.current_balance_cents, parsed.skipped_lines
        raise UnknownLayout("Balance doesn't recognize how this list is laid out. Paste it on the Upload page, "
                            "which will ask what each part is.")
    return _taught_reading(pastelayout.read(pastelayout.pieces(text), layout, today))


def _taught_reading(r):
    """Leftovers matter only when an amount is among them; otherwise they're column headings and buttons."""
    return r.items, r.balance_cents, r.left_over if r.money_missed else []


def import_pending_paste(conn, text, username, today=None, commit=True, layout=None):
    """
    The pending list from the bank's website: always the checking account.
    `layout` (pastelayout.py) reads it one particular way; without it, the
    saved layout and the built-in one are tried. Raises UnknownLayout when
    neither fits.
    """
    items, balance, skipped = _read_pending(conn, text, today, layout)
    result = _run(conn, items, config.ACCOUNT_CHECKING, username, kind="pending-paste")
    result.skipped += skipped
    if balance is not None:
        result.balance_cents = balance
        conn.execute("INSERT INTO balance_snapshots (account_id, as_of, cents, source, import_id) "
                     "VALUES (?, ?, ?, 'pending-paste', ?)",
                     (db.account_id(conn, config.ACCOUNT_CHECKING), _now_as_of(today), balance,
                      result.import_id))
    _finish(conn, result, username, commit)
    return result


def _finish(conn, result, username, commit=True):
    """Pair up card payments (either side may have just arrived), record the import, commit."""
    result.card_payments = pair_card_payments(conn, username)
    # Pairing just settled any card payments that came in without a rule, so
    # count again: the page should ask only for what Review will actually show.
    kinds = [conn.execute("SELECT kind, subcategory_id FROM transactions WHERE id = ?", (a[0],)).fetchone()
             for a in result.added]
    result.uncategorized = sum(k["kind"] == config.KIND_SPEND and k["subcategory_id"] is None for k in kinds)
    result.transfers = sum(k["kind"] == config.KIND_TRANSFER for k in kinds)
    # With this import's rows and balance in place, compare the bank's balance
    # with Balance's records. Done before a dry run rolls back, so a dry run
    # shows the check too.
    if result.account == config.ACCOUNT_CHECKING and result.balance_cents is not None:
        result.bank_check = bankcheck.check(conn, config.ACCOUNT_CHECKING)
    conn.execute("UPDATE imports SET summary = ? WHERE id = ?", (json.dumps(result.summary()), result.import_id))
    db.audit(conn, username, "import", f"#{result.import_id} {result.account}: {json.dumps(result.summary())}")
    if commit:
        conn.commit()
    else:
        conn.rollback()


def apply_rules_to_uncategorized(conn, username):
    """
    Run the Merchant Map over every transaction still uncategorized (after a
    rule is added from a page). Returns how many it categorized. Rows someone
    categorized by hand are never touched.
    """
    rules = MerchantMap.load(conn)
    n = 0
    for r in conn.execute("SELECT id, merchant, bank_description, cents, date FROM transactions "
                          "WHERE kind = 'spend' AND subcategory_id IS NULL AND possible_duplicate_of IS NULL").fetchall():
        rule = rules.match(r["bank_description"] or r["merchant"], r["cents"], date.fromisoformat(r["date"])) \
            or rules.match(r["merchant"], r["cents"], date.fromisoformat(r["date"]))
        if not rule:
            continue
        kind = {config.RULE_CATEGORIZE: config.KIND_SPEND, config.RULE_TRANSFER: config.KIND_TRANSFER,
                config.RULE_IGNORE: config.KIND_IGNORE}[rule.action]
        store.categorize(conn, r["id"], username, subcategory_id=rule.subcategory_id, kind=kind,
                         merchant=rule.display or None)
        n += 1
    return n


def pair_card_payments(conn, username):
    """
    Match each card payment leaving checking ("BIGBANK CREDIT CRD AUTOPAY") with
    the credit that paid the card down ("AUTOMATIC PAYMENT - THANK"): same
    amount, a few days apart. A matched pair is a transfer between your own
    accounts, so neither side counts; the card's purchases count instead.

    A checking payment with no credit on the card side paid for purchases
    from before the card download starts, which Balance can't see. It stays
    an expense (DEBT / Credit Card) so that money still counts. A card credit
    with no checking side (paid from somewhere else) is a transfer.

    With several cards, a payment is matched only to a credit on a card whose
    wording it fits. Cards from one bank often share that wording; then the
    amount and the date decide.

    Runs after every import and settles every payment each time, so it
    doesn't matter which file arrives first.
    """
    text = "LOWER(merchant || ' ' || COALESCE(bank_description, ''))"

    def find(account, sign, patterns):
        if not patterns:
            return []
        return conn.execute(
            f"SELECT id, date, cents, kind, subcategory_id FROM transactions WHERE account_id = ? AND cents {sign} 0 "
            f"AND possible_duplicate_of IS NULL AND ({' OR '.join(f'{text} LIKE ?' for _ in patterns)}) ORDER BY date",
            [db.account_id(conn, account)] + [f"%{p}%" for p in patterns]).fetchall()

    pays, credits, cards_for = {}, [], {}               # cards_for: payment id -> the cards its wording fits
    for card in config.CARDS:
        for p in find(config.ACCOUNT_CHECKING, "<", card.in_checking):
            pays[p["id"]] = p
            cards_for.setdefault(p["id"], set()).add(card.name)
        credits += [(card.name, c) for c in find(card.name, ">", card.on_card)]
    pays = sorted(pays.values(), key=lambda p: (p["date"], p["id"]))

    unpaired_sub = store.subcategory_id(conn, *config.CARD_UNPAIRED_PAYMENT)
    if unpaired_sub is None and pays:
        unpaired_sub = store.add_subcategory(conn, *config.CARD_UNPAIRED_PAYMENT, "envelope", username,
                                             recurring=True)
    taken, pairs, unpaired = set(), 0, 0

    def settle(row, kind, sub=None):
        if row["kind"] != kind or row["subcategory_id"] != sub:
            store.categorize(conn, row["id"], username, subcategory_id=sub, kind=kind)

    for p in pays:
        pd = date.fromisoformat(p["date"])
        best = None
        for name, c in credits:
            if c["id"] in taken or c["cents"] != -p["cents"] or name not in cards_for[p["id"]]:
                continue
            gap = (date.fromisoformat(c["date"]) - pd).days
            if -config.CARD_PAYMENT_EARLY_DAYS <= gap <= config.CARD_PAYMENT_LATE_DAYS:
                if best is None or abs(gap) < best[0]:
                    best = (abs(gap), c)
        if best:
            taken.add(best[1]["id"])
            settle(p, config.KIND_TRANSFER)
            settle(best[1], config.KIND_TRANSFER)
            pairs += 1
        else:
            settle(p, config.KIND_SPEND, unpaired_sub)
            unpaired += 1
    for _name, c in credits:
        if c["id"] not in taken:
            settle(c, config.KIND_TRANSFER)
    return {"paired": pairs, "unpaired_checking": unpaired, "unpaired_card": len(credits) - len(taken)}


def _run(conn, items, account, username, kind, filename=None, sha=None):
    acct_id = db.account_id(conn, account)
    result = Result(account=account)
    if sha and conn.execute("SELECT 1 FROM imports WHERE file_sha256 = ?", (sha,)).fetchone():
        result.already_imported = True      # still run: every line will just come out a duplicate
    result.import_id = conn.execute(
        "INSERT INTO imports (at, username, kind, file_name, file_sha256, account_id) VALUES (?, ?, ?, ?, ?, ?)",
        (db.now(), username, kind, filename, sha, acct_id)).lastrowid
    if not items:
        return result

    # Only rows near the incoming dates can match.
    pad = timedelta(days=config.PENDING_STALE_DAYS + config.PENDING_MATCH_WINDOW_DAYS)
    stored = store.existing_rows(conn, acct_id, min(i.date for i in items) - pad, max(i.date for i in items) + pad)
    rules = MerchantMap.load(conn)
    history = History(conn.execute(
        "SELECT t.date, t.merchant, t.bank_description, t.subcategory_id, s.kind = 'income' "
        "FROM transactions t JOIN subcategories s ON s.id = t.subcategory_id "
        "WHERE t.kind = 'spend' AND t.possible_duplicate_of IS NULL "
        "AND t.parent_id IS NULL").fetchall())      # pieces of a split say nothing about the next charge
    claimed = set()

    for inc in items:
        m = classify(inc, stored, claimed)
        if m.kind == "duplicate":
            result.duplicates += 1
            # Claimed, so a second identical line in this file or paste (two
            # $9.99 charges on one day) can't be "the same" stored row again.
            claimed.add(m.existing.id)
            # Same bank id, different amount: the bank is right.
            if inc.fitid and m.existing.fitid == inc.fitid and m.existing.cents != inc.cents:
                store.correct_amount(conn, m.existing.id, inc.cents, username, "bank file")
                result.corrected.append((m.existing.id, m.existing.merchant, m.existing.cents, inc.cents))
            continue
        if m.kind == "pending-update":
            store.update_pending(conn, m.existing.id, inc.cents, username, m.reason)
            claimed.add(m.existing.id)
            result.upgraded.append((m.existing.id, m.existing.merchant, m.existing.cents, inc.cents, m.reason))
            continue
        if m.kind == "upgrade":
            store.upgrade_from_bank(conn, m.existing.id, inc, username, result.import_id)
            claimed.add(m.existing.id)
            result.upgraded.append((m.existing.id, m.existing.merchant, m.existing.cents, inc.cents, m.reason))
            continue

        fields = _categorize(inc, rules, history)
        how = fields.pop("how")
        new_id = store.add_transaction(
            conn, account_id=acct_id, on=inc.date, cents=inc.cents, username=username,
            status=config.STATUS_PENDING if inc.status == config.STATUS_PENDING else config.STATUS_POSTED,
            source=inc.source, fitid=inc.fitid, import_id=result.import_id,
            possible_duplicate_of=m.existing.id if m.kind == "uncertain" else None,
            **fields)
        if m.kind == "uncertain":
            claimed.add(m.existing.id)
            result.uncertain.append((new_id, m.existing.id, m.reason))
        result.added.append((new_id, inc.date, fields["merchant"], inc.cents, how))
        if how == "uncategorized":
            result.uncategorized += 1
        elif fields["kind"] == config.KIND_TRANSFER:
            result.transfers += 1
        elif fields["kind"] == config.KIND_IGNORE:
            result.ignored += 1
    return result


def _categorize(inc, rules, history):
    """
    Fields for a new transaction (merchant name, kind, subcategory, raw bank
    text), plus 'how' it was categorized (rule / history / uncategorized) for
    the report; _run takes 'how' out before storing the rest.
    """
    raw = inc.description if inc.memo in ("", inc.description) else f"{inc.description} {inc.memo}"
    rule = rules.match(inc.description, inc.cents, inc.date)
    if rule:
        merchant = rule.display or inc.description.strip()
        kind = {config.RULE_CATEGORIZE: config.KIND_SPEND, config.RULE_TRANSFER: config.KIND_TRANSFER,
                config.RULE_IGNORE: config.KIND_IGNORE}[rule.action]
        return dict(merchant=merchant, kind=kind, subcategory_id=rule.subcategory_id,
                    bank_description=raw if raw != merchant else None, how="rule")
    hist = history.latest(inc.description, income=inc.is_credit)
    if hist:
        # Reuse last time's friendly name only if it was a friendly name (it
        # had separate bank text), never a different raw bank string.
        merchant = hist[1] if hist[2] else inc.description.strip()
        return dict(merchant=merchant, kind=config.KIND_SPEND, subcategory_id=hist[3],
                    bank_description=raw if raw != merchant else None, how="history")
    merchant = inc.description.strip()
    return dict(merchant=merchant, kind=config.KIND_SPEND, subcategory_id=None,
                bank_description=raw if raw != merchant else None, how="uncategorized")
