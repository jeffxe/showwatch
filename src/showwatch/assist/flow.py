"""Assist flow tying seat selection, summary verification, and payment guard together."""
from __future__ import annotations

import asyncio
from typing import Any

from ..browser import first_visible
from ..config import Config
from ..logging_setup import get_logger
from ..matcher import Match
from ..notify.base import CompositeNotifier
from ..payment import PaymentAborted, PaymentGuard
from ..resilience import LayoutChangedError, dump_failure
from ..selectors import load_selectors
from ..session import ensure_logged_in
from ..store import Store
from .navigator import (
    extract_seat_layout,
    handle_contact_details_dialog,
    handle_seat_count_dialog,
    handle_terms_dialog,
    parse_order_summary_page,
    select_and_click_seats,
)
from .seats import select_best_seats
from .summary import verify_summary

log = get_logger(__name__)


async def assist_and_pay(
    cfg: Config,
    store: Store,
    bs: Any,  # BrowserSession
    matches: list[Match],
    notifier: CompositeNotifier,
    run_id: int,
    rehearsal: bool = False,
) -> str | None:
    """Assist flow:
    For each matched show in priority order:
      - Navigate to show booking URL
      - Handle dialogs
      - Re-pick seats up to 3 times if taken mid-selection
      - If contiguous seats unavailable and allow_split is False, advance to next match
      - Proceed to order summary, verify summary strictly
      - Request single-shot payment with BMS_UPI_ID
    """
    if not matches:
        return None

    page = bs.page
    sel = bs.sel or load_selectors()
    from ..models import BookingState, FailureCode

    for match_idx, match in enumerate(matches):
        show = match.show
        if not show.url:
            continue

        store.set_booking_state(BookingState.MATCHED, show=show.key, venue=show.venue, url=show.url)
        log.info("starting_assist_flow_for_match", match_index=match_idx, show=show.key, url=show.url)

        try:
            # 1. Navigate to show booking URL
            await page.goto(show.url, wait_until="domcontentloaded", timeout=45_000)
            await asyncio.sleep(2.0)

            # 2. Handle seat count dialog if it pops up
            await handle_seat_count_dialog(page, cfg.seats.count, sel)

            # 3. Handle terms modal
            await handle_terms_dialog(page, sel)

            # 4. Seat selection with up to 3 retries if seats taken mid-selection
            chosen_seats = []
            seat_labels = []
            selected_successfully = False

            eff_max_price, eff_seats = cfg.effective_theatre_config(show.venue)
            for attempt in range(1, 4):
                layout = await extract_seat_layout(page, sel)
                chosen_seats = select_best_seats(layout, eff_seats, eff_max_price)

                if not chosen_seats or len(chosen_seats) < cfg.seats.count:
                    if not cfg.seats.allow_split:
                        log.info("contiguous_seats_unavailable_skipping_show", show=show.key)
                        break  # Try next matching show
                    else:
                        log.warning("seats_unavailable_attempt", attempt=attempt, show=show.key)
                        break

                seat_labels = [f"{s.row}{s.number}" for s in chosen_seats]
                log.info("attempting_seat_selection", attempt=attempt, seats=seat_labels)

                clicked = await select_and_click_seats(page, chosen_seats, sel)
                if clicked:
                    selected_successfully = True
                    break
                else:
                    log.warning("seats_taken_or_click_failed_retrying", attempt=attempt, seats=seat_labels)
                    await asyncio.sleep(1.0)

            if not selected_successfully:
                log.info("could_not_secure_seats_trying_next_match", show=show.key)
                continue

            store.set_booking_state(BookingState.SEATS_SELECTED, show=show.key, seats=seat_labels)
            log.info("seats_secured_successfully", seats=seat_labels)

            # Dismiss post-Pay Terms & Conditions popup if BookMyShow shows it before summary
            await handle_terms_dialog(page, sel)

            # Wait briefly for order summary / Contact Details sheet to appear
            await asyncio.sleep(2.0)
            await handle_contact_details_dialog(page)

            # Wait up to 4s for summary container to render
            for _ in range(8):
                if await first_visible(page, sel.get("summary.container"), timeout_ms=500):
                    break
                await asyncio.sleep(0.5)

            # 5. Check if checkout login is needed
            from ..session import is_logged_in
            if (await is_logged_in(page, sel)) is False:
                await ensure_logged_in(
                    page,
                    sel,
                    lambda title, body: notifier.send(title, body, urgent=True),
                )

            # 6. Parse & verify order summary
            summary = await parse_order_summary_page(page, sel)
            is_valid, reasons = verify_summary(summary, cfg, show, seat_labels)

            if not is_valid:
                error_msg = "\n".join(f"• {r}" for r in reasons)
                log.error(
                    "order_summary_verification_failed",
                    failure_code=FailureCode.SUMMARY_MISMATCH.value,
                    reasons=reasons,
                )
                store.log_event("failure", failure_code=FailureCode.SUMMARY_MISMATCH.value, reasons=reasons)
                store.set_booking_state(
                    BookingState.FAILED,
                    reason=f"summary_mismatch: {reasons[0]}",
                    failure_code=FailureCode.SUMMARY_MISMATCH,
                )
                await dump_failure(page, "summary_verification_failed")
                await notifier.send(
                    "🛑 CRITICAL: Order Summary Mismatch - Booking STOPPED",
                    f"ShowWatch halted because the order summary differed from your configuration:\n\n{error_msg}\n\n"
                    f"Check the browser window immediately.",
                    urgent=True,
                )
                store.halt(f"summary_mismatch: {reasons[0]}", failure_code=FailureCode.SUMMARY_MISMATCH)
                return FailureCode.SUMMARY_MISMATCH.value

            store.set_booking_state(BookingState.SUMMARY_VERIFIED, total=summary.total_price)
            log.info("order_summary_verified_successfully", total=summary.total_price)

            # 6b. Veto window before payment request if auto_select_payment is enabled
            if cfg.payment.auto_select_payment and cfg.payment.veto_seconds > 0:
                summary_prompt = (
                    f"🎬 Movie: {cfg.movie.name}\n"
                    f"📍 Venue: {show.venue}\n"
                    f"⏰ Time: {show.show_time.strftime('%I:%M %p')}\n"
                    f"🎟️ Seats: {', '.join(seat_labels)}\n"
                    f"💰 Total: ₹{summary.total_price:.2f}"
                )
                action = await notifier.wait_for_pay_veto(
                    summary_text=summary_prompt,
                    veto_seconds=cfg.payment.veto_seconds,
                )
                if action == "cancel":
                    log.info(
                        "payment_cancelled_by_user_veto",
                        failure_code=FailureCode.USER_CANCELLED_AT_VETO.value,
                    )
                    store.log_event("failure", failure_code=FailureCode.USER_CANCELLED_AT_VETO.value)
                    store.set_booking_state(
                        BookingState.FAILED,
                        reason=FailureCode.USER_CANCELLED_AT_VETO.value,
                        failure_code=FailureCode.USER_CANCELLED_AT_VETO,
                    )
                    await notifier.send(
                        "🛑 Booking Cancelled",
                        "You cancelled the booking during the pay veto window. Seats released.",
                        urgent=True,
                    )
                    return "cancelled_at_veto"

            # 7. Proceed to guarded payment
            guard = PaymentGuard(cfg, store, run_id)
            return await guard.process_payment(
                page,
                sel,
                show,
                notifier,
                hold_timer_seconds=summary.hold_timer_seconds,
                rehearsal=rehearsal,
            )

        except PaymentAborted:
            log.error(
                "payment_aborted_stopping_assist_flow",
                show=show.key,
                failure_code=FailureCode.PAY_LOCK_HELD.value,
            )
            raise
        except Exception as e:
            err_code = (
                FailureCode.SELECTOR_MISSING.value
                if isinstance(e, (LayoutChangedError, KeyError))
                else FailureCode.UNEXPECTED_ERROR.value
            )
            log.exception("error_during_assist_for_match", show=show.key, failure_code=err_code, error=str(e))
            store.log_event("failure", show_key=show.key, failure_code=err_code, error=str(e))
            await dump_failure(page, "assist_error")
            continue

    log.info("seats_unavailable_across_matches", failure_code=FailureCode.SEATS_UNAVAILABLE.value)
    store.log_event("seats_unavailable", failure_code=FailureCode.SEATS_UNAVAILABLE.value)
    store.set_booking_state(BookingState.WATCHING, reason="no_suitable_shows_or_seats")
    await notifier.send(
        "ShowWatch: Seat Selection",
        "Matches were found, but seats could not be secured per your contiguous preferences. "
        "ShowWatch will continue monitoring.",
        urgent=True,
    )
    return "seats_unmet"
