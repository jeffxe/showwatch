# ShowWatch

Local-first BookMyShow show watcher and human-approved booking assistant. ShowWatch monitors showtimes, notifies you via **ntfy.sh**, **Telegram**, **WhatsApp (CallMeBot)**, and **Desktop** alerts, automates seat selection up to the verified order summary, and hands financial approval strictly to you.

> See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for system diagrams and design rationale, [docs/RUNBOOK.md](docs/RUNBOOK.md) for pre-release checks and failure-code recovery, and [RESPONSIBLE_USE.md](RESPONSIBLE_USE.md) for usage boundaries.

---

## Key Safety Guarantees

1. **Single-Shot Atomic Payment Lock**: `pay_lock` is acquired in an atomic SQLite transaction (`BEGIN IMMEDIATE`) before clicking Pay or Scan QR. Once held, a second payment click cannot run across restarts without an explicit `showwatch run --reset` (which checks BookMyShow *Your Orders* when state was `PAYMENT_REQUESTED`).
2. **Kill Switch Default OFF**: `payment.auto_select_payment` defaults to `false`, halting at `SUMMARY_VERIFIED` for manual review.
3. **Strict Order Summary Verification**: Movie title, venue, ticket count, seat labels, and `max_total_price` (inclusive of convenience fees) must all match `config.yaml` before payment is attempted.
4. **Human Approval Only**: ShowWatch never stores or enters UPI PINs, OTPs, CVVs, or card numbers, and never solves or bypasses CAPTCHAs.
5. **Responsible Rate Limits**: Minimum `60s` polling interval with jitter, single persistent browser instance, and exponential backoff + automatic halt after 3 consecutive HTTP `403`/`429` blocks.

---

## Installation

Requires **Python 3.11+** and Google Chrome / Playwright Chromium. Dependencies are managed in `pyproject.toml` (with pinned resolutions in `requirements.lock`).

### Windows (PowerShell)

```powershell
cd C:\showwatch
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m playwright install chromium
```

### Linux / macOS

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m playwright install chromium
```

---

## Environment Variables (`.env`)

Create `.env` in the project root (or `$SHOWWATCH_HOME/.env`). **Never** put secrets in `config.yaml`.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `BMS_UPI_ID` | Only for UPI VPA collect | — | Your UPI ID (VPA) filled only if BookMyShow presents a VPA collect input (`payment.upi_input`). |
| `BMS_EMAIL` | Recommended | — | Auto-fills BookMyShow's guest Contact Details modal (`#deemed-email`) if session cookies expire before order summary. |
| `BMS_PHONE` | Recommended | — | Auto-fills BookMyShow's guest Contact Details modal (`#deemed-mobile-number`) alongside `BMS_EMAIL`. |
| `NTFY_TOPIC` | If `notify.ntfy: true` | — | ntfy.sh topic name for instant alerts, live UPI QR PNG uploads, and 1-tap `Open UPI App` actions. |
| `NTFY_SERVER` | Optional | `https://ntfy.sh` | Custom/self-hosted ntfy server base URL. |
| `NTFY_AUTH_TOKEN` | Optional | — | Bearer token if your ntfy topic requires authentication. |
| `TELEGRAM_BOT_TOKEN` | If `notify.telegram: true` | — | Telegram bot token from `@BotFather` (also powers `Pay Now` / `Cancel` veto buttons). |
| `TELEGRAM_CHAT_ID` | If `notify.telegram: true` | — | Numeric Telegram chat ID for alerts and veto prompts. |
| `WHATSAPP_PHONE` | If `notify.whatsapp: true` | — | WhatsApp phone number (with country code, e.g. `+919876543210`) registered with CallMeBot. |
| `WHATSAPP_APIKEY` | If `notify.whatsapp: true` | — | Personal CallMeBot API key for WhatsApp alerts. |
| `SHOWWATCH_HOME` | Optional | Repo root | Overrides the base directory containing `config.yaml` and `data/`. |

