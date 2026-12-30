"""
pastelayout.py: read a pending list laid out differently from the one
pending.py knows, after somebody has shown Balance what each part is.

Every bank's website copies out differently. So a person labels ONE charge
(this part is the store, this is the amount...), and the same pattern is then
looked for all the way down the list. The labels are kept in the database
(settings, "pending_layout"); the pasted text never is.

Pieces
------
The paste is cut into pieces: one per line, or one per cell where a line was
copied out of a table (those have tabs between the cells). A line like
"Sep 4  CORNER MARKET  $29.23" with no tabs is cut at the date and the money.

A layout is a dict:
    kind    "row"    one charge per line: the parts are that line's columns
            "lines"  a charge runs over several pieces, one after another
    parts   [[role, shape], ...] in order. The role is what a person chose
            (ROLES); the shape is what that piece looked like (date, money,
            status, text or empty) and is how the next charge is recognized.
    signs   "plain"  purchases have no sign (money in shows a + or a -)
            "minus"  purchases have a minus sign or parentheses

Around the charges
------------------
  - A date on its own between charges ("Friday, September 4") is a heading:
    it dates the charges under it that have no date of their own.
  - "Pending" or "Posted transactions" on its own does the same for status.
  - Pieces that fit nowhere are reported, never guessed at.

guess() tries every plausible pattern and keeps the one that explains the most
of the paste, so usually the form only needs checking.
"""

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import clock
import config
from ledger import Incoming
from pending import parse_date_no_year

SETTING = "pending_layout"

# (key, what the form calls it). Order = the order in the dropdowns.
ROLES = [("store", "Store"), ("date", "Date"), ("amount", "Amount"),
         ("out", "Money out"), ("in", "Money in"), ("status", "Pending or posted"),
         ("balance", "Balance afterward"), ("skip", "Something else")]
_ROLE_KEYS = {k for k, _ in ROLES}
_MONEY_ROLES = {"amount", "out", "in"}
SIGNS = ("plain", "minus")
MAX_PARTS = 12                    # more pieces than this for one charge means the labels are off
SHOWN = 14                        # how many pieces the form lists

_MINUS = str.maketrans({"\u2212": "-", "\u2013": "-", "\u2014": "-", "\u00a0": " ", "\u200b": None, "\ufeff": None})
# Money needs a $ or two decimals, so "CHECK 1234" or a store number isn't taken for an amount.
_MONEY = r"[+\-]?\s?\(?\s?[+\-]?\s?(?:\$\s?[+\-]?\s?(?:\d[\d,]*)?(?:\.\d{1,2})?|\d[\d,]*\.\d{2})\s?\)?(?!\d)"
_MONEY_RE = re.compile(rf"^{_MONEY}$")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATE = (rf"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?"
         rf"(?:{_MONTH}\s+\d{{1,2}}(?:,?\s+\d{{4}})?|\d{{1,2}}\s+{_MONTH}(?:,?\s+\d{{4}})?"
         r"|\d{1,2}/\d{1,2}(?:/\d{4}|/\d{2})?|\d{4}-\d{2}-\d{2}|today|yesterday)")
_DATE_RE = re.compile(rf"^{_DATE}$", re.I)
_STATUS = {"pending": config.STATUS_PENDING, "processing": config.STATUS_PENDING,
           "authorized": config.STATUS_PENDING, "posted": config.STATUS_POSTED,
           "cleared": config.STATUS_POSTED, "completed": config.STATUS_POSTED, "complete": config.STATUS_POSTED}
_STATUS_RE = re.compile(rf"^({'|'.join(_STATUS)})(?:\s+(?:transactions?|charges?|activity|purchases?))?(?:\s*\(\d+\))?:?$",
                        re.I)


class LayoutError(ValueError):
    """The labels can't be used as given; the message says what to fix."""


@dataclass
class Piece:
    text: str
    shape: str                    # date, money, status, text or empty
    line: int                     # which line of the paste it came from


@dataclass
class Reading:
    """The paste as one layout reads it."""
    items: list                   # Incoming, oldest first
    balance_cents: object         # the bank's balance now, or None when the list doesn't say
    left_over: list               # text of the pieces that fit nowhere
    money_missed: int             # how many of those look like an amount
    first: int = 0                # where the most complete charge starts and ends: the form's example,
    last: int = -1                # so a part that only some charges have (a balance) is there to label
    used: int = 0                 # how many pieces were understood

    @property
    def good(self):
        """Read enough to trust: charges found, and most of the amounts are in them."""
        return bool(self.items) and self.money_missed <= len(self.items) // 2


