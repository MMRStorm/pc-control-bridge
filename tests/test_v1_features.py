"""Tests for v1.0.0 features: UIA/OCR, Privacy Shield, App Launcher validation, Macros, Visual Overlay, and Audit Export."""

from __future__ import annotations

import asyncio
import io
import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest

from app.config import Settings
from app.macros import MacroStore
from app.main import create_app
from app.models import BatchStep, MacroSaveRequest, MonitorInfo, OcrMatch, UiElementInfo, UiTreeResponse, WindowInfo
from app.overlay import VisualOverlay
from app.safety import ControlPausedError, DEFAULT_BLOCKED_APPS, SafetyController
from app.uia_ocr import match_ocr_lines, ocr_image_bytes
from app.windows_win32 import validate_launch_target


class FakeCapture:
    def __init__(self) -> None:
        self.monitors = [
            MonitorInfo(id=1, name="Monitor 1", is_primary=True, is_virtual=False, left=0, top=0, width=1920, height=1080),
            MonitorInfo(id=2, name="Virtual Display", is_primary=False, is_virtual=True, left=1920, top=0, width=1280, height=720),
        ]

    def list_monitors(self) -> list[MonitorInfo]:
        return list(self.monitors)

    def get_monitor(self, monitor_id: int) -> MonitorInfo:
        for m in self.monitors:
            if m.id == monitor_id:
                return m
        raise KeyError(f"Monitor {monitor_id} not found")

    def capture_bytes(self, monitor_id: int = 1, fmt: str = "jpeg", quality: int = 80, grid: bool = False, max_width=None, region=None):
        mon = self.get_monitor(monitor_id)
        img = Image.new("RGB", (400, 120), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.text((24, 40), "PLAY HOLLOW KNIGHT", fill=(0, 0, 0))
        buf = io.BytesIO()
        img.save(buf, format="PNG" if fmt == "png" else "JPEG")
        return buf.getvalue(), ("image/png" if fmt == "png" else "image/jpeg"), mon


class FakeInput:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def move(self, abs_x: int, abs_y: int) -> None:
        self.events.append(("move", abs_x, abs_y))

    def click(self, abs_x: int, abs_y: int, button: str = "left", clicks: int = 1, hold_ms: int = 15, abort_check=None) -> None:
        if abort_check:
            abort_check()
        self.events.append(("click", abs_x, abs_y, button, clicks, hold_ms))

    def drag(self, sx, sy, ex, ey, button="left", duration_ms=250, abort_check=None) -> None:
        self.events.append(("drag", sx, sy, ex, ey))

    def scroll(self, delta_y=0, delta_x=0, abs_x=None, abs_y=None) -> None:
        self.events.append(("scroll", delta_y, delta_x))

    def type_text(self, text: str, interval_ms: int = 8, press_enter: bool = False, abort_check=None) -> None:
        self.events.append(("type", text, press_enter))

    def hotkey(self, keys: list[str], hold_ms: int = 20, abort_check=None) -> None:
        self.events.append(("hotkey", list(keys), hold_ms))


def _make_client(tmp_path: Path):
    settings = Settings(session_token="test-v1-token", start_paused=False)
    capture = FakeCapture()
    win_input = FakeInput()
    safety = SafetyController(
        start_paused=False,
        enable_background_watchers=False,
        cursor_provider=lambda: (500, 500),
    )
    macros = MacroStore(path=tmp_path / "macros.json")
    overlay = VisualOverlay(allow_win32_window=False)
    app = create_app(
        settings=settings,
        capture_service=capture,
        input_controller=win_input,
        safety_controller=safety,
        macro_store=macros,
        overlay_controller=overlay,
        enable_background_watchers=False,
    )
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"X-Session-Token": "test-v1-token"}
    return client, headers, capture, win_input, safety, macros, overlay


# ── OCR Matching & Native WinRT OCR ──────────────────────────────────────────

def test_match_ocr_lines_single_and_multiword_with_crop_offset():
    lines = [
        {
            "text": "Play Hollow Knight Now",
            "words": [
                {"text": "Play", "x": 10, "y": 20, "w": 30, "h": 12},
                {"text": "Hollow", "x": 46, "y": 20, "w": 44, "h": 12},
                {"text": "Knight", "x": 96, "y": 20, "w": 42, "h": 12},
                {"text": "Now", "x": 144, "y": 20, "w": 26, "h": 12},
            ],
        }
    ]
    phrase_hits = match_ocr_lines(lines, query="hollow knight", offset_x=100, offset_y=50)
    assert len(phrase_hits) == 1
    assert phrase_hits[0].text == "Hollow Knight"
    assert phrase_hits[0].x == 146
    assert phrase_hits[0].y == 70
    assert phrase_hits[0].width == (96 + 42) - 46
    assert phrase_hits[0].center_x == 146 + ((96 + 42) - 46) // 2

    word_hits = match_ocr_lines(lines, query="play")
    assert len(word_hits) == 1
    assert word_hits[0].center_x == 25


