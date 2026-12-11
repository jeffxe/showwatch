"""Playwright seat selection and navigation to order summary."""
from __future__ import annotations

import asyncio
import os
import re

from playwright.async_api import Page

from ..browser import find_locator, first_visible
from ..logging_setup import get_logger
from ..parser import parse_price
from ..selectors import Selectors
from .seats import Seat, SeatLayout, SeatRow
from .summary import OrderSummary

log = get_logger(__name__)


async def handle_seat_count_dialog(page: Page, count: int, sel: Selectors) -> bool:
    """Select the requested seat count on the popup dialog if present."""
    dialog_sel = sel.get("seat_flow.seat_count_dialog")
    if not await first_visible(page, dialog_sel, timeout_ms=3000):
        # Dialog might not be present or already dismissed
        return False

    log.info("seat_count_dialog_detected", count=count)
    clicked_qty = False
    try:
        qty_loc = page.locator(f"#quantity-{count}")
        if await qty_loc.count() > 0:
            await qty_loc.evaluate("el => el.click()")
            clicked_qty = True
            await asyncio.sleep(0.5)
    except Exception:
        pass

    if not clicked_qty:
        option_sels = sel.get("seat_flow.seat_count_option", n=count)
        loc, _ = await find_locator(page, option_sels, timeout_ms=3000)
        if loc:
            try:
                await loc.click(force=True)
            except Exception:
                try:
                    await loc.evaluate("el => el.click()")
                except Exception:
                    pass
            await asyncio.sleep(0.5)

    btn_loc, _ = await find_locator(page, sel.get("seat_flow.select_seats_button"), timeout_ms=3000)
    if btn_loc:
        await btn_loc.click()
        await asyncio.sleep(1.5)
    return True


async def handle_terms_dialog(page: Page, sel: Selectors) -> None:
    """Accept terms popup if present."""
    terms_loc, _ = await find_locator(page, sel.get("seat_flow.terms_accept"), timeout_ms=2000)
    if terms_loc:
        log.info("terms_popup_accepted")
        await terms_loc.click()
        await asyncio.sleep(0.8)


async def handle_contact_details_dialog(page: Page) -> bool:
    """Fill BookMyShow Contact Details modal from .env if session expired before summary."""
    try:
        email_loc = page.locator("#deemed-email").first
        is_vis = await email_loc.is_visible(timeout=1500)
        if is_vis is not True:
            return False
    except Exception:
        return False

    email = os.getenv("BMS_EMAIL", "").strip()
    phone = os.getenv("BMS_PHONE", "").strip()
    if not email or not phone:
        log.warning("contact_details_modal_missing_env_credentials")
        return False

    try:
        await email_loc.fill(email)
        await page.locator("#deemed-mobile-number").first.fill(phone)
        await asyncio.sleep(0.3)
        await page.locator("button:has-text('Submit')").first.click()
        log.info("contact_details_submitted")
        await asyncio.sleep(2.5)
        return True
    except Exception as e:
        log.warning("contact_details_submit_failed", error=str(e))
        return False


