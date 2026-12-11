from datetime import date, time
from unittest.mock import AsyncMock, patch

import pytest

from conftest import make_async_page_mock
from showwatch.models import Availability, ShowTime
from showwatch.payment import PaymentAborted, PaymentGuard
from showwatch.selectors import load_selectors
from showwatch.store import Store


@pytest.fixture
def sample_show():
    return ShowTime(
        venue="INOX: Brookefields Mall, Coimbatore",
        show_date=date(2026, 11, 21),
        show_time=time(18, 45),
        status=Availability.AVAILABLE,
    )


@pytest.mark.asyncio
async def test_kill_switch_stops_at_summary(cfg, sample_show):
    # cfg.payment.auto_select_payment defaults to False
    assert cfg.payment.auto_select_payment is False

    store = Store()
    run_id = store.start_run("test")
    guard = PaymentGuard(cfg, store, run_id)

    mock_page = make_async_page_mock()
    mock_notifier = AsyncMock()
    sel = load_selectors()

    outcome = await guard.process_payment(mock_page, sel, sample_show, mock_notifier)
    assert outcome == "stopped_at_order_summary"
    assert store.halted() == "stopped_at_order_summary_killswitch"
    assert not store.pay_lock_held()
    # Ensure no pay button was clicked
    mock_page.locator.assert_not_called()
    assert mock_notifier.send.called


@pytest.mark.asyncio
async def test_single_click_and_lock_enforcement(cfg, sample_show):
    # Enable auto_select_payment
    auto_cfg = cfg.model_copy(update={"payment": cfg.payment.model_copy(update={"auto_select_payment": True})})

    store = Store()
    run_id = store.start_run("test")
    guard = PaymentGuard(auto_cfg, store, run_id)

    mock_page = make_async_page_mock()
    mock_notifier = AsyncMock()
    sel = load_selectors()

    # Mock finding method and pay button
    mock_loc = AsyncMock()
    mock_loc.count.return_value = 1
    mock_loc.is_visible.return_value = True

    with patch("showwatch.payment.find_locator", return_value=(mock_loc, "sel")):
        with patch.object(guard, "await_confirmation", return_value="booking_confirmed"):
            outcome = await guard.process_payment(mock_page, sel, sample_show, mock_notifier)
            assert outcome == "booking_confirmed"
            assert store.pay_lock_held()
            assert mock_loc.click.called

            # Attempting to process again MUST raise PaymentAborted
            with pytest.raises(PaymentAborted):
                await guard.process_payment(mock_page, sel, sample_show, mock_notifier)


@pytest.mark.asyncio
async def test_db_lock_blocks_other_runs(cfg, sample_show):
    auto_cfg = cfg.model_copy(update={"payment": cfg.payment.model_copy(update={"auto_select_payment": True})})

    store = Store()
    r1 = store.start_run("r1")
    store.acquire_pay_lock(r1, sample_show.key)

    r2 = store.start_run("r2")
    guard2 = PaymentGuard(auto_cfg, store, r2)

    mock_page = make_async_page_mock()
    mock_notifier = AsyncMock()
    sel = load_selectors()

    with pytest.raises(PaymentAborted):
        await guard2.process_payment(mock_page, sel, sample_show, mock_notifier)


@pytest.mark.asyncio
async def test_payment_with_bms_upi_id_env(cfg, sample_show, monkeypatch):
    monkeypatch.setenv("BMS_UPI_ID", "testuser@okhdfcbank")
    auto_cfg = cfg.model_copy(update={"payment": cfg.payment.model_copy(update={"auto_select_payment": True})})

    store = Store()
    run_id = store.start_run("test_upi")
    guard = PaymentGuard(auto_cfg, store, run_id)

    mock_page = make_async_page_mock()
    mock_notifier = AsyncMock()
    sel = load_selectors()

    mock_loc = AsyncMock()
    mock_loc.count.return_value = 1
    mock_loc.is_visible.return_value = True

    with patch("showwatch.payment.find_locator", return_value=(mock_loc, "sel")):
        with patch.object(guard, "await_confirmation", return_value="booking_confirmed"):
            outcome = await guard.process_payment(mock_page, sel, sample_show, mock_notifier, hold_timer_seconds=480)
            assert outcome == "booking_confirmed"
            # Verify fill was called with the environment UPI ID
            mock_loc.fill.assert_called_with("testuser@okhdfcbank")
            # Verify state was set to PAYMENT_REQUESTED
            assert store.get_booking_state()["state"] in ("PAYMENT_REQUESTED", "CONFIRMED")


