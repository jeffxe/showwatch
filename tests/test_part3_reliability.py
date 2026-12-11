"""Part 3 tests:
- `showwatch canary` command (fixtures & mocks only; zero live site requests)
- `scripts/refresh_fixtures.py` HTML sanitizer & CLI
- Structured `FailureCode` enum across halts/logs, `showwatch status`, and dashboard
- Stale-heartbeat detection in `is_heartbeat_stale`, `showwatch status`, and dashboard
"""
from __future__ import annotations

import copy
import importlib.util
import json
import threading
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import yaml
from typer.testing import CliRunner

from conftest import FIXTURES, ROOT, make_async_page_mock
from showwatch import paths
from showwatch.canary import run_canary_async
from showwatch.cli import app as cli_app
from showwatch.models import Availability, BookingState, FailureCode, ShowTime, is_heartbeat_stale
from showwatch.notify.base import CompositeNotifier
from showwatch.parser import parse_showtimes
from showwatch.payment import PaymentGuard
from showwatch.resilience import BlockedError
from showwatch.selectors import Selectors, load_selectors
from showwatch.store import Store
from showwatch.web.server import create_server


def _load_refresh_fixtures_module():
    spec = importlib.util.spec_from_file_location("refresh_fixtures", ROOT / "scripts" / "refresh_fixtures.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 1. `showwatch canary` (fixtures & mocks only)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("fixture_name,expected_source,expected_count", [
    ("showtimes_json.html", "json", 8),
    ("showtimes_dom.html", "dom", 3),
])
async def test_canary_passes_without_alerting_when_shows_parse(cfg, fixture_name, expected_source, expected_count):
    mock_n = AsyncMock()
    mock_n.send.return_value = True
    notifier = CompositeNotifier([("mock", mock_n)])

    html = (FIXTURES / fixture_name).read_text(encoding="utf-8")
    res = await run_canary_async(cfg, html=html, on_date=date(2026, 11, 21), notifier=notifier)

    assert res.ok is True
    assert res.shows_count == expected_count
    assert res.source == expected_source
    assert res.failure_code is None
    assert res.alert_sent is False
    mock_n.send.assert_not_called()


@pytest.mark.asyncio
async def test_canary_alerts_when_zero_shows_found(cfg):
    mock_n = AsyncMock()
    mock_n.send.return_value = True
    notifier = CompositeNotifier([("mock", mock_n)])

    html = (FIXTURES / "showtimes_not_open.html").read_text(encoding="utf-8")
    res = await run_canary_async(cfg, html=html, on_date=date(2026, 11, 21), notifier=notifier)

    assert res.ok is False
    assert res.shows_count == 0
    assert res.failure_code == FailureCode.CANARY_ZERO_SHOWS
    assert res.alert_sent is True
    mock_n.send.assert_awaited_once()
    sent_title, sent_body = mock_n.send.call_args.args[:2]
    assert FailureCode.CANARY_ZERO_SHOWS.value in sent_title
    assert "0 shows" in sent_body


@pytest.mark.asyncio
async def test_canary_alerts_selector_missing_when_layout_selectors_fail_to_resolve(cfg):
    mock_n = AsyncMock()
    mock_n.send.return_value = True
    notifier = CompositeNotifier([("mock", mock_n)])

    changed_html = "<html><body><main class='bms-2027-redesign'><section>Some text</section></main></body></html>"
    res = await run_canary_async(cfg, html=changed_html, on_date=date(2026, 11, 21), notifier=notifier)

    assert res.ok is False
    assert res.failure_code == FailureCode.SELECTOR_MISSING
    assert res.missing_selectors
    assert res.alert_sent is True
    mock_n.send.assert_awaited_once()
    assert FailureCode.SELECTOR_MISSING.value in mock_n.send.call_args.args[0]


