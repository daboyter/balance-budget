"""
auth.py: signing in and out, and keeping everything else behind the login.

Why a login when only your own computer or private network can reach the app?
Because other people use those too, and a budget deserves its own lock. So every page except the sign-in page needs a
signed-in user.

How it works
------------
  Passwords   Stored only as a salted, slow hash (scrypt, from werkzeug,
              which ships with Flask). The app can check a password but can never
              show it. Set them with manage.py, never in the web page.
  Sessions    After signing in, Flask keeps the username in a signed cookie.
              It lasts 90 days, because a home-screen app on iPhone keeps its
              own cookies apart from Safari, and signing in every day there
              would get old fast. Signing out ends it immediately.
  Guessing    5 wrong passwords for one name within 15 minutes locks that
              name for the rest of the 15 minutes, even with the right
              password. The failures are kept in the database, so restarting
              the app doesn't reset them. `manage.py unlock` clears them.
  Forgery     Every form carries a hidden token tied to the session
              (csrf_token in the templates). A page on some other website
              can't know it, so it can't make your browser submit a form here.
"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta
from functools import wraps

from flask import (Blueprint, abort, current_app, flash, g, redirect,
                   render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import db

bp = Blueprint("auth", __name__)

MAX_FAILURES = 5
LOCKOUT = timedelta(minutes=15)


# ── passwords (also used by manage.py) ───────────────────────────────────────

def hash_password(password):
    """
    A salted, deliberately slow fingerprint: scrypt, or PBKDF2 where Python
    was built without scrypt (the python3 that comes with Apple's developer tools).
    """
    return generate_password_hash(password, method="scrypt" if hasattr(hashlib, "scrypt") else "pbkdf2")


# Compared against when the username doesn't exist, so a wrong name takes as
# long to reject as a wrong password (no hint about which names are real).
_DUMMY_HASH = hash_password(secrets.token_hex(16))


def check_login(conn, username, password, ip):
    """
    Return the user's row if the password is right and the name isn't locked
    out, otherwise None. Records the attempt either way.
    """
    cutoff = (datetime.now() - LOCKOUT).isoformat(timespec="seconds")
    conn.execute("DELETE FROM login_failures WHERE at < ?", (cutoff,))
    failures = conn.execute("SELECT COUNT(*) FROM login_failures WHERE username = ?",
                            (username,)).fetchone()[0]
    user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()

    ok = check_password_hash(user["password_hash"] if user else _DUMMY_HASH, password)
    if ok and user and failures < MAX_FAILURES:
        conn.execute("DELETE FROM login_failures WHERE username = ?", (username,))
        db.audit(conn, username, "sign-in", f"from {ip}")
        conn.commit()
        return user

    conn.execute("INSERT INTO login_failures (username, ip, at) VALUES (?, ?, ?)",
                 (username, ip, db.now()))
    db.audit(conn, username if user else None, "sign-in-failed",
             f"name {username!r} from {ip}" + (" (locked out)" if failures >= MAX_FAILURES else ""))
    conn.commit()
    return None


def is_locked(conn, username):
    cutoff = (datetime.now() - LOCKOUT).isoformat(timespec="seconds")
    n = conn.execute("SELECT COUNT(*) FROM login_failures WHERE username = ? AND at >= ?",
                     (username, cutoff)).fetchone()[0]
    return n >= MAX_FAILURES


# ── forgery protection ───────────────────────────────────────────────────────

def csrf_token():
    """The session's form token, made on first use. Templates call this."""
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def check_csrf():
    """Abort with 400 unless the posted form carries this session's token."""
    sent = request.form.get("csrf_token", "")
    expected = session.get("csrf", "")
    # An empty token never counts: a brand-new visitor has none in the session,
    # and "" would otherwise match "".
    if not expected or not hmac.compare_digest(sent.encode(), expected.encode()):
        abort(400, "This form has expired. Go back, reload the page and try again.")


# ── who's signed in ──────────────────────────────────────────────────────────

def load_user():
    """
    Runs before every request (app.py registers it): puts the signed-in user's
    row in g.user, or None. A session for a user who has since been removed
    counts as signed out.
    """
    g.user = None
    if request.blueprint == "api":
        return                       # the API ignores browser sign-in; it checks its own token (api.py)
    username = session.get("user")
    if username:
        g.user = current_app.get_db().execute(
            "SELECT username, display_name FROM users WHERE username = ?", (username,)).fetchone()
        if g.user is None:
            session.clear()


def require_login():
    """
    Runs before every request, after load_user: anything other than the
    sign-in page and static files (icons, stylesheet) needs a signed-in user.
    Form posts also need the forgery token.
    """
    if request.blueprint == "api":
        import api                   # imported here: api.py imports the page modules, which load after auth
        return api.authenticate()    # a token, never a browser session, so no form token is needed either
    open_endpoints = {"auth.login", "static", "favicon"}
    if request.endpoint in open_endpoints:
        if request.method == "POST":
            check_csrf()
        return None
    if g.user is None:
        # Remember where they were headed (a relative path only).
        nxt = request.full_path if request.method == "GET" else "/"
        return redirect(url_for("auth.login", next=nxt.rstrip("?")))
    if request.method == "POST":
        check_csrf()
    return None


def _safe_next(target):
    """Only follow ?next= to a page on this site, never to another website."""
    return target if is_local_path(target) else url_for("pages.index")


def is_local_path(target):
    """
    True for a plain path on this site ('/review?show=5'). '//other.example'
    and '/\\other.example' both send a browser to another website (it reads a
    backslash as a slash), and control characters can hide either one.
    """
    return bool(target) and target.startswith("/") and not target.startswith("//") \
        and "\\" not in target and target.isprintable()


# ── pages ────────────────────────────────────────────────────────────────────

@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(_safe_next(request.args.get("next")))
    username = ""
    if request.method == "POST":
        conn = current_app.get_db()
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        user = check_login(conn, username, password, request.remote_addr)
        if user:
            session.clear()                  # new session on sign-in, fresh form token
            session.permanent = True         # lasts PERMANENT_SESSION_LIFETIME (90 days)
            session["user"] = user["username"]
            return redirect(_safe_next(request.args.get("next")))
        if is_locked(conn, username):
            flash("Too many wrong passwords. Try again in 15 minutes.", "error")
        else:
            flash("That name and password don't match.", "error")
    return render_template("login.html", username=username)


@bp.route("/logout", methods=["POST"])
def logout():
    conn = current_app.get_db()
    db.audit(conn, g.user["username"], "sign-out")
    conn.commit()
    session.clear()
    flash("Signed out.")
    return redirect(url_for("auth.login"))
