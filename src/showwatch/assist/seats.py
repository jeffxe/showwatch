"""Pure seat layout parsing and seat selection algorithm."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..config import Seats


@dataclass
class Seat:
    seat_id: str
    row: str
    number: int
    price: float
    category: str = "Standard"
    status: str = "available"  # "available" | "booked" | "unavailable"
    col_index: int = 0         # visual column index in row
    selector: str | None = None
    x: float | None = None
    y: float | None = None
    width: float | None = None
    height: float | None = None


@dataclass
class SeatRow:
    row_label: str
    seats: list[Seat] = field(default_factory=list)


@dataclass
class SeatLayout:
    rows: list[SeatRow] = field(default_factory=list)

    def all_seats(self) -> list[Seat]:
        return [s for r in self.rows for s in r.seats]


def _is_contiguous_window(window: list[Seat], eff_cols: list[int]) -> bool:
    """Return True iff `window` forms a single unbroken physical block of seats."""
    if len(window) <= 1:
        return True

    first_cat = window[0].category
    step = window[1].number - window[0].number
    if step not in (1, -1):
        return False

    for j in range(len(window) - 1):
        cur, nxt = window[j], window[j + 1]
        if nxt.category != first_cat:
            return False
        if nxt.number - cur.number != step:
            return False
        if eff_cols[j + 1] - eff_cols[j] != 1:
            return False
        if (
            cur.x is not None
            and nxt.x is not None
            and cur.width is not None
            and cur.width > 0
            and abs(nxt.x - cur.x) > cur.width * 1.8
        ):
            return False
    return True


def select_best_seats(layout: SeatLayout, config: Seats, max_price: float) -> list[Seat]:
    """Select optimal seats according to row preference, price cap, and contiguity."""
    count = config.count
    pref_rows = [r.upper() for r in config.preferred_rows]
    avoid_rows = {r.upper() for r in config.avoid_rows}
    wanted_zone = config.zone

    # Collect available seats grouped by row, plus full-row column geometry (including booked seats)
    available_by_row: dict[str, list[Seat]] = {}
    row_has_distinct_cols: dict[str, bool] = {}
    row_bounds: dict[str, tuple[int, int]] = {}  # row_id -> (min_col, max_col) across ALL seats in row

    for r in layout.rows:
        row_id = r.row_label.strip().upper()
        if row_id in avoid_rows:
            continue
        distinct_cols = len({s.col_index for s in r.seats}) > 1 if len(r.seats) > 1 else True
        row_has_distinct_cols[row_id] = distinct_cols

        def _eff_col(seat: Seat, distinct: bool = distinct_cols) -> int:
            return seat.col_index if distinct else (seat.number - 1)

        if r.seats:
            all_cols = [_eff_col(s) for s in r.seats]
            row_bounds[row_id] = (min(all_cols), max(all_cols))
        else:
            row_bounds[row_id] = (0, 19)

        avail = [
            s for s in r.seats
            if s.status.lower() == "available" and s.price <= max_price
        ]
        if avail:
            avail.sort(key=lambda s: (_eff_col(s, distinct_cols), s.number))
            available_by_row[row_id] = avail

    if not available_by_row:
        return []

    # Priority of rows to evaluate: preferred rows first, then others
    all_row_labels = [r.row_label.strip().upper() for r in layout.rows if r.row_label.strip().upper() not in avoid_rows]
    seen: set[str] = set()
    row_eval_order: list[str] = []
    for row_key in pref_rows:
        if row_key in available_by_row and row_key not in seen:
            row_eval_order.append(row_key)
            seen.add(row_key)
    for row_key in all_row_labels:
        if row_key in available_by_row and row_key not in seen:
            row_eval_order.append(row_key)
            seen.add(row_key)

    def _seat_col(row_id: str, seat: Seat) -> int:
        return seat.col_index if row_has_distinct_cols.get(row_id, True) else (seat.number - 1)

    # 1. Search for contiguous blocks of `count` seats in each row
    candidate_blocks: list[tuple[float, list[Seat]]] = []  # (score, seats)

    for row_id in row_eval_order:
        seats_in_row = available_by_row[row_id]
        min_col, max_col = row_bounds.get(row_id, (0, 19))
        midpoint = (min_col + max_col) / 2.0

        # Row priority rank (0 for 1st preferred, 1 for 2nd, 100+ for non-preferred)
        row_rank = pref_rows.index(row_id) if row_id in pref_rows else 100 + all_row_labels.index(row_id)

        # Slide a window of size `count`
        for i in range(len(seats_in_row) - count + 1):
            window = seats_in_row[i:i + count]
            win_cols = [_seat_col(row_id, s) for s in window]
            if not _is_contiguous_window(window, win_cols):
                continue

            # Calculate zone distance score
            avg_col = sum(win_cols) / count
            if wanted_zone == "center":
                zone_score = abs(avg_col - midpoint)
            elif wanted_zone == "aisle":
                zone_score = min(abs(avg_col - min_col), abs(max_col - avg_col))
            else:  # any
                zone_score = 0.0

            total_score = (row_rank * 1000.0) + zone_score
            candidate_blocks.append((total_score, window))

        # If we found contiguous candidates in a preferred row, stop searching further down the rows
        if candidate_blocks and row_id in pref_rows:
            break

    if candidate_blocks:
        candidate_blocks.sort(key=lambda x: x[0])
        return candidate_blocks[0][1]

    # 1b. Tier-2 Fallback: Stacked adjacent rows (e.g. 3 + 2 directly behind each other)
    if getattr(config, "allow_stacked_fallback", False) and count >= 3:
        def _windows_of(r_id: str, seats_list: list[Seat], size: int) -> list[tuple[list[Seat], list[int]]]:
            out: list[tuple[list[Seat], list[int]]] = []
            for idx in range(len(seats_list) - size + 1):
                win = seats_list[idx:idx + size]
                cols = [_seat_col(r_id, s) for s in win]
                if _is_contiguous_window(win, cols):
                    out.append((win, cols))
            return out

        k_hi = math.ceil(count / 2)
        k_lo = count // 2
        split_pairs = [(k_hi, k_lo)] if k_hi == k_lo else [(k_hi, k_lo), (k_lo, k_hi)]
        stacked_candidates: list[tuple[float, list[Seat]]] = []

        for r_idx in range(len(all_row_labels) - 1):
            row_a = all_row_labels[r_idx]
            row_b = all_row_labels[r_idx + 1]
            if row_a not in available_by_row or row_b not in available_by_row:
                continue

            seats_a = available_by_row[row_a]
            seats_b = available_by_row[row_b]
            min_a, max_a = row_bounds.get(row_a, (0, 19))
            min_b, max_b = row_bounds.get(row_b, (0, 19))
            min_col = min(min_a, min_b)
            max_col = max(max_a, max_b)
            midpoint = (min_col + max_col) / 2.0

            rank_a = pref_rows.index(row_a) if row_a in pref_rows else 100 + r_idx
            rank_b = pref_rows.index(row_b) if row_b in pref_rows else 100 + r_idx + 1
            pair_rank = (rank_a + rank_b) / 2.0

            for s_a, s_b in split_pairs:
                wins_a = _windows_of(row_a, seats_a, s_a)
                wins_b = _windows_of(row_b, seats_b, s_b)
                for w1, cols1 in wins_a:
                    avg1 = sum(cols1) / s_a
                    for w2, cols2 in wins_b:
                        if w1[0].category != w2[0].category:
                            continue
                        avg2 = sum(cols2) / s_b
                        col_diff = abs(avg1 - avg2)
                        if col_diff > 2.5:
                            continue
                        combined_avg = (avg1 * s_a + avg2 * s_b) / count
                        if wanted_zone == "center":
                            z_score = abs(combined_avg - midpoint)
                        elif wanted_zone == "aisle":
                            z_score = min(abs(combined_avg - min_col), abs(max_col - combined_avg))
                        else:
                            z_score = 0.0
                        score = (pair_rank * 1000.0) + (col_diff * 15.0) + z_score
                        stacked_candidates.append((score, w1 + w2))

        if stacked_candidates:
            stacked_candidates.sort(key=lambda x: x[0])
            return stacked_candidates[0][1]

    # 2. Fallback: If split is allowed and no contiguous block found
    if config.allow_split:
        pool: list[Seat] = []
        for row_id in row_eval_order:
            pool.extend(available_by_row[row_id])
            if len(pool) >= count:
                break
        if len(pool) < count:
            return []
        return pool[:count]

    return []
