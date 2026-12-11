"""Compare a fresh parse against the previous snapshot and emit change events."""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel

from .models import Availability, ShowTime


class ChangeKind(str, Enum):
    BOOKING_OPENED = "booking_opened"   # date had no shows before, now has some
    NEW_SHOW = "new_show"               # a showtime that wasn't there before
    SEATS_OPENED = "seats_opened"       # sold_out -> bookable
    STATUS_CHANGED = "status_changed"   # any other availability change
    PRICE_CHANGED = "price_changed"
    SHOW_REMOVED = "show_removed"


class Change(BaseModel):
    kind: ChangeKind
    show_key: str
    show: ShowTime | None = None
    old_status: str | None = None
    new_status: str | None = None
    detail: str = ""

    @property
    def actionable(self) -> bool:
        """Changes that could make a previously-unbookable show bookable."""
        return self.kind in (ChangeKind.BOOKING_OPENED, ChangeKind.NEW_SHOW, ChangeKind.SEATS_OPENED)


def diff(previous: dict[str, dict], current: list[ShowTime], *, had_baseline: bool) -> list[Change]:
    """`previous` = {show_key: snapshot_row} from the store for one date.
    `had_baseline` = whether this date has been polled before (so the first poll
    doesn't report every show as NEW)."""
    changes: list[Change] = []
    cur = {s.key: s for s in current}

    if had_baseline and not previous and current:
        for s in current:
            changes.append(Change(kind=ChangeKind.BOOKING_OPENED, show_key=s.key, show=s,
                                  new_status=s.status.value))
        return changes
    if not had_baseline:
        return changes

    for key, s in cur.items():
        old = previous.get(key)
        if old is None:
            changes.append(Change(kind=ChangeKind.NEW_SHOW, show_key=key, show=s, new_status=s.status.value))
            continue
        old_status = Availability(old["status"])
        if old_status != s.status:
            kind = (ChangeKind.SEATS_OPENED
                    if old_status == Availability.SOLD_OUT and s.status.bookable
                    else ChangeKind.STATUS_CHANGED)
            changes.append(Change(kind=kind, show_key=key, show=s, old_status=old_status.value,
                                  new_status=s.status.value))
        if old.get("min_price") is not None and s.min_price is not None and abs(old["min_price"] - s.min_price) > 0.5:
            changes.append(Change(kind=ChangeKind.PRICE_CHANGED, show_key=key, show=s,
                                  detail=f"{old['min_price']:.0f} -> {s.min_price:.0f}"))
    for key in previous.keys() - cur.keys():
        changes.append(Change(kind=ChangeKind.SHOW_REMOVED, show_key=key, old_status=previous[key]["status"]))
    return changes
