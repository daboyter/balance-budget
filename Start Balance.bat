@echo off
rem Double-click on Windows to start Balance (start.py does the work).
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo Balance needs Python. Get it from https://www.python.org/downloads/ and try again.
) else (
  py start.py
)
pause
