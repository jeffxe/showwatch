@echo off
title ShowWatch - Live Watcher
cd /d "%~dp0"
echo ============================================================
echo Starting ShowWatch live monitor...
echo Press Ctrl+C or run 'showwatch stop' to stop.
echo ============================================================
.\.venv\Scripts\python.exe -m showwatch.cli run
pause
