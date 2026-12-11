"""SQLite persistence: snapshots, events, runs, and the single-shot payment lock."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .models import FailureCode

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    show_key     TEXT PRIMARY KEY,      -- venue|date|time|format
    venue        TEXT NOT NULL,
    show_date    TEXT NOT NULL,
    show_time    TEXT NOT NULL,
    status       TEXT NOT NULL,
    min_price    REAL,
    max_price    REAL,
    url          TEXT,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    kind       TEXT NOT NULL,
    payload    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    ended_at    TEXT,
    mode        TEXT NOT NULL,
    outcome     TEXT
);
-- Exactly one row per run that ever clicked Pay. Survives crashes/restarts.
CREATE TABLE IF NOT EXISTS pay_lock (
    run_id      INTEGER PRIMARY KEY,
    clicked_at  TEXT NOT NULL,
    show_key    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), isolation_level=None)  # autocommit
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise

    # --- kv ---------------------------------------------------------------
    def get(self, k: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return row["v"] if row else default

    def set(self, k: str, v: str) -> None:
        self.conn.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    def delete(self, k: str) -> None:
        self.conn.execute("DELETE FROM kv WHERE k=?", (k,))

    # --- events -----------------------------------------------------------
    def log_event(self, kind: str, **payload: Any) -> None:
        self.conn.execute(
            "INSERT INTO events(ts,kind,payload) VALUES(?,?,?)",
            (_now(), kind, json.dumps(payload, default=str)),
        )

    def events(self, kind: str | None = None) -> list[dict]:
        q = "SELECT * FROM events" + (" WHERE kind=?" if kind else "") + " ORDER BY id"
        rows = self.conn.execute(q, (kind,) if kind else ()).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    # --- runs -------------------------------------------------------------
    def start_run(self, mode: str) -> int:
        cur = self.conn.execute("INSERT INTO runs(started_at,mode) VALUES(?,?)", (_now(), mode))
        assert cur.lastrowid is not None
        return int(cur.lastrowid)

    def end_run(self, run_id: int, outcome: str) -> None:
        self.conn.execute("UPDATE runs SET ended_at=?, outcome=? WHERE id=?", (_now(), outcome, run_id))

    # --- snapshots --------------------------------------------------------
    def get_snapshot(self, show_key: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM snapshots WHERE show_key=?", (show_key,)).fetchone()
        return dict(row) if row else None

    def snapshots_for(self, show_date: str) -> dict[str, dict]:
        rows = self.conn.execute("SELECT * FROM snapshots WHERE show_date=?", (show_date,)).fetchall()
        return {r["show_key"]: dict(r) for r in rows}

    def upsert_snapshot(self, *, show_key: str, venue: str, show_date: str, show_time: str,
                        status: str, min_price: float | None, max_price: float | None,
                        url: str | None) -> None:
        now = _now()
        self.conn.execute(
            """INSERT INTO snapshots(show_key,venue,show_date,show_time,status,min_price,max_price,url,first_seen,last_seen)
               VALUES(?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(show_key) DO UPDATE SET status=excluded.status, min_price=excluded.min_price,
                 max_price=excluded.max_price, url=excluded.url, last_seen=excluded.last_seen""",
            (show_key, venue, show_date, show_time, status, min_price, max_price, url, now, now),
        )

    # --- payment lock (single-shot) ------------------------------------------
    def acquire_pay_lock(self, run_id: int, show_key: str) -> bool:
        """Atomically claim the right to click Pay. Returns False if ANY pay click
        has ever been recorded and not explicitly reset by the user."""
        with self.tx() as c:
            if c.execute("SELECT 1 FROM pay_lock LIMIT 1").fetchone():
                return False
            c.execute("INSERT INTO pay_lock(run_id,clicked_at,show_key) VALUES(?,?,?)", (run_id, _now(), show_key))
            return True

    def pay_lock_held(self) -> bool:
        return self.conn.execute("SELECT 1 FROM pay_lock LIMIT 1").fetchone() is not None

    def reset_after_booking(self) -> None:
        """Explicit user action (`showwatch run --reset`)."""
        self.conn.execute("DELETE FROM pay_lock")
        self.delete("halted")
        self.delete("last_failure_code")
        self.delete("qr_retry_count")
        self.set("booking_state", json.dumps({"state": "IDLE", "updated_at": _now(), "detail": {"reason": "user_reset"}}))
        self.log_event("state:IDLE", state="IDLE", reason="user_reset")

    def qr_retry_count(self) -> int:
        raw = self.get("qr_retry_count", "0")
        try:
            return int(raw or "0")
        except ValueError:
            return 0

    def release_expired_qr_lock(self, show_key: str) -> int:
        """Release pay_lock ONLY after verifying an unpaid dynamic UPI QR expired with no booking."""
        next_count = self.qr_retry_count() + 1
        with self.tx() as c:
            c.execute("DELETE FROM pay_lock")
        self.delete("halted")
        self.set("qr_retry_count", str(next_count))
        self.set(
            "booking_state",
            json.dumps({"state": "WATCHING", "updated_at": _now(), "detail": {"reason": "qr_expired_retry", "retry": next_count}}),
        )
        self.log_event("qr_expired_unpaid_lock_released", show_key=show_key, retry=next_count)
        return next_count

    # --- halt flag (auto-stop after hold/booking) ----------------------------
    def halt(self, reason: str | FailureCode, *, failure_code: FailureCode | str | None = None) -> None:
        reason_str = reason.value if isinstance(reason, FailureCode) else str(reason)
        self.set("halted", reason_str)
        code: FailureCode | None = None
        if isinstance(failure_code, FailureCode):
            code = failure_code
        elif isinstance(failure_code, str) and failure_code in FailureCode._value2member_map_:
            code = FailureCode(failure_code)
        elif isinstance(reason, FailureCode):
            code = reason
        else:
            code = FailureCode.from_reason(reason_str)
        if code is not None:
            self.set("last_failure_code", code.value)

    def halted(self) -> str | None:
        return self.get("halted")

    def failure_code(self) -> str | None:
        """Return the structured FailureCode value for the current failure/halt, if any."""
        st = self.get_booking_state()
        state_name = st.get("state")
        detail = st.get("detail") or {}
        if state_name == "CONFIRMED":
            return None
        raw_detail_code = detail.get("failure_code")
        if isinstance(raw_detail_code, str) and raw_detail_code in FailureCode._value2member_map_:
            return raw_detail_code
        stored = self.get("last_failure_code")
        if stored and stored in FailureCode._value2member_map_:
            return stored
        inferred = FailureCode.from_reason(detail.get("reason")) or FailureCode.from_reason(self.halted())
        return inferred.value if inferred else None

    # --- booking state machine ----------------------------------------------
    def set_booking_state(self, state: Any, **detail: Any) -> None:
        state_str = state.value if hasattr(state, "value") else str(state)
        # Crash safety: if pay lock is held, never revert to a pre-pay state
        pre_pay_states = {"IDLE", "WATCHING", "MATCHED", "SEATS_SELECTED", "SUMMARY_VERIFIED"}
        if self.pay_lock_held() and state_str in pre_pay_states:
            return

        if "failure_code" in detail and isinstance(detail["failure_code"], FailureCode):
            detail["failure_code"] = detail["failure_code"].value
        elif state_str in ("FAILED", "EXPIRED") and "failure_code" not in detail:
            inferred = FailureCode.from_reason(detail.get("reason"))
            if inferred is not None:
                detail["failure_code"] = inferred.value

        if detail.get("failure_code") in FailureCode._value2member_map_:
            self.set("last_failure_code", str(detail["failure_code"]))
        elif state_str in ("IDLE", "WATCHING", "CONFIRMED") and not self.halted():
            self.delete("last_failure_code")

        payload = {
            "state": state_str,
            "updated_at": _now(),
            "detail": detail,
        }
        self.set("booking_state", json.dumps(payload))
        self.log_event(f"state:{state_str}", state=state_str, **detail)

    def get_booking_state(self) -> dict[str, Any]:
        raw = self.get("booking_state")
        if raw:
            try:
                data: dict[str, Any] = json.loads(raw)
                if self.pay_lock_held() and data.get("state") in {
                    "IDLE", "WATCHING", "MATCHED", "SEATS_SELECTED", "SUMMARY_VERIFIED"
                }:
                    data["state"] = "PAYMENT_REQUESTED"
                return data
            except json.JSONDecodeError:
                pass
        initial_state = "PAYMENT_REQUESTED" if self.pay_lock_held() else "IDLE"
        return {"state": initial_state, "updated_at": _now(), "detail": {}}
