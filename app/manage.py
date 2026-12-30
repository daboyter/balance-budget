#!/usr/bin/env python3
"""
manage.py: the few things done from the command line instead of the web page.

Run these in the app folder (or, with Docker, after `docker compose exec balance`):

    python3 manage.py add-user sam "Sam"
    python3 manage.py set-password sam
    python3 manage.py unlock sam                     # after five wrong passwords
    python3 manage.py list-users
    python3 manage.py audit                          # last 30 audit rows

They work on the database BALANCE_DB names (config.py has the default).

Budget data (--dry-run shows the result and saves nothing):

    manage.py import-bank FILE.qfx [--account "Credit card"] [--dry-run]
    manage.py import-pending pending.txt [--dry-run]
    manage.py summary [2026-02-01]                   # the pay period containing that date
    manage.py set-start 2026-01-09 1200.00           # carry-forward starts there with that balance
    manage.py clear-plans "DEBT/Credit Card"         # remove every plan for one budget line
    manage.py retire "DEBT/Credit Card"              # keep its history, stop offering it
    manage.py add-adjustment 2026-01-09 "DEBT/Credit Card" 80.00 "why"
    manage.py make-fund "EVENTS + HOLIDAYS/Christmas" 2026-01-09 --opening 50.00
    manage.py uncategorized                          # what's waiting for a category, grouped by store
    manage.py apply-categories plan.json [--dry-run] # reviewed categories in bulk (bulk.py)

API tokens (for the MCP server; see mcp/server.py):

    manage.py api-token my-assistant --user sam       # prints a new token ONCE; store it, don't keep it
    manage.py api-tokens                              # list them (never shows the token)
    manage.py api-token-revoke 1                      # stop one working

add-user and set-password ask for the password twice and don't show it as
you type. It's never written to the screen, a file or your shell history,
which is why there's no "set password" page in the app.
"""

import clock
import argparse
import getpass
import secrets
import sys
from datetime import date
from pathlib import Path

import auth
import budget
import bulk
import db
import importer
import periods
import store
from money import fmt, parse_cents

MIN_LENGTH = 10


def _ask_password():
    while True:
        first = getpass.getpass("New password: ")
        if len(first) < MIN_LENGTH:
            print(f"Use at least {MIN_LENGTH} characters (a short phrase works well).")
            continue
        if getpass.getpass("Same password again: ") != first:
            print("Those didn't match. Try again.")
            continue
        return first


def add_user(conn, username, display_name, password=None):
    username = username.strip().lower()
    if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        sys.exit(f"{username} already exists. Use set-password to change the password.")
    conn.execute("INSERT INTO users (username, display_name, password_hash, created_at) "
                 "VALUES (?, ?, ?, ?)",
                 (username, display_name, auth.hash_password(password or _ask_password()), db.now()))
    db.audit(conn, username, "user-added", "manage.py")
    conn.commit()
    print(f"Added {username} ({display_name}).")


def set_password(conn, username):
    username = username.strip().lower()
    if not conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        sys.exit(f"No user named {username}. list-users shows who exists.")
    conn.execute("UPDATE users SET password_hash = ? WHERE username = ?",
                 (auth.hash_password(_ask_password()), username))
    conn.execute("DELETE FROM login_failures WHERE username = ?", (username,))
    db.audit(conn, username, "password-changed", "manage.py")
    conn.commit()
    print(f"Password changed for {username}. Their other devices stay signed in until they sign out.")


def unlock(conn, username):
    n = conn.execute("DELETE FROM login_failures WHERE username = ?",
                     (username.strip().lower(),)).rowcount
    conn.commit()
    print(f"Cleared {n} failed sign-in(s) for {username}.")


def list_users(conn):
    rows = conn.execute("SELECT username, display_name, created_at FROM users ORDER BY username").fetchall()
    if not rows:
        print("No users yet. Add one with: manage.py add-user <name> \"<Display Name>\"")
    for r in rows:
        print(f"{r['username']:<12} {r['display_name']:<20} added {r['created_at']}")


def show_audit(conn, limit):
    for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)):
        print(f"{r['at']}  {r['username'] or '-':<10} {r['action']:<16} {r['detail'] or ''}")


# ── budget data ──────────────────────────────────────────────────────────────

USER = "manage.py"


def _sub(conn, text):
    """'DEBT/Credit Card' -> subcategory id, or exit with a message."""
    section, _, name = text.partition("/")
    sid = store.subcategory_id(conn, section.strip(), name.strip())
    if sid is None:
        sys.exit(f"No budget line {text!r}. Write it as SECTION/Name, e.g. \"FOOD/Grocery\".")
    return sid


def import_bank(conn, path, account, dry_run, user):
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    try:
        r = importer.import_bank_file(conn, text, Path(path).name, user, account=account, commit=not dry_run)
    except importer.BankFileError as e:
        sys.exit(str(e))
    _print_import(r, dry_run)


def import_pending(conn, path, dry_run, user):
    try:
        r = importer.import_pending_paste(conn, Path(path).read_text(encoding="utf-8"), user, commit=not dry_run)
    except importer.BankFileError as e:
        sys.exit(str(e))
    _print_import(r, dry_run)


