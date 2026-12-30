#!/usr/bin/env python3
"""
MCP server for Balance: lets an AI assistant that speaks MCP (Claude Code,
Codex, Cursor and others) read the budget and make the same changes the pages
can. Entirely optional; Balance doesn't need it.

How it works
------------
The assistant starts this script on your computer and talks to it over
stdin/stdout. Each tool is one request to Balance's JSON API (app/api.py), so
changes go through the same rules as the pages and land in the audit log under
the token's owner. Balance has to be running.

What the assistant reads (transactions, balances) goes to whichever AI company
runs it, as with anything else you show it. Skip this if you'd rather it didn't.

Bank imports default to a dry run, so a real import is always a second,
deliberate call. There are no delete tools apart from answering Review ("delete
this pending charge that never posted").

Set up once (needs Python 3.10 or newer), from the repo folder:
  python3 -m venv mcp/.venv
  mcp/.venv/bin/pip install -r mcp/requirements.txt
  # A token, made by Balance and saved where only you can read it:
  mkdir -p ~/.config/balance-budget
  (umask 077; .venv/bin/python app/manage.py api-token my-assistant --user YOUR-NAME > ~/.config/balance-budget/api-token)
  # Then tell your assistant about it. In Claude Code:
  claude mcp add --scope user balance -- "$PWD/mcp/.venv/bin/python" "$PWD/mcp/server.py"

BALANCE_URL overrides the address (default http://localhost:8150), and
BALANCE_TOKEN_FILE where the token is.
"""

import json
import os
import pathlib
import urllib.error
import urllib.parse
import urllib.request

from mcp.server import MCPServer

BASE = os.environ.get("BALANCE_URL", "http://localhost:8150").rstrip("/")
TOKEN_FILE = pathlib.Path(os.environ.get("BALANCE_TOKEN_FILE", "~/.config/balance-budget/api-token")).expanduser()
MAX_FILE = 20 * 1024 * 1024

mcp = MCPServer("balance")


class AppError(Exception):
    """Something to tell the person, in plain English."""


def _token():
    """Read on every call, so a replaced token works right away. Never printed."""
    try:
        token = TOKEN_FILE.read_text().strip()
    except OSError:
        token = ""
    if not token:
        raise AppError(f"No Balance API token in {TOKEN_FILE}. The top of mcp/server.py has the command that makes one.")
    return token


def _call(method, path, body=None, params=None):
    """One request to Balance. Returns parsed JSON; raises AppError with Balance's own message on failure."""
    if params:
        path += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + _token()})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            detail = "; ".join(json.loads(exc.read().decode())["errors"])
        except (ValueError, KeyError, TypeError):
            detail = f"HTTP {exc.code}"
        raise AppError(f"Balance said: {detail}") from None
    except urllib.error.URLError as exc:
        raise AppError(f"Can't reach Balance at {BASE} ({exc.reason}). Is it running? (python3 start.py mine)") from None


def _result(fn, *args, **kwargs):
    try:
        out = fn(*args, **kwargs)
    except AppError as exc:
        return f"Error: {exc}"
    return out if isinstance(out, str) else json.dumps(out, indent=1)


def _read_file(path):
    p = pathlib.Path(path).expanduser()
    if not p.is_file():
        raise AppError(f"No file at {p}.")
    if p.stat().st_size > MAX_FILE:
        raise AppError(f"{p.name} is over 20 MB; that's not a bank download.")
    return p.name, p.read_text(encoding="utf-8", errors="replace")


# ── reading ──────────────────────────────────────────────────────────────────

@mcp.tool()
def balance_overview(date: str = "") -> str:
    """Start here. The pay period containing `date` (YYYY-MM-DD; default today):
    Amount Left, checking at the start, income, spent, each section's spending against
    its plan, envelopes (recurring ones flagged) and income lines with their state, plus what's waiting
    in Review. Amounts are cents with a readable 'text'."""
    def run():
        s = _call("GET", "/api/summary", params={"date": date})
        r = _call("GET", "/api/review")
        s["review_waiting"] = r["counts"]
        return s
    return _result(run)


@mcp.tool()
def get_period(period: int) -> str:
    """One pay period by its index (0 starts on first_payday in family.toml; earlier
    ones are negative; balance_overview says which one is current). Same shape as balance_overview."""
    return _result(_call, "GET", "/api/summary", params={"period": period})


@mcp.tool()
def list_periods(from_period: int, to_period: int) -> str:
    """Amount Left, income, spent and checking-at-start for a range of pay periods (at most 80)."""
    return _result(_call, "GET", "/api/periods", params={"from": from_period, "to": to_period})


@mcp.tool()
def list_transactions(period: int | None = None, query: str = "", category: str = "", date_from: str = "",
                      date_to: str = "", limit: int = 200) -> str:
    """Transactions, newest first. Filters (all optional): period index; query (text in the
    merchant, bank text or note); category (a category_id, 'uncategorized', 'transfer' or
    'ignore'); date_from / date_to (YYYY-MM-DD). Amounts: negative = money out."""
    return _result(_call, "GET", "/api/transactions",
                   params={"period": period, "q": query, "category": category, "from": date_from,
                           "to": date_to, "limit": limit})


