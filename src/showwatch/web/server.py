"""ShowWatch Web Dashboard Server.

Provides a calm, elegant local web dashboard (http://127.0.0.1:8080) allowing the user
to monitor and configure booking assistance for any movie with end-to-end safety.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlparse

import yaml

from .. import paths
from ..config import Config, load_config
from ..logging_setup import get_logger
from ..matcher import Match, evaluate
from ..models import Availability, BookingState, FailureCode, PriceTier, ShowTime, is_heartbeat_stale
from ..store import Store

log = get_logger(__name__)

# Global watcher process reference
_WATCHER_LOCK = threading.Lock()
_WATCHER_PROC: subprocess.Popen | None = None
_LAST_DRY_RUN_RESULT: dict[str, Any] | None = None

# Cryptographically random per-session token protecting POST mutations
_SESSION_TOKEN: str = secrets.token_hex(24)

# Maximum accepted JSON POST payload size (256 KiB)
_MAX_POST_BYTES: int = 256 * 1024


@contextmanager
def _open_store() -> Iterator[Store]:
    """Open SQLite Store and ensure the connection is closed after each request."""
    store = Store(paths.DB_PATH)
    try:
        yield store
    finally:
        try:
            store.conn.close()
        except Exception:
            pass


def is_pid_alive(pid: int | None) -> bool:
    """Check if process ID is alive on Windows or POSIX platforms."""
    if not pid:
        return False
    try:
        pid_int = int(pid)
        if pid_int <= 0:
            return False
    except (TypeError, ValueError):
        return False

    if sys.platform == "win32":
        try:
            import ctypes
            windll = getattr(ctypes, "windll", None)
            if windll is None:
                return False
            kernel32 = windll.kernel32
            handle = kernel32.OpenProcess(0x1000, 0, pid_int)
            if handle:
                kernel32.CloseHandle(handle)
                return True
        except Exception:
            return False
        return False

    try:
        os.kill(pid_int, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def sanitize_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Redact sensitive fields (tokens, secrets, upi_id)."""
    safe: dict[str, Any] = json.loads(json.dumps(cfg, default=str))
    if "telegram" in safe and isinstance(safe["telegram"], dict):
        if safe["telegram"].get("bot_token"):
            safe["telegram"]["bot_token"] = "••••••••"
        if safe["telegram"].get("chat_id"):
            safe["telegram"]["chat_id"] = "••••••••"
    if "payment" in safe and isinstance(safe["payment"], dict):
        safe["payment"].pop("upi_id", None)
        safe["payment"].pop("password", None)
    return safe


def get_shows_with_status(store: Store, cfg: Config | None) -> list[dict[str, Any]]:
    """Return all snapshot shows evaluated against active config."""
    rows = store.conn.execute(
        "SELECT * FROM snapshots ORDER BY show_date, show_time"
    ).fetchall()
    shows_out = []
    for r in rows:
        d = dict(r)
        is_match = False
        rejection_reason = None
        if cfg:
            try:
                s_date = datetime.strptime(d["show_date"], "%Y-%m-%d").date()
                s_time = datetime.strptime(d["show_time"], "%H:%M").time()
                status_val = d.get("status", "available").lower()
                status_enum = (
                    Availability(status_val)
                    if status_val in Availability._value2member_map_
                    else Availability.AVAILABLE
                )
                prices = []
                if d.get("min_price") is not None:
                    prices.append(PriceTier(name="", price=float(d["min_price"])))

                show_key_parts = (d.get("show_key") or "").split("|")
                screen_val = show_key_parts[3].strip() if len(show_key_parts) > 3 and show_key_parts[3].strip() else None

                st = ShowTime(
                    venue=d["venue"],
                    show_date=s_date,
                    show_time=s_time,
                    status=status_enum,
                    prices=prices,
                    url=d.get("url") or "",
                    screen=screen_val,
                )
                ev = evaluate(st, cfg)
                if isinstance(ev, Match):
                    is_match = True
                else:
                    rejection_reason = ev.reason
            except Exception:
                pass

        price_str = "Price n/a"
        if d.get("min_price") is not None:
            if d.get("max_price") is not None and d["max_price"] != d["min_price"]:
                price_str = f"₹{int(d['min_price'])} - ₹{int(d['max_price'])}"
            else:
                price_str = f"₹{int(d['min_price'])}"

        shows_out.append(
            {
                "show_key": d.get("show_key"),
                "venue": d.get("venue"),
                "show_date": d.get("show_date"),
                "show_time": d.get("show_time"),
                "status": d.get("status", "AVAILABLE"),
                "price_display": price_str,
                "is_match": is_match,
                "rejection_reason": rejection_reason,
                "url": d.get("url"),
                "last_seen": d.get("last_seen"),
            }
        )
    return shows_out


