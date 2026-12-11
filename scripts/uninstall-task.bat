@echo off
setlocal
set "STARTUP_CMD=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\ShowWatch-Autostart.cmd"
schtasks /delete /tn "ShowWatch-Autostart" /f >nul 2>&1
schtasks /delete /tn "ShowWatch-Monitor" /f >nul 2>&1
if exist "%STARTUP_CMD%" del /f /q "%STARTUP_CMD%" >nul 2>&1
echo [SUCCESS] Removed ShowWatch Windows auto-start entries.
