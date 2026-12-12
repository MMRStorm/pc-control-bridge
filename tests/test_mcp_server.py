"""Unit tests for the native Antigravity MCP server, MCP App metadata, and plugin bundle."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from app.models import MonitorInfo
from app.safety import SafetyController

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "antigravity-plugin"
MCP_SERVER_PATH = PLUGIN_ROOT / "server" / "mcp_server.py"


def _load_mcp_module():
    spec = importlib.util.spec_from_file_location("pcb_mcp_server", MCP_SERVER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeCapture:
    def __init__(self, fail_capture: bool = False) -> None:
        self.fail_capture = fail_capture
        self._monitors = [
            MonitorInfo(id=1, name="Monitor 1 — Primary", is_primary=True, is_virtual=False, left=0, top=0, width=1920, height=1080),
            MonitorInfo(id=2, name="Monitor 2 — Virtual (VDD)", is_primary=False, is_virtual=True, left=1920, top=0, width=1920, height=1080),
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
        if self.fail_capture:
            raise RuntimeError("BitBlt blocked")
        return (b"\xff\xd8\xff\xe0FAKEJPEG\xff\xd9", "image/jpeg", mon)

    def _render_unavailable_frame(self, mon: MonitorInfo, reason: str, fmt: str = "jpeg", quality: int = 75) -> bytes:
        return b"\xff\xd8\xff\xe0FALLBACK\xff\xd9"


class _FakeInput:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.cursor = (500, 500)

    def move(self, abs_x: int, abs_y: int) -> None:
        self.cursor = (abs_x, abs_y)
        self.calls.append(("move", (abs_x, abs_y), {}))

    def click(self, abs_x: int, abs_y: int, button: str = "left", clicks: int = 1, hold_ms: int = 15, abort_check=None) -> None:
        self.cursor = (abs_x, abs_y)
        self.calls.append(("click", (abs_x, abs_y), {"button": button, "clicks": clicks, "hold_ms": hold_ms}))

    def drag(self, start_x: int, start_y: int, end_x: int, end_y: int, button: str = "left", duration_ms: int = 250, abort_check=None) -> None:
        self.cursor = (end_x, end_y)
        self.calls.append(("drag", (start_x, start_y, end_x, end_y), {"button": button, "duration_ms": duration_ms}))

    def scroll(self, delta_y: int = 0, delta_x: int = 0, abs_x: int | None = None, abs_y: int | None = None) -> None:
        self.calls.append(("scroll", (delta_y, delta_x, abs_x, abs_y), {}))

    def type_text(self, text: str, interval_ms: int = 8, press_enter: bool = False, abort_check=None) -> None:
        self.calls.append(("type_text", (text,), {"interval_ms": interval_ms, "press_enter": press_enter}))

    def hotkey(self, keys: list[str], hold_ms: int = 20, abort_check=None) -> None:
        self.calls.append(("hotkey", (keys,), {"hold_ms": hold_ms}))


def test_plugin_manifests_and_self_contained_html_bundle() -> None:
    plugin_json = json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))
    assert plugin_json["name"] == "pc-control-bridge"
    assert plugin_json["displayName"] == "PC Control Bridge"

    mcp_cfg = json.loads((PLUGIN_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
    server_entry = mcp_cfg["mcpServers"]["pc_control_bridge"]
    assert "${PLUGIN_ROOT}" in server_entry["command"]
    assert "${PLUGIN_ROOT}/server/mcp_server.py" in server_entry["args"]

    dist_html = PLUGIN_ROOT / "ui" / "dist" / "app.html"
    assert dist_html.exists()
    html_text = dist_html.read_text(encoding="utf-8")
    assert len(html_text.encode("utf-8")) < 10 * 1024 * 1024
    assert "<!DOCTYPE html>" in html_text
    # Must be self-contained (zero external script or stylesheet URLs)
    assert "<script src=" not in html_text.lower()
    assert 'rel="stylesheet"' not in html_text.lower()

    # Source TypeScript UI must have zero unsafe DOM sinks
    app_ts = (PLUGIN_ROOT / "ui" / "src" / "app.ts").read_text(encoding="utf-8")
    assert "innerHTML" not in app_ts
    assert "eval(" not in app_ts


def test_mcp_tool_metadata_enforces_entrypoints_and_app_only_visibility() -> None:
    mod = _load_mcp_module()
    tools = {t.name: t.model_dump(by_alias=True) for t in mod._build_tool_definitions()}

    # Panel tool declares resourceUri + both aux_pane and global entrypoints
    panel_meta = tools["open_pc_control_panel"]["_meta"]
    assert panel_meta["ui"]["resourceUri"] == mod.APP_URI
    ep_types = {ep["type"] for ep in panel_meta["com.google.antigravity/ui"]["entrypoints"]}
    assert ep_types == {"aux_pane", "global"}

    # Keep total MCP tool count compact (<= 32) so hosts never auto-disable overflow tools
    assert len(tools) <= 32

    # Human-only tools MUST have visibility: ["app"] (hidden from AI model)
    for app_only_name in (
        "app_resume_control",
        "app_get_live_frame",
        "app_panel_action",
    ):
        assert tools[app_only_name]["_meta"]["ui"]["visibility"] == ["app"]

    # app_panel_action exposes all consolidated human-only admin actions
    panel_actions = set(tools["app_panel_action"]["inputSchema"]["properties"]["action"]["enum"])
    assert {
        "update_safety_config",
        "move_window",
        "clear_logs",
        "export_logs",
        "recorder",
        "toggle_vdd",
        "set_virtual_resolution",
    }.issubset(panel_actions)

    # Model-facing safety_pause is NOT hidden from model
    assert tools["safety_pause"].get("_meta") is None


def test_mcp_controller_safe_mode_human_unlock_and_tools() -> None:
    mod = _load_mcp_module()
    fake_cap = _FakeCapture()
    fake_in = _FakeInput()
    safety = SafetyController(start_paused=True, enable_background_watchers=False, cursor_provider=lambda: fake_in.cursor)
    ctrl = mod.PCControlBridgeMCP(
        capture_service=fake_cap,
        input_controller=fake_in,
        safety_controller=safety,
        enable_background_watchers=False,
    )

    async def _run() -> None:
        # 1. Open panel returns monitors and PAUSED state
        r_panel = await ctrl.handle_tool("open_pc_control_panel", {})
        assert r_panel.isError is False
        assert r_panel.structuredContent["safety"]["paused"] is True
        assert len(r_panel.structuredContent["monitors"]) == 2

        # 2. While PAUSED, all input tools return isError=True without calling Win32 input
        r_blocked = await ctrl.handle_tool("mouse_click", {"monitor_id": 2, "x": 100, "y": 200})
        assert r_blocked.isError is True
        assert "PAUSED" in r_blocked.content[0].text
        assert len(fake_in.calls) == 0

        # 3. Only app_resume_control unlocks input
        r_resume = await ctrl.handle_tool("app_resume_control", {})
        assert r_resume.isError is False
        assert r_resume.structuredContent["safety"]["paused"] is False

        # 4. Execute click with custom hold_ms on Monitor 2 (offset left=1920 -> 2020)
        r_click = await ctrl.handle_tool(
            "mouse_click",
            {"monitor_id": 2, "x": 100, "y": 200, "button": "left", "clicks": 1, "hold_ms": 350},
        )
        assert r_click.isError is False
        assert fake_in.calls[-1] == ("click", (2020, 200), {"button": "left", "clicks": 1, "hold_ms": 350})

        # 5. Unicode typing + held hotkey
        assert (await ctrl.handle_tool("keyboard_type", {"text": "Bonjour café €", "press_enter": True})).isError is False
        assert fake_in.calls[-1] == ("type_text", ("Bonjour café €",), {"interval_ms": 8, "press_enter": True})

        assert (await ctrl.handle_tool("keyboard_hotkey", {"keys": ["w"], "hold_ms": 400})).isError is False
        assert fake_in.calls[-1] == ("hotkey", (["w"],), {"hold_ms": 400})

        # 6. Screenshot returns native ImageContent JPEG + metadata
        r_shot = await ctrl.handle_tool("take_screenshot", {"monitor_id": 2, "grid": True})
        assert r_shot.isError is False
        assert r_shot.content[0].type == "image"
        assert r_shot.content[0].mimeType == "image/jpeg"
        assert base64.b64decode(r_shot.content[0].data).startswith(b"\xff\xd8")
        assert r_shot.structuredContent["capture_unavailable"] is False

        # 7. Graceful fallback frame when BitBlt blocked
        fake_cap.fail_capture = True
        r_fb = await ctrl.handle_tool("take_screenshot", {"monitor_id": 2})
        assert r_fb.isError is False
        assert r_fb.structuredContent["capture_unavailable"] is True
        fake_cap.fail_capture = False

        # 8. App live frame returns base64 JPEG + logs
        r_live = await ctrl.handle_tool("app_get_live_frame", {"monitor_id": 2})
        assert r_live.isError is False
        assert "frame_jpeg_b64" in r_live.structuredContent

        # 9. Model can re-engage Kill Switch via safety_pause
        r_pause = await ctrl.handle_tool("safety_pause", {"reason": "Done"})
        assert r_pause.structuredContent["safety"]["paused"] is True
        assert (await ctrl.handle_tool("keyboard_hotkey", {"keys": ["enter"]})).isError is True

    asyncio.run(_run())