def get_timeline_events(store: Store, limit: int = 20) -> list[dict[str, Any]]:
    """Return last N events formatted for the UI timeline."""
    raw_events = sorted(store.events(), key=lambda e: (e.get("ts", ""), e.get("id", 0)))[-limit:]
    out = []
    for e in reversed(raw_events):
        kind = e.get("kind", "")
        payload = e.get("payload", {})
        ts = e.get("ts", "")
        time_display = ts.split("T")[-1] if "T" in ts else ts

        icon = "📌"
        title = kind
        desc = ""

        if kind == "match_found" or kind == "state:MATCHED":
            icon = "🎯"
            title = "Match Found"
            desc = payload.get("venue", "") or payload.get("show_key", "")
        elif kind == "seats_selected" or kind == "state:SEATS_SELECTED":
            icon = "💺"
            title = "Seats Selected"
            seats = payload.get("seats", [])
            desc = (
                f"Selected {len(seats)} seats: {', '.join(seats)}"
                if seats
                else "Contiguous seats held"
            )
        elif kind == "summary_verified" or kind == "state:SUMMARY_VERIFIED":
            icon = "📋"
            title = "Summary Verified"
            total = payload.get("total")
            desc = f"Total ₹{total} within budget cap" if total else "All booking details verified"
        elif kind == "pay_clicked" or kind == "state:PAYMENT_REQUESTED":
            icon = "💳"
            title = "Payment Requested"
            desc = "UPI collect request sent. Approve in your UPI app!"
        elif kind == "upi_request_sent":
            icon = "📲"
            title = "UPI Request Sent"
            desc = "Payment request sent to your UPI ID"
        elif kind == "state:CONFIRMED" or kind == "booking_confirmed":
            icon = "🎉"
            title = "Booking Successful"
            b_id = payload.get("booking_id", "")
            desc = f"Booking ID: {b_id}" if b_id else "Tickets confirmed successfully!"
        elif kind == "state:WATCHING":
            icon = "👁️"
            title = "Monitoring Started"
            desc = "Actively watching BookMyShow for showtimes"
        elif kind == "state:IDLE":
            icon = "⏸️"
            title = "Monitor Stopped"
            desc = payload.get("reason", "Ready to start")
        elif kind == "state:FAILED":
            icon = "❌"
            title = "Booking Failed"
            inferred_fc = FailureCode.from_reason(payload.get("reason"))
            fc = payload.get("failure_code") or (inferred_fc.value if inferred_fc is not None else None)
            reason_txt = payload.get("reason", "Stopped safely")
            desc = f"[{fc}] {reason_txt}" if fc and fc not in str(reason_txt) else str(reason_txt)
        elif kind == "failure":
            icon = "⚠️"
            fc = payload.get("failure_code", "unexpected_error")
            title = f"Failure ({fc})"
            desc = payload.get("error") or ", ".join(payload.get("reasons", [])) or str(fc)
        elif kind == "poll":
            icon = "🔄"
            title = "Showtime Check"
            desc = f"Checked theatres ({payload.get('shows_found', 0)} shows visible)"
        elif kind == "alert":
            icon = "🔔"
            title = "Urgent Notification"
            desc = payload.get("text", "")[:80]
        else:
            title = kind.replace("state:", "").replace("_", " ").title()
            if isinstance(payload, dict):
                desc = ", ".join(f"{k}: {v}" for k, v in payload.items() if k not in ("state",))[:80]
            else:
                desc = str(payload)[:80]

        out.append(
            {
                "id": e.get("id"),
                "ts": ts,
                "time_display": time_display,
                "icon": icon,
                "title": title,
                "desc": desc,
                "kind": kind,
            }
        )
    return out


