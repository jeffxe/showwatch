"""Part 1 edge-case tests:
- Crash during PAYMENT_REQUESTED followed by restart
- Double invocation of process_payment (sequential & concurrent)
- Lock held while in-memory state is stale
- Veto Cancel racing the veto timeout (and stale message_id filtering)
- Hot-window time boundaries (start, end, midnight rollover)
- Empty or malformed selectors.yaml
"""
from __future__ import annotations

import asyncio
import copy
from datetime import date, datetime, time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from conftest import make_async_page_mock
from showwatch import paths
from showwatch.app import _run_live
from showwatch.assist.flow import assist_and_pay
from showwatch.assist.seats import Seat, SeatLayout, SeatRow
from showwatch.assist.summary import OrderSummary
from showwatch.cli import app as cli_app
from showwatch.config import Config, HotWindow
from showwatch.matcher import Match
from showwatch.models import Availability, BookingState, ShowTime
from showwatch.notify.telegram import TelegramNotifier
from showwatch.payment import PaymentAborted, PaymentGuard
from showwatch.selectors import Selectors, load_selectors
from showwatch.store import Store
from showwatch.watcher import Watcher


@pytest.fixture
def sample_show() -> ShowTime:
    return ShowTime(
        venue="INOX: Brookefields Mall, Coimbatore",
        show_date=date(2026, 11, 21),
        show_time=time(18, 45),
        status=Availability.AVAILABLE,
        url="https://in.bookmyshow.com/booktickets/INBR/1002",
    )


# ---------------------------------------------------------------------------
# 1. Crash during PAYMENT_REQUESTED followed by restart
# ---------------------------------------------------------------------------
def test_crash_during_payment_requested_cli_run_refuses_restart(monkeypatch):
    """Simulate a crash right after Pay click (pay_lock held, state=PAYMENT_REQUESTED, halted=None)."""
    monkeypatch.chdir(paths.ROOT)
    store = Store(paths.DB_PATH)
    crashed_run = store.start_run("run")
    assert store.acquire_pay_lock(crashed_run, "inbr|20261121|1845|2d") is True
    store.set_booking_state(BookingState.PAYMENT_REQUESTED, hold_timer=480)
    # Process crashed before await_confirmation could call store.halt(...)
    assert store.halted() is None
    assert store.pay_lock_held() is True

    runner = CliRunner()
    with patch("showwatch.app.run_watch") as mock_run_watch:
        res = runner.invoke(cli_app, ["run"])
        assert res.exit_code == 2
        mock_run_watch.assert_not_called()
    assert store.get_booking_state()["state"] == "PAYMENT_REQUESTED"
    assert store.pay_lock_held() is True


@pytest.mark.asyncio
async def test_crash_during_payment_requested_run_live_halts_without_opening_browser(cfg):
    """If _run_live starts when pay_lock is already held from an interrupted PAYMENT_REQUESTED run,
    it must never launch a browser or poll BookMyShow."""
    store = Store()
    crashed_run = store.start_run("run")
    store.acquire_pay_lock(crashed_run, "inbr|20261121|1845|2d")
    store.set_booking_state(BookingState.PAYMENT_REQUESTED, hold_timer=480)
    assert store.halted() is None

    mock_notifier = AsyncMock()
    with patch("showwatch.app._build_notifier", return_value=mock_notifier), \
         patch("showwatch.browser.BrowserSession") as mock_bs_cls:
        await _run_live(cfg, store, rehearsal=False)
        mock_bs_cls.assert_not_called()

    assert store.get_booking_state()["state"] == "PAYMENT_REQUESTED"
    assert store.halted() is not None
    assert store.pay_lock_held() is True


