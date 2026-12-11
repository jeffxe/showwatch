"""Guarded single-shot payment execution with atomic SQLite lock."""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

from playwright.async_api import Page

from . import paths
from .browser import find_locator, first_visible
from .config import Config
from .logging_setup import get_logger
from .models import BookingState, FailureCode, ShowTime
from .notify.base import CompositeNotifier
from .resilience import dump_failure
from .selectors import Selectors
from .store import Store

log = get_logger(__name__)


class PaymentAborted(Exception):
    """Raised when payment is safely aborted before or during execution."""
    pass


async def read_page_countdown(page: Page, sel: Selectors) -> int | None:
    """Read dynamic seat-hold or payment countdown from page if visible."""
    try:
        timer_selectors = sel.get("summary.hold_timer")
    except Exception:
        timer_selectors = []
    all_selectors = timer_selectors + [
        "[data-testid='seat-hold-timer']", "#timer", ".__timer", ".countdown",
        "[class*='timer' i]", "[id*='timer' i]", "[class*='countdown' i]"
    ]
    for pattern in all_selectors:
        try:
            loc = page.locator(pattern).first
            if await loc.is_visible(timeout=500):
                text = (await loc.inner_text()).strip()
                # Parse MM:SS or M:SS
                m = re.search(r"(\d{1,2}):(\d{2})", text)
                if m:
                    total_s = int(m.group(1)) * 60 + int(m.group(2))
                    if total_s > 0:
                        return total_s
                # Parse "Xm Ys" or "X min"
                m_words = re.search(r"(\d+)\s*m(?:in)?(?:\s*(\d+)\s*s)?", text, re.IGNORECASE)
                if m_words:
                    total_s = int(m_words.group(1)) * 60 + int(m_words.group(2) or 0)
                    if total_s > 0:
                        return total_s
        except Exception:
            continue

    try:
        loc = page.locator("text=/^\\d{1,2}:\\d{2}$/").first
        if await loc.is_visible(timeout=500):
            text = (await loc.inner_text()).strip()
            m = re.search(r"(\d{1,2}):(\d{2})", text)
            if m:
                total_s = int(m.group(1)) * 60 + int(m.group(2))
                if total_s > 0:
                    return total_s
    except Exception:
        pass
    return None


def decode_upi_uri_from_image(image_path: str | Path) -> str | None:
    """Decode a `upi://pay?...` URI from a PNG/JPEG screenshot if present."""
    p = Path(image_path)
    if not p.exists():
        return None
    try:
        import cv2
    except ImportError:
        return None

    try:
        img = cv2.imread(str(p))
        if img is None:
            return None
        det = cv2.QRCodeDetector()

        candidates = [img]
        h, w = img.shape[:2]
        if h > 240 and w > 240:
            crop = img[int(h * 0.08):int(h * 0.92), int(w * 0.12):int(w * 0.88)]
            candidates.append(cv2.resize(crop, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC))
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        candidates.append(thresh)
        if h > 240 and w > 240:
            g_crop = thresh[int(h * 0.08):int(h * 0.92), int(w * 0.12):int(w * 0.88)]
            candidates.append(cv2.resize(g_crop, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_NEAREST))

        for cand in candidates:
            val, _, _ = det.detectAndDecode(cand)
            if val and val.strip().lower().startswith("upi://"):
                return val.strip()
    except Exception as e:
        log.debug("qr_decode_attempt_failed", error=str(e))
    return None


