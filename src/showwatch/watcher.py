"""Polling loop: jittered interval, active hours, back-off on blocks, STOP file."""
from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable, Protocol

from . import paths
from .config import Config
from .differ import Change, diff
from .logging_setup import get_logger
from .matcher import Match, Rejection, rank_matches
from .models import FailureCode, PageResult
from .parser import find_movie_links, match_movie, parse_showtimes
from .redact import redact_html
from .resilience import BlockedError, retry_async
from .selectors import Selectors, load_selectors
from .store import Store

log = get_logger(__name__)

MAX_CONSECUTIVE_BLOCKS = 3
MAX_BACKOFF_S = 30 * 60


class Fetcher(Protocol):
    async def fetch(self, url: str) -> Any: ...      # returns object with .status .html .final_url
    async def captcha_present(self) -> bool: ...


class StopRequested(Exception):
    pass


class TooManyBlocks(Exception):
    pass


@dataclass
class PollOutcome:
    page: PageResult
    changes: list[Change] = field(default_factory=list)
    matches: list[Match] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)


class Watcher:
    def __init__(self, cfg: Config, store: Store, fetcher: Fetcher, *, sel: Selectors | None = None,
                 alert: Callable[[str, str], Awaitable[Any]] | None = None,
                 on_captcha: Callable[[], Awaitable[bool]] | None = None,
                 save_pages: bool = False):
        self.cfg = cfg
        self.store = store
        self.fetcher = fetcher
        self.sel = sel or load_selectors()
        self.alert = alert
        self.on_captcha = on_captcha
        self.save_pages = save_pages
        self.consecutive_blocks = 0
        self.slug: str | None = cfg.movie.slug
        self.event_code: str | None = cfg.movie.event_code

    # ------------------------------------------------------------ movie lookup
    async def resolve_movie(self) -> tuple[str, str]:
        if self.slug and self.event_code:
            return self.slug, self.event_code
        cache_key = f"movie:{self.cfg.city}:{self.cfg.movie.name.lower()}:{self.cfg.movie.format}"
        cached = self.store.get(cache_key)
        if cached and not self.event_code:
            self.slug, self.event_code = cached.split("|")
            return self.slug, self.event_code
        page = await self._fetch(self.sel.url("city_movies", city=self.cfg.city))
        links = find_movie_links(page.html, self.cfg.city, self.sel)
        self._maybe_save("city-movies", page.html)
        hit = match_movie(links, self.cfg.movie.name)
        if not hit:
            raise LookupError(
                f"'{self.cfg.movie.name}' not found among {len(links)} movies on the {self.cfg.city} page. "
                "Set movie.slug and movie.event_code in config.yaml (copy them from the movie's BookMyShow URL).")
        _, slug, code = hit
        self.slug = self.slug or slug
        self.event_code = self.event_code or code
        self.store.set(cache_key, f"{self.slug}|{self.event_code}")
        log.info("movie_resolved", slug=self.slug, event_code=self.event_code)
        return self.slug, self.event_code

    def showtime_urls(self, d: date) -> list[str]:
        city_code = self.sel.raw("city_codes").get(self.cfg.city, self.cfg.city[:4].upper())
        return self.sel.get("urls.showtimes", city=self.cfg.city, slug=self.slug, event_code=self.event_code,
                            city_code=city_code, yyyymmdd=d.strftime("%Y%m%d"))

    # ------------------------------------------------------------ fetching
    async def _fetch(self, url: str) -> Any:
        if paths.STOP_FILE.exists():
            raise StopRequested()

        @retry_async(attempts=3, base_delay=3.0)
        async def go() -> Any:
            return await self.fetcher.fetch(url)

        try:
            res = await go()
        except BlockedError:
            self.consecutive_blocks += 1
            log.warning(
                "blocked",
                url=url,
                consecutive=self.consecutive_blocks,
                failure_code=FailureCode.RATE_LIMITED.value,
            )
            self.store.log_event(
                "blocked",
                url=url,
                consecutive=self.consecutive_blocks,
                failure_code=FailureCode.RATE_LIMITED.value,
            )
            if self.consecutive_blocks >= MAX_CONSECUTIVE_BLOCKS:
                raise TooManyBlocks(f"{self.consecutive_blocks} consecutive blocks, stopping") from None
            raise
        self.consecutive_blocks = 0
        if await self.fetcher.captcha_present():
            log.warning("captcha_detected", url=url)
            ok = await self.on_captcha() if self.on_captcha else False
            if not ok:
                log.warning("captcha_unresolved", url=url, failure_code=FailureCode.CAPTCHA_UNRESOLVED.value)
                self.store.log_event("failure", url=url, failure_code=FailureCode.CAPTCHA_UNRESOLVED.value)
                raise StopRequested("captcha not resolved")
            res = await self.fetcher.fetch(url)
        return res

    def _maybe_save(self, label: str, html: str) -> None:
        if self.save_pages:
            paths.ensure_dirs()
            p = paths.DUMP_DIR / f"{label}-{datetime.now():%Y%m%d-%H%M%S}.html"
            p.write_text(redact_html(html), encoding="utf-8")
            log.info("page_saved", path=str(p))

    async def poll_date(self, d: date) -> PageResult:
        await self.resolve_movie()
        tmpl_key = "showtimes_template_idx"
        urls = self.showtime_urls(d)
        start = int(self.store.get(tmpl_key, "0") or 0)
        order = urls[start:] + urls[:start]
        last: PageResult | None = None
        for url in order:
            page = await self._fetch(url)
            self._maybe_save(f"showtimes-{d:%Y%m%d}", page.html)
            result = parse_showtimes(page.html, d, final_url=page.final_url, sel=self.sel)
            last = result
            if result.booking_open or (page.status and page.status < 400 and self.event_code in (page.final_url or "")):
                self.store.set(tmpl_key, str(urls.index(url)))
                return result
        assert last is not None
        return last

    # ------------------------------------------------------------ one cycle
    async def poll_once(self, *, persist: bool = True) -> list[PollOutcome]:
        outcomes: list[PollOutcome] = []
        for d in self.cfg.dates:
            if d < date.today():
                continue
            page = await self.poll_date(d)
            day = f"{d:%Y%m%d}"
            prev = self.store.snapshots_for(d.isoformat())
            had_baseline = self.store.get(f"polled:{day}") is not None
            changes = diff(prev, page.shows, had_baseline=had_baseline)
            matches, rejects = rank_matches(page.shows, self.cfg)
            if persist:
                for s in page.shows:
                    self.store.upsert_snapshot(show_key=s.key, venue=s.venue, show_date=d.isoformat(),
                                               show_time=s.show_time.strftime("%H:%M"), status=s.status.value,
                                               min_price=s.min_price, max_price=s.max_price, url=s.url)
                self.store.set(f"polled:{day}", datetime.now().isoformat(timespec="seconds"))
                for c in changes:
                    self.store.log_event(c.kind.value, show_key=c.show_key, old=c.old_status, new=c.new_status,
                                         detail=c.detail)
            log.info("polled", date=day, source=page.source, shows=len(page.shows), matches=len(matches),
                     changes=len(changes), notes=page.notes)
            outcomes.append(PollOutcome(page=page, changes=changes, matches=matches, rejections=rejects))
            await asyncio.sleep(random.uniform(2, 5))  # small human-ish gap between date pages
        return outcomes

    # ------------------------------------------------------------ alert filtering
    def new_alertable(self, outcomes: list[PollOutcome]) -> list[Match]:
        """Matches not alerted before, or whose seats re-opened since the last alert."""
        reopened = {c.show_key for o in outcomes for c in o.changes if c.actionable}
        fresh: list[Match] = []
        for o in outcomes:
            for m in o.matches:
                k = f"alerted:{m.show.key}"
                if self.store.get(k) is None or m.show.key in reopened:
                    fresh.append(m)
        fresh.sort(key=lambda m: m.score)
        return fresh

    def mark_alerted(self, matches: list[Match]) -> None:
        for m in matches:
            self.store.set(f"alerted:{m.show.key}", datetime.now().isoformat(timespec="seconds"))

    # ------------------------------------------------------------ scheduling
    def next_delay(self, now: datetime | None = None) -> float:
        now = now or datetime.now()
        t = now.time()
        p = self.cfg.polling

        interval = p.interval_seconds
        jitter = p.jitter_seconds
        for hw in p.hot_windows:
            if hw.contains(t):
                interval = max(60, hw.interval_seconds)
                jitter = max(15, hw.jitter_seconds)
                break

        base = max(60, interval) + random.uniform(0, max(0, jitter))
        if self.consecutive_blocks:
            base = min(MAX_BACKOFF_S, base * (2 ** self.consecutive_blocks))
        return base

    def seconds_until_active(self, now: datetime | None = None) -> float:
        now = now or datetime.now()
        ah = self.cfg.polling.active_hours
        if ah.contains(now.time()):
            return 0.0
        start = datetime.combine(now.date(), ah.start)
        if start <= now:
            start += timedelta(days=1)
        return (start - now).total_seconds()

    @staticmethod
    async def sleep_interruptible(seconds: float) -> None:
        end = asyncio.get_running_loop().time() + seconds
        while (left := end - asyncio.get_running_loop().time()) > 0:
            if paths.STOP_FILE.exists():
                raise StopRequested()
            await asyncio.sleep(min(5.0, left))
