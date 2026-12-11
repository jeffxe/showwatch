@echo off
title ShowWatch - Dry Run
cd /d "%~dp0"
echo ============================================================
echo Running ShowWatch in dry-run mode (no clicks, no alerts)...
echo ============================================================
.\.venv\Scripts\python.exe -m showwatch.cli dry-run
pause