async def extract_upi_uri(page: Page, qr_path: Path | None = None) -> str | None:
    """Extract `upi://pay?...` from live DOM or QR screenshot."""
    # 1. Check DOM links / data attributes first
    try:
        dom_uri = await page.evaluate(
            """() => {
                const links = document.querySelectorAll('a[href^="upi://"], [data-upi], [data-href^="upi://"]');
                for (const el of links) {
                    const v = el.getAttribute('href') || el.getAttribute('data-upi') || el.getAttribute('data-href');
                    if (v && v.toLowerCase().startsWith('upi://')) return v.trim();
                }
                const html = document.documentElement ? document.documentElement.innerHTML : '';
                const m = html.match(/upi:\\/\\/pay\\?[^"'\\s<>]+/i);
                return m ? m[0].replace(/&amp;/g, '&') : null;
            }"""
        )
        if isinstance(dom_uri, str) and dom_uri.lower().startswith("upi://"):
            return dom_uri.strip()
    except Exception:
        pass

    # 2. Try decoding full screenshot
    if qr_path and qr_path.exists():
        decoded = decode_upi_uri_from_image(qr_path)
        if decoded:
            return decoded

    # 3. Try screenshotting individual canvas/img QR elements if present
    try:
        crop_path = paths.DUMP_DIR / "latest_upi_qr_elem.png"
        for selector in ("canvas", "img[src^='data:image']", "img[alt*='QR' i]", "svg"):
            loc = page.locator(selector)
            cnt = await loc.count()
            for idx in range(min(cnt, 4)):
                el = loc.nth(idx)
                if await el.is_visible(timeout=300):
                    box = await el.bounding_box()
                    if box and box.get("width", 0) >= 90 and box.get("height", 0) >= 90:
                        await el.screenshot(path=str(crop_path))
                        decoded = decode_upi_uri_from_image(crop_path)
                        if decoded:
                            return decoded
    except Exception:
        pass

    return None