@pytest.mark.asyncio
async def test_canary_alerts_selector_missing_when_selector_registry_incomplete(cfg):
    mock_n = AsyncMock()
    mock_n.send.return_value = True
    notifier = CompositeNotifier([("mock", mock_n)])

    incomplete_sel = Selectors({"urls": {"base": "https://in.bookmyshow.com"}})
    html = (FIXTURES / "showtimes_json.html").read_text(encoding="utf-8")
    res = await run_canary_async(cfg, html=html, sel=incomplete_sel, notifier=notifier)

    assert res.ok is False
    assert res.failure_code == FailureCode.SELECTOR_MISSING
    assert "payment.pay_button" in res.missing_selectors
    assert res.alert_sent is True
    mock_n.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_canary_with_mock_fetcher_is_read_only_and_handles_rate_limit(cfg):
    @dataclass
    class FakeFetched:
        status: int
        html: str
        final_url: str

    class BlockingFetcher:
        async def fetch(self, url: str):
            raise BlockedError("HTTP 429")

        async def captcha_present(self) -> bool:
            return False

    mock_n = AsyncMock()
    mock_n.send.return_value = True
    notifier = CompositeNotifier([("mock", mock_n)])

    cfg_with_codes = cfg.model_copy(
        update={"movie": cfg.movie.model_copy(update={"slug": "example-movie", "event_code": "ET00412345"})}
    )
    res = await run_canary_async(cfg_with_codes, fetcher=BlockingFetcher(), notifier=notifier)
    assert res.ok is False
    assert res.failure_code == FailureCode.RATE_LIMITED
    assert res.alert_sent is True
    mock_n.send.assert_awaited_once()


def test_cli_canary_command_with_fixtures(monkeypatch):
    monkeypatch.chdir(paths.ROOT)
    runner = CliRunner()
    mock_notifier = AsyncMock()

    with patch("showwatch.canary.build_notifier", return_value=mock_notifier):
        ok_res = runner.invoke(
            cli_app,
            ["canary", "--html", str(FIXTURES / "showtimes_json.html"), "--date", "2026-11-21"],
        )
        assert ok_res.exit_code == 0
        assert "CANARY OK: 8 show(s)" in ok_res.output
        mock_notifier.send.assert_not_called()

        zero_res = runner.invoke(
            cli_app,
            ["canary", "--html", str(FIXTURES / "showtimes_not_open.html"), "--date", "2026-11-21"],
        )
        assert zero_res.exit_code == 1
        assert FailureCode.CANARY_ZERO_SHOWS.value in zero_res.output
        mock_notifier.send.assert_awaited_once()