# ── cutting the paste up ─────────────────────────────────────────────────────

def shape_of(text):
    if not text:
        return "empty"
    if _MONEY_RE.match(text) and any(ch.isdigit() for ch in text):
        return "money"
    if _DATE_RE.match(text):
        return "date"
    return "status" if _STATUS_RE.match(text) else "text"


def _cells(line):
    """One line's pieces: its table cells, or else the text with any date and money taken off its ends."""
    if "\t" in line:
        return [c.strip() for c in line.split("\t")]
    text, front, back = line.strip(), [], []
    if not text or shape_of(text) != "text":
        return [text]
    m = re.match(rf"({_DATE})(?=[\s|\u00b7\u2022])[\s|\u00b7\u2022]+(?=\S)", text, re.I)
    if m:
        front.append(m.group(1))
        text = text[m.end():]
    while len(back) < 3:                                    # amount and balance, perhaps a date or status between
        m = (re.search(rf"(?<=[\s|\u00b7\u2022])({_MONEY})$", text)
             or re.search(rf"(?<=[\s|\u00b7\u2022])({_DATE})$", text, re.I)
             or re.search(rf"[|\u00b7\u2022]\s*({'|'.join(_STATUS)})$", text, re.I))
        if not m or not text[:m.start()].strip(" |\u00b7\u2022"):
            break
        back.insert(0, m.group(1).strip())
        text = text[:m.start()].rstrip(" |\u00b7\u2022")
    return front + [text] + back


def pieces(text):
    out = []
    for n, line in enumerate(text.translate(_MINUS).splitlines()):
        if not line.strip():
            continue
        cells = _cells(line)
        if sum(bool(c) for c in cells) <= 1:                # a lone word padded with tabs is a plain line
            cells = [c for c in cells if c]
        out += [Piece(re.sub(r"\s+", " ", c), shape_of(c), n) for c in cells]
    return out


# ── reading one value ────────────────────────────────────────────────────────

def read_money(text):
    """(cents without a sign, '+', '-' or ''). Parentheses mean minus."""
    sign = "-" if "-" in text or "(" in text else "+" if "+" in text else ""
    digits = re.sub(r"[^\d.]", "", text)
    dollars, _, cents = digits.partition(".")
    return int(dollars or 0) * 100 + int((cents + "00")[:2]), sign


def read_date(text, today):
    t = text.strip().lower()
    if t in ("today", "yesterday"):
        return today - timedelta(days=t == "yesterday")
    t = re.sub(r"^(mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+", "", t)
    if re.match(r"\d{4}-", t):
        return date.fromisoformat(t)
    if "/" in t:
        month, day, *year = (int(x) for x in t.split("/"))
        if year:
            return date(year[0] + (2000 if year[0] < 100 else 0), month, day)
        return parse_date_no_year(f"{date(2000, month, 1):%b} {day}", today)
    # Words: put the month first and spell it the short way, for pending.py's reader.
    m = re.match(r"(?:(\d{1,2})\s+)?([a-z]{3})[a-z]*\.?\s*(\d{1,2}(?!\d))?,?\s*(\d{4})?$", t)
    if not m or not (m.group(1) or m.group(3)):
        raise ValueError(f"bad date {text!r}")
    short = f"{m.group(2).title()} {m.group(1) or m.group(3)}"
    if m.group(4):
        return datetime.strptime(f"{short} {m.group(4)}", "%b %d %Y").date()
    return parse_date_no_year(short, today)


# ── reading the whole list ───────────────────────────────────────────────────

def _fits(role, shape, piece):
    """Can this piece be that part of a charge?"""
    if role == "store":
        return piece.shape in ("text", "status") if shape == "status" else piece.shape == "text"
    if role in ("out", "in"):
        return piece.shape in ("money", "empty")
    if role == "skip":
        return piece.shape == shape
    return piece.shape == {"date": "date", "amount": "money", "balance": "money", "status": "status"}[role]


# Parts a bank leaves out of some charges (no balance until it posts, no status once it has).
_OPTIONAL = {"balance", "status", "skip"}


