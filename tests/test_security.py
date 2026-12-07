"""Security regression tests for PC Control Bridge.

Covers DNS rebinding protection, CSRF/Origin checks, 303 token exchange redirect,
query-token rejection on mutating endpoints, login brute-force rate limiting,
authenticated Swagger/OpenAPI, strict CSP, concurrency DoS caps, log redaction,
and zero unsafe DOM sinks in app.js.
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.main import create_app
from app.models import MonitorInfo
from app.safety import SafetyController
from app.security import (
    STRICT_UI_CSP,
    SWAGGER_DOCS_CSP,
    TokenRedactionFilter,
    is_valid_localhost_host,
    is_valid_mutating_origin,
    redact_token_text,
)


class _DummyCapture:
    def __init__(self) -> None:
        self._mon = MonitorInfo(id=1, name="Monitor 1", left=0, top=0, width=1920, height=1080)

    def list_monitors(self) -> list[MonitorInfo]:
        return [self._mon]

    def get_monitor(self, monitor_id: int) -> MonitorInfo:
        if monitor_id == 1:
            return self._mon
        raise KeyError("not found")

    async def mjpeg_stream(self, **_kwargs):
        yield b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: 4\r\n\r\n\xff\xd8\xff\xd9\r\n"


class _DummyInput:
    def move(self, *_args, **_kwargs) -> None:
        pass


@pytest.fixture()
def sec_client():
    token = "super-secret-session-token-9876543210"
    cfg = Settings(host="127.0.0.1", port=8765, session_token=token, start_paused=True)
    safety = SafetyController(start_paused=True, enable_background_watchers=False, cursor_provider=lambda: (500, 500))
    app = create_app(
        settings=cfg,
        capture_service=_DummyCapture(),
        input_controller=_DummyInput(),
        safety_controller=safety,
        enable_background_watchers=False,
        max_mjpeg_streams=1,
        max_sse_clients=1,
    )
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield client, token, app


def test_host_header_validation_blocks_dns_rebinding(sec_client) -> None:
    client, token, _ = sec_client

    assert is_valid_localhost_host("127.0.0.1:8765") is True
    assert is_valid_localhost_host("localhost:8765") is True
    assert is_valid_localhost_host("evil.attacker.example:8765") is False
    assert is_valid_localhost_host("127.0.0.1.evil.com:8765") is False
    assert is_valid_localhost_host("") is False

    bad = client.get("/api/auth/check", headers={"Host": "evil.attacker.example:8765"})
    assert bad.status_code == 403
    assert "DNS rebinding" in bad.json()["detail"]

    ok = client.get("/api/monitors", headers={"Host": "localhost:8765", "X-Session-Token": token})
    assert ok.status_code == 200


def test_cross_origin_mutating_requests_blocked_anti_csrf(sec_client) -> None:
    client, token, _ = sec_client

    assert is_valid_mutating_origin("http://127.0.0.1:8765", "same-origin") is True
    assert is_valid_mutating_origin("https://evil.example", "cross-site") is False
    assert is_valid_mutating_origin("null", None) is False

    r_origin = client.post(
        "/api/safety/resume",
        headers={"X-Session-Token": token, "Origin": "https://evil.example"},
    )
    assert r_origin.status_code == 403

    r_sfs = client.post(
        "/api/safety/resume",
        headers={"X-Session-Token": token, "Sec-Fetch-Site": "cross-site"},
    )
    assert r_sfs.status_code == 403

    r_same = client.post(
        "/api/safety/resume",
        headers={"X-Session-Token": token, "Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "same-origin"},
    )
    assert r_same.status_code == 200


def test_launch_url_redirects_303_and_strips_token_from_url(sec_client) -> None:
    client, token, _ = sec_client

    resp = client.get(f"/?token={token}", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    set_cookie = resp.headers.get("set-cookie", "").lower()
    assert "pcb_session=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=strict" in set_cookie


def test_query_token_rejected_on_mutating_post_and_delete(sec_client) -> None:
    client, token, _ = sec_client

    assert client.post(f"/api/safety/resume?token={token}").status_code == 401
    assert client.delete(f"/api/logs?token={token}").status_code == 401


def test_docs_and_openapi_require_authentication_and_have_csp(sec_client) -> None:
    client, token, _ = sec_client

    assert client.get("/docs").status_code == 401
    assert client.get("/openapi.json").status_code == 401

    r_docs = client.get("/docs", headers={"X-Session-Token": token})
    assert r_docs.status_code == 200
    assert r_docs.headers["Content-Security-Policy"] == SWAGGER_DOCS_CSP
    assert r_docs.headers["Cache-Control"] == "no-store"

    r_openapi = client.get("/openapi.json", headers={"X-Session-Token": token})
    assert r_openapi.status_code == 200
    assert "/api/monitors" in r_openapi.json()["paths"]

    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert r_ui.headers["Content-Security-Policy"] == STRICT_UI_CSP


def test_login_rate_limiting_and_audit_log_without_leaking_guess(sec_client) -> None:
    client, token, _ = sec_client
    secret_guess = "attacker-guessed-secret-xyz"

    for _ in range(8):
        r = client.post("/api/auth/login", json={"token": secret_guess})
        assert r.status_code == 401

    # 9th attempt must be rate-limited (429 + Retry-After)
    r_limited = client.post("/api/auth/login", json={"token": token})
    assert r_limited.status_code == 429
    assert int(r_limited.headers["Retry-After"]) >= 1

    # Audit log must record auth_failed without leaking the guessed secret
    logs = client.get("/api/logs", headers={"X-Session-Token": token}).json()
    auth_logs = [entry for entry in logs if entry["action"] == "auth_failed"]
    assert len(auth_logs) == 8
    assert all(secret_guess not in entry["details"] for entry in auth_logs)


def test_concurrency_guards_prevent_unbounded_streams_and_sse(sec_client) -> None:
    client, token, app = sec_client
    headers = {"X-Session-Token": token}

    # Acquire the single stream slot manually -> /api/stream must return 429
    assert app.state.stream_guard.acquire() is True
    try:
        r_stream = client.get("/api/stream?monitor_id=1", headers=headers)
        assert r_stream.status_code == 429
    finally:
        app.state.stream_guard.release()

    # Acquire the single SSE slot manually -> /api/events must return 429
    assert app.state.sse_guard.acquire() is True
    try:
        r_sse = client.get("/api/events", headers=headers)
        assert r_sse.status_code == 429
    finally:
        app.state.sse_guard.release()


def test_log_redaction_filter_masks_query_tokens() -> None:
    assert redact_token_text('GET /?token=abc123_XYZ HTTP/1.1') == 'GET /?token=*** HTTP/1.1'
    assert redact_token_text('GET /api/monitors?monitor_id=1&token=secret99 HTTP/1.1') == 'GET /api/monitors?monitor_id=1&token=*** HTTP/1.1'

    flt = TokenRedactionFilter()
    rec = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:1234", "GET", "/?token=topsecret123", "1.1", 303),
        exc_info=None,
    )
    assert flt.filter(rec) is True
    formatted = rec.getMessage()
    assert "topsecret123" not in formatted
    assert "/?token=***" in formatted


def test_frontend_js_has_no_unsafe_dom_sinks() -> None:
    app_js = (Path(__file__).resolve().parent.parent / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in app_js
    assert "outerHTML" not in app_js
    assert "document.write" not in app_js
    assert "eval(" not in app_js
    assert "new Function" not in app_js
