"""Notification dispatching: Telegram + Desktop + ntfy.sh notification fallback."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Protocol

from ..config import Config
from ..logging_setup import get_logger
from ..matcher import Match

log = get_logger(__name__)


class Notifier(Protocol):
    async def send(self, title: str, body: str, *, urgent: bool = False, url: str | None = None) -> bool:
        ...


class CompositeNotifier:
    def __init__(self, notifiers: list[tuple[str, Notifier]]):
        self.notifiers = notifiers

    async def send(
        self,
        title: str,
        body: str,
        *,
        urgent: bool = False,
        url: str | None = None,
        action_url: str | None = None,
        action_label: str = "Open UPI App",
    ) -> dict[str, bool]:
        results: dict[str, bool] = {}
        for name, notifier in self.notifiers:
            try:
                if action_url is not None and name == "ntfy":
                    from .ntfy import NtfyNotifier

                    if isinstance(notifier, NtfyNotifier):
                        ok = await notifier.send(
                            title,
                            body,
                            urgent=urgent,
                            url=url,
                            action_url=action_url,
                            action_label=action_label,
                        )
                    else:
                        ok = await notifier.send(title, body, urgent=urgent, url=url)
                else:
                    ok = await notifier.send(title, body, urgent=urgent, url=url)
                results[name] = bool(ok)
            except Exception as e:
                log.warning("notification_failed", notifier=name, error=repr(e))
                results[name] = False
        return results

    def send_sync(self, title: str, body: str, *, urgent: bool = False, url: str | None = None) -> dict[str, bool]:
        return asyncio.run(self.send(title, body, urgent=urgent, url=url))

    async def send_image(
        self,
        image_path: str | Path,
        title: str,
        caption: str = "",
        *,
        urgent: bool = True,
        action_url: str | None = None,
        action_label: str = "Open UPI App",
    ) -> dict[str, bool]:
        results: dict[str, bool] = {}
        for name, notifier in self.notifiers:
            if not hasattr(notifier, "send_image"):
                continue
            try:
                if action_url is not None:
                    ok = await notifier.send_image(
                        image_path,
                        title,
                        caption,
                        urgent=urgent,
                        action_url=action_url,
                        action_label=action_label,
                    )
                else:
                    ok = await notifier.send_image(image_path, title, caption, urgent=urgent)
                results[name] = bool(ok)
            except Exception as e:
                log.warning("notification_image_failed", notifier=name, error=repr(e))
                results[name] = False
        return results

    async def wait_for_pay_veto(self, summary_text: str, veto_seconds: int = 15) -> str:
        """Poll Telegram for payment cancellation during veto window."""
        for name, notifier in self.notifiers:
            if name == "telegram" and hasattr(notifier, "send_veto_prompt"):
                res: str = await notifier.send_veto_prompt(summary_text, veto_seconds)
                return res
        # Fallback if no interactive telegram
        await asyncio.sleep(min(veto_seconds, 2))
        return "timeout"

    async def send_match(self, matches: list[Match]) -> dict[str, bool]:
        if not matches:
            return {}
        top = matches[0]
        title = f"🎬 {top.show.venue}: {top.show.show_time.strftime('%I:%M %p')}"
        lines = [f"Found {len(matches)} matching show(s):"]
        for m in matches[:5]:
            tiers = ", ".join(f"{t.name} (Rs {t.price:.0f})" for t in m.eligible_tiers) or "price n/a"
            lines.append(f"• #{m.theatre_rank + 1} {m.show.venue}")
            lines.append(f"  🕒 {m.show.show_date.strftime('%a, %d %b')} at {m.show.show_time.strftime('%I:%M %p')}")
            lines.append(f"  🎟️ {tiers} [{m.show.status.value}]")
            if m.show.url:
                lines.append(f"  🔗 {m.show.url}")
            lines.append("")
        body = "\n".join(lines).strip()
        return await self.send(title, body, urgent=True, url=top.show.url)


def build_notifier(cfg: Config) -> CompositeNotifier:
    notifiers: list[tuple[str, Notifier]] = []
    if cfg.notify.telegram:
        from .telegram import TelegramNotifier
        t = TelegramNotifier.from_env()
        if t:
            notifiers.append(("telegram", t))
        else:
            log.warning("telegram_credentials_missing", msg="TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set in .env")
    if cfg.notify.desktop:
        from .desktop import DesktopNotifier
        notifiers.append(("desktop", DesktopNotifier()))
    if cfg.notify.ntfy:
        from .ntfy import NtfyNotifier
        n = NtfyNotifier.from_env()
        if n:
            notifiers.append(("ntfy", n))
    if cfg.notify.whatsapp:
        from .whatsapp import WhatsAppNotifier
        w = WhatsAppNotifier.from_env()
        if w:
            notifiers.append(("whatsapp", w))
    return CompositeNotifier(notifiers)