def _print_import(r, dry_run):
    print(f"{r.account}: " + ", ".join(f"{k} {v}" for k, v in r.summary().items() if v not in (None, 0, {})))
    if r.already_imported:
        print("(This exact file was imported before.)")
    for txn_id, merchant, old, new in r.corrected:
        print(f"  corrected #{txn_id} {merchant}: {fmt(old)} -> {fmt(new)} (the bank's amount)")
    for new_id, old_id, reason in r.uncertain:
        print(f"  waiting in Review: #{new_id} may be the same as #{old_id} ({reason})")
    for line in r.skipped:
        print(f"  skipped: {line}")
    print("Dry run: nothing was saved." if dry_run else "Saved.")


def show_summary(conn, on):
    s = budget.summary(conn, periods.period_for(on).index)
    print(f"{s.period.label} {s.period.start.year} ({'open' if s.is_open else 'ended'})")
    print(f"  checking at start {fmt(s.checking_start) or '(before the carry-forward starts)'}")
    print(f"  income {fmt(s.income)}   spent {fmt(s.spent)}   Amount Left {fmt(s.amount_left)}")
    for section, cents in s.section_totals().items():
        if cents:
            print(f"    {section:<20} {fmt(cents):>12}")
    if s.uncategorized_spent or s.uncategorized_received:
        print(f"    {'Uncategorized':<20} {fmt(s.uncategorized_spent):>12} spent, "
              f"{fmt(s.uncategorized_received)} received")
    if s.pending_review:
        print(f"  {s.pending_review} possible duplicate(s) waiting in Review, not counted")


