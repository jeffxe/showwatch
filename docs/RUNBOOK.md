# ShowWatch Operations Runbook

## Pre-Release Checklist

Run through these checks before an expected ticket drop:

1. **Preflight Check**:
   ```powershell
   .\.venv\Scripts\python.exe -m showwatch.cli preflight
   ```
   Confirm `VERDICT: GO` and verify `config.yaml` movie, dates, theatres, seat count, `max_price_per_ticket`, and `max_total_price`.

2. **Canary Check (Read-Only)**:
   ```powershell
   .\.venv\Scripts\python.exe -m showwatch.cli canary
   ```
   Confirms BookMyShow showtime selectors resolve cleanly without modifying `data/showwatch.db`.

3. **Confirm Every Notification Channel**:
   ```powershell
   .\.venv\Scripts\python.exe -m showwatch.cli test-notify
   ```
   Verify receipt on **ntfy.sh** (phone app), **Telegram**, **WhatsApp (CallMeBot)**, and **Desktop** toast (for whichever channels are enabled in `config.yaml`).

4. **End-to-End Rehearsal (`showwatch rehearse`)**:
   ```powershell
   .\.venv\Scripts\python.exe -m showwatch.cli rehearse
   ```
   - Pick an open showtime in `config.yaml` (or test date) and let ShowWatch select seats, verify the summary, and trigger the UPI request / QR screen.
   - **Decline the UPI request in your UPI app** (or let the rehearsal QR timer expire without paying).
   - Confirm ShowWatch detects the decline/expiry, logs `rehearsal_completed`, and leaves zero bookings and `pay_lock` clear.

5. **Launch & Monitor**:
   - Start dashboard (`dashboard.bat` or `python -m showwatch.cli dashboard --port 8080`) and watcher (`run.bat` or `python -m showwatch.cli run`).
   - On Windows laptops running 24/7, set **When plugged in → Closing the lid: Do nothing** in Windows Power Options.

---

## Structured `FailureCode` Recovery Guide

`showwatch status` and the dashboard (`/api/status` -> `failure_code`) surface a structured `FailureCode` whenever ShowWatch halts or encounters an error:

| `FailureCode` | Meaning | Recovery Action |
|---|---|---|
| `payment_method_not_found` | Configured `payment.method_label` / UPI option not found on payment page. | Inspect `data/dumps/*payment_method_not_found*`, complete or cancel manually in Chrome, update `selectors.yaml` if needed, then `showwatch run --reset`. |
| `pay_button_not_found` | Pay / Scan QR button missing on payment page. | Inspect `data/dumps/*pay_button_not_found*`, update `payment.pay_button` / `payment.upi_qr_option` in `selectors.yaml`, then `showwatch run --reset`. |
| `payment_failed_on_site` | BookMyShow reported a failed or declined transaction. | Check UPI app & BookMyShow *Your Orders* to confirm no debit occurred; reset with `showwatch run --reset`. |
| `confirmation_timeout` | Seat-hold / QR timer expired before confirmation appeared. | Check BookMyShow *Your Orders* and UPI app first. If unbooked, run `showwatch run --reset`. |
| `summary_mismatch` | Order summary movie, venue, seat count, seat labels, or `max_total_price` failed strict verification. | Review `data/dumps/*summary_verification_failed*` and `config.yaml` (`max_total_price` must include convenience fees), then `showwatch run --reset`. |
| `user_cancelled_at_veto` | You tapped **Cancel** during the Telegram pay veto window. | No payment was clicked. Run `showwatch run --reset` when ready to resume watching. |
| `selector_missing` | Required key missing/malformed in `selectors.yaml` or page layout selectors failed to resolve. | Capture sanitized HTML with `scripts/refresh_fixtures.py`, update `src/showwatch/selectors.yaml`, and re-run `showwatch canary`. |
| `canary_zero_shows` | `showwatch canary` parsed `0` shows on the movie page. | Confirm booking has opened for that date; if booking is open on the website, refresh fixtures and check `selectors.yaml`. |
| `rate_limited` | 3 consecutive HTTP `403`/`429` or block pages (`TooManyBlocks`). | Wait 15–30 minutes before restarting `showwatch run --reset`; verify `polling.interval_seconds >= 60`. |
| `session_expired` | BookMyShow login session expired during run. | Run `showwatch login` (or set `BMS_EMAIL` and `BMS_PHONE` in `.env` for guest contact fallback). |
| `captcha_unresolved` | Verification challenge did not clear within the human wait timeout. | Complete the challenge manually in the browser window and restart `showwatch run`. |
| `seats_unavailable` | Matched show(s) had no seats satisfying contiguity/row/price rules. | Automatic — ShowWatch logs the event and keeps `WATCHING` for the next opening. |
| `crash_recovery_pay_lock_held` | Process restarted while `pay_lock` was already held (`PAYMENT_REQUESTED` crash recovery). | Follow **Safe Recovery from `PAYMENT_REQUESTED`** below. |
| `stopped_at_order_summary_killswitch` | `payment.auto_select_payment` is `false`; halted safely at order summary. | Review & pay manually in the Chrome window, or enable Auto Pay and run `showwatch run --reset`. |
| `unexpected_error` | Unhandled runtime exception during run or assist flow. | Inspect `data/logs/showwatch-*.jsonl` and `data/dumps/`, resolve root cause, then `showwatch run --reset`. |

---

## Safe Recovery from `PAYMENT_REQUESTED`

If ShowWatch crashed, stopped, or timed out while in `PAYMENT_REQUESTED` (`pay_lock` held):

1. **Do NOT delete `data/showwatch.db` or force-clear `pay_lock` blindly.**
2. **Verify your booking status first**:
   - Check your UPI app (Google Pay / PhonePe / Paytm) transaction history for any pending or completed debit.
   - Open BookMyShow **Profile → Your Orders** (`https://in.bookmyshow.com/my-profile/your-orders`) in Chrome.
3. **If a booking exists**: Leave ShowWatch halted (your tickets are booked).
4. **If zero bookings exist**: Run:
   ```powershell
   .\.venv\Scripts\python.exe -m showwatch.cli run --reset
   ```
   `--reset` automatically checks BookMyShow *Your Orders* for the target movie before clearing `pay_lock`; if an active booking is detected, it aborts the reset and marks the state `CONFIRMED`.