---

## Configuration Reference (`config.yaml`)

Copy [config.example.yaml](config.example.yaml) to `config.yaml`. All fields are strictly validated by Pydantic v2 (`extra="forbid"` in `src/showwatch/config.py`):

### Top-Level (`Config`)
| Key | Type | Default | Constraints / Notes |
|---|---|---|---|
| `city` | `str` | `"coimbatore"` | Normalized to lowercase stripped string. |
| `movie` | `Movie` | *required* | Target movie specification. |
| `theatres` | `list[str]` | *required* | Non-empty priority list (case-insensitive word match across venue, screen, and format). Inline override dicts `{name: ..., ...}` are also accepted. |
| `theatre_overrides` | `dict[str, TheatreOverride]` | `{}` | Optional per-theatre overrides keyed by theatre substring. |
| `dates` | `list[date]` | *required* | Non-empty list of `YYYY-MM-DD` dates. |
| `time_window` | `TimeWindow` | *required* | `{start, end}` (`end > start`). |
| `seats` | `Seats` | *required* | Seat selection preferences. |
| `max_price_per_ticket` | `float` | *required* | `> 0` (INR per ticket before fees). |
| `max_total_price` | `float \| None` | `None` | If omitted, defaults to `round(max_price_per_ticket * seats.count * 1.2, 2)`. Must be `>= max_price_per_ticket * seats.count`. |
| `payment` | `Payment` | *required* | Payment guard & kill-switch settings. |
| `polling` | `Polling` | `Polling()` | Polling cadence, active hours, and hot windows. |
| `assist` | `Assist` | `Assist()` | Seat-selection automation settings. |
| `notify` | `Notify` | `Notify()` | Notification channels and heartbeat thresholds. |

### Sub-Models
- **`movie` (`Movie`)**: `name` (`str`, min length 1), `language` (`str | None = None`), `format` (`"2D" | "3D" | "IMAX" | "IMAX 3D" | "4DX" | "4DX 3D" | "ICE"`, default `"2D"`), `formats` (`list[...] | None = None`), `event_code` (`^ET\d{6,10}$ | None`), `slug` (`^[a-z0-9-]+$ | None`).
- **`theatre_overrides.<name>` (`TheatreOverride`)**: `name` (`str | None = None`), `max_price_per_ticket` (`float | None`, `> 0`), `preferred_rows` (`list[str] | None`), `avoid_rows` (`list[str] | None`).
- **`seats` (`Seats`)**: `count` (`1..10`), `preferred_rows` (`list[str] = []`, uppercased), `avoid_rows` (`list[str] = []`, uppercased), `zone` (`"center" | "any" | "aisle"`, default `"center"`), `allow_split` (`bool = false`), `allow_stacked_fallback` (`bool = false`, enables Tier-2 adjacent-row `3+2` fallback when `count >= 3`).
- **`payment` (`Payment`)**: `method_label` (`str = "UPI"`, 1–60 chars; rejects card numbers and UPI IDs), `auto_select_payment` (`bool = false`), `veto_seconds` (`0..300`, default `15`), `auto_retry_expired_qr` (`bool = true`), `max_qr_retries` (`0..5`, default `2`).
- **`polling` (`Polling`)**: `interval_seconds` (`>= 60`, default `120`), `jitter_seconds` (`0..600`, default `30`), `active_hours` (`{start: "08:00", end: "23:30"}`, supports cross-midnight), `hot_windows` (`list[{start, end, interval_seconds >= 60, jitter_seconds 15..600}]`, default `[]`).
- **`assist` (`Assist`)**: `enabled` (`bool = true`), `seat_hold_wait_seconds` (`60..1800`, default `600`).
- **`notify` (`Notify`)**: `telegram` (`true`), `desktop` (`true`), `ntfy` (`true`), `whatsapp` (`true`), `heartbeat_hours` (`1..24`, default `1`), `stale_heartbeat_minutes` (`1..1440`, default `15`).

