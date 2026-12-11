@echo off
title ShowWatch Universal Web Dashboard
cd /d "%~dp0"
echo ============================================================
echo Starting ShowWatch Universal Web Dashboard...
echo Open your browser at: http://127.0.0.1:8080
echo ============================================================
start "" http://127.0.0.1:8080
.\.venv\Scripts\python.exe -m showwatch.cli dashboard --port 8080
pause