def main():
    p = argparse.ArgumentParser(description="Balance user management")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add-user", help="add someone who can sign in")
    a.add_argument("username")
    a.add_argument("display_name")
    s = sub.add_parser("set-password", help="change someone's password")
    s.add_argument("username")
    u = sub.add_parser("unlock", help="clear failed sign-ins after a lockout")
    u.add_argument("username")
    sub.add_parser("list-users", help="who can sign in")
    au = sub.add_parser("audit", help="recent audit log rows")
    au.add_argument("--limit", type=int, default=30)

    for name, helptext in (("import-bank", "import a QFX/OFX/CSV bank file"),
                           ("import-pending", "import a pasted pending list (text file)")):
        ip = sub.add_parser(name, help=helptext)
        ip.add_argument("file")
        ip.add_argument("--dry-run", action="store_true")
        ip.add_argument("--user", default=USER, help="who the audit log should name")
        if name == "import-bank":
            ip.add_argument("--account", help='which account (needed for a CSV)')
    sm = sub.add_parser("summary", help="one pay period's numbers")
    sm.add_argument("date", nargs="?", default=None)
    st = sub.add_parser("set-start", help="where the carry-forward chain starts")
    st.add_argument("date")
    st.add_argument("balance", help="checking balance going into that period, e.g. 1464.16")
    cp = sub.add_parser("clear-plans", help="remove every plan for one budget line")
    cp.add_argument("subcategory")
    rt = sub.add_parser("retire", help="stop offering a budget line (its history stays)")
    rt.add_argument("subcategory")
    ad = sub.add_parser("add-adjustment", help="an actual with no transactions behind it")
    ad.add_argument("date")
    ad.add_argument("subcategory")
    ad.add_argument("amount")
    ad.add_argument("note")
    at = sub.add_parser("api-token", help="make an API token (printed once)")
    at.add_argument("name")
    at.add_argument("--user", required=True, help="whose name its changes go under")
    sub.add_parser("api-tokens", help="list API tokens")
    ar = sub.add_parser("api-token-revoke", help="stop an API token working")
    ar.add_argument("token_id", type=int)
    mf = sub.add_parser("make-fund", help="make an envelope a fund (its unspent money stays with it)")
    mf.add_argument("subcategory", help='"SECTION/Line", e.g. "EVENTS + HOLIDAYS/Christmas"')
    mf.add_argument("date", help="a day in the first period it's a fund")
    mf.add_argument("--opening", default="0", help="what it already holds, e.g. 50.00")
    ef = sub.add_parser("end-fund", help="make a fund an ordinary envelope again")
    ef.add_argument("subcategory")
    sub.add_parser("funds", help="list funds and what each holds now")
    sub.add_parser("uncategorized", help="what's waiting for a category, by the keys apply-categories uses")
    ac = sub.add_parser("apply-categories", help="apply a reviewed category plan (see bulk.py)")
    ac.add_argument("file")
    ac.add_argument("--dry-run", action="store_true")
    ac.add_argument("--user", default=USER)
    args = p.parse_args()

    conn = db.connect()
    if args.cmd == "add-user":
        add_user(conn, args.username, args.display_name)
    elif args.cmd == "set-password":
        set_password(conn, args.username)
    elif args.cmd == "unlock":
        unlock(conn, args.username)
    elif args.cmd == "list-users":
        list_users(conn)
    elif args.cmd == "audit":
        show_audit(conn, args.limit)
    elif args.cmd == "import-bank":
        import_bank(conn, args.file, args.account, args.dry_run, args.user)
    elif args.cmd == "import-pending":
        import_pending(conn, args.file, args.dry_run, args.user)
    elif args.cmd == "summary":
        show_summary(conn, date.fromisoformat(args.date) if args.date else clock.today())
    elif args.cmd == "set-start":
        p_ = periods.period_for(date.fromisoformat(args.date))
        store.set_carry_forward_start(conn, p_.index, parse_cents(args.balance), USER)
        conn.commit()
        print(f"Carry-forward starts {p_.label} {p_.start.year} with {fmt(parse_cents(args.balance))}.")
    elif args.cmd == "clear-plans":
        sid = _sub(conn, args.subcategory)
        rows = conn.execute("SELECT period_index FROM plans WHERE subcategory_id = ?", (sid,)).fetchall()
        for r in rows:
            store.set_plan(conn, r[0], sid, None, USER)
        conn.commit()
        print(f"Removed {len(rows)} plan(s) for {args.subcategory}.")
    elif args.cmd == "retire":
        sid = _sub(conn, args.subcategory)
        conn.execute("UPDATE subcategories SET active = 0 WHERE id = ?", (sid,))
        db.audit(conn, USER, "subcategory-retired", args.subcategory)
        conn.commit()
        print(f"Retired {args.subcategory}; its past transactions keep the name.")
    elif args.cmd == "api-token":
        import api
        if not conn.execute("SELECT 1 FROM users WHERE username = ?", (args.user,)).fetchone():
            sys.exit(f"No user named {args.user}. list-users shows who exists.")
        token = "bal_" + secrets.token_urlsafe(32)
        conn.execute("INSERT INTO api_tokens (name, username, token_sha256, created_at) VALUES (?, ?, ?, ?)",
                     (args.name, args.user, api.token_hash(token), db.now()))
        db.audit(conn, args.user, "api-token-made", args.name)
        conn.commit()
        print(token)                 # the only time it's shown; only its fingerprint is kept
    elif args.cmd == "api-tokens":
        for r in conn.execute("SELECT * FROM api_tokens ORDER BY id"):
            print(f"{r['id']:>3}  {r['name']:<16} as {r['username']:<16} made {r['created_at']}  "
                  f"last used {r['last_used_at'] or 'never'}{'  REVOKED ' + r['revoked_at'] if r['revoked_at'] else ''}")
    elif args.cmd == "api-token-revoke":
        conn.execute("UPDATE api_tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (db.now(), args.token_id))
        db.audit(conn, USER, "api-token-revoked", str(args.token_id))
        conn.commit()
        print(f"Token {args.token_id} no longer works.")
    elif args.cmd == "uncategorized":
        groups = bulk.uncategorized(conn)
        for key, rows in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            print(f"{len(rows):>5}  {fmt(sum(r['cents'] for r in rows)):>12}  {key}    (such as {rows[-1]['merchant']}, {rows[-1]['date']})")
        print(f"{sum(map(len, groups.values()))} waiting for a category, {len(groups)} store{'s' if len(groups) != 1 else ''}")
    elif args.cmd == "apply-categories":
        import json
        try:
            report, notes = bulk.apply_plan(conn, json.loads(Path(args.file).read_text(encoding="utf-8")), args.user)
        except ValueError as e:
            sys.exit(str(e))
        for k, v in report.items():
            print(f"{k}: {v}")
        for n in notes:
            print(f"  note: {n}")
        if args.dry_run:
            conn.rollback()
            print("Dry run: nothing was saved.")
        else:
            conn.commit()
            print("Saved.")
    elif args.cmd == "make-fund":
        sid = _sub(conn, args.subcategory)
        p_ = periods.period_for(date.fromisoformat(args.date))
        store.make_fund(conn, sid, p_.index, USER, parse_cents(args.opening))
        conn.commit()
        print(f"{args.subcategory} is a fund from {p_.label} {p_.start.year}, holding {fmt(parse_cents(args.opening))}.")
    elif args.cmd == "end-fund":
        store.end_fund(conn, _sub(conn, args.subcategory), USER)
        conn.commit()
        print(f"{args.subcategory} is an ordinary envelope again.")
    elif args.cmd == "funds":
        s = budget.summary(conn, periods.period_for(clock.today()).index)
        for l in s.funds:
            print(f"{l.section}/{l.name:<28} {fmt(l.fund_end):>12}")
        print(f"{'In funds':<40} {fmt(s.in_funds):>12}")
    elif args.cmd == "add-adjustment":
        sid = _sub(conn, args.subcategory)
        p_ = periods.period_for(date.fromisoformat(args.date))
        store.add_adjustment(conn, p_.index, sid, parse_cents(args.amount), args.note, USER)
        conn.commit()
        print(f"Added {fmt(parse_cents(args.amount))} to {args.subcategory} in {p_.label} {p_.start.year}.")


if __name__ == "__main__":
    main()
