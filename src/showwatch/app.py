"""Top-level orchestration for `run` and `dry-run`."""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
import sys
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator

import typer

from . import paths
from .config import Config
from .logging_setup import get_logger
from .matcher import rank_matches
from .models import FailureCode
from .parser import find_movie_links, parse_showtimes
from .resilience import BlockedError
from .selectors import load_selectors
from .store import Store
from .watcher import PollOutcome, StopRequested, TooManyBlocks, Watcher

log = get_logger(__name__)


# ------------------------------------------------------------------ printing
def print_outcome(o: PollOutcome, verbose: bool = True) -> None:
    p = o.page
    typer.echo(f"\n=== {p.requested_date:%a %d %b %Y} | booking open: {p.booking_open} | source: {p.source} "
               f"| shows: {len(p.shows)} ===")
    for n in p.notes:
        typer.echo(f"  note: {n}")
    if o.changes:
        typer.echo("  changes:")
        for c in o.changes:
            typer.echo(f"    - {c.kind.value}: {c.show_key} {c.old_status or ''} -> {c.new_status or ''} {c.detail}")
    typer.echo(f"  MATCHES ({len(o.matches)}):")
    for m in o.matches:
        typer.echo(f"    * {m.summary()}")
        if m.show.url:
            typer.echo(f"      {m.show.url}")
    if verbose and o.rejections:
        typer.echo(f"  rejected ({len(o.rejections)}):")
        for r in o.rejections:
            typer.echo(f"    - {r.show.label()}  <- {r.reason}")


# ------------------------------------------------------------------ dry run
def run_dry(cfg: Config, *, once: bool = True, html_file: Path | None = None, on_date: date | None = None,
            list_movies: bool = False) -> None:
    sel = load_selectors()
    if html_file:
        html = Path(html_file).read_text(encoding="utf-8", errors="replace")
        if list_movies:
            for title, slug, code in find_movie_links(html, cfg.city, sel):
                typer.echo(f"{code}  {slug:<40} {title}")
            return
        d = on_date or cfg.dates[0]
        page = parse_showtimes(html, d, sel=sel)
        matches, rejects = rank_matches(page.shows, cfg)
        print_outcome(PollOutcome(page=page, matches=matches, rejections=rejects))
        return
    asyncio.run(_dry_live(cfg, once=once, list_movies=list_movies))


async def _dry_live(cfg: Config, *, once: bool, list_movies: bool) -> None:
    from .browser import BrowserSession

    sel = load_selectors()
    store = Store(":memory:")  # dry-run never mutates persistent state
    async with BrowserSession(sel) as bs:
        if list_movies:
            page = await bs.fetch(sel.url("city_movies", city=cfg.city))
            links = find_movie_links(page.html, cfg.city, sel)
            typer.echo(f"{len(links)} movies found on {page.final_url}")
            for title, slug, code in links:
                typer.echo(f"  {code}  {slug:<40} {title}")
            return
        w = Watcher(cfg, store, bs, sel=sel, save_pages=True)
        while True:
            try:
                slug, code = await w.resolve_movie()
                typer.echo(f"Movie: {cfg.movie.name} -> slug={slug} event_code={code}")
                for o in await w.poll_once(persist=True):
                    print_outcome(o)
            except (StopRequested, TooManyBlocks) as e:
                typer.echo(f"Stopping: {e}")
                return
            except BlockedError as e:
                typer.echo(f"Blocked: {e}; backing off.")
            except LookupError as e:
                typer.echo(str(e))
                return
            if once:
                typer.echo(f"\nRaw pages saved (redacted) under {paths.DUMP_DIR} for selector tuning.")
                return
            await w.sleep_interruptible(w.next_delay())


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_AWAYMODE_REQUIRED = 0x00000040


@contextmanager
def keep_awake() -> Iterator[None]:
    """Prevent Windows system sleep while watching; safe no-op on non-Windows platforms."""
    engaged = False
    if sys.platform == "win32" and hasattr(ctypes, "windll"):
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(
                ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED
            )
            engaged = True
            log.info("keep_awake_engaged")
        except Exception as e:
            log.warning("keep_awake_error", error=str(e))
    try:
        yield
    finally:
        if engaged and sys.platform == "win32" and hasattr(ctypes, "windll"):
            try:
                ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
                log.info("keep_awake_released")
            except Exception as e:
                log.warning("keep_awake_release_error", error=str(e))


