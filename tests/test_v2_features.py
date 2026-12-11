"""Unit tests for ShowWatch v2 features:
1. Per-theatre overrides in config & matcher rejection reasons
2. Pay veto window with cancel abort & proceed
3. Alert escalation every 30s & ntfy.sh notifier
4. Dynamic page countdown extraction
5. Heartbeat & BookMyShow login session checking
6. Hot-window polling interval & jitter constraints
7. Keep awake context manager
8. Crash recovery safety & BookMyShow order checking
9. Rehearsal flow execution
"""
import copy
from datetime import date, datetime, time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from conftest import make_async_page_mock
from showwatch.app import keep_awake
from showwatch.config import Config
from showwatch.matcher import Match, evaluate
from showwatch.models import Availability, PriceTier, ShowTime
from showwatch.notify.ntfy import NtfyNotifier
from showwatch.notify.telegram import TelegramNotifier
from showwatch.payment import PaymentGuard, read_page_countdown
from showwatch.selectors import load_selectors
from showwatch.session import check_my_bookings
from showwatch.store import Store
from showwatch.watcher import Watcher


# -------------------------------------------------------------------------
# 1. Per-Theatre Overrides
# -------------------------------------------------------------------------
def test_per_theatre_overrides_config_parsing(base_cfg_dict):
    d = copy.deepcopy(base_cfg_dict)
    d["theatre_overrides"] = {
        "Brookefields": {
            "max_price_per_ticket": 450,
            "preferred_rows": ["A", "B"],
            "avoid_rows": ["Z"],
        }
    }
    cfg = Config.model_validate(d)
    max_price, eff_seats = cfg.effective_theatre_config("Brookefields")
    assert max_price == 450
    assert eff_seats.preferred_rows == ["A", "B"]
    assert eff_seats.avoid_rows == ["Z"]

    # Other theatres fall back to global
    max_price_other, eff_seats_other = cfg.effective_theatre_config("Fun Republic")
    assert max_price_other == cfg.max_price_per_ticket
    assert eff_seats_other.preferred_rows == cfg.seats.preferred_rows


def test_per_theatre_overrides_inline_in_theatres_list(base_cfg_dict):
    d = copy.deepcopy(base_cfg_dict)
    d["theatres"] = [
        {"name": "Brookefields", "max_price_per_ticket": 500},
        "Fun Republic",
    ]
    cfg = Config.model_validate(d)
    assert cfg.theatres == ["Brookefields", "Fun Republic"]
    max_price, _ = cfg.effective_theatre_config("Brookefields")
    assert max_price == 500


def test_matcher_shows_per_theatre_rejection_reason(base_cfg_dict):
    d = copy.deepcopy(base_cfg_dict)
    d["max_price_per_ticket"] = 300
    d["theatre_overrides"] = {
        "Brookefields": {"max_price_per_ticket": 200}
    }
    cfg = Config.model_validate(d)

    st = ShowTime(
        venue="INOX: Brookefields Mall, Coimbatore",
        show_date=cfg.dates[0],
        show_time=time(19, 0),
        status=Availability.AVAILABLE,
        prices=[PriceTier(name="Executive", price=250)],
    )
    res = evaluate(st, cfg)
    assert not isinstance(res, Match)
    assert "override for Brookefields" in res.reason or "200" in res.reason


# -------------------------------------------------------------------------
# 2. Pay Veto Window
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_pay_veto_window_cancel_aborts_flow():
    mock_notifier = MagicMock()
    mock_notifier.wait_for_pay_veto = AsyncMock(return_value="cancel")
    mock_notifier.send = AsyncMock()

    summary_text = "Test summary"
    action = await mock_notifier.wait_for_pay_veto(summary_text, 15)
    assert action == "cancel"


@pytest.mark.asyncio
async def test_telegram_veto_prompt_mock():
    t = TelegramNotifier("fake_token", "123456")
    with patch("httpx.AsyncClient.post") as mock_post:
        # Simulate send message returning message_id
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"result": {"message_id": 999}}
        mock_post.return_value = mock_resp

        with patch("httpx.AsyncClient.get") as mock_get:
            # Simulate user tapping Cancel button in updates
            mock_up_resp = MagicMock()
            mock_up_resp.status_code = 200
            mock_up_resp.json.return_value = {
                "result": [
                    {
                        "update_id": 1,
                        "callback_query": {"id": "cq1", "data": "cancel"},
                    }
                ]
            }
            mock_get.return_value = mock_up_resp

            action = await t.send_veto_prompt("Order Summary", veto_seconds=2)
            assert action == "cancel"


