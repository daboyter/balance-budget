#!/usr/bin/env python3
"""
Balance: a pay-period budget for a household, as a small web app.

A Flask app with its data in one SQLite file. It needs a sign-in, and is meant
to run on your own computer or behind a private network, never on the open
internet.

Run it
------
  python3 start.py           (in the folder above) sets everything up
  By hand, for development:
      pip install -r requirements.txt
      python manage.py add-user sam "Sam"
      BALANCE_INSECURE_COOKIES=1 python app.py          # http://localhost:8150

Files in this folder
--------------------
  app.py       this file: the app itself, security settings, pages
  auth.py      sign-in, sign-out, lockout, form tokens
  db.py        where the database lives and its tables (start here for the data)
  config.py    settings (family.toml), status words, matching tolerances
  family.toml  the defaults for everything that differs by household
  periods.py   pay-period arithmetic
  money.py     amounts as integer cents
  ofx.py       reads QFX/OFX/CSV bank files (never the account number)
  pending.py   reads the pending list pasted from the bank's website
  pastelayout.py  reads one laid out some other way, once a person has labeled its parts
  merchants.py merchant-name matching and the Merchant Map rules
  ledger.py    "is this transaction new, or one we already have?"
  importer.py  brings a bank file or paste into the database
  store.py     every change to budget data goes through here
  budget.py    the numbers: what each line counts, Amount Left, carry-forward
  pages.py     the budget pages: Period, Transactions, Review
  entry.py     Quick Add and Upload (bank files, pending paste)
  planning.py  Plans, Rules and the More menu
  trends.py    Trends: sections over time, plan vs actual, year over year, money flow
  api.py       the JSON API for the MCP server (token, not a browser sign-in)
  manage.py    command line: add users, set passwords, unlock
  tests/       pytest tests (see tests/conftest.py for how to run them)
  templates/   HTML pages (Jinja templates: HTML with {{ placeholders }})
  static/      stylesheet, icons, home-screen manifest

Pages
-----
  /login, /logout          sign in and out (auth.py)
  everything else          the budget pages, listed in pages.py

Security in one place
---------------------
  - Every page needs a signed-in user (auth.require_login).
  - Every form post needs the session's form token (auth.check_csrf).
  - Cookies: Secure (HTTPS only), HttpOnly (page scripts can't read them),
    SameSite=Lax (not sent on posts from other sites).
  - Response headers tell browsers not to frame the app, not to guess file
    types, to send no referrer outside the app, and to load nothing from
    other sites (Content-Security-Policy).
"""

import os
import secrets
from datetime import date, timedelta

from flask import Flask, g
from werkzeug.middleware.proxy_fix import ProxyFix

import api
import auth
import config
import db
import entry
import funds
import glossary
import outlook
import pages
import planning
import trends
from money import fmt

app = Flask(__name__)
DEMO = os.environ.get("BALANCE_DEMO") == "1"        # the made-up sample budget (demo/)

# On a server, something in front of the app (tailscale serve, Caddy, nginx)
# handles HTTPS and says who's really asking in X-Forwarded-For / -Proto. Trust
# exactly one such hop, and only when told there is one: without a proxy those
# headers could be made up by anyone, and they end up in the audit log.
if os.environ.get("BALANCE_BEHIND_PROXY") == "1":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)


def _secret_key():
    """
    Flask signs the session cookie with a secret key; anyone who had it could
    forge a sign-in. Make a random one on first run and keep it in a file
    beside the database (outside the repo), readable by the owner only.
    """
    path = db.DB_PATH.parent / "secret_key"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        # Created owner-only from the start, so it's never briefly readable.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    return path.read_text().strip()


app.secret_key = _secret_key()
app.config.update(
    PERMANENT_SESSION_LIFETIME=timedelta(days=90),
    # Browsers share cookies between every port on localhost, so the demo uses
    # its own name and never signs you out of a real budget next to it.
    SESSION_COOKIE_NAME="balance_demo_session" if DEMO else "balance_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # Browsers only send a Secure cookie over HTTPS, so that's the default.
    # start.py runs on plain http://localhost, where nothing leaves the
    # computer, and sets BALANCE_INSECURE_COOKIES=1 to turn it off.
    SESSION_COOKIE_SECURE=os.environ.get("BALANCE_INSECURE_COOKIES") != "1",
    MAX_CONTENT_LENGTH=20 * 1024 * 1024,       # biggest upload
)


# ── database connection per request ──────────────────────────────────────────
# Flask's `g` holds things for the current request only. Each request opens
# the database on first use and closes it when the request ends.

def get_db():
    if "db" not in g:
        g.db = db.connect()
    return g.db


app.get_db = get_db           # so auth.py can reach it as current_app.get_db()


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


# ── sign-in on every request ─────────────────────────────────────────────────

app.register_blueprint(auth.bp)
app.register_blueprint(pages.bp)
app.register_blueprint(entry.bp)
app.register_blueprint(planning.bp)
app.register_blueprint(funds.bp)
app.register_blueprint(trends.bp)
app.register_blueprint(outlook.bp)
app.register_blueprint(api.bp)
app.before_request(auth.load_user)
app.before_request(auth.require_login)
app.jinja_env.globals["csrf_token"] = auth.csrf_token
app.jinja_env.globals["glossary"] = glossary.GLOSSARY       # the (i) explanations (_info.html)
def accent(section):
    """The heading color class for a section (config.SECTION_ACCENTS), e.g. 'acc-green'."""
    name = config.SECTION_ACCENTS.get(section)
    if name is None:                             # a new section: a steady color from its name
        name = config.ACCENTS[sum(map(ord, section or "")) % len(config.ACCENTS)]
    return "acc-" + name


app.jinja_env.globals["accent"] = accent
app.jinja_env.globals["PERIOD_DAYS"] = config.PERIOD_DAYS
if DEMO:
    # Adds the banner with the pretend date and the button that moves it on.
    import demomode
    app.register_blueprint(demomode.bp)
    app.jinja_env.globals["demo"] = demomode.banner
app.jinja_env.filters["money"] = fmt          # {{ cents | money }} -> $1,234.56
app.jinja_env.filters["day"] = lambda iso: f"{date.fromisoformat(iso):%a %b} {date.fromisoformat(iso).day}, {iso[:4]}"   # 'Mon Oct 26, 2026'


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    # Load only this app's own files. Inline style="" attributes are allowed
    # (progress bars set their width that way); scripts stay own-files-only.
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "frame-ancestors 'none'; form-action 'self'")
    # Signed-in pages hold financial data: don't let the browser keep copies.
    if g.get("user") is not None:
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


# ── pages ────────────────────────────────────────────────────────────────────

@app.route("/favicon.ico")
def favicon():
    """Safari asks for /favicon.ico whatever the page says; hand it the PNG."""
    return app.send_static_file("favicon.png")


if __name__ == "__main__":
    # For one computer: this only answers requests from the machine itself. A
    # server runs gunicorn instead (see Dockerfile). Debug mode is off unless
    # asked for, because its error pages can run code.
    app.run(host="127.0.0.1", port=int(os.environ.get("BALANCE_PORT", "8150")),
            debug=os.environ.get("BALANCE_DEBUG") == "1", threaded=True)
