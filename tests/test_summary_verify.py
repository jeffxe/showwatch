from datetime import date, time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from showwatch.assist.navigator import handle_contact_details_dialog, parse_order_summary_page
from showwatch.assist.summary import OrderSummary, verify_summary
from showwatch.models import Availability, ShowTime
from showwatch.selectors import load_selectors


def test_verify_summary_exact_match(cfg):
    show = ShowTime(
        venue="INOX: Brookefields Mall, Coimbatore",
        show_date=date(2026, 11, 21),
        show_time=time(18, 45),
        status=Availability.AVAILABLE,
    )
    summary = OrderSummary(
        movie_name="Example Movie",
        venue_name="INOX: Brookefields Mall, Coimbatore",
        show_time_str="Sat, 21 Nov 06:45 PM",
        seat_count=2,
        seats=["H5", "H6"],
        total_price=420.0,
    )
    ok, reasons = verify_summary(summary, cfg, show, selected_seats=["H5", "H6"])
    assert ok is True
    assert reasons == []


def test_verify_summary_movie_mismatch(cfg):
    show = ShowTime(
        venue="INOX: Brookefields Mall, Coimbatore",
        show_date=date(2026, 11, 21),
        show_time=time(18, 45),
        status=Availability.AVAILABLE,
    )
    summary = OrderSummary(
        movie_name="Completely Different Film",
        venue_name="INOX: Brookefields Mall, Coimbatore",
        show_time_str="06:45 PM",
        seat_count=2,
        total_price=400.0,
    )
    ok, reasons = verify_summary(summary, cfg, show)
    assert ok is False
    assert any("Movie mismatch" in r for r in reasons)


def test_verify_summary_venue_mismatch(cfg):
    show = ShowTime(
        venue="INOX: Brookefields Mall, Coimbatore",
        show_date=date(2026, 11, 21),
        show_time=time(18, 45),
        status=Availability.AVAILABLE,
    )
    summary = OrderSummary(
        movie_name="Example Movie",
        venue_name="Random Unknown Mall, Chennai",
        show_time_str="06:45 PM",
        seat_count=2,
        total_price=400.0,
    )
    ok, reasons = verify_summary(summary, cfg, show)
    assert ok is False
    assert any("Venue mismatch" in r for r in reasons)


def test_verify_summary_seat_count_mismatch(cfg):
    show = ShowTime(
        venue="INOX: Brookefields Mall, Coimbatore",
        show_date=date(2026, 11, 21),
        show_time=time(18, 45),
        status=Availability.AVAILABLE,
    )
    summary = OrderSummary(
        movie_name="Example Movie",
        venue_name="INOX: Brookefields Mall, Coimbatore",
        show_time_str="06:45 PM",
        seat_count=3,  # expected 2
        total_price=600.0,
    )
    ok, reasons = verify_summary(summary, cfg, show)
    assert ok is False
    assert any("Seat count mismatch" in r for r in reasons)


def test_verify_summary_total_price_exceeded(cfg):
    show = ShowTime(
        venue="INOX: Brookefields Mall, Coimbatore",
        show_date=date(2026, 11, 21),
        show_time=time(18, 45),
        status=Availability.AVAILABLE,
    )
    summary = OrderSummary(
        movie_name="Example Movie",
        venue_name="INOX: Brookefields Mall, Coimbatore",
        show_time_str="06:45 PM",
        seat_count=2,
        total_price=9999.0,  # exceeds max_total_price (720.0)
    )
    ok, reasons = verify_summary(summary, cfg, show)
    assert ok is False
    assert any("Total price exceeded" in r for r in reasons)


@pytest.mark.asyncio
async def test_parse_react_order_summary_layout(cfg):
    cfg_train = cfg.model_copy(
        update={
            "movie": cfg.movie.model_copy(update={"name": "Train"}),
            "theatres": ["Karpagam Grandplex"],
            "seats": cfg.seats.model_copy(update={"count": 1}),
        }
    )
    show = ShowTime(
        venue="Karpagam Grandplex: Sundarapuram",
        show_date=date(2026, 12, 8),
        show_time=time(11, 15),
        status=Availability.AVAILABLE,
    )

    summary_text = (
        "Train\n1\nTue, 8 Dec, 2026 | 11:15 AM\nM-Ticket\nTamil (2D)\n"
        "ELITE - H13\nKarpagam Grandplex: Sundarapuram (LUXON LED)\nCancellation Unavailable"
    )
    footer_text = "Amount Payable\n₹219.20"

    sum_loc = MagicMock()
    sum_loc.is_visible = AsyncMock(return_value=True)
    sum_loc.inner_text = AsyncMock(return_value=summary_text)

    footer_loc = MagicMock()
    footer_loc.is_visible = AsyncMock(return_value=True)
    footer_loc.inner_text = AsyncMock(return_value=footer_text)

    mock_page = MagicMock()
    mock_page.content = AsyncMock(return_value="<html></html>")

    def fake_locator(selector):
        wrapper = MagicMock()
        if selector == "#summary-info":
            wrapper.first = sum_loc
        elif selector == "#desktop-footer":
            wrapper.first = footer_loc
        else:
            other = MagicMock()
            other.is_visible = AsyncMock(return_value=False)
            wrapper.first = other
        return wrapper

    mock_page.locator = fake_locator
    sel = load_selectors()

    with patch("showwatch.assist.navigator.find_locator", return_value=(None, None)):
        parsed = await parse_order_summary_page(mock_page, sel)

    assert parsed.movie_name == "Train"
    assert parsed.venue_name == "Karpagam Grandplex: Sundarapuram (LUXON LED)"
    assert parsed.show_time_str == "Tue, 8 Dec, 2026 | 11:15 AM"
    assert parsed.seat_count == 1
    assert parsed.seats == ["H13"]
    assert parsed.total_price == 219.20

    ok, reasons = verify_summary(parsed, cfg_train, show, selected_seats=["H13"])
    assert ok is True
    assert reasons == []


@pytest.mark.asyncio
async def test_handle_contact_details_dialog(monkeypatch):
    email_loc = MagicMock()
    email_loc.is_visible = AsyncMock(return_value=True)
    email_loc.fill = AsyncMock()

    phone_loc = MagicMock()
    phone_loc.fill = AsyncMock()

    submit_loc = MagicMock()
    submit_loc.click = AsyncMock()

    mock_page = MagicMock()

    def fake_locator(sel):
        w = MagicMock()
        if sel == "#deemed-email":
            w.first = email_loc
        elif sel == "#deemed-mobile-number":
            w.first = phone_loc
        elif sel == "button:has-text('Submit')":
            w.first = submit_loc
        return w

    mock_page.locator = fake_locator

    # 1. Missing env credentials -> returns False without clicking
    monkeypatch.delenv("BMS_EMAIL", raising=False)
    monkeypatch.delenv("BMS_PHONE", raising=False)
    assert await handle_contact_details_dialog(mock_page) is False
    submit_loc.click.assert_not_called()

    # 2. Env credentials present -> fills and clicks Submit
    monkeypatch.setenv("BMS_EMAIL", "user@example.com")
    monkeypatch.setenv("BMS_PHONE", "9876543210")
    with patch("showwatch.assist.navigator.asyncio.sleep", return_value=None):
        assert await handle_contact_details_dialog(mock_page) is True
    email_loc.fill.assert_called_once_with("user@example.com")
    phone_loc.fill.assert_called_once_with("9876543210")
    submit_loc.click.assert_called_once()