def get_full_dashboard_payload() -> dict[str, Any]:
    """Compile comprehensive dashboard status payload."""
    global _WATCHER_PROC
    with _WATCHER_LOCK:
        is_running = False
        if _WATCHER_PROC is not None:
            if _WATCHER_PROC.poll() is None:
                is_running = True
            else:
                _WATCHER_PROC = None

    with _open_store() as store:
        state_info = store.get_booking_state()
        persisted_pid = state_info.get("detail", {}).get("pid")
        if not is_running and persisted_pid and is_pid_alive(persisted_pid):
            is_running = True

        halted = store.halted()
        pay_locked = store.pay_lock_held()
        stop_exists = paths.STOP_FILE.exists()
        state_info = store.get_booking_state()
        raw_db_state = state_info.get("state", "IDLE" if not is_running else "WATCHING")

        # Harmonize state while preserving WATCHING on unexpected hangs so STALE warning fires
        if is_running and raw_db_state == "IDLE":
            current_state = "WATCHING"
        elif not is_running and raw_db_state == "WATCHING" and stop_exists:
            current_state = "IDLE"
        else:
            current_state = raw_db_state

        # Load and sanitize config
        cfg_raw: dict[str, Any] = {}
        cfg_obj: Config | None = None
        config_file = paths.ROOT / "config.yaml"
        if config_file.exists():
            try:
                with config_file.open(encoding="utf-8") as f:
                    cfg_raw = yaml.safe_load(f) or {}
                cfg_obj = Config.model_validate(cfg_raw)
            except Exception:
                pass

        stale_minutes = (
            cfg_obj.notify.stale_heartbeat_minutes
            if cfg_obj is not None
            else int(cfg_raw.get("notify", {}).get("stale_heartbeat_minutes", 15) or 15)
        )
        last_heartbeat = store.get("last_heartbeat")
        heartbeat_stale, heartbeat_age_seconds = is_heartbeat_stale(
            current_state,
            last_heartbeat,
            stale_minutes,
        )
        stale_warning = (
            f"STALE: state is WATCHING with no heartbeat within {stale_minutes}m"
            if heartbeat_stale
            else None
        )
        failure_code = store.failure_code()

        # Status pill mapping
        state_labels = {
            "WATCHING": "Watching",
            "MATCHED": "Match found",
            "SEATS_SELECTED": "Seats selected",
            "SUMMARY_VERIFIED": "Summary verified",
            "PAYMENT_REQUESTED": "Awaiting your approval",
            "CONFIRMED": "Booked",
            "FAILED": "Stopped",
            "EXPIRED": "Expired",
            "IDLE": "Stopped",
        }
        status_label = state_labels.get(current_state, current_state.title())
        if heartbeat_stale:
            status_label = "Watching (STALE)"
        elif failure_code and current_state in ("FAILED", "EXPIRED"):
            status_label = f"{status_label} ({failure_code})"

        # Calculate hold timer remaining if PAYMENT_REQUESTED
        hold_remaining_seconds: int | None = None
        if current_state == "PAYMENT_REQUESTED":
            updated_at_str = state_info.get("updated_at")
            hold_duration = state_info.get("detail", {}).get("hold_timer", 480)
            if updated_at_str:
                try:
                    up_dt = datetime.fromisoformat(updated_at_str)
                    elapsed = (datetime.now() - up_dt).total_seconds()
                    hold_remaining_seconds = max(0, int(hold_duration - elapsed))
                except Exception:
                    hold_remaining_seconds = hold_duration

        safe_cfg = sanitize_config(cfg_raw)
        auto_pay_enabled = bool(
            safe_cfg.get("payment", {}).get("auto_select_payment", False)
        )
        upi_configured = bool(os.getenv("BMS_UPI_ID"))

        shows = get_shows_with_status(store, cfg_obj)
        events = get_timeline_events(store, limit=20)

        # Next poll interval (account for active hot_windows)
        poll_interval = safe_cfg.get("polling", {}).get("interval_seconds", 120)
        hot_active = False
        if cfg_obj is not None:
            now_t = datetime.now().time()
            for hw in cfg_obj.polling.hot_windows:
                if hw.contains(now_t):
                    poll_interval = max(60, hw.interval_seconds)
                    hot_active = True
                    break

        last_login_raw = store.get("last_login_check")
        last_login_info = json.loads(last_login_raw) if last_login_raw else None
    detail_dict = state_info.get("detail", {})
    upi_uri = detail_dict.get("upi_uri") if current_state == "PAYMENT_REQUESTED" else None

    return {
        "is_running": is_running,
        "state": current_state,
        "state_detail": detail_dict,
        "status_label": status_label,
        "failure_code": failure_code,
        "halted": halted,
        "pay_locked": pay_locked,
        "stop_requested": stop_exists,
        "payment_requested": (current_state == "PAYMENT_REQUESTED"),
        "qr_available": (current_state == "PAYMENT_REQUESTED" and (paths.DUMP_DIR / "latest_upi_qr.png").exists()),
        "upi_uri": upi_uri,
        "hold_remaining_seconds": hold_remaining_seconds,
        "poll_interval_seconds": poll_interval,
        "hot_window_active": hot_active,
        "auto_payment_enabled": auto_pay_enabled,
        "upi_configured": upi_configured,
        "last_heartbeat": last_heartbeat,
        "heartbeat_stale": heartbeat_stale,
        "heartbeat_age_seconds": heartbeat_age_seconds,
        "stale_heartbeat_minutes": stale_minutes,
        "stale_warning": stale_warning,
        "last_login_info": last_login_info,
        "config": safe_cfg,
        "shows": shows,
        "events": events,
        "last_dry_run": _LAST_DRY_RUN_RESULT,
    }