def _match_lines(ps, i, parts, start=True):
    """[(role, piece)] and where it ended, when the charge pattern starts at piece i; else None. Longest fit first."""
    if not parts:
        return [], i
    (role, shape), rest = parts[0], parts[1:]
    if i < len(ps) and _fits(role, shape, ps[i]):
        tail = _match_lines(ps, i + 1, rest, False)
        if tail:
            return [(role, ps[i])] + tail[0], tail[1]
    # A date above the store may cover several charges, even if it had just one the day this was taught.
    if role in _OPTIONAL or (start and role == "date"):
        return _match_lines(ps, i, rest, False)
    return None


def _match_row(row, parts):
    """The same for one table row, by column. Cells missing off the end count as empty."""
    if len(row) > len(parts) + 2:
        return None
    got = []
    for n, (role, shape) in enumerate(parts):
        piece = row[n] if n < len(row) else Piece("", "empty", row[0].line)
        if piece.shape == "empty":
            if role in ("store", "amount"):
                return None
        elif role != "skip" and not _fits(role, shape, piece):
            return None
        got.append((role, piece))
    if not any(role in _MONEY_ROLES and p.shape == "money" for role, p in got):
        return None
    return got


def read(ps, layout, today=None):
    """Read the pieces with a layout. Never raises for odd text: what doesn't fit is in left_over."""
    today = today or clock.today()
    parts = [tuple(p) for p in layout["parts"]]
    has_date = any(role == "date" for role, _ in parts)
    on_line = Counter(p.line for p in ps if p.shape != "empty")
    out = Reading([], None, [], 0)
    heading_date, heading_status, rows, i, fullest = None, None, [], 0, 0

    while i < len(ps):
        if layout["kind"] == "row":
            j = i
            while j < len(ps) and ps[j].line == ps[i].line:
                j += 1
            got, end = _match_row(ps[i:j], parts), j
        else:
            found = _match_lines(ps, i, parts)
            got, end = found if found else (None, i + 1)
        item = None
        if got:
            item = _item(got, layout["signs"], heading_date, heading_status, today)
        if item:
            filled = sum(p.shape != "empty" for _role, p in got)
            if filled > fullest:
                fullest, out.first, out.last = filled, i, end - 1
            rows.append(item)
            out.used += end - i
            if has_date:
                heading_date = item.date                    # often a day's date is printed only once
        else:
            # Not a charge. A lone date or status is a heading; anything else is reported.
            rest = [p for p in ps[i:end] if p.shape != "empty"]
            for p in rest:
                # A heading has its line to itself; a date beside other text is part of something.
                alone = on_line[p.line] == 1
                if alone and p.shape == "date":
                    try:
                        heading_date = read_date(p.text, today)
                        out.used += 1
                        continue
                    except ValueError:
                        pass
                if alone and p.shape == "status":
                    heading_status = _status(p.text)
                    out.used += 1
                    continue
                out.left_over.append(p.text)
                out.money_missed += p.shape == "money"
        i = end

    newest_first = _newest_first(rows)
    if not newest_first:
        rows.reverse()
    # Where the running balance moved by exactly the amount, it settles
    # whether that was money in or out, whatever sign the bank printed.
    for a, b in zip(rows, rows[1:]):
        delta = _delta(a, b)
        if delta is not None and abs(delta) == abs(a.cents):
            a.cents = delta
    # The balance beside the newest charge is the balance now. If that one has
    # none (some banks wait until it posts), an older one would be out of date.
    out.balance_cents = rows[0].balance_after_cents if rows else None
    out.items = rows[::-1]
    return out


def _status(text):
    return _STATUS[_STATUS_RE.match(text).group(1).lower()]


def _item(got, signs, heading_date, heading_status, today):
    """One charge from its labeled pieces, or None when a part doesn't hold up."""
    by = {}
    for role, p in got:
        if role != "skip" and p.shape != "empty":
            by.setdefault(role, p)
    if "store" not in by:
        return None
    try:
        on = read_date(by["date"].text, today) if "date" in by else heading_date
    except ValueError:
        return None
    if on is None:
        return None
    if "amount" in by:
        cents, sign = read_money(by["amount"].text)
        spent = sign == "-" if signs == "minus" else sign == ""
        cents = -cents if spent else cents
    elif "out" in by and read_money(by["out"].text)[0]:
        cents = -read_money(by["out"].text)[0]
    elif "in" in by:
        cents = read_money(by["in"].text)[0]
    else:
        return None
    balance = None
    if "balance" in by:
        n, sign = read_money(by["balance"].text)
        balance = -n if sign == "-" else n
    status = _status(by["status"].text) if "status" in by else heading_status or config.STATUS_PENDING
    return Incoming(date=on, description=by["store"].text, cents=cents, source=config.SOURCE_PENDING,
                    status=status, balance_after_cents=balance)


