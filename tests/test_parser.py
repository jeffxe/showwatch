from datetime import date, time

import pytest

from conftest import FIXTURES
from showwatch.models import Availability
from showwatch.parser import find_movie_links, match_movie, parse_date, parse_price, parse_showtimes, parse_time

D = date(2026, 11, 21)


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("raw,expected", [
    ("06:45 PM", time(18, 45)), ("12:05 AM", time(0, 5)), ("12:30 PM", time(12, 30)),
    ("19:30", time(19, 30)), ("1930", time(19, 30)), ("2026-11-21T21:15:00", time(21, 15)),
    ("garbage", None), (None, None),
])
def test_parse_time(raw, expected):
    assert parse_time(raw) == expected


@pytest.mark.parametrize("raw,expected", [("Rs. 190.00", 190.0), ("₹1,250", 1250.0), (280, 280.0), ("n/a", None)])
def test_parse_price(raw, expected):
    assert parse_price(raw) == expected


def test_parse_date():
    assert parse_date("20261121") == D
    assert parse_date("2026-11-21T19:30:00") == D


def test_json_layout():
    r = parse_showtimes(load("showtimes_json.html"), D)
    assert r.source == "json" and r.booking_open
    assert len(r.shows) == 8
    by = {(s.venue_code, s.show_time): s for s in r.shows}
    s = by[("INBR", time(18, 45))]
    assert s.status == Availability.AVAILABLE
    assert [(t.name, t.price) for t in s.prices] == [("Silver", 190.0), ("Gold", 250.0)]
    assert s.url == "https://in.bookmyshow.com/booktickets/INBR/1002"
    assert by[("INBR", time(22, 0))].status == Availability.SOLD_OUT
    assert by[("CPFR", time(19, 15))].status == Availability.FILLING_FAST
    assert by[("CPFR", time(21, 30))].status == Availability.ALMOST_FULL
    assert by[("KRPG", time(18, 30))].format == "3D"


def test_dom_fallback_layout():
    r = parse_showtimes(load("showtimes_dom.html"), D)
    assert r.source == "dom"
    assert len(r.shows) == 3
    by = {(s.venue_code, s.show_time): s for s in r.shows}
    inox = by[("INBR", time(18, 45))]
    assert inox.status == Availability.AVAILABLE and inox.prices[0].price == 190
    assert inox.url == "https://in.bookmyshow.com/booktickets/INBR/1002"
    assert by[("INBR", time(22, 0))].status == Availability.SOLD_OUT
    kg = by[("KGCB", time(20, 0))]
    assert kg.status == Availability.FILLING_FAST
    assert [(t.price, t.status) for t in kg.prices] == [(150, Availability.FILLING_FAST), (320, Availability.AVAILABLE)]


def test_not_open():
    r = parse_showtimes(load("showtimes_not_open.html"), D)
    assert not r.booking_open and r.shows == [] and r.notes


def test_redirect_to_other_date_means_not_open():
    url = "https://in.bookmyshow.com/movies/coimbatore/example-movie/buytickets/ET00412345/20261128"
    r = parse_showtimes(load("showtimes_json.html"), D, final_url=url)
    assert not r.booking_open and "redirected" in r.notes[0]


def test_garbage_html_is_safe():
    r = parse_showtimes("<html><body><script>window.__INITIAL_STATE__ = {broken</script></body></html>", D)
    assert r.source == "none" and not r.shows


def test_city_movie_links_and_match():
    links = find_movie_links(load("city_movies.html"), "coimbatore")
    assert {c for _, _, c in links} == {"ET00412345", "ET00419999", "ET00400001"}
    assert match_movie(links, "Example Movie")[2] == "ET00412345"
    assert match_movie(links, "another film")[2] == "ET00400001"
    assert match_movie(links, "Nonexistent") is None
