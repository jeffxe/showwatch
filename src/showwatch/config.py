"""Configuration models (pydantic v2) and loader."""
from __future__ import annotations

import re
from datetime import date, time
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MIN_POLL_SECONDS = 60

# Anything that looks like a real credential must never be in config.
_CARD_LIKE = re.compile(r"\d[\d\s-]{11,}\d")
_UPI_ID_LIKE = re.compile(r"^[\w.\-]+@[a-zA-Z]+$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Movie(_Strict):
    name: str = Field(min_length=1)
    language: str | None = None
    format: Literal["2D", "3D", "IMAX", "IMAX 3D", "4DX", "4DX 3D", "ICE"] = "2D"
    formats: list[Literal["2D", "3D", "IMAX", "IMAX 3D", "4DX", "4DX 3D", "ICE"]] | None = None
    event_code: str | None = Field(default=None, pattern=r"^ET\d{6,10}$")
    slug: str | None = Field(default=None, pattern=r"^[a-z0-9-]+$")

    @property
    def allowed_formats(self) -> list[str]:
        if self.formats:
            return list(self.formats)
        return [self.format]


class TimeWindow(_Strict):
    start: time
    end: time

    @model_validator(mode="after")
    def _order(self) -> "TimeWindow":
        if self.end <= self.start:
            raise ValueError("time_window.end must be after time_window.start")
        return self

    def contains(self, t: time) -> bool:
        return self.start <= t <= self.end


class Seats(_Strict):
    count: int = Field(ge=1, le=10)
    preferred_rows: list[str] = Field(default_factory=list)
    avoid_rows: list[str] = Field(default_factory=list)
    zone: Literal["center", "any", "aisle"] = "center"
    allow_split: bool = False
    allow_stacked_fallback: bool = False

    @field_validator("preferred_rows", "avoid_rows")
    @classmethod
    def _upper(cls, v: list[str]) -> list[str]:
        return [r.strip().upper() for r in v if r.strip()]


class TheatreOverride(_Strict):
    name: str | None = None
    max_price_per_ticket: float | None = Field(default=None, gt=0)
    preferred_rows: list[str] | None = None
    avoid_rows: list[str] | None = None

    @field_validator("preferred_rows", "avoid_rows")
    @classmethod
    def _upper(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        return [r.strip().upper() for r in v if r.strip()]


class Payment(_Strict):
    method_label: str = Field(default="UPI", min_length=1, max_length=60)
    auto_select_payment: bool = False  # kill switch, default OFF
    veto_seconds: int = Field(default=15, ge=0, le=300)
    auto_retry_expired_qr: bool = True
    max_qr_retries: int = Field(default=2, ge=0, le=5)

    @field_validator("method_label")
    @classmethod
    def _label_only(cls, v: str) -> str:
        if _CARD_LIKE.search(v):
            raise ValueError(
                "payment.method_label looks like a card number. Use a label such as "
                "'Saved card ending 1234', never full credentials."
            )
        if _UPI_ID_LIKE.match(v.strip()):
            raise ValueError("payment.method_label looks like a UPI ID. Use a label such as 'UPI'.")
        return v.strip()


class ActiveHours(_Strict):
    start: time = time(8, 0)
    end: time = time(23, 30)

    def contains(self, t: time) -> bool:
        if self.start <= self.end:
            return self.start <= t <= self.end
        return t >= self.start or t <= self.end  # window crosses midnight


class HotWindow(_Strict):
    start: time
    end: time
    interval_seconds: int = Field(default=60, ge=MIN_POLL_SECONDS)
    jitter_seconds: int = Field(default=15, ge=15, le=600)

    def contains(self, t: time) -> bool:
        if self.start <= self.end:
            return self.start <= t <= self.end
        return t >= self.start or t <= self.end


class Polling(_Strict):
    interval_seconds: int = Field(default=120, ge=MIN_POLL_SECONDS)
    jitter_seconds: int = Field(default=30, ge=0, le=600)
    active_hours: ActiveHours = Field(default_factory=ActiveHours)
    hot_windows: list[HotWindow] = Field(default_factory=list)


class Assist(_Strict):
    enabled: bool = True
    seat_hold_wait_seconds: int = Field(default=600, ge=60, le=1800)


class Notify(_Strict):
    telegram: bool = True
    desktop: bool = True
    ntfy: bool = True
    whatsapp: bool = True
    heartbeat_hours: int = Field(default=1, ge=1, le=24)
    stale_heartbeat_minutes: int = Field(default=15, ge=1, le=1440)


class Config(_Strict):
    city: str = "coimbatore"
    movie: Movie
    theatres: list[str] = Field(min_length=1)
    theatre_overrides: dict[str, TheatreOverride] = Field(default_factory=dict)
    dates: list[date] = Field(min_length=1)
    time_window: TimeWindow
    seats: Seats
    max_price_per_ticket: float = Field(gt=0)
    max_total_price: float | None = Field(default=None, gt=0)
    payment: Payment
    polling: Polling = Field(default_factory=Polling)
    assist: Assist = Field(default_factory=Assist)
    notify: Notify = Field(default_factory=Notify)

    @model_validator(mode="before")
    @classmethod
    def _extract_theatre_overrides(cls, data: Any) -> Any:
        if isinstance(data, dict):
            theatres_raw = data.get("theatres")
            overrides = dict(data.get("theatre_overrides") or {})
            if isinstance(theatres_raw, list):
                new_theatres = []
                for item in theatres_raw:
                    if isinstance(item, dict) and "name" in item:
                        t_name = str(item["name"]).strip()
                        new_theatres.append(t_name)
                        ov_data = {k: v for k, v in item.items() if k != "name"}
                        if ov_data:
                            overrides[t_name] = ov_data
                    else:
                        new_theatres.append(item)
                data["theatres"] = new_theatres
            if overrides:
                data["theatre_overrides"] = overrides
        return data

    @field_validator("city")
    @classmethod
    def _city(cls, v: str) -> str:
        return v.strip().lower()

    @field_validator("theatres")
    @classmethod
    def _theatres(cls, v: list[str]) -> list[str]:
        cleaned = [t.strip() for t in v if t.strip()]
        if len({t.lower() for t in cleaned}) != len(cleaned):
            raise ValueError("theatres contains duplicates")
        return cleaned

    @model_validator(mode="after")
    def _totals(self) -> "Config":
        if self.max_total_price is None:
            self.max_total_price = round(self.max_price_per_ticket * self.seats.count * 1.2, 2)
        if self.max_total_price < self.max_price_per_ticket * self.seats.count:
            raise ValueError("max_total_price is lower than max_price_per_ticket * seats.count")
        return self

    def get_theatre_override(self, theatre_name: str) -> TheatreOverride | None:
        norm_venue = re.sub(r"[^a-z0-9]+", " ", theatre_name.lower()).strip()
        for key, val in self.theatre_overrides.items():
            norm_key = re.sub(r"[^a-z0-9]+", " ", key.lower()).strip()
            if norm_key and (norm_key in norm_venue or norm_venue in norm_key):
                return val
        return None

    def effective_theatre_config(self, theatre_name: str) -> tuple[float, Seats]:
        override = self.get_theatre_override(theatre_name)
        max_price = (
            override.max_price_per_ticket
            if (override and override.max_price_per_ticket is not None)
            else self.max_price_per_ticket
        )
        pref_rows = (
            override.preferred_rows
            if (override and override.preferred_rows is not None)
            else self.seats.preferred_rows
        )
        avoid_rows = (
            override.avoid_rows
            if (override and override.avoid_rows is not None)
            else self.seats.avoid_rows
        )
        eff_seats = self.seats.model_copy(
            update={"preferred_rows": pref_rows, "avoid_rows": avoid_rows}
        )
        return max_price, eff_seats


def load_config(path: str | Path) -> Config:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Config not found: {p}. Copy config.example.yaml to config.yaml.")
    with p.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return Config.model_validate(data)
