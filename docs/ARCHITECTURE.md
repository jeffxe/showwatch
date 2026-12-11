# ShowWatch Architecture

## State Machine

All booking states are persisted in SQLite (`data/showwatch.db` via `Store.set_booking_state`). While `pay_lock` is held, `Store` rejects any transition back to pre-payment states (`IDLE`, `WATCHING`, `MATCHED`, `SEATS_SELECTED`, `SUMMARY_VERIFIED`).

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> WATCHING: showwatch run / dashboard Start
    WATCHING --> WATCHING: Poll cycle (0 matches) / seats_unmet
    WATCHING --> MATCHED: Match found (theatre, date, window, format, price cap)
    MATCHED --> SEATS_SELECTED: Contiguous or stacked seats clicked
    SEATS_SELECTED --> SUMMARY_VERIFIED: Order summary strictly verified
    SUMMARY_VERIFIED --> SUMMARY_VERIFIED: auto_select_payment=false (halt)
    SUMMARY_VERIFIED --> FAILED: Veto Cancel or summary_mismatch
    SUMMARY_VERIFIED --> PAYMENT_REQUESTED: pay_lock acquired + Pay / Scan QR clicked ONCE
    PAYMENT_REQUESTED --> CONFIRMED: Confirmation detected (halt)
    PAYMENT_REQUESTED --> FAILED: Site failure / decline (halt)
    PAYMENT_REQUESTED --> EXPIRED: Hold timer expired (halt)
    PAYMENT_REQUESTED --> WATCHING: Unpaid QR expired + 0 orders verified (retry <= max_qr_retries)
    CONFIRMED --> IDLE: Explicit showwatch run --reset
    FAILED --> IDLE: Explicit showwatch run --reset
    EXPIRED --> IDLE: Explicit showwatch run --reset
```

---

## Data Flow

```mermaid
flowchart LR
    BMS["BookMyShow Pages (Single BrowserSession)"] -->|"HTML / Embedded JSON"| Parser["parser.py (parse_showtimes)"]
    Parser -->|"ShowTime list"| Differ["differ.py (diff vs snapshots)"]
    Parser -->|"ShowTime list"| Matcher["matcher.py (rank_matches + theatre_overrides)"]
    Differ -->|"Changes"| Store[("SQLite Store (data/showwatch.db)")]
    Matcher -->|"Matches"| Flow["assist/flow.py + seats.py + navigator.py"]
    Flow -->|"OrderSummary"| Summary["assist/summary.py (verify_summary)"]
    Summary -->|"Verified"| Guard["payment.py (PaymentGuard + atomic pay_lock)"]
    Guard -->|"Alert + UPI QR PNG + upi:// URI"| Notifiers["notify/base.py (ntfy, Telegram, WhatsApp, Desktop)"]
    Store -->|"Read-only state / shows / events"| Dashboard["web/server.py (127.0.0.1 + Host/Origin/CSRF)"]
```

---

## Design Decisions

### 1. Why `pay_lock` Is Atomic
Payment execution is the single irreversible action in ShowWatch. `Store.acquire_pay_lock()` executes inside `BEGIN IMMEDIATE` SQLite transaction isolation (`Store.tx()`) **before** Playwright clicks Pay or Scan QR, and `PaymentGuard` also maintains an in-memory `_memory_clicked` guard.
- Even if two runs race concurrently, SQLite's `pay_lock` primary key (`run_id`) and pre-insert existence check guarantee at most **one** payment click can ever proceed.
- If the process crashes immediately after clicking Pay (before `await_confirmation` writes `halted`), `cli.py run` and `app.py _run_live` both check `store.pay_lock_held()` on startup and fail closed instead of launching a browser or re-entering `WATCHING`.

### 2. Why Payment Approval Stays Human-Controlled
ShowWatch never stores, logs, or inputs UPI PINs, OTPs, CVVs, or card numbers, and never solves CAPTCHAs:
- `payment.auto_select_payment` defaults to `false` (kill switch).
- Even when enabled, ShowWatch stops at either the UPI collect prompt, the Dynamic UPI QR screen (pushing the QR image + one-tap `Open UPI App` button to your phone), or the 15-second Telegram veto window.
- Final financial authorization happens strictly inside your authenticated banking/UPI app on your own device.

### 3. Why Polling Is Rate-Limited With Jitter
Unbounded polling triggers BookMyShow WAF/Cloudflare blocks (`403`/`429`) and risks missing the actual ticket drop:
- `Config` enforces `polling.interval_seconds >= 60` (and `hot_windows` `>= 60` with `jitter_seconds >= 15`) using a **single** persistent `BrowserSession` (`data/profile`).
- Randomized jitter avoids predictable robotic request cadences.
- `Watcher._fetch()` tracks consecutive `BlockedError` responses, applies exponential backoff (`base * 2**consecutive_blocks`, capped at 30 minutes), and halts cleanly with `FailureCode.RATE_LIMITED` after `3` consecutive blocks.
