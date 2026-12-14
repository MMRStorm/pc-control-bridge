"""Tests for 3D Gaming features: relative mouse_look, hardware ScanCodes, hold_keys combos, Motion Strip, 30 FPS watch_and_trigger, and Game Profiles."""

from __future__ import annotations

import asyncio
from importlib import import_module
import io
from pathlib import Path
import sys

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest

from app.capture import ScreenCaptureService, compute_color_match_percent
from app.config import Settings
from app.game_profiles import GameProfileStore
from app.input_win32 import (
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    InputAbortedError,
    KEYEVENTF_KEYUP,
    KEYEVENTF_SCANCODE,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_MOVE,
    Win32InputController,
)
from app.macros import MacroStore
from app.main import create_app
from app.models import GameProfile, MonitorInfo, WindowInfo
from app.overlay import VisualOverlay
from app.rules_store import RulesStore
from app.safety import SafetyController


class _FakeUser32:
    def MapVirtualKeyW(self, vk: int, map_type: int) -> int:
        return (vk & 0x3F) + 1


class _RecordingWin32Input(Win32InputController):
    def __init__(self) -> None:
        self._user32 = _FakeUser32()
        self.sent: list = []

    def _get_virtual_bounds(self):
        return (0, 0, 1920, 1080)

    def _send_inputs(self, events: list) -> None:
        self.sent.extend(events)


class _ReflexCapture(ScreenCaptureService):
    """Transitions a watched region from dark blue to bright green on the 3rd capture."""

    def __init__(self) -> None:
        self.dpi_mode = "test"
        self.calls = 0
        self.mon = MonitorInfo(id=1, name="Virtual", is_primary=False, is_virtual=True, left=0, top=0, width=800, height=600)

    def list_monitors(self) -> list[MonitorInfo]:
        return [self.mon]

    def get_monitor(self, monitor_id: int) -> MonitorInfo:
        if monitor_id != 1:
            raise KeyError(f"Monitor {monitor_id} not found")
        return self.mon

    def capture_pil(self, monitor_id: int = 1, *, region=None):
        self.calls += 1
        rx, ry, rw, rh = region if region else (0, 0, self.mon.width, self.mon.height)
        color = (20, 220, 60) if self.calls >= 3 else (20, 30, 80)
        img = Image.new("RGB", (rw, rh), color)
        return img, self.mon, (rx, ry, rw, rh)


def test_mouse_look_sends_exact_relative_deltas_without_absolute_flag() -> None:
    inp = _RecordingWin32Input()
    inp.mouse_look(365, -125, steps=10, duration_ms=10)

    mouse_events = [ev for ev in inp.sent if ev.type == INPUT_MOUSE]
    assert len(mouse_events) == 10
    assert sum(ev.mi.dx for ev in mouse_events) == 365
    assert sum(ev.mi.dy for ev in mouse_events) == -125
    for ev in mouse_events:
        assert ev.mi.dwFlags == MOUSEEVENTF_MOVE
        assert (ev.mi.dwFlags & MOUSEEVENTF_ABSOLUTE) == 0


def test_scancode_mode_and_hold_keys_always_releases_on_abort() -> None:
    inp = _RecordingWin32Input()
    ev_down = inp._make_vk_event(0x5A, key_up=False, use_scancode=True)
    assert ev_down.ki.wVk == 0
    assert ev_down.ki.wScan > 0
    assert (ev_down.ki.dwFlags & KEYEVENTF_SCANCODE) != 0

    with pytest.raises(InputAbortedError):
        with inp.hold_keys(["shift", "z"], use_scancode=True):
            raise InputAbortedError("Kill switch!")

    kb_events = [ev for ev in inp.sent if ev.type == INPUT_KEYBOARD]
    assert len(kb_events) == 4
    # Pressed shift then z -> released z then shift
    assert (kb_events[0].ki.dwFlags & KEYEVENTF_KEYUP) == 0
    assert (kb_events[1].ki.dwFlags & KEYEVENTF_KEYUP) == 0
    assert (kb_events[2].ki.dwFlags & KEYEVENTF_KEYUP) != 0
    assert (kb_events[3].ki.dwFlags & KEYEVENTF_KEYUP) != 0
    assert kb_events[2].ki.wScan == kb_events[1].ki.wScan
    assert kb_events[3].ki.wScan == kb_events[0].ki.wScan


def test_motion_strip_and_color_reflex_watcher() -> None:
    cap = _ReflexCapture()
    raw, mime, mon, timestamps = cap.capture_motion_strip_bytes(1, frames=3, interval_ms=50, max_width=900)
    assert mime == "image/jpeg"
    assert mon.id == 1
    assert len(timestamps) == 3
    img = Image.open(io.BytesIO(raw))
    assert img.width >= 880  # 3 side-by-side tiles + separators

    green_img = Image.new("RGB", (60, 60), (25, 225, 65))
    assert compute_color_match_percent(green_img, (20, 220, 60), tolerance=20) == 100.0

    cap2 = _ReflexCapture()
    triggered, elapsed_ms, metric = cap2.watch_region_condition(
        1,
        (100, 100, 80, 80),
        condition="color_match",
        target_rgb=(20, 220, 60),
        threshold=50.0,
        timeout_s=2.0,
        poll_ms=20,
    )
    assert triggered is True
    assert metric >= 50.0
    assert elapsed_ms < 1500


