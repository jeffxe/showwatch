@echo off
setlocal
echo ============================================================
echo   ShowWatch Windows Auto-Start Installer (Dashboard + Watcher)
echo ============================================================
echo.

for %%I in ("%~dp0..") do set "ROOT_DIR=%%~fI"
set "START_BAT=%ROOT_DIR%\start-all.bat"
set "STARTUP_CMD=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\ShowWatch-Autostart.cmd"

echo Registering ShowWatch-Autostart for user logon...
schtasks /create /tn "ShowWatch-Autostart" /tr "\"%START_BAT%\"" /sc ONLOGON /rl LIMITED /f >nul 2>&1
if %ERRORLEVEL% equ 0 (
    if exist "%STARTUP_CMD%" del /f /q "%STARTUP_CMD%" >nul 2>&1
    echo [SUCCESS] Registered Windows Scheduled Task: ShowWatch-Autostart
    echo Command: "%START_BAT%"
    echo Trigger: Automatically launches Dashboard + Watcher at user logon.
) else (
    echo Task Scheduler restricted; installing Startup Folder launcher instead...
    (
        echo @echo off
        echo call "%START_BAT%"
    ) > "%STARTUP_CMD%"
    echo [SUCCESS] Installed Windows Startup launcher:
    echo   "%STARTUP_CMD%"
)
echo.
