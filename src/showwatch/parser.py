"""Pure HTML -> ShowTime parsing. No browser dependency, fully testable on fixtures.

Strategy:
 1. Embedded JSON state (Next.js __NEXT_DATA__ / window.__INITIAL_STATE__ etc.),
    walked generically for "venue with showtimes" shaped objects. Key names are
    matched through alias lists so small API renames don't break us.
 2. DOM fallback using the selector registry.
 3. If neither yields anything, return source="none" with a note. The watcher
    treats a sudden drop to "none" on a page that used to parse as a layout change.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time
from typing import Any, Iterable

from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode as Node

from .models import Availability, PageResult, PriceTier, ShowTime
from .selectors import Selectors, load_selectors

# ---------------------------------------------------------------- key aliases
VENUE_NAME_KEYS = ("venueName", "VenueName", "venue_name", "theatreName", "TheatreName", "cinemaName")
VENUE_CODE_KEYS = ("venueCode", "VenueCode", "venue_code", "theatreCode")
SHOW_LIST_KEYS = ("showTimes", "ShowTimes", "showtimes", "shows", "Shows", "sessions", "Sessions")
SHOW_TIME_KEYS = ("showTime", "ShowTime", "show_time", "time", "startTime", "showDateTime", "ShowDateTime", "title")
SHOW_DATE_KEYS = ("showDateCode", "ShowDateCode", "showDate", "ShowDate", "date")
AVAIL_KEYS = ("availStatus", "AvailStatus", "availability", "Availability", "status", "Status", "availabilityStatus", "styleId")
SESSION_KEYS = ("sessionId", "SessionId", "session_id", "sid")
CATEGORY_LIST_KEYS = ("categories", "Categories", "priceCategories", "prices", "seatCategories", "categoryPopup")
PRICE_KEYS = ("curPrice", "CurPrice", "price", "Price", "amount", "priceDesc")
PRICE_NAME_KEYS = ("priceDesc", "PriceDesc", "areaName", "AreaName", "categoryName", "name", "label", "desc")
FORMAT_KEYS = ("eventDimension", "EventDimension", "dimension", "format", "screenFormat", "screenAttr")
LANG_KEYS = ("eventLanguage", "EventLanguage", "language", "lang")
SCREEN_KEYS = ("screenName", "ScreenName", "screen", "audiName", "screenAttr")
URL_KEYS = ("url", "href", "bookingUrl", "ctaUrl")

_TIME_RE = re.compile(r"(\d{1,2})[:.](\d{2})\s*([AaPp][Mm])?")
_PRICE_RE = re.compile(r"(?:Rs\.?|INR|₹)?\s*(\d{1,5}(?:,\d{3})*(?:\.\d{1,2})?)")


# ---------------------------------------------------------------- primitives
def _first(d: dict, keys: Iterable[str]) -> Any:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


def parse_time(value: Any) -> time | None:
    if value is None:
        return None
    s = str(value).strip()
    # ISO datetime e.g. 2026-11-21T19:30:00
    if "T" in s and len(s) >= 16:
        try:
            return datetime.fromisoformat(s.replace("Z", "")).time().replace(second=0, microsecond=0)
        except ValueError:
            pass
    # compact 1930
    if re.fullmatch(r"\d{4}", s):
        h, m = int(s[:2]), int(s[2:])
        return time(h, m) if h < 24 and m < 60 else None
    match_t = _TIME_RE.search(s)
    if not match_t:
        return None
    h, mi, ampm = int(match_t.group(1)), int(match_t.group(2)), (match_t.group(3) or "").lower()
    if ampm == "pm" and h != 12:
        h += 12
    elif ampm == "am" and h == 12:
        h = 0
    return time(h, mi) if h < 24 and mi < 60 else None


def parse_date(value: Any) -> date | None:
    if value is None:
        return None
    s = str(value).strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[: len(datetime(2000, 1, 1).strftime(fmt))], fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s.replace("Z", "")).date()
    except ValueError:
        return None


def parse_price(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    m = _PRICE_RE.search(str(value))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def normalise_status(value: Any, sel: Selectors) -> Availability:
    if value is None:
        return Availability.UNKNOWN
    smap: dict = sel.raw("status_map")
    s = str(value).strip().lower().replace("_", " ").replace("-", " ")
    if s in smap:
        return Availability(smap[s])
    for k, v in smap.items():
        if not str(k).isdigit() and str(k) in s:
            return Availability(v)
    for kw, st in sel.raw("status_class_keywords").items():
        if kw in s:
            return Availability(st)
    return Availability.UNKNOWN


def status_from_classes(classes: str, sel: Selectors) -> Availability:
    cl = classes.lower()
    for kw, st in sel.raw("status_class_keywords").items():
        if kw in cl:
            return Availability(st)
    return Availability.UNKNOWN


def _aggregate_status(tiers: list[PriceTier]) -> Availability:
    known = [t.status for t in tiers if t.status != Availability.UNKNOWN]
    if not known:
        return Availability.UNKNOWN
    if all(s == Availability.SOLD_OUT for s in known):
        return Availability.SOLD_OUT
    for s in (Availability.AVAILABLE, Availability.FILLING_FAST, Availability.ALMOST_FULL):
        if s in known:
            return s
    return Availability.UNKNOWN


# ---------------------------------------------------------------- JSON path
def extract_embedded_json(html: str, sel: Selectors | None = None) -> list[Any]:
    sel = sel or load_selectors()
    blobs: list[Any] = []
    tree = HTMLParser(html)
    for css in sel.get("showtimes.embedded_state_script"):
        for node in tree.css(css):
            txt = node.text(deep=True, separator="").strip()
            if txt.startswith(("{", "[")):
                try:
                    blobs.append(json.loads(txt))
                except json.JSONDecodeError:
                    pass
    dec = json.JSONDecoder()
    for name in sel.get("showtimes.embedded_state_globals"):
        for m in re.finditer(rf"{re.escape(name)}\s*=\s*", html):
            start = m.end()
            try:
                obj, _ = dec.raw_decode(html[start:])
                blobs.append(obj)
            except json.JSONDecodeError:
                # sometimes state is a JSON *string*: JSON.parse("...")
                pm = re.match(r'JSON\.parse\((".*?")\)', html[start:start + 2_000_000], re.DOTALL)
                if pm:
                    try:
                        blobs.append(json.loads(json.loads(pm.group(1))))
                    except (json.JSONDecodeError, TypeError):
                        pass
    return blobs


def _walk(obj: Any, depth: int = 0) -> Iterable[dict]:
    if depth > 40:
        return
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v, depth + 1)


def _shows_from_json(blob: Any, page_date: date, sel: Selectors, base_url: str) -> list[ShowTime]:
    out: list[ShowTime] = []
    for d in _walk(blob):
        venue = _first(d, VENUE_NAME_KEYS)
        if not venue and isinstance(d.get("additionalData"), dict):
            venue = _first(d["additionalData"], VENUE_NAME_KEYS)
        shows = _first(d, SHOW_LIST_KEYS)
        if not shows and isinstance(d.get("showtimesSections"), list):
            shows = [sh for sec in d["showtimesSections"] if isinstance(sec, dict) for sh in sec.get("showtimes", [])]
        if not venue or not isinstance(shows, list):
            continue
        venue_code = _first(d, VENUE_CODE_KEYS)
        if not venue_code and isinstance(d.get("additionalData"), dict):
            venue_code = _first(d["additionalData"], VENUE_CODE_KEYS)
        for s in shows:
            if not isinstance(s, dict):
                continue
            t = parse_time(_first(s, SHOW_TIME_KEYS))
            if t is None:
                continue
            sdate = parse_date(_first(s, SHOW_DATE_KEYS)) or page_date
            raw_dt = _first(s, ("showDateTime", "ShowDateTime"))
            parsed_dt = parse_date(raw_dt) if raw_dt else None
            if parsed_dt is not None:
                sdate = parsed_dt
            tiers: list[PriceTier] = []
            cats = _first(s, CATEGORY_LIST_KEYS)
            if not cats and isinstance(s.get("additionalData"), dict):
                cats = _first(s["additionalData"], CATEGORY_LIST_KEYS)
            if isinstance(cats, list):
                for c in cats:
                    if not isinstance(c, dict):
                        continue
                    p = parse_price(_first(c, PRICE_KEYS))
                    if p is None:
                        continue
                    tiers.append(PriceTier(
                        name=str(_first(c, PRICE_NAME_KEYS) or ""),
                        price=p,
                        status=normalise_status(_first(c, AVAIL_KEYS), sel),
                    ))
            status = normalise_status(_first(s, AVAIL_KEYS), sel)
            if status == Availability.UNKNOWN:
                status = _aggregate_status(tiers)
            session_id = _first(s, SESSION_KEYS)
            if not session_id and isinstance(s.get("cta"), dict):
                analytics = s["cta"].get("analytics", {})
                if isinstance(analytics, dict):
                    session_id = analytics.get("show_session_id")
            url = _first(s, URL_KEYS)
            if not url and isinstance(s.get("cta"), dict):
                url = s["cta"].get("url")
            if url and str(url).startswith("/"):
                url = base_url.rstrip("/") + str(url)
            if not url and venue_code and session_id:
                url = sel.url("booktickets", venue_code=venue_code, session_id=session_id)
            out.append(ShowTime(
                venue=str(venue).strip(),
                venue_code=str(venue_code) if venue_code else None,
                show_date=sdate,
                show_time=t,
                status=status,
                prices=tiers,
                session_id=str(session_id) if session_id else None,
                url=url,
                format=_s(_first(s, FORMAT_KEYS) or _first(d, FORMAT_KEYS)),
                language=_s(_first(s, LANG_KEYS) or _first(d, LANG_KEYS)),
                screen=_s(_first(s, SCREEN_KEYS)),
            ))
    return out


def _s(v: Any) -> str | None:
    return str(v).strip() if v not in (None, "") else None


# ---------------------------------------------------------------- DOM path
def _css_first(node: Node | HTMLParser, selectors: list[str]) -> Node | None:
    for css in selectors:
        try:
            found = node.css_first(css)
        except Exception:
            continue
        if found is not None:
            return found
    return None


def _css_all(node: Node | HTMLParser, selectors: list[str]) -> list[Node]:
    for css in selectors:
        try:
            found = node.css(css)
        except Exception:
            continue
        if found:
            return found
    return []


def _attr(node: Node, names: list[str]) -> str | None:
    for n in names:
        v = node.attributes.get(n)
        if v:
            return v
    return None


def _shows_from_dom(html: str, page_date: date, sel: Selectors, base_url: str) -> list[ShowTime]:
    tree = HTMLParser(html)
    out: list[ShowTime] = []
    for vb in _css_all(tree, sel.get("showtimes.venue_block")):
        name_node = _css_first(vb, sel.get("showtimes.venue_name"))
        venue = (name_node.text(strip=True) if name_node else None) or vb.attributes.get("data-name")
        if not venue:
            continue
        venue_code = vb.attributes.get("data-id") or vb.attributes.get("data-venue-code")
        for pill in _css_all(vb, sel.get("showtimes.showtime_item")):
            tnode = _css_first(pill, sel.get("showtimes.showtime_time"))
            t = parse_time((tnode or pill).text(strip=True)) or parse_time(pill.attributes.get("data-display-showtime"))
            if t is None:
                continue
            raw_status = _attr(pill, sel.get("showtimes.attr_availability"))
            status = normalise_status(raw_status, sel) if raw_status else Availability.UNKNOWN
            if status == Availability.UNKNOWN:
                status = status_from_classes(pill.attributes.get("class") or "", sel)
            tiers: list[PriceTier] = []
            raw_prices = _attr(pill, sel.get("showtimes.attr_price"))
            if raw_prices:
                tiers = _parse_price_attr(raw_prices, sel)
            href = _attr(pill, sel.get("showtimes.attr_href"))
            if href and href.startswith("/"):
                href = base_url.rstrip("/") + href
            out.append(ShowTime(
                venue=venue.strip(),
                venue_code=venue_code,
                show_date=page_date,
                show_time=t,
                status=status,
                prices=tiers,
                session_id=_attr(pill, sel.get("showtimes.attr_session_id")),
                url=href if href and href.startswith("http") else None,
                format=pill.attributes.get("data-format"),
                language=pill.attributes.get("data-language"),
            ))
    return out


def _parse_price_attr(raw: str, sel: Selectors) -> list[PriceTier]:
    """Accepts JSON list/dict, or 'Name:Price:Status|Name:Price' text."""
    raw = raw.strip()
    try:
        data = json.loads(raw)
        items = data if isinstance(data, list) else _first(data, CATEGORY_LIST_KEYS) or []
        tiers = []
        for c in items:
            if isinstance(c, dict) and (p := parse_price(_first(c, PRICE_KEYS))) is not None:
                tiers.append(PriceTier(name=str(_first(c, PRICE_NAME_KEYS) or ""), price=p,
                                       status=normalise_status(_first(c, AVAIL_KEYS), sel)))
        return tiers
    except json.JSONDecodeError:
        pass
    tiers = []
    for chunk in raw.split("|"):
        parts = [p.strip() for p in chunk.split(":")]
        if len(parts) >= 2 and (p := parse_price(parts[1])) is not None:
            st = normalise_status(parts[2], sel) if len(parts) > 2 else Availability.UNKNOWN
            tiers.append(PriceTier(name=parts[0], price=p, status=st))
    return tiers


# ---------------------------------------------------------------- public API
def _dedupe(shows: list[ShowTime]) -> list[ShowTime]:
    seen: dict[str, ShowTime] = {}
    for s in shows:
        k = s.key + "|" + (s.session_id or "")
        if k not in seen or (not seen[k].prices and s.prices):
            seen[k] = s
    return sorted(seen.values(), key=lambda s: (s.venue.lower(), s.show_date, s.show_time))


def parse_showtimes(html: str, page_date: date, *, final_url: str | None = None,
                    sel: Selectors | None = None) -> PageResult:
    sel = sel or load_selectors()
    base = sel.url("base")
    notes: list[str] = []

    # BookMyShow redirects to the nearest open date when the requested one isn't open.
    if final_url and page_date.strftime("%Y%m%d") not in final_url:
        notes.append(f"redirected away from requested date ({final_url})")
        return PageResult(requested_date=page_date, booking_open=False, source="none",
                          final_url=final_url, notes=notes)

    shows: list[ShowTime] = []
    source = "none"
    for blob in extract_embedded_json(html, sel):
        shows.extend(_shows_from_json(blob, page_date, sel, base))
    if shows:
        source = "json"
    else:
        shows = _shows_from_dom(html, page_date, sel, base)
        if shows:
            source = "dom"
    shows = [s for s in _dedupe(shows) if s.show_date == page_date]
    if not shows:
        notes.append("no showtimes parsed (booking not open, or layout changed)")
    return PageResult(requested_date=page_date, booking_open=bool(shows), source=source,
                      shows=shows, final_url=final_url, notes=notes)


def find_movie_links(html: str, city: str, sel: Selectors | None = None) -> list[tuple[str, str, str]]:
    """Return [(title, slug, event_code)] from a city movies listing page."""
    sel = sel or load_selectors()
    rx = re.compile(sel.first("urls.movie_link_regex", city=city.lower()))
    tree = HTMLParser(html)
    out: dict[str, tuple[str, str, str]] = {}
    for a in tree.css("a[href]"):
        m = rx.search(a.attributes.get("href") or "")
        if not m:
            continue
        slug, code = m.group(1), m.group(2)
        title = a.text(strip=True, separator=" ") or a.attributes.get("aria-label") or slug.replace("-", " ")
        out.setdefault(code, (title, slug, code))
    return list(out.values())


def match_movie(links: list[tuple[str, str, str]], name: str) -> tuple[str, str, str] | None:
    def norm(s: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    target = norm(name)
    exact = [lnk for lnk in links if norm(lnk[1].replace("-", " ")) == target or norm(lnk[0]).startswith(target)]
    if exact:
        return exact[0]
    loose = [lnk for lnk in links if target in norm(lnk[0]) or target in norm(lnk[1].replace("-", " "))]
    return loose[0] if loose else None
