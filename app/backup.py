#!/usr/bin/env python3
"""
backup.py: copy the database to /data/backups, safely, while the app runs.

start.py runs it each time you open your budget. On a server, run it nightly
from cron.

Writes, in a backups folder beside the database
    daily/balance-YYYY-MM-DD.db     the last 14 days it ran
    monthly/balance-YYYY-MM.db      the first copy of each month, last 12 months
Run it twice in one day and the second
copy replaces the first.

Why not just cp? A database being written to can be caught halfway through a
change. SQLite's backup API copies a consistent snapshot even while pages are
reading and writing, and each copy is then opened and checked
(PRAGMA integrity_check) before older copies are pruned. A copy that fails
the check is renamed *.bad and the script exits with an error, so cron's log
shows it and nothing good is pruned in its place.

These copies are on the same disk as the budget, so copy the folder somewhere
else now and then too. To restore: stop Balance, delete balance.db-wal and
balance.db-shm if they're there, and copy a backup over balance.db.
"""

import sqlite3
import clock
import sys
from datetime import date
from pathlib import Path

import db

KEEP_DAILY = 14
KEEP_MONTHLY = 12


def backup(today=None, root=None):
    today = today or clock.today()
    root = Path(root or db.DB_PATH.parent / "backups")
    daily, monthly = root / "daily", root / "monthly"
    for d in (daily, monthly):
        d.mkdir(parents=True, exist_ok=True)
        d.chmod(0o700)

    dest = daily / f"balance-{today.isoformat()}.db"
    tmp = dest.with_suffix(".db.partial")
    src = sqlite3.connect(db.DB_PATH)
    out = sqlite3.connect(tmp)
    with out:
        src.backup(out)                          # consistent snapshot, even mid-write
    src.close()
    ok = out.execute("PRAGMA integrity_check").fetchone()[0]
    rows = out.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    out.close()
    if ok != "ok":
        tmp.rename(dest.with_suffix(".db.bad"))
        sys.exit(f"backup failed its integrity check ({ok}); kept as {dest.with_suffix('.db.bad').name}, "
                 f"nothing pruned")
    tmp.chmod(0o600)
    tmp.replace(dest)

    month = monthly / f"balance-{today:%Y-%m}.db"
    if not month.exists():
        month.write_bytes(dest.read_bytes())
        month.chmod(0o600)

    for folder, keep in ((daily, KEEP_DAILY), (monthly, KEEP_MONTHLY)):
        for old in sorted(folder.glob("balance-*.db"))[:-keep]:
            old.unlink()
    print(f"{today}: backed up {rows} transactions to {dest.name} "
          f"({dest.stat().st_size // 1024} KB); {len(list(daily.glob('*.db')))} daily, "
          f"{len(list(monthly.glob('*.db')))} monthly copies kept")
    return dest


if __name__ == "__main__":
    backup()