def start_watcher_process() -> tuple[bool, str]:
    global _WATCHER_PROC
    with _WATCHER_LOCK:
        if _WATCHER_PROC is not None and _WATCHER_PROC.poll() is None:
            return False, "Watcher is already running."

        paths.ensure_dirs()
        paths.STOP_FILE.unlink(missing_ok=True)

        python_exe = sys.executable
        venv_py = paths.ROOT / ".venv" / "Scripts" / "python.exe"
        if venv_py.exists():
            python_exe = str(venv_py)

        try:
            creation_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if sys.platform == "win32" else 0
            _WATCHER_PROC = subprocess.Popen(
                [python_exe, "-m", "showwatch.cli", "run"],
                cwd=str(paths.ROOT),
                creationflags=creation_flags,
            )
            with _open_store() as store:
                store.set_booking_state(BookingState.WATCHING, pid=_WATCHER_PROC.pid)
            return True, f"Watcher started (PID {_WATCHER_PROC.pid})"
        except Exception as e:
            return False, f"Failed to start watcher: {e}"


def stop_watcher_process() -> tuple[bool, str]:
    global _WATCHER_PROC
    paths.ensure_dirs()
    paths.STOP_FILE.write_text("stop requested by dashboard\n", encoding="utf-8")

    with _WATCHER_LOCK:
        if _WATCHER_PROC is not None and _WATCHER_PROC.poll() is None:
            try:
                _WATCHER_PROC.terminate()
            except Exception:
                pass
            _WATCHER_PROC = None

    with _open_store() as store:
        if not store.pay_lock_held():
            store.set_booking_state(BookingState.IDLE, reason="user_stopped")

    return True, "Watcher stopped."


def reset_store_state() -> tuple[bool, str]:
    stop_watcher_process()
    paths.STOP_FILE.unlink(missing_ok=True)
    with _open_store() as store:
        store.reset_after_booking()
    return True, "Halt and payment lock cleared successfully."


