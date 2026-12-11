"""Desktop notifications via plyer with Windows PowerShell fallback."""
from __future__ import annotations

import asyncio
import subprocess
import sys

from ..logging_setup import get_logger

log = get_logger(__name__)


class DesktopNotifier:
    def __init__(self, app_name: str = "ShowWatch"):
        self.app_name = app_name

    async def send(self, title: str, body: str, *, urgent: bool = False, url: str | None = None) -> bool:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._send_sync, title, body)

    def _send_sync(self, title: str, body: str) -> bool:
        # Use PowerShell notification on Windows for safety against background thread errors
        if sys.platform == "win32":
            try:
                ps_script = f"""
            [reflection.assembly]::loadwithpartialname('System.Windows.Forms') | Out-Null
            $notify = New-Object System.Windows.Forms.NotifyIcon
            $notify.Icon = [System.Drawing.SystemIcons]::Information
            $notify.Visible = $True
            $notify.ShowBalloonTip(5000, '{title.replace("'", "''")}', '{body[:200].replace("'", "''")}', [System.Windows.Forms.ToolTipIcon]::Info)
            Start-Sleep -Seconds 1
            $notify.Dispose()
            """
                subprocess.run(["powershell", "-NoProfile", "-Command", ps_script],
                               capture_output=True, timeout=5, check=False)
                return True
            except Exception:
                pass

        # Try plyer as fallback
        try:
            from plyer import notification
            notification.notify(
                title=title,
                message=body[:250],
                app_name=self.app_name,
                timeout=5,
            )
            return True
        except Exception as e:
            log.debug("plyer_failed", error=repr(e))
            return False
