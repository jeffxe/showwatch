import copy
from datetime import date, time

from conftest import FIXTURES
from showwatch.config import Config
from showwatch.differ import ChangeKind, diff
from showwatch.matcher import rank_matches, theatre_rank
from showwatch.models import Availability, ShowTime
from showwatch.parser import parse_showtimes

D = date(2026, 11, 21)


def shows():
    return parse_showtimes((FIXTURES / "showtimes_json.html").read_text(encoding="utf-8"), D).shows


def test_theatre_rank():
    t = ["Brookefields", "Fun Republic", "KG Cinemas", "Karpagam"]
    assert theatre_rank("INOX: Brookefields Mall, Coimbatore", t) == 0
    assert theatre_rank("Cinepolis: Fun Republic Mall", t) == 1
    assert theatre_rank("KG Cinemas: Coimbatore", t) == 2
    assert theatre_rank("Broadway Cinemas", t) is None


def test_karpagam_grandplex_screen_matching(base_cfg_dict):
    d = copy.deepcopy(base_cfg_dict)
    d["theatres"] = [
        "Karpagam Grandplex EPIQ",
        "Karpagam Grandplex Luxon",
        "Karpagam Grandplex EPIC",
    ]
    d["dates"] = ["2026-12-17"]
    d["time_window"] = {"start": "18:00", "end": "23:59"}
    d["movie"] = {"name": "Avengers: Doomsday", "language": "English", "format": "3D", "formats": ["2D", "3D"]}
    d["seats"]["count"] = 5
    d["max_total_price"] = 2100
    c = Config.model_validate(d)

    s_date = date(2026, 12, 17)
    s_time = time(19, 0)
    cand = [
        ShowTime(venue="Karpagam Grandplex: Sundarapuram", show_date=s_date, show_time=s_time,
                 status=Availability.AVAILABLE, language="English", screen="EPIQ", format="3D"),
        ShowTime(venue="Karpagam Grandplex: Sundarapuram", show_date=s_date, show_time=s_time,
                 status=Availability.AVAILABLE, language="English", screen="LUXON LED", format="2D"),
        ShowTime(venue="Karpagam Grandplex: Sundarapuram", show_date=s_date, show_time=s_time,
                 status=Availability.AVAILABLE, language="English", screen="SCREEN 2", format="3D"),
        ShowTime(venue="Broadway Cinemas: Coimbatore", show_date=s_date, show_time=s_time,
                 status=Availability.AVAILABLE, language="English", screen="EPIQ SCREEN", format="3D"),
        ShowTime(venue="Karpagam Grandplex: Sundarapuram", show_date=s_date, show_time=s_time,
                 status=Availability.AVAILABLE, language="English", screen="Audi 1", format="EPIQ 3D"),
    ]
    matches, rejects = rank_matches(cand, c)
    assert [(m.show.venue, m.show.screen, m.show.format, m.theatre_rank) for m in matches] == [
        ("Karpagam Grandplex: Sundarapuram", "EPIQ", "3D", 0),
        ("Karpagam Grandplex: Sundarapuram", "Audi 1", "EPIQ 3D", 0),
        ("Karpagam Grandplex: Sundarapuram", "LUXON LED", "2D", 1),
    ]
    assert [(r.show.venue, r.show.screen, r.reason) for r in rejects] == [
        ("Karpagam Grandplex: Sundarapuram", "SCREEN 2", "theatre not in preferences"),
        ("Broadway Cinemas: Coimbatore", "EPIQ SCREEN", "theatre not in preferences"),
    ]


def test_ranking_and_rejections(cfg):
    matches, rejects = rank_matches(shows(), cfg)
    got = [(m.show.venue_code, m.show.show_time) for m in matches]
    assert got == [("INBR", time(18, 45)), ("CPFR", time(21, 30)), ("KGCB", time(20, 0))]
    # Fun Republic 21:30: Regular (180) is sold out, only Executive (280) is eligible
    assert [t.name for t in matches[1].eligible_tiers] == ["Executive"]
    reasons = {(r.show.venue_code, r.show.show_time): r.reason for r in rejects}
    assert reasons[("INBR", time(10, 30))] == "outside time window"
    assert reasons[("INBR", time(22, 0))].startswith("not bookable")
    assert reasons[("CPFR", time(19, 15))].startswith("no tier")
    assert reasons[("BWCB", time(19, 0))] == "theatre not in preferences"
    assert reasons[("KRPG", time(18, 30))].startswith("format")


def test_price_limit_respected(base_cfg_dict):
    d = copy.deepcopy(base_cfg_dict)
    d["max_price_per_ticket"] = 160
    matches, _ = rank_matches(shows(), Config.model_validate(d))
    assert [m.show.venue_code for m in matches] == ["KGCB"]


def test_theatre_order_changes_ranking(base_cfg_dict):
    d = copy.deepcopy(base_cfg_dict)
    d["theatres"] = ["KG Cinemas", "Brookefields"]
    matches, _ = rank_matches(shows(), Config.model_validate(d))
    assert [m.show.venue_code for m in matches] == ["KGCB", "INBR"]


def test_unknown_price_allowed(cfg):
    s = ShowTime(venue="KG Cinemas", show_date=D, show_time=time(19, 0), status=Availability.AVAILABLE)
    matches, _ = rank_matches([s], cfg)
    assert len(matches) == 1


# ------------------------------------------------------------------ differ
def _snap(s: ShowTime, status: str | None = None) -> dict:
    return {"status": status or s.status.value, "min_price": s.min_price}


def test_first_poll_is_baseline():
    assert diff({}, shows(), had_baseline=False) == []


def test_booking_opened():
    ch = diff({}, shows(), had_baseline=True)
    assert ch and all(c.kind == ChangeKind.BOOKING_OPENED for c in ch)


def test_new_show_seats_opened_and_removed():
    cur = shows()
    prev = {s.key: _snap(s) for s in cur}
    kg = next(s for s in cur if s.venue_code == "KGCB")
    prev[kg.key] = _snap(kg, "sold_out")             # was sold out, now available
    newest = next(s for s in cur if s.venue_code == "BWCB")
    del prev[newest.key]                             # brand new show
    prev["gone|20261121|1200|"] = {"status": "available", "min_price": 100}
    kinds = {c.kind for c in diff(prev, cur, had_baseline=True)}
    assert kinds == {ChangeKind.SEATS_OPENED, ChangeKind.NEW_SHOW, ChangeKind.SHOW_REMOVED}


def test_status_change_not_actionable():
    cur = shows()
    prev = {s.key: _snap(s) for s in cur}
    inox = next(s for s in cur if s.venue_code == "INBR" and s.show_time == time(18, 45))
    prev[inox.key] = _snap(inox, "filling_fast")
    ch = diff(prev, cur, had_baseline=True)
    assert [c.kind for c in ch] == [ChangeKind.STATUS_CHANGED] and not ch[0].actionable
