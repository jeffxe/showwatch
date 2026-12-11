@echo off
setlocal
cd /d "%~dp0"

set PYTHON_EXE=%~dp0.venv\Scripts\python.exe
if not exist "%PYTHON_EXE%" (
    echo [ERROR] .venv not found. Run setup.bat first.
    exit /b 1
)

REM Start dashboard on 127.0.0.1:8080 only if not already listening
"%PYTHON_EXE%" -c "import socket, sys; s = socket.socket(); r = s.connect_ex(('127.0.0.1', 8080)); s.close(); sys.exit(0 if r == 0 else 1)"
if %ERRORLEVEL% neq 0 (
    start "ShowWatch Dashboard" /min "%PYTHON_EXE%" -m showwatch.cli dashboard --port 8080
)

REM Start live watcher only if no active watcher PID is recorded as alive
"%PYTHON_EXE%" -c "import sys; from showwatch import paths; from showwatch.store import Store; from showwatch.web.server import is_pid_alive; st = Store(paths.DB_PATH).get_booking_state(); pid = st.get('detail', {}).get('pid'); alive = st.get('state') == 'WATCHING' and is_pid_alive(pid); sys.exit(0 if alive else 1)"
if %ERRORLEVEL% neq 0 (
    if not exist "%~dp0data\STOP" (
        start "ShowWatch Watcher" /min "%PYTHON_EXE%" -m showwatch.cli run
    )
)
