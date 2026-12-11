import pytest

from showwatch.assist.seats import Seat, SeatLayout, SeatRow, select_best_seats
from showwatch.config import Seats


def make_layout():
    # Row J: seats 1..10 (Gold, Rs 200)
    # Row H: seats 1..10 (Gold, Rs 200)
    # Row A: seats 1..10 (Silver, Rs 150)
    rows = []
    for r_label, price in [("A", 150.0), ("H", 200.0), ("J", 200.0)]:
        row = SeatRow(row_label=r_label)
        for i in range(1, 11):
            row.seats.append(Seat(
                seat_id=f"{r_label}{i}",
                row=r_label,
                number=i,
                price=price,
                col_index=i - 1,
                status="available",
            ))
        rows.append(row)
    return SeatLayout(rows=rows)


def test_select_preferred_row_contiguous():
    layout = make_layout()
    cfg_seats = Seats(count=2, preferred_rows=["H", "J"], avoid_rows=["A"], zone="center")
    chosen = select_best_seats(layout, cfg_seats, max_price=250.0)
    assert len(chosen) == 2
    assert [s.seat_id for s in chosen] == ["H5", "H6"]  # Center of row H (seats 1..10)


def test_select_respects_row_order():
    layout = make_layout()
    cfg_seats = Seats(count=2, preferred_rows=["J", "H"], zone="center")
    chosen = select_best_seats(layout, cfg_seats, max_price=250.0)
    assert [s.seat_id for s in chosen] == ["J5", "J6"]


def test_select_skips_booked_seats():
    layout = make_layout()
    # Mark H5 and H6 as booked
    for s in layout.rows[1].seats:
        if s.seat_id in ("H5", "H6"):
            s.status = "booked"

    cfg_seats = Seats(count=2, preferred_rows=["H"], zone="center")
    chosen = select_best_seats(layout, cfg_seats, max_price=250.0)
    # Should pick adjacent available contiguous block closest to center in H (e.g. H3, H4 or H7, H8)
    assert len(chosen) == 2
    assert chosen[0].row == "H"
    assert chosen[1].number == chosen[0].number + 1


def test_select_rejects_above_max_price():
    layout = make_layout()
    cfg_seats = Seats(count=2, preferred_rows=["H", "J"])  # H and J are 200
    chosen = select_best_seats(layout, cfg_seats, max_price=180.0)
    # Row A is 150, but not in preferred; it should pick row A if allowed
    assert len(chosen) == 2
    assert chosen[0].row == "A"


def test_split_allowed_vs_disallowed():
    layout = make_layout()
    # In row H, leave only seats 1 and 10 available
    for s in layout.rows[1].seats:
        if s.number not in (1, 10):
            s.status = "booked"

    cfg_no_split = Seats(count=2, preferred_rows=["H", "J"], allow_split=False)
    # Since other rows have contiguous seats, it picks J:
    chosen1 = select_best_seats(layout, cfg_no_split, max_price=250.0)
    assert chosen1[0].row == "J"

    # Now make all rows only have non-contiguous seats
    for r in layout.rows:
        for s in r.seats:
            if s.number not in (1, 10):
                s.status = "booked"

    chosen_split_off = select_best_seats(layout, cfg_no_split, max_price=250.0)
    assert chosen_split_off == []

    cfg_split_on = Seats(count=2, preferred_rows=["H"], allow_split=True)
    chosen_split_on = select_best_seats(layout, cfg_split_on, max_price=250.0)
    assert len(chosen_split_on) == 2
    assert [s.seat_id for s in chosen_split_on] == ["H1", "H10"]


def test_stacked_3_plus_2_fallback_when_5_contiguous_unavailable():
    layout = make_layout()
    # Block seats so max contiguous block in H and J is 3 (seats 4,5,6 free; 3 and 7 booked),
    # and block A completely so no 5-in-a-row exists anywhere.
    for r in layout.rows:
        for s in r.seats:
            if r.row_label == "A":
                s.status = "booked"
            elif s.number not in (4, 5, 6):
                s.status = "booked"

    cfg_strict = Seats(count=5, preferred_rows=["H", "J"], avoid_rows=["A"], allow_split=False, allow_stacked_fallback=False)
    assert select_best_seats(layout, cfg_strict, max_price=250.0) == []

    cfg_stacked = Seats(count=5, preferred_rows=["H", "J"], avoid_rows=["A"], allow_split=False, allow_stacked_fallback=True)
    chosen = select_best_seats(layout, cfg_stacked, max_price=250.0)
    assert len(chosen) == 5
    rows_picked = {s.row for s in chosen}
    assert rows_picked == {"H", "J"}
    # Directly aligned center columns (4..6 in H and 4..5 or 5..6 in J)
    assert all(s.number in (4, 5, 6) for s in chosen)


