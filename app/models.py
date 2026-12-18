"""Pydantic schemas for PC Control Bridge REST API and OpenAPI documentation."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class MonitorInfo(BaseModel):
    """Metadata describing a physical or virtual Windows display."""

    id: int = Field(..., ge=1, description="1-based monitor index matching mss capture")
    name: str = Field(..., description="Human-readable monitor label")
    device_name: str = Field("", description="Windows device identifier (e.g. \\\\.\\DISPLAY1)")
    adapter_name: str = Field("", description="Display adapter or virtual driver description")
    is_primary: bool = Field(False, description="Whether this is the primary Windows monitor")
    is_virtual: bool = Field(False, description="Whether this display appears to be a Virtual Display Driver (VDD/Sunshine/Parsec)")
    left: int = Field(..., description="Virtual desktop X offset in physical pixels")
    top: int = Field(..., description="Virtual desktop Y offset in physical pixels")
    width: int = Field(..., gt=0, description="Physical width in pixels")
    height: int = Field(..., gt=0, description="Physical height in pixels")
    dpi: int = Field(96, ge=48, description="Effective monitor DPI (96 = 100%)")
    scale_percent: int = Field(100, ge=50, description="Windows DPI scaling percentage")


class MonitorsResponse(BaseModel):
    monitors: list[MonitorInfo]
    virtual_desktop: dict[str, int] = Field(
        ..., description="Bounding rectangle of the full Windows virtual desktop"
    )


class MouseMoveRequest(BaseModel):
    monitor_id: int = Field(1, ge=1, description="Target 1-based monitor ID")
    x: int = Field(..., ge=0, description="Monitor-local X coordinate in physical pixels")
    y: int = Field(..., ge=0, description="Monitor-local Y coordinate in physical pixels")


class MouseClickRequest(BaseModel):
    monitor_id: int = Field(1, ge=1, description="Target 1-based monitor ID")
    x: int = Field(..., ge=0, description="Monitor-local X coordinate in physical pixels")
    y: int = Field(..., ge=0, description="Monitor-local Y coordinate in physical pixels")
    button: Literal["left", "right", "middle"] = Field("left", description="Mouse button to click")
    clicks: int = Field(1, ge=1, le=3, description="Number of clicks (1=single, 2=double)")
    hold_ms: int = Field(15, ge=0, le=10000, description="Duration to hold the mouse button down in milliseconds (0-10000)")


class MouseDragRequest(BaseModel):
    monitor_id: int = Field(1, ge=1, description="Target 1-based monitor ID")
    start_x: int = Field(..., ge=0, description="Drag start X in monitor-local physical pixels")
    start_y: int = Field(..., ge=0, description="Drag start Y in monitor-local physical pixels")
    end_x: int = Field(..., ge=0, description="Drag end X in monitor-local physical pixels")
    end_y: int = Field(..., ge=0, description="Drag end Y in monitor-local physical pixels")
    button: Literal["left", "right", "middle"] = Field("left", description="Mouse button held during drag")
    duration_ms: int = Field(250, ge=20, le=3000, description="Total drag duration in milliseconds")


class MouseScrollRequest(BaseModel):
    monitor_id: int = Field(1, ge=1, description="Target 1-based monitor ID")
    x: int | None = Field(None, ge=0, description="Optional monitor-local X to move to before scrolling")
    y: int | None = Field(None, ge=0, description="Optional monitor-local Y to move to before scrolling")
    delta_y: int = Field(
        0, ge=-20, le=20, description="Vertical scroll notches (positive=up, negative=down)"
    )
    delta_x: int = Field(
        0, ge=-20, le=20, description="Horizontal scroll notches (positive=right, negative=left)"
    )


class KeyboardTypeRequest(BaseModel):
    text: str = Field(
        ...,
        min_length=1,
        max_length=4000,
        description="Unicode text to type (layout-independent: works on AZERTY, QWERTY, accents, symbols)",
    )
    interval_ms: int = Field(
        8, ge=0, le=200, description="Delay between characters in milliseconds"
    )
    press_enter: bool = Field(
        False, description="If true, presses Enter immediately after typing the text"
    )


class KeyboardHotkeyRequest(BaseModel):
    keys: list[str] = Field(
        ...,
        min_length=1,
        max_length=6,
        description="Key sequence to press simultaneously, e.g. ['ctrl', 'c'] or ['alt', 'tab']",
    )
    hold_ms: int = Field(
        20,
        ge=0,
        le=10000,
        description="Duration to hold the key combination down in milliseconds (0-10000)",
    )


ActionBackend = Literal["auto", "pc_control_bridge", "deskdive"]


class SafetyStatus(BaseModel):
    paused: bool
    pause_reason: str
    failsafe_enabled: bool
    corner_failsafe_enabled: bool
    locked_monitor_id: int | None = None
    clipboard_enabled: bool = False
    privacy_shield_enabled: bool = True
    blocked_apps: list[str] = Field(default_factory=list)
    overlay_enabled: bool = False
    turbo_mode: bool = False
    turbo_diff_crop: bool = False
    action_backend: ActionBackend = "auto"
    hotkeys_registered: list[str]


class SafetyConfigRequest(BaseModel):
    failsafe_enabled: bool | None = None
    corner_failsafe_enabled: bool | None = None
    locked_monitor_id: int | None = Field(
        default=None,
        description="Set a 1-based monitor ID to lock all agent inputs to that monitor only; pass 0 to unlock.",
    )
    clipboard_enabled: bool | None = None
    privacy_shield_enabled: bool | None = None
    blocked_apps: list[str] | None = Field(
        default=None,
        max_length=50,
        description="Case-insensitive substrings of process names or window titles protected from AI input and capture.",
    )
    overlay_enabled: bool | None = None
    turbo_mode: bool | None = None
    turbo_diff_crop: bool | None = None
    action_backend: ActionBackend | None = None


class ActionLogEntry(BaseModel):
    id: int
    timestamp: str
    category: Literal["mouse", "keyboard", "safety", "system"]
    action: str
    details: str
    monitor_id: int | None = None
    status: Literal["ok", "blocked", "error"] = "ok"


class ActionResponse(BaseModel):
    ok: bool = True
    action: str
    details: str
    monitor_id: int | None = None


class LoginRequest(BaseModel):
    token: str = Field(..., min_length=1, description="Startup session token printed in the server console")


class StatusResponse(BaseModel):
    version: str
    authenticated: bool
    safety: SafetyStatus
    cursor: dict[str, int]
    monitors_count: int


class VddDeviceInfo(BaseModel):
    friendly_name: str
    instance_id: str
    status: str
    enabled: bool


class VddStatusResponse(BaseModel):
    installed: bool
    enabled: bool
    devices: list[VddDeviceInfo]
    primary_device: VddDeviceInfo | None = None
    active_virtual_monitor_ids: list[int]
    virtual_resolutions: list[str] = Field(default_factory=list)
    config_path: str | None = None
    install_command: str


class VddToggleRequest(BaseModel):
    enabled: bool = Field(..., description="True to enable the Virtual Display Driver, False to disable it")
    instance_id: str | None = Field(None, description="Optional specific PnP InstanceId to toggle")


class VddResolutionRequest(BaseModel):
    monitor_id: int = Field(..., ge=1, description="1-based ID of the active virtual monitor")
    width: int = Field(..., ge=640, le=7680)
    height: int = Field(..., ge=480, le=4320)


class WindowInfo(BaseModel):
    hwnd: int
    title: str
    process_name: str = ""
    monitor_id: int | None = None
    left: int = 0
    top: int = 0
    width: int = 0
    height: int = 0
    is_minimized: bool = False
    is_maximized: bool = False


class WindowsResponse(BaseModel):
    windows: list[WindowInfo]


class WindowFocusRequest(BaseModel):
    hwnd: int = Field(..., gt=0, description="Windows HWND handle from /api/windows")


class WindowMoveRequest(BaseModel):
    hwnd: int = Field(..., gt=0, description="Windows HWND handle from /api/windows")
    monitor_id: int = Field(..., ge=1, description="Target 1-based monitor ID")
    maximize: bool = Field(True, description="Maximize the window after moving it")


class ClipboardRequest(BaseModel):
    text: str = Field(..., max_length=16000, description="Unicode text to copy to Windows clipboard")


class ClipboardResponse(BaseModel):
    text: str


class WaitChangeRequest(BaseModel):
    monitor_id: int = Field(1, ge=1)
    timeout_s: float = Field(6.0, ge=0.5, le=20.0)
    poll_interval_ms: int = Field(250, ge=100, le=2000)
    threshold: float = Field(2.0, ge=0.2, le=50.0, description="Mean pixel diff (0-255) considered a screen change")
    crop_x: int | None = Field(None, ge=0)
    crop_y: int | None = Field(None, ge=0)
    crop_w: int | None = Field(None, ge=32)
    crop_h: int | None = Field(None, ge=32)


class WaitChangeResponse(BaseModel):
    changed: bool
    elapsed_ms: int
    diff_score: float
    monitor_id: int


class BatchStep(BaseModel):
    type: Literal["move", "click", "drag", "scroll", "type", "hotkey", "wait", "look"]
    monitor_id: int | None = Field(None, ge=1)
    x: int | None = Field(None, ge=0)
    y: int | None = Field(None, ge=0)
    dx: int | None = Field(None, ge=-4000, le=4000)
    dy: int | None = Field(None, ge=-4000, le=4000)
    steps: int = Field(12, ge=1, le=80)
    start_x: int | None = Field(None, ge=0)
    start_y: int | None = Field(None, ge=0)
    end_x: int | None = Field(None, ge=0)
    end_y: int | None = Field(None, ge=0)
    button: Literal["left", "right", "middle"] = "left"
    clicks: int = Field(1, ge=1, le=3)
    hold_ms: int | None = Field(None, ge=0, le=10000)
    duration_ms: int = Field(250, ge=20, le=3000)
    delta_y: int = Field(0, ge=-20, le=20)
    delta_x: int = Field(0, ge=-20, le=20)
    text: str | None = Field(None, max_length=4000)
    interval_ms: int = Field(8, ge=0, le=200)
    press_enter: bool = False
    keys: list[str] | None = Field(None, max_length=6)
    hold_keys: list[str] | None = Field(None, max_length=4, description="Optional keys held down simultaneously during click/look")
    use_scancode: bool = False
    wait_ms: int = Field(150, ge=10, le=5000)


class BatchActionsRequest(BaseModel):
    monitor_id: int = Field(1, ge=1, description="Default monitor_id for mouse steps in this batch")
    steps: list[BatchStep] = Field(..., min_length=1, max_length=20)


class BatchActionsResponse(BaseModel):
    ok: bool = True
    executed: int
    details: list[str]


class UiElementInfo(BaseModel):
    name: str = ""
    control_type: str = ""
    automation_id: str = ""
    is_enabled: bool = True
    monitor_id: int | None = None
    x: int | None = None
    y: int | None = None
    width: int = 0
    height: int = 0


class UiTreeResponse(BaseModel):
    window_hwnd: int = 0
    window_title: str = ""
    elements: list[UiElementInfo] = Field(default_factory=list)
    truncated: bool = False


class UiClickRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120, description="Case-insensitive UI element name or AutomationId to match")
    hwnd: int | None = Field(None, gt=0, description="Optional target window HWND (defaults to foreground window)")
    control_type: str | None = Field(None, max_length=40, description="Optional UIA control type filter (e.g. Button, Edit, TabItem)")
    button: Literal["left", "right", "middle"] = "left"
    clicks: int = Field(1, ge=1, le=3)


class OcrMatch(BaseModel):
    text: str
    x: int
    y: int
    width: int
    height: int
    center_x: int
    center_y: int


class OcrRequest(BaseModel):
    monitor_id: int = Field(1, ge=1)
    query: str | None = Field(None, max_length=160, description="Optional case-insensitive word or phrase to locate")
    crop_x: int | None = Field(None, ge=0)
    crop_y: int | None = Field(None, ge=0)
    crop_w: int | None = Field(None, ge=32)
    crop_h: int | None = Field(None, ge=32)
    max_matches: int = Field(60, ge=1, le=200)


class OcrResponse(BaseModel):
    monitor_id: int
    language: str = ""
    query: str = ""
    full_text: str = ""
    matches: list[OcrMatch] = Field(default_factory=list)


class LaunchAppRequest(BaseModel):
    target: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="Safe app name, .exe/.lnk path, or https:///http:///steam:// URI to launch",
    )
    monitor_id: int = Field(1, ge=1, description="Target 1-based monitor ID to move the launched window onto")
    maximize: bool = Field(True, description="Maximize the launched window on the target monitor")
    timeout_s: float = Field(10.0, ge=1.0, le=25.0)


class LaunchAppResponse(BaseModel):
    ok: bool = True
    target: str
    monitor_id: int
    hwnd: int | None = None
    window_title: str = ""
    moved: bool = False
    details: str = ""


class MacroDefinition(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    description: str = Field("", max_length=240)
    default_monitor_id: int = Field(1, ge=1)
    steps: list[BatchStep] = Field(..., min_length=1, max_length=20)
    created_at: str = ""


class MacroSaveRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    description: str = Field("", max_length=240)
    default_monitor_id: int = Field(1, ge=1)
    steps: list[BatchStep] = Field(..., min_length=1, max_length=20)


class MacroRunRequest(BaseModel):
    monitor_id: int | None = Field(None, ge=1, description="Optional monitor override for running this macro")


class RecorderStatus(BaseModel):
    recording: bool = False
    recorded_steps: list[BatchStep] = Field(default_factory=list)


class MacrosResponse(BaseModel):
    macros: list[MacroDefinition] = Field(default_factory=list)
    recorder: RecorderStatus = Field(default_factory=RecorderStatus)


class AgentRule(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=100)
    text: str = Field(..., min_length=1, max_length=400)
    enabled: bool = True
    builtin: bool = False


class AgentRuleCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)
    text: str = Field(..., min_length=1, max_length=400)
    enabled: bool = True


class AgentRuleUpdateRequest(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=100)
    text: str | None = Field(None, min_length=1, max_length=400)
    enabled: bool | None = None


class AgentRulesResponse(BaseModel):
    rules: list[AgentRule] = Field(default_factory=list)
    agents_md_synced: bool = False


class FastObserveRequest(BaseModel):
    monitor_id: int = Field(1, ge=1)
    hwnd: int | None = Field(None, gt=0)
    query: str | None = Field(None, max_length=120)
    max_elements: int = Field(45, ge=5, le=150)
    max_matches: int = Field(40, ge=5, le=150)


class FastObserveResponse(BaseModel):
    monitor_id: int
    elapsed_ms: int
    window_hwnd: int = 0
    window_title: str = ""
    ui_elements: list[UiElementInfo] = Field(default_factory=list)
    ocr_matches: list[OcrMatch] = Field(default_factory=list)
    ocr_language: str = ""
    errors: list[str] = Field(default_factory=list)


class MouseLookRequest(BaseModel):
    dx: int = Field(..., ge=-4000, le=4000, description="Relative horizontal mouse delta (+right, -left)")
    dy: int = Field(..., ge=-4000, le=4000, description="Relative vertical mouse delta (+down, -up)")
    steps: int = Field(12, ge=1, le=80)
    duration_ms: int = Field(140, ge=10, le=2000)
    hold_keys: list[str] | None = Field(None, max_length=4, description="Optional keys held during camera turn (e.g. ['z', 'shift'])")
    use_scancode: bool = False
    monitor_id: int = Field(1, ge=1)


class WatchTriggerRequest(BaseModel):
    monitor_id: int = Field(1, ge=1)
    crop_x: int = Field(..., ge=0)
    crop_y: int = Field(..., ge=0)
    crop_w: int = Field(..., ge=16)
    crop_h: int = Field(..., ge=16)
    condition: Literal["change", "color_match", "color_absent"] = "change"
    threshold: float = Field(4.0, ge=0.5, le=100.0, description="Pixel diff threshold (for 'change') or % matching pixels (for color_*)")
    target_rgb: tuple[int, int, int] | None = Field(None, description="Target RGB tuple (0..255, 0..255, 0..255) for color_match / color_absent")
    color_tolerance: int = Field(35, ge=5, le=150)
    timeout_s: float = Field(10.0, ge=0.5, le=30.0)
    poll_ms: int = Field(33, ge=20, le=500, description="Local polling interval in ms (33ms ≈ 30 FPS reflex)")
    actions: list[BatchStep] = Field(..., min_length=1, max_length=10, description="Actions to fire immediately when condition triggers")


class WatchTriggerResponse(BaseModel):
    triggered: bool
    elapsed_ms: int
    metric: float
    executed: int = 0
    details: list[str] = Field(default_factory=list)


class GameProfile(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    process_names: list[str] = Field(default_factory=list, max_length=10)
    title_keywords: list[str] = Field(default_factory=list, max_length=10)
    recommended_resolution: str = ""
    use_scancode: bool = False
    keybinds: dict[str, str] = Field(default_factory=dict)
    ui_coords: dict[str, list[int]] = Field(default_factory=dict)
    notes: str = Field("", max_length=600)
    builtin: bool = False


class GameProfilesResponse(BaseModel):
    profiles: list[GameProfile] = Field(default_factory=list)
    detected: GameProfile | None = None
