"""Filter + rank showtimes against the user's preferences."""
from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel, Field

from .config import Config
from .models import PriceTier, ShowTime


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def theatre_rank(venue: str, theatres: list[str], screen: str | None = None, fmt: str | None = None) -> int | None:
    """Index of the first configured theatre whose words all appear in the venue, screen, or format name."""
    full_text = _norm(f"{venue} {screen or ''} {fmt or ''}")
    for i, t in enumerate(theatres):
        words = _norm(t).split()
        if words and all(w in full_text for w in words):
            return i
    return None


_FORMAT_ALIASES = {"2D": ("2d",), "3D": ("3d",), "IMAX": ("imax",), "IMAX 3D": ("imax 3d", "imax3d"),
                   "4DX": ("4dx",), "4DX 3D": ("4dx 3d",), "ICE": ("ice",)}


def _format_ok(show: ShowTime, wanted: str | list[str]) -> bool:
    if not show.format:
        return True  # unknown on page (format usually encoded in event code) -> accept
    f = _norm(show.format)
    wanted_list = wanted if isinstance(wanted, list) else [wanted]
    for w in wanted_list:
        aliases = _FORMAT_ALIASES.get(w, (w.lower(),))
        if w == "2D":
            if "3d" not in f and "imax" not in f and "4dx" not in f:
                return True
        elif any(a in f for a in aliases):
            return True
    return False


class Match(BaseModel):
    show: ShowTime
    theatre_rank: int
    date_rank: int
    eligible_tiers: list[PriceTier] = Field(default_factory=list)
    score: tuple = ()

    def summary(self) -> str:
        tiers = ", ".join(f"{t.name or 'tier'} Rs{t.price:.0f}" for t in self.eligible_tiers) or "price n/a"
        return f"#{self.theatre_rank + 1} {self.show.label()} | eligible: {tiers}"


class Rejection(BaseModel):
    show: ShowTime
    reason: str


def evaluate(show: ShowTime, cfg: Config) -> Match | Rejection:
    rank = theatre_rank(show.venue, cfg.theatres, show.screen, show.format)
    if rank is None:
        return Rejection(show=show, reason="theatre not in preferences")
    if show.show_date not in cfg.dates:
        return Rejection(show=show, reason="date not wanted")
    if not cfg.time_window.contains(show.show_time):
        return Rejection(show=show, reason="outside time window")
    if not show.status.bookable:
        return Rejection(show=show, reason=f"not bookable ({show.status.value})")
    if cfg.movie.language and show.language and _norm(cfg.movie.language) not in _norm(show.language):
        return Rejection(show=show, reason=f"language {show.language}")
    if not _format_ok(show, cfg.movie.allowed_formats):
        return Rejection(show=show, reason=f"format {show.format}")
    theatre_name = cfg.theatres[rank]
    eff_max_price, _ = cfg.effective_theatre_config(theatre_name)
    tiers = show.tiers_within(eff_max_price)
    if show.prices and not tiers:
        override = cfg.get_theatre_override(theatre_name)
        suffix = f" (override for {theatre_name})" if (override and override.max_price_per_ticket is not None) else ""
        return Rejection(show=show, reason=f"no tier <= Rs{eff_max_price:.0f}{suffix}")
    # Unknown prices are allowed through: price is re-checked on the seat map and order summary.
    date_rank = cfg.dates.index(show.show_date)
    start = datetime.combine(show.show_date, cfg.time_window.start)
    minutes_after_start = (datetime.combine(show.show_date, show.show_time) - start).seconds // 60
    cheapest = min((t.price for t in tiers), default=eff_max_price)
    return Match(show=show, theatre_rank=rank, date_rank=date_rank, eligible_tiers=tiers,
                 score=(rank, date_rank, minutes_after_start, cheapest))


def rank_matches(shows: list[ShowTime], cfg: Config) -> tuple[list[Match], list[Rejection]]:
    matches: list[Match] = []
    rejects: list[Rejection] = []
    for s in shows:
        r = evaluate(s, cfg)
        if isinstance(r, Match):
            matches.append(r)
        else:
            rejects.append(r)
    matches.sort(key=lambda m: m.score)
    return matches, rejects
