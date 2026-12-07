"""API integration tests using mocked capture and Win32 input (never moves real mouse/keyboard)."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.main import create_app
from app.models import MonitorInfo
from app.safety import SafetyController


class FakeCaptureService:
    def __init__(self) -> None:
        self._monitors = [
            MonitorInfo(
                id=1,
                name="Monitor 1 — Primary",
                device_name=r"\\.\DISPLAY1",
                is_primary=True,
                left=0,
                top=0,
                width=2560,
                height=1440,
                dpi=120,
                scale_percent=125,
            ),
            MonitorInfo(
                id=2,
                name="Monitor 2 — Virtual Display Driver",
                device_name=r"\\.\DISPLAY2",
                adapter_name="Virtual Display Driver",
                is_primary=False,
                is_virtual=True,
                left=2560,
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
        return (b"\xff\xd8\xff\xd9", "image/jpeg" if fmt != "png" else "image/png", mon)


class FakeInputController:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.cursor: tuple[int, int] = (500, 500)

    def move(self, abs_x: int, abs_y: int) -> None:
        self.cursor = (abs_x, abs_y)
        self.calls.append(("move", (abs_x, abs_y), {}))

    def click(self, abs_x: int, abs_y: int, button: str = "left", clicks: int = 1, hold_ms: int = 15, abort_check=None) -> None:
        self.cursor = (abs_x, abs_y)
        self.calls.append(("click", (abs_x, abs_y), {"button": button, "clicks": clicks, "hold_ms": hold_ms}))

    def drag(self, start_x: int, start_y: int, end_x: int, end_y: int, button: str = "left", duration_ms: int = 250, abort_check=None) -> None:
        self.cursor = (start_x, start_y)
        if abort_check:
            abort_check(start_x, start_y)
        self.cursor = (end_x, end_y)
        self.calls.append(("drag", (start_x, start_y, end_x, end_y), {"button": button, "duration_ms": duration_ms}))

    def scroll(self, delta_y: int = 0, delta_x: int = 0, abs_x: int | None = None, abs_y: int | None = None) -> None:
        if abs_x is not None and abs_y is not None:
            self.cursor = (abs_x, abs_y)
        self.calls.append(("scroll", (delta_y, delta_x, abs_x, abs_y), {}))

    def type_text(self, text: str, interval_ms: int = 8, press_enter: bool = False, abort_check=None) -> None:
        if abort_check:
            abort_check()
        self.calls.append(("type_text", (text,), {"interval_ms": interval_ms, "press_enter": press_enter}))

    def hotkey(self, keys: list[str], hold_ms: int = 20, abort_check=None) -> None:
        self.calls.append(("hotkey", (keys,), {"hold_ms": hold_ms}))


@pytest.fixture()
def test_env():
    token = "test-random-session-token-1234567890"
    cfg = Settings(host="127.0.0.1", port=8765, session_token=token, start_paused=True)
    fake_cap = FakeCaptureService()
    fake_in = FakeInputController()
    safety = SafetyController(
        start_paused=True,
        enable_background_watchers=False,
        cursor_provider=lambda: fake_in.cursor,
    )
    app = create_app(
        settings=cfg,
        capture_service=fake_cap,
        input_controller=fake_in,
        safety_controller=safety,
        enable_background_watchers=False,
    )
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield client, token, fake_in


def test_auth_required_on_api_endpoints(test_env) -> None:
    client, token, _ = test_env
    assert client.get("/api/monitors").status_code == 401
    assert client.post("/api/mouse/move", json={"monitor_id": 1, "x": 10, "y": 10}).status_code == 401

    # Header auth succeeds
    resp = client.get("/api/monitors", headers={"X-Session-Token": token})
    assert resp.status_code == 200
    assert len(resp.json()["monitors"]) == 2
    assert resp.json()["monitors"][1]["is_virtual"] is True

    # Optional VDD status endpoint requires auth and reports virtual monitor
    assert client.get("/api/vdd").status_code == 401
    vdd_resp = client.get("/api/vdd", headers={"X-Session-Token": token})
    assert vdd_resp.status_code == 200
    assert 2 in vdd_resp.json()["active_virtual_monitor_ids"]


def test_cookie_auth_via_launch_url(test_env) -> None:
    client, token, _ = test_env
    resp = client.get(f"/?token={token}")
    assert resp.status_code == 200
    assert len(resp.history) == 1 and resp.history[0].status_code == 303
    assert "pcb_session" in client.cookies

    # Subsequent calls authenticated via cookie automatically
    assert client.get("/api/auth/check").json()["authenticated"] is True
    assert client.get("/api/monitors").status_code == 200


def test_kill_switch_blocks_until_resumed_then_executes(test_env) -> None:
    client, token, fake_in = test_env
    headers = {"X-Session-Token": token}

    # Starts in Safe Mode (PAUSED) -> 423 Locked
    r_blocked = client.post("/api/mouse/click", json={"monitor_id": 2, "x": 100, "y": 200}, headers=headers)
    assert r_blocked.status_code == 423
    assert len(fake_in.calls) == 0

    # Resume control
    r_resume = client.post("/api/safety/resume", headers=headers)
    assert r_resume.status_code == 200
    assert r_resume.json()["paused"] is False

    # Click on Monitor 2 (offset left=2560) -> virtual desktop X = 2560 + 100 = 2660
    r_click = client.post(
        "/api/mouse/click",
        json={"monitor_id": 2, "x": 100, "y": 200, "button": "right", "clicks": 1},
        headers=headers,
    )
    assert r_click.status_code == 200
    assert fake_in.calls[-1] == ("click", (2660, 200), {"button": "right", "clicks": 1, "hold_ms": 15})

    # Out-of-bounds on Monitor 2 (1920x1080) -> 422
    r_oob = client.post("/api/mouse/move", json={"monitor_id": 2, "x": 1920, "y": 100}, headers=headers)
    assert r_oob.status_code == 422

    # Drag, scroll, Unicode typing, hotkey
    assert client.post(
        "/api/mouse/drag",
        json={"monitor_id": 2, "start_x": 10, "start_y": 20, "end_x": 300, "end_y": 400},
        headers=headers,
    ).status_code == 200
    assert client.post(
        "/api/mouse/scroll",
        json={"monitor_id": 2, "x": 50, "y": 50, "delta_y": -3},
        headers=headers,
    ).status_code == 200
    assert client.post(
        "/api/keyboard/type",
        json={"text": "Bonjour café € @ {}", "press_enter": True},
        headers=headers,
    ).status_code == 200
    assert fake_in.calls[-1] == ("type_text", ("Bonjour café € @ {}",), {"interval_ms": 8, "press_enter": True})

    assert client.post(
        "/api/keyboard/hotkey",
        json={"keys": ["ctrl", "z"], "hold_ms": 250},
        headers=headers,
    ).status_code == 200
    assert fake_in.calls[-1] == ("hotkey", (["ctrl", "z"],), {"hold_ms": 250})

    # Screenshot endpoint returns headers with native monitor resolution
    r_shot = client.get("/api/screenshot?monitor_id=2&format=jpeg", headers=headers)
    assert r_shot.status_code == 200
    assert r_shot.headers["X-Monitor-Width"] == "1920"
    assert r_shot.headers["X-Monitor-Height"] == "1080"

    # Re-engage Kill Switch -> immediately locked again
    assert client.post("/api/safety/pause", headers=headers).json()["paused"] is True
    assert client.post("/api/keyboard/hotkey", json={"keys": ["enter"]}, headers=headers).status_code == 423