class PaymentGuard:
    def __init__(self, cfg: Config, store: Store, run_id: int):
        self.cfg = cfg
        self.store = store
        self.run_id = run_id
        self._memory_clicked = False

    async def process_payment(
        self,
        page: Page,
        sel: Selectors,
        matched_show: ShowTime,
        notifier: CompositeNotifier,
        hold_timer_seconds: int | None = None,
        rehearsal: bool = False,
    ) -> str:
        """Execute single-shot payment with atomic DB lock."""
        # 1. Check in-memory single click protection
        if self._memory_clicked:
            log.error("payment_already_clicked_in_memory")
            raise PaymentAborted("Pay button already clicked in this memory session.")

        # 2. Check if DB pay lock was already acquired
        if self.store.pay_lock_held():
            log.error("db_pay_lock_already_held")
            self.store.set_booking_state(BookingState.PAYMENT_REQUESTED)
            raise PaymentAborted("DB pay lock already held from previous attempt.")

        # 3. Check kill switch (rehearsal overrides this)
        if not self.cfg.payment.auto_select_payment and not rehearsal:
            log.info("kill_switch_active_halting_at_order_summary", failure_code=FailureCode.KILL_SWITCH_HALT.value)
            self.store.log_event("halted_at_summary_manual_review_needed", failure_code=FailureCode.KILL_SWITCH_HALT.value)
            self.store.set_booking_state(
                BookingState.SUMMARY_VERIFIED,
                action="manual_review_needed",
                failure_code=FailureCode.KILL_SWITCH_HALT,
            )
            await notifier.send(
                "ShowWatch: Action Required",
                f"ShowWatch verified order summary for {self.cfg.movie.name} ({matched_show.venue}). "
                f"Auto-payment is disabled. Please review and click Pay manually in the browser.",
                urgent=True,
            )
            self.store.halt(FailureCode.KILL_SWITCH_HALT)
            return "stopped_at_order_summary"

        # 4. Read dynamic countdown from page if visible; use fallback
        page_timer = await read_page_countdown(page, sel)
        if page_timer and page_timer > 0:
            hold_timer_seconds = page_timer
        elif not hold_timer_seconds:
            hold_timer_seconds = self.cfg.assist.seat_hold_wait_seconds

        method_label = self.cfg.payment.method_label
        bms_upi_id = os.getenv("BMS_UPI_ID")

        # 5. Select Payment Option
        upi_opt, _ = await find_locator(page, sel.get("payment.upi_option"), timeout_ms=3000)
        if upi_opt:
            log.info("selecting_payment_method", method="UPI")
            await upi_opt.click()
            await asyncio.sleep(1.0)
        else:
            log.warning(
                "saved_payment_method_not_found_in_dom",
                label=method_label,
                failure_code=FailureCode.PAYMENT_METHOD_NOT_FOUND.value,
            )
            self.store.log_event("failure", failure_code=FailureCode.PAYMENT_METHOD_NOT_FOUND.value, label=method_label)
            await dump_failure(page, FailureCode.PAYMENT_METHOD_NOT_FOUND.value)
            await notifier.send(
                "ShowWatch Payment Alert",
                f"Could not find payment method '{method_label}'. Please select it manually in the browser.",
                urgent=True,
            )
            self.store.halt(FailureCode.PAYMENT_METHOD_NOT_FOUND)
            self.store.set_booking_state(
                BookingState.FAILED,
                reason=FailureCode.PAYMENT_METHOD_NOT_FOUND.value,
                failure_code=FailureCode.PAYMENT_METHOD_NOT_FOUND,
            )
            return FailureCode.PAYMENT_METHOD_NOT_FOUND.value

        # 5b. If UPI input field is present, enter BMS_UPI_ID from environment
        upi_input_loc, _ = await find_locator(page, sel.get("payment.upi_input"), timeout_ms=2500)
        if upi_input_loc:
            if bms_upi_id:
                log.info("entering_upi_id_for_collect_request")  # never log UPI ID
                await upi_input_loc.fill(bms_upi_id)
                await asyncio.sleep(0.5)
            else:
                log.warning("upi_input_found_but_bms_upi_id_not_set")

        # 6. Find Pay Button or Dynamic UPI QR option
        pay_btn, _ = await find_locator(page, sel.get("payment.pay_button"), timeout_ms=5000)
        mode = "vpa_collect"
        action_btn = pay_btn
        if not action_btn:
            qr_btn, _ = await find_locator(page, sel.get("payment.upi_qr_option"), timeout_ms=3000)
            if qr_btn:
                mode = "upi_qr"
                action_btn = qr_btn

        if not action_btn:
            log.error("pay_button_not_found", failure_code=FailureCode.PAY_BUTTON_NOT_FOUND.value)
            self.store.log_event("failure", failure_code=FailureCode.PAY_BUTTON_NOT_FOUND.value)
            await dump_failure(page, FailureCode.PAY_BUTTON_NOT_FOUND.value)
            await notifier.send(
                "ShowWatch Alert",
                "Pay button not found on payment page. Please check the browser window.",
                urgent=True,
            )
            self.store.halt(FailureCode.PAY_BUTTON_NOT_FOUND)
            self.store.set_booking_state(
                BookingState.FAILED,
                reason=FailureCode.PAY_BUTTON_NOT_FOUND.value,
                failure_code=FailureCode.PAY_BUTTON_NOT_FOUND,
            )
            return FailureCode.PAY_BUTTON_NOT_FOUND.value

        # 7. Acquire lock in DB BEFORE clicking
        acquired = self.store.acquire_pay_lock(self.run_id, matched_show.key)
        if not acquired:
            log.error("failed_to_acquire_db_pay_lock")
            self.store.set_booking_state(BookingState.PAYMENT_REQUESTED)
            raise PaymentAborted("Could not acquire DB pay lock.")

        self._memory_clicked = True
        log.info("clicking_pay_once", show=matched_show.key, rehearsal=rehearsal, mode=mode)

        # 8. Click Pay / Scan QR exactly ONCE
        await action_btn.click()
        self.store.log_event("pay_clicked", show_key=matched_show.key, rehearsal=rehearsal, mode=mode)

        upi_uri: str | None = None
        if mode == "upi_qr":
            for _ in range(20):
                if await first_visible(page, sel.get("payment.awaiting_approval_marker"), timeout_ms=500):
                    break
                await asyncio.sleep(0.5)
            await asyncio.sleep(2.0)

            qr_timer = await read_page_countdown(page, sel)
            if qr_timer and qr_timer > 0:
                hold_timer_seconds = qr_timer

            qr_path = paths.DUMP_DIR / "latest_upi_qr.png"
            try:
                paths.ensure_dirs()
                await page.screenshot(path=str(qr_path))
            except Exception as e:
                log.warning("qr_screenshot_failed", error=str(e))

            try:
                upi_uri = await extract_upi_uri(page, qr_path)
                if upi_uri:
                    log.info("upi_deep_link_extracted_from_qr")
            except Exception as e:
                log.debug("upi_uri_extraction_skipped", error=str(e))

            try:
                await page.bring_to_front()
            except Exception:
                pass

            self.store.set_booking_state(
                BookingState.PAYMENT_REQUESTED,
                hold_timer=hold_timer_seconds,
                rehearsal=rehearsal,
                mode="upi_qr",
                qr_available=True,
                upi_uri=upi_uri if not rehearsal else None,
            )
        else:
            self.store.set_booking_state(BookingState.PAYMENT_REQUESTED, hold_timer=hold_timer_seconds, rehearsal=rehearsal)

        # 9. Send initial urgent alert
        live_action_url = upi_uri if (upi_uri and not rehearsal) else None
        timer_text = (
            f" (Seat hold timer: {hold_timer_seconds // 60}m {hold_timer_seconds % 60}s)"
            if hold_timer_seconds
            else ""
        )
        if rehearsal:
            if mode == "upi_qr":
                urgent_body = (
                    f"🧪 REHEARSAL MODE: Dynamic UPI QR code ready!{timer_text}\n\n"
                    f"ShowWatch opened the BookMyShow UPI QR payment screen for {self.cfg.movie.name} ({matched_show.venue}).\n"
                    f"👉 Do NOT scan or pay — let the timer expire safely. No tickets will be booked."
                )
            else:
                urgent_body = (
                    f"🧪 REHEARSAL MODE: Payment request sent to your UPI app!{timer_text}\n\n"
                    f"ShowWatch sent a test collect request for {self.cfg.movie.name} ({matched_show.venue}).\n"
                    f"👉 Open Google Pay / your UPI app and DECLINE the request.\n"
                    f"No tickets will be booked."
                )
            await notifier.send("🧪 Rehearsal: Do Not Pay / Decline UPI Payment", urgent_body, urgent=True)
        else:
            if mode == "upi_qr":
                tap_hint = "\nTap 'Open UPI App' below to pay in 1 tap on your phone, or scan the QR image." if live_action_url else ""
                urgent_body = (
                    f"⚠️ ACTION REQUIRED: Complete UPI QR payment now!{timer_text}\n\n"
                    f"ShowWatch held your seats for {self.cfg.movie.name} ({matched_show.venue}).{tap_hint}\n"
                    f"Dashboard QR: http://127.0.0.1:8080\n\n"
                    f"ShowWatch is waiting for confirmation from BookMyShow."
                )
                if live_action_url:
                    await notifier.send(
                        "🚨 Scan or Tap to Pay via UPI now",
                        urgent_body,
                        urgent=True,
                        action_url=live_action_url,
                        action_label="Open UPI App",
                    )
                else:
                    await notifier.send("🚨 Scan UPI QR code now", urgent_body, urgent=True)
            else:
                urgent_body = (
                    f"⚠️ ACTION REQUIRED: Approve payment in your UPI app now!{timer_text}\n\n"
                    f"ShowWatch reserved your tickets for {self.cfg.movie.name} ({matched_show.venue}).\n"
                    f"Open your UPI / Google Pay app now and tap APPROVE.\n\n"
                    f"ShowWatch is waiting for confirmation from BookMyShow."
                )
                await notifier.send("🚨 Approve payment in your UPI app now", urgent_body, urgent=True)

        if mode == "upi_qr":
            qr_path = paths.DUMP_DIR / "latest_upi_qr.png"
            if qr_path.exists() and hasattr(notifier, "send_image"):
                qr_title = (
                    "Rehearsal UPI QR (Do Not Pay)"
                    if rehearsal
                    else f"Scan or Tap UPI - {self.cfg.movie.name}"
                )
                qr_caption = (
                    f"{matched_show.venue} ({matched_show.show_time.strftime('%I:%M %p')})"
                    f"{timer_text}"
                )
                try:
                    if live_action_url:
                        await notifier.send_image(
                            qr_path,
                            qr_title,
                            qr_caption,
                            urgent=True,
                            action_url=live_action_url,
                            action_label="Open UPI App",
                        )
                    else:
                        await notifier.send_image(qr_path, qr_title, qr_caption, urgent=True)
                except Exception as e:
                    log.warning("qr_image_push_failed", error=str(e))

        # 10. Wait for confirmation page with 30s alert escalation
        return await self.await_confirmation(
            page,
            sel,
            matched_show,
            notifier,
            hold_timer_seconds=hold_timer_seconds,
            rehearsal=rehearsal,
            mode=mode,
            upi_uri=live_action_url,
        )

    async def await_confirmation(
        self,
        page: Page,
        sel: Selectors,
        matched_show: ShowTime,
        notifier: CompositeNotifier,
        hold_timer_seconds: int | None = None,
        rehearsal: bool = False,
        mode: str = "vpa_collect",
        upi_uri: str | None = None,
    ) -> str:
        """Poll for success or failure with 30s alert escalation."""
        wait_s = hold_timer_seconds or self.cfg.assist.seat_hold_wait_seconds
        deadline = asyncio.get_running_loop().time() + wait_s
        last_alert_time = asyncio.get_running_loop().time()

        log.info("awaiting_confirmation_screen", timeout_s=wait_s, rehearsal=rehearsal)
        while asyncio.get_running_loop().time() < deadline:
            now = asyncio.get_running_loop().time()

            # Alert escalation every 30s
            if not rehearsal and (now - last_alert_time >= 30.0):
                rem_s = max(0, int(deadline - now))
                r_m, r_s = rem_s // 60, rem_s % 60
                escalation_body = (
                    f"⚠️ URGENT REMINDER: Approve payment in your UPI app now!\n\n"
                    f"Seats for {self.cfg.movie.name} ({matched_show.venue}) expire in {r_m:02d}:{r_s:02d}.\n"
                    f"Open Google Pay / your UPI app now and tap APPROVE."
                )
                if upi_uri:
                    await notifier.send(
                        "🚨 URGENT: Tap to Pay via UPI",
                        escalation_body,
                        urgent=True,
                        action_url=upi_uri,
                        action_label="Open UPI App",
                    )
                else:
                    await notifier.send("🚨 URGENT: Approve UPI Payment", escalation_body, urgent=True)
                last_alert_time = now

            # Check success
            if await first_visible(page, sel.get("confirmation.success"), timeout_ms=1000):
                booking_id = "N/A"
                id_loc, _ = await find_locator(page, sel.get("confirmation.booking_id"), timeout_ms=1000)
                if id_loc:
                    booking_id = (await id_loc.inner_text()).strip()

                log.info("booking_confirmed_success", booking_id=booking_id)
                self.store.log_event("booking_success", booking_id=booking_id)
                self.store.set_booking_state(BookingState.CONFIRMED, booking_id=booking_id)
                self.store.halt(f"booked_successfully_{booking_id}")
                await notifier.send(
                    "🎉 BOOKING CONFIRMED!",
                    f"Your tickets for {self.cfg.movie.name} are confirmed!\n\n"
                    f"• Booking ID: {booking_id}\n"
                    f"• Theatre: {matched_show.venue}\n"
                    f"• Show Time: {matched_show.show_time.strftime('%I:%M %p')}\n"
                    f"• Date: {matched_show.show_date}\n",
                    urgent=True,
                )
                return "booking_confirmed"

            # Check failure / decline
            if await first_visible(page, sel.get("confirmation.failure"), timeout_ms=1000):
                if rehearsal:
                    log.info("rehearsal_payment_declined_as_expected")
                    self.store.log_event("rehearsal_declined")
                    self.store.set_booking_state(BookingState.IDLE, reason="rehearsal_declined")
                    self.store.reset_after_booking()
                    await notifier.send(
                        "🧪 Rehearsal Completed",
                        "Payment request was declined in your UPI app as expected. Rehearsal completed safely without booking.",
                        urgent=True,
                    )
                    return "rehearsal_completed"

                log.warning("booking_failed_on_site", failure_code=FailureCode.PAYMENT_FAILED_ON_SITE.value)
                self.store.log_event("booking_failed", failure_code=FailureCode.PAYMENT_FAILED_ON_SITE.value)
                self.store.set_booking_state(
                    BookingState.FAILED,
                    reason=FailureCode.PAYMENT_FAILED_ON_SITE.value,
                    failure_code=FailureCode.PAYMENT_FAILED_ON_SITE,
                )
                self.store.halt(FailureCode.PAYMENT_FAILED_ON_SITE)
                await dump_failure(page, "payment_failed")
                await notifier.send(
                    "❌ Payment Declined / Failed",
                    "BookMyShow reported a transaction failure. ShowWatch will not retry payment automatically.",
                    urgent=True,
                )
                return "booking_failed"

            await asyncio.sleep(2.0)

        # Timeout reached
        if rehearsal:
            log.info("rehearsal_hold_expired_as_expected")
            self.store.log_event("rehearsal_expired")
            self.store.set_booking_state(BookingState.IDLE, reason="rehearsal_expired")
            self.store.reset_after_booking()
            await notifier.send(
                "🧪 Rehearsal Completed",
                "Rehearsal seat-hold timer expired. Rehearsal finished safely without booking.",
                urgent=True,
            )
            return "rehearsal_completed"

        # Unpaid Dynamic UPI QR expiry safe recovery
        max_retries = getattr(self.cfg.payment, "max_qr_retries", 0)
        if (
            mode == "upi_qr"
            and getattr(self.cfg.payment, "auto_retry_expired_qr", False)
            and self.store.qr_retry_count() < max_retries
        ):
            # Final safety check: confirm no booking actually went through on BookMyShow
            has_booking: bool | None = False
            found_booking_id: str | None = None
            try:
                if await first_visible(page, sel.get("confirmation.success"), timeout_ms=1000):
                    has_booking = True
                else:
                    from .session import check_my_bookings

                    has_booking, found_booking_id = await check_my_bookings(page, self.cfg.movie.name)
            except Exception as e:
                log.warning("qr_expiry_orders_check_failed_halting_safely", error=str(e))
                has_booking = None  # uncertain -> fail closed (do not release pay_lock)

            if has_booking is True:
                b_id = found_booking_id or "CONFIRMED"
                log.info("booking_found_during_qr_expiry_check", booking_id=b_id)
                self.store.log_event("booking_success", booking_id=b_id)
                self.store.set_booking_state(BookingState.CONFIRMED, booking_id=b_id)
                self.store.halt(f"booked_successfully_{b_id}")
                await notifier.send(
                    "🎉 BOOKING CONFIRMED!",
                    f"Verified active booking ({b_id}) for {self.cfg.movie.name} at {matched_show.venue}!",
                    urgent=True,
                )
                return "booking_confirmed"

            if has_booking is False:
                retry_num = self.store.release_expired_qr_lock(matched_show.key)
                self.store.delete(f"alerted:{matched_show.key}")
                log.info("unpaid_qr_expired_releasing_lock_for_retry", retry=retry_num, max_retries=max_retries)
                await notifier.send(
                    f"⏳ UPI QR Expired Unpaid — Auto-Retry {retry_num}/{max_retries}",
                    f"The 5-minute UPI QR for {self.cfg.movie.name} ({matched_show.venue}) expired unpaid.\n"
                    f"Verified 0 bookings on BookMyShow; resuming watch after a 45s cooldown to re-secure seats.",
                    urgent=True,
                )
                return "qr_expired_retry"

        log.warning("confirmation_timeout", failure_code=FailureCode.CONFIRMATION_TIMEOUT.value)
        self.store.log_event("confirmation_timeout", failure_code=FailureCode.CONFIRMATION_TIMEOUT.value)
        self.store.set_booking_state(
            BookingState.EXPIRED,
            reason="seat_hold_timeout",
            failure_code=FailureCode.CONFIRMATION_TIMEOUT,
        )
        self.store.halt(FailureCode.CONFIRMATION_TIMEOUT)
        await dump_failure(page, FailureCode.CONFIRMATION_TIMEOUT.value)
        await notifier.send(
            "⏳ Confirmation Timeout",
            "The seat-hold timer expired or confirmation took too long. Check your UPI app and BookMyShow.",
            urgent=True,
        )
        return "confirmation_timeout"