def _delta(newer, older):
    if newer.balance_after_cents is None or older.balance_after_cents is None:
        return None
    return newer.balance_after_cents - older.balance_after_cents


def _newest_first(rows):
    """Which way the list runs: by its dates, or if they're all one day, by which way the balances add up."""
    if rows and rows[0].date != rows[-1].date:
        return rows[0].date > rows[-1].date
    down = sum(_delta(a, b) is not None and abs(_delta(a, b)) == abs(a.cents) for a, b in zip(rows, rows[1:]))
    up = sum(_delta(b, a) is not None and abs(_delta(b, a)) == abs(b.cents) for a, b in zip(rows, rows[1:]))
    return down >= up


# ── working a layout out ─────────────────────────────────────────────────────

def _guess_roles(shapes):
    """Likely roles for one charge's shapes, or None when it can't be a charge."""
    roles, money = [], [n for n, s in enumerate(shapes) if s == "money"]
    if "text" not in shapes or not money or len(money) > 3:
        return None
    seen = set()
    for n, s in enumerate(shapes):
        role = {"text": "store", "date": "date", "status": "status", "empty": "skip"}.get(s)
        if s == "money":
            role = "amount" if n == money[0] else "balance"
        roles.append("skip" if role in seen else role)
        seen.add(role)
    return [[r, s] for r, s in zip(roles, shapes)]


def _guess_signs(ps, parts, kind, today):
    """Do most of this layout's amounts carry a minus? Then that's how the bank shows purchases."""
    plain = read(ps, {"kind": kind, "parts": parts, "signs": "plain"}, today)
    minus = read(ps, {"kind": kind, "parts": parts, "signs": "minus"}, today)
    spent = lambda r: sum(i.cents < 0 for i in r.items)
    return ("minus", minus) if spent(minus) > spent(plain) else ("plain", plain)


def guess(ps, today=None):
    """The layout that explains the most of the paste, or None when nothing repeats like a list of charges."""
    today = today or clock.today()
    tried, best = set(), None
    lines = {}
    for p in ps:
        lines.setdefault(p.line, []).append(p)
    options = []
    # One charge per line: the commonest sets of columns.
    for shapes, _n in Counter(tuple(p.shape for p in row) for row in lines.values() if len(row) > 1).most_common(6):
        options.append(("row", shapes))
    for row in lines.values():                              # and tables with separate in and out columns
        if len(row) > 3 and sum(p.shape == "empty" for p in row) == 1:
            options.append(("row", tuple(p.shape for p in row)))
    # Several pieces per charge: every run of 2 to 8 near the top.
    for start in range(min(len(ps), 30)):
        for size in range(2, 9):
            if start + size <= len(ps):
                options.append(("lines", tuple(p.shape for p in ps[start:start + size])))
    for kind, shapes in options:
        if (kind, shapes) in tried:
            continue
        tried.add((kind, shapes))
        for parts in _role_choices(kind, shapes, lines):
            # A loose end in front that belongs to no role is more likely the charge before's, or the page's.
            # And an extra amount or status inside means the pattern has swallowed two charges.
            if kind == "lines" and (parts[0][0] == "skip"
                                    or any(role == "skip" and shape in ("money", "status") for role, shape in parts)):
                continue
            signs, r = _guess_signs(ps, parts, kind, today)
            if not r.items:
                continue
            # Most pieces explained, less one for each part the pattern needs:
            # a part has to earn its place by turning up in several charges,
            # or two charges stuck together would look as good as two apart. The
            # date is free, so a date in every charge isn't mistaken for a heading.
            cost = sum(role != "date" for role, _shape in parts)
            score = (r.used - 2 * r.money_missed - cost, len(r.items), kind == "row")
            if best is None or score > best[0]:
                best = (score, {"kind": kind, "parts": parts, "signs": signs})
    return best[1] if best else None


