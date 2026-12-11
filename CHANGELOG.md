# Changelog

## [0.2.0] - 2026-12-10

### Added & Changed
- **Documentation (Part 5)**: Rewrote [README.md](README.md) with accurate test counts (`253`), all environment variables (`BMS_UPI_ID`, `BMS_EMAIL`, `BMS_PHONE`, `NTFY_TOPIC`, `NTFY_SERVER`, `NTFY_AUTH_TOKEN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `WHATSAPP_PHONE`, `WHATSAPP_APIKEY`, `SHOWWATCH_HOME`), full Pydantic config reference, CLI commands, and troubleshooting; updated [config.example.yaml](config.example.yaml); added [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/RUNBOOK.md](docs/RUNBOOK.md); updated [RESPONSIBLE_USE.md](RESPONSIBLE_USE.md); bumped version to `0.2.0`.

## Unreleased — Part 4 (Packaging, Dependencies, CI)

### Safer Ambiguity Decisions Recorded
- **Single source of truth via `pyproject.toml` + `requirements.lock`**: Removed `requirements.txt`, declared `rich` explicitly alongside sensible major-version upper bounds on all runtime and dev dependencies, and generated `requirements.lock` using `pip-tools` (`pip-compile pyproject.toml --extra dev`).
- **Cross-platform Windows API guards**: Guarded `ctypes.windll` / `SetThreadExecutionState` in `app.py`, `OpenProcess` / `CREATE_NEW_PROCESS_GROUP` in `web/server.py` (falling back to POSIX `os.kill(pid, 0)` on Linux/macOS), and PowerShell toast subprocesses in `notify/desktop.py` behind `sys.platform == "win32"` checks.
- **Clean transfer archive (`scripts/make-transfer.ps1`)**: Strictly excludes `.env`, `config.yaml`, `data/`, `.venv/`, caches, logs, dumps, and QR screenshots so sharing or transferring the project never leaks credentials or personal data.

## Unreleased — Part 3 (Reliability & Observability)

### Safer Ambiguity Decisions Recorded
- **`showwatch canary` read-only isolation**: `canary` uses an in-memory `Store(":memory:")` so probing showtimes or selector resolution never modifies `data/showwatch.db`, `snapshots`, `booking_state`, or `pay_lock`, and exits with code `1` (after alerting configured notifiers) whenever `0` shows parse or required selectors fail to resolve.
- **Liveness heartbeat vs. hourly chat notification**: `_run_live` now updates `last_heartbeat` in SQLite on every successful poll cycle while keeping chat/push heartbeat messages throttled by `notify.heartbeat_hours`, so `notify.stale_heartbeat_minutes` (default `15` minutes) accurately detects hung or silently terminated watchers without spamming notifications.
- **Preserving `WATCHING` state on unclean hangs in dashboard**: Dashboard status only harmonizes `WATCHING -> IDLE` when an explicit `data/STOP` file is present; if a watcher process hangs or dies unexpectedly without `STOP`, `WATCHING` is preserved so stale-heartbeat detection (`Watching (STALE)`) fires visibly.

## Unreleased — Part 2 (Dashboard Security & Robustness)

### Safer Ambiguity Decisions Recorded
- **Removed CORS headers entirely instead of dynamic `Access-Control-Allow-Origin`**: Every `fetch` and `EventSource` in `src/showwatch/web/index.html` is relative and same-origin (`/api/...`), so omitting `Access-Control-Allow-Origin` enforces strict browser Same-Origin Policy on every port (`--port 8080`, `--port 9000`, etc.) without trusting reflected origins.
- **`Origin` / `Referer` / `Sec-Fetch-Site` validation on `POST` mutations**: Browsers always send `Origin` (and `Sec-Fetch-Site`) on `POST` requests; any `POST` carrying an `Origin`, `Referer`, or `Sec-Fetch-Site` header that does not strictly match `http://127.0.0.1:<bound_port>` or `http://localhost:<bound_port>` (including `Origin: null`, empty `Origin`, wrong scheme, or wrong port) is rejected with `403`. Non-browser local HTTP clients that omit both `Origin` and `Referer` (such as `urllib.request` in existing CLI/integration tests) must still pass strict `Host` validation (`127.0.0.1:<port>` or `localhost:<port>`) and constant-time `X-ShowWatch-Token` CSRF verification.
- **Constant-time CSRF check with header/body agreement**: Switched CSRF verification to `secrets.compare_digest` and rejected requests where both header and body tokens are supplied unless both match `_SESSION_TOKEN`.

## Unreleased — Part 1 (Correctness & Test Quality)

### Safer Ambiguity Decisions Recorded
- **Crash recovery when `pay_lock` is held without `halted` flag**: When ShowWatch restarts after crashing mid-`PAYMENT_REQUESTED` (after `acquire_pay_lock`, before `await_confirmation` writes `halted`), both `cli.py run` and `app.py _run_live` now fail closed—refusing to launch a browser or poll BookMyShow until explicit `showwatch run --reset`.
- **`PaymentAborted` inside multi-match `assist_and_pay`**: Re-raised immediately rather than falling through `except Exception: continue` to subsequent matched shows, preventing seat holds on secondary shows after a payment-lock abort.
- **Veto `Cancel` racing `veto_seconds` timeout**: Added a final non-blocking `getUpdates` drain after the deadline and gave `"cancel"` strict precedence over `"pay_now"` and `"timeout"`, while ignoring callback queries explicitly tied to older `message_id`s.
- **Aisle gaps with consecutive seat numbers**: Treated any `col_index` jump `> 1` (when column indices are populated) or physical `x` gap `> 1.8 * width` as an aisle break (non-contiguous), while allowing monotonic descending (`-1`) seat numbers so right-to-left numbered auditoriums still match contiguous blocks.
- **Hermetic test sandbox**: Added an autouse `conftest.py` fixture redirecting `showwatch.paths` to `tmp_path` so running `pytest` never touches user `config.yaml`, `.env`, or `data/`.