async def extract_seat_layout(page: Page, sel: Selectors) -> SeatLayout:
    """Extract interactive seat elements from DOM or React/Konva canvas."""
    script = """
    () => {
        const rows = [];
        // 1. Support typical BookMyShow table / div structure
        const rowNodes = document.querySelectorAll('tr[data-seat-type], .seat-row, tr:has(a._available)');
        if (rowNodes.length > 0) {
            rowNodes.forEach(rn => {
                const rowLabel = rn.getAttribute('data-row-name') || rn.querySelector('.seat-row-name, th')?.innerText?.trim() || '';
                if (!rowLabel) return;
                const seats = [];
                rn.querySelectorAll('a._available, [data-seat-status="available"], div.seat.available').forEach((sn, idx) => {
                    const num = parseInt(sn.innerText.trim(), 10) || (idx + 1);
                    const seatId = sn.getAttribute('data-seat-id') || sn.id || `${rowLabel}${num}`;
                    const price = parseFloat(sn.getAttribute('data-price') || sn.closest('[data-price]')?.getAttribute('data-price') || '0');
                    const category = sn.getAttribute('data-category') || '';
                    seats.push({
                        seatId: seatId,
                        row: rowLabel,
                        number: num,
                        price: price,
                        category: category,
                        colIndex: idx
                    });
                });
                if (seats.length > 0) {
                    rows.push({ rowLabel, seats });
                }
            });
        }

        // 2. Fallback to Konva / React Canvas fiber
        if (rows.length === 0) {
            const canvas = document.querySelector('canvas');
            if (canvas) {
                let curr = canvas;
                let fiber = null;
                while (curr && !fiber) {
                    for (let k in curr) {
                        if (k.startsWith('__reactFiber') || k.startsWith('__reactInternalInstance')) {
                            fiber = curr[k];
                            break;
                        }
                    }
                    curr = curr.parentElement;
                }
                let node = fiber;
                let shapes = null;
                for (let i = 0; i < 15 && node; i++) {
                    if (node.memoizedProps?.shapes) {
                        shapes = node.memoizedProps.shapes;
                        break;
                    }
                    node = node.return;
                }
                if (shapes && shapes.seats) {
                    const rowMap = {};
                    for (const group of shapes.seats) {
                        const children = group.props?.children || [];
                        for (const seatElem of (Array.isArray(children) ? children : [children])) {
                            const sd = seatElem?.props?.seatData;
                            if (!sd || !sd.rowNumber) continue;
                            const r = sd.rowNumber.trim().toUpperCase();
                            if (!rowMap[r]) rowMap[r] = [];

                            const isAvail = (sd.seatStatus === 1 || sd.seat?.seatType === 'Available' || sd.seat?.seatStatus === 1);
                            const num = parseInt(sd.seatNumber, 10) || 0;
                            const price = parseFloat(sd.currentSeatArea?.curPrice || '0');
                            const cat = sd.currentSeatArea?.areaDescription || 'Standard';

                            rowMap[r].push({
                                seatId: sd.seatId,
                                row: r,
                                number: num,
                                price: price,
                                category: cat,
                                status: isAvail ? 'available' : 'booked',
                                colIndex: num,
                                x: sd.x,
                                y: sd.y,
                                width: sd.width,
                                height: sd.height
                            });
                        }
                    }
                    for (const [rLabel, rSeats] of Object.entries(rowMap)) {
                        rows.push({ rowLabel: rLabel, seats: rSeats });
                    }
                }
            }
        }
        return rows;
    }
    """
    raw_rows = await page.evaluate(script)
    layout = SeatLayout()
    for rr in (raw_rows or []):
        row_obj = SeatRow(row_label=rr["rowLabel"])
        for s in rr.get("seats", []):
            row_obj.seats.append(Seat(
                seat_id=s["seatId"],
                row=s["row"],
                number=s["number"],
                price=s["price"],
                category=s.get("category", "Standard"),
                col_index=s.get("colIndex", 0),
                status=s.get("status", "available"),
                x=s.get("x"),
                y=s.get("y"),
                width=s.get("width"),
                height=s.get("height"),
            ))
        layout.rows.append(row_obj)
    return layout


async def select_and_click_seats(page: Page, chosen_seats: list[Seat], sel: Selectors) -> bool:
    """Click each chosen seat on the seat map (DOM or Canvas)."""
    is_single_row_block = (
        len(chosen_seats) > 1
        and all(
            s.row == chosen_seats[0].row and s.number == chosen_seats[0].number + idx
            for idx, s in enumerate(chosen_seats)
        )
    )

    for idx, s in enumerate(chosen_seats):
        clicked = False
        used_konva = False
        # 1. Try finding seat by DOM selector
        selectors = [
            f"a[data-seat-id='{s.seat_id}']",
            f"#{s.seat_id}",
            f"[data-seat-number='{s.number}']",
            f"a._available:has-text('{s.number}')",
        ]
        loc, _ = await find_locator(page, selectors, timeout_ms=1000)
        if loc:
            try:
                await loc.click()
                clicked = True
                await asyncio.sleep(0.3)
            except Exception:
                pass

        # 2. If DOM click didn't work, try Konva stage event firing
        if not clicked and s.seat_id:
            try:
                konva_clicked = await page.evaluate(f"""
                    () => {{
                        const canvas = document.querySelector('canvas');
                        if (!canvas) return false;
                        let curr = canvas;
                        let fiber = null;
                        while (curr && !fiber) {{
                            for (let k in curr) {{
                                if (k.startsWith('__reactFiber') || k.startsWith('__reactInternalInstance')) {{
                                    fiber = curr[k]; break;
                                }}
                            }}
                            curr = curr.parentElement;
                        }}
                        let node = fiber;
                        let props = null;
                        for (let i = 0; i < 15 && node; i++) {{
                            if (node.memoizedProps?.shapes) {{ props = node.memoizedProps; break; }}
                            node = node.return;
                        }}
                        const stage = props?.stageRef?.current;
                        if (!stage) return false;
                        const selected = props?.selectedSeats;
                        if (Array.isArray(selected) && selected.some(x => (x?.seatId || x?.id || x) === '{s.seat_id}')) {{
                            return 'already_selected';
                        }}
                        const sh = stage.findOne('#{s.seat_id}');
                        if (sh) {{
                            if (sh.attrs?.isSelected) return 'already_selected';
                            sh.fire('click', {{ evt: {{}} }}, true);
                            sh.fire('tap', {{ evt: {{}} }}, true);
                            return 'clicked';
                        }}
                        return false;
                    }}
                """)
                if konva_clicked:
                    clicked = True
                    used_konva = True
                    await asyncio.sleep(0.35)
            except Exception:
                pass

        if not clicked:
            log.warning("could_not_click_seat", seat=s.seat_id)
            return False

        # On BookMyShow Konva canvas, clicking the 1st seat of a contiguous N-seat block
        # auto-selects all N seats and immediately reveals the bottom Pay button.
        if used_konva and idx == 0 and is_single_row_block:
            pay_ready, _ = await find_locator(page, sel.get("seat_flow.pay_button_on_layout"), timeout_ms=700)
            if pay_ready:
                break

    # Click Book / Pay button on seat layout to proceed to summary
    btn_loc, _ = await find_locator(page, sel.get("seat_flow.pay_button_on_layout"), timeout_ms=4000)
    if btn_loc:
        await btn_loc.click()
        await asyncio.sleep(2.0)
        return True
    return False


