"""Fallback notifier used before notifications are configured: logs only."""
from __future__ import annotations

from typing import Any

from .logging_setup import get_logger

log = get_logger(__name__)


class NullNotifier:
    async def send(self, title: str, body: str, *, urgent: bool = False, url: str | None = None) -> dict:
        log.info("notify", title=title, body=body, urgent=urgent, url=url)
        return {"log": True}

    async def send_match(self, matches: list[Any]) -> dict[str, bool]:
        for m in matches:
            log.info("match", show=m.summary(), url=m.show.url)
        return {"log": True}