@pytest.mark.asyncio
async def test_assist_and_pay_aborts_immediately_on_payment_aborted_without_trying_next_match(cfg):
    """If PaymentGuard raises PaymentAborted on match 1, assist_and_pay must NOT loop to match 2."""
    auto_cfg = cfg.model_copy(update={"payment": cfg.payment.model_copy(update={"auto_select_payment": True, "veto_seconds": 0})})
    show1 = ShowTime(venue="Brookefields", show_date=date(2026, 11, 21), show_time=time(18, 45),
                     status=Availability.AVAILABLE, url="https://in.bookmyshow.com/booktickets/INBR/1")
    show2 = ShowTime(venue="Fun Republic", show_date=date(2026, 11, 21), show_time=time(19, 15),
                     status=Availability.AVAILABLE, url="https://in.bookmyshow.com/booktickets/CPFR/2")
    matches = [
        Match(show=show1, theatre_rank=0, date_rank=0),
        Match(show=show2, theatre_rank=1, date_rank=0),
    ]

    store = Store()
    prior_run = store.start_run("prior")
    store.acquire_pay_lock(prior_run, show1.key)  # lock already held from crash

    new_run = store.start_run("restart")
    mock_page = make_async_page_mock()
    mock_bs = MagicMock(page=mock_page, sel=load_selectors())
    mock_notifier = AsyncMock()

    layout = SeatLayout(rows=[
        SeatRow(row_label="H", seats=[
            Seat(seat_id="H5", row="H", number=5, price=200.0, status="available", col_index=4),
            Seat(seat_id="H6", row="H", number=6, price=200.0, status="available", col_index=5),
        ])
    ])
    summary = OrderSummary(
        movie_name=auto_cfg.movie.name,
        venue_name="Brookefields",
        show_time_str="06:45 PM",
        seat_count=2,
        seats=["H5", "H6"],
        total_price=420.0,
    )

    with patch("showwatch.assist.flow.extract_seat_layout", return_value=layout), \
         patch("showwatch.assist.flow.select_and_click_seats", return_value=True), \
         patch("showwatch.assist.flow.parse_order_summary_page", return_value=summary), \
         patch("showwatch.assist.flow.asyncio.sleep", return_value=None):
        with pytest.raises(PaymentAborted):
            await assist_and_pay(auto_cfg, store, mock_bs, matches, mock_notifier, new_run)

    # Must NOT have navigated to show2 after PaymentAborted on show1
    visited_urls = [c.args[0] for c in mock_page.goto.call_args_list]
    assert show2.url not in visited_urls


# ---------------------------------------------------------------------------
# 2. Double invocation of process_payment
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_double_invocation_same_guard_never_touches_page_second_time(cfg, sample_show):
    auto_cfg = cfg.model_copy(update={"payment": cfg.payment.model_copy(update={"auto_select_payment": True})})
    store = Store()
    run_id = store.start_run("double_same")
    guard = PaymentGuard(auto_cfg, store, run_id)

    mock_page = make_async_page_mock()
    mock_notifier = AsyncMock()
    sel = load_selectors()

    pay_btn = AsyncMock()
    upi_opt = AsyncMock()

    async def fake_find(page, selectors, timeout_ms=5000):
        joined = " ".join(selectors)
        if "Pay by any UPI App" in joined:
            return upi_opt, "upi"
        if "Verify and Pay" in joined:
            return pay_btn, "pay"
        return None, None

    with patch("showwatch.payment.find_locator", side_effect=fake_find), \
         patch("showwatch.payment.asyncio.sleep", return_value=None), \
         patch.object(guard, "await_confirmation", AsyncMock(return_value="booking_confirmed")):
        first = await guard.process_payment(mock_page, sel, sample_show, mock_notifier)
        assert first == "booking_confirmed"
        assert pay_btn.click.call_count == 1

        with pytest.raises(PaymentAborted, match="memory"):
            await guard.process_payment(mock_page, sel, sample_show, mock_notifier)
        assert pay_btn.click.call_count == 1


@pytest.mark.asyncio
async def test_concurrent_double_invocation_across_two_guards_clicks_once(cfg, sample_show, tmp_path):
    auto_cfg = cfg.model_copy(update={"payment": cfg.payment.model_copy(update={"auto_select_payment": True})})
    db_file = tmp_path / "race.db"
    store1 = Store(db_file)
    store2 = Store(db_file)
    g1 = PaymentGuard(auto_cfg, store1, store1.start_run("r1"))
    g2 = PaymentGuard(auto_cfg, store2, store2.start_run("r2"))

    sel = load_selectors()
    pay_btn = AsyncMock()
    upi_opt = AsyncMock()

    async def fake_find(page, selectors, timeout_ms=5000):
        await asyncio.sleep(0)
        joined = " ".join(selectors)
        if "Pay by any UPI App" in joined:
            return upi_opt, "upi"
        if "Verify and Pay" in joined:
            return pay_btn, "pay"
        return None, None

    with patch("showwatch.payment.find_locator", side_effect=fake_find), \
         patch.object(PaymentGuard, "await_confirmation", AsyncMock(return_value="booking_confirmed")):
        results = await asyncio.gather(
            g1.process_payment(make_async_page_mock(), sel, sample_show, AsyncMock()),
            g2.process_payment(make_async_page_mock(), sel, sample_show, AsyncMock()),
            return_exceptions=True,
        )

    successes = [r for r in results if r == "booking_confirmed"]
    aborts = [r for r in results if isinstance(r, PaymentAborted)]
    assert len(successes) == 1
    assert len(aborts) == 1
    assert pay_btn.click.call_count == 1