@pytest.mark.skipif(sys.platform != "win32", reason="WinRT OCR is Windows-only")
def test_native_windows_ocr_recognizes_generated_png():
    img = Image.new("RGB", (420, 120), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((30, 42), "STEAM LIBRARY", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    try:
        res = ocr_image_bytes(buf.getvalue(), monitor_id=2, query="library")
    except RuntimeError as exc:
        if "No Windows OCR language pack" in str(exc):
            pytest.skip("Windows OCR language pack not installed on runner")
        raise
    assert res.monitor_id == 2
    assert "LIBRARY" in res.full_text.upper()
    assert len(res.matches) >= 1
    assert res.matches[0].center_x > 30


# ── Privacy Shield / App Blocklist ───────────────────────────────────────────

def test_privacy_shield_blocks_protected_apps_and_custom_rules():
    safety = SafetyController(start_paused=False, enable_background_watchers=False)
    assert "bitwarden" in safety.get_status().blocked_apps
    assert set(DEFAULT_BLOCKED_APPS).issubset(set(safety.get_status().blocked_apps))

    assert safety.match_blocked_app("Bitwarden.exe", "Bitwarden Vault") == "bitwarden"
    assert safety.match_blocked_app("notepad.exe", "Untitled - Notepad") is None

    with pytest.raises(ControlPausedError, match="Privacy Shield"):
        safety.assert_window_not_shielded("KeePassXC.exe", "Passwords.kdbx")

    safety.update_config(blocked_apps=["mybank", "secretapp"])
    assert safety.match_blocked_app("chrome.exe", "MyBank Login") == "mybank"
    assert safety.match_blocked_app("Bitwarden.exe", "Vault") is None

    safety.update_config(privacy_shield_enabled=False)
    assert safety.match_blocked_app("chrome.exe", "MyBank Login") is None


def test_api_privacy_shield_blocks_click_and_screenshot(tmp_path: Path, monkeypatch):
    client, headers, _cap, _inp, safety, _macros, _ov = _make_client(tmp_path)
    protected = WindowInfo(hwnd=999, title="Bitwarden Vault", process_name="Bitwarden.exe", monitor_id=1)
    monkeypatch.setattr("app.main.get_foreground_window_info", lambda mons: protected)
    monkeypatch.setattr("app.main.get_visible_windows_on_monitor", lambda mons, mid: [protected] if mid == 1 else [])

    r_click = client.post("/api/mouse/click", json={"monitor_id": 1, "x": 100, "y": 100}, headers=headers)
    assert r_click.status_code == 423
    assert "Privacy Shield" in r_click.json()["detail"]

    r_shot1 = client.get("/api/screenshot?monitor_id=1", headers=headers)
    assert r_shot1.status_code == 423

    # Monitor #2 has no protected window -> allowed!
    r_shot2 = client.get("/api/screenshot?monitor_id=2", headers=headers)
    assert r_shot2.status_code == 200


# ── Safe Launch Target Validation ────────────────────────────────────────────

@pytest.mark.parametrize("valid", [
    "notepad",
    "calc.exe",
    "https://github.com/MMRStorm/pc-control-bridge",
    "steam://open/games",
    "ms-settings:display",
    r"C:\Program Files\App\tool.exe",
])
def test_validate_launch_target_allows_safe_targets(valid: str):
    assert validate_launch_target(valid) == valid


@pytest.mark.parametrize("bad", [
    "",
    "cmd.exe",
    "powershell",
    "pwsh.exe",
    "notepad & calc",
    "notepad | more",
    r"C:\temp\payload.bat",
    r"C:\temp\run.ps1",
    "file:///C:/Windows/System32/cmd.exe",
    "javascript:alert(1)",
])
def test_validate_launch_target_rejects_dangerous_targets(bad: str):
    with pytest.raises(ValueError):
        validate_launch_target(bad)


# ── Macro Recorder, Persistence & Zero-Token Replay ──────────────────────────

def test_macro_store_record_save_reload_and_api_replay(tmp_path: Path, monkeypatch):
    client, headers, _cap, win_input, _safety, macros, _ov = _make_client(tmp_path)
    monkeypatch.setattr("app.main.get_foreground_window_info", lambda mons: None)

    # Start recording via API
    r = client.post("/api/macros/recorder/start", headers=headers)
    assert r.status_code == 200
    assert r.json()["recording"] is True

    # Perform 2 real actions while recording
    assert client.post("/api/mouse/click", json={"monitor_id": 2, "x": 50, "y": 60}, headers=headers).status_code == 200
    assert client.post("/api/keyboard/type", json={"text": "Hollow Knight", "press_enter": True}, headers=headers).status_code == 200

    rec = client.post("/api/macros/recorder/stop", headers=headers).json()
    assert rec["recording"] is False
    assert len(rec["recorded_steps"]) == 2

    # Save macro
    save_res = client.post(
        "/api/macros",
        json={"name": "search-game", "description": "Click and type", "default_monitor_id": 2, "steps": rec["recorded_steps"]},
        headers=headers,
    )
    assert save_res.status_code == 200

    # Verify disk persistence
    reloaded = MacroStore(path=tmp_path / "macros.json")
    assert len(reloaded.list_macros()) == 1
    assert reloaded.get_macro("search-game").steps[1].text == "Hollow Knight"

    # Replay via API
    win_input.events.clear()
    run_res = client.post("/api/macros/search-game/run", json={}, headers=headers)
    assert run_res.status_code == 200
    assert run_res.json()["executed"] == 2
    assert win_input.events[0][:3] == ("click", 1920 + 50, 60)
    assert win_input.events[1] == ("type", "Hollow Knight", True)

    # Delete macro
    assert client.delete("/api/macros/search-game", headers=headers).status_code == 200
    assert client.get("/api/macros", headers=headers).json()["macros"] == []


# ── Visual Overlay & Audit Log Export ────────────────────────────────────────

def test_visual_overlay_state_and_audit_log_export(tmp_path: Path):
    client, headers, _cap, _inp, safety, _macros, overlay = _make_client(tmp_path)
    assert overlay.enabled is False

    r = client.post("/api/safety/config", json={"overlay_enabled": True}, headers=headers)
    assert r.status_code == 200
    assert r.json()["overlay_enabled"] is True
    assert overlay.enabled is True

    overlay.notify_click(2000, 300)
    assert len(overlay._ripples) == 1

    safety.record_log(category="system", action="test_event", details="Audit check | pipe")
    md_resp = client.get("/api/logs/export?format=markdown", headers=headers)
    assert md_resp.status_code == 200
    assert "# PC Control Bridge" in md_resp.text
    assert "test_event" in md_resp.text

    json_resp = client.get("/api/logs/export?format=json", headers=headers)
    assert json_resp.status_code == 200
    parsed = json.loads(json_resp.text)
    assert any(item["action"] == "test_event" for item in parsed)


# ── MCP Server v1.0.0 Tools & Visibility ─────────────────────────────────────

def test_mcp_v1_tools_and_click_ui_element(tmp_path: Path, monkeypatch):
    from importlib import import_module

    plugin_dir = Path(__file__).resolve().parent.parent / "antigravity-plugin"
    if str(plugin_dir) not in sys.path:
        sys.path.insert(0, str(plugin_dir))
    mcp_mod = import_module("server.mcp_server")

    # Verify all new model & app-only tools exist with proper visibility
    tool_map = {t.name: t for t in mcp_mod._build_tool_definitions()}
    for model_tool in ("inspect_ui_tree", "click_ui_element", "find_text_on_screen", "launch_app_on_monitor", "list_macros", "run_macro"):
        assert model_tool in tool_map
        meta = tool_map[model_tool].meta or {}
        assert meta.get("ui", {}).get("visibility") != ["app"]

    for app_tool in ("app_resume_control", "app_get_live_frame", "app_panel_action"):
        assert app_tool in tool_map
        assert tool_map[app_tool].meta["ui"]["visibility"] == ["app"]

    capture = FakeCapture()
    win_input = FakeInput()
    safety = SafetyController(
        start_paused=False,
        enable_background_watchers=False,
        cursor_provider=lambda: (500, 500),
    )
    macros = MacroStore(path=tmp_path / "mcp_macros.json")
    overlay = VisualOverlay(allow_win32_window=False)
    ctrl = mcp_mod.PCControlBridgeMCP(
        capture_service=capture,
        input_controller=win_input,
        safety_controller=safety,
        macro_store=macros,
        overlay_controller=overlay,
        enable_background_watchers=False,
    )

    fake_tree = UiTreeResponse(
        window_hwnd=4242,
        window_title="Steam",
        elements=[
            UiElementInfo(name="Play", control_type="Button", is_enabled=True, monitor_id=2, x=320, y=240, width=100, height=36)
        ],
    )
    monkeypatch.setattr(mcp_mod, "inspect_ui_tree", lambda *a, **kw: fake_tree)
    monkeypatch.setattr(mcp_mod, "get_foreground_window_info", lambda mons: None)

    res_tree = asyncio.run(ctrl.handle_tool("inspect_ui_tree", {"query": "Play"}))
    assert not res_tree.isError
    assert res_tree.structuredContent["elements"][0]["name"] == "Play"

    res_click = asyncio.run(ctrl.handle_tool("click_ui_element", {"name": "Play"}))
    assert not res_click.isError
    assert win_input.events[0][:3] == ("click", 1920 + 320, 240)

    # Save and run macro via MCP
    macros.save_macro(
        MacroSaveRequest(
            name="quick-ping",
            default_monitor_id=2,
            steps=[BatchStep(type="click", x=10, y=20)],
        )
    )
    res_list = asyncio.run(ctrl.handle_tool("list_macros", {}))
    assert len(res_list.structuredContent["macros"]) == 1

    res_run = asyncio.run(ctrl.handle_tool("run_macro", {"name": "quick-ping"}))
    assert not res_run.isError
    assert res_run.structuredContent["executed"] == 1

    # Export logs via consolidated app_panel_action tool
    res_exp = asyncio.run(ctrl.handle_tool("app_panel_action", {"action": "export_logs", "format": "markdown"}))
    assert not res_exp.isError
    assert "# PC Control Bridge" in res_exp.structuredContent["content"]
