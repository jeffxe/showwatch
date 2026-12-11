@echo off
title ShowWatch - BookMyShow Login
cd /d "%~dp0"
echo ============================================================
echo Opening Playwright browser with ShowWatch profile...
echo Log in to BookMyShow with your mobile number / OTP.
echo Once logged in, ShowWatch will detect it automatically.
echo ============================================================
.\.venv\Scripts\python.exe -m showwatch.cli login
pause