# ---------------------------------------------------------------------------
# 3. Lock held while in-memory state is stale
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_lock_held_while_in_memory_state_is_stale(cfg, sample_show, tmp_path):
    """Fresh PaymentGuard (_memory_clicked=False) + stale pre-pay state attempt while SQLite holds pay_lock."""
    auto_cfg = cfg.model_copy(update={"payment": cfg.payment.model_copy(update={"auto_select_payment": True})})
    db_file = tmp_path / "stale.db"

    # Process A acquires lock in SQLite
    store_a = Store(db_file)
    run_a = store_a.start_run("proc_a")
    assert store_a.acquire_pay_lock(run_a, sample_show.key) is True

    # Process B has stale in-memory assumptions (_memory_clicked=False) and tries pre-pay state
    store_b = Store(db_file)
    store_b.set_booking_state(BookingState.SUMMARY_VERIFIED, total=400.0)
    run_b = store_b.start_run("proc_b")
    stale_guard = PaymentGuard(auto_cfg, store_b, run_b)
    assert stale_guard._memory_clicked is False

    mock_page = make_async_page_mock()
    mock_notifier = AsyncMock()
    sel = load_selectors()

    with patch("showwatch.payment.find_locator") as mock_find:
        with pytest.raises(PaymentAborted, match="DB pay lock already held"):
            await stale_guard.process_payment(mock_page, sel, sample_show, mock_notifier)
        mock_find.assert_not_called()

    assert stale_guard._memory_clicked is False
    assert store_b.get_booking_state()["state"] == "PAYMENT_REQUESTED"


@pytest.mark.asyncio
async def test_lock_acquired_externally_after_entry_check_still_blocks_click(cfg, sample_show, tmp_path):
    """Lock is free when process_payment starts, then acquired externally before step 7 acquire_pay_lock."""
    auto_cfg = cfg.model_copy(update={"payment": cfg.payment.model_copy(update={"auto_select_payment": True})})
    db_file = tmp_path / "late_lock.db"
    store_main = Store(db_file)
    store_ext = Store(db_file)

    guard = PaymentGuard(auto_cfg, store_main, store_main.start_run("main"))
    ext_run = store_ext.start_run("ext")
    pay_btn = AsyncMock()
    upi_opt = AsyncMock()

    async def fake_find_and_steal_lock(page, selectors, timeout_ms=5000):
        joined = " ".join(selectors)
        if "Pay by any UPI App" in joined:
            return upi_opt, "upi"
        if "Verify and Pay" in joined:
            # Another process acquires pay_lock right before our step 7!
            store_ext.acquire_pay_lock(ext_run, sample_show.key)
            return pay_btn, "pay"
        return None, None

    with patch("showwatch.payment.find_locator", side_effect=fake_find_and_steal_lock), \
         patch("showwatch.payment.asyncio.sleep", return_value=None):
        with pytest.raises(PaymentAborted, match="Could not acquire DB pay lock"):
            await guard.process_payment(make_async_page_mock(), load_selectors(), sample_show, AsyncMock())

    pay_btn.click.assert_not_called()
    assert guard._memory_clicked is False
    assert store_main.get_booking_state()["state"] == "PAYMENT_REQUESTED"


# ---------------------------------------------------------------------------
# 4. Veto Cancel racing the veto timeout
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_veto_cancel_racing_timeout_boundary_returns_cancel():
    """If the user taps Cancel during the final sleep right as veto_seconds elapses,
    send_veto_prompt must drain pending updates once more and return 'cancel', NOT 'timeout'."""
    t = TelegramNotifier("fake_token", "123456")

    post_resp = MagicMock(status_code=200)
    post_resp.json.return_value = {"result": {"message_id": 555}}

    empty_resp = MagicMock(status_code=200)
    empty_resp.json.return_value = {"result": []}

    cancel_resp = MagicMock(status_code=200)
    cancel_resp.json.return_value = {
        "result": [
            {
                "update_id": 42,
                "callback_query": {
                    "id": "cq_race",
                    "data": "cancel",
                    "message": {"message_id": 555},
                },
            }
        ]
    }

    # First poll returns empty; during sleep clock crosses end_time; final drain poll sees "cancel"!
    clock = {"now": 100.0}

    def fake_time():
        return clock["now"]

    async def fake_sleep(_delay):
        clock["now"] = 105.0  # advances past veto_seconds=2.0 deadline!

    fake_loop = MagicMock()
    fake_loop.time.side_effect = fake_time

    with patch("httpx.AsyncClient.post", AsyncMock(return_value=post_resp)), \
         patch("httpx.AsyncClient.get", AsyncMock(side_effect=[empty_resp, cancel_resp])), \
         patch("showwatch.notify.telegram.asyncio.get_running_loop", return_value=fake_loop), \
         patch("showwatch.notify.telegram.asyncio.sleep", side_effect=fake_sleep):
        action = await t.send_veto_prompt("Summary", veto_seconds=2)

    assert action == "cancel"