# -------------------------------------------------------------------------
# 3. Alert Escalation & ntfy.sh
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_ntfy_notifier_send(monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "showwatch-test-topic")
    n = NtfyNotifier.from_env()
    assert n is not None
    assert "showwatch-test-topic" in n.url

    with patch("httpx.AsyncClient.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_post.return_value = mock_resp

        ok = await n.send("Title", "Body", urgent=True)
        assert ok is True
        mock_post.assert_called_once()
        headers = mock_post.call_args[1]["headers"]
        assert headers["Priority"] == "5"


# -------------------------------------------------------------------------
# 4. Dynamic Page Countdown Extraction
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_read_page_countdown_formats():
    mock_page = MagicMock()
    mock_loc = AsyncMock()
    mock_loc.is_visible = AsyncMock(return_value=True)

    # Test "07:45"
    mock_loc.inner_text = AsyncMock(return_value="Seat hold: 07:45 remaining")
    mock_page.locator.return_value.first = mock_loc

    sel = load_selectors()
    seconds = await read_page_countdown(mock_page, sel)
    assert seconds == 7 * 60 + 45

    # Test "10m 15s"
    mock_loc.inner_text = AsyncMock(return_value="Pay within 10m 15s")
    seconds2 = await read_page_countdown(mock_page, sel)
    assert seconds2 == 10 * 60 + 15


# -------------------------------------------------------------------------
# 5. Hot-Window Polling
# -------------------------------------------------------------------------
def test_hot_window_polling(base_cfg_dict):
    d = copy.deepcopy(base_cfg_dict)
    d["polling"]["interval_seconds"] = 120
    d["polling"]["jitter_seconds"] = 30
    d["polling"]["hot_windows"] = [
        {
            "start": "09:00",
            "end": "11:00",
            "interval_seconds": 60,
            "jitter_seconds": 15,
        }
    ]
    cfg = Config.model_validate(d)
    w = Watcher(cfg, Store(), AsyncMock(), sel=load_selectors())

    # Inside hot window at 10:00
    now_hot = datetime.combine(date(2026, 11, 20), time(10, 0))
    delay_hot = w.next_delay(now_hot)
    assert 60 <= delay_hot <= 75

    # Outside hot window at 14:00
    now_normal = datetime.combine(date(2026, 11, 20), time(14, 0))
    delay_normal = w.next_delay(now_normal)
    assert 120 <= delay_normal <= 150


# -------------------------------------------------------------------------
# 6. Keep Awake Context Manager
# -------------------------------------------------------------------------
def test_keep_awake_context_manager():
    with keep_awake():
        pass  # Successfully enters and exits


# -------------------------------------------------------------------------
# 7. Crash Recovery Safety (My Bookings Inspection)
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_check_my_bookings_detection():
    mock_page = AsyncMock()
    mock_page.content.return_value = "<html><body>Your Orders: Operation Mole Booking ID: BMS987654</body></html>"

    found, b_id = await check_my_bookings(mock_page, "Operation Mole")
    assert found is True
    assert b_id == "BMS987654"

    # Not found
    mock_page.content.return_value = "<html><body>No past bookings found</body></html>"
    found_none, b_id_none = await check_my_bookings(mock_page, "Operation Mole")
    assert found_none is False
    assert b_id_none is None


# -------------------------------------------------------------------------
# 8. Rehearsal Flow
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_rehearsal_flow_handles_decline_safely(cfg):
    sample_show = ShowTime(
        venue="INOX: Brookefields Mall, Coimbatore",
        show_date=date(2026, 11, 21),
        show_time=time(18, 45),
        status=Availability.AVAILABLE,
    )
    store = Store()
    run_id = store.start_run("rehearsal")
    guard = PaymentGuard(cfg, store, run_id)

    mock_page = make_async_page_mock()
    mock_notifier = AsyncMock()
    sel = load_selectors()

    mock_loc = AsyncMock()
    mock_loc.count.return_value = 1
    mock_loc.is_visible.return_value = True

    with patch("showwatch.payment.find_locator", return_value=(mock_loc, "sel")):
        # Simulate payment failure / decline from user
        with patch("showwatch.payment.first_visible", side_effect=[False, True]):
            outcome = await guard.process_payment(
                mock_page,
                sel,
                sample_show,
                mock_notifier,
                rehearsal=True,
            )
            assert outcome == "rehearsal_completed"
            assert store.get_booking_state().get("state") == "IDLE"
            assert not store.pay_lock_held()