---

## CLI Commands

Run via `.\.venv\Scripts\python.exe -m showwatch.cli <command>` (Windows) or `.venv/bin/python -m showwatch.cli <command>` (Linux/macOS):

| Command | Options | Description |
|---|---|---|
| `run` | `-c/--config`, `--reset`, `-v` | Starts the watcher loop and booking assistant (or clears halt/pay lock with `--reset` after verifying *Your Orders*). |
| `dry-run` | `-c/--config`, `--once/--no-once`, `--html`, `--date`, `--list-movies`, `-v` | Parses showtimes and prints matches/rejections without clicking or alerting. |
| `canary` | `-c/--config`, `--html`, `--date`, `--selectors`, `-v` | Read-only parse + selector validation; alerts notifiers and exits `1` if `0` shows parse or required selectors fail. |
| `preflight` | `-c/--config` | Runs the GO / NO-GO readiness checklist (config, `.env` channels, selectors, browser profile, DB lock). |
| `test-notify` | `-c/--config` | Sends a test notification across all enabled channels. |
| `login` | — | Opens the persistent Playwright browser (`data/profile`) for manual BookMyShow login. |
| `dashboard` | `-p/--port` (default `8080`) | Starts the localhost-only (`127.0.0.1`) web dashboard with Host/Origin/CSRF protection. |
| `status` | `-c/--config`, `--stale-minutes` | Prints state, structured `FailureCode`, heartbeat staleness (`STALE` warning if overdue), lock status, and recent events. |
| `stop` | — | Creates `data/STOP` to gracefully stop a running watcher before its next action. |
| `rehearse` | `-c/--config`, `-v` | Runs end-to-end up to UPI payment request so you can decline in your UPI app and verify safe cleanup. |

Helper scripts:
- Windows: [dashboard.bat](dashboard.bat), [run.bat](run.bat), [dry-run.bat](dry-run.bat), [login.bat](login.bat), [start-all.bat](start-all.bat), [scripts/install-task.bat](scripts/install-task.bat), [scripts/make-transfer.ps1](scripts/make-transfer.ps1).
- Linux / macOS: [run.sh](run.sh).
- Fixture sanitizer: `python scripts/refresh_fixtures.py --input raw.html --output tests/fixtures/clean.html`.

---

## Automated Verification

```powershell
# Run full test suite (253 tests, -W error::RuntimeWarning)
.\.venv\Scripts\python.exe -m pytest

# Lint & type-check
.\.venv\Scripts\python.exe -m ruff check src tests scripts
.\.venv\Scripts\python.exe -m mypy src
```

---

## Troubleshooting

- **`ShowWatch is halted` or `payment lock is held`**: Check BookMyShow *Your Orders* first. If no booking exists, run `showwatch run --reset`.
- **`WATCHING (STALE)` in `showwatch status` or dashboard**: No poll heartbeat was recorded within `notify.stale_heartbeat_minutes`. Check `data/logs/showwatch-*.jsonl`, confirm the watcher process is alive, and restart `showwatch run`.
- **Dashboard returns `403 Forbidden`**: Access the dashboard strictly via `http://127.0.0.1:<port>` or `http://localhost:<port>` (matching `--port`), and refresh (`F5`) if the dashboard server was restarted so the page gets the new session CSRF token.
- **Windows Application Control blocks `.venv\Scripts\pytest.exe` / `pip.exe`**: Always invoke modules through Python directly: `.\.venv\Scripts\python.exe -m pytest` (and `-m pip`, `-m ruff`, `-m mypy`).
- **`selector_missing` or `canary_zero_shows` alert**: BookMyShow's markup may have changed. Save the page via [scripts/refresh_fixtures.py](scripts/refresh_fixtures.py) (which strips personal data) and update [src/showwatch/selectors.yaml](src/showwatch/selectors.yaml).
