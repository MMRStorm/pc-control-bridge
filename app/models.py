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


class SafetyStatus(BaseModel):
    paused: bool
    pause_reason: str
    failsafe_enabled: bool
    corner_failsafe_enabled: bool
    locked_monitor_id: int | None = None
    clipboard_enabled: bool = False
    hotkeys_registered: list[str]


class SafetyConfigRequest(BaseModel):
    failsafe_enabled: bool | None = None
    corner_failsafe_enabled: bool | None = None
    locked_monitor_id: int | None = Field(
        default=None,
        description="Set a 1-based monitor ID to lock all agent inputs to that monitor only; pass 0 to unlock.",
    )
    clipboard_enabled: bool | None = None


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
    type: Literal["move", "click", "drag", "scroll", "type", "hotkey", "wait"]
    monitor_id: int | None = Field(None, ge=1)
    x: int | None = Field(None, ge=0)
    y: int | None = Field(None, ge=0)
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
    wait_ms: int = Field(150, ge=10, le=5000)


class BatchActionsRequest(BaseModel):
    monitor_id: int = Field(1, ge=1, description="Default monitor_id for mouse steps in this batch")
    steps: list[BatchStep] = Field(..., min_length=1, max_length=20)


class BatchActionsResponse(BaseModel):
    ok: bool = True
    executed: int
    details: list[str]
