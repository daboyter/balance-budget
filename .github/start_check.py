"""
start_check.py: does `start.py demo` really start? Used by workflows/tests.yml.

Starts it, waits for the sign-in page, signs in, and stops it again. The first
start installs packages, so it gets a few minutes.
"""

import http.cookiejar
import os
import pathlib
import re
import signal
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
URL = "http://localhost:8152"
windows = os.name == "nt"

# A group of its own, so stopping it stops the app it started too.
server = subprocess.Popen([sys.executable, str(ROOT / "start.py"), "demo"],
                          **({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if windows else {"start_new_session": True}))
try:
    browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    for _ in range(240):
        if server.poll() is not None:
            sys.exit(f"start.py stopped by itself (exit code {server.returncode})")
        try:
            page = browser.open(URL + "/login", timeout=5).read().decode()
            break
        except OSError:
            time.sleep(1)
    else:
        sys.exit("The sample budget didn't start within four minutes")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    form = urllib.parse.urlencode({"username": "demo", "password": "sample-budget", "csrf_token": token}).encode()
    page = browser.open(URL + "/login", data=form, timeout=30).read().decode()
    if "Amount Left" not in page:
        sys.exit("Signed in, but the period page didn't come up")
    print("The sample budget starts, and signing in works.")
finally:
    if windows:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(server.pid)], capture_output=True)
    else:
        os.killpg(server.pid, signal.SIGTERM)
