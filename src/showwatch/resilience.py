"""Retry with exponential backoff, and failure artefacts (screenshot + redacted HTML)."""
from __future__ import annotations

import asyncio
import functools
import random
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, TypeVar

from . import paths
from .logging_setup import get_logger
from .redact import redact_html

log = get_logger(__name__)
T = TypeVar("T")


class NoRetry(Exception):
    """Raise (or wrap) to abort retrying immediately."""


class BlockedError(Exception):
    """Site returned 403/429 or a block page."""


class LayoutChangedError(Exception):
    """Expected element not found with any fallback selector."""


def retry_async(
    attempts: int = 3,
    base_delay: float = 2.0,
    max_delay: float = 30.0,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
) -> Callable[[Callable[..., Awaitable[T]]], Callable[..., Awaitable[T]]]:
    """Exponential backoff with jitter. NEVER apply this to the payment click."""
    def deco(fn: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        if getattr(fn, "_no_retry", False):
            raise RuntimeError(f"{fn.__name__} is marked no-retry; refusing to wrap it")

        @functools.wraps(fn)
        async def wrapper(*a: Any, **kw: Any) -> T:
            for i in range(1, attempts + 1):
                try:
                    return await fn(*a, **kw)
                except (NoRetry, BlockedError):
                    raise
                except retry_on as e:
                    if i == attempts:
                        raise
                    delay = min(max_delay, base_delay * 2 ** (i - 1)) * random.uniform(0.8, 1.3)
                    log.warning("retrying", fn=fn.__name__, attempt=i, delay=round(delay, 1), error=repr(e))
                    await asyncio.sleep(delay)
            raise AssertionError("unreachable")
        return wrapper
    return deco


def no_retry(fn: Callable[..., T]) -> Callable[..., T]:
    """Marker: retry_async will refuse to wrap this function."""
    fn._no_retry = True  # type: ignore[attr-defined]
    return fn


async def dump_failure(page: Any, label: str) -> Path | None:
    """Save screenshot + redacted HTML. Never raises."""
    try:
        paths.ensure_dirs()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)[:40]
        base = paths.DUMP_DIR / f"{stamp}-{safe}"
        try:
            await page.screenshot(path=str(base.with_suffix(".png")), full_page=True)
        except Exception as e:  # noqa: BLE001
            log.warning("screenshot_failed", error=repr(e))
        html = await page.content()
        base.with_suffix(".html").write_text(redact_html(html), encoding="utf-8")
        log.info("failure_dumped", path=str(base))
        return base
    except Exception as e:  # noqa: BLE001
        log.warning("dump_failed", error=repr(e))
        return None
