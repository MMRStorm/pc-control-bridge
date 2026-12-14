"""Tests for Turbo Mode: smart-settle post-action screenshots, Auto Diff-Crop, parallel fast_observe, and pc-turbo-pilot agent."""

from __future__ import annotations

import asyncio
from importlib import import_module
import io
from pathlib import Path
import sys

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.capture import ScreenCaptureService, TURBO_MAX_WIDTH, compute_changed_bbox
from app.config import Settings
from app.macros import MacroStore
from app.main import create_app
from app.models import MonitorInfo, OcrMatch, OcrResponse, UiElementInfo, UiTreeResponse
from app.overlay import VisualOverlay
from app.rules_store import RulesStore
from app.safety import SafetyController
from app.uia_ocr import fast_observe


class _AnimatedCapture(ScreenCaptureService):
    """Deterministic ScreenCaptureService that flips a localized region on the 2nd capture."""

    def __init__(self) -> None:
        self.dpi_mode = "test"
        self.calls = 0
        self.mon = MonitorInfo(
            id=1, name="Monitor 1", is_primary=True, is_virtual=False, left=0, top=0, width=1600, height=900
        )

    def list_monitors(self) -> list[MonitorInfo]:
        return [self.mon]

    def get_monitor(self, monitor_id: int) -> MonitorInfo:
        if monitor_id != 1:
            raise KeyError(f"Monitor {monitor_id} not found")
        return self.mon

    def capture_pil(self, monitor_id: int = 1, *, region=None):
        self.calls += 1
        img = Image.new("RGB", (self.mon.width, self.mon.height), (20, 24, 34))
        if self.calls >= 2:
            draw = ImageDraw.Draw(img)
            # Draw a bright popup box only in a small corner region
            draw.rectangle([(420, 220), (620, 340)], fill=(245, 245, 245))
        return img, self.mon, (0, 0, self.mon.width, self.mon.height)


class _DummyInput:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def move(self, x, y) -> None:
        self.events.append(("move", x, y))

    def click(self, x, y, button="left", clicks=1, hold_ms=15, abort_check=None) -> None:
        self.events.append(("click", x, y, button, clicks))

    def drag(self, sx, sy, ex, ey, button="left", duration_ms=250, abort_check=None) -> None:
        self.events.append(("drag", sx, sy, ex, ey))

    def scroll(self, delta_y=0, delta_x=0, abs_x=None, abs_y=None) -> None:
        self.events.append(("scroll", delta_y, delta_x))

    def type_text(self, text, interval_ms=8, press_enter=False, abort_check=None) -> None:
        self.events.append(("type", text, press_enter))

    def hotkey(self, keys, hold_ms=20, abort_check=None) -> None:
        self.events.append(("hotkey", list(keys)))


def test_compute_changed_bbox_detects_local_change_and_ignores_full_screen_change() -> None:
    base = Image.new("RGB", (1280, 720), (15, 20, 30))
    # Identical frame -> None
    assert compute_changed_bbox(base, base.copy()) is None

    # Small localized dialog change -> padded bbox covering (300..460, 200..300)
    local = base.copy()
    ImageDraw.Draw(local).rectangle([(300, 200), (460, 300)], fill=(240, 240, 240))
    bbox = compute_changed_bbox(base, local)
    assert bbox is not None
    rx, ry, rw, rh = bbox
    assert rx <= 300 and ry <= 200
    assert rx + rw >= 460 and ry + rh >= 300
    assert rw < 1280 and rh < 720

    # Full-screen scene change -> returns None (keep full frame)
    full = Image.new("RGB", (1280, 720), (220, 220, 220))
    assert compute_changed_bbox(base, full) is None


def test_capture_after_action_turbo_downscale_and_diff_crop() -> None:
    cap = _AnimatedCapture()
    before_img, _, _ = cap.capture_pil(1)

    raw_full, mime, mon, meta_full = cap.capture_after_action(
        1,
        before_img=before_img,
        settle_ms=30,
        max_wait_ms=400,
        poll_interval_ms=30,
        diff_threshold=0.5,
        turbo=True,
        diff_crop=False,
        grid=True,
    )
    assert mime == "image/jpeg"
    assert mon.id == 1
    assert meta_full["changed"] is True
    assert meta_full["turbo"] is True
    assert meta_full["diff_cropped"] is False
    decoded_full = Image.open(io.BytesIO(raw_full))
    assert decoded_full.width == TURBO_MAX_WIDTH

    raw_crop, _, _, meta_crop = cap.capture_after_action(
        1,
        before_img=before_img,
        settle_ms=30,
        max_wait_ms=400,
        poll_interval_ms=30,
        diff_threshold=0.5,
        turbo=True,
        diff_crop=True,
        grid=True,
    )
    assert meta_crop["diff_cropped"] is True
    assert meta_crop["region"] is not None
    decoded_crop = Image.open(io.BytesIO(raw_crop))
    assert decoded_crop.width < 1600


