import logging
import shutil
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

FIXTURES = ROOT / "tests" / "fixtures"


@pytest.fixture(autouse=True)
def _isolate_user_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Ensure tests never touch real config.yaml, .env, or data/ in repo root."""
    from showwatch import logging_setup, paths

    sandbox_root = tmp_path / "showwatch_home"
    sandbox_data = sandbox_root / "data"
    sandbox_root.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "config.example.yaml", sandbox_root / "config.yaml")

    monkeypatch.setenv("SHOWWATCH_HOME", str(sandbox_root))
    monkeypatch.setattr(paths, "ROOT", sandbox_root)
    monkeypatch.setattr(paths, "DATA", sandbox_data)
    monkeypatch.setattr(paths, "PROFILE_DIR", sandbox_data / "profile")
    monkeypatch.setattr(paths, "DB_PATH", sandbox_data / "showwatch.db")
    monkeypatch.setattr(paths, "LOG_DIR", sandbox_data / "logs")
    monkeypatch.setattr(paths, "DUMP_DIR", sandbox_data / "dumps")
    monkeypatch.setattr(paths, "STOP_FILE", sandbox_data / "STOP")

    root_logger = logging.getLogger()
    saved_handlers = list(root_logger.handlers)

    yield

    for h in list(root_logger.handlers):
        if h not in saved_handlers:
            root_logger.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass
    root_logger.handlers[:] = saved_handlers
    logging_setup._configured = False


def make_async_page_mock() -> MagicMock:
    """Create a Playwright Page mock where sync methods (locator) return a proper async Locator."""
    page = MagicMock()
    page.url = "https://in.bookmyshow.com"
    page.goto = AsyncMock(return_value=MagicMock(status=200))
    page.content = AsyncMock(return_value="<html></html>")
    page.evaluate = AsyncMock(return_value=None)
    page.screenshot = AsyncMock(return_value=b"")
    page.bring_to_front = AsyncMock()
    page.wait_for_load_state = AsyncMock()
    page.inner_text = AsyncMock(return_value="")

    loc = MagicMock()
    loc.first = loc
    loc.nth = MagicMock(return_value=loc)
    loc.count = AsyncMock(return_value=0)
    loc.is_visible = AsyncMock(return_value=False)
    loc.inner_text = AsyncMock(return_value="")
    loc.click = AsyncMock()
    loc.fill = AsyncMock()
    loc.evaluate = AsyncMock(return_value=None)
    loc.screenshot = AsyncMock(return_value=b"")
    loc.bounding_box = AsyncMock(return_value=None)

    page.locator = MagicMock(return_value=loc)
    return page


@pytest.fixture
def base_cfg_dict() -> dict:
    return {
        "city": "Coimbatore",
        "movie": {"name": "Example Movie", "language": "Tamil", "format": "2D"},
        "theatres": ["Brookefields", "Fun Republic", "KG Cinemas", "Karpagam"],
        "dates": ["2026-11-21"],
        "time_window": {"start": "18:00", "end": "22:30"},
        "seats": {"count": 2, "preferred_rows": ["h", "J"], "avoid_rows": ["A"]},
        "max_price_per_ticket": 300,
        "payment": {"method_label": "UPI"},
        "polling": {"interval_seconds": 120, "jitter_seconds": 30},
    }


@pytest.fixture
def cfg(base_cfg_dict):
    from showwatch.config import Config

    return Config.model_validate(base_cfg_dict)
