"""Order summary parsing and strict verification against configuration."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..config import Config
from ..models import ShowTime


@dataclass
class OrderSummary:
    movie_name: str
    venue_name: str
    show_time_str: str
    seat_count: int
    seats: list[str] = field(default_factory=list)
    total_price: float = 0.0
    hold_timer_seconds: int | None = None
    raw_html: str = ""


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def verify_summary(
    summary: OrderSummary,
    cfg: Config,
    matched_show: ShowTime,
    selected_seats: list[str] | None = None,
) -> tuple[bool, list[str]]:
    """Strictly verify order summary fields before proceeding to payment.
    Returns (is_valid, list_of_failure_reasons).
    """
    reasons: list[str] = []

    # 1. Movie name check
    norm_cfg_movie = _norm(cfg.movie.name)
    norm_summary_movie = _norm(summary.movie_name)
    if norm_cfg_movie not in norm_summary_movie and norm_summary_movie not in norm_cfg_movie:
        reasons.append(
            f"Movie mismatch: summary has '{summary.movie_name}', expected '{cfg.movie.name}'"
        )

    # 2. Theatre / Venue check
    norm_summary_venue = _norm(summary.venue_name)
    venue_matched = False
    for t in cfg.theatres:
        if _norm(t) in norm_summary_venue:
            venue_matched = True
            break
    if not venue_matched and _norm(matched_show.venue) in norm_summary_venue:
        venue_matched = True

    if not venue_matched:
        reasons.append(
            f"Venue mismatch: summary has '{summary.venue_name}', expected '{matched_show.venue}' or preferred theatres"
        )

    # 3. Seat count check
    if summary.seat_count != cfg.seats.count:
        reasons.append(
            f"Seat count mismatch: summary has {summary.seat_count}, expected {cfg.seats.count}"
        )

    # 4. Total price check
    if summary.total_price <= 0:
        reasons.append(f"Invalid total price: Rs {summary.total_price}")
    elif cfg.max_total_price is not None and summary.total_price > cfg.max_total_price:
        reasons.append(
            f"Total price exceeded: Rs {summary.total_price:.2f} > max allowed Rs {cfg.max_total_price:.2f}"
        )

    # 5. Individual seat verification (if seats list is present in summary)
    if selected_seats and summary.seats:
        norm_selected = {s.upper().strip() for s in selected_seats}
        norm_summary_seats = {s.upper().strip() for s in summary.seats}
        if not norm_summary_seats.issubset(norm_selected) and not norm_selected.issubset(norm_summary_seats):
            reasons.append(
                f"Seats mismatch: summary has {sorted(summary.seats)}, expected {sorted(selected_seats)}"
            )

    return len(reasons) == 0, reasons