@pytest.mark.asyncio
async def test_payment_failure_halts_safely(cfg, sample_show):
    auto_cfg = cfg.model_copy(update={"payment": cfg.payment.model_copy(update={"auto_select_payment": True})})

    store = Store()
    run_id = store.start_run("test_fail")
    guard = PaymentGuard(auto_cfg, store, run_id)

    mock_page = make_async_page_mock()
    mock_notifier = AsyncMock()
    sel = load_selectors()

    mock_loc = AsyncMock()
    mock_loc.count.return_value = 1
    mock_loc.is_visible.return_value = True

    with patch("showwatch.payment.find_locator", return_value=(mock_loc, "sel")):
        with patch("showwatch.payment.first_visible", side_effect=[False, True]):  # success=False, failure=True
            outcome = await guard.process_payment(mock_page, sel, sample_show, mock_notifier)
            assert outcome == "booking_failed"
            assert store.halted() == "payment_failed_on_site"
            assert store.get_booking_state()["state"] == "FAILED"


@pytest.mark.asyncio
async def test_upi_qr_fallback_single_shot_and_lock(cfg, sample_show, tmp_path, monkeypatch):
    from showwatch import paths

    monkeypatch.setattr(paths, "DUMP_DIR", tmp_path)
    auto_cfg = cfg.model_copy(update={"payment": cfg.payment.model_copy(update={"auto_select_payment": True})})

    store = Store()
    run_id = store.start_run("test_qr")
    guard = PaymentGuard(auto_cfg, store, run_id)

    mock_page = make_async_page_mock()
    mock_notifier = AsyncMock()
    sel = load_selectors()

    mock_upi_tab = AsyncMock()
    mock_qr_btn = AsyncMock()

    async def fake_find_locator(page, selectors, timeout_ms=5000):
        joined = " ".join(selectors)
        if "Pay by any UPI App" in joined:
            return mock_upi_tab, "text=Pay by any UPI App"
        if "Scan QR code" in joined:
            return mock_qr_btn, "text=Scan QR code"
        return None, None  # no upi_input and no pay_button

    with patch("showwatch.payment.find_locator", side_effect=fake_find_locator):
        with patch("showwatch.payment.first_visible", return_value="text=Time Remaining"):
            with patch("showwatch.payment.read_page_countdown", return_value=299):
                with patch("showwatch.payment.asyncio.sleep", return_value=None):
                    with patch.object(guard, "await_confirmation", return_value="rehearsal_completed"):
                        outcome = await guard.process_payment(mock_page, sel, sample_show, mock_notifier, rehearsal=True)
                        assert outcome == "rehearsal_completed"
                        assert store.pay_lock_held()
                        assert mock_upi_tab.click.called
                        assert mock_qr_btn.click.call_count == 1
                        state_info = store.get_booking_state()
                        assert state_info["state"] == "PAYMENT_REQUESTED"
                        assert state_info["detail"]["mode"] == "upi_qr"
                        assert state_info["detail"]["hold_timer"] == 299

                        with pytest.raises(PaymentAborted):
                            await guard.process_payment(mock_page, sel, sample_show, mock_notifier, rehearsal=True)


@pytest.mark.asyncio
async def test_unpaid_upi_qr_expiry_releases_lock_when_no_booking(cfg, sample_show):
    auto_cfg = cfg.model_copy(
        update={
            "payment": cfg.payment.model_copy(
                update={"auto_select_payment": True, "auto_retry_expired_qr": True, "max_qr_retries": 2}
            )
        }
    )
    store = Store()
    run_id = store.start_run("test_qr_retry")
    store.acquire_pay_lock(run_id, sample_show.key)
    store.set(f"alerted:{sample_show.key}", "2026-12-10T00:00:00")

    guard = PaymentGuard(auto_cfg, store, run_id)
    mock_page = make_async_page_mock()
    mock_notifier = AsyncMock()
    sel = load_selectors()

    with patch("showwatch.payment.first_visible", return_value=None):
        with patch("showwatch.session.check_my_bookings", AsyncMock(return_value=(False, None))):
            outcome = await guard.await_confirmation(
                mock_page,
                sel,
                sample_show,
                mock_notifier,
                hold_timer_seconds=0.01,
                rehearsal=False,
                mode="upi_qr",
            )
            assert outcome == "qr_expired_retry"
            assert not store.pay_lock_held()
            assert store.halted() is None
            assert store.qr_retry_count() == 1
            assert store.get(f"alerted:{sample_show.key}") is None