@mcp.tool()
def review_queue() -> str:
    """What needs a person: uncategorized transactions grouped by merchant, possible
    duplicates (not counted until answered), and pending charges that never posted."""
    return _result(_call, "GET", "/api/review")


@mcp.tool()
def list_categories() -> str:
    """Every budget line with its category_id, section, kind (envelope / income), whether
    it's recurring (comes on its own schedule), due day and Quick Add group. Use the
    category_id in the changing tools."""
    return _result(_call, "GET", "/api/categories")


@mcp.tool()
def list_rules(query: str = "") -> str:
    """The Merchant Map (bank text -> category), optionally filtered by text in the rule,
    its display name or its category."""
    return _result(_call, "GET", "/api/rules", params={"q": query})


@mcp.tool()
def recurring() -> str:
    """Every recurring envelope (mortgage, utilities, subscriptions): the day it usually
    posts, last paid (date and amount) and this period's state ('planned' = not posted yet)."""
    return _result(_call, "GET", "/api/recurring")


@mcp.tool()
def trends(view: str = "sections", months: int = 12, periods: int = 12, section: str = "") -> str:
    """The long view. view: 'sections' (monthly spending per section, or per line with
    section='FOOD' etc.; months 12 or 24), 'plans' (lines over plan in the last 12
    ended pay periods, or 26 for the longer view, plus unplanned spending), 'yoy' (this year to date vs the same span
    last year, per section), 'flow' (income vs spending per month, top merchants)."""
    return _result(_call, "GET", "/api/trends",
                   params={"view": view, "months": months, "periods": periods, "section": section})


# ── changing ─────────────────────────────────────────────────────────────────

@mcp.tool()
def import_bank_file(path: str, account: str = "", dry_run: bool = True) -> str:
    """Bring in a bank download from a file on this computer (QFX/OFX/QBO, or CSV with
    account='Checking' or the card's name from family.toml). QFX files say whether they're checking
    or a card; if the household has several cards, pass the card's name too.
    dry_run defaults to TRUE: it reports what would happen and saves nothing. Show the
    person the dry run, then call again with dry_run=false to save. Re-importing the
    same file is harmless (everything comes out as already here)."""
    def run():
        name, text = _read_file(path)
        return _call("POST", "/api/import/bank", {"filename": name, "text": text, "account": account or None,
                                                  "dry_run": dry_run})
    return _result(run)


@mcp.tool()
def import_pending(text: str = "", path: str = "", dry_run: bool = True) -> str:
    """Bring in the pending list copied off the bank's website (checking only): pass the
    pasted text, or a path to a text file holding it. dry_run defaults to TRUE; call again
    with dry_run=false to save. If the layout isn't recognized, the person teaches it once
    on the Upload page; after that it works here too."""
    def run():
        body_text = text or (_read_file(path)[1] if path else "")
        return _call("POST", "/api/import/pending", {"text": body_text, "dry_run": dry_run})
    return _result(run)


@mcp.tool()
def add_transaction(amount: str, category_id: int, merchant: str, date: str = "", account: str = "Checking",
                    note: str = "", money_in: bool = False) -> str:
    """Quick Add: one purchase the bank hasn't sent yet ("$40 at the diner yesterday").
    amount like '40.00'; category_id from list_categories; date YYYY-MM-DD (default
    today); account 'Checking' or the card's name. When the bank sends the same charge it
    confirms this entry instead of adding a second one."""
    return _result(_call, "POST", "/api/transactions",
                   {"amount": amount, "category_id": category_id, "merchant": merchant, "date": date or None,
                    "account": account, "note": note, "money_in": money_in})


@mcp.tool()
def update_transaction(transaction_id: int, category_id: int | None = None, kind: str = "", merchant: str = "",
                       note: str | None = None, date: str = "", remember: bool = False, pattern: str = "") -> str:
    """Change one transaction: category_id (or kind='transfer' / 'ignore'), a friendlier
    merchant name, a note, or its date. remember=true also saves a Merchant Map rule
    (pattern defaults to the merchant's first words) and applies it to everything still
    uncategorized. Use 'ignore' only for things that aren't spending (test charges);
    charges nobody remembers go to the ADULTS/Unknown line so they still count."""
    payload = {}
    if category_id is not None:
        payload["category_id"] = category_id
    if kind:
        payload["kind"] = kind
    if merchant:
        payload["merchant"] = merchant
    if note is not None:
        payload["note"] = note
    if date:
        payload["date"] = date
    if remember:
        payload["remember"] = True
        if pattern:
            payload["pattern"] = pattern
    return _result(_call, "POST", f"/api/transactions/{transaction_id}", payload)