# ------------------------------------------------------------------ full run
def run_watch(cfg: Config, store: Store, *, dry_run: bool = False, rehearsal: bool = False) -> None:
    import time
    with keep_awake():
        while not paths.STOP_FILE.exists() and not store.halted() and not store.pay_lock_held():
            try:
                asyncio.run(_run_live(cfg, store, rehearsal=rehearsal))
                break
            except StopRequested:
                break
            except Exception as e:
                err_str = str(e).lower()
                if "targetclosederror" in type(e).__name__.lower() or "browser has been closed" in err_str or "target page, context or browser has been closed" in err_str:
                    log.warning("browser_closed_or_crashed_restarting_session", error=str(e))
                    time.sleep(3.0)
                    continue
                raise


async def _run_live(cfg: Config, store: Store, rehearsal: bool = False) -> None:
    from .browser import BrowserSession
    from .session import is_logged_in, wait_out_captcha

    sel = load_selectors()
    notifier = _build_notifier(cfg)
    run_id = store.start_run("rehearsal" if rehearsal else "run")
    outcome = "stopped"

    if store.pay_lock_held():
        outcome = "pay_lock_held"
        if not store.halted():
            store.halt(FailureCode.PAY_LOCK_HELD)
        store.set_booking_state("PAYMENT_REQUESTED", failure_code=FailureCode.PAY_LOCK_HELD)
        log.warning("pay_lock_held_on_startup_halting", failure_code=FailureCode.PAY_LOCK_HELD.value)
        await notifier.send(
            "ShowWatch Halted: Payment Lock Active",
            "ShowWatch restarted while a previous payment lock was still held. "
            "Verify your BookMyShow bookings before running 'showwatch run --reset'.",
            urgent=True,
        )
        store.end_run(run_id, outcome)
        log.info("run_ended", outcome=outcome)
        return

    async def alert(title: str, body: str) -> None:
        await notifier.send(title, body)

    heartbeat_interval_s = max(60, cfg.notify.heartbeat_hours * 3600)
    last_heartbeat_time = asyncio.get_running_loop().time()
    store.set("last_heartbeat", datetime.now().isoformat(timespec="seconds"))

    try:
        async with BrowserSession(sel) as bs:
            page = bs.page
            assert page is not None
            store.set_booking_state("WATCHING", movie=cfg.movie.name, city=cfg.city, pid=os.getpid(), rehearsal=rehearsal)
            w = Watcher(cfg, store, bs, sel=sel, alert=alert,
                        on_captcha=lambda: wait_out_captcha(page, sel, alert))
            await w.resolve_movie()
            startup_notified = False
            last_total_shows = 0
            has_contact_fallback = bool(os.getenv("BMS_EMAIL") and os.getenv("BMS_PHONE"))
            fmt_label = ", ".join(cfg.movie.allowed_formats)
            dates_label = ", ".join(str(d) for d in cfg.dates)
            window_label = f"{cfg.time_window.start.strftime('%H:%M')} - {cfg.time_window.end.strftime('%H:%M')}"

            while True:
                # Periodic hourly heartbeat & login check
                now_mono = asyncio.get_running_loop().time()
                if now_mono - last_heartbeat_time >= heartbeat_interval_s:
                    last_heartbeat_time = now_mono
                    now_iso = datetime.now().isoformat(timespec="seconds")
                    store.set("last_heartbeat", now_iso)
                    store.log_event("heartbeat", ts=now_iso)

                    auth_note = "Ready"
                    try:
                        logged_in = await is_logged_in(page, sel)
                        store.set("last_login_check", json.dumps({"ts": now_iso, "logged_in": logged_in or has_contact_fallback}))
                        if logged_in:
                            auth_note = "BookMyShow session active"
                        elif has_contact_fallback:
                            auth_note = "Auto-contact checkout ready"
                        else:
                            auth_note = "Session expired (run showwatch login)"
                            log.warning("bookmyshow_session_expired", failure_code=FailureCode.SESSION_EXPIRED.value)
                            store.log_event("failure", failure_code=FailureCode.SESSION_EXPIRED.value)
                            await notifier.send(
                                "ShowWatch: Session Expired",
                                "Your BookMyShow login session has expired! Please run 'showwatch login' to re-authenticate.",
                                urgent=True,
                            )
                    except Exception as e:
                        log.warning("login_check_failed", error=str(e))

                    hb_msg = (
                        f"Actively watching {cfg.movie.name} ({fmt_label}) in {cfg.city}.\n"
                        f"Date & Window: {dates_label} ({window_label})\n"
                        f"Priority: {', '.join(cfg.theatres[:2])}\n"
                        f"Shows currently listed: {last_total_shows} | Checkout: {auth_note}"
                    )
                    await notifier.send("ShowWatch Heartbeat", hb_msg, urgent=False)

                wait = w.seconds_until_active()
                if wait:
                    log.info("outside_active_hours", sleep_s=int(wait))
                    await w.sleep_interruptible(wait)
                try:
                    outcomes = await w.poll_once()
                except BlockedError:
                    await w.sleep_interruptible(w.next_delay())
                    continue

                store.set("last_heartbeat", datetime.now().isoformat(timespec="seconds"))
                last_total_shows = sum(len(o.page.shows) for o in outcomes)
                if not startup_notified:
                    startup_notified = True
                    start_msg = (
                        f"Movie: {cfg.movie.name} ({cfg.movie.language or 'Any'} | {fmt_label})\n"
                        f"Date & Window: {dates_label} ({window_label})\n"
                        f"Priority: {', '.join(cfg.theatres[:2])}\n"
                        f"Seats: {cfg.seats.count} contiguous (Max Rs.{int(cfg.max_price_per_ticket)}/tkt)\n"
                        f"Live Status: {last_total_shows} show(s) currently listed on BookMyShow"
                    )
                    await notifier.send("ShowWatch Connected & Watching", start_msg, urgent=False)

                fresh = w.new_alertable(outcomes)
                if fresh:
                    await notifier.send_match(fresh)
                    w.mark_alerted(fresh)
                    store.log_event("alert", shows=[m.show.key for m in fresh])
                    if cfg.assist.enabled or rehearsal:
                        store.set_booking_state("MATCHED", show=fresh[0].show.key, venue=fresh[0].show.venue)
                        result = await _assist(cfg, store, bs, fresh, notifier, run_id, rehearsal=rehearsal)
                        if result == "qr_expired_retry":
                            log.info("qr_expired_retrying_after_cooldown")
                            store.set_booking_state("WATCHING")
                            await w.sleep_interruptible(45.0)
                            continue
                        if result is not None and result != "seats_unmet":
                            outcome = result
                            return
                        elif result == "seats_unmet":
                            log.info("assist_seats_unmet_continuing_watch")
                            store.set_booking_state("WATCHING")
                else:
                    added_changes = [
                        c for o in outcomes for c in o.changes
                        if getattr(c.kind, "value", str(c.kind)) in ("new_show", "booking_opened")
                    ]
                    if added_changes and startup_notified:
                        venues_added = sorted({c.show_key.split("|")[0].upper() for c in added_changes})
                        await notifier.send(
                            f"ShowWatch Update: +{len(added_changes)} New Show(s)",
                            f"{len(added_changes)} new showtime(s) just appeared for {cfg.movie.name} on {dates_label} "
                            f"(codes: {', '.join(venues_added[:5])}; total listed: {last_total_shows}). "
                            f"Still watching for {', '.join(cfg.theatres[:2])}.",
                            urgent=False,
                        )
                await w.sleep_interruptible(w.next_delay())
    except StopRequested:
        outcome = "stop_requested"
        store.set_booking_state("IDLE", reason="stop_requested")
    except TooManyBlocks as e:
        outcome = FailureCode.RATE_LIMITED.value
        store.halt(FailureCode.RATE_LIMITED)
        store.set_booking_state("FAILED", reason=FailureCode.RATE_LIMITED.value, failure_code=FailureCode.RATE_LIMITED)
        log.error("stopped_too_many_blocks", failure_code=FailureCode.RATE_LIMITED.value, error=str(e))
        await notifier.send("ShowWatch stopped", f"Repeatedly blocked by the site: {e}. Not retrying.", urgent=True)
    except Exception as e:  # noqa: BLE001
        outcome = f"error: {e!r}"
        store.set_booking_state("FAILED", reason=repr(e), failure_code=FailureCode.UNEXPECTED_ERROR)
        log.exception("run_failed", failure_code=FailureCode.UNEXPECTED_ERROR.value)
        await notifier.send("ShowWatch crashed", repr(e), urgent=True)
        raise
    finally:
        store.end_run(run_id, outcome)
        log.info("run_ended", outcome=outcome)


def _build_notifier(cfg: Config) -> Any:
    try:
        from .notify.base import build_notifier
        return build_notifier(cfg)
    except ImportError:
        from .notify_null import NullNotifier
        return NullNotifier()


async def _assist(
    cfg: Config,
    store: Store,
    bs: Any,
    matches: list[Any],
    notifier: Any,
    run_id: int,
    rehearsal: bool = False,
) -> str | None:
    """Returns a terminal outcome string to stop the run, or None to keep watching."""
    try:
        from .assist.flow import assist_and_pay
    except ImportError:
        log.info("assist_not_implemented")
        return None
    return await assist_and_pay(cfg, store, bs, matches, notifier, run_id, rehearsal=rehearsal)