# ---------------------------------------------------------------------------
# 2. `scripts/refresh_fixtures.py` HTML sanitizer
# ---------------------------------------------------------------------------
def test_refresh_fixtures_sanitizer_strips_all_pii_and_preserves_showtime_parsing(tmp_path: Path):
    rf = _load_refresh_fixtures_module()
    base_fixture = (FIXTURES / "showtimes_json.html").read_text(encoding="utf-8")

    dirty_injection = """
    <!-- Dirty personal data block -->
    <meta http-equiv="set-cookie" content="_bms_session=sec_cookie_998877; Path=/; HttpOnly">
    <div class="header-profile">
      <span>Hi, Karthik Subramanian</span>
      <a href="mailto:karthik.sub@gmail.com">karthik.sub@gmail.com</a>
      <a href="tel:+919876543210">+91 98765 43210</a>
      <span>Alt mobile: 87654-32109</span>
      <a href="https://api.callmebot.com/whatsapp.php?phone=919876543210&amp;apikey=superSecretKey99&amp;token=urlTok123">WA</a>
      <a href="upi://pay?pa=karthik.s@okhdfcbank&amp;pn=Karthik&amp;am=876.80">Pay UPI</a>
      <span>Saved VPA: karthik.s@okhdfcbank and secondary@ybl</span>
      <input type="email" id="deemed-email" value="karthik.sub@gmail.com">
      <input type="tel" id="deemed-mobile-number" value="9876543210">
    </div>
    <script>
      document.cookie = "cf_clearance=secret_cf_cookie_abc123; _bms_token=tok_xyz987";
      window.__USER_PROFILE__ = {
        "fullName": "Karthik Subramanian",
        "emailId": "karthik.sub@gmail.com",
        "mobileNo": "9876543210",
        "accessToken": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
        "authorization": "Bearer secretBearerToken_ABCDEF123456",
        "apiKey": "bms_live_api_key_556677",
        "upi_id": "karthik.s@okhdfcbank",
        "cookies": "__cf_bm=cookieval123",
        "ipAddress": "103.21.58.142"
      };
    </script>
    Set-Cookie: sessionid=raw_header_cookie_val; Secure
    """
    raw_html = base_fixture.replace("</body>", dirty_injection + "\n</body>")

    raw_file = tmp_path / "raw_page.html"
    out_file = tmp_path / "clean_fixture.html"
    raw_file.write_text(raw_html, encoding="utf-8")

    rc = rf.main(["--input", str(raw_file), "--output", str(out_file)])
    assert rc == 0
    cleaned = out_file.read_text(encoding="utf-8")

    # Verify every single secret & PII item was stripped
    forbidden_substrings = [
        "sec_cookie_998877",
        "secret_cf_cookie_abc123",
        "tok_xyz987",
        "cookieval123",
        "raw_header_cookie_val",
        "Karthik Subramanian",
        "karthik.sub@gmail.com",
        "98765 43210",
        "9876543210",
        "87654-32109",
        "superSecretKey99",
        "urlTok123",
        "karthik.s@okhdfcbank",
        "secondary@ybl",
        "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
        "secretBearerToken_ABCDEF123456",
        "bms_live_api_key_556677",
        "103.21.58.142",
    ]
    for secret in forbidden_substrings:
        assert secret not in cleaned, f"Leaked secret in sanitized fixture: {secret}"

    # Verify showtime parsing, prices, dates, and session IDs remain 100% intact!
    parsed = parse_showtimes(cleaned, date(2026, 11, 21))
    assert parsed.booking_open is True
    assert parsed.source == "json"
    assert len(parsed.shows) == 8
    inox = next(s for s in parsed.shows if s.venue_code == "INBR" and s.show_time == time(18, 45))
    assert inox.prices[0].price == 190.0
    assert inox.session_id == "1002"


