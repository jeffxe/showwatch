"""ntfy.sh push notifier."""
from __future__ import annotations

import os
import re
from pathlib import Path

import httpx

from ..logging_setup import get_logger

log = get_logger(__name__)


def _ascii_header(text: str, max_len: int = 200) -> str:
    """Strip non-ASCII characters and collapse newlines for HTTP headers."""
    cleaned = text.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[\r\n]+", " ", cleaned).strip()
    return cleaned[:max_len]


class NtfyNotifier:
    """Push notifications via ntfy.sh."""

    def __init__(self, topic: str, server: str = "https://ntfy.sh"):
        self.topic = topic.strip()
        self.server = server.rstrip("/")
        self.url = f"{self.server}/{self.topic}"

    @classmethod
    def from_env(cls) -> NtfyNotifier | None:
        topic = os.getenv("NTFY_TOPIC")
        if topic:
            server = os.getenv("NTFY_SERVER", "https://ntfy.sh")
            return cls(topic, server)
        return None

    async def send(
        self,
        title: str,
        body: str,
        *,
        urgent: bool = False,
        url: str | None = None,
        action_url: str | None = None,
        action_label: str = "Open UPI App",
    ) -> bool:
        headers: dict[str, str] = {
            "Title": _ascii_header(title) or "ShowWatch Alert",
            "Priority": "5" if urgent else "3",
            "Tags": "movie,ticket" if not urgent else "warning,rotating_light",
        }
        click_target = action_url or url
        if click_target:
            safe_click = _ascii_header(click_target, max_len=1000).replace('"', "")
            if safe_click:
                headers["Click"] = safe_click
        if action_url:
            safe_act_url = _ascii_header(action_url, max_len=1000).replace('"', "")
            safe_act_lbl = (_ascii_header(action_label, max_len=40) or "Open UPI App").replace('"', "")
            if safe_act_url:
                headers["Actions"] = f'view, "{safe_act_lbl}", "{safe_act_url}", clear=false'

        auth_token = os.getenv("NTFY_AUTH_TOKEN")
        if auth_token:
            headers["Authorization"] = f"Bearer {auth_token}"

        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.post(self.url, content=body.encode("utf-8"), headers=headers)
                if resp.status_code >= 400:
                    log.warning("ntfy_send_failed", status=resp.status_code, text=resp.text)
                    return False
                return True
        except Exception as e:
            log.warning("ntfy_send_exception", error=str(e))
            return False

    async def send_image(
        self,
        image_path: str | Path,
        title: str,
        caption: str = "",
        *,
        urgent: bool = True,
        action_url: str | None = None,
        action_label: str = "Open UPI App",
    ) -> bool:
        p = Path(image_path)
        if not p.exists():
            return False

        headers: dict[str, str] = {
            "Title": _ascii_header(title) or "ShowWatch UPI QR",
            "Filename": p.name,
            "Priority": "5" if urgent else "3",
            "Tags": "rotating_light,ticket" if urgent else "ticket",
        }
        if caption:
            msg = _ascii_header(caption, max_len=400)
            if msg:
                headers["Message"] = msg
        if action_url:
            safe_act_url = _ascii_header(action_url, max_len=1000).replace('"', "")
            safe_act_lbl = (_ascii_header(action_label, max_len=40) or "Open UPI App").replace('"', "")
            if safe_act_url:
                headers["Click"] = safe_act_url
                headers["Actions"] = f'view, "{safe_act_lbl}", "{safe_act_url}", clear=false'

        auth_token = os.getenv("NTFY_AUTH_TOKEN")
        if auth_token:
            headers["Authorization"] = f"Bearer {auth_token}"

        try:
            data = p.read_bytes()
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.put(self.url, content=data, headers=headers)
                if resp.status_code >= 400:
                    log.warning("ntfy_send_image_failed", status=resp.status_code, text=resp.text)
                    return False
                return True
        except Exception as e:
            log.warning("ntfy_send_image_exception", error=str(e))
            return False