def _role_choices(kind, shapes, lines):
    parts = _guess_roles(shapes)
    if parts:
        yield parts
    # A table with money-out and money-in columns: on each row one of two neighbors is empty.
    if kind == "row" and "text" in shapes:
        for n in range(len(shapes) - 1):
            if sorted(shapes[n:n + 2]) == ["empty", "money"]:
                rows = [r for r in lines.values() if len(r) > n + 1]
                if any(r[n].shape == "empty" and r[n + 1].shape == "money" for r in rows) and \
                        any(r[n].shape == "money" and r[n + 1].shape == "empty" for r in rows):
                    base = _guess_roles([s for k, s in enumerate(shapes) if k not in (n, n + 1)] + ["money"])
                    if not base:
                        continue
                    # The other money, if any, is the running balance.
                    base = [["balance" if r == "amount" else r, s] for r, s in base[:-1]]
                    yield base[:n] + [["out", "money"], ["in", "money"]] + base[n:]


# ── the form ─────────────────────────────────────────────────────────────────

def window(ps, layout, today=None):
    """
    What the form shows: [(piece, its number, role or '')], one charge
    with a few pieces either side, so somebody can move where it begins or ends.
    """
    first, last = 0, -1
    if layout:
        r = read(ps, layout, today)
        if r.items:
            first, last = r.first, r.last
    start = max(0, first - 3)
    roles = {}
    if last >= first and layout:
        if layout["kind"] == "row":
            roles = {first + n: role for n, (role, _s) in enumerate(layout["parts"])}
        else:
            got, _end = _match_lines(ps, first, [tuple(p) for p in layout["parts"]])
            roles = {first + n: role for n, (role, _p) in enumerate(got)}
    return [(ps[n], n, roles.get(n, "")) for n in range(start, min(len(ps), max(start + SHOWN, last + 4)))]


def from_labels(ps, labels, signs):
    """
    A layout from the form: labels is {piece number: role}. The first and last
    labeled pieces are where one charge begins and ends.
    """
    labels = {n: r for n, r in labels.items() if r}
    if signs not in SIGNS or any(r not in _ROLE_KEYS or not 0 <= n < len(ps) for n, r in labels.items()):
        raise LayoutError("Something in that form didn't come through. Paste the list again.")
    roles = Counter(labels.values())
    if not roles["store"]:
        raise LayoutError("Choose which part is the store.")
    if not any(roles[r] for r in _MONEY_ROLES):
        raise LayoutError("Choose which part is the amount.")
    if roles["amount"] and (roles["out"] or roles["in"]):
        raise LayoutError("Use either Amount, or Money out and Money in, not both.")
    for key, name in ROLES:
        if key != "skip" and roles[key] > 1:
            raise LayoutError(f"{name} is chosen {roles[key]} times. Label just one charge, and choose Something else for extra parts.")
    first, last = min(labels), max(labels)
    if last - first + 1 > MAX_PARTS:
        raise LayoutError("Those labels are spread over more than one charge. Label just the parts of one.")
    for n, role in labels.items():
        want = {"date": "date", "status": "status", "amount": "money", "balance": "money"}.get(role)
        if want and ps[n].shape != want or role in ("out", "in") and ps[n].shape not in ("money", "empty"):
            raise LayoutError(f"\u201c{ps[n].text or 'An empty cell'}\u201d can't be read as {dict(ROLES)[role]}.")
        if role == "store" and ps[n].shape not in ("text", "status"):
            raise LayoutError(f"\u201c{ps[n].text or 'An empty cell'}\u201d doesn't look like a store.")
    line = [n for n, p in enumerate(ps) if p.line == ps[first].line]
    # All on one line that has several parts: a table, matched by column.
    if ps[first].line == ps[last].line and len(line) > 1:
        return {"kind": "row", "signs": signs, "parts": [[labels.get(n, "skip"), ps[n].shape] for n in line]}
    return {"kind": "lines", "signs": signs,
            "parts": [[labels.get(n, "skip"), ps[n].shape] for n in range(first, last + 1)]}


# ── keeping it ───────────────────────────────────────────────────────────────

def dumps(layout):
    return json.dumps(layout, sort_keys=True)


def loads(text):
    """A saved layout, or None if there isn't one (or it's from some other version and no longer makes sense)."""
    try:
        d = json.loads(text or "")
        ok = d["kind"] in ("row", "lines") and d["signs"] in SIGNS and 0 < len(d["parts"]) \
            and all(role in _ROLE_KEYS and isinstance(shape, str) for role, shape in d["parts"])
        return {k: d[k] for k in ("kind", "parts", "signs")} if ok else None
    except (ValueError, KeyError, TypeError):
        return None