# ---------------------------------------------------------------------------
# 3. Structured FailureCode enum across failures, CLI `status`, and dashboard
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "missing_stage,expected_code",
    [
        ("upi_option", FailureCode.PAYMENT_METHOD_NOT_FOUND),
        ("pay_button", FailureCode.PAY_BUTTON_NOT_FOUND),
    ],
)
async def test_payment_failures_record_structured_failure_code_in_status_and_dashboard(
    cfg,
    monkeypatch,
    missing_stage,
    expected_code,
):
    monkeypatch.chdir(paths.ROOT)
    auto_cfg = cfg.model_copy(update={"payment": cfg.payment.model_copy(update={"auto_select_payment": True})})
    store = Store(paths.DB_PATH)
    run_id = store.start_run("run")
    guard = PaymentGuard(auto_cfg, store, run_id)

    show = ShowTime(
        venue="INOX: Brookefields",
        show_date=date(2026, 11, 21),
        show_time=time(18, 45),
        status=Availability.AVAILABLE,
    )
    upi_loc = AsyncMock()

    async def fake_find(page, selectors, timeout_ms=5000):
        joined = " ".join(selectors)
        if missing_stage == "upi_option":
            return None, None
        if "Pay by any UPI App" in joined:
            return upi_loc, "upi"
        return None, None  # pay_button & upi_qr_option missing

    with patch("showwatch.payment.find_locator", side_effect=fake_find), \
         patch("showwatch.payment.asyncio.sleep", return_value=None):
        outcome = await guard.process_payment(make_async_page_mock(), load_selectors(), show, AsyncMock())

    assert outcome == expected_code.value
    assert store.failure_code() == expected_code.value
    store.conn.close()

    # 1. Surfaced in `showwatch status`
    runner = CliRunner()
    st_out = runner.invoke(cli_app, ["status"])
    assert st_out.exit_code == 0
    assert f"failure code: {expected_code.value}" in st_out.output

    # 2. Surfaced in dashboard `/api/status`
    httpd = create_server(0)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status") as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["failure_code"] == expected_code.value
        assert expected_code.value in payload["status_label"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_failure_code_enum_covers_required_codes():
    values = {c.value for c in FailureCode}
    required = {
        "payment_method_not_found",
        "pay_button_not_found",
        "selector_missing",
        "rate_limited",
        "session_expired",
    }
    assert required.issubset(values)


# ---------------------------------------------------------------------------
# 4. Stale-heartbeat detection (`is_heartbeat_stale`, CLI `status`, dashboard)
# ---------------------------------------------------------------------------
def test_is_heartbeat_stale_boundaries():
    ref = datetime(2026, 12, 10, 12, 0, 0)

    # Non-WATCHING states are never flagged stale
    assert is_heartbeat_stale("IDLE", None, 10, now=ref) == (False, None)
    assert is_heartbeat_stale("CONFIRMED", "2026-12-09T00:00:00", 10, now=ref) == (False, None)

    # WATCHING with missing heartbeat -> stale
    assert is_heartbeat_stale("WATCHING", None, 10, now=ref) == (True, None)

    # WATCHING within threshold (10m = 600s) -> fresh
    hb_fresh = (ref - timedelta(minutes=9, seconds=59)).isoformat(timespec="seconds")
    assert is_heartbeat_stale("WATCHING", hb_fresh, 10, now=ref) == (False, 599)

    # WATCHING exact boundary (600s) -> fresh
    hb_exact = (ref - timedelta(minutes=10)).isoformat(timespec="seconds")
    assert is_heartbeat_stale("WATCHING", hb_exact, 10, now=ref) == (False, 600)

    # WATCHING past threshold (601s) -> STALE
    hb_old = (ref - timedelta(minutes=10, seconds=1)).isoformat(timespec="seconds")
    assert is_heartbeat_stale("WATCHING", hb_old, 10, now=ref) == (True, 601)


def test_stale_heartbeat_surfaced_in_cli_status_and_dashboard(base_cfg_dict, monkeypatch):
    monkeypatch.chdir(paths.ROOT)

    # Write configurable stale_heartbeat_minutes = 5 into sandbox config.yaml
    cfg_dict = copy.deepcopy(base_cfg_dict)
    cfg_dict.setdefault("notify", {})["stale_heartbeat_minutes"] = 5
    (paths.ROOT / "config.yaml").write_text(yaml.safe_dump(cfg_dict), encoding="utf-8")

    store = Store(paths.DB_PATH)
    store.set_booking_state(BookingState.WATCHING, movie="Example Movie", city="coimbatore")
    old_hb = (datetime.now() - timedelta(minutes=12)).isoformat(timespec="seconds")
    store.set("last_heartbeat", old_hb)
    store.conn.close()

    runner = CliRunner()
    res_stale = runner.invoke(cli_app, ["status"])
    assert res_stale.exit_code == 0
    assert "STALE" in res_stale.output
    assert "5m" in res_stale.output

    httpd = create_server(0)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status") as resp:
            dash_stale = json.loads(resp.read().decode("utf-8"))
        assert dash_stale["state"] == "WATCHING"
        assert dash_stale["heartbeat_stale"] is True
        assert dash_stale["stale_heartbeat_minutes"] == 5
        assert "STALE" in dash_stale["status_label"]
        assert "STALE" in (dash_stale["stale_warning"] or "")

        # Record a fresh heartbeat -> STALE warning disappears in both CLI and dashboard
        st2 = Store(paths.DB_PATH)
        st2.set("last_heartbeat", datetime.now().isoformat(timespec="seconds"))
        st2.conn.close()

        res_fresh = runner.invoke(cli_app, ["status"])
        assert res_fresh.exit_code == 0
        assert "STALE" not in res_fresh.output

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status") as resp2:
            dash_fresh = json.loads(resp2.read().decode("utf-8"))
        assert dash_fresh["heartbeat_stale"] is False
        assert dash_fresh["stale_warning"] is None
        assert "STALE" not in dash_fresh["status_label"]
    finally:
        httpd.shutdown()
        httpd.server_close()