@mcp.tool()
def set_plan(period: int, category_id: int, amount: str | None) -> str:
    """Set one budget line's plan for one pay period (amount like '250.00'; None removes the
    plan; '0' means 'decided: nothing'). Confirm with the person before changing plans."""
    return _result(_call, "POST", "/api/plans", {"period": period, "category_id": category_id, "amount": amount})


@mcp.tool()
def list_funds() -> str:
    """Funds now: what each holds (at start + added + moved in - moved out - spent), this
    period's moves (with ids for undo), the rollover rules (which envelopes' leftovers go to
    which funds when a period ends), and the on-pace trackers. Funds are NOT part of Amount Left."""
    return _result(_call, "GET", "/api/funds")


@mcp.tool()
def move_fund_money(from_category_id: int | None, to_category_id: int | None, amount: str = "",
                    note: str = "") -> str:
    """Move money in the current pay period: fund to fund, fund back to Amount Left
    (to_category_id=None: Amount Left goes up), or Amount Left into a fund
    (from_category_id=None). amount like '25.00'; leave it empty to empty the fund.
    Ask the person first, with the amount and both sides, as with plans."""
    return _result(_call, "POST", "/api/funds/move", {"from_category_id": from_category_id,
                                                       "to_category_id": to_category_id,
                                                       "amount": amount or None, "note": note or None})


@mcp.tool()
def undo_fund_move(move_id: int) -> str:
    """Take back one move from this period (ids from list_funds)."""
    return _result(_call, "POST", f"/api/funds/move/{move_id}/undo", {})


@mcp.tool()
def set_rollover(category_id: int, targets: list[dict]) -> str:
    """When a period ends, envelope `category_id`'s unspent plan goes to funds instead of back
    into Amount Left. targets: [{"category_id": fund id, "percent": 50}, ...] adding up to 100;
    [] stops it. Replaces that envelope's rule; applies from the current period on.
    Ask the person first."""
    return _result(_call, "POST", "/api/funds/rollover", {"category_id": category_id, "targets": targets})


@mcp.tool()
def add_rule(pattern: str, category_id: int | None = None, kind: str = "", display: str = "") -> str:
    """Add a Merchant Map rule: bank text containing `pattern` goes to category_id (or
    kind='transfer' / 'ignore'). Conditions work: 'apple.com | $14.95 | day 1'. display is
    the friendly name to show. It's applied right away to anything still uncategorized."""
    return _result(_call, "POST", "/api/rules",
                   {"pattern": pattern, "category_id": category_id, "kind": kind or None, "display": display})


@mcp.tool()
def resolve_duplicate(transaction_id: int, same: bool) -> str:
    """Answer a 'same purchase?' question from review_queue: same=true merges the new row
    into the existing one; false keeps both (and the new one starts counting)."""
    return _result(_call, "POST", f"/api/review/duplicate/{transaction_id}", {"same": same})


@mcp.tool()
def resolve_stale_pending(transaction_id: int, delete: bool) -> str:
    """Answer a 'pending, never posted' item from review_queue: delete=true removes it
    (only pending/typed rows can be deleted); false keeps waiting another 10 days."""
    return _result(_call, "POST", f"/api/review/pending/{transaction_id}", {"delete": delete})


@mcp.tool()
def split_transaction(transaction_id: int, parts: list[dict]) -> str:
    """Split one charge between budget lines. parts = [{"category_id": 81, "amount": "40.00"},
    {"category_id": 39, "amount": "20.00"}], adding up exactly to the charge (with tax
    shared out). The original stays but stops counting; the pieces count instead. Splitting
    again replaces an earlier split. Use undo_split to put it back as one purchase."""
    return _result(_call, "POST", f"/api/transactions/{transaction_id}/split", {"parts": parts})


@mcp.tool()
def spread_payments(transaction_id: int, payments: list[dict], category_id: int | None = None) -> str:
    """Count a big card charge as the payments it will be paid off in, not as a lump sum
    (a payment plan on a big repair, say). payments = [{"date": "2027-03-05",
    "amount": "100.00"}, ...], each dated when it comes out. They go in the charge's budget
    line (or category_id) and the bank confirms each one as it posts. The total may exceed
    the charge (plan fees). The original charge stops counting. Undo with undo_split
    (only while no payment has posted)."""
    payload = {"payments": payments}
    if category_id is not None:
        payload["category_id"] = category_id
    return _result(_call, "POST", f"/api/transactions/{transaction_id}/spread", payload)


@mcp.tool()
def undo_split(transaction_id: int, category_id: int | None = None) -> str:
    """Undo split_transaction or spread_payments: the charge counts again as one purchase,
    in category_id or (default) the line of its biggest piece. Refused once a spread
    payment has posted at the bank."""
    payload = {} if category_id is None else {"category_id": category_id}
    return _result(_call, "POST", f"/api/transactions/{transaction_id}/unsplit", payload)


if __name__ == "__main__":
    mcp.run()
