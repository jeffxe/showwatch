"""Watcher loop logic with a fake fetcher (no browser)."""
from dataclasses import dataclass
from datetime import date, datetime

import pytest

from conftest import FIXTURES
from showwatch import paths
from showwatch.resilience import BlockedError
from showwatch.store import Store
from showwatch.watcher import TooManyBlocks, Watcher


@dataclass
class Page:
    status: int
    html: str
    final_url: str


class FakeFetcher:
    def __init__(self, pages: dict[str, str], block: bool = False):
        self.pages = pages
        self.block = block
        self.calls: list[str] = []

    async def fetch(self, url):
        self.calls.append(url)
        if self.block:
            raise BlockedError("429")
        for frag, html in self.pages.items():
            if frag in url:
                return Page(200, html, url)
        return Page(404, "<html></html>", url)

    async def captcha_present(self):
        return False


@pytest.fixture(autouse=True)
def tmp_home(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "STOP_FILE", tmp_path / "STOP")
    monkeypatch.setattr(paths, "DUMP_DIR", tmp_path / "dumps")
    monkeypatch.setattr("showwatch.watcher.random.uniform", lambda a, b: 0)


def _cfg(cfg):
    return cfg.model_copy(update={"dates": [date(2026, 11, 21)]})


async def test_resolve_and_poll(cfg, monkeypatch):
    monkeypatch.setattr("showwatch.watcher.date", type("D", (), {"today": staticmethod(lambda: date(2026, 11, 17))}))
    f = FakeFetcher({
        "explore/movies-coimbatore": (FIXTURES / "city_movies.html").read_text(encoding="utf-8"),
        "ET00412345/20261121": (FIXTURES / "showtimes_json.html").read_text(encoding="utf-8"),
    })
    store = Store()
    w = Watcher(_cfg(cfg), store, f)
    assert await w.resolve_movie() == ("example-movie", "ET00412345")
    out = await w.poll_once()
    assert len(out) == 1 and len(out[0].matches) == 3
    fresh = w.new_alertable(out)
    assert len(fresh) == 3
    w.mark_alerted(fresh)
    out2 = await w.poll_once()
    assert w.new_alertable(out2) == []          # no duplicate alerts
    assert store.get("movie:coimbatore:example movie:2D") == "example-movie|ET00412345"


async def test_blocks_stop_after_three(cfg):
    w = Watcher(_cfg(cfg).model_copy(update={}), Store(), FakeFetcher({}, block=True))
    w.slug, w.event_code = "example-movie", "ET00412345"
    for _ in range(2):
        with pytest.raises(BlockedError):
            await w._fetch("https://x")
    with pytest.raises(TooManyBlocks):
        await w._fetch("https://x")


def test_backoff_and_minimum_interval(cfg):
    w = Watcher(cfg, Store(), FakeFetcher({}))
    assert w.next_delay() >= 60
    w.consecutive_blocks = 2
    assert w.next_delay() == 120 * 4


def test_active_hours(cfg):
    w = Watcher(cfg, Store(), FakeFetcher({}))
    assert w.seconds_until_active(datetime(2026, 11, 17, 12, 0)) == 0
    assert w.seconds_until_active(datetime(2026, 11, 17, 7, 0)) == 3600
    assert w.seconds_until_active(datetime(2026, 11, 17, 23, 45)) == 8.25 * 3600


async def test_stop_file(cfg):
    from showwatch.watcher import StopRequested
    paths.STOP_FILE.write_text("x")
    w = Watcher(cfg, Store(), FakeFetcher({}))
    with pytest.raises(StopRequested):
        await w._fetch("https://x")
