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
from app.batch import execute_batch_steps
from app.capture import (
    ScreenCaptureService,
    TURBO_MAX_WIDTH,
    TURBO_QUALITY,
    get_cursor_position,
    get_virtual_desktop_bounds,
    monitor_to_virtual,
)
from app.game_profiles import GameProfileStore
from app.input_win32 import InputAbortedError, Win32InputController
from app.macros import MacroStore
from app.models import BatchStep, GameProfile, MacroSaveRequest
from app.overlay import VisualOverlay
from app.rules_store import RulesStore
from app.safety import ControlPausedError, SafetyController
from app.uia_ocr import fast_observe, inspect_ui_tree, ocr_image_bytes
from app.vdd import get_vdd_status, set_vdd_enabled, set_virtual_monitor_resolution
from app.windows_win32 import (
    focus_window,
    get_clipboard_text,
    get_foreground_window_info,
    get_visible_windows_on_monitor,
    launch_app_on_monitor,
    list_windows,
    move_window_to_monitor,
    set_clipboard_text,
)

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
            title="Capture Monitor Screenshot (Full or Zoomed Crop)",
            description=(
                "Capture a screenshot of the selected Windows monitor (or zoomed sub-region via region) "
                "and return it as an image. Enable grid=true to overlay true monitor-local physical pixel coordinates."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "grid": {"type": "boolean", "default": True},
                    "quality": {"type": "integer", "minimum": 25, "maximum": 95, "default": 80},
                    "max_width": {"type": "integer", "minimum": 320, "maximum": 3840, "default": 1280},
                    "turbo": {"type": "boolean", "description": "Optional low-latency Turbo override (768px, q=55). Defaults to panel Turbo Mode toggle."},
                    "frames": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 4,
                        "default": 1,
                        "description": "Set frames=2..4 to stitch a Motion Strip (shows motion & velocity in 1 image!).",
                    },
                    "frame_interval_ms": {
                        "type": "integer",
                        "minimum": 50,
                        "maximum": 1000,
                        "default": 200,
                        "description": "Delay between frames when frames >= 2 (Motion Strip mode).",
                    },
                    "region": {
                        "type": "object",
                        "description": "Optional zoom crop in monitor-local physical pixels (saves tokens & increases clarity).",
                        "required": ["x", "y", "width", "height"],
                        "properties": {
                            "x": {"type": "integer", "minimum": 0},
                            "y": {"type": "integer", "minimum": 0},
                            "width": {"type": "integer", "minimum": 32},
                            "height": {"type": "integer", "minimum": 32},
                        },
                        "additionalProperties": False,
                    },
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="wait_for_screen_change",
            title="Wait for Screen Change",
            description=(
                "Wait until the target monitor visually changes (e.g. app finished loading) or timeout expires, "
                "then return the updated screenshot directly (saves tokens compared to polling manually)."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "timeout_s": {"type": "number", "minimum": 0.5, "maximum": 20.0, "default": 6.0},
                    "threshold": {"type": "number", "minimum": 0.2, "maximum": 50.0, "default": 2.0},
                    "grid": {"type": "boolean", "default": True},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="batch_actions",
            title="Execute Batch Mouse & Keyboard Actions",
            description=(
                "Execute a short sequence of up to 20 mouse/keyboard/wait actions in a single MCP call "
                "(e.g. click -> wait -> type + Enter), checking Kill Switch & Monitor Lock before every step."
            ),
            inputSchema={
                "type": "object",
                "required": ["steps"],
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "return_screenshot": {
                        "type": "boolean",
                        "default": False,
                        "description": "TURBO: Wait briefly for visual settle and return the updated screenshot in the same call (cuts LLM turns in half!).",
                    },
                    "settle_ms": {"type": "integer", "minimum": 40, "maximum": 2000, "default": 200},
                    "diff_crop": {"type": "boolean", "description": "Optional: crop post-action screenshot to changed region only (true monitor-local grid coords)."},
                    "grid": {"type": "boolean", "default": True},
                    "turbo": {"type": "boolean", "description": "Optional low-latency JPEG override (768px, q=55)."},
                    "steps": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 20,
                        "items": {
                            "type": "object",
                            "required": ["type"],
                            "properties": {
                                "type": {"type": "string", "enum": ["move", "click", "drag", "scroll", "type", "hotkey", "wait", "look"]},
                                "monitor_id": {"type": "integer", "minimum": 1},
                                "x": {"type": "integer", "minimum": 0},
                                "y": {"type": "integer", "minimum": 0},
                                "dx": {"type": "integer", "minimum": -4000, "maximum": 4000},
                                "dy": {"type": "integer", "minimum": -4000, "maximum": 4000},
                                "steps": {"type": "integer", "minimum": 1, "maximum": 80},
                                "start_x": {"type": "integer", "minimum": 0},
                                "start_y": {"type": "integer", "minimum": 0},
                                "end_x": {"type": "integer", "minimum": 0},
                                "end_y": {"type": "integer", "minimum": 0},
                                "button": {"type": "string", "enum": ["left", "right", "middle"]},
                                "clicks": {"type": "integer", "minimum": 1, "maximum": 3},
                                "hold_ms": {"type": "integer", "minimum": 0, "maximum": 10000},
                                "duration_ms": {"type": "integer", "minimum": 20, "maximum": 3000},
                                "delta_y": {"type": "integer", "minimum": -20, "maximum": 20},
                                "delta_x": {"type": "integer", "minimum": -20, "maximum": 20},
                                "text": {"type": "string", "maxLength": 4000},
                                "interval_ms": {"type": "integer", "minimum": 0, "maximum": 200},
                                "press_enter": {"type": "boolean"},
                                "keys": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 6},
                                "hold_keys": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
                                "use_scancode": {"type": "boolean"},
                                "wait_ms": {"type": "integer", "minimum": 10, "maximum": 5000},
                            },
                            "additionalProperties": False,
                        },
                    },
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="inspect_ui_tree",
            title="Inspect Windows UI Automation Tree",
            description=(
                "Inspect interactive UI elements (buttons, inputs, tabs, menus, coordinates) of the active "
                "or specified window via Windows UI Automation. Uses 5-10x fewer tokens than a screenshot!"
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "hwnd": {"type": "integer", "minimum": 1, "description": "Optional window HWND from list_windows (defaults to foreground window)."},
                    "query": {"type": "string", "maxLength": 120, "description": "Optional case-insensitive filter on element name or AutomationId."},
                    "max_depth": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                    "max_elements": {"type": "integer", "minimum": 1, "maximum": 200, "default": 80},
                    "interactive_only": {"type": "boolean", "default": True},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="click_ui_element",
            title="Click Windows UI Element by Name",
            description=(
                "Find a UI element by its accessible name or AutomationId using Windows UI Automation "
                "and click its exact center (zero screenshot needed). Requires control to be armed."
            ),
            inputSchema={
                "type": "object",
                "required": ["name"],
                "properties": {
                    "name": {"type": "string", "minLength": 1, "maxLength": 120},
                    "hwnd": {"type": "integer", "minimum": 1},
                    "control_type": {"type": "string", "maxLength": 40, "description": "Optional filter (e.g. Button, Edit, TabItem, MenuItem)."},
                    "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
                    "clicks": {"type": "integer", "minimum": 1, "maximum": 3, "default": 1},
                    "return_screenshot": {"type": "boolean", "default": False, "description": "TURBO: Return post-click screenshot in the same call."},
                    "settle_ms": {"type": "integer", "minimum": 40, "maximum": 2000, "default": 200},
                    "diff_crop": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="fast_observe",
            title="Turbo Parallel UIA + Offline OCR Observer",
            description=(
                "TURBO ZERO-IMAGE PERCEPTION: Run Windows UI Automation + offline WinRT OCR concurrently "
                "on 2 local threads (~180ms) and return compact JSON clickable coordinates without image tokens."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "hwnd": {"type": "integer", "minimum": 1},
                    "query": {"type": "string", "maxLength": 120},
                    "max_elements": {"type": "integer", "minimum": 5, "maximum": 150, "default": 45},
                    "max_matches": {"type": "integer", "minimum": 5, "maximum": 150, "default": 40},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="find_text_on_screen",
            title="Offline Native Windows OCR Text Search",
            description=(
                "Run offline Windows 10/11 native OCR on a monitor or cropped region to locate text and "
                "return exact monitor-local click coordinates (center_x, center_y) without returning an image."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "query": {"type": "string", "maxLength": 160, "description": "Optional word or multi-word phrase to search for (case-insensitive)."},
                    "region": {
                        "type": "object",
                        "required": ["x", "y", "width", "height"],
                        "properties": {
                            "x": {"type": "integer", "minimum": 0},
                            "y": {"type": "integer", "minimum": 0},
                            "width": {"type": "integer", "minimum": 32},
                            "height": {"type": "integer", "minimum": 32},
                        },
                        "additionalProperties": False,
                    },
                    "max_matches": {"type": "integer", "minimum": 1, "maximum": 200, "default": 60},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="launch_app_on_monitor",
            title="Launch App or URL Directly on Target Monitor",
            description=(
                "Safely launch a Windows app, .exe/.lnk shortcut, or https:///steam:// URL, wait for its window, "
                "and automatically move + maximize it onto the chosen monitor (e.g. your Virtual Display)."
            ),
            inputSchema={
                "type": "object",
                "required": ["target"],
                "properties": {
                    "target": {"type": "string", "minLength": 1, "maxLength": 500},
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "maximize": {"type": "boolean", "default": True},
                    "timeout_s": {"type": "number", "minimum": 1.0, "maximum": 25.0, "default": 10.0},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="list_macros",
            title="List Saved Zero-Token Macros",
            description="List all saved reusable action macros (replayable with run_macro using zero vision tokens).",
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
        ),
        types.Tool(
            name="run_macro",
            title="Replay Saved Macro",
            description="Replay a saved macro by name with zero vision tokens (checks Kill Switch & Monitor Lock before every step).",
            inputSchema={
                "type": "object",
                "required": ["name"],
                "properties": {
                    "name": {"type": "string", "minLength": 1, "maxLength": 80},
                    "monitor_id": {"type": "integer", "minimum": 1},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="list_windows",
            title="List Open Windows",
            description="List visible top-level Windows apps (hwnd, title, process_name, monitor_id, minimized/maximized).",
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
        ),
        types.Tool(
            name="focus_window",
            title="Focus Window",
            description="Restore and focus a top-level Windows window by HWND (requires control armed).",
            inputSchema={
                "type": "object",
                "required": ["hwnd"],
                "properties": {"hwnd": {"type": "integer", "minimum": 1}},
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="move_window_to_monitor",
            title="Move Window to Monitor",
            description="Move an open window (e.g. Steam, Notepad, Chrome) directly onto a target monitor such as your Virtual Display.",
            inputSchema={
                "type": "object",
                "required": ["hwnd", "monitor_id"],
                "properties": {
                    "hwnd": {"type": "integer", "minimum": 1},
                    "monitor_id": {"type": "integer", "minimum": 1},
                    "maximize": {"type": "boolean", "default": True},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="clipboard_get",
            title="Read Windows Clipboard (Opt-In)",
            description="Read Unicode text from the Windows clipboard. Blocked unless the user enabled Clipboard opt-in AND armed control.",
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
        ),
        types.Tool(
            name="clipboard_set",
            title="Write Windows Clipboard (Opt-In)",
            description="Write Unicode text to the Windows clipboard for instant pasting. Blocked unless Clipboard opt-in is enabled AND control is armed.",
            inputSchema={
                "type": "object",
                "required": ["text"],
                "properties": {"text": {"type": "string", "maxLength": 16000}},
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
            name="mouse_look",
            title="3D Camera Relative Look (+ Hold Keys Combo)",
            description=(
                "Send smooth RELATIVE Win32 mouse movement (dx, dy) for 3D camera rotation in games "
                "(Minecraft, FPS, TPS). Optionally hold keys simultaneously (e.g. hold_keys=['z', 'shift']) "
                "and return the updated post-turn screenshot in the same call."
            ),
            inputSchema={
                "type": "object",
                "required": ["dx", "dy"],
                "properties": {
                    "dx": {"type": "integer", "minimum": -4000, "maximum": 4000, "description": "Horizontal delta (+right, -left)."},
                    "dy": {"type": "integer", "minimum": -4000, "maximum": 4000, "description": "Vertical delta (+down, -up)."},
                    "steps": {"type": "integer", "minimum": 1, "maximum": 80, "default": 12},
                    "duration_ms": {"type": "integer", "minimum": 10, "maximum": 2000, "default": 140},
                    "hold_keys": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
                    "use_scancode": {"type": "boolean", "default": False},
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "return_screenshot": {"type": "boolean", "default": False},
                    "settle_ms": {"type": "integer", "minimum": 40, "maximum": 2000, "default": 150},
                    "grid": {"type": "boolean", "default": True},
                    "turbo": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="watch_and_trigger",
            title="30 FPS Zero-Token Local Reflex Watcher",
            description=(
                "Monitor a screen sub-region locally at ~30 FPS (0 LLM tokens!) for visual 'change', "
                "'color_match', or 'color_absent' and immediately fire mouse/keyboard actions in ~30ms "
                "(ideal for Minecraft fishing splash, Accept Match buttons, or HUD alerts)."
            ),
            inputSchema={
                "type": "object",
                "required": ["region", "actions"],
                "properties": {
                    "monitor_id": {"type": "integer", "minimum": 1, "default": 1},
                    "region": {
                        "type": "object",
                        "required": ["x", "y", "width", "height"],
                        "properties": {
                            "x": {"type": "integer", "minimum": 0},
                            "y": {"type": "integer", "minimum": 0},
                            "width": {"type": "integer", "minimum": 16},
                            "height": {"type": "integer", "minimum": 16},
                        },
                        "additionalProperties": False,
                    },
                    "condition": {"type": "string", "enum": ["change", "color_match", "color_absent"], "default": "change"},
                    "threshold": {"type": "number", "minimum": 0.5, "maximum": 100.0, "default": 4.0},
                    "target_rgb": {"type": "array", "items": {"type": "integer", "minimum": 0, "maximum": 255}, "minItems": 3, "maxItems": 3},
                    "color_tolerance": {"type": "integer", "minimum": 5, "maximum": 150, "default": 35},
                    "timeout_s": {"type": "number", "minimum": 0.5, "maximum": 30.0, "default": 10.0},
                    "poll_ms": {"type": "integer", "minimum": 20, "maximum": 500, "default": 33},
                    "actions": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"type": "object"}},
                    "return_screenshot": {"type": "boolean", "default": False},
                    "turbo": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
        ),
        types.Tool(
            name="game_profile",
            title="Game Profiles (Auto-Detect Keybinds & UI Coords)",
            description=(
                "Auto-detect or manage per-game profiles (AZERTY keybinds, ScanCode mode, known UI coordinates, "
                "tips — includes built-in Minecraft Java AZERTY, FPS/TPS AZERTY, and Steam profiles)."
            ),
            inputSchema={
                "type": "object",
                "required": ["action"],
                "properties": {
                    "action": {"type": "string", "enum": ["detect", "list", "get", "save", "delete"]},
                    "monitor_id": {"type": "integer", "minimum": 1},
                    "name": {"type": "string", "maxLength": 64},
                    "process_name": {"type": "string", "maxLength": 120},
                    "profile": {"type": "object", "description": "GameProfile object when action='save'."},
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
                    "return_screenshot": {"type": "boolean", "default": False, "description": "TURBO: Smart-settle and return updated screenshot in the same call (2x faster)."},
                    "settle_ms": {"type": "integer", "minimum": 40, "maximum": 2000, "default": 200},
                    "diff_crop": {"type": "boolean"},
                    "grid": {"type": "boolean", "default": True},
                    "turbo": {"type": "boolean"},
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
                    "use_scancode": {"type": "boolean", "default": False, "description": "Send raw hardware ScanCode (KEYEVENTF_SCANCODE) for DirectInput/Unreal/Unity games."},
                    "monitor_id": {"type": "integer", "minimum": 1, "description": "Monitor ID used when return_screenshot=true."},
                    "return_screenshot": {"type": "boolean", "default": False, "description": "TURBO: Smart-settle and return updated screenshot in the same call."},
                    "settle_ms": {"type": "integer", "minimum": 40, "maximum": 2000, "default": 200},
                    "diff_crop": {"type": "boolean"},
                    "grid": {"type": "boolean", "default": True},
                    "turbo": {"type": "boolean"},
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
            name="app_panel_action",
            title="Side-Pane Admin Action (UI Only)",
            description=(
                "Consolidated human-only side-pane UI action dispatcher: update_safety_config, "
                "move_window, clear_logs, export_logs, recorder, toggle_vdd, or set_virtual_resolution. "
                "Callable ONLY by the human inside the MCP App UI."
            ),
            inputSchema={
                "type": "object",
                "required": ["action"],
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "update_safety_config",
                            "move_window",
                            "clear_logs",
                            "export_logs",
                            "recorder",
                            "toggle_vdd",
                            "set_virtual_resolution",
                            "rules",
                        ],
                    },
                    "failsafe_enabled": {"type": "boolean"},
                    "corner_failsafe_enabled": {"type": "boolean"},
                    "locked_monitor_id": {"type": "integer", "minimum": 0},
                    "clipboard_enabled": {"type": "boolean"},
                    "privacy_shield_enabled": {"type": "boolean"},
                    "blocked_apps": {"type": "array", "items": {"type": "string"}, "maxItems": 50},
                    "overlay_enabled": {"type": "boolean"},
                    "overlay_monitor_id": {"type": "integer", "minimum": 1},
                    "turbo_mode": {"type": "boolean"},
                    "turbo_diff_crop": {"type": "boolean"},
                    "action_backend": {"type": "string", "enum": ["auto", "pc_control_bridge", "deskdive"]},
                    "hwnd": {"type": "integer", "minimum": 1},
                    "monitor_id": {"type": "integer", "minimum": 1},
                    "maximize": {"type": "boolean"},
                    "format": {"type": "string", "enum": ["markdown", "json"]},
                    "recorder_op": {"type": "string", "enum": ["start", "stop", "clear", "save", "delete", "run"]},
                    "name": {"type": "string", "maxLength": 80},
                    "description": {"type": "string", "maxLength": 240},
                    "enabled": {"type": "boolean"},
                    "instance_id": {"type": "string"},
                    "width": {"type": "integer", "minimum": 640, "maximum": 7680},
                    "height": {"type": "integer", "minimum": 480, "maximum": 4320},
                    "rules_op": {"type": "string", "enum": ["toggle", "update", "add", "delete", "reset"]},
                    "rule_id": {"type": "string", "maxLength": 64},
                    "title": {"type": "string", "maxLength": 100},
                    "text": {"type": "string", "maxLength": 400},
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
        macro_store: MacroStore | None = None,
        rules_store: RulesStore | None = None,
        game_profile_store: GameProfileStore | None = None,
        overlay_controller: VisualOverlay | None = None,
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
        self.macros = macro_store or MacroStore()
        default_agents_md = (_PLUGIN_DIR / "rules" / "AGENTS.md") if (_PLUGIN_DIR / "plugin.json").exists() else None
        self.rules = rules_store or RulesStore(agents_md_path=default_agents_md)
        self.game_profiles = game_profile_store or GameProfileStore()
        self.overlay = overlay_controller or VisualOverlay(allow_win32_window=enable_background_watchers)
        self.app_html_path = app_html_path or _default_app_html_path()
        self.selected_monitor_id: int = 1
        self._vdd_cache: dict[str, Any] | None = None
        self._vdd_cache_ts: float = 0.0

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self.safety.start(loop=loop)

    def stop(self) -> None:
        self.overlay.stop()
        self.safety.stop()

    def _sync_overlay(self, monitor_id: int | None = None) -> None:
        st = self.safety.get_status()
        target_id = monitor_id or st.locked_monitor_id or self.selected_monitor_id
        mon = None
        try:
            mons = self.capture.list_monitors()
            mon = next((m for m in mons if m.id == target_id), None)
            if mon is None and mons:
                mon = mons[0]
        except Exception:
            mon = None
        self.overlay.set_enabled(st.overlay_enabled, monitor=mon, paused=st.paused)

    def _check_privacy_shield_input(self, monitor_id: int | None, action: str) -> None:
        st = self.safety.get_status()
        if not st.privacy_shield_enabled:
            return
        try:
            mons = self.capture.list_monitors()
            fg = get_foreground_window_info(mons)
        except Exception:
            return
        if fg is not None:
            self.safety.assert_window_not_shielded(
                fg.process_name,
                fg.title,
                category="safety",
                action=action,
                monitor_id=monitor_id,
            )

    def _check_privacy_shield_monitor(self, monitor_id: int, action: str) -> None:
        st = self.safety.get_status()
        if not st.privacy_shield_enabled:
            return
        try:
            mons = self.capture.list_monitors()
            vis = get_visible_windows_on_monitor(mons, monitor_id)
        except Exception:
            return
        for win in vis:
            self.safety.assert_window_not_shielded(
                win.process_name,
                win.title,
                category="safety",
                action=action,
                monitor_id=monitor_id,
            )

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
            "rules": [r.model_dump() for r in self.rules.list_rules()],
            "active_rules": [{"id": r.id, "title": r.title, "text": r.text} for r in self.rules.active_rules()],
            "macros": [m.model_dump() for m in self.macros.list_macros()],
            "recorder": self.macros.get_recorder_status().model_dump(),
            "cursor": {"x": cx, "y": cy},
            "logs": [entry.model_dump() for entry in self.safety.get_logs(limit=80)],
        }

    def _error_result(self, message: str, *, structured: dict[str, Any] | None = None) -> types.CallToolResult:
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=message)],
            structuredContent=structured or {"ok": False, "error": message},
            isError=True,
        )

    def _safe_grab_before_pil(self, monitor_id: int) -> Any:
        try:
            img, _mon, _reg = self.capture.capture_pil(monitor_id=monitor_id)
            return img
        except Exception:
            return None

    async def _attach_post_action_screenshot(
        self,
        text: str,
        structured: dict[str, Any],
        *,
        monitor_id: int,
        args: dict[str, Any],
        before_img: Any = None,
    ) -> types.CallToolResult:
        if not bool(args.get("return_screenshot", False)):
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=text)],
                structuredContent=structured,
                isError=False,
            )

        st = self.safety.get_status()
        use_turbo = st.turbo_mode if args.get("turbo") is None else bool(args.get("turbo"))
        use_diff_crop = st.turbo_diff_crop if args.get("diff_crop") is None else bool(args.get("diff_crop"))
        settle_ms = int(args.get("settle_ms", 200))
        grid = bool(args.get("grid", True))

        def _capture_post() -> tuple[bytes, str, Any, dict[str, Any]]:
            self._check_privacy_shield_monitor(monitor_id, "screenshot")
            return self.capture.capture_after_action(
                monitor_id=monitor_id,
                before_img=before_img,
                settle_ms=settle_ms,
                turbo=use_turbo,
                diff_crop=use_diff_crop,
                grid=grid,
            )

        try:
            raw_bytes, mime_type, _mon, cap_meta = await asyncio.to_thread(_capture_post)
        except ControlPausedError as exc:
            structured["screenshot_blocked"] = str(exc)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=f"{text} [Post-action screenshot blocked: {exc}]")],
                structuredContent=structured,
                isError=False,
            )
        except Exception as exc:
            structured["screenshot_error"] = str(exc)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=f"{text} [Post-action screenshot unavailable: {exc}]")],
                structuredContent=structured,
                isError=False,
            )

        b64 = base64.b64encode(raw_bytes).decode("ascii")
        structured["screenshot"] = cap_meta
        crop_note = f", diff-crop {cap_meta['region']}" if cap_meta.get("diff_cropped") else ""
        turbo_note = " [TURBO]" if cap_meta.get("turbo") else ""
        note = (
            f"{text} | Post-action frame{turbo_note} ({cap_meta['elapsed_ms']}ms, "
            f"changed={cap_meta['changed']}{crop_note})."
        )
        return types.CallToolResult(
            content=[
                types.ImageContent(type="image", data=b64, mimeType=mime_type),
                types.TextContent(type="text", text=note),
            ],
            structuredContent=structured,
            isError=False,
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
            st = self.safety.get_status()
            use_turbo = st.turbo_mode if args.get("turbo") is None else bool(args.get("turbo"))
            req_quality = int(args.get("quality", 80))
            req_max_width = int(args.get("max_width", 1280))
            quality = min(req_quality, TURBO_QUALITY) if use_turbo else req_quality
            max_width = min(req_max_width, TURBO_MAX_WIDTH) if use_turbo else req_max_width
            frames = int(args.get("frames", 1))
            frame_interval_ms = int(args.get("frame_interval_ms", 200))
            region_arg = args.get("region")
            region: tuple[int, int, int, int] | None = None
            if isinstance(region_arg, dict):
                region = (
                    int(region_arg["x"]),
                    int(region_arg["y"]),
                    int(region_arg["width"]),
                    int(region_arg["height"]),
                )

            if frames >= 2:
                try:
                    await asyncio.to_thread(self._check_privacy_shield_monitor, monitor_id, "motion_strip")
                    raw_bytes, mime_type, mon, timestamps = await asyncio.to_thread(
                        self.capture.capture_motion_strip_bytes,
                        monitor_id=monitor_id,
                        frames=frames,
                        interval_ms=frame_interval_ms,
                        quality=min(quality, 65),
                        max_width=max(max_width, 960),
                        grid=grid,
                        region=region,
                    )
                except ControlPausedError as exc:
                    return self._error_result(f"PRIVACY SHIELD: {exc}")
                except (KeyError, ValueError, RuntimeError) as exc:
                    return self._error_result(str(exc))

                b64 = base64.b64encode(raw_bytes).decode("ascii")
                note = (
                    f"Captured {len(timestamps)}-frame Motion Strip on Monitor #{mon.id} "
                    f"(timestamps: {timestamps}ms, native {mon.width}x{mon.height})."
                )
                return types.CallToolResult(
                    content=[
                        types.ImageContent(type="image", data=b64, mimeType=mime_type),
                        types.TextContent(type="text", text=note),
                    ],
                    structuredContent={
                        "monitor_id": mon.id,
                        "motion_strip": True,
                        "frames": len(timestamps),
                        "timestamps_ms": timestamps,
                    },
                    isError=False,
                )

            def _grab() -> tuple[bytes, str, Any, bool]:
                self._check_privacy_shield_monitor(monitor_id, "screenshot")
                mon = self.capture.get_monitor(monitor_id)
                kwargs: dict[str, Any] = {
                    "monitor_id": monitor_id,
                    "fmt": "jpeg",
                    "quality": quality,
                    "grid": grid,
                    "max_width": max_width,
                }
                if region is not None:
                    kwargs["region"] = region
                try:
                    raw, ctype, m = self.capture.capture_bytes(**kwargs)
                    return raw, ctype, m, False
                except RuntimeError as exc:
                    fallback = self.capture._render_unavailable_frame(mon, str(exc), fmt="jpeg", quality=quality)
                    return fallback, "image/jpeg", mon, True

            try:
                raw_bytes, mime_type, mon, unavailable = await asyncio.to_thread(_grab)
            except ControlPausedError as exc:
                return self._error_result(f"PRIVACY SHIELD: {exc}")
            except (KeyError, ValueError) as exc:
                return self._error_result(str(exc))

            b64 = base64.b64encode(raw_bytes).decode("ascii")
            meta_info = {
                "monitor_id": mon.id,
                "name": mon.name,
                "native_width": mon.width,
                "native_height": mon.height,
                "scale_percent": mon.scale_percent,
                "grid": grid,
                "turbo": use_turbo,
                "region": region_arg,
                "capture_unavailable": unavailable,
            }
            region_note = (
                f" [ZOOMED CROP x={region[0]}..{region[0]+region[2]-1}, y={region[1]}..{region[1]+region[3]-1}]"
                if region
                else ""
            )
            turbo_tag = " [TURBO 768px/q55]" if use_turbo else ""
            note = (
                f"Captured Monitor #{mon.id} ({mon.name}, native {mon.width}x{mon.height}, "
                f"{mon.scale_percent}% DPI, grid={'on' if grid else 'off'}){turbo_tag}{region_note}. "
                f"Coordinates remain in true monitor-local pixels 0..{mon.width - 1} x 0..{mon.height - 1}."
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

        if name == "wait_for_screen_change":
            monitor_id = int(args.get("monitor_id", self.selected_monitor_id))
            timeout_s = float(args.get("timeout_s", 6.0))
            threshold = float(args.get("threshold", 2.0))
            grid = bool(args.get("grid", True))
            try:
                changed, elapsed_ms, diff_score = await asyncio.to_thread(
                    self.capture.wait_for_screen_change,
                    monitor_id=monitor_id,
                    timeout_s=timeout_s,
                    threshold=threshold,
                )
                raw_bytes, mime_type, mon = await asyncio.to_thread(
                    self.capture.capture_bytes,
                    monitor_id=monitor_id,
                    fmt="jpeg",
                    quality=80,
                    grid=grid,
                    max_width=1280,
                )
            except (KeyError, ValueError, RuntimeError) as exc:
                return self._error_result(str(exc))

            b64 = base64.b64encode(raw_bytes).decode("ascii")
            status_txt = (
                f"Screen changed on Monitor #{monitor_id} after {elapsed_ms}ms (diff={diff_score})."
                if changed
                else f"No visual change detected on Monitor #{monitor_id} within {elapsed_ms}ms (diff={diff_score})."
            )
            return types.CallToolResult(
                content=[
                    types.ImageContent(type="image", data=b64, mimeType=mime_type),
                    types.TextContent(type="text", text=status_txt),
                ],
                structuredContent={
                    "changed": changed,
                    "elapsed_ms": elapsed_ms,
                    "diff_score": diff_score,
                    "monitor_id": mon.id,
                },
                isError=False,
            )

        if name == "batch_actions":
            default_mon = int(args.get("monitor_id", self.selected_monitor_id))
            before_img = (
                await asyncio.to_thread(self._safe_grab_before_pil, default_mon)
                if bool(args.get("return_screenshot", False))
                else None
            )
            try:
                parsed_steps = [BatchStep.model_validate(s) for s in args["steps"]]
                executed_details = await asyncio.to_thread(
                    execute_batch_steps,
                    steps=parsed_steps,
                    default_monitor_id=default_mon,
                    capture=self.capture,
                    win_input=self.win_input,
                    safety=self.safety,
                    on_click=self.overlay.notify_click,
                    privacy_check=self._check_privacy_shield_input,
                )
            except (ControlPausedError, InputAbortedError) as exc:
                return self._error_result(f"PAUSED: {exc}")
            except (KeyError, ValueError) as exc:
                return self._error_result(str(exc))

            return await self._attach_post_action_screenshot(
                f"Executed {len(executed_details)} batch step(s): " + " -> ".join(executed_details),
                {"ok": True, "executed": len(executed_details), "details": executed_details},
                monitor_id=default_mon,
                args=args,
                before_img=before_img,
            )

        if name == "inspect_ui_tree":
            hwnd = int(args["hwnd"]) if args.get("hwnd") else None
            query = args.get("query")
            max_depth = int(args.get("max_depth", 5))
            max_elements = int(args.get("max_elements", 80))
            interactive_only = bool(args.get("interactive_only", True))
            try:
                monitors = await asyncio.to_thread(self.capture.list_monitors)
                tree = await asyncio.to_thread(
                    inspect_ui_tree,
                    monitors,
                    hwnd=hwnd,
                    query=query,
                    max_depth=max_depth,
                    max_elements=max_elements,
                    interactive_only=interactive_only,
                )
            except RuntimeError as exc:
                return self._error_result(str(exc))
            data = tree.model_dump()
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(data, indent=2))],
                structuredContent=data,
                isError=False,
            )

        if name == "click_ui_element":
            target_name = str(args["name"])
            hwnd = int(args["hwnd"]) if args.get("hwnd") else None
            control_type = args.get("control_type")
            button = str(args.get("button", "left"))
            clicks = int(args.get("clicks", 1))
            try:
                monitors = await asyncio.to_thread(self.capture.list_monitors)
                tree = await asyncio.to_thread(
                    inspect_ui_tree,
                    monitors,
                    hwnd=hwnd,
                    query=target_name,
                    max_depth=6,
                    max_elements=40,
                    interactive_only=False,
                )
            except RuntimeError as exc:
                return self._error_result(str(exc))

            candidates = [
                el for el in tree.elements
                if el.monitor_id is not None and el.x is not None and el.y is not None
                and (not control_type or el.control_type.lower() == str(control_type).lower())
            ]
            if not candidates:
                return self._error_result(f"No UI element matching '{target_name}' found.")
            needle = target_name.strip().lower()
            candidates.sort(key=lambda e: (0 if e.name.lower() == needle else 1, 0 if e.is_enabled else 1))
            el = candidates[0]
            try:
                abs_x, abs_y = self._resolve_target(int(el.monitor_id), int(el.x), int(el.y))
            except (KeyError, ValueError) as exc:
                return self._error_result(str(exc))

            details = f"Click UI [{el.control_type}] '{el.name}' at ({el.x}, {el.y}) on monitor {el.monitor_id}"

            def _exec_ui_click() -> None:
                with self.safety.input_lock:
                    self.safety.assert_allowed("mouse", "ui_click", details, monitor_id=el.monitor_id)
                    self._check_privacy_shield_input(el.monitor_id, "ui_click")
                    self.safety.mark_action_start()
                    try:
                        self.overlay.notify_click(abs_x, abs_y)
                        self.win_input.click(
                            abs_x,
                            abs_y,
                            button=button,
                            clicks=clicks,
                            abort_check=lambda: self.safety.assert_not_aborted(),
                        )
                    finally:
                        self.safety.mark_action_end((abs_x, abs_y))
                    self.safety.record_log(category="mouse", action="ui_click", details=details, monitor_id=el.monitor_id)

            try:
                before_img = (
                    await asyncio.to_thread(self._safe_grab_before_pil, int(el.monitor_id))
                    if bool(args.get("return_screenshot", False))
                    else None
                )
                await asyncio.to_thread(_exec_ui_click)
            except (ControlPausedError, InputAbortedError) as exc:
                return self._error_result(f"PAUSED: {exc}")
            return await self._attach_post_action_screenshot(
                details,
                {"ok": True, "element": el.model_dump(), "details": details},
                monitor_id=int(el.monitor_id),
                args=args,
                before_img=before_img,
            )

        if name == "fast_observe":
            monitor_id = int(args.get("monitor_id", self.selected_monitor_id))
            hwnd = int(args["hwnd"]) if args.get("hwnd") else None
            query = args.get("query")
            max_elements = int(args.get("max_elements", 45))
            max_matches = int(args.get("max_matches", 40))
            try:
                await asyncio.to_thread(self._check_privacy_shield_monitor, monitor_id, "fast_observe")
                monitors = await asyncio.to_thread(self.capture.list_monitors)
                obs = await asyncio.to_thread(
                    fast_observe,
                    monitors,
                    self.capture,
                    monitor_id=monitor_id,
                    hwnd=hwnd,
                    query=query,
                    max_elements=max_elements,
                    max_matches=max_matches,
                )
            except ControlPausedError as exc:
                return self._error_result(f"PRIVACY SHIELD: {exc}")
            except (KeyError, ValueError, RuntimeError) as exc:
                return self._error_result(str(exc))
            data = obs.model_dump()
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(data, indent=2))],
                structuredContent=data,
                isError=False,
            )

        if name == "find_text_on_screen":
            monitor_id = int(args.get("monitor_id", self.selected_monitor_id))
            query = args.get("query")
            max_matches = int(args.get("max_matches", 60))
            region_arg = args.get("region")
            region: tuple[int, int, int, int] | None = None
            offset_x, offset_y = 0, 0
            if isinstance(region_arg, dict):
                region = (
                    int(region_arg["x"]),
                    int(region_arg["y"]),
                    int(region_arg["width"]),
                    int(region_arg["height"]),
                )
                offset_x, offset_y = region[0], region[1]

            try:
                await asyncio.to_thread(self._check_privacy_shield_monitor, monitor_id, "ocr")
                kwargs = {"monitor_id": monitor_id, "fmt": "png", "grid": False, "max_width": None}
                if region is not None:
                    kwargs["region"] = region
                raw_bytes, _ctype, _mon = await asyncio.to_thread(self.capture.capture_bytes, **kwargs)
                ocr_res = await asyncio.to_thread(
                    ocr_image_bytes,
                    raw_bytes,
                    monitor_id=monitor_id,
                    query=query,
                    offset_x=offset_x,
                    offset_y=offset_y,
                    max_matches=max_matches,
                )
            except ControlPausedError as exc:
                return self._error_result(f"PRIVACY SHIELD: {exc}")
            except (KeyError, ValueError, RuntimeError) as exc:
                return self._error_result(str(exc))

            data = ocr_res.model_dump()
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(data, indent=2))],
                structuredContent=data,
                isError=False,
            )

        if name == "launch_app_on_monitor":
            target = str(args["target"])
            monitor_id = int(args.get("monitor_id", self.selected_monitor_id))
            maximize = bool(args.get("maximize", True))
            timeout_s = float(args.get("timeout_s", 10.0))
            details = f"Launch '{target}' on monitor {monitor_id}"
            try:
                self.safety.assert_allowed("system", "launch_app", details, monitor_id=monitor_id)
                self.safety.assert_window_not_shielded(target, target, category="system", action="launch_app", monitor_id=monitor_id)
                monitors = await asyncio.to_thread(self.capture.list_monitors)
                mon = await asyncio.to_thread(self.capture.get_monitor, monitor_id)
                res = await asyncio.to_thread(
                    launch_app_on_monitor,
                    target,
                    mon,
                    monitors,
                    maximize=maximize,
                    timeout_s=timeout_s,
                    abort_check=lambda: self.safety.assert_not_aborted(),
                )
            except (ControlPausedError, InputAbortedError) as exc:
                return self._error_result(f"PAUSED: {exc}")
            except (KeyError, ValueError, RuntimeError) as exc:
                return self._error_result(str(exc))
            self.safety.record_log(category="system", action="launch_app", details=res.details, monitor_id=monitor_id)
            data = res.model_dump()
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=res.details)],
                structuredContent=data,
                isError=False,
            )

        if name == "list_macros":
            macros_list = [m.model_dump() for m in self.macros.list_macros()]
            data = {"macros": macros_list}
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(data, indent=2))],
                structuredContent=data,
                isError=False,
            )

        if name == "run_macro":
            macro_name = str(args["name"])
            try:
                macro = self.macros.get_macro(macro_name)
            except KeyError as exc:
                return self._error_result(str(exc))
            mon_id = int(args["monitor_id"]) if args.get("monitor_id") else macro.default_monitor_id
            try:
                executed_details = await asyncio.to_thread(
                    execute_batch_steps,
                    steps=macro.steps,
                    default_monitor_id=mon_id,
                    capture=self.capture,
                    win_input=self.win_input,
                    safety=self.safety,
                    on_click=self.overlay.notify_click,
                    privacy_check=self._check_privacy_shield_input,
                )
            except (ControlPausedError, InputAbortedError) as exc:
                return self._error_result(f"PAUSED: {exc}")
            except (KeyError, ValueError) as exc:
                return self._error_result(str(exc))
            msg = f"Ran macro '{macro.name}' ({len(executed_details)} step(s)): " + " -> ".join(executed_details)
            self.safety.record_log(category="system", action="macro_run", details=msg, monitor_id=mon_id)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=msg)],
                structuredContent={"ok": True, "macro": macro.name, "executed": len(executed_details), "details": executed_details},
                isError=False,
            )

        if name == "list_windows":
            monitors = await asyncio.to_thread(self.capture.list_monitors)
            wins = await asyncio.to_thread(list_windows, monitors)
            data = {"windows": [w.model_dump() for w in wins]}
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(data, indent=2))],
                structuredContent=data,
                isError=False,
            )

        if name == "focus_window":
            hwnd = int(args["hwnd"])
            details = f"Focus window hwnd={hwnd}"
            try:
                await asyncio.to_thread(self.safety.assert_allowed, "system", "focus_window", details)
                await asyncio.to_thread(focus_window, hwnd)
            except ControlPausedError as exc:
                return self._error_result(f"PAUSED: {exc}")
            except (ValueError, RuntimeError) as exc:
                return self._error_result(str(exc))
            self.safety.record_log(category="system", action="focus_window", details=details)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=details)],
                structuredContent={"ok": True, "hwnd": hwnd},
                isError=False,
            )

        if name == "move_window_to_monitor":
            hwnd = int(args["hwnd"])
            monitor_id = int(args["monitor_id"])
            maximize = bool(args.get("maximize", True))
            details = f"Move window hwnd={hwnd} to monitor {monitor_id} (maximize={maximize})"
            try:
                await asyncio.to_thread(self.safety.assert_allowed, "system", "move_window", details, monitor_id)
                mon = await asyncio.to_thread(self.capture.get_monitor, monitor_id)
                await asyncio.to_thread(move_window_to_monitor, hwnd, mon, maximize=maximize)
            except ControlPausedError as exc:
                return self._error_result(f"PAUSED: {exc}")
            except (KeyError, ValueError, RuntimeError) as exc:
                return self._error_result(str(exc))
            self.safety.record_log(category="system", action="move_window", details=details, monitor_id=monitor_id)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=details)],
                structuredContent={"ok": True, "hwnd": hwnd, "monitor_id": monitor_id},
                isError=False,
            )

        if name == "clipboard_get":
            try:
                self.safety.assert_clipboard_allowed("clipboard_get")
                text = await asyncio.to_thread(get_clipboard_text)
            except ControlPausedError as exc:
                return self._error_result(f"BLOCKED: {exc}")
            except RuntimeError as exc:
                return self._error_result(str(exc))
            self.safety.record_log(category="system", action="clipboard_get", details=f"Read clipboard ({len(text)} chars)")
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=text)],
                structuredContent={"text": text},
                isError=False,
            )

        if name == "clipboard_set":
            text = str(args["text"])
            try:
                self.safety.assert_clipboard_allowed("clipboard_set")
                await asyncio.to_thread(set_clipboard_text, text)
            except ControlPausedError as exc:
                return self._error_result(f"BLOCKED: {exc}")
            except (ValueError, RuntimeError) as exc:
                return self._error_result(str(exc))
            details = f"Set clipboard ({len(text)} chars)"
            self.safety.record_log(category="system", action="clipboard_set", details=details)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=details)],
                structuredContent={"ok": True, "length": len(text)},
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

        if name == "mouse_look":
            monitor_id = int(args.get("monitor_id", self.selected_monitor_id))
            dx, dy = int(args["dx"]), int(args["dy"])
            steps = int(args.get("steps", 12))
            duration_ms = int(args.get("duration_ms", 140))
            hold_keys = [str(k) for k in args["hold_keys"]] if args.get("hold_keys") else None
            use_scancode = bool(args.get("use_scancode", False))
            details = f"Look ({dx:+d}, {dy:+d}) in {duration_ms}ms on monitor {monitor_id}"
            if hold_keys:
                details += f" while holding [{'+'.join(hold_keys)}]"

            before_img = (
                await asyncio.to_thread(self._safe_grab_before_pil, monitor_id)
                if bool(args.get("return_screenshot", False))
                else None
            )

            def _exec_look() -> None:
                with self.safety.input_lock:
                    self.safety.assert_allowed("mouse", "look", details, monitor_id=monitor_id)
                    self._check_privacy_shield_input(monitor_id, "look")
                    self.safety.mark_action_start()
                    try:
                        with self.win_input.hold_keys(
                            hold_keys,
                            use_scancode=use_scancode,
                            abort_check=lambda: self.safety.assert_not_aborted(),
                        ):
                            self.win_input.mouse_look(
                                dx,
                                dy,
                                steps=steps,
                                duration_ms=duration_ms,
                                abort_check=lambda: self.safety.assert_not_aborted(),
                            )
                    finally:
                        self.safety.mark_action_end(None)
                    self.safety.record_log(category="mouse", action="look", details=details, monitor_id=monitor_id)

            try:
                await asyncio.to_thread(_exec_look)
            except (ControlPausedError, InputAbortedError) as exc:
                return self._error_result(f"PAUSED: {exc}")
            except ValueError as exc:
                return self._error_result(str(exc))

            return await self._attach_post_action_screenshot(
                details,
                {"ok": True, "action": "look", "dx": dx, "dy": dy, "details": details, "monitor_id": monitor_id},
                monitor_id=monitor_id,
                args=args,
                before_img=before_img,
            )

        if name == "watch_and_trigger":
            monitor_id = int(args.get("monitor_id", self.selected_monitor_id))
            reg_arg = args["region"]
            region = (int(reg_arg["x"]), int(reg_arg["y"]), int(reg_arg["width"]), int(reg_arg["height"]))
            condition = str(args.get("condition", "change"))
            threshold = float(args.get("threshold", 4.0))
            rgb_arg = args.get("target_rgb")
            target_rgb = (int(rgb_arg[0]), int(rgb_arg[1]), int(rgb_arg[2])) if rgb_arg else None
            color_tolerance = int(args.get("color_tolerance", 35))
            timeout_s = float(args.get("timeout_s", 10.0))
            poll_ms = int(args.get("poll_ms", 33))

            try:
                parsed_actions = [BatchStep.model_validate(s) for s in args["actions"]]
                self.safety.assert_allowed("system", "watch_trigger", f"Watch ({condition}) on monitor {monitor_id}", monitor_id=monitor_id)
                await asyncio.to_thread(self._check_privacy_shield_monitor, monitor_id, "watch_trigger")
                triggered, elapsed_ms, metric = await asyncio.to_thread(
                    self.capture.watch_region_condition,
                    monitor_id,
                    region,
                    condition=condition,
                    threshold=threshold,
                    target_rgb=target_rgb,
                    color_tolerance=color_tolerance,
                    timeout_s=timeout_s,
                    poll_ms=poll_ms,
                    abort_check=lambda: self.safety.assert_not_aborted(),
                )
                executed_details: list[str] = []
                if triggered:
                    executed_details = await asyncio.to_thread(
                        execute_batch_steps,
                        steps=parsed_actions,
                        default_monitor_id=monitor_id,
                        capture=self.capture,
                        win_input=self.win_input,
                        safety=self.safety,
                        on_click=self.overlay.notify_click,
                        privacy_check=self._check_privacy_shield_input,
                    )
            except (ControlPausedError, InputAbortedError) as exc:
                return self._error_result(f"PAUSED: {exc}")
            except (KeyError, ValueError, RuntimeError) as exc:
                return self._error_result(str(exc))

            summary = (
                f"Reflex TRIGGERED ({condition}, metric={metric}) after {elapsed_ms}ms -> executed {len(executed_details)} step(s): "
                + " -> ".join(executed_details)
                if triggered
                else f"Watch timed out after {elapsed_ms}ms without triggering ({condition}, last metric={metric})."
            )
            return await self._attach_post_action_screenshot(
                summary,
                {
                    "ok": True,
                    "triggered": triggered,
                    "elapsed_ms": elapsed_ms,
                    "metric": metric,
                    "executed": len(executed_details),
                    "details": executed_details,
                },
                monitor_id=monitor_id,
                args=args,
                before_img=None,
            )

        if name == "game_profile":
            op = str(args.get("action", "detect")).strip().lower()
            if op == "list":
                data = {"profiles": [p.model_dump() for p in self.game_profiles.list_profiles()]}
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=json.dumps(data, indent=2))],
                    structuredContent=data,
                    isError=False,
                )
            if op == "get":
                try:
                    prof = self.game_profiles.get_profile(str(args.get("name", "")))
                except KeyError as exc:
                    return self._error_result(str(exc))
                data = {"profile": prof.model_dump()}
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=json.dumps(data, indent=2))],
                    structuredContent=data,
                    isError=False,
                )
            if op == "detect":
                mon_id = int(args["monitor_id"]) if args.get("monitor_id") else self.selected_monitor_id
                proc_name = args.get("process_name")
                monitors = await asyncio.to_thread(self.capture.list_monitors)
                wins = await asyncio.to_thread(list_windows, monitors)
                detected = self.game_profiles.detect_profile(wins, monitor_id=mon_id, process_name=proc_name)
                data = {"detected": detected.model_dump() if detected else None, "monitor_id": mon_id}
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=json.dumps(data, indent=2))],
                    structuredContent=data,
                    isError=False,
                )
            if op == "save":
                try:
                    prof_obj = GameProfile.model_validate(args.get("profile") or {})
                    saved = self.game_profiles.save_profile(prof_obj)
                except Exception as exc:
                    return self._error_result(str(exc))
                data = {"ok": True, "profile": saved.model_dump()}
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=f"Saved game profile '{saved.name}'")],
                    structuredContent=data,
                    isError=False,
                )
            if op == "delete":
                target_name = str(args.get("name", ""))
                if not self.game_profiles.delete_profile(target_name):
                    return self._error_result(f"Custom game profile '{target_name}' not found.")
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=f"Deleted custom game profile '{target_name}'")],
                    structuredContent={"ok": True, "deleted": target_name},
                    isError=False,
                )
            return self._error_result(f"Unsupported game_profile action: {op!r}")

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
                    self._check_privacy_shield_input(monitor_id, "click")
                    self.safety.mark_action_start()
                    try:
                        self.overlay.notify_click(abs_x, abs_y)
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
                    self.macros.record_step(
                        BatchStep(type="click", monitor_id=monitor_id, x=x, y=y, button=button, clicks=clicks, hold_ms=hold_ms)
                    )
                    self.safety.record_log(category="mouse", action="click", details=details, monitor_id=monitor_id)

            before_img = (
                await asyncio.to_thread(self._safe_grab_before_pil, monitor_id)
                if bool(args.get("return_screenshot", False))
                else None
            )
            try:
                await asyncio.to_thread(_exec)
            except (ControlPausedError, InputAbortedError) as exc:
                return self._error_result(f"PAUSED: {exc}")
            return await self._attach_post_action_screenshot(
                details,
                {"ok": True, "action": "click", "details": details, "monitor_id": monitor_id},
                monitor_id=monitor_id,
                args=args,
                before_img=before_img,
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
                    self._check_privacy_shield_input(None, "type")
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
                    self.macros.record_step(BatchStep(type="type", text=text, interval_ms=interval_ms, press_enter=press_enter))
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
            use_scancode = bool(args.get("use_scancode", False))
            combo = "+".join(keys)
            hold_str = f" (hold={hold_ms}ms)" if hold_ms != 20 else ""
            details = f"Hotkey [{combo}]{hold_str}"

            def _exec() -> None:
                with self.safety.input_lock:
                    self.safety.assert_allowed("keyboard", "hotkey", details)
                    self._check_privacy_shield_input(None, "hotkey")
                    self.safety.mark_action_start()
                    try:
                        hk_kwargs: dict[str, Any] = {
                            "hold_ms": hold_ms,
                            "abort_check": lambda: self.safety.assert_not_aborted(),
                        }
                        if use_scancode:
                            hk_kwargs["use_scancode"] = True
                        self.win_input.hotkey(keys, **hk_kwargs)
                    finally:
                        self.safety.mark_action_end(None)
                    self.macros.record_step(
                        BatchStep(type="hotkey", keys=list(keys), hold_ms=hold_ms, use_scancode=use_scancode)
                    )
                    self.safety.record_log(category="keyboard", action="hotkey", details=details)

            hk_mon = int(args.get("monitor_id", self.selected_monitor_id))
            before_img = (
                await asyncio.to_thread(self._safe_grab_before_pil, hk_mon)
                if bool(args.get("return_screenshot", False))
                else None
            )
            try:
                await asyncio.to_thread(_exec)
            except (ControlPausedError, InputAbortedError) as exc:
                return self._error_result(f"PAUSED: {exc}")
            except ValueError as exc:
                self.safety.record_log(category="keyboard", action="hotkey", details=f"Invalid hotkey: {exc}", status="error")
                return self._error_result(str(exc))
            return await self._attach_post_action_screenshot(
                details,
                {"ok": True, "action": "hotkey", "details": details},
                monitor_id=hk_mon,
                args=args,
                before_img=before_img,
            )

        if name == "safety_status":
            cx, cy = get_cursor_position()
            data = {
                "safety": self.safety.get_status().model_dump(),
                "active_rules": [{"id": r.id, "title": r.title, "text": r.text} for r in self.rules.active_rules()],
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
            self._sync_overlay()
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=f"Control PAUSED: {reason}")],
                structuredContent={"safety": st},
                isError=False,
            )

        # ── App-Only Tools (Human UI ONLY) ──────────────────────────────────
        if name == "app_panel_action":
            op = str(args.get("action", "")).strip()
            forwarded = {k: v for k, v in args.items() if k != "action"}
            if op == "update_safety_config":
                return await self.handle_tool("app_update_safety_config", forwarded)
            if op == "move_window":
                return await self.handle_tool("app_move_window_to_monitor", forwarded)
            if op == "clear_logs":
                return await self.handle_tool("app_clear_logs", {})
            if op == "export_logs":
                return await self.handle_tool("app_export_logs", forwarded)
            if op == "recorder":
                rec_args = dict(forwarded)
                rec_args["action"] = rec_args.pop("recorder_op", "")
                return await self.handle_tool("app_recorder_action", rec_args)
            if op == "toggle_vdd":
                return await self.handle_tool("app_toggle_vdd", forwarded)
            if op == "set_virtual_resolution":
                return await self.handle_tool("app_set_virtual_resolution", forwarded)
            if op == "rules":
                rules_op = str(forwarded.get("rules_op", "")).strip()
                try:
                    if rules_op in ("toggle", "update"):
                        rid = str(forwarded.get("rule_id", "")).strip()
                        updated, _synced = self.rules.update_rule(
                            rid,
                            title=forwarded.get("title"),
                            text=forwarded.get("text"),
                            enabled=forwarded.get("enabled"),
                        )
                        msg = f"Updated rule '{updated.title}' ({'ON' if updated.enabled else 'OFF'})"
                        self.safety.record_log(category="safety", action="rule_updated", details=msg)
                    elif rules_op == "add":
                        created, _synced = self.rules.add_rule(
                            str(forwarded.get("title", "")),
                            str(forwarded.get("text", "")),
                            enabled=bool(forwarded.get("enabled", True)),
                        )
                        msg = f"Added rule '{created.title}'"
                        self.safety.record_log(category="safety", action="rule_added", details=msg)
                    elif rules_op == "delete":
                        rid = str(forwarded.get("rule_id", "")).strip()
                        deleted, _synced = self.rules.delete_rule(rid)
                        if not deleted:
                            return self._error_result(f"Rule '{rid}' not found.")
                        msg = f"Deleted rule '{rid}'"
                        self.safety.record_log(category="safety", action="rule_deleted", details=msg)
                    elif rules_op == "reset":
                        restored, _synced = self.rules.reset_defaults()
                        msg = f"Reset {len(restored)} default rules"
                        self.safety.record_log(category="safety", action="rules_reset", details=msg)
                    else:
                        return self._error_result(f"Unsupported rules_op: {rules_op!r}")
                except (KeyError, ValueError) as exc:
                    return self._error_result(str(exc))

                snap = await asyncio.to_thread(self._build_panel_snapshot, None, refresh_vdd=False)
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=msg)],
                    structuredContent=snap,
                    isError=False,
                )
            return self._error_result(f"Unsupported app_panel_action: {op!r}")

        if name == "app_resume_control":
            st = self.safety.resume().model_dump()
            self._sync_overlay()
            return types.CallToolResult(
                content=[types.TextContent(type="text", text="Control ACTIVE — armed by user")],
                structuredContent={"safety": st},
                isError=False,
            )

        if name == "app_update_safety_config":
            st = self.safety.update_config(
                failsafe_enabled=args.get("failsafe_enabled"),
                corner_failsafe_enabled=args.get("corner_failsafe_enabled"),
                locked_monitor_id=args.get("locked_monitor_id"),
                clipboard_enabled=args.get("clipboard_enabled"),
                privacy_shield_enabled=args.get("privacy_shield_enabled"),
                blocked_apps=args.get("blocked_apps"),
                overlay_enabled=args.get("overlay_enabled"),
                turbo_mode=args.get("turbo_mode"),
                turbo_diff_crop=args.get("turbo_diff_crop"),
                action_backend=args.get("action_backend"),
            ).model_dump()
            self._sync_overlay(args.get("overlay_monitor_id"))
            return types.CallToolResult(
                content=[types.TextContent(type="text", text="Safety config updated")],
                structuredContent={"safety": st},
                isError=False,
            )

        if name == "app_recorder_action":
            act = str(args["action"])
            mon_id = int(args.get("monitor_id", self.selected_monitor_id))
            if act == "start":
                rec = self.macros.start_recording(clear=True).model_dump()
                msg = "Macro recording started"
            elif act == "stop":
                rec = self.macros.stop_recording().model_dump()
                msg = f"Macro recording stopped ({len(rec['recorded_steps'])} steps)"
            elif act == "clear":
                rec = self.macros.clear_recording().model_dump()
                msg = "Recorded steps cleared"
            elif act == "save":
                macro_name = str(args.get("name", "")).strip()
                st_rec = self.macros.get_recorder_status()
                if not macro_name:
                    return self._error_result("Provide a macro name to save.")
                if not st_rec.recorded_steps:
                    return self._error_result("No recorded steps to save yet.")
                saved = self.macros.save_macro(
                    MacroSaveRequest(
                        name=macro_name,
                        description=str(args.get("description", "")),
                        default_monitor_id=mon_id,
                        steps=st_rec.recorded_steps,
                    )
                )
                self.macros.stop_recording()
                self.safety.record_log(category="system", action="macro_saved", details=f"Saved macro '{saved.name}' ({len(saved.steps)} steps)")
                msg = f"Saved macro '{saved.name}'"
            elif act == "delete":
                macro_name = str(args.get("name", "")).strip()
                if not self.macros.delete_macro(macro_name):
                    return self._error_result(f"Macro '{macro_name}' not found.")
                msg = f"Deleted macro '{macro_name}'"
            elif act == "run":
                macro_name = str(args.get("name", "")).strip()
                try:
                    macro = self.macros.get_macro(macro_name)
                    executed = await asyncio.to_thread(
                        execute_batch_steps,
                        steps=macro.steps,
                        default_monitor_id=mon_id,
                        capture=self.capture,
                        win_input=self.win_input,
                        safety=self.safety,
                        on_click=self.overlay.notify_click,
                        privacy_check=self._check_privacy_shield_input,
                    )
                except (KeyError, ControlPausedError, InputAbortedError, ValueError) as exc:
                    return self._error_result(str(exc))
                msg = f"Ran macro '{macro.name}' ({len(executed)} steps)"
                self.safety.record_log(category="system", action="macro_run", details=msg, monitor_id=mon_id)
            else:
                return self._error_result(f"Unsupported recorder action: {act}")

            snap = await asyncio.to_thread(self._build_panel_snapshot, mon_id, refresh_vdd=False)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=msg)],
                structuredContent=snap,
                isError=False,
            )

        if name == "app_export_logs":
            fmt = "json" if str(args.get("format", "markdown")) == "json" else "markdown"
            exported = self.safety.export_logs(fmt)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=exported)],
                structuredContent={"format": fmt, "content": exported},
                isError=False,
            )

        if name == "app_move_window_to_monitor":
            hwnd = int(args["hwnd"])
            monitor_id = int(args["monitor_id"])
            maximize = bool(args.get("maximize", True))
            try:
                mon = await asyncio.to_thread(self.capture.get_monitor, monitor_id)
                await asyncio.to_thread(move_window_to_monitor, hwnd, mon, maximize=maximize)
            except (KeyError, ValueError, RuntimeError) as exc:
                return self._error_result(str(exc))
            details = f"Moved window hwnd={hwnd} to Monitor #{monitor_id}"
            self.safety.record_log(category="system", action="move_window", details=details, monitor_id=monitor_id)
            snap = await asyncio.to_thread(self._build_panel_snapshot, monitor_id, refresh_vdd=False)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=details)],
                structuredContent=snap,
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
