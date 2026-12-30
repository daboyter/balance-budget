"""
entry.py: the pages that bring money in: Quick Add and Upload.

Pages
-----
  /add       Quick Add: one purchase typed on a phone. It's stored as
             "manual" and counts right away; when the bank file later brings
             the same charge, the importer confirms this row instead of adding
             a second one (ledger.classify, step 4).
  /upload    a bank download (QFX / OFX / QBO / CSV) or the pending list
             pasted from the bank's website. The file is read in memory and
             never saved: it carries the account number.
"""

from datetime import date

from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for

import clock
import config
import db
import importer
import store
from money import parse_cents
from pages import category_choices

bp = Blueprint("entry", __name__)


def conn():
    return current_app.get_db()


def quick_choices(c):
    """The tap-to-pick categories: every active line that belongs to a Quick Add group, most used first."""
    rows = c.execute(
        "SELECT s.id, s.name, s.detail_group, x.name AS section, COUNT(t.id) AS uses FROM subcategories s "
        "JOIN sections x ON x.id = s.section_id "
        "LEFT JOIN transactions t ON t.subcategory_id = s.id AND t.date >= date('now', '-180 days') "
        "WHERE s.active = 1 AND s.detail_group IS NOT NULL GROUP BY s.id ORDER BY uses DESC, s.name").fetchall()
    # A name several sections use ("Other", "Clothing", "Gas") gets its section in front.
    all_names = [r["name"] for r in c.execute("SELECT name FROM subcategories WHERE active = 1")]
    return [dict(r, label=f"{r['section'].title()}: {r['name']}" if all_names.count(r["name"]) > 1 else r["name"])
            for r in rows]


@bp.route("/add", methods=["GET", "POST"])
def add():
    c = conn()
    accounts = c.execute("SELECT id, name FROM accounts ORDER BY id").fetchall()
    if request.method == "POST":
        f = request.form
        try:
            try:
                cents = abs(parse_cents(f.get("amount", "")))
            except ValueError:
                raise ValueError("That amount doesn't look like money (try 12.34).") from None
            if not cents:
                raise ValueError("Enter an amount.")
            category = f.get("category") or f.get("quick") or ""
            if not category.isdigit():
                raise ValueError("Choose a category.")
            on = date.fromisoformat(f.get("date") or clock.today().isoformat())
            merchant = f.get("merchant", "").strip()
            if not merchant:
                raise ValueError("Enter where it was (the store).")
            account = int(f.get("account") or accounts[0]["id"])
        except ValueError as e:
            flash(str(e), "error")
            return render_template("add.html", accounts=accounts, quick=quick_choices(c),
                                   choices=category_choices(c), form=f, today=clock.today().isoformat())
        group = c.execute("SELECT detail_group FROM subcategories WHERE id = ?", (int(category),)).fetchone()
        tid = store.add_transaction(
            c, account_id=account, on=on, merchant=merchant,
            cents=cents if f.get("money_in") else -cents,
            status=config.STATUS_MANUAL, source=config.SOURCE_QUICK_ADD, username=g.user["username"],
            subcategory_id=int(category), detail_group=group["detail_group"] if group else None,
            note=f.get("note", "").strip() or None)
        c.commit()
        flash(f"Added {merchant} {cents / 100:,.2f}. When the bank sends it, it'll be matched to this entry.")
        return redirect(url_for("entry.add") if f.get("another") else url_for("pages.transaction", txn_id=tid))
    return render_template("add.html", accounts=accounts, quick=quick_choices(c), choices=category_choices(c),
                           form={}, today=clock.today().isoformat())


@bp.route("/upload", methods=["GET", "POST"])
def upload():
    c = conn()
    result = None
    if request.method == "POST":
        user = g.user["username"]
        try:
            if request.form.get("kind") == "paste":
                text = request.form.get("paste", "")
                if not text.strip():
                    raise importer.BankFileError("Paste the pending list first.")
                result = importer.import_pending_paste(c, text, user)
            else:
                f = request.files.get("file")
                if not f or not f.filename:
                    raise importer.BankFileError("Choose a bank file first.")
                text = f.read().decode("utf-8", "replace")        # in memory only, never written to disk
                result = importer.import_bank_file(c, text, f.filename, user,
                                                   account=request.form.get("account") or None)
        except importer.BankFileError as e:
            c.rollback()
            flash(str(e), "error")
            return redirect(url_for("entry.upload"))
        db.audit(c, user, "upload-page", result.account)
        c.commit()
    return render_template("upload.html", result=result,
                           accounts=[name for name, _ in config.ACCOUNTS])