@pytest.mark.asyncio
async def test_veto_ignores_stale_callback_from_older_message_and_honors_current_cancel():
    t = TelegramNotifier("fake_token", "123456")

    post_resp = MagicMock(status_code=200)
    post_resp.json.return_value = {"result": {"message_id": 999}}

    batch_resp = MagicMock(status_code=200)
    batch_resp.json.return_value = {
        "result": [
            {
                "update_id": 10,
                "callback_query": {
                    "id": "cq_old",
                    "data": "pay_now",
                    "message": {"message_id": 111},  # stale prompt from an earlier run!
                },
            },
            {
                "update_id": 11,
                "callback_query": {
                    "id": "cq_cur",
                    "data": "cancel",
                    "message": {"message_id": 999},  # current prompt!
                },
            },
        ]
    }

    with patch("httpx.AsyncClient.post", AsyncMock(return_value=post_resp)), \
         patch("httpx.AsyncClient.get", AsyncMock(return_value=batch_resp)):
        action = await t.send_veto_prompt("Summary", veto_seconds=2)

    assert action == "cancel"


# ---------------------------------------------------------------------------
# 5. Hot-window time boundaries (start, end, midnight rollover)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "win_start,win_end,probe,expected_in_hot",
    [
        # Daytime window 09:00 -> 11:00
        (time(9, 0), time(11, 0), time(8, 59, 59), False),
        (time(9, 0), time(11, 0), time(9, 0, 0), True),     # exact start
        (time(9, 0), time(11, 0), time(10, 15, 0), True),
        (time(9, 0), time(11, 0), time(11, 0, 0), True),    # exact end
        (time(9, 0), time(11, 0), time(11, 0, 1), False),
        # Midnight rollover window 23:00 -> 01:30
        (time(23, 0), time(1, 30), time(22, 59, 59), False),
        (time(23, 0), time(1, 30), time(23, 0, 0), True),   # exact start
        (time(23, 0), time(1, 30), time(23, 59, 59), True), # just before midnight
        (time(23, 0), time(1, 30), time(0, 0, 0), True),    # exact midnight rollover
        (time(23, 0), time(1, 30), time(1, 30, 0), True),   # exact end
        (time(23, 0), time(1, 30), time(1, 30, 1), False),  # 1s after end
        (time(23, 0), time(1, 30), time(12, 0, 0), False),  # midday outside
    ],
)
def test_hot_window_boundaries_and_midnight_rollover(base_cfg_dict, monkeypatch, win_start, win_end, probe, expected_in_hot):
    hw = HotWindow(start=win_start, end=win_end, interval_seconds=60, jitter_seconds=15)
    assert hw.contains(probe) is expected_in_hot

    d = copy.deepcopy(base_cfg_dict)
    d["polling"]["interval_seconds"] = 180
    d["polling"]["jitter_seconds"] = 30
    d["polling"]["hot_windows"] = [
        {
            "start": win_start.strftime("%H:%M:%S"),
            "end": win_end.strftime("%H:%M:%S"),
            "interval_seconds": 60,
            "jitter_seconds": 15,
        }
    ]
    cfg = Config.model_validate(d)
    monkeypatch.setattr("showwatch.watcher.random.uniform", lambda a, b: b)  # deterministic max jitter
    w = Watcher(cfg, Store(), AsyncMock(), sel=load_selectors())
    delay = w.next_delay(datetime.combine(date(2026, 11, 21), probe))
    assert delay == (75.0 if expected_in_hot else 210.0)


# ---------------------------------------------------------------------------
# 6. Empty or malformed selectors.yaml
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "raw_yaml",
    [
        "",                          # completely empty file
        "   \n# comment only\n",     # comments / whitespace only -> safe_load is None
        "::: [unclosed_bracket",     # malformed YAML syntax
        "- item1\n- item2\n",        # root is list instead of mapping
        "just_a_scalar_string\n",    # root is string instead of mapping
    ],
)
def test_load_selectors_rejects_empty_or_malformed_root(tmp_path: Path, raw_yaml: str):
    bad_file = tmp_path / "bad_selectors.yaml"
    bad_file.write_text(raw_yaml, encoding="utf-8")
    load_selectors.cache_clear()
    with pytest.raises(ValueError):
        load_selectors(str(bad_file))


@pytest.mark.parametrize(
    "bad_data,key",
    [
        ({"urls": {"base": None}}, "urls.base"),           # null value must NOT become ["None"]
        ({"urls": {"base": []}}, "urls.base"),             # empty fallback list must NOT raise IndexError
        ({"urls": {"base": ["   "]}}, "urls.base"),        # blank selector string
        ({"urls": {"base": [123]}}, "urls.base"),          # non-string selector item
        ({"urls": {"base": [{"nested": 1}]}}, "urls.base"),
    ],
)
def test_selectors_rejects_malformed_selector_entries(bad_data: dict, key: str):
    sel = Selectors(bad_data)
    with pytest.raises(ValueError):
        sel.first(key)