async def parse_order_summary_page(page: Page, sel: Selectors) -> OrderSummary:
    """Extract order summary details from the current page."""
    html = await page.content()

    async def get_text(selectors: list[str]) -> str:
        loc, _ = await find_locator(page, selectors, timeout_ms=1000)
        if loc:
            txt: str = await loc.inner_text()
            return txt.strip()
        return ""

    movie = await get_text(sel.get("summary.movie"))
    venue = await get_text(sel.get("summary.venue"))
    datetime_str = await get_text(sel.get("summary.datetime"))
    total_str = await get_text(sel.get("summary.total"))
    seats_str = await get_text(sel.get("summary.seats"))
    ticket_count_str = await get_text(sel.get("summary.ticket_count"))

    total = parse_price(total_str) or 0.0

    # Extract ticket count
    count = 0
    if ticket_count_str:
        m = re.search(r"\d+", ticket_count_str)
        if m:
            count = int(m.group(0))

    # Extract individual seats if listed e.g. "H12, H13"
    seats_list = [s.strip() for s in re.split(r"[,|\s]+", seats_str) if s.strip()]
    if count == 0 and seats_list:
        count = len(seats_list)

    # Fallback for BookMyShow 2026 React #summary-info / #desktop-footer / #price-info layout
    if not movie or not venue or not datetime_str or not seats_list or count == 0:
        try:
            sum_loc = page.locator("#summary-info").first
            if await sum_loc.is_visible(timeout=1500):
                raw_sum = await sum_loc.inner_text()
                if isinstance(raw_sum, str) and raw_sum.strip():
                    lines = [ln.strip() for ln in raw_sum.splitlines() if ln.strip()]
                    if lines and not movie:
                        movie = lines[0]
                    if count == 0:
                        for ln in lines:
                            if re.fullmatch(r"\d+", ln):
                                count = int(ln)
                                break
                    if not datetime_str:
                        for ln in lines:
                            if re.search(r"\d{1,2}:\d{2}\s*[ap]m", ln, re.IGNORECASE):
                                datetime_str = ln
                                break
                    seat_line_idx = None
                    for idx, ln in enumerate(lines):
                        sm = re.match(r"^.+?\s*-\s*([A-Z]{1,2}\d+(?:\s*,\s*[A-Z]{1,2}\d+)*)$", ln, re.IGNORECASE)
                        if sm:
                            seat_line_idx = idx
                            if not seats_list:
                                seats_list = [s.strip().upper() for s in sm.group(1).split(",") if s.strip()]
                            break
                    if count == 0 and seats_list:
                        count = len(seats_list)
                    if not venue and seat_line_idx is not None:
                        for cand in lines[seat_line_idx + 1:]:
                            low = cand.lower()
                            if not low.startswith("cancellation") and not low.startswith("this venue"):
                                venue = cand
                                break
        except Exception:
            pass

    if total == 0.0:
        for block_id in ("#desktop-footer", "#price-info"):
            try:
                loc = page.locator(block_id).first
                if await loc.is_visible(timeout=1000):
                    raw_price_txt = await loc.inner_text()
                    if isinstance(raw_price_txt, str) and raw_price_txt.strip():
                        p_lines = [ln.strip() for ln in raw_price_txt.splitlines() if ln.strip()]
                        parsed_total = None
                        for idx, ln in enumerate(p_lines):
                            if any(k in ln.lower() for k in ("amount payable", "order total")):
                                parsed_total = parse_price(ln)
                                if not parsed_total and idx + 1 < len(p_lines):
                                    parsed_total = parse_price(p_lines[idx + 1])
                                if parsed_total:
                                    break
                        if not parsed_total:
                            matches = re.findall(r"(?:₹|Rs\.?|INR)\s*[\d,]+(?:\.\d{1,2})?", raw_price_txt)
                            if matches:
                                parsed_total = parse_price(matches[-1])
                        if parsed_total and parsed_total > 0:
                            total = parsed_total
                            break
            except Exception:
                continue

    # Check for countdown hold timer
    timer_loc, _ = await find_locator(page, sel.get("summary.hold_timer"), timeout_ms=1000)
    timer_seconds = None
    if timer_loc:
        timer_text = (await timer_loc.inner_text()).strip()
        tm = re.search(r"(\d+):(\d+)", timer_text)
        if tm:
            timer_seconds = int(tm.group(1)) * 60 + int(tm.group(2))

    return OrderSummary(
        movie_name=movie,
        venue_name=venue,
        show_time_str=datetime_str,
        seat_count=count,
        seats=seats_list,
        total_price=total,
        hold_timer_seconds=timer_seconds,
        raw_html=html,
    )