def run_instant_check() -> dict[str, Any]:
    """Execute a single dry-run poll synchronously or report active watcher status."""
    global _LAST_DRY_RUN_RESULT
    with _WATCHER_LOCK:
        if _WATCHER_PROC is not None and _WATCHER_PROC.poll() is None:
            with _open_store() as store:
                snapshots = store.conn.execute(
                    "SELECT * FROM snapshots ORDER BY last_seen DESC LIMIT 20"
                ).fetchall()
            shows_text = "\n".join(
                f"• {r['venue']} | {r['show_time']} | {r['status']}" for r in snapshots
            )
            _LAST_DRY_RUN_RESULT = {
                "timestamp": datetime.now().isoformat(timespec="seconds"),
                "exit_code": 0,
                "output": (
                    "🟢 Active background monitor is running and polling automatically!\n\n"
                    f"Latest showtimes tracked:\n{shows_text or 'No shows open yet.'}"
                ),
            }
            return _LAST_DRY_RUN_RESULT

    python_exe = sys.executable
    venv_py = paths.ROOT / ".venv" / "Scripts" / "python.exe"
    if venv_py.exists():
        python_exe = str(venv_py)

    try:
        res = subprocess.run(
            [python_exe, "-m", "showwatch.cli", "dry-run", "--once"],
            cwd=str(paths.ROOT),
            capture_output=True,
            text=True,
            timeout=40,
        )
        output = res.stdout + ("\n" + res.stderr if res.stderr else "")
        _LAST_DRY_RUN_RESULT = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "exit_code": res.returncode,
            "output": output,
        }
        return _LAST_DRY_RUN_RESULT
    except subprocess.TimeoutExpired:
        _LAST_DRY_RUN_RESULT = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "exit_code": -1,
            "output": "Dry run check timed out after 40 seconds.",
        }
        return _LAST_DRY_RUN_RESULT
    except Exception as e:
        _LAST_DRY_RUN_RESULT = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "exit_code": -1,
            "output": f"Error running check: {e}",
        }
        return _LAST_DRY_RUN_RESULT


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy standard HTTP access logs
        return

    def _bound_port(self) -> int:
        addr = self.server.server_address
        assert isinstance(addr, tuple)
        return int(addr[1])

    def _allowed_hosts(self) -> set[str]:
        port = self._bound_port()
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _allowed_origins(self) -> set[str]:
        port = self._bound_port()
        return {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    def _validate_host(self) -> bool:
        """Allow only `127.0.0.1:<port>` and `localhost:<port>` to block DNS rebinding."""
        host_values = self.headers.get_all("Host") or []
        if len(host_values) != 1:
            return False
        raw = host_values[0].strip().lower()
        return raw in self._allowed_hosts()

    def _validate_post_origin(self) -> bool:
        """Validate Origin (and Referer / Sec-Fetch-Site when present) on POST mutations."""
        allowed = self._allowed_origins()

        sec_site = self.headers.get("Sec-Fetch-Site")
        if sec_site is not None and sec_site.strip().lower() not in ("same-origin", "none"):
            return False

        if "Origin" in self.headers:
            origin_values = self.headers.get_all("Origin") or []
            if len(origin_values) != 1:
                return False
            origin = origin_values[0].strip().lower()
            return origin in allowed

        if "Referer" in self.headers:
            ref_raw = (self.headers.get("Referer") or "").strip()
            parsed_ref = urlparse(ref_raw)
            if not parsed_ref.scheme or not parsed_ref.netloc or "@" in parsed_ref.netloc:
                return False
            ref_origin = f"{parsed_ref.scheme.lower()}://{parsed_ref.netloc.lower()}"
            return ref_origin in allowed

        return True

    @staticmethod
    def _validate_csrf_token(token_hdr: Any, token_body: Any) -> bool:
        hdr_str = token_hdr if isinstance(token_hdr, str) else None
        body_str = token_body if isinstance(token_body, str) else None
        if hdr_str is None and body_str is None:
            return False
        if hdr_str is not None and not secrets.compare_digest(hdr_str, _SESSION_TOKEN):
            return False
        if body_str is not None and not secrets.compare_digest(body_str, _SESSION_TOKEN):
            return False
        return True

    def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        payload = json.dumps(data, default=str).encode("utf-8")
        if status >= 400:
            self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(payload)

    def _send_html(self, html_str: str) -> None:
        payload = html_str.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(payload)

    def _drain_small_body(self) -> None:
        """Drain small unread request body before sending an early 4xx response to avoid TCP RST on Windows."""
        try:
            raw_len = self.headers.get("Content-Length")
            if raw_len:
                n = int(raw_len)
                if 0 < n <= _MAX_POST_BYTES:
                    self.rfile.read(n)
        except Exception:
            pass

    def do_OPTIONS(self) -> None:
        if not self._validate_host():
            self._send_json({"success": False, "error": "Forbidden: invalid Host header"}, status=HTTPStatus.FORBIDDEN)
            return
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Content-Length", "0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()

    def _reject_unsupported_method(self) -> None:
        if not self._validate_host():
            self._drain_small_body()
            self._send_json({"success": False, "error": "Forbidden: invalid Host header"}, status=HTTPStatus.FORBIDDEN)
            return
        self._drain_small_body()
        self._send_json({"success": False, "error": "Method not allowed"}, status=HTTPStatus.METHOD_NOT_ALLOWED)

    do_PUT = _reject_unsupported_method
    do_DELETE = _reject_unsupported_method
    do_PATCH = _reject_unsupported_method

    def do_GET(self) -> None:
        if not self._validate_host():
            self._send_json({"success": False, "error": "Forbidden: invalid Host header"}, status=HTTPStatus.FORBIDDEN)
            return

        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            html_file = Path(__file__).with_name("index.html")
            if html_file.exists():
                content = html_file.read_text(encoding="utf-8")
                # Inject per-session token safely into the page
                content = content.replace("{{SESSION_TOKEN}}", _SESSION_TOKEN)
                self._send_html(content)
            else:
                self._send_html("<h1>ShowWatch Web Dashboard</h1><p>index.html not found</p>")
            return

        if path == "/api/status":
            self._send_json(get_full_dashboard_payload())
            return

        if path == "/api/shows":
            cfg = None
            config_file = paths.ROOT / "config.yaml"
            if config_file.exists():
                try:
                    cfg = load_config(config_file)
                except Exception:
                    pass
            with _open_store() as store:
                shows = get_shows_with_status(store, cfg)
            self._send_json({"shows": shows, "count": len(shows)})
            return

        if path == "/api/events":
            with _open_store() as store:
                events = get_timeline_events(store, limit=20)
            self._send_json({"events": events, "count": len(events)})
            return

        if path == "/api/qr.png":
            qr_file = paths.DUMP_DIR / "latest_upi_qr.png"
            if qr_file.exists():
                payload = qr_file.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(payload)
            else:
                self._send_json({"error": "QR not available"}, status=HTTPStatus.NOT_FOUND)
            return

        if path == "/api/stream":
            # Server-Sent Events (SSE) live updates — same-origin only, no CORS header
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()

            try:
                while True:
                    sse_payload = get_full_dashboard_payload()
                    msg = f"data: {json.dumps(sse_payload, default=str)}\n\n"
                    self.wfile.write(msg.encode("utf-8"))
                    self.wfile.flush()
                    time.sleep(2.5)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                return

        self.send_error(HTTPStatus.NOT_FOUND, "Endpoint not found")

    def do_POST(self) -> None:
        if not self._validate_host():
            self._drain_small_body()
            self._send_json(
                {"success": False, "error": "Forbidden: invalid Host header"},
                status=HTTPStatus.FORBIDDEN,
            )
            return

        if not self._validate_post_origin():
            self._drain_small_body()
            self._send_json(
                {"success": False, "error": "Forbidden: invalid Origin header"},
                status=HTTPStatus.FORBIDDEN,
            )
            return

        parsed = urlparse(self.path)
        path = parsed.path

        raw_len = self.headers.get("Content-Length", "0")
        try:
            content_length = int(raw_len)
        except ValueError:
            self._send_json(
                {"success": False, "error": "Invalid Content-Length header"},
                status=HTTPStatus.BAD_REQUEST,
            )
            return

        if content_length < 0:
            self._send_json(
                {"success": False, "error": "Negative Content-Length header"},
                status=HTTPStatus.BAD_REQUEST,
            )
            return

        if content_length > _MAX_POST_BYTES:
            self._send_json(
                {"success": False, "error": "Payload too large"},
                status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            )
            return

        body = self.rfile.read(content_length) if content_length > 0 else b"{}"

        try:
            req_data = json.loads(body.decode("utf-8")) if body else {}
        except Exception:
            self._send_json(
                {"success": False, "error": "Invalid JSON body"},
                status=HTTPStatus.BAD_REQUEST,
            )
            return

        if not isinstance(req_data, dict):
            self._send_json(
                {"success": False, "error": "JSON body must be an object"},
                status=HTTPStatus.BAD_REQUEST,
            )
            return

        # Validate per-session CSRF token for all POST routes
        token_hdr = self.headers.get("X-ShowWatch-Token")
        token_body = req_data.get("token")
        if not self._validate_csrf_token(token_hdr, token_body):
            self._send_json(
                {"success": False, "error": "Forbidden: invalid or missing session token"},
                status=HTTPStatus.FORBIDDEN,
            )
            return

        if path == "/api/action/start":
            ok, msg = start_watcher_process()
            self._send_json({"success": ok, "message": msg})
            return

        if path == "/api/action/stop":
            ok, msg = stop_watcher_process()
            self._send_json({"success": ok, "message": msg})
            return

        if path == "/api/action/reset":
            ok, msg = reset_store_state()
            self._send_json({"success": ok, "message": msg})
            return

        if path == "/api/action/dry-run":
            res = run_instant_check()
            self._send_json({"success": True, "result": res})
            return

        if path == "/api/action/toggle-auto-pay":
            # Toggle auto_select_payment safely
            try:
                enable = bool(req_data.get("enabled", False))
                config_file = paths.ROOT / "config.yaml"
                current: dict[str, Any] = {}
                if config_file.exists():
                    with config_file.open(encoding="utf-8") as f:
                        current = yaml.safe_load(f) or {}

                if "payment" not in current or not isinstance(current["payment"], dict):
                    current["payment"] = {}
                current["payment"]["auto_select_payment"] = enable

                # Validate with Pydantic
                Config.model_validate(current)

                with config_file.open("w", encoding="utf-8") as f:
                    yaml.dump(current, f, default_flow_style=False, sort_keys=False)

                self._send_json({
                    "success": True,
                    "auto_select_payment": enable,
                    "message": f"Auto payment request {'enabled' if enable else 'disabled'}."
                })
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/config":
            try:
                config_file = paths.ROOT / "config.yaml"
                current = {}
                if config_file.exists():
                    with config_file.open(encoding="utf-8") as f:
                        current = yaml.safe_load(f) or {}

                # Deep update fields from req_data
                for k, v in req_data.items():
                    if k == "token":
                        continue
                    if isinstance(v, dict) and isinstance(current.get(k), dict):
                        current[k].update(v)
                    else:
                        current[k] = v

                # Normalize movie fields if updated
                if isinstance(req_data.get("movie"), dict) and isinstance(current.get("movie"), dict):
                    m = current["movie"]
                    for opt_key in ("slug", "event_code", "language"):
                        if opt_key in m and isinstance(m[opt_key], str):
                            m[opt_key] = m[opt_key].strip() or None

                    raw_fmt = req_data["movie"].get("format")
                    if isinstance(raw_fmt, str):
                        tokens = [t.strip().upper() for t in raw_fmt.split(",") if t.strip()]
                        if len(tokens) > 1 and "formats" not in req_data["movie"]:
                            m["format"] = tokens[0]
                            m["formats"] = tokens
                        elif tokens:
                            m["format"] = tokens[0]

                    if "formats" in req_data["movie"]:
                        raw_fmts = req_data["movie"]["formats"]
                        if not raw_fmts:
                            m.pop("formats", None)
                        elif isinstance(raw_fmts, list):
                            cleaned_fmts = [str(x).strip().upper() for x in raw_fmts if str(x).strip()]
                            if cleaned_fmts:
                                m["formats"] = cleaned_fmts
                            else:
                                m.pop("formats", None)

                # Validate with Pydantic
                Config.model_validate(current)

                # Write back formatted YAML
                with config_file.open("w", encoding="utf-8") as f:
                    yaml.dump(current, f, default_flow_style=False, sort_keys=False)

                self._send_json({
                    "success": True,
                    "message": "Configuration saved successfully!",
                    "config": sanitize_config(current),
                })
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=HTTPStatus.BAD_REQUEST)
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Action not found")


def create_server(port: int = 8080) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer strictly bound to IPv4 loopback 127.0.0.1."""
    if not isinstance(port, int) or isinstance(port, bool) or not (0 <= port <= 65535):
        raise ValueError(f"Invalid port: {port!r}")
    return ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)


def run_server(port: int = 8080) -> None:
    paths.ensure_dirs()
    # Strictly bind to 127.0.0.1 (local loopback only)
    httpd = create_server(port)
    actual_port = httpd.server_address[1]
    url = f"http://127.0.0.1:{actual_port}"
    print("\n" + "=" * 60)
    print("🎬 ShowWatch Dashboard running at:")
    print(f"👉 {url}")
    print("=" * 60 + "\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping ShowWatch Dashboard server...")
    finally:
        httpd.server_close()
