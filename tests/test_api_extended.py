"""Extended API integration tests: auth methods, security headers, error codes, logs, and SSE."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.input_win32 import InputAbortedError
from app.main import create_app
from app.models import MonitorInfo
from app.safety import SafetyController


class _ControllableCapture:
    def __init__(self, fail_screenshot: bool = False) -> None:
        self.fail_screenshot = fail_screenshot
        self._monitors = [
            MonitorInfo(
                id=1,
                name="Monitor 1 — Primary",
                is_primary=True,
                is_virtual=False,
                left=0,
                top=0,
                width=1920,
                height=1080,
                dpi=96,
                scale_percent=100,
            ),
        ]

    def list_monitors(self) -> list[MonitorInfo]:
        return self._monitors

    def get_monitor(self, monitor_id: int) -> MonitorInfo:
        for m in self._monitors:
            if m.id == monitor_id:
                return m
        raise KeyError(f"Monitor {monitor_id} not found")

    def capture_bytes(self, monitor_id: int = 1, fmt: str = "jpeg", quality: int = 80, grid: bool = False, max_width: int | None = None):
        mon = self.get_monitor(monitor_id)
        if self.fail_screenshot:
            raise RuntimeError("BitBlt blocked by Windows lock screen")
        return (b"\xff\xd8\xff\xd9", "image/jpeg", mon)


class _ControllableInput:
    def __init__(self) -> None:
        self.abort_drag = False
        self.cursor = (500, 500)

    def move(self, abs_x: int, abs_y: int) -> None:
        self.cursor = (abs_x, abs_y)

    def click(self, abs_x: int, abs_y: int, button: str = "left", clicks: int = 1, hold_ms: int = 15, abort_check=None) -> None:
        self.cursor = (abs_x, abs_y)
        self.last_click_hold_ms = hold_ms

    def drag(self, start_x: int, start_y: int, end_x: int, end_y: int, button: str = "left", duration_ms: int = 250, abort_check=None) -> None:
        if self.abort_drag:
            raise InputAbortedError("Aborted mid-drag")
        self.cursor = (end_x, end_y)

    def scroll(self, delta_y: int = 0, delta_x: int = 0, abs_x: int | None = None, abs_y: int | None = None) -> None:
        pass

    def type_text(self, text: str, interval_ms: int = 8, press_enter: bool = False, abort_check=None) -> None:
        pass

    def hotkey(self, keys: list[str], hold_ms: int = 20, abort_check=None) -> None:
        from app.input_win32 import resolve_vk
        for k in keys:
            resolve_vk(k)
        self.last_hotkey_hold_ms = hold_ms


@pytest.fixture()
def env():
    token = "extended-test-token-abcdef1234567890"
    cfg = Settings(host="127.0.0.1", port=8765, session_token=token, start_paused=True)
    cap = _ControllableCapture()
    inp = _ControllableInput()
    safety = SafetyController(
        start_paused=True,
        enable_background_watchers=False,
        cursor_provider=lambda: inp.cursor,
    )
    app = create_app(
        settings=cfg,
        capture_service=cap,
        input_controller=inp,
        safety_controller=safety,
        enable_background_watchers=False,
    )
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield client, token, cap, inp, safety


def test_login_endpoint_and_security_headers(env) -> None:
    client, token, *_ = env

    # Invalid login -> 401
    bad = client.post("/api/auth/login", json={"token": "wrong-token"})
    assert bad.status_code == 401
    assert bad.headers["X-Content-Type-Options"] == "nosniff"
    assert bad.headers["X-Frame-Options"] == "DENY"
    assert bad.headers["Referrer-Policy"] == "no-referrer"
    assert bad.headers["Cache-Control"] == "no-store"

    # Valid login -> 200 + HttpOnly SameSite=Strict cookie
    ok = client.post("/api/auth/login", json={"token": token})
    assert ok.status_code == 200
    set_cookie = ok.headers.get("set-cookie", "").lower()
    assert "pcb_session=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=strict" in set_cookie


def test_bearer_and_query_token_authentication(env) -> None:
    client, token, *_ = env

    r_bearer = client.get("/api/status", headers={"Authorization": f"Bearer {token}"})
    assert r_bearer.status_code == 200
    assert r_bearer.json()["authenticated"] is True

    r_query = client.get(f"/api/monitors?token={token}")
    assert r_query.status_code == 200


def test_error_status_codes_404_422_423_503(env) -> None:
    client, token, cap, inp, _ = env
    headers = {"X-Session-Token": token}

    # Missing monitor -> 404
    assert client.get("/api/screenshot?monitor_id=99", headers=headers).status_code == 404
    assert client.get("/api/stream?monitor_id=99", headers=headers).status_code == 404

    # Capture unavailable -> 503 Service Unavailable (never raw 500)
    cap.fail_screenshot = True
    r_503 = client.get("/api/screenshot?monitor_id=1", headers=headers)
    assert r_503.status_code == 503
    assert "BitBlt" in r_503.json()["detail"]
    cap.fail_screenshot = False

    # Resume to test input validation & mid-action abort
    assert client.post("/api/safety/resume", headers=headers).status_code == 200

    # Scroll with both deltas 0 -> 422
    r_scroll = client.post("/api/mouse/scroll", json={"monitor_id": 1, "delta_y": 0, "delta_x": 0}, headers=headers)
    assert r_scroll.status_code == 422

    # Invalid hotkey name -> 422 + error logged
    r_hk = client.post("/api/keyboard/hotkey", json={"keys": ["ctrl", "totally_fake_key"]}, headers=headers)
    assert r_hk.status_code == 422
    logs = client.get("/api/logs", headers=headers).json()
    assert any(entry["status"] == "error" and entry["action"] == "hotkey" for entry in logs)

    # Mid-drag abort -> 423 Locked
    inp.abort_drag = True
    r_drag = client.post(
        "/api/mouse/drag",
        json={"monitor_id": 1, "start_x": 10, "start_y": 10, "end_x": 200, "end_y": 200},
        headers=headers,
    )
    assert r_drag.status_code == 423

    # Custom hold_ms accepted & out-of-range hold_ms rejected with 422
    r_hold_click = client.post(
        "/api/mouse/click",
        json={"monitor_id": 1, "x": 50, "y": 50, "hold_ms": 400},
        headers=headers,
    )
    assert r_hold_click.status_code == 200
    assert inp.last_click_hold_ms == 400
    assert "hold=400ms" in r_hold_click.json()["details"]

    assert client.post(
        "/api/mouse/click",
        json={"monitor_id": 1, "x": 50, "y": 50, "hold_ms": 15000},
        headers=headers,
    ).status_code == 422
    assert client.post(
        "/api/keyboard/hotkey",
        json={"keys": ["w"], "hold_ms": 15000},
        headers=headers,
    ).status_code == 422


def test_safety_config_and_logs_clear(env) -> None:
    client, token, *_ = env
    headers = {"X-Session-Token": token}

    r_cfg = client.post(
        "/api/safety/config",
        json={"failsafe_enabled": False, "corner_failsafe_enabled": False},
        headers=headers,
    )
    assert r_cfg.status_code == 200
    body = r_cfg.json()
    assert body["failsafe_enabled"] is False
    assert body["corner_failsafe_enabled"] is False

    assert len(client.get("/api/logs", headers=headers).json()) >= 1
    assert client.delete("/api/logs", headers=headers).status_code == 200
    assert client.get("/api/logs", headers=headers).json() == []


def test_sse_events_endpoint_delivers_initial_snapshot(env) -> None:
    client, token, *_ = env
    headers = {"X-Session-Token": token}

    with client.stream("GET", "/api/events", headers=headers) as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers["content-type"]

        first_data_line = None
        for line in resp.iter_lines():
            if line.startswith("data: "):
                first_data_line = line[6:]
                break

        assert first_data_line is not None
        payload: dict[str, Any] = json.loads(first_data_line)
        assert payload["type"] == "init"
        assert payload["data"]["safety"]["paused"] is True
        assert isinstance(payload["data"]["logs"], list)