def test_game_profile_store_detects_minecraft_and_persists_custom(tmp_path: Path) -> None:
    store = GameProfileStore(path=tmp_path / "profiles.json")
    wins = [WindowInfo(hwnd=123, title="Minecraft 26.3 - Singleplayer", process_name="javaw.exe", monitor_id=3)]
    detected = store.detect_profile(wins, monitor_id=3)
    assert detected is not None
    assert detected.name == "minecraft-java-azerty"
    assert detected.keybinds["forward"] == "z"

    saved = store.save_profile(
        GameProfile(
            name="hollow-knight",
            process_names=["hollow_knight.exe"],
            title_keywords=["hollow knight"],
            use_scancode=True,
            keybinds={"jump": "z", "attack": "x"},
        )
    )
    assert saved.builtin is False

    reloaded = GameProfileStore(path=tmp_path / "profiles.json")
    hk = reloaded.detect_profile([WindowInfo(hwnd=456, title="Hollow Knight", process_name="hollow_knight.exe", monitor_id=3)], monitor_id=3)
    assert hk is not None and hk.name == "hollow-knight" and hk.use_scancode is True
    assert reloaded.delete_profile("hollow-knight") is True


def test_mcp_and_api_gaming_tools_under_32_tool_cap(tmp_path: Path, monkeypatch) -> None:
    plugin_dir = Path(__file__).resolve().parent.parent / "antigravity-plugin"
    if str(plugin_dir) not in sys.path:
        sys.path.insert(0, str(plugin_dir))
    mcp_mod = import_module("server.mcp_server")

    tools = {t.name: t.model_dump(by_alias=True) for t in mcp_mod._build_tool_definitions()}
    assert len(tools) <= 32
    for expected in ("mouse_look", "watch_and_trigger", "game_profile"):
        assert expected in tools

    cap = _ReflexCapture()
    inp = _RecordingWin32Input()
    safety = SafetyController(start_paused=False, enable_background_watchers=False, cursor_provider=lambda: (400, 300))
    profiles = GameProfileStore(path=tmp_path / "gp.json")
    ctrl = mcp_mod.PCControlBridgeMCP(
        capture_service=cap,
        input_controller=inp,
        safety_controller=safety,
        macro_store=MacroStore(path=tmp_path / "m.json"),
        rules_store=RulesStore(path=tmp_path / "r.json"),
        game_profile_store=profiles,
        overlay_controller=VisualOverlay(allow_win32_window=False),
        enable_background_watchers=False,
    )
    monkeypatch.setattr(mcp_mod, "get_foreground_window_info", lambda mons: None)
    monkeypatch.setattr(mcp_mod, "get_visible_windows_on_monitor", lambda mons, mid: [])
    monkeypatch.setattr(
        mcp_mod,
        "list_windows",
        lambda mons: [WindowInfo(hwnd=55, title="Minecraft 26.3", process_name="javaw.exe", monitor_id=1)],
    )

    async def _run() -> None:
        r_prof = await ctrl.handle_tool("game_profile", {"action": "detect", "monitor_id": 1})
        assert not r_prof.isError
        assert r_prof.structuredContent["detected"]["name"] == "minecraft-java-azerty"

        r_look = await ctrl.handle_tool(
            "mouse_look",
            {"dx": 180, "dy": -40, "steps": 6, "duration_ms": 20, "hold_keys": ["z"], "monitor_id": 1, "return_screenshot": True, "settle_ms": 40},
        )
        assert not r_look.isError
        assert any(getattr(c, "type", "") == "image" for c in r_look.content)

        r_strip = await ctrl.handle_tool("take_screenshot", {"monitor_id": 1, "frames": 3, "frame_interval_ms": 50})
        assert not r_strip.isError
        assert r_strip.structuredContent["motion_strip"] is True

        cap.calls = 0
        r_watch = await ctrl.handle_tool(
            "watch_and_trigger",
            {
                "monitor_id": 1,
                "region": {"x": 50, "y": 50, "width": 80, "height": 80},
                "condition": "color_match",
                "target_rgb": [20, 220, 60],
                "threshold": 50.0,
                "timeout_s": 2.0,
                "poll_ms": 20,
                "actions": [{"type": "click", "x": 400, "y": 300, "button": "right"}],
            },
        )
        assert not r_watch.isError
        assert r_watch.structuredContent["triggered"] is True
        assert r_watch.structuredContent["executed"] == 1

    asyncio.run(_run())

    # Quick REST API smoke check
    app = create_app(
        settings=Settings(session_token="game-tok", start_paused=False),
        capture_service=cap,
        input_controller=inp,
        safety_controller=safety,
        macro_store=MacroStore(path=tmp_path / "m2.json"),
        rules_store=RulesStore(path=tmp_path / "r2.json"),
        game_profile_store=profiles,
        overlay_controller=VisualOverlay(allow_win32_window=False),
        enable_background_watchers=False,
    )
    monkeypatch.setattr("app.main.get_foreground_window_info", lambda mons: None)
    monkeypatch.setattr("app.main.get_visible_windows_on_monitor", lambda mons, mid: [])
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"X-Session-Token": "game-tok"}
    assert client.post("/api/mouse/look", json={"dx": 90, "dy": 0, "steps": 4, "duration_ms": 20}, headers=headers).status_code == 200
    assert client.get("/api/game-profiles", headers=headers).status_code == 200
