#!/usr/bin/env python3
"""
start.py: set Balance up on this computer and open it in your browser.

    python3 start.py            asks: the sample budget, or your own?
    python3 start.py demo       the sample budget, fresh each time (--keep: carry on from last time)
    python3 start.py mine       your own budget (the first run asks a few questions)

What it does
------------
  1. Makes a private Python environment in this folder (.venv) and installs
     the packages Balance needs, once. That's the only step that uses the internet.
  2. Keeps budgets OUTSIDE this folder, in your home folder under
     .local/share: "balance-budget" is yours, "balance-budget-demo" the sample.
     Updating or deleting the code never touches them.
  3. Starts Balance for this computer only (nothing else on your network can
     open it) and opens the page. Ctrl-C, or closing the window, stops it.

Needs Python 3.9 or newer and nothing else, so this file uses only what comes
with Python.
"""

import hashlib
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import threading
import time
import venv
import webbrowser

HERE = pathlib.Path(__file__).resolve().parent
APP = HERE / "app"
VENV = HERE / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
SHARE = pathlib.Path.home() / ".local/share"
MINE, DEMO = SHARE / "balance-budget", SHARE / "balance-budget-demo"
PORTS = {"mine": 8150, "demo": 8152}


def install():
    """The private environment and its packages; skipped when nothing changed since last time."""
    wanted = hashlib.sha256((APP / "requirements.txt").read_bytes() + sys.version.encode()).hexdigest()
    stamp = VENV / "installed"
    if stamp.exists() and stamp.read_text() == wanted and PYTHON.exists():
        return
    print("Setting up (this takes a minute, and only happens once)...")
    venv.create(VENV, with_pip=True, clear=True)
    subprocess.run([str(PYTHON), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                    "-r", str(APP / "requirements.txt")], check=True)
    stamp.write_text(wanted)


def port_in_use(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def open_when_ready(port):
    for _ in range(100):
        if port_in_use(port):
            webbrowser.open(f"http://localhost:{port}")
            return
        time.sleep(0.2)


def ask():
    print("\n  1  Look around the sample budget (made-up family, made-up money)\n"
          "  2  Open my own budget\n")
    while True:
        choice = input("1 or 2? ").strip()
        if choice in ("1", "2"):
            return "demo" if choice == "1" else "mine"


def main():
    if sys.version_info < (3, 9):
        sys.exit("Balance needs Python 3.9 or newer. Get the current one from https://www.python.org/downloads/")
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    which = args[0] if args else ask()
    if which not in PORTS:
        sys.exit("Use: python3 start.py [demo | mine]")
    port = PORTS[which]
    if port_in_use(port):
        sys.exit(f"Something is already running on port {port}. If that's Balance, it's at http://localhost:{port}")
    install()

    # Start from a clean slate: settings meant for another copy of Balance must not leak in here.
    env = {k: v for k, v in os.environ.items() if not k.startswith("BALANCE_")}
    folder = DEMO if which == "demo" else MINE
    env.update(BALANCE_DB=str(folder / "balance.db"), BALANCE_PORT=str(port),
               BALANCE_INSECURE_COOKIES="1")          # plain http is fine: it never leaves this computer
    if which == "demo":
        env.update(BALANCE_DEMO="1", BALANCE_CONFIG=str(HERE / "demo" / "family.toml"),
                   BALANCE_SIM_TODAY_FILE=str(folder / "today"))
        if "--keep" not in sys.argv or not (folder / "today").exists():
            shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)                               # readable by you only

    run = lambda *script: subprocess.run([str(PYTHON), *map(str, script)], env=env, cwd=str(APP)).returncode
    if which == "demo":
        if not (folder / "today").exists() and run(HERE / "demo" / "build.py"):
            sys.exit("The sample budget couldn't be made; the message above says why.")
        print(f"\nThe sample budget: http://localhost:{port}\n  Name      demo\n  Password  sample-budget\n"
              f"  Files to import are in {HERE / 'demo' / 'files'}\n  The walkthrough is demo/README.md")
    else:
        if run(APP / "firstrun.py"):                  # asks its questions once, then does nothing
            sys.exit(1)
        run(APP / "backup.py")
        print(f"\nYour budget: http://localhost:{port}\n  It's kept in {folder}")
    print("\nLeave this window open while you use it. Ctrl-C stops it.\n", flush=True)
    threading.Thread(target=open_when_ready, args=(port,), daemon=True).start()
    try:
        run(APP / "app.py")
    except KeyboardInterrupt:
        pass
    print("\nBalance stopped. Your changes are saved.")


if __name__ == "__main__":
    main()
