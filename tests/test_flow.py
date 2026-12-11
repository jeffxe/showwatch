from datetime import date, time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from conftest import make_async_page_mock
from showwatch.assist.flow import assist_and_pay
from showwatch.assist.seats import Seat, SeatLayout, SeatRow
from showwatch.assist.summary import OrderSummary
from showwatch.matcher import Match
from showwatch.models import Availability, ShowTime
from showwatch.selectors import load_selectors
from showwatch.store import Store


def make_test_show(venue: str, session_id: str) -> ShowTime:
    return ShowTime(
        venue=venue,
        show_date=date(2026, 11, 20),
        show_time=time(19, 0),
        status=Availability.AVAILABLE,
        url=f"https://in.bookmyshow.com/booktickets/{session_id}",
    )


@pytest.mark.asyncio
async def test_assist_multi_show_fallback_on_no_contiguous(cfg):
    # cfg has allow_split: False
    show1 = make_test_show("Karpagam EPIQ", "101")
    show2 = make_test_show("Karpagam Luxon", "102")

    match1 = Match(show=show1, theatre_rank=0, date_rank=0)
    match2 = Match(show=show2, theatre_rank=1, date_rank=0)

    store = Store()
    run_id = store.start_run("test_flow")

    mock_page = make_async_page_mock()
    mock_bs = MagicMock(page=mock_page, sel=load_selectors())
    mock_notifier = AsyncMock()

    # Layout for show1: no contiguous seats (only seat 1 and 10)
    layout1 = SeatLayout(rows=[
        SeatRow(row_label="H", seats=[
            Seat(seat_id="H1", row="H", number=1, price=200.0, status="available"),
            Seat(seat_id="H10", row="H", number=10, price=200.0, status="available"),
        ])
    ])

    # Layout for show2: has contiguous seats H5, H6, H7, H8
    layout2 = SeatLayout(rows=[
        SeatRow(row_label="H", seats=[
            Seat(seat_id=f"H{i}", row="H", number=i, price=200.0, status="available", col_index=i-1)
            for i in range(1, 11)
        ])
    ])

    summary2 = OrderSummary(
        movie_name=cfg.movie.name,
        venue_name="Karpagam Luxon",
        show_time_str="07:00 PM",
        seat_count=cfg.seats.count,
        seats=["H5", "H6", "H7", "H8"][:cfg.seats.count],
        total_price=500.0,
    )

    with patch("showwatch.assist.flow.extract_seat_layout", side_effect=[layout1, layout2]), \
         patch("showwatch.assist.flow.select_and_click_seats", return_value=True), \
         patch("showwatch.assist.flow.parse_order_summary_page", return_value=summary2), \
         patch("showwatch.assist.flow.asyncio.sleep", return_value=None), \
         patch("showwatch.payment.PaymentGuard.process_payment", return_value="stopped_at_order_summary"):

        outcome = await assist_and_pay(cfg, store, mock_bs, [match1, match2], mock_notifier, run_id)
        assert outcome == "stopped_at_order_summary"
        assert store.get_booking_state()["state"] in ("SUMMARY_VERIFIED", "IDLE")