# ---------------------------------------------------------------------------
# Table-driven seat selection matrix
# ---------------------------------------------------------------------------
def _row(
    label: str,
    specs: list[tuple[int, int, str, float, str]],
) -> SeatRow:
    """Build a SeatRow from [(number, col_index, status, price, category), ...]."""
    return SeatRow(
        row_label=label,
        seats=[
            Seat(
                seat_id=f"{label}{num}",
                row=label,
                number=num,
                col_index=col,
                status=st,
                price=price,
                category=cat,
            )
            for num, col, st, price, cat in specs
        ],
    )


@pytest.mark.parametrize(
    "case_name,rows,seats_cfg,max_price,expected_ids",
    [
        (
            "contiguous_center_exact",
            [_row("H", [(i, i - 1, "available", 200.0, "Elite") for i in range(1, 9)])],
            Seats(count=2, preferred_rows=["H"], zone="center"),
            250.0,
            ["H4", "H5"],
        ),
        (
            "category_boundary_breaks_contiguity",
            [
                _row(
                    "H",
                    [
                        (1, 0, "available", 200.0, "Gold"),
                        (2, 1, "available", 200.0, "Gold"),
                        (3, 2, "available", 200.0, "Silver"),
                        (4, 3, "available", 200.0, "Silver"),
                    ],
                )
            ],
            Seats(count=3, preferred_rows=["H"], allow_split=False),
            250.0,
            [],
        ),
        (
            "avoid_rows_excluded_case_insensitive",
            [
                _row("A", [(i, i - 1, "available", 120.0, "Silver") for i in range(1, 7)]),
                _row("B", [(i, i - 1, "available", 120.0, "Silver") for i in range(1, 7)]),
                _row("E", [(i, i - 1, "available", 200.0, "Gold") for i in range(1, 7)]),
            ],
            Seats(count=2, preferred_rows=["A", "B"], avoid_rows=["a", "B"], zone="center"),
            250.0,
            ["E3", "E4"],
        ),
        (
            "preferred_rows_strict_priority_order",
            [
                _row("G", [(i, i - 1, "available", 200.0, "Gold") for i in range(1, 7)]),
                _row("H", [(i, i - 1, "available", 200.0, "Gold") for i in range(1, 7)]),
                _row("K", [(i, i - 1, "available", 200.0, "Gold") for i in range(1, 7)]),
            ],
            Seats(count=2, preferred_rows=["K", "H", "G"], zone="center"),
            250.0,
            ["K3", "K4"],
        ),
        (
            "aisle_column_gap_with_consecutive_numbers_not_contiguous",
            [
                # H1(col 0), H2(col 1) [AISLE at col 2,3] H3(col 4) [AISLE at col 5] H4(col 6), H5(col 7), H6(col 8)
                _row(
                    "H",
                    [
                        (1, 0, "available", 200.0, "Elite"),
                        (2, 1, "available", 200.0, "Elite"),
                        (3, 4, "available", 200.0, "Elite"),
                        (4, 6, "available", 200.0, "Elite"),
                        (5, 7, "available", 200.0, "Elite"),
                        (6, 8, "available", 200.0, "Elite"),
                    ],
                )
            ],
            Seats(count=3, preferred_rows=["H"], zone="center", allow_split=False),
            250.0,
            ["H4", "H5", "H6"],  # Must NOT pick [H2, H3, H4] across walkway gaps!
        ),
        (
            "aisle_gap_leaves_no_contiguous_triple_when_allow_split_false",
            [
                # H1(col 0), H2(col 1) [WALKWAY col 2] H3(col 3), H4(col 4)
                _row(
                    "H",
                    [
                        (1, 0, "available", 200.0, "Elite"),
                        (2, 1, "available", 200.0, "Elite"),
                        (3, 3, "available", 200.0, "Elite"),
                        (4, 4, "available", 200.0, "Elite"),
                    ],
                )
            ],
            Seats(count=3, preferred_rows=["H"], allow_split=False),
            250.0,
            [],
        ),
        (
            "right_to_left_descending_row_numbering_supported",
            [
                # Many BookMyShow screens number left->right columns as 8, 7, 6, 5, 4, 3, 2, 1
                _row("H", [(9 - c, c - 1, "available", 200.0, "Elite") for c in range(1, 9)])
            ],
            Seats(count=2, preferred_rows=["H"], zone="center", allow_split=False),
            250.0,
            ["H5", "H4"],
        ),
        (
            "odd_only_seat_numbering_rejected_when_split_disallowed",
            [
                _row("H", [(1, 0, "available", 200.0, "Elite"), (3, 1, "available", 200.0, "Elite"), (5, 2, "available", 200.0, "Elite")])
            ],
            Seats(count=2, preferred_rows=["H"], allow_split=False),
            250.0,
            [],
        ),
        (
            "booked_right_half_preserves_true_screen_center",
            [
                # 20-seat row (cols 0..19, true midpoint 9.5): seats 12..20 booked, 1..11 available.
                # True center-closest available pair is H10, H11 (cols 9, 10 -> avg 9.5), NOT H6, H7!
                _row(
                    "H",
                    [
                        (i, i - 1, "available" if i <= 11 else "booked", 200.0, "Elite")
                        for i in range(1, 21)
                    ],
                )
            ],
            Seats(count=2, preferred_rows=["H"], zone="center", allow_split=False),
            250.0,
            ["H10", "H11"],
        ),
        (
            "allow_split_true_returns_empty_when_total_available_less_than_count",
            [
                _row("H", [(1, 0, "available", 200.0, "Elite"), (5, 4, "available", 200.0, "Elite")])
            ],
            Seats(count=4, preferred_rows=["H"], allow_split=True),
            250.0,
            [],
        ),
    ],
)
def test_seat_selection_table_driven(case_name, rows, seats_cfg, max_price, expected_ids):
    layout = SeatLayout(rows=rows)
    chosen = select_best_seats(layout, seats_cfg, max_price=max_price)
    assert [s.seat_id for s in chosen] == expected_ids, f"Failed case: {case_name}"


