"""Single persistent, headed Chromium session (no stealth, no UA changes)."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Any

from playwright.async_api import BrowserContext, Page, async_playwright

from . import paths
from .logging_setup import get_logger
from .resilience import BlockedError
from .selectors import Selectors, load_selectors

log = get_logger(__name__)


@dataclass
class Fetched:
    status: int | None
    html: str
    final_url: str


async def first_visible(page: Page, selectors: list[str], timeout_ms: int = 800) -> str | None:
    """Return the first selector that is visible on the page, else None."""
    for css in selectors:
        try:
            loc = page.locator(css).first
            if await loc.count() and await loc.is_visible(timeout=timeout_ms):
                return css
        except Exception:  # invalid selector for this engine, detached frame, etc.
            continue
    return None


async def find_locator(page: Page, selectors: list[str], timeout_ms: int = 5000) -> tuple[Any, str | None]:
    """Wait up to timeout for any fallback selector; return (locator, selector) or (None, None)."""
    deadline = asyncio.get_running_loop().time() + timeout_ms / 1000
    while True:
        for css in selectors:
            try:
                loc = page.locator(css).first
                if await loc.count() and await loc.is_visible():
                    return loc, css
            except Exception:
                continue
        if asyncio.get_running_loop().time() >= deadline:
            return None, None
        await asyncio.sleep(0.25)


def _cleanup_stale_profile_locks() -> None:
    """Ensure lock files are cleaned up."""
    for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        lock_file = paths.PROFILE_DIR / lock_name
        try:
            lock_file.unlink(missing_ok=True)
        except Exception:
            pass


def _force_kill_orphaned_chrome() -> None:
    if sys.platform == "win32":
        try:
            cmd = (
                f'Get-CimInstance Win32_Process | '
                f'Where-Object {{ $_.CommandLine -like "*{paths.PROFILE_DIR}*" -and $_.ProcessId -ne {os.getpid()} }} | '
                f'ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}'
            )
            subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, timeout=5)
        except Exception:
            pass


class BrowserSession:
    """Async context manager owning the one and only browser context."""

    def __init__(self, sel: Selectors | None = None, headless: bool = False):
        self.sel = sel or load_selectors()
        self.headless = headless
        self._pw: Any = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None

    async def __aenter__(self) -> "BrowserSession":
        paths.ensure_dirs()
        _cleanup_stale_profile_locks()
        self._pw = await async_playwright().start()

        async def _launch() -> BrowserContext:
            ctx: BrowserContext = await self._pw.chromium.launch_persistent_context(
                user_data_dir=str(paths.PROFILE_DIR),
                channel="chrome",
                headless=self.headless,
                viewport={"width": 1366, "height": 900},
                locale="en-IN",
                timezone_id="Asia/Kolkata",
                ignore_default_args=["--enable-automation"],
                args=["--disable-blink-features=AutomationControlled"],
            )
            return ctx

        try:
            self.context = await _launch()
        except Exception as e:
            if "existing browser session" in str(e).lower() or "in use" in str(e).lower():
                log.warning("profile_locked_retrying_after_cleanup")
                _force_kill_orphaned_chrome()
                _cleanup_stale_profile_locks()
                await asyncio.sleep(1.0)
                self.context = await _launch()
            else:
                raise

        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        try:
            if self.context:
                await self.context.close()
        finally:
            if self._pw:
                await self._pw.stop()

    async def fetch(self, url: str, settle_ms: int = 6000) -> Fetched:
        assert self.page is not None
        resp = await self.page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        status = resp.status if resp else None
        try:
            await self.page.wait_for_load_state("networkidle", timeout=settle_ms)
        except Exception:
            pass  # SPAs often never go fully idle; content is usually there anyway
        if await self.captcha_present():
            # Return so watcher can trigger on_captcha human resolution
            return Fetched(status=status, html=await self.page.content(), final_url=self.page.url)
        if status in (403, 429):
            raise BlockedError(f"HTTP {status} for {url}")
        if await first_visible(self.page, self.sel.get("session.block_marker")):
            raise BlockedError(f"block page shown for {url}")
        return Fetched(status=status, html=await self.page.content(), final_url=self.page.url)

    async def captcha_present(self) -> bool:
        assert self.page is not None
        return await first_visible(self.page, self.sel.get("session.captcha_marker")) is not None


async def _interactive_login() -> bool:
    from .session import is_logged_in

    sel = load_selectors()
    logged_in = False
    notified = False
    async with BrowserSession(sel) as bs:
        assert bs.page is not None
        await bs.page.goto(sel.url("base"), wait_until="domcontentloaded", timeout=45_000)
        print("\nA browser window is open. Log in to BookMyShow there (OTP etc. is entered by you).")
        print("The session is saved in data/profile. Close the browser window when done.\n")
        closed = asyncio.Event()
        bs.context.on("close", lambda *_: closed.set())  # type: ignore[union-attr]
        bs.page.on("close", lambda *_: closed.set())
        while not closed.is_set():
            try:
                state = await is_logged_in(bs.page, sel)
                if state is True:
                    logged_in = True
                    if not notified:
                        print("Login detected! Close the browser window to save and finish.")
                        notified = True
            except Exception:
                break
            try:
                await asyncio.wait_for(closed.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
    return logged_in


def interactive_login() -> bool:
    return asyncio.run(_interactive_login())
