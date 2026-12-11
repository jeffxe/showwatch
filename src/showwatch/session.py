"""Login state detection and human-in-the-loop pauses (login, CAPTCHA)."""
from __future__ import annotations

import asyncio
import re
from typing import Any, Awaitable, Callable

from playwright.async_api import Page

from . import paths
from .browser import first_visible
from .logging_setup import get_logger
from .selectors import Selectors

log = get_logger(__name__)

Alert = Callable[[str, str], Awaitable[Any]]


async def is_logged_in(page: Page, sel: Selectors) -> bool | None:
    """True/False when a marker is found, None if undetermined."""
    if await first_visible(page, sel.get("session.logged_in_marker")):
        return True
    if await first_visible(page, sel.get("session.logged_out_marker")):
        return False
    return None


async def wait_for_human(check: Callable[[], Awaitable[bool]], alert: Alert, title: str, body: str,
                         timeout_s: int = 900, every_s: int = 10) -> bool:
    """Alert once, then poll `check` until it returns True, the timeout passes, or STOP is requested.
    The tool never interacts with the page while waiting."""
    await alert(title, body)
    waited = 0
    while waited < timeout_s:
        if paths.STOP_FILE.exists():
            return False
        if await check():
            log.info("human_step_done", step=title)
            return True
        await asyncio.sleep(every_s)
        waited += every_s
    log.warning("human_step_timeout", step=title)
    return False


async def ensure_logged_in(page: Page, sel: Selectors, alert: Alert, timeout_s: int = 900) -> bool:
    state = await is_logged_in(page, sel)
    if state is True:
        return True
    if state is None:
        log.warning("login_state_unknown")  # selectors may be stale; treat as logged-out to be safe

    async def check() -> bool:
        return (await is_logged_in(page, sel)) is True

    return await wait_for_human(
        check, alert, "ShowWatch: login needed",
        "You're logged out of BookMyShow. Log in manually in the ShowWatch browser window; "
        "I'll continue automatically.", timeout_s)


async def wait_out_captcha(page: Page, sel: Selectors, alert: Alert, timeout_s: int = 900) -> bool:
    async def check() -> bool:
        return await first_visible(page, sel.get("session.captcha_marker")) is None

    return await wait_for_human(
        check, alert, "ShowWatch: verification needed",
        "BookMyShow is showing a verification challenge. Please complete it yourself in the "
        "browser window. ShowWatch will not touch it.", timeout_s)


async def check_my_bookings(page: Page, movie_name: str) -> tuple[bool, str | None]:
    """Check BookMyShow 'My Profile / Your Orders' for an existing booking for movie_name."""
    try:
        await page.goto("https://in.bookmyshow.com/my-profile/your-orders", wait_until="domcontentloaded", timeout=15000)
        await asyncio.sleep(2.0)
        content = await page.content()
        norm_movie = re.sub(r"[^a-z0-9]+", " ", movie_name.lower()).strip()
        norm_content = re.sub(r"[^a-z0-9]+", " ", content.lower()).strip()
        if norm_movie and norm_movie in norm_content:
            m = re.search(r"Booking\s*ID\s*[:#-]?\s*([A-Za-z0-9]+)", content, re.IGNORECASE)
            b_id = m.group(1) if m else "Confirmed"
            return True, b_id
        return False, None
    except Exception as e:
        log.warning("check_my_bookings_error", error=str(e))
        return False, None
