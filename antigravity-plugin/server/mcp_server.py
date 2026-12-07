"""Native Antigravity MCP server + MCP App backend for PC Control Bridge.

Runs over stdio inside the user's host Windows session and reuses the shared
`app/` modules (Per-Monitor V2 DPI capture, ctypes SendInput, SafetyController, VDD).

Security design:
- Starts in Safe Mode (`PAUSED`) by default.
- `app_resume_control`, `app_update_safety_config`, `app_get_live_frame`, and
  `app_clear_logs` are declared with `visibility: ["app"]` so ONLY the human
  clicking inside the Antigravity side-pane UI can arm control or change failsafes.
- The AI model can inspect `safety_status` and call `safety_pause`, but can never
  unpause itself.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from pathlib import Path
import sys
from typing import Any

# Ensure either installed plugin root (`${PLUGIN_ROOT}`) or repo root is importable
_THIS_FILE = Path(__file__).resolve()
_PLUGIN_DIR = _THIS_FILE.parent.parent
_REPO_ROOT = _PLUGIN_DIR.parent
for _candidate in (str(_PLUGIN_DIR), str(_REPO_ROOT)):
    if _candidate not in sys.path:
        sys.path.insert(0, _candidate)

import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.stdio import stdio_server
from pydantic import AnyUrl

from app import __version__
from app.capture import (
    ScreenCaptureService,
    get_cursor_position,
    get_virtual_desktop_bounds,
    monitor_to_virtual,
)
from app.input_win32 import InputAbortedError, Win32InputController
from app.safety import ControlPausedError, SafetyController
from app.vdd import get_vdd_status, set_vdd_enabled, set_virtual_monitor_resolution

# Log ONLY to stderr — stdout is reserved exclusively for MCP JSON-RPC frames
logging.basicConfig(
    level=logging.WARNING,
    stream=sys.stderr,
    format="[pc-control-bridge-mcp] %(levelname)s %(message)s",
)
logger = logging.getLogger("pc_control_bridge.mcp")

APP_URI = "ui://pc-control-bridge/app.html"
APP_MIME_TYPE = "text/html;profile=mcp-app"

PANE_TOOL_META: dict[str, Any] = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "PC Control Bridge"},
            {"type": "global", "title": "PC Control Bridge"},
        ]
    },
}

APP_ONLY_META: dict[str, Any] = {
    "ui": {"visibility": ["app"]},
}


def _parse_bool_env(name: str, default: bool) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _default_app_html_path() -> Path:
    override = os.environ.get("PCB_APP_HTML", "").strip()
    if override:
        return Path(override)
    return _PLUGIN_DIR / "ui" / "dist" / "app.html"


def _build_tool_definitions() -> list[types.Tool]:
    """Return all MCP Tool definitions with exact JSON schemas and MCP App _meta."""
    return [
        types.Tool(
            name="open_pc_control_panel",
            title="PC Control Bridge",
            description=(
                "Open or update the interactive PC Control Bridge side-pane UI showing live screen "
                "preview, monitor/Virtual Display selector, coordinate grid, Kill Switch, and action log."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "monitor_id": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Optional 1-based monitor ID to focus in the panel.",
                    }
                },
                "additionalProperties": False,
            },
            _meta=PANE_TOOL_META,
        ),
        types.Tool(
            name="list_monitors",
            title="List Monitors & Virtual Displays",
            description=(
                "List all connected physical and virtual Windows monitors (resolution, virtual offset, "
                "DPI scale %, is_primary, is_virtual) along with optional Virtual Display Driver status."
            ),
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
        ),
        types.Tool(
            name="take_screenshot",
            title="Capture Monitor Screenshot",
            description=(
                "Capture a screenshot of the selected Windows monitor and return it as an image for visual "
                "inspection. Enable grid=true to overlay physical pixel coordinates for accurate targeting."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "grid": {"type": "boolean", "default": True},
                    "quality": {"type": "integer", "minimum": 25, "maximum": 95, "default": 80},
                    "max_width": {"type": "integer", "minimum": 320, "maximum": 3840, "default": 1280},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="mouse_move",
            title="Move Mouse Cursor",
            description="Move the Windows mouse cursor to monitor-local physical pixels (x, y). Requires control to be armed by the user.",
            inputSchema={
                "type": "object",
                "required": ["x", "y"],
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "x": {"type": "integer", "minimum": 0},
                    "y": {"type": "integer", "minimum": 0},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="mouse_click",
            title="Click or Hold Mouse Button",
            description=(
                "Move to monitor-local physical pixels (x, y) and click or press-and-hold "
                "(left/right/middle, clicks 1-3, hold_ms 0-10000). Requires control to be armed by the user."
            ),
            inputSchema={
                "type": "object",
                "required": ["x", "y"],
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "x": {"type": "integer", "minimum": 0},
                    "y": {"type": "integer", "minimum": 0},
                    "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                    "clicks": {"type": "integer", "minimum": 1, "maximum": 3, "default": 1},
                    "hold_ms": {"type": "integer", "minimum": 0, "maximum": 10000, "default": 15},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="mouse_drag",
            title="Drag and Drop Mouse",
            description="Smoothly drag from (start_x, start_y) to (end_x, end_y) in monitor-local physical pixels.",
            inputSchema={
                "type": "object",
                "required": ["start_x", "start_y", "end_x", "end_y"],
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "start_x": {"type": "integer", "minimum": 0},
                    "start_y": {"type": "integer", "minimum": 0},
                    "end_x": {"type": "integer", "minimum": 0},
                    "end_y": {"type": "integer", "minimum": 0},
                    "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                    "duration_ms": {"type": "integer", "minimum": 20, "maximum": 3000, "default": 250},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="mouse_scroll",
            title="Scroll Mouse Wheel",
            description="Scroll vertically (delta_y: positive=up, negative=down) and/or horizontally (delta_x), optionally moving to (x, y) first.",
            inputSchema={
                "type": "object",
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "delta_y": {"type": "integer", "minimum": -20, "maximum": 20, "default": 0},
                    "delta_x": {"type": "integer", "minimum": -20, "maximum": 20, "default": 0},
                    "x": {"type": "integer", "minimum": 0},
                    "y": {"type": "integer", "minimum": 0},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="keyboard_type",
            title="Type Unicode Text",
            description=(
                "Type arbitrary Unicode text independent of active keyboard layout (AZERTY, QWERTY, "
                "accents, symbols, emojis) using native Win32 KEYEVENTF_UNICODE."
            ),
            inputSchema={
                "type": "object",
                "required": ["text"],
                "properties": {
                    "text": {"type": "string", "minLength": 1, "maxLength": 4000},
                    "interval_ms": {"type": "integer", "minimum": 0, "maximum": 200, "default": 8},
                    "press_enter": {"type": "boolean", "default": False},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="keyboard_hotkey",
            title="Send Key or Hotkey Combination",
            description=(
                "Press and optionally hold a single special key or simultaneous hotkey combination "
                "(e.g. ['ctrl', 'c'], ['alt', 'tab'], ['win'], ['w'] with hold_ms=0..10000)."
            ),
            inputSchema={
                "type": "object",
                "required": ["keys"],
                "properties": {
                    "keys": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "maxItems": 6,
                    },
                    "hold_ms": {"type": "integer", "minimum": 0, "maximum": 10000, "default": 20},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="safety_status",
            title="Get Safety & Kill Switch Status",
            description="Inspect whether control is PAUSED or ACTIVE, active failsafes, cursor position, and recent action log entries.",
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
        ),
        types.Tool(
            name="safety_pause",
            title="Pause / Stop PC Control (Kill Switch)",
            description="Immediately engage the Kill Switch to block all further mouse and keyboard input.",
            inputSchema={
                "type": "object",
                "properties": {
                    "reason": {"type": "string", "maxLength": 200, "default": "Paused by agent"}
                },
                "additionalProperties": False,
            },
        ),
        # ── App-Only Tools (Hidden from AI model — Human UI clicks ONLY) ────
        types.Tool(
            name="app_resume_control",
            title="Resume Control (Human UI Only)",
            description="Disengage Kill Switch and arm mouse/keyboard control. Callable ONLY by the human inside the MCP App UI.",
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
            _meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_get_live_frame",
            title="Fetch Live Frame & State (UI Only)",
            description="Fetch a live JPEG frame, monitor list, VDD status, cursor position, safety state, and recent action log for the side-pane UI.",
            inputSchema={
                "type": "object",
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "quality": {"type": "integer", "minimum": 25, "maximum": 92, "default": 65},
                    "max_width": {"type": "integer", "minimum": 320, "maximum": 1920, "default": 960},
                },
                "additionalProperties": False,
            },
            _meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_update_safety_config",
            title="Update Failsafe Settings (UI Only)",
            description="Toggle human-takeover and corner failsafes from the side-pane UI.",
            inputSchema={
                "type": "object",
                "properties": {
                    "failsafe_enabled": {"type": "boolean"},
                    "corner_failsafe_enabled": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
            _meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_clear_logs",
            title="Clear Action Log (UI Only)",
            description="Clear the in-memory live action log from the side-pane UI.",
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
            _meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_toggle_vdd",
            title="Enable or Disable Virtual Display Driver (UI Only)",
            description="Enable or disable the Windows Virtual Display Driver (triggers standard Windows UAC confirmation). Callable ONLY by the human inside the MCP App UI.",
            inputSchema={
                "type": "object",
                "required": ["enabled"],
                "properties": {
                    "enabled": {"type": "boolean"},
                    "instance_id": {"type": "string"},
                },
                "additionalProperties": False,
            },
            _meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_set_virtual_resolution",
            title="Change Virtual Monitor Resolution (UI Only)",
            description="Switch the resolution of an active virtual monitor instantly (no UAC required). Callable ONLY by the human inside the MCP App UI.",
            inputSchema={
                "type": "object",
                "required": ["monitor_id", "width", "height"],
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1},
                    "width": {"type": "integer", "minimum": 640, "maximum": 7680},
                    "height": {"type": "integer", "minimum": 480, "maximum": 4320},
                },
                "additionalProperties": False,
            },
            _meta=APP_ONLY_META,
        ),
    ]


class PCControlBridgeMCP:
    """Testable controller backing the Antigravity MCP server."""

    def __init__(
        self,
        *,
        capture_service: ScreenCaptureService | None = None,
        input_controller: Win32InputController | None = None,
        safety_controller: SafetyController | None = None,
        app_html_path: Path | None = None,
        enable_background_watchers: bool = True,
    ) -> None:
        self.capture = capture_service or ScreenCaptureService()
        self.win_input = input_controller or Win32InputController()
        self.safety = safety_controller or SafetyController(
            start_paused=_parse_bool_env("PCB_START_PAUSED", True),
            failsafe_enabled=_parse_bool_env("PCB_FAILSAFE_ENABLED", True),
            corner_failsafe_enabled=_parse_bool_env("PCB_CORNER_FAILSAFE_ENABLED", True),
            enable_background_watchers=enable_background_watchers,
        )
        self.app_html_path = app_html_path or _default_app_html_path()
        self.selected_monitor_id: int = 1
        self._vdd_cache: dict[str, Any] | None = None
        self._vdd_cache_ts: float = 0.0

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self.safety.start(loop=loop)

    def stop(self) -> None:
        self.safety.stop()

    def read_app_html(self) -> str:
        if self.app_html_path.exists():
            return self.app_html_path.read_text(encoding="utf-8")
        return (
            "<!doctype html><html><body><h2>PC Control Bridge UI bundle missing</h2>"
            f"<p>Expected file: {self.app_html_path}</p></body></html>"
        )

    def _get_vdd_cached(self, monitors: list[Any], *, force: bool = False) -> dict[str, Any]:
        import time

        now = time.monotonic()
        if force or self._vdd_cache is None or (now - self._vdd_cache_ts) > 10.0:
            self._vdd_cache = get_vdd_status(monitors).model_dump()
            self._vdd_cache_ts = now
        return self._vdd_cache

    def _resolve_target(self, monitor_id: int, x: int, y: int) -> tuple[int, int]:
        mon = self.capture.get_monitor(monitor_id)
        return monitor_to_virtual(mon, x, y)

    def _build_panel_snapshot(self, monitor_id: int | None = None, *, refresh_vdd: bool = False) -> dict[str, Any]:
        monitors = self.capture.list_monitors()
        if monitor_id is not None and any(m.id == monitor_id for m in monitors):
            self.selected_monitor_id = monitor_id
        elif not any(m.id == self.selected_monitor_id for m in monitors) and monitors:
            virtual = next((m for m in monitors if m.is_virtual and not m.is_primary), None)
            self.selected_monitor_id = virtual.id if virtual else monitors[0].id

        cx, cy = get_cursor_position()
        return {
            "version": __version__,
            "selected_monitor_id": self.selected_monitor_id,
            "monitors": [m.model_dump() for m in monitors],
            "virtual_desktop": get_virtual_desktop_bounds(),
            "vdd": self._get_vdd_cached(monitors, force=refresh_vdd),
            "safety": self.safety.get_status().model_dump(),
            "cursor": {"x": cx, "y": cy},
            "logs": [entry.model_dump() for entry in self.safety.get_logs(limit=80)],
        }

    def _error_result(self, message: str, *, structured: dict[str, Any] | None = None) -> types.CallToolResult:
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=message)],
            structuredContent=structured or {"ok": False, "error": message},
            isError=True,
        )

    async def handle_tool(self, name: str, args: dict[str, Any]) -> types.CallToolResult:
        if name == "open_pc_control_panel":
            mon_id = args.get("monitor_id")
            snap = await asyncio.to_thread(self._build_panel_snapshot, mon_id, refresh_vdd=True)
            safety = snap["safety"]
            state_str = f"PAUSED ({safety['pause_reason']})" if safety["paused"] else "ACTIVE"
            summary = (
                f"PC Control Bridge panel ready — {len(snap['monitors'])} monitor(s) detected, "
                f"selected Monitor #{snap['selected_monitor_id']}, status: {state_str}."
            )
            if safety["paused"]:
                summary += " Ask the user to click 'Resume Control' in the PC Control Bridge side pane before sending inputs."
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=summary)],
                structuredContent=snap,
                isError=False,
            )

        if name == "list_monitors":
            monitors = await asyncio.to_thread(self.capture.list_monitors)
            vdd = await asyncio.to_thread(self._get_vdd_cached, monitors, force=True)
            data = {
                "monitors": [m.model_dump() for m in monitors],
                "virtual_desktop": get_virtual_desktop_bounds(),
                "vdd": vdd,
            }
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(data, indent=2))],
                structuredContent=data,
                isError=False,
            )

        if name == "take_screenshot":
            monitor_id = int(args.get("monitor_id", self.selected_monitor_id))
            grid = bool(args.get("grid", True))
            quality = int(args.get("quality", 80))
            max_width = int(args.get("max_width", 1280))

            def _grab() -> tuple[bytes, str, Any, bool]:
                mon = self.capture.get_monitor(monitor_id)
                try:
                    raw, ctype, m = self.capture.capture_bytes(
                        monitor_id=monitor_id,
                        fmt="jpeg",
                        quality=quality,
                        grid=grid,
                        max_width=max_width,
                    )
                    return raw, ctype, m, False
                except RuntimeError as exc:
                    fallback = self.capture._render_unavailable_frame(mon, str(exc), fmt="jpeg", quality=quality)
                    return fallback, "image/jpeg", mon, True

            try:
                raw_bytes, mime_type, mon, unavailable = await asyncio.to_thread(_grab)
            except KeyError as exc:
                return self._error_result(str(exc))

            b64 = base64.b64encode(raw_bytes).decode("ascii")
            meta_info = {
                "monitor_id": mon.id,
                "name": mon.name,
                "native_width": mon.width,
                "native_height": mon.height,
                "scale_percent": mon.scale_percent,
                "grid": grid,
                "capture_unavailable": unavailable,
            }
            note = (
                f"Captured Monitor #{mon.id} ({mon.name}, native {mon.width}x{mon.height}, "
                f"{mon.scale_percent}% DPI, grid={'on' if grid else 'off'}). "
                f"Use native coordinates 0..{mon.width - 1} x 0..{mon.height - 1}."
            )
            if unavailable:
                note = (
                    f"Screen capture temporarily unavailable on Monitor #{mon.id} "
                    "(Windows Lock Screen, UAC Secure Desktop, or isolated session). Returned status frame."
                )
            return types.CallToolResult(
                content=[
                    types.ImageContent(type="image", data=b64, mimeType=mime_type),
                    types.TextContent(type="text", text=note),
                ],
                structuredContent=meta_info,
                isError=False,
            )

        if name == "mouse_move":
            monitor_id = int(args.get("monitor_id", 1))
            x, y = int(args["x"]), int(args["y"])
            try:
                abs_x, abs_y = self._resolve_target(monitor_id, x, y)
            except (KeyError, ValueError) as exc:
                return self._error_result(str(exc))
            details = f"Move to ({x}, {y}) on monitor {monitor_id}"

            def _exec() -> None:
                with self.safety.input_lock:
                    self.safety.assert_allowed("mouse", "move", details, monitor_id=monitor_id)
                    self.safety.mark_action_start()
                    try:
                        self.win_input.move(abs_x, abs_y)
                    finally:
                        self.safety.mark_action_end((abs_x, abs_y))
                    self.safety.record_log(category="mouse", action="move", details=details, monitor_id=monitor_id)

            try:
                await asyncio.to_thread(_exec)
            except ControlPausedError as exc:
                return self._error_result(f"PAUSED: {exc}")
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=details)],
                structuredContent={"ok": True, "action": "move", "details": details, "monitor_id": monitor_id},
                isError=False,
            )

        if name == "mouse_click":
            monitor_id = int(args.get("monitor_id", 1))
            x, y = int(args["x"]), int(args["y"])
            button = str(args.get("button", "left"))
            clicks = int(args.get("clicks", 1))
            hold_ms = int(args.get("hold_ms", 15))
            try:
                abs_x, abs_y = self._resolve_target(monitor_id, x, y)
            except (KeyError, ValueError) as exc:
                return self._error_result(str(exc))
            click_label = "Double-click" if clicks == 2 else f"{clicks}x click" if clicks > 2 else "Click"
            hold_str = f", hold={hold_ms}ms" if hold_ms != 15 else ""
            details = f"{click_label} ({button}{hold_str}) at ({x}, {y}) on monitor {monitor_id}"

            def _exec() -> None:
                with self.safety.input_lock:
                    self.safety.assert_allowed("mouse", "click", details, monitor_id=monitor_id)
                    self.safety.mark_action_start()
                    try:
                        self.win_input.click(
                            abs_x,
                            abs_y,
                            button=button,
                            clicks=clicks,
                            hold_ms=hold_ms,
                            abort_check=lambda: self.safety.assert_not_aborted(),
                        )
                    finally:
                        self.safety.mark_action_end((abs_x, abs_y))
                    self.safety.record_log(category="mouse", action="click", details=details, monitor_id=monitor_id)

            try:
                await asyncio.to_thread(_exec)
            except (ControlPausedError, InputAbortedError) as exc:
                return self._error_result(f"PAUSED: {exc}")
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=details)],
                structuredContent={"ok": True, "action": "click", "details": details, "monitor_id": monitor_id},
                isError=False,
            )

        if name == "mouse_drag":
            monitor_id = int(args.get("monitor_id", 1))
            sx, sy = int(args["start_x"]), int(args["start_y"])
            ex, ey = int(args["end_x"]), int(args["end_y"])
            button = str(args.get("button", "left"))
            duration_ms = int(args.get("duration_ms", 250))
            try:
                start_abs = self._resolve_target(monitor_id, sx, sy)
                end_abs = self._resolve_target(monitor_id, ex, ey)
            except (KeyError, ValueError) as exc:
                return self._error_result(str(exc))
            details = f"Drag ({button}) ({sx},{sy}) -> ({ex},{ey}) [{duration_ms}ms] on monitor {monitor_id}"

            def _exec() -> None:
                with self.safety.input_lock:
                    self.safety.assert_allowed("mouse", "drag", details, monitor_id=monitor_id)
                    self.safety.mark_action_start()
                    last_expected = start_abs

                    def _abort_check(cur_x: int, cur_y: int) -> None:
                        nonlocal last_expected
                        self.safety.assert_not_aborted(expected_pos=last_expected)
                        last_expected = (cur_x, cur_y)

                    try:
                        self.win_input.drag(
                            start_abs[0],
                            start_abs[1],
                            end_abs[0],
                            end_abs[1],
                            button=button,
                            duration_ms=duration_ms,
                            abort_check=_abort_check,
                        )
                    finally:
                        self.safety.mark_action_end(end_abs)
                    self.safety.record_log(category="mouse", action="drag", details=details, monitor_id=monitor_id)

            try:
                await asyncio.to_thread(_exec)
            except (ControlPausedError, InputAbortedError) as exc:
                return self._error_result(f"PAUSED: {exc}")
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=details)],
                structuredContent={"ok": True, "action": "drag", "details": details, "monitor_id": monitor_id},
                isError=False,
            )

        if name == "mouse_scroll":
            monitor_id = int(args.get("monitor_id", 1))
            delta_y = int(args.get("delta_y", 0))
            delta_x = int(args.get("delta_x", 0))
            if delta_y == 0 and delta_x == 0:
                return self._error_result("At least one of delta_y or delta_x must be non-zero.")
            abs_pos: tuple[int, int] | None = None
            loc_str = ""
            if "x" in args and "y" in args and args["x"] is not None and args["y"] is not None:
                try:
                    abs_pos = self._resolve_target(monitor_id, int(args["x"]), int(args["y"]))
                except (KeyError, ValueError) as exc:
                    return self._error_result(str(exc))
                loc_str = f" at ({args['x']}, {args['y']}) on monitor {monitor_id}"
            details = f"Scroll (dy={delta_y}, dx={delta_x}){loc_str}"

            def _exec() -> None:
                with self.safety.input_lock:
                    self.safety.assert_allowed("mouse", "scroll", details, monitor_id=monitor_id if abs_pos else None)
                    self.safety.mark_action_start()
                    try:
                        self.win_input.scroll(
                            delta_y=delta_y,
                            delta_x=delta_x,
                            abs_x=abs_pos[0] if abs_pos else None,
                            abs_y=abs_pos[1] if abs_pos else None,
                        )
                    finally:
                        self.safety.mark_action_end(abs_pos)
                    self.safety.record_log(
                        category="mouse",
                        action="scroll",
                        details=details,
                        monitor_id=monitor_id if abs_pos else None,
                    )

            try:
                await asyncio.to_thread(_exec)
            except ControlPausedError as exc:
                return self._error_result(f"PAUSED: {exc}")
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=details)],
                structuredContent={"ok": True, "action": "scroll", "details": details},
                isError=False,
            )

        if name == "keyboard_type":
            text = str(args["text"])
            interval_ms = int(args.get("interval_ms", 8))
            press_enter = bool(args.get("press_enter", False))
            preview = text if len(text) <= 40 else text[:37] + "..."
            preview = preview.replace("\n", "\\n")
            suffix = " + Enter" if press_enter else ""
            details = f'Type "{preview}" ({len(text)} chars{suffix})'

            def _exec() -> None:
                with self.safety.input_lock:
                    self.safety.assert_allowed("keyboard", "type", details)
                    self.safety.mark_action_start()
                    try:
                        self.win_input.type_text(
                            text,
                            interval_ms=interval_ms,
                            press_enter=press_enter,
                            abort_check=lambda: self.safety.assert_not_aborted(),
                        )
                    finally:
                        self.safety.mark_action_end(None)
                    self.safety.record_log(category="keyboard", action="type", details=details)

            try:
                await asyncio.to_thread(_exec)
            except (ControlPausedError, InputAbortedError) as exc:
                return self._error_result(f"PAUSED: {exc}")
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=details)],
                structuredContent={"ok": True, "action": "type", "details": details},
                isError=False,
            )

        if name == "keyboard_hotkey":
            keys = [str(k) for k in args["keys"]]
            hold_ms = int(args.get("hold_ms", 20))
            combo = "+".join(keys)
            hold_str = f" (hold={hold_ms}ms)" if hold_ms != 20 else ""
            details = f"Hotkey [{combo}]{hold_str}"

            def _exec() -> None:
                with self.safety.input_lock:
                    self.safety.assert_allowed("keyboard", "hotkey", details)
                    self.safety.mark_action_start()
                    try:
                        self.win_input.hotkey(
                            keys,
                            hold_ms=hold_ms,
                            abort_check=lambda: self.safety.assert_not_aborted(),
                        )
                    finally:
                        self.safety.mark_action_end(None)
                    self.safety.record_log(category="keyboard", action="hotkey", details=details)

            try:
                await asyncio.to_thread(_exec)
            except (ControlPausedError, InputAbortedError) as exc:
                return self._error_result(f"PAUSED: {exc}")
            except ValueError as exc:
                self.safety.record_log(category="keyboard", action="hotkey", details=f"Invalid hotkey: {exc}", status="error")
                return self._error_result(str(exc))
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=details)],
                structuredContent={"ok": True, "action": "hotkey", "details": details},
                isError=False,
            )

        if name == "safety_status":
            cx, cy = get_cursor_position()
            data = {
                "safety": self.safety.get_status().model_dump(),
                "cursor": {"x": cx, "y": cy},
                "recent_logs": [entry.model_dump() for entry in self.safety.get_logs(limit=25)],
            }
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(data, indent=2))],
                structuredContent=data,
                isError=False,
            )

        if name == "safety_pause":
            reason = str(args.get("reason", "Paused by agent"))
            st = self.safety.pause(reason=reason).model_dump()
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=f"Control PAUSED: {reason}")],
                structuredContent={"safety": st},
                isError=False,
            )

        # ── App-Only Tools (Human UI ONLY) ──────────────────────────────────
        if name == "app_resume_control":
            st = self.safety.resume().model_dump()
            return types.CallToolResult(
                content=[types.TextContent(type="text", text="Control ACTIVE — armed by user")],
                structuredContent={"safety": st},
                isError=False,
            )

        if name == "app_update_safety_config":
            st = self.safety.update_config(
                failsafe_enabled=args.get("failsafe_enabled"),
                corner_failsafe_enabled=args.get("corner_failsafe_enabled"),
            ).model_dump()
            return types.CallToolResult(
                content=[types.TextContent(type="text", text="Safety config updated")],
                structuredContent={"safety": st},
                isError=False,
            )

        if name == "app_clear_logs":
            self.safety.clear_logs()
            return types.CallToolResult(
                content=[types.TextContent(type="text", text="Action log cleared")],
                structuredContent={"ok": True, "logs": []},
                isError=False,
            )

        if name == "app_toggle_vdd":
            enable = bool(args["enabled"])
            inst_id = args.get("instance_id")
            try:
                dev = await asyncio.to_thread(set_vdd_enabled, enable, instance_id=inst_id)
            except (ValueError, RuntimeError) as exc:
                self.safety.record_log(category="system", action="vdd_toggle", details=str(exc), status="error")
                return self._error_result(str(exc))

            verb = "Enabled" if enable else "Disabled"
            msg = f"{verb} {dev.friendly_name} ({dev.instance_id})"
            self.safety.record_log(category="system", action="vdd_toggle", details=msg, status="ok")
            snap = await asyncio.to_thread(self._build_panel_snapshot, None, refresh_vdd=True)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=msg)],
                structuredContent=snap,
                isError=False,
            )

        if name == "app_set_virtual_resolution":
            monitor_id = int(args["monitor_id"])
            width = int(args["width"])
            height = int(args["height"])
            try:
                mon = await asyncio.to_thread(self.capture.get_monitor, monitor_id)
                await asyncio.to_thread(set_virtual_monitor_resolution, mon, width, height)
            except (KeyError, ValueError, RuntimeError) as exc:
                self.safety.record_log(category="system", action="vdd_resolution", details=str(exc), status="error")
                return self._error_result(str(exc))

            msg = f"Set Virtual Monitor #{monitor_id} resolution to {width}x{height}"
            self.safety.record_log(category="system", action="vdd_resolution", details=msg, monitor_id=monitor_id, status="ok")
            snap = await asyncio.to_thread(self._build_panel_snapshot, monitor_id, refresh_vdd=True)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=msg)],
                structuredContent=snap,
                isError=False,
            )

        if name == "app_get_live_frame":
            monitor_id = int(args.get("monitor_id", self.selected_monitor_id))
            quality = int(args.get("quality", 65))
            max_width = int(args.get("max_width", 960))

            def _fetch() -> dict[str, Any]:
                snap = self._build_panel_snapshot(monitor_id, refresh_vdd=False)
                active_id = snap["selected_monitor_id"]
                mon = self.capture.get_monitor(active_id)
                unavailable = False
                try:
                    raw, _ctype, _m = self.capture.capture_bytes(
                        monitor_id=active_id,
                        fmt="jpeg",
                        quality=quality,
                        grid=False,
                        max_width=max_width,
                    )
                except RuntimeError as exc:
                    unavailable = True
                    raw = self.capture._render_unavailable_frame(mon, str(exc), fmt="jpeg", quality=quality)

                snap["frame_jpeg_b64"] = base64.b64encode(raw).decode("ascii")
                snap["capture_unavailable"] = unavailable
                return snap

            try:
                data = await asyncio.to_thread(_fetch)
            except KeyError as exc:
                return self._error_result(str(exc))

            return types.CallToolResult(
                content=[types.TextContent(type="text", text="Live frame updated")],
                structuredContent=data,
                isError=False,
            )

        return self._error_result(f"Unknown tool: {name}")


def create_mcp_server(controller: PCControlBridgeMCP | None = None) -> tuple[Server, PCControlBridgeMCP]:
    """Build the configured MCP lowlevel Server and its controller."""
    ctrl = controller or PCControlBridgeMCP()
    server = Server("pc-control-bridge", version=__version__)
    tools = _build_tool_definitions()

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return tools

    @server.list_resources()
    async def list_resources() -> list[types.Resource]:
        return [
            types.Resource(
                uri=AnyUrl(APP_URI),
                name="PC Control Bridge UI",
                title="PC Control Bridge Side-Pane App",
                description="Interactive live monitor preview, Kill Switch, controls, and action log.",
                mimeType=APP_MIME_TYPE,
                _meta={"ui": {"prefersBorder": False}},
            )
        ]

    @server.read_resource()
    async def read_resource(uri: AnyUrl) -> list[ReadResourceContents]:
        if str(uri) != APP_URI:
            raise ValueError(f"Unknown resource URI: {uri}")
        return [
            ReadResourceContents(
                content=ctrl.read_app_html(),
                mime_type=APP_MIME_TYPE,
                meta={"ui": {"prefersBorder": False}},
            )
        ]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        return await ctrl.handle_tool(name, arguments or {})

    return server, ctrl


async def _run_stdio() -> None:
    server, ctrl = create_mcp_server()
    loop = asyncio.get_running_loop()
    ctrl.start(loop=loop)
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                server.create_initialization_options(),
            )
    finally:
        ctrl.stop()


def main() -> None:
    asyncio.run(_run_stdio())


if __name__ == "__main__":
    main()
