"""Tests for Monitor Lock sandbox, opt-in clipboard, batch_actions, crop zoom, and wait_for_screen_change."""

from __future__ import annotations

import asyncio
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
import pytest

import app.capture as capture_mod
from app.capture import ScreenCaptureService, compute_frame_diff_score
from app.config import Settings
from app.main import create_app
from app.models import MonitorInfo
from app.safety import ControlPausedError, SafetyController

REPO_ROOT = Path(__file__).resolve().parent.parent
MCP_SERVER_PATH = REPO_ROOT / "antigravity-plugin" / "server" / "mcp_server.py"


def _load_mcp_module():
    spec = importlib.util.spec_from_file_location("pcb_mcp_server_ext", MCP_SERVER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _DualMonitorCapture:
    def __init__(self) -> None:
        self._monitors = [
            MonitorInfo(id=1, name="Monitor 1 — Primary", is_primary=True, is_virtual=False, left=0, top=0, width=1920, height=1080),
            MonitorInfo(id=2, name="Monitor 2 — Virtual", is_primary=False, is_virtual=True, left=1920, top=0, width=1280, height=720),
        ]

    def list_monitors(self) -> list[MonitorInfo]:
        return self._monitors

    def get_monitor(self, monitor_id: int) -> MonitorInfo:
        for m in self._monitors:
            if m.id == monitor_id:
                return m
        raise KeyError(f"Monitor {monitor_id} not found")

    def capture_bytes(self, monitor_id: int = 1, fmt: str = "jpeg", quality: int = 80, grid: bool = False, max_width: int | None = None, region=None):
        mon = self.get_monitor(monitor_id)
        return (b"\xff\xd8\xff\xd9", "image/jpeg", mon)

    def wait_for_screen_change(self, monitor_id: int = 1, **_kwargs):
        return (True, 180, 14.5)


class _RecordingInput:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.cursor = (500, 500)

    def move(self, x: int, y: int) -> None:
        self.cursor = (x, y)
        self.calls.append(("move", (x, y)))

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1, hold_ms: int = 15, abort_check=None) -> None:
        self.cursor = (x, y)
        if abort_check:
            abort_check()
        self.calls.append(("click", (x, y, button, clicks, hold_ms)))

    def drag(self, sx: int, sy: int, ex: int, ey: int, button: str = "left", duration_ms: int = 250, abort_check=None) -> None:
        self.cursor = (ex, ey)
        self.calls.append(("drag", (sx, sy, ex, ey)))

    def scroll(self, delta_y: int = 0, delta_x: int = 0, abs_x=None, abs_y=None) -> None:
        self.calls.append(("scroll", (delta_y, delta_x, abs_x, abs_y)))

    def type_text(self, text: str, interval_ms: int = 8, press_enter: bool = False, abort_check=None) -> None:
        if abort_check:
            abort_check()
        self.calls.append(("type", (text, press_enter)))

    def hotkey(self, keys: list[str], hold_ms: int = 20, abort_check=None) -> None:
        if abort_check:
            abort_check()
        self.calls.append(("hotkey", (keys, hold_ms)))


def test_monitor_lock_blocks_other_monitors_and_unlocks_with_zero() -> None:
    safety = SafetyController(start_paused=False, enable_background_watchers=False, cursor_provider=lambda: (500, 500))
    st = safety.update_config(locked_monitor_id=2)
    assert st.locked_monitor_id == 2

    # Monitor #2 allowed
    safety.assert_allowed("mouse", "click", "ok", monitor_id=2)

    # Monitor #1 blocked!
    with pytest.raises(ControlPausedError, match="Monitor Lock active"):
        safety.assert_allowed("mouse", "click", "blocked", monitor_id=1)

    # Unlock with 0
    st2 = safety.update_config(locked_monitor_id=0)
    assert st2.locked_monitor_id is None
    safety.assert_allowed("mouse", "click", "now ok", monitor_id=1)


def test_clipboard_blocked_by_default_until_opt_in_enabled() -> None:
    safety = SafetyController(start_paused=False, enable_background_watchers=False, cursor_provider=lambda: (500, 500))
    assert safety.get_status().clipboard_enabled is False

    with pytest.raises(ControlPausedError, match="Clipboard access is disabled"):
        safety.assert_clipboard_allowed("clipboard_get")

    safety.update_config(clipboard_enabled=True)
    safety.assert_clipboard_allowed("clipboard_get")

    # Pausing Kill Switch must STILL block clipboard even when opt-in is enabled
    safety.pause("Manual stop")
    with pytest.raises(ControlPausedError):
        safety.assert_clipboard_allowed("clipboard_set")


