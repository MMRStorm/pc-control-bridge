"""Safety controller: Kill Switch, Win32 global emergency hotkeys, human-takeover failsafe, and live SSE action log."""

from __future__ import annotations

import asyncio
from collections import deque
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import logging
import math
import sys
import threading
import time
from typing import Any, Callable, Literal

from app.capture import get_cursor_position_checked
from app.input_win32 import InputAbortedError
from app.models import ActionLogEntry, SafetyStatus

logger = logging.getLogger(__name__)

# Win32 RegisterHotKey constants
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_PAUSE = 0x13
VK_F12 = 0x7B
WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001

HOTKEY_ID_CTRL_ALT_F12 = 1
HOTKEY_ID_PAUSE = 2

DEFAULT_BLOCKED_APPS: tuple[str, ...] = (
    "1password",
    "bitwarden",
    "keepass",
    "keepassxc",
    "dashlane",
    "lastpass",
    "enpass",
    "protonpass",
)


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


class ControlPausedError(RuntimeError):
    """Raised when an input request arrives while the Kill Switch is paused."""


class SafetyController:
    """Manages kill switch, emergency hotkeys, failsafe takeover detection, and live action logs."""

    def __init__(
        self,
        *,
        start_paused: bool = True,
        failsafe_enabled: bool = True,
        corner_failsafe_enabled: bool = True,
        locked_monitor_id: int | None = None,
        clipboard_enabled: bool = False,
        privacy_shield_enabled: bool = True,
        blocked_apps: list[str] | None = None,
        overlay_enabled: bool = False,
        turbo_mode: bool = False,
        turbo_diff_crop: bool = False,
        action_backend: str = "auto",
        max_log_entries: int = 200,
        enable_background_watchers: bool = True,
        cursor_provider: Callable[[], tuple[int, int] | None] = get_cursor_position_checked,
    ) -> None:
        self._state_lock = threading.RLock()
        self.input_lock = threading.Lock()

        self._paused: bool = start_paused
        self._pause_reason: str = "Started in Safe Mode (click Resume to arm control)" if start_paused else ""
        self._failsafe_enabled: bool = failsafe_enabled
        self._corner_failsafe_enabled: bool = corner_failsafe_enabled
        self._locked_monitor_id: int | None = locked_monitor_id
        self._clipboard_enabled: bool = clipboard_enabled
        self._privacy_shield_enabled: bool = privacy_shield_enabled
        self._blocked_apps: list[str] = self._normalize_blocked_apps(
            list(DEFAULT_BLOCKED_APPS) if blocked_apps is None else blocked_apps
        )
        self._overlay_enabled: bool = overlay_enabled
        self._turbo_mode: bool = turbo_mode
        self._turbo_diff_crop: bool = turbo_diff_crop
        self._action_backend: str = action_backend if action_backend in ("auto", "pc_control_bridge", "deskdive") else "auto"
        self._enable_background_watchers: bool = enable_background_watchers
        self._cursor_provider = cursor_provider

        self._hotkeys_registered: list[str] = []
        self._stop_event = threading.Event()
        self._hotkey_thread: threading.Thread | None = None
        self._failsafe_thread: threading.Thread | None = None

        # Human takeover tracking
        self._last_injected_pos: tuple[int, int] | None = None
        self._last_injected_at: float = 0.0
        self._action_in_progress: bool = False
        self._in_corner_latch: bool = False

        # Live action log + SSE subscribers
        self._logs: deque[ActionLogEntry] = deque(maxlen=max_log_entries)
        self._next_log_id: int = 1
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Start background emergency hotkey and failsafe monitoring threads."""
        self._loop = loop
        self._stop_event.clear()

        if self._enable_background_watchers and sys.platform == "win32":
            self._hotkey_thread = threading.Thread(
                target=self._hotkey_loop,
                name="pcb-emergency-hotkey",
                daemon=True,
            )
            self._hotkey_thread.start()

            self._failsafe_thread = threading.Thread(
                target=self._failsafe_loop,
                name="pcb-failsafe-watcher",
                daemon=True,
            )
            self._failsafe_thread.start()

        self.record_log(
            category="system",
            action="server_started",
            details=(
                "Bridge ready (Safe Mode: PAUSED)"
                if self._paused
                else "Bridge ready (ACTIVE)"
            ),
            status="ok",
        )

    def stop(self) -> None:
        """Stop all background monitoring threads cleanly."""
        self._stop_event.set()
        if self._hotkey_thread and self._hotkey_thread.is_alive():
            self._hotkey_thread.join(timeout=1.5)
        if self._failsafe_thread and self._failsafe_thread.is_alive():
            self._failsafe_thread.join(timeout=1.5)

    @staticmethod
    def _normalize_blocked_apps(patterns: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in patterns:
            item = raw.strip().lower()[:64]
            if item and item not in seen:
                seen.add(item)
                cleaned.append(item)
            if len(cleaned) >= 50:
                break
        return cleaned

    def get_status(self) -> SafetyStatus:
        with self._state_lock:
            return SafetyStatus(
                paused=self._paused,
                pause_reason=self._pause_reason,
                failsafe_enabled=self._failsafe_enabled,
                corner_failsafe_enabled=self._corner_failsafe_enabled,
                locked_monitor_id=self._locked_monitor_id,
                clipboard_enabled=self._clipboard_enabled,
                privacy_shield_enabled=self._privacy_shield_enabled,
                blocked_apps=list(self._blocked_apps),
                overlay_enabled=self._overlay_enabled,
                turbo_mode=self._turbo_mode,
                turbo_diff_crop=self._turbo_diff_crop,
                action_backend=self._action_backend,
                hotkeys_registered=list(self._hotkeys_registered),
            )

    def pause(self, reason: str = "Paused by user") -> SafetyStatus:
        with self._state_lock:
            changed = (not self._paused) or (self._pause_reason != reason)
            self._paused = True
            self._pause_reason = reason
            self._last_injected_pos = None
            status = self.get_status()

        if changed:
            self.record_log(category="safety", action="kill_switch_paused", details=reason, status="blocked")
            self._broadcast({"type": "safety", "data": status.model_dump()})
        return status

    def resume(self) -> SafetyStatus:
        with self._state_lock:
            self._paused = False
            self._pause_reason = ""
            self._last_injected_pos = None
            self._last_injected_at = 0.0
            # Avoid immediate corner trigger if cursor happens to sit at (0, 0) on resume
            pos = self._cursor_provider()
            if pos is not None:
                cx, cy = pos
                self._in_corner_latch = (0 <= cx <= 2 and 0 <= cy <= 2)
            else:
                self._in_corner_latch = False
            status = self.get_status()

        self.record_log(category="safety", action="control_resumed", details="Control armed and active", status="ok")
        self._broadcast({"type": "safety", "data": status.model_dump()})
        return status

    def update_config(
        self,
        *,
        failsafe_enabled: bool | None = None,
        corner_failsafe_enabled: bool | None = None,
        locked_monitor_id: int | None = None,
        clipboard_enabled: bool | None = None,
        privacy_shield_enabled: bool | None = None,
        blocked_apps: list[str] | None = None,
        overlay_enabled: bool | None = None,
        turbo_mode: bool | None = None,
        turbo_diff_crop: bool | None = None,
        action_backend: str | None = None,
    ) -> SafetyStatus:
        with self._state_lock:
            if failsafe_enabled is not None:
                self._failsafe_enabled = failsafe_enabled
            if corner_failsafe_enabled is not None:
                self._corner_failsafe_enabled = corner_failsafe_enabled
            if locked_monitor_id is not None:
                self._locked_monitor_id = None if locked_monitor_id <= 0 else int(locked_monitor_id)
            if clipboard_enabled is not None:
                self._clipboard_enabled = clipboard_enabled
            if privacy_shield_enabled is not None:
                self._privacy_shield_enabled = privacy_shield_enabled
            if blocked_apps is not None:
                self._blocked_apps = self._normalize_blocked_apps(blocked_apps)
            if overlay_enabled is not None:
                self._overlay_enabled = overlay_enabled
            if turbo_mode is not None:
                self._turbo_mode = turbo_mode
            if turbo_diff_crop is not None:
                self._turbo_diff_crop = turbo_diff_crop
            if action_backend is not None:
                if action_backend not in ("auto", "pc_control_bridge", "deskdive"):
                    raise ValueError(f"Invalid action_backend: {action_backend!r}")
                self._action_backend = action_backend
            status = self.get_status()

        lock_str = f"#{status.locked_monitor_id}" if status.locked_monitor_id else "off"
        self.record_log(
            category="safety",
            action="config_updated",
            details=(
                f"takeover={status.failsafe_enabled}, corner={status.corner_failsafe_enabled}, "
                f"monitor_lock={lock_str}, clipboard={status.clipboard_enabled}, "
                f"shield={status.privacy_shield_enabled}({len(status.blocked_apps)}), "
                f"overlay={status.overlay_enabled}, turbo={status.turbo_mode}(diff_crop={status.turbo_diff_crop}), "
                f"backend={status.action_backend}"
            ),
            status="ok",
        )
        self._broadcast({"type": "safety", "data": status.model_dump()})
        return status

    def match_blocked_app(self, process_name: str = "", title: str = "") -> str | None:
        """Return the matched Privacy Shield rule if this app/window is protected, else None."""
        with self._state_lock:
            if not self._privacy_shield_enabled or not self._blocked_apps:
                return None
            patterns = list(self._blocked_apps)
        haystack = f"{process_name} {title}".lower()
        for pat in patterns:
            if pat in haystack:
                return pat
        return None

    def assert_window_not_shielded(
        self,
        process_name: str,
        title: str,
        *,
        category: Literal["mouse", "keyboard", "system"] = "system",
        action: str = "interact",
        monitor_id: int | None = None,
    ) -> None:
        """Block input or capture when Privacy Shield matches a protected application."""
        matched = self.match_blocked_app(process_name, title)
        if matched is not None:
            reason = f"Privacy Shield active: blocked protected app matching '{matched}'"
            self.record_log(
                category=category,
                action=action,
                details=f"Blocked ({reason})",
                monitor_id=monitor_id,
                status="blocked",
            )
            raise ControlPausedError(reason)

    def assert_allowed(
        self,
        category: Literal["mouse", "keyboard", "system"],
        action: str,
        details: str,
        monitor_id: int | None = None,
    ) -> None:
        """Raise ControlPausedError if Kill Switch is active OR target monitor violates Monitor Lock."""
        with self._state_lock:
            if self._paused:
                reason = self._pause_reason or "Control is paused"
                self.record_log(
                    category=category,
                    action=action,
                    details=f"Blocked ({reason}): {details}",
                    monitor_id=monitor_id,
                    status="blocked",
                )
                raise ControlPausedError(reason)

            if self._locked_monitor_id is not None and monitor_id is not None and monitor_id != self._locked_monitor_id:
                reason = f"Monitor Lock active: agent restricted to Monitor #{self._locked_monitor_id} only (blocked Monitor #{monitor_id})"
                self.record_log(
                    category=category,
                    action=action,
                    details=f"Blocked ({reason}): {details}",
                    monitor_id=monitor_id,
                    status="blocked",
                )
                raise ControlPausedError(reason)

    def assert_clipboard_allowed(self, action: str) -> None:
        """Require BOTH control armed AND explicit opt-in clipboard_enabled."""
        with self._state_lock:
            if not self._clipboard_enabled:
                reason = "Clipboard access is disabled (enable opt-in Clipboard toggle in Safety Settings)"
                self.record_log(category="safety", action=action, details=f"Blocked: {reason}", status="blocked")
                raise ControlPausedError(reason)
        self.assert_allowed("system", action, f"Clipboard {action}")

    def assert_not_aborted(self, expected_pos: tuple[int, int] | None = None) -> None:
        """Called mid-action (during drag/type) to abort immediately on pause or human mouse takeover."""
        with self._state_lock:
            if self._paused:
                raise InputAbortedError(self._pause_reason or "Aborted by Kill Switch")
            failsafe_on = self._failsafe_enabled
            corner_on = self._corner_failsafe_enabled

        if corner_on or (failsafe_on and expected_pos is not None):
            pos = self._cursor_provider()
            if pos is None:
                self.pause("Secure Desktop / UAC prompt detected — auto-paused")
                raise InputAbortedError("Secure Desktop / UAC prompt detected")
            cx, cy = pos
            if corner_on and (0 <= cx <= 2 and 0 <= cy <= 2):
                self.pause("Corner failsafe triggered (top-left 0,0)")
                raise InputAbortedError("Corner failsafe triggered")
            if failsafe_on and expected_pos is not None:
                dist = math.hypot(cx - expected_pos[0], cy - expected_pos[1])
                if dist > 80:
                    self.pause(f"Human takeover detected during drag (cursor jumped {int(dist)}px)")
                    raise InputAbortedError("Human takeover detected")

    def mark_action_start(self) -> None:
        with self._state_lock:
            self._action_in_progress = True

    def mark_action_end(self, injected_pos: tuple[int, int] | None = None) -> None:
        with self._state_lock:
            self._action_in_progress = False
            if injected_pos is not None:
                self._last_injected_pos = injected_pos
                self._last_injected_at = time.monotonic()

    def check_failsafe_once(self) -> bool:
        """Single failsafe evaluation tick (exposed for deterministic unit testing)."""
        with self._state_lock:
            if self._paused or self._action_in_progress:
                return False
            failsafe_on = self._failsafe_enabled
            corner_on = self._corner_failsafe_enabled
            last_pos = self._last_injected_pos
            last_at = self._last_injected_at

        pos = self._cursor_provider()
        if pos is None:
            if corner_on or failsafe_on:
                self.pause("Secure Desktop / UAC prompt detected — auto-paused")
                return True
            return False

        cx, cy = pos

        if corner_on:
            in_corner = 0 <= cx <= 2 and 0 <= cy <= 2
            if in_corner and not self._in_corner_latch:
                self._in_corner_latch = True
                self.pause("Corner failsafe triggered (cursor moved to 0,0)")
                return True
            if not in_corner:
                self._in_corner_latch = False

        if failsafe_on and last_pos is not None:
            age = time.monotonic() - last_at
            if age <= 3.0:
                dist = math.hypot(cx - last_pos[0], cy - last_pos[1])
                if dist > 65:
                    self.pause(f"Human takeover detected (mouse moved {int(dist)}px)")
                    return True
            else:
                with self._state_lock:
                    self._last_injected_pos = None

        return False

    def record_log(
        self,
        *,
        category: Literal["mouse", "keyboard", "safety", "system"],
        action: str,
        details: str,
        monitor_id: int | None = None,
        status: Literal["ok", "blocked", "error"] = "ok",
    ) -> ActionLogEntry:
        with self._state_lock:
            entry = ActionLogEntry(
                id=self._next_log_id,
                timestamp=datetime.now(timezone.utc).astimezone().strftime("%H:%M:%S.%f")[:-3],
                category=category,
                action=action,
                details=details,
                monitor_id=monitor_id,
                status=status,
            )
            self._next_log_id += 1
            self._logs.append(entry)

        self._broadcast({"type": "log", "data": entry.model_dump()})
        return entry

    def get_logs(self, limit: int = 100) -> list[ActionLogEntry]:
        with self._state_lock:
            items = list(self._logs)
        return items[-limit:]

    def clear_logs(self) -> None:
        with self._state_lock:
            self._logs.clear()
        self._broadcast({"type": "logs_cleared", "data": {}})

    def export_logs(self, fmt: Literal["json", "markdown"] = "markdown") -> str:
        """Export the in-memory action audit log as JSON or a clean Markdown table."""
        import json as _json

        entries = self.get_logs(limit=1000)
        if fmt == "json":
            return _json.dumps([e.model_dump() for e in entries], indent=2, ensure_ascii=False)

        lines = [
            "# PC Control Bridge — Action Audit Log",
            "",
            "| # | Time | Category | Status | Monitor | Action | Details |",
            "|---:|---|---|---|---|---|---|",
        ]
        for e in entries:
            mon = f"#{e.monitor_id}" if e.monitor_id else "-"
            safe_details = e.details.replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {e.id} | {e.timestamp} | {e.category} | {e.status} | {mon} | `{e.action}` | {safe_details} |"
            )
        return "\n".join(lines) + "\n"

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def _broadcast(self, event: dict[str, Any]) -> None:
        if not self._subscribers:
            return
        loop = self._loop

        def _deliver() -> None:
            for q in list(self._subscribers):
                try:
                    q.put_nowait(event)
                except asyncio.QueueFull:
                    try:
                        q.get_nowait()
                        q.put_nowait(event)
                    except asyncio.QueueEmpty:
                        pass

        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(_deliver)
        else:
            _deliver()

    def _hotkey_loop(self) -> None:
        """Register global Windows emergency hotkeys (Ctrl+Alt+F12 and Pause)."""
        user32 = ctypes.windll.user32
        registered: list[tuple[int, str]] = []

        if user32.RegisterHotKey(None, HOTKEY_ID_CTRL_ALT_F12, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_F12):
            registered.append((HOTKEY_ID_CTRL_ALT_F12, "Ctrl+Alt+F12"))
        else:
            logger.warning("Could not register global hotkey Ctrl+Alt+F12")

        if user32.RegisterHotKey(None, HOTKEY_ID_PAUSE, MOD_NOREPEAT, VK_PAUSE):
            registered.append((HOTKEY_ID_PAUSE, "Pause"))
        else:
            logger.warning("Could not register global hotkey Pause")

        with self._state_lock:
            self._hotkeys_registered = [label for _, label in registered]

        msg = _MSG()
        try:
            while not self._stop_event.is_set():
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    if msg.message == WM_HOTKEY:
                        if msg.wParam == HOTKEY_ID_CTRL_ALT_F12:
                            self.pause("Emergency hotkey pressed (Ctrl+Alt+F12)")
                        elif msg.wParam == HOTKEY_ID_PAUSE:
                            self.pause("Emergency hotkey pressed (Pause)")
                time.sleep(0.05)
        finally:
            for hk_id, _ in registered:
                try:
                    user32.UnregisterHotKey(None, hk_id)
                except OSError:
                    pass

    def _failsafe_loop(self) -> None:
        """Periodically monitor cursor for corner failsafe or unexpected human takeover."""
        while not self._stop_event.is_set():
            try:
                self.check_failsafe_once()
            except Exception as exc:
                logger.debug("Failsafe check error: %s", exc)
            time.sleep(0.08)
