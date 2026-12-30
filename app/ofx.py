"""
ofx.py: read bank downloads (QFX / OFX / QBO, with CSV as a fallback).

QFX files look like loose XML ("SGML"): tags often have no closing tag, and
each transaction is a <STMTTRN> ... </STMTTRN> block like

    <STMTTRN>
    <TRNTYPE>DEBIT
    <DTPOSTED>20260904120000.000[-5:CDT]
    <TRNAMT>-31.47
    <FITID>TEST-0001
    <NAME>WM SUPERCENTER #100
    <MEMO>SPRINGFIELD IL
    </STMTTRN>

Only a few fields are needed, so a regex per tag is simpler and sturdier
than a real SGML parser. Everything else in the file is ignored, and in
particular the account number (<ACCTID>) is never read: Balance doesn't
store account numbers anywhere. Which account a file belongs to comes from
the kind of statement it is instead: a bank statement (<BANKMSGSRSV1>) is
checking, a credit card statement (<CREDITCARDMSGSRSV1>) is the credit card.

The file's closing balance (<LEDGERBAL>) is read too, to check later that
Balance agrees with the bank.
"""

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

import config
from ledger import Incoming
from money import parse_cents

_BLOCK = re.compile(r"<STMTTRN>(.*?)</STMTTRN>", re.S | re.I)
_LEDGER = re.compile(r"<LEDGERBAL>(.*?)(?:</LEDGERBAL>|<AVAILBAL>|$)", re.S | re.I)


@dataclass
class BankFile:
    items: list                                  # Incoming, in file order
    account_kind: Optional[str] = None           # 'checking', 'credit_card', or None (CSV: unknown)
    ledger_balance_cents: Optional[int] = None   # closing balance the bank reports
    ledger_balance_as_of: Optional[str] = None   # 'YYYY-MM-DD'
    start: Optional[str] = None                  # date range the file covers, when it says
    end: Optional[str] = None
    skipped: list = field(default_factory=list)  # blocks we couldn't read, for the report


def _tag(block, name):
    m = re.search(rf"<{name}>([^<\r\n]*)", block, re.I)
    return m.group(1).strip() if m else ""


def _ofx_date(raw):
    """'20260904120000.000[-5:CDT]' -> date(2026, 9, 4). The time and zone are ignored."""
    return datetime.strptime(raw[:8], "%Y%m%d").date()


def parse_ofx(text):
    upper = text.upper()
    if "<CREDITCARDMSGSRSV1>" in upper or "<CCACCTFROM>" in upper:
        kind = "credit_card"
    elif "<BANKMSGSRSV1>" in upper or "<BANKACCTFROM>" in upper:
        kind = "checking"
    else:
        kind = None
    out = BankFile(items=[], account_kind=kind)

    for block in _BLOCK.findall(text):
        raw_date = _tag(block, "DTPOSTED") or _tag(block, "DTUSER")
        try:
            d = _ofx_date(raw_date)
            cents = parse_cents(_tag(block, "TRNAMT"))
        except ValueError as e:
            out.skipped.append(f"{_tag(block, 'NAME') or '?'}: {e}")
            continue
        name, memo, fitid = _tag(block, "NAME"), _tag(block, "MEMO"), _tag(block, "FITID")
        out.items.append(Incoming(
            date=d,
            description=name or memo,      # some banks put the useful text in MEMO
            cents=cents, source=config.SOURCE_BANK, fitid=fitid or None, memo=memo,
            status=config.STATUS_POSTED,
        ))

    m = _LEDGER.search(text)
    if m:
        try:
            out.ledger_balance_cents = parse_cents(_tag(m.group(1), "BALAMT"))
            out.ledger_balance_as_of = _ofx_date(_tag(m.group(1), "DTASOF")).isoformat()
        except ValueError:
            pass
    for tag, attr in (("DTSTART", "start"), ("DTEND", "end")):
        raw = _tag(text, tag)
        if raw:
            try:
                setattr(out, attr, _ofx_date(raw).isoformat())
            except ValueError:
                pass
    return out


# ── CSV / TXT fallback ───────────────────────────────────────────────────────
# For a card or bank site that only offers CSV. Columns are found by their
# header names. There's no account kind in a CSV, so whoever uploads it says
# which account it is.

_DATE_KEYS = ("date", "posted", "transaction date")
_DESC_KEYS = ("description", "merchant", "payee", "name", "memo")
_AMT_KEYS = ("amount",)
_DEBIT_KEYS = ("debit", "withdrawal")
_CREDIT_KEYS = ("credit", "deposit")
_ID_KEYS = ("id", "reference", "fitid", "transaction id")


def _find(header, keys):
    for i, h in enumerate(header):
        hl = (h or "").strip().lower()
        if any(k == hl or k in hl for k in keys):
            return i
    return -1


def _parse_date_loose(s):
    s = (s or "").strip()
    for f in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%b %d, %Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            pass
    raise ValueError(f"unrecognized date {s!r}")


def parse_csv(text):
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    out = BankFile(items=[])
    if not rows:
        return out
    # The header is the first row with a date-ish and a description-ish column.
    header_idx = 0
    for i, r in enumerate(rows[:10]):
        if _find(r, _DATE_KEYS) >= 0 and _find(r, _DESC_KEYS) >= 0:
            header_idx = i
            break
    header = rows[header_idx]
    di, de = _find(header, _DATE_KEYS), _find(header, _DESC_KEYS)
    ai, dbi, cri, idi = (_find(header, _AMT_KEYS), _find(header, _DEBIT_KEYS),
                         _find(header, _CREDIT_KEYS), _find(header, _ID_KEYS))
    for r in rows[header_idx + 1:]:
        if len(r) <= max(di, de) or not r[di].strip():
            continue
        try:
            d = _parse_date_loose(r[di])
            if ai >= 0 and r[ai].strip():
                cents = parse_cents(r[ai])
            else:
                debit = parse_cents(r[dbi]) if dbi >= 0 and r[dbi].strip() else 0
                credit = parse_cents(r[cri]) if cri >= 0 and r[cri].strip() else 0
                cents = credit - abs(debit)
        except ValueError as e:
            out.skipped.append(f"{r[de] if len(r) > de else '?'}: {e}")
            continue
        out.items.append(Incoming(
            date=d, description=r[de].strip(), cents=cents, source=config.SOURCE_BANK,
            fitid=(r[idi].strip() or None) if 0 <= idi < len(r) else None,
        ))
    return out


def parse_bank_text(text, filename=""):
    """OFX-family when it looks like one (by extension or content), CSV otherwise."""
    if Path(filename).suffix.lower() in (".qfx", ".ofx", ".qbo") or "<STMTTRN>" in text.upper():
        return parse_ofx(text)
    return parse_csv(text)
