"""Read-only movie page canary check with structured failure codes and alerts."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .config import Config
from .logging_setup import get_logger
from .models import FailureCode
from .notify.base import build_notifier
from .parser import extract_embedded_json, parse_showtimes
from .resilience import BlockedError
from .selectors import Selectors, load_selectors
from .store import Store
from .watcher import Watcher

log = get_logger(__name__)

REQUIRED_SELECTOR_KEYS: tuple[str, ...] = (
    "urls.base",
    "urls.city_movies",
    "urls.showtimes",
    "urls.booktickets",
    "urls.movie_link_regex",
    "showtimes.embedded_state_script",
    "showtimes.embedded_state_globals",
    "showtimes.venue_block",
    "showtimes.venue_name",
    "showtimes.showtime_item",
    "showtimes.showtime_time",
    "seat_flow.seat_layout",
    "seat_flow.pay_button_on_layout",
    "summary.container",
    "summary.total",
    "payment.upi_option",
    "payment.pay_button",
    "confirmation.success",
    "confirmation.failure",
)


@dataclass
class CanaryResult:
    ok: bool
    shows_count: int = 0
    source: str = "none"
    failure_code: FailureCode | None = None
    missing_selectors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    alert_sent: bool = False


def validate_required_selectors(sel: Selectors) -> list[str]:
    """Return any required selector keys that are missing or malformed in `sel`."""
    missing: list[str] = []
    for key in REQUIRED_SELECTOR_KEYS:
        try:
            vals = sel.get(key)
            if not vals:
                missing.append(key)
        except (KeyError, ValueError):
            missing.append(key)
    return missing


def _probe_page_selectors(html: str, sel: Selectors) -> tuple[bool, list[str]]:
    """Verify whether the page resolves either embedded JSON state or DOM showtime selectors."""
    blobs = extract_embedded_json(html, sel)
    if blobs:
        return True, []

    tree = HTMLParser(html)
    unresolved: list[str] = []

    venue_nodes = []
    for css in sel.get("showtimes.venue_block"):
        try:
            found = tree.css(css)
        except Exception:
            continue
        if found:
            venue_nodes = found
            break

    if not venue_nodes:
        unresolved.extend(["showtimes.embedded_state_script", "showtimes.venue_block"])
        return False, unresolved

    has_venue_name = False
    has_showtime_item = False
    has_showtime_time = False
    for vb in venue_nodes:
        for css in sel.get("showtimes.venue_name"):
            try:
                if vb.css_first(css) is not None or vb.attributes.get("data-name"):
                    has_venue_name = True
                    break
            except Exception:
                continue
        for css in sel.get("showtimes.showtime_item"):
            try:
                pills = vb.css(css)
            except Exception:
                continue
            if pills:
                has_showtime_item = True
                for pill in pills:
                    for t_css in sel.get("showtimes.showtime_time"):
                        try:
                            if pill.css_first(t_css) is not None or pill.attributes.get("data-display-showtime"):
                                has_showtime_time = True
                                break
                        except Exception:
                            continue
                break

    if not has_venue_name:
        unresolved.append("showtimes.venue_name")
    if not has_showtime_item:
        unresolved.append("showtimes.showtime_item")
    if has_showtime_item and not has_showtime_time:
        unresolved.append("showtimes.showtime_time")

    return len(unresolved) == 0, unresolved


async def run_canary_async(
    cfg: Config,
    *,
    html: str | None = None,
    on_date: date | None = None,
    final_url: str | None = None,
    sel: Selectors | None = None,
    selectors_path: str | Path | None = None,
    fetcher: Any | None = None,
    notifier: Any | None = None,
) -> CanaryResult:
    """Execute a strictly read-only canary parse and alert via `notifier` on failure."""
    active_notifier = notifier if notifier is not None else build_notifier(cfg)
    target_date = on_date or cfg.dates[0]

    # 1. Load & validate selector registry
    if sel is None:
        try:
            sel = load_selectors(str(selectors_path)) if selectors_path else load_selectors()
        except (ValueError, FileNotFoundError, KeyError) as e:
            code = FailureCode.SELECTOR_MISSING
            log.error("canary_selectors_invalid", failure_code=code.value, error=str(e))
            await active_notifier.send(
                f"ShowWatch Canary Failed ({code.value})",
                f"Canary could not load selectors.yaml: {e}",
                urgent=True,
            )
            return CanaryResult(
                ok=False,
                failure_code=code,
                missing_selectors=["selectors.yaml"],
                notes=[str(e)],
                alert_sent=True,
            )

    missing_keys = validate_required_selectors(sel)
    if missing_keys:
        code = FailureCode.SELECTOR_MISSING
        log.error("canary_required_selectors_missing", failure_code=code.value, missing=missing_keys)
        await active_notifier.send(
            f"ShowWatch Canary Failed ({code.value})",
            f"Required selector keys missing/invalid in selectors.yaml: {', '.join(missing_keys)}",
            urgent=True,
        )
        return CanaryResult(
            ok=False,
            failure_code=code,
            missing_selectors=missing_keys,
            notes=[f"Missing selector keys: {', '.join(missing_keys)}"],
            alert_sent=True,
        )

    # 2. Acquire HTML (offline fixture text, injected fetcher, or read-only BrowserSession)
    if html is None:
        try:
            mem_store = Store(":memory:")
            if fetcher is not None:
                w = Watcher(cfg, mem_store, fetcher, sel=sel, save_pages=False)
                await w.resolve_movie()
                urls = w.showtime_urls(target_date)
                fetched = await fetcher.fetch(urls[0])
                html = fetched.html
                final_url = fetched.final_url
            else:
                from .browser import BrowserSession

                async with BrowserSession(sel) as bs:
                    w = Watcher(cfg, mem_store, bs, sel=sel, save_pages=False)
                    await w.resolve_movie()
                    urls = w.showtime_urls(target_date)
                    fetched = await bs.fetch(urls[0])
                    html = fetched.html
                    final_url = fetched.final_url
        except BlockedError as e:
            code = FailureCode.RATE_LIMITED
            log.warning("canary_rate_limited", failure_code=code.value, error=str(e))
            await active_notifier.send(
                f"ShowWatch Canary Failed ({code.value})",
                f"BookMyShow blocked or rate-limited the canary check: {e}",
                urgent=True,
            )
            return CanaryResult(ok=False, failure_code=code, notes=[str(e)], alert_sent=True)
        except LookupError as e:
            code = FailureCode.SELECTOR_MISSING
            log.warning("canary_movie_lookup_failed", failure_code=code.value, error=str(e))
            await active_notifier.send(
                f"ShowWatch Canary Failed ({code.value})",
                f"Movie lookup failed on city listing page: {e}",
                urgent=True,
            )
            return CanaryResult(ok=False, failure_code=code, notes=[str(e)], alert_sent=True)

    # 3. Probe selectors & parse showtimes (pure, read-only)
    selectors_resolved, unresolved_page_sels = _probe_page_selectors(html, sel)
    parsed = parse_showtimes(html, target_date, final_url=final_url, sel=sel)
    redirected = any("redirected away" in n for n in parsed.notes)

    if len(parsed.shows) == 0:
        if not selectors_resolved and not redirected:
            code = FailureCode.SELECTOR_MISSING
            log.warning(
                "canary_page_selectors_unresolved",
                failure_code=code.value,
                unresolved=unresolved_page_sels,
            )
            await active_notifier.send(
                f"ShowWatch Canary Failed ({code.value})",
                f"Canary failed for {cfg.movie.name} ({target_date}): required page selectors did not resolve "
                f"({', '.join(unresolved_page_sels)}). BookMyShow layout may have changed.",
                urgent=True,
            )
            return CanaryResult(
                ok=False,
                shows_count=0,
                source=parsed.source,
                failure_code=code,
                missing_selectors=unresolved_page_sels,
                notes=parsed.notes,
                alert_sent=True,
            )

        code = FailureCode.CANARY_ZERO_SHOWS
        log.warning("canary_zero_shows_found", failure_code=code.value, date=str(target_date), notes=parsed.notes)
        await active_notifier.send(
            f"ShowWatch Canary Alert ({code.value})",
            f"Canary parsed 0 shows for {cfg.movie.name} on {target_date} "
            f"(source={parsed.source}; notes={'; '.join(parsed.notes) or 'none'}).",
            urgent=True,
        )
        return CanaryResult(
            ok=False,
            shows_count=0,
            source=parsed.source,
            failure_code=code,
            notes=parsed.notes,
            alert_sent=True,
        )

    log.info("canary_ok", shows=len(parsed.shows), source=parsed.source, date=str(target_date))
    return CanaryResult(
        ok=True,
        shows_count=len(parsed.shows),
        source=parsed.source,
        failure_code=None,
        notes=parsed.notes,
        alert_sent=False,
    )


def run_canary(
    cfg: Config,
    *,
    html_file: Path | None = None,
    on_date: date | None = None,
    selectors_path: Path | None = None,
) -> CanaryResult:
    html_text = Path(html_file).read_text(encoding="utf-8", errors="replace") if html_file else None
    return asyncio.run(
        run_canary_async(
            cfg,
            html=html_text,
            on_date=on_date,
            selectors_path=selectors_path,
        )
    )
