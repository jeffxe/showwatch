"""Domain models shared by parser, differ, matcher and assist."""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from enum import Enum

from pydantic import BaseModel, Field


class Availability(str, Enum):
    AVAILABLE = "available"
    FILLING_FAST = "filling_fast"
    ALMOST_FULL = "almost_full"
    SOLD_OUT = "sold_out"
    UNKNOWN = "unknown"

    @property
    def bookable(self) -> bool:
        return self in (Availability.AVAILABLE, Availability.FILLING_FAST, Availability.ALMOST_FULL,
                        Availability.UNKNOWN)


class BookingState(str, Enum):
    IDLE = "IDLE"
    WATCHING = "WATCHING"
    MATCHED = "MATCHED"
    SEATS_SELECTED = "SEATS_SELECTED"
    SUMMARY_VERIFIED = "SUMMARY_VERIFIED"
    PAYMENT_REQUESTED = "PAYMENT_REQUESTED"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"


class FailureCode(str, Enum):
    PAYMENT_METHOD_NOT_FOUND = "payment_method_not_found"
    PAY_BUTTON_NOT_FOUND = "pay_button_not_found"
    PAYMENT_FAILED_ON_SITE = "payment_failed_on_site"
    CONFIRMATION_TIMEOUT = "confirmation_timeout"
    SUMMARY_MISMATCH = "summary_mismatch"
    USER_CANCELLED_AT_VETO = "user_cancelled_at_veto"
    SELECTOR_MISSING = "selector_missing"
    CANARY_ZERO_SHOWS = "canary_zero_shows"
    RATE_LIMITED = "rate_limited"
    SESSION_EXPIRED = "session_expired"
    CAPTCHA_UNRESOLVED = "captcha_unresolved"
    SEATS_UNAVAILABLE = "seats_unavailable"
    PAY_LOCK_HELD = "crash_recovery_pay_lock_held"
    KILL_SWITCH_HALT = "stopped_at_order_summary_killswitch"
    UNEXPECTED_ERROR = "unexpected_error"

    @classmethod
    def from_reason(cls, raw: str | None) -> "FailureCode | None":
        if not raw:
            return None
        norm = raw.strip().lower()
        if norm in cls._value2member_map_:
            return cls(norm)
        prefix = norm.split(":", 1)[0].strip()
        if prefix in cls._value2member_map_:
            return cls(prefix)
        aliases = {
            "too_many_blocks": cls.RATE_LIMITED,
            "blocked": cls.RATE_LIMITED,
            "seat_hold_timeout": cls.CONFIRMATION_TIMEOUT,
            "seats_unmet": cls.SEATS_UNAVAILABLE,
        }
        if norm in aliases:
            return aliases[norm]
        if prefix in aliases:
            return aliases[prefix]
        if norm.startswith("error:"):
            return cls.UNEXPECTED_ERROR
        return None


def is_heartbeat_stale(
    state: str,
    last_heartbeat_iso: str | None,
    stale_minutes: int,
    *,
    now: datetime | None = None,
) -> tuple[bool, int | None]:
    """Return `(is_stale, age_seconds)` when `state == 'WATCHING'` and heartbeat is missing or older than `stale_minutes`."""
    state_str = state.value if hasattr(state, "value") else str(state)
    if state_str != BookingState.WATCHING.value:
        return False, None

    threshold_s = max(1, int(stale_minutes)) * 60
    if not last_heartbeat_iso or not str(last_heartbeat_iso).strip():
        return True, None

    try:
        hb_dt = datetime.fromisoformat(str(last_heartbeat_iso).strip().replace("Z", "+00:00"))
    except ValueError:
        return True, None

    ref_now = now or (datetime.now(timezone.utc) if hb_dt.tzinfo is not None else datetime.now())
    if hb_dt.tzinfo is not None and ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    elif hb_dt.tzinfo is None and ref_now.tzinfo is not None:
        hb_dt = hb_dt.replace(tzinfo=ref_now.tzinfo)

    age_s = max(0, int((ref_now - hb_dt).total_seconds()))
    return age_s > threshold_s, age_s


class PriceTier(BaseModel):
    name: str = ""
    price: float
    status: Availability = Availability.UNKNOWN


class ShowTime(BaseModel):
    venue: str
    venue_code: str | None = None
    show_date: date
    show_time: time
    status: Availability = Availability.UNKNOWN
    prices: list[PriceTier] = Field(default_factory=list)
    session_id: str | None = None
    url: str | None = None
    format: str | None = None
    language: str | None = None
    screen: str | None = None

    @property
    def key(self) -> str:
        return f"{(self.venue_code or self.venue).lower()}|{self.show_date:%Y%m%d}|{self.show_time:%H%M}|{(self.format or '').lower()}"

    def tiers_within(self, max_price: float) -> list[PriceTier]:
        return [p for p in self.prices if p.price <= max_price and p.status != Availability.SOLD_OUT]

    @property
    def min_price(self) -> float | None:
        live = [p.price for p in self.prices if p.status != Availability.SOLD_OUT]
        pool = live or [p.price for p in self.prices]
        return min(pool) if pool else None

    @property
    def max_price(self) -> float | None:
        return max((p.price for p in self.prices), default=None)

    def label(self) -> str:
        price = f"Rs {self.min_price:.0f}+" if self.min_price is not None else "price n/a"
        return f"{self.venue} | {self.show_date:%a %d %b} {self.show_time:%I:%M %p} | {self.status.value} | {price}"


class PageResult(BaseModel):
    requested_date: date
    booking_open: bool
    source: str  # "json" | "dom" | "none"
    shows: list[ShowTime] = Field(default_factory=list)
    final_url: str | None = None
    notes: list[str] = Field(default_factory=list)
