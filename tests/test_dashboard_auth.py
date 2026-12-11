"""Unit and integration tests for dashboard auth, session token guard, and secrets redaction."""
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from showwatch.web import server
from showwatch.web.server import _SESSION_TOKEN, DashboardHandler, sanitize_config


@pytest.fixture(scope="module")
def running_test_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), DashboardHandler)
    host, port = httpd.server_address
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://{host}:{port}"
    httpd.shutdown()
    httpd.server_close()


def test_dashboard_binds_to_localhost_only():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), DashboardHandler)
    host, port = httpd.server_address
    assert host == "127.0.0.1"
    httpd.server_close()


def test_dashboard_serves_html_with_embedded_token(running_test_server):
    req = urllib.request.Request(f"{running_test_server}/")
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        html = resp.read().decode("utf-8")
        assert _SESSION_TOKEN in html
        assert "ShowWatch" in html


def test_post_requires_session_token_and_rejects_missing(running_test_server):
    req = urllib.request.Request(
        f"{running_test_server}/api/action/stop",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req)
    assert exc_info.value.code == 403
    body = json.loads(exc_info.value.read().decode("utf-8"))
    assert "Forbidden" in body.get("error", "")


def test_post_succeeds_with_valid_session_token(running_test_server):
    req = urllib.request.Request(
        f"{running_test_server}/api/action/stop",
        data=b"{}",
        headers={
            "Content-Type": "application/json",
            "X-ShowWatch-Token": _SESSION_TOKEN,
        },
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        res = json.loads(resp.read().decode("utf-8"))
        assert res.get("success") is True


def test_toggle_auto_pay_endpoint(running_test_server):
    req = urllib.request.Request(
        f"{running_test_server}/api/action/toggle-auto-pay",
        data=json.dumps({"enabled": True}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-ShowWatch-Token": _SESSION_TOKEN,
        },
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        res = json.loads(resp.read().decode("utf-8"))
        assert res.get("success") is True
        assert res.get("auto_select_payment") is True


def test_sanitize_config_redacts_secrets():
    raw_cfg = {
        "city": "coimbatore",
        "telegram": {
            "bot_token": "12345:secret_bot_token",
            "chat_id": "987654321",
        },
        "payment": {
            "upi_id": "secret@oksbi",
            "password": "secretpassword",
            "auto_select_payment": True,
        },
    }
    safe = sanitize_config(raw_cfg)
    assert safe["telegram"]["bot_token"] == "••••••••"
    assert safe["telegram"]["chat_id"] == "••••••••"
    assert "upi_id" not in safe["payment"]
    assert "password" not in safe["payment"]
    assert safe["payment"]["auto_select_payment"] is True


def test_api_status_does_not_leak_env_upi_id(monkeypatch, running_test_server):
    monkeypatch.setenv("BMS_UPI_ID", "supersecret@upi")
    req = urllib.request.Request(f"{running_test_server}/api/status")
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        raw_text = json.dumps(data)
        assert "supersecret@upi" not in raw_text
        assert data.get("upi_configured") is True


# ---------------------------------------------------------------------------
# Part 2: Host validation, Origin validation, CSRF coverage, non-default port,
# CORS removal, and strict 127.0.0.1 binding
# ---------------------------------------------------------------------------
def _server_port(base_url: str) -> int:
    return int(base_url.rsplit(":", 1)[1])


def _raw_http_request(
    port: int,
    method: str,
    path: str,
    headers: list[tuple[str, str]],
    body: bytes = b"",
) -> tuple[int, dict[str, str], bytes]:
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        if body and not any(k.lower() == "content-length" for k, _ in headers):
            conn.putheader("Content-Length", str(len(body)))
        for k, v in headers:
            conn.putheader(k, v)
        conn.endheaders(body if body else None)
        resp = conn.getresponse()
        data = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdrs, data
    finally:
        conn.close()


@pytest.mark.parametrize(
    "bad_host_template",
    [
        "evil.example",
        "evil.example:{port}",
        "127.0.0.1.nip.io:{port}",
        "evil.localhost:{port}",
        "localhost.:{port}",
        "0.0.0.0:{port}",
        "[::1]:{port}",
        "127.0.0.1",          # missing :<port>
        "localhost",          # missing :<port>
        "127.0.0.1:65534",    # wrong port
        "localhost:65534",    # wrong port
        "127.0.0.1:{port}@evil.example",
        "",
    ],
)
def test_bad_host_header_rejected_with_403_on_get_post_and_options(running_test_server, bad_host_template):
    port = _server_port(running_test_server)
    bad_host = bad_host_template.format(port=port)

    # GET rejected with 403
    status_get, _, _ = _raw_http_request(port, "GET", "/api/status", [("Host", bad_host)])
    assert status_get == 403

    # POST rejected with 403 even with valid CSRF token and valid Origin
    status_post, _, _ = _raw_http_request(
        port,
        "POST",
        "/api/action/stop",
        [
            ("Host", bad_host),
            ("Origin", f"http://127.0.0.1:{port}"),
            ("Content-Type", "application/json"),
            ("X-ShowWatch-Token", _SESSION_TOKEN),
        ],
        body=b"{}",
    )
    assert status_post == 403

    # OPTIONS rejected with 403
    status_opt, _, _ = _raw_http_request(port, "OPTIONS", "/api/config", [("Host", bad_host)])
    assert status_opt == 403


def test_missing_or_duplicate_host_header_rejected_with_403(running_test_server):
    port = _server_port(running_test_server)

    # Completely missing Host header
    status_missing, _, _ = _raw_http_request(port, "GET", "/api/status", [])
    assert status_missing == 403

    # Duplicate Host headers (smuggling / rebinding attempt)
    status_dup, _, _ = _raw_http_request(
        port,
        "GET",
        "/api/status",
        [("Host", f"127.0.0.1:{port}"), ("Host", "evil.example")],
    )
    assert status_dup == 403


@pytest.mark.parametrize("host_prefix", ["127.0.0.1", "localhost", "LOCALHOST"])
def test_allowed_host_headers_accepted(running_test_server, host_prefix):
    port = _server_port(running_test_server)
    status, hdrs, body = _raw_http_request(port, "GET", "/api/status", [("Host", f"{host_prefix}:{port}")])
    assert status == 200
    assert "access-control-allow-origin" not in hdrs
    assert json.loads(body.decode("utf-8"))["state"] in ("IDLE", "WATCHING")


@pytest.mark.parametrize(
    "bad_origin_template",
    [
        "http://evil.example",
        "https://in.bookmyshow.com",
        "null",
        "",
        "http://127.0.0.1:8080",          # wrong port (ephemeral server port != 8080)
        "https://127.0.0.1:{port}",       # wrong scheme
        "https://localhost:{port}",       # wrong scheme
        "http://localhost.evil.com:{port}",
        "http://127.0.0.1:{port}/extra",
    ],
)
def test_post_rejects_bad_origin_even_with_valid_csrf(running_test_server, bad_origin_template):
    port = _server_port(running_test_server)
    assert port != 8080
    bad_origin = bad_origin_template.format(port=port)

    status, _, raw = _raw_http_request(
        port,
        "POST",
        "/api/action/stop",
        [
            ("Host", f"127.0.0.1:{port}"),
            ("Origin", bad_origin),
            ("Content-Type", "application/json"),
            ("X-ShowWatch-Token", _SESSION_TOKEN),
        ],
        body=b"{}",
    )
    assert status == 403
    assert "Origin" in json.loads(raw.decode("utf-8")).get("error", "")


def test_post_rejects_duplicate_origin_bad_referer_and_cross_site_fetch(running_test_server):
    port = _server_port(running_test_server)

    # Duplicate Origin headers
    st_dup, _, _ = _raw_http_request(
        port,
        "POST",
        "/api/action/stop",
        [
            ("Host", f"127.0.0.1:{port}"),
            ("Origin", f"http://127.0.0.1:{port}"),
            ("Origin", "http://evil.example"),
            ("Content-Type", "application/json"),
            ("X-ShowWatch-Token", _SESSION_TOKEN),
        ],
        body=b"{}",
    )
    assert st_dup == 403

    # Bad Referer when Origin is absent
    st_ref, _, _ = _raw_http_request(
        port,
        "POST",
        "/api/action/stop",
        [
            ("Host", f"127.0.0.1:{port}"),
            ("Referer", "http://evil.example/csrf.html"),
            ("Content-Type", "application/json"),
            ("X-ShowWatch-Token", _SESSION_TOKEN),
        ],
        body=b"{}",
    )
    assert st_ref == 403

    # Cross-site Sec-Fetch-Site metadata
    st_sfs, _, _ = _raw_http_request(
        port,
        "POST",
        "/api/action/stop",
        [
            ("Host", f"127.0.0.1:{port}"),
            ("Sec-Fetch-Site", "cross-site"),
            ("Content-Type", "application/json"),
            ("X-ShowWatch-Token", _SESSION_TOKEN),
        ],
        body=b"{}",
    )
    assert st_sfs == 403


@pytest.mark.parametrize("origin_host", ["127.0.0.1", "localhost"])
def test_post_accepts_valid_same_origin_with_csrf(running_test_server, origin_host):
    port = _server_port(running_test_server)
    st, hdrs, raw = _raw_http_request(
        port,
        "POST",
        "/api/action/stop",
        [
            ("Host", f"{origin_host}:{port}"),
            ("Origin", f"http://{origin_host}:{port}"),
            ("Sec-Fetch-Site", "same-origin"),
            ("Content-Type", "application/json"),
            ("X-ShowWatch-Token", _SESSION_TOKEN),
        ],
        body=b"{}",
    )
    assert st == 200
    assert "access-control-allow-origin" not in hdrs
    assert json.loads(raw.decode("utf-8"))["success"] is True


@pytest.mark.parametrize(
    "route",
    [
        "/api/action/start",
        "/api/action/stop",
        "/api/action/reset",
        "/api/action/dry-run",
        "/api/action/toggle-auto-pay",
        "/api/config",
    ],
)
@pytest.mark.parametrize(
    "hdr_token,body_obj",
    [
        (None, {}),                                          # missing token everywhere
        ("", {}),                                            # empty header token
        ("wrong-token", {}),                                 # wrong header token
        (_SESSION_TOKEN[:-1] + ("0" if _SESSION_TOKEN[-1] != "0" else "1"), {}),  # 1-char tampered token
        (None, {"token": "wrong-body-token"}),               # wrong body token
        ("wrong-header", {"token": _SESSION_TOKEN}),         # header/body mismatch
        (_SESSION_TOKEN, {"token": "wrong-body"}),           # header/body mismatch
    ],
)
def test_every_mutating_route_rejects_missing_or_wrong_csrf(
    running_test_server,
    monkeypatch,
    route,
    hdr_token,
    body_obj,
):
    port = _server_port(running_test_server)
    monkeypatch.setattr(server, "start_watcher_process", lambda: pytest.fail("start_watcher_process must not run"))
    monkeypatch.setattr(server, "run_instant_check", lambda: pytest.fail("run_instant_check must not run"))

    headers = [
        ("Host", f"127.0.0.1:{port}"),
        ("Origin", f"http://127.0.0.1:{port}"),
        ("Content-Type", "application/json"),
    ]
    if hdr_token is not None:
        headers.append(("X-ShowWatch-Token", hdr_token))

    st, _, _ = _raw_http_request(port, "POST", route, headers, body=json.dumps(body_obj).encode("utf-8"))
    assert st == 403


def test_non_default_port_9000_works_and_removes_hardcoded_cors():
    from showwatch import paths
    from showwatch.store import Store

    # Seed a snapshot to also verify /api/shows loads config.yaml and evaluates match/rejection
    st = Store(paths.DB_PATH)
    st.upsert_snapshot(
        show_key="inbr|20261121|1900|2d",
        venue="INOX: Brookefields Mall",
        show_date="2026-11-21",
        show_time="19:00",
        status="available",
        min_price=200.0,
        max_price=250.0,
        url="https://in.bookmyshow.com/booktickets/INBR/1",
    )
    st.conn.close()

    try:
        httpd = server.create_server(9000)
    except OSError:
        # Fallback only if another OS service already occupies TCP 9000
        httpd = server.create_server(0)

    host, port = httpd.server_address
    assert host == "127.0.0.1"
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        # 1. GET / and /api/shows on non-default port with localhost:<port>
        s_html, h_html, b_html = _raw_http_request(port, "GET", "/", [("Host", f"localhost:{port}")])
        assert s_html == 200
        assert "access-control-allow-origin" not in h_html
        assert _SESSION_TOKEN in b_html.decode("utf-8")

        s_shows, h_shows, b_shows = _raw_http_request(port, "GET", "/api/shows", [("Host", f"127.0.0.1:{port}")])
        assert s_shows == 200
        assert "access-control-allow-origin" not in h_shows
        shows_payload = json.loads(b_shows.decode("utf-8"))
        assert shows_payload["count"] == 1
        assert shows_payload["shows"][0]["is_match"] is True

        # 2. Same-origin POST on non-default port succeeds
        s_post, h_post, b_post = _raw_http_request(
            port,
            "POST",
            "/api/action/toggle-auto-pay",
            [
                ("Host", f"localhost:{port}"),
                ("Origin", f"http://localhost:{port}"),
                ("Content-Type", "application/json"),
                ("X-ShowWatch-Token", _SESSION_TOKEN),
            ],
            body=json.dumps({"enabled": False}).encode("utf-8"),
        )
        assert s_post == 200
        assert "access-control-allow-origin" not in h_post
        assert json.loads(b_post.decode("utf-8"))["success"] is True

        # 3. Old hardcoded Origin http://127.0.0.1:8080 MUST fail on port 9000
        if port != 8080:
            s_old, _, _ = _raw_http_request(
                port,
                "POST",
                "/api/action/stop",
                [
                    ("Host", f"127.0.0.1:{port}"),
                    ("Origin", "http://127.0.0.1:8080"),
                    ("Content-Type", "application/json"),
                    ("X-ShowWatch-Token", _SESSION_TOKEN),
                ],
                body=b"{}",
            )
            assert s_old == 403
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_create_server_and_cli_bind_strictly_to_127_0_0_1(monkeypatch):
    from typer.testing import CliRunner

    from showwatch.cli import app as cli_app

    httpd = server.create_server(0)
    try:
        assert httpd.server_address[0] == "127.0.0.1"
        assert httpd.socket.getsockname()[0] == "127.0.0.1"
    finally:
        httpd.server_close()

    with pytest.raises(ValueError):
        server.create_server(-1)
    with pytest.raises(ValueError):
        server.create_server(70000)

    captured: dict[str, object] = {}

    def fake_serve_forever(self):
        captured["bind_host"] = self.server_address[0]
        captured["sock_host"] = self.socket.getsockname()[0]
        captured["port"] = self.server_address[1]

    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", fake_serve_forever)
    runner = CliRunner()
    res = runner.invoke(cli_app, ["dashboard", "--port", "0"])
    assert res.exit_code == 0
    assert captured["bind_host"] == "127.0.0.1"
    assert captured["sock_host"] == "127.0.0.1"

    called_ports: list[int] = []
    monkeypatch.setattr(server, "run_server", lambda p=8080: called_ports.append(p))
    res9000 = runner.invoke(cli_app, ["dashboard", "--port", "9000"])
    assert res9000.exit_code == 0
    assert called_ports == [9000]


def test_post_malformed_json_and_oversized_payload_rejected(running_test_server):
    port = _server_port(running_test_server)
    base_hdrs = [
        ("Host", f"127.0.0.1:{port}"),
        ("Origin", f"http://127.0.0.1:{port}"),
        ("Content-Type", "application/json"),
        ("X-ShowWatch-Token", _SESSION_TOKEN),
    ]

    # Malformed JSON -> 400
    s_bad_json, _, _ = _raw_http_request(port, "POST", "/api/config", base_hdrs, body=b"{not-json")
    assert s_bad_json == 400

    # Non-object JSON array -> 400
    s_arr, _, _ = _raw_http_request(port, "POST", "/api/config", base_hdrs, body=b"[1, 2, 3]")
    assert s_arr == 400

    # Oversized Content-Length -> 413 without allocating payload
    s_huge, _, _ = _raw_http_request(
        port,
        "POST",
        "/api/config",
        base_hdrs + [("Content-Length", str(10 * 1024 * 1024))],
        body=b"",
    )
    assert s_huge == 413