def test_crop_region_screenshot_and_screen_change_diff(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = ScreenCaptureService()
    mon = MonitorInfo(id=1, name="Monitor 1", left=0, top=0, width=1000, height=800)
    monkeypatch.setattr(svc, "get_monitor", lambda _id: mon)

    frame_counter = {"n": 0}

    class _DynamicMSS:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def grab(self, rect):
            frame_counter["n"] += 1
            w, h = rect["width"], rect["height"]
            val = 20 if frame_counter["n"] == 1 else 210
            return SimpleNamespace(size=(w, h), bgra=bytes([val, val, val, 255]) * (w * h))

    monkeypatch.setattr(capture_mod, "_MSS_CLS", _DynamicMSS)

    # Zoom crop 300x200 starting at (200, 100) with grid enabled
    raw, ctype, _m = svc.capture_bytes(monitor_id=1, fmt="png", grid=True, region=(200, 100, 300, 200))
    assert ctype == "image/png"
    img = Image.open(io.BytesIO(raw))
    assert img.size == (300, 200)

    # Frame diff helper
    a = Image.new("RGB", (200, 100), (10, 10, 10))
    b = Image.new("RGB", (200, 100), (10, 10, 10))
    c = Image.new("RGB", (200, 100), (200, 200, 200))
    assert compute_frame_diff_score(a, b) == 0.0
    assert compute_frame_diff_score(a, c) > 100.0

    # wait_for_screen_change detects frame 1 -> frame 2 change immediately
    frame_counter["n"] = 0
    changed, elapsed_ms, diff_score = svc.wait_for_screen_change(
        monitor_id=1, timeout_s=2.0, poll_interval_ms=50, threshold=5.0
    )
    assert changed is True
    assert diff_score > 50.0
    assert elapsed_ms >= 0


def test_api_batch_actions_monitor_lock_and_clipboard_endpoints() -> None:
    token = "batch-test-token-1234567890abcdef"
    cfg = Settings(host="127.0.0.1", port=8765, session_token=token, start_paused=False)
    fake_cap = _DualMonitorCapture()
    fake_in = _RecordingInput()
    safety = SafetyController(start_paused=False, enable_background_watchers=False, cursor_provider=lambda: fake_in.cursor)
    app = create_app(
        settings=cfg,
        capture_service=fake_cap,
        input_controller=fake_in,
        safety_controller=safety,
        enable_background_watchers=False,
    )
    headers = {"X-Session-Token": token}

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # Lock agent strictly to Monitor #2
        r_lock = client.post("/api/safety/config", json={"locked_monitor_id": 2}, headers=headers)
        assert r_lock.status_code == 200
        assert r_lock.json()["locked_monitor_id"] == 2

        # Batch targeting Monitor #2 succeeds in one call
        r_ok = client.post(
            "/api/actions/batch",
            json={
                "monitor_id": 2,
                "steps": [
                    {"type": "click", "x": 100, "y": 50},
                    {"type": "wait", "wait_ms": 20},
                    {"type": "type", "text": "Hollow Knight", "press_enter": True},
                    {"type": "hotkey", "keys": ["ctrl", "s"]},
                ],
            },
            headers=headers,
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["executed"] == 4
        assert fake_in.calls[0] == ("click", (2020, 50, "left", 1, 15))
        assert fake_in.calls[1] == ("type", ("Hollow Knight", True))
        assert fake_in.calls[2] == ("hotkey", (["ctrl", "s"], 20))

        # Batch trying to click Monitor #1 is blocked by Monitor Lock (423 Locked)
        r_blocked = client.post(
            "/api/actions/batch",
            json={"monitor_id": 1, "steps": [{"type": "click", "x": 10, "y": 10}]},
            headers=headers,
        )
        assert r_blocked.status_code == 423

        # Clipboard is blocked (423) while opt-in is False
        assert client.get("/api/clipboard", headers=headers).status_code == 423
        assert client.post("/api/clipboard", json={"text": "hello"}, headers=headers).status_code == 423

        # wait-change endpoint works cleanly
        r_wait = client.post("/api/screen/wait-change", json={"monitor_id": 2, "timeout_s": 1.0}, headers=headers)
        assert r_wait.status_code == 200
        assert r_wait.json()["changed"] is True


def test_mcp_new_tools_batch_lock_and_app_only_window_mover() -> None:
    mod = _load_mcp_module()
    tools = {t.name: t.model_dump(by_alias=True) for t in mod._build_tool_definitions()}

    for expected in (
        "batch_actions",
        "wait_for_screen_change",
        "list_windows",
        "focus_window",
        "move_window_to_monitor",
        "clipboard_get",
        "clipboard_set",
        "app_move_window_to_monitor",
    ):
        assert expected in tools

    assert tools["app_move_window_to_monitor"]["_meta"]["ui"]["visibility"] == ["app"]

    fake_cap = _DualMonitorCapture()
    fake_in = _RecordingInput()
    safety = SafetyController(start_paused=False, enable_background_watchers=False, cursor_provider=lambda: fake_in.cursor)
    ctrl = mod.PCControlBridgeMCP(
        capture_service=fake_cap,
        input_controller=fake_in,
        safety_controller=safety,
        enable_background_watchers=False,
    )

    async def _run() -> None:
        await ctrl.handle_tool("app_update_safety_config", {"locked_monitor_id": 2})

        r_batch = await ctrl.handle_tool(
            "batch_actions",
            {
                "monitor_id": 2,
                "steps": [
                    {"type": "click", "x": 50, "y": 60},
                    {"type": "type", "text": "test", "press_enter": False},
                ],
            },
        )
        assert r_batch.isError is False
        assert r_batch.structuredContent["executed"] == 2

        # Monitor #1 blocked by Monitor Lock
        r_lock_block = await ctrl.handle_tool("mouse_click", {"monitor_id": 1, "x": 10, "y": 10})
        assert r_lock_block.isError is True
        assert "Monitor Lock" in r_lock_block.content[0].text

        # Clipboard blocked by default
        r_clip = await ctrl.handle_tool("clipboard_get", {})
        assert r_clip.isError is True
        assert "Clipboard access is disabled" in r_clip.content[0].text

        # wait_for_screen_change returns ImageContent + diff metadata
        r_wc = await ctrl.handle_tool("wait_for_screen_change", {"monitor_id": 2, "timeout_s": 1.0})
        assert r_wc.isError is False
        assert r_wc.content[0].type == "image"
        assert r_wc.structuredContent["changed"] is True

    asyncio.run(_run())