def test_seat_selection_physical_x_gap_breaks_contiguity():
    """Even if seat numbers and col_index look consecutive, a large physical x-coordinate jump (>1.8x width) is an aisle."""
    row = SeatRow(
        row_label="H",
        seats=[
            Seat(seat_id="H1", row="H", number=1, col_index=0, price=200.0, x=10.0, width=25.0),
            Seat(seat_id="H2", row="H", number=2, col_index=1, price=200.0, x=38.0, width=25.0),
            # Physical walkway gap: x jumps from 38 to 140 (> 25 * 1.8 = 45)
            Seat(seat_id="H3", row="H", number=3, col_index=2, price=200.0, x=140.0, width=25.0),
            Seat(seat_id="H4", row="H", number=4, col_index=3, price=200.0, x=168.0, width=25.0),
            Seat(seat_id="H5", row="H", number=5, col_index=4, price=200.0, x=196.0, width=25.0),
        ],
    )
    chosen = select_best_seats(SeatLayout(rows=[row]), Seats(count=3, preferred_rows=["H"], allow_split=False), max_price=250.0)
    assert [s.seat_id for s in chosen] == ["H3", "H4", "H5"]


def test_seat_selection_with_per_theatre_overrides(base_cfg_dict):
    import copy

    from showwatch.config import Config

    d = copy.deepcopy(base_cfg_dict)
    d["seats"] = {"count": 2, "preferred_rows": ["H"], "avoid_rows": ["A"], "zone": "center", "allow_split": False}
    d["max_price_per_ticket"] = 200
    d["theatre_overrides"] = {
        "Karpagam": {
            "max_price_per_ticket": 350,
            "preferred_rows": ["K"],
            "avoid_rows": ["A", "H"],
        }
    }
    cfg = Config.model_validate(d)

    layout = SeatLayout(
        rows=[
            _row("A", [(i, i - 1, "available", 150.0, "Silver") for i in range(1, 7)]),
            _row("H", [(i, i - 1, "available", 190.0, "Gold") for i in range(1, 7)]),
            _row("K", [(i, i - 1, "available", 320.0, "VIP") for i in range(1, 7)]),
        ]
    )

    # For Karpagam: H is avoided by override, VIP K (320 <= 350 override) is preferred!
    k_max, k_seats = cfg.effective_theatre_config("Karpagam Grandplex")
    assert [s.seat_id for s in select_best_seats(layout, k_seats, k_max)] == ["K3", "K4"]

    # For Brookefields (no override): VIP K (320 > 200 global) rejected, H (190 <= 200) picked!
    b_max, b_seats = cfg.effective_theatre_config("INOX: Brookefields")
    assert [s.seat_id for s in select_best_seats(layout, b_seats, b_max)] == ["H3", "H4"]

