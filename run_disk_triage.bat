@echo off
cd /d "%~dp0"
where py >nul 2>nul && (py -3 disk_triage.py & goto finished)
where python >nul 2>nul && (python disk_triage.py & goto finished)
echo Python 3 was not found. Install it from https://www.python.org/downloads/ and run this again.
:finished
pause