def test_fast_observe_runs_uia_and_ocr_in_parallel(monkeypatch) -> None:
    cap = _AnimatedCapture()
    monkeypatch.setattr(
        "app.uia_ocr.inspect_ui_tree",
        lambda mons, **kw: UiTreeResponse(
            window_hwnd=777,
            window_title="Steam",
            elements=[UiElementInfo(name="Play", control_type="Button", monitor_id=1, x=120, y=220, width=80, height=30)],
        ),
    )
    monkeypatch.setattr(
        "app.uia_ocr.ocr_image_bytes",
        lambda raw, **kw: OcrResponse(
            monitor_id=1,
            language="en-US",
            full_text="Install Now",
            matches=[OcrMatch(text="Install", x=300, y=400, width=60, height=20, center_x=330, center_y=410)],
        ),
    )
    res = fast_observe(cap.list_monitors(), cap, monitor_id=1)
    assert res.window_title == "Steam"
    assert len(res.ui_elements) == 1
    assert len(res.ocr_matches) == 1
    assert res.ocr_matches[0].center_x == 330
    assert res.errors == []


def test_mcp_turbo_return_screenshot_fast_observe_and_pilot_agent(tmp_path: Path, monkeypatch) -> None:
    plugin_dir = Path(__file__).resolve().parent.parent / "antigravity-plugin"
    pilot_md = plugin_dir / "agents" / "pc-turbo-pilot.md"
    assert pilot_md.exists()
    pilot_txt = pilot_md.read_text(encoding="utf-8")
    assert "name: pc-turbo-pilot" in pilot_txt
    assert "return_screenshot" in pilot_txt

    if str(plugin_dir) not in sys.path:
        sys.path.insert(0, str(plugin_dir))
    mcp_mod = import_module("server.mcp_server")

    tools = {t.name: t.model_dump(by_alias=True) for t in mcp_mod._build_tool_definitions()}
    assert len(tools) <= 32
    assert "fast_observe" in tools
    assert "return_screenshot" in tools["batch_actions"]["inputSchema"]["properties"]
    assert "return_screenshot" in tools["mouse_click"]["inputSchema"]["properties"]
    assert "return_screenshot" in tools["keyboard_hotkey"]["inputSchema"]["properties"]

    cap = _AnimatedCapture()
    inp = _DummyInput()
    safety = SafetyController(start_paused=False, enable_background_watchers=False, cursor_provider=lambda: (500, 500))
    ctrl = mcp_mod.PCControlBridgeMCP(
        capture_service=cap,
        input_controller=inp,
        safety_controller=safety,
        macro_store=MacroStore(path=tmp_path / "m.json"),
        rules_store=RulesStore(path=tmp_path / "r.json", agents_md_path=tmp_path / "AGENTS.md"),
        overlay_controller=VisualOverlay(allow_win32_window=False),
        enable_background_watchers=False,
    )
    monkeypatch.setattr(mcp_mod, "get_foreground_window_info", lambda mons: None)
    monkeypatch.setattr(mcp_mod, "get_visible_windows_on_monitor", lambda mons, mid: [])

    async def _run() -> None:
        # Toggle Turbo Mode via human-only app_panel_action
        r_cfg = await ctrl.handle_tool(
            "app_panel_action",
            {"action": "update_safety_config", "turbo_mode": True, "turbo_diff_crop": True},
        )
        assert not r_cfg.isError
        assert r_cfg.structuredContent["safety"]["turbo_mode"] is True
        assert r_cfg.structuredContent["safety"]["turbo_diff_crop"] is True

        # Single-turn click + automatic post-action screenshot
        r_click = await ctrl.handle_tool(
            "mouse_click",
            {"monitor_id": 1, "x": 500, "y": 280, "return_screenshot": True, "settle_ms": 40},
        )
        assert not r_click.isError
        assert any(getattr(c, "type", "") == "image" for c in r_click.content)
        assert r_click.structuredContent["screenshot"]["turbo"] is True

        # Single-turn batch_actions + automatic post-action screenshot
        r_batch = await ctrl.handle_tool(
            "batch_actions",
            {
                "monitor_id": 1,
                "return_screenshot": True,
                "settle_ms": 40,
                "steps": [{"type": "click", "x": 510, "y": 290}],
            },
        )
        assert not r_batch.isError
        assert any(getattr(c, "type", "") == "image" for c in r_batch.content)

    asyncio.run(_run())


def test_api_turbo_config_and_fast_observe_endpoint(tmp_path: Path, monkeypatch) -> None:
    cap = _AnimatedCapture()
    app = create_app(
        settings=Settings(session_token="turbo-tok", start_paused=True),
        capture_service=cap,
        safety_controller=SafetyController(start_paused=True, enable_background_watchers=False),
        macro_store=MacroStore(path=tmp_path / "m.json"),
        rules_store=RulesStore(path=tmp_path / "r.json"),
        overlay_controller=VisualOverlay(allow_win32_window=False),
        enable_background_watchers=False,
    )
    monkeypatch.setattr("app.main.get_visible_windows_on_monitor", lambda mons, mid: [])
    monkeypatch.setattr(
        "app.uia_ocr.inspect_ui_tree",
        lambda mons, **kw: UiTreeResponse(window_hwnd=1, window_title="Test", elements=[]),
    )
    monkeypatch.setattr(
        "app.uia_ocr.ocr_image_bytes",
        lambda raw, **kw: OcrResponse(monitor_id=1, language="en-US", full_text="OK", matches=[]),
    )

    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"X-Session-Token": "turbo-tok"}

    r_cfg = client.post("/api/safety/config", json={"turbo_mode": True, "turbo_diff_crop": True}, headers=headers)
    assert r_cfg.status_code == 200
    assert r_cfg.json()["turbo_mode"] is True

    r_obs = client.post("/api/observe/fast", json={"monitor_id": 1}, headers=headers)
    assert r_obs.status_code == 200
    assert r_obs.json()["window_title"] == "Test"
