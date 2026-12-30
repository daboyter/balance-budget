#!/bin/bash
# Double-click on a Mac to start Balance (start.py does the work).
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null; then
  echo "Balance needs Python. Get it from https://www.python.org/downloads/ and try again."
  read -r -p "Press Return to close. "
  exit 1
fi
python3 start.py
read -r -p "Press Return to close. "
