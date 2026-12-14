"""Native Windows input injection using ctypes SendInput (DPI & Unicode safe)."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import struct
import sys
import time
from typing import Callable, Iterator

# Architecture-safe pointer integer for INPUT union alignment (x64: sizeof(INPUT) == 40)
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

# Mouse flags
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

WHEEL_DELTA = 120

# Keyboard flags
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008
MAPVK_VK_TO_VSC = 0

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _INPUT_UNION),
    ]


# Virtual-Key codes mapping (logical keys, layout-friendly for hotkeys)
VK_MAP: dict[str, int] = {
    # Modifiers
    "ctrl": 0x11,
    "control": 0x11,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "alt": 0x12,
    "menu": 0x12,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "shift": 0x10,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "win": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "windows": 0x5B,
    "meta": 0x5B,
    "super": 0x5B,
    "cmd": 0x5B,
    # Control / whitespace
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "spacebar": 0x20,
    "backspace": 0x08,
    "bs": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "ins": 0x2D,
    # Navigation
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    # System / locks
    "capslock": 0x14,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "pause": 0x13,
    "apps": 0x5D,
    # Media
    "volumemute": 0xAD,
    "volumedown": 0xAE,
    "volumeup": 0xAF,
    "nexttrack": 0xB0,
    "prevtrack": 0xB1,
    "playpause": 0xB3,
    # Punctuation / OEM
    "plus": 0xBB,
    "=": 0xBB,
    "+": 0xBB,
    "minus": 0xBD,
    "-": 0xBD,
    ",": 0xBC,
    "comma": 0xBC,
    ".": 0xBE,
    "period": 0xBE,
    "/": 0xBF,
    "slash": 0xBF,
    ";": 0xBA,
    "'": 0xDE,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    "`": 0xC0,
}

# Letters a-z (0x41-0x5A) and digits 0-9 (0x30-0x39)
for _ch in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_ch] = ord(_ch.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)
    VK_MAP[f"num{_d}"] = 0x60 + int(_d)
# Function keys F1-F24 (0x70-0x87)
for _f in range(1, 25):
    VK_MAP[f"f{_f}"] = 0x6F + _f

EXTENDED_VKS: frozenset[int] = frozenset(
    {
        0x21,  # PageUp
        0x22,  # PageDown
        0x23,  # End
        0x24,  # Home
        0x25,  # Left
        0x26,  # Up
        0x27,  # Right
        0x28,  # Down
        0x2C,  # PrintScreen
        0x2D,  # Insert
        0x2E,  # Delete
        0x5B,  # LWin
        0x5C,  # RWin
        0x5D,  # Apps
        0x90,  # NumLock
        0xA3,  # RControl
        0xA5,  # RAlt
    }
)

BUTTON_FLAGS: dict[str, tuple[int, int]] = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


class InputAbortedError(RuntimeError):
    """Raised when an in-progress multi-step input action is aborted by the Kill Switch."""


def normalize_virtual_coords(
    abs_x: int,
    abs_y: int,
    v_left: int,
    v_top: int,
    v_width: int,
    v_height: int,
) -> tuple[int, int]:
    """Convert physical virtual-desktop pixel coordinates to Win32 [0..65535] SendInput coords.

    Uses pixel-center mapping so floor(nx * v_width / 65536) + v_left == abs_x bijectively
    across single and multi-monitor desktops, including negative monitor offsets.
    """
    if v_width <= 0 or v_height <= 0:
        raise ValueError(f"Invalid virtual desktop dimensions: {v_width}x{v_height}")

    nx = int(((abs_x - v_left) + 0.5) * 65536 / v_width)
    ny = int(((abs_y - v_top) + 0.5) * 65536 / v_height)
    nx = max(0, min(65535, nx))
    ny = max(0, min(65535, ny))
    return (nx, ny)


def resolve_vk(key_name: str) -> int:
    """Resolve a human-readable key name to a Windows Virtual-Key code."""
    normalized = key_name.strip().lower().replace(" ", "").replace("-", "").replace("_", "")
    if normalized in VK_MAP:
        return VK_MAP[normalized]
    raise ValueError(f"Unsupported key name: {key_name!r}")


class Win32InputController:
    """Pure ctypes Windows SendInput controller for reliable mouse and Unicode keyboard input."""

    def __init__(self) -> None:
        self._user32 = ctypes.windll.user32 if sys.platform == "win32" else None
        if self._user32 is not None:
            self._user32.SendInput.argtypes = [
                wintypes.UINT,
                ctypes.POINTER(INPUT),
                ctypes.c_int,
            ]
            self._user32.SendInput.restype = wintypes.UINT

    def _get_virtual_bounds(self) -> tuple[int, int, int, int]:
        if self._user32 is None:
            raise RuntimeError("Win32InputController requires Windows.")
        left = int(self._user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        top = int(self._user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        width = int(self._user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        height = int(self._user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        return (left, top, width, height)

    def _send_inputs(self, events: list[INPUT]) -> None:
        if self._user32 is None:
            raise RuntimeError("Win32InputController requires Windows.")
        if not events:
            return
        array_type = INPUT * len(events)
        arr = array_type(*events)
        sent = self._user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))
        if sent != len(events):
            err = ctypes.get_last_error()
            raise OSError(f"SendInput sent {sent}/{len(events)} events (win32 error={err})")

    def _make_mouse_move(self, abs_x: int, abs_y: int) -> INPUT:
        v_left, v_top, v_width, v_height = self._get_virtual_bounds()
        nx, ny = normalize_virtual_coords(abs_x, abs_y, v_left, v_top, v_width, v_height)
        return INPUT(
            type=INPUT_MOUSE,
            mi=MOUSEINPUT(
                dx=nx,
                dy=ny,
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                time=0,
                dwExtraInfo=0,
            ),
        )

    def _make_mouse_flag(self, flags: int, mouse_data: int = 0) -> INPUT:
        return INPUT(
            type=INPUT_MOUSE,
            mi=MOUSEINPUT(
                dx=0,
                dy=0,
                mouseData=mouse_data & 0xFFFFFFFF,
                dwFlags=flags,
                time=0,
                dwExtraInfo=0,
            ),
        )

    def _make_mouse_relative(self, dx: int, dy: int) -> INPUT:
        """Build a pure relative MOUSEEVENTF_MOVE packet for 3D camera rotation (FPS/Minecraft)."""
        return INPUT(
            type=INPUT_MOUSE,
            mi=MOUSEINPUT(
                dx=int(dx),
                dy=int(dy),
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE,
                time=0,
                dwExtraInfo=0,
            ),
        )

    def _make_vk_event(self, vk: int, key_up: bool = False, *, use_scancode: bool = False) -> INPUT:
        scan = int(self._user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)) if self._user32 else 0
        flags = 0
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        if use_scancode and scan > 0:
            flags |= KEYEVENTF_SCANCODE
            out_vk = 0
        else:
            out_vk = vk
        if key_up:
            flags |= KEYEVENTF_KEYUP
        return INPUT(
            type=INPUT_KEYBOARD,
            ki=KEYBDINPUT(wVk=out_vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0),
        )

    def _make_unicode_events(self, char: str) -> list[INPUT]:
        encoded = char.encode("utf-16-le")
        code_units = struct.unpack(f"<{len(encoded) // 2}H", encoded)
        events: list[INPUT] = []
        for unit in code_units:
            events.append(
                INPUT(
                    type=INPUT_KEYBOARD,
                    ki=KEYBDINPUT(wVk=0, wScan=unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0),
                )
            )
            events.append(
                INPUT(
                    type=INPUT_KEYBOARD,
                    ki=KEYBDINPUT(
                        wVk=0,
                        wScan=unit,
                        dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                        time=0,
                        dwExtraInfo=0,
                    ),
                )
            )
        return events

    def _sleep_with_abort(
        self,
        duration_s: float,
        abort_check: Callable[[], None] | None = None,
    ) -> None:
        """Sleep for duration_s in small slices, checking abort_check frequently for instant Kill Switch response."""
        if duration_s <= 0:
            return
        deadline = time.perf_counter() + duration_s
        while True:
            if abort_check is not None:
                abort_check()
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            time.sleep(min(0.025, remaining))

    def move(self, abs_x: int, abs_y: int) -> None:
        """Move cursor to exact virtual-desktop physical pixel coordinates."""
        self._send_inputs([self._make_mouse_move(abs_x, abs_y)])

    def mouse_look(
        self,
        dx: int,
        dy: int,
        *,
        steps: int = 12,
        duration_ms: int = 140,
        abort_check: Callable[[], None] | None = None,
    ) -> None:
        """Send smooth relative mouse movement for 3D camera rotation (Minecraft, FPS, TPS).

        Distributes (dx, dy) evenly across `steps` with exact integer accumulation so total
        displacement equals (dx, dy) with zero rounding loss.
        """
        if dx == 0 and dy == 0:
            return
        n_steps = max(1, min(80, int(steps)))
        step_sleep = max(0.0, (duration_ms / 1000.0) / n_steps) if n_steps > 1 else 0.0

        sent_x = 0
        sent_y = 0
        for i in range(1, n_steps + 1):
            if abort_check is not None:
                abort_check()
            target_x = round(dx * (i / n_steps))
            target_y = round(dy * (i / n_steps))
            inc_x = target_x - sent_x
            inc_y = target_y - sent_y
            sent_x = target_x
            sent_y = target_y
            if inc_x != 0 or inc_y != 0:
                self._send_inputs([self._make_mouse_relative(inc_x, inc_y)])
            if step_sleep > 0 and i < n_steps:
                self._sleep_with_abort(step_sleep, abort_check=abort_check)

    @contextmanager
    def hold_keys(
        self,
        keys: list[str] | None,
        *,
        use_scancode: bool = False,
        abort_check: Callable[[], None] | None = None,
    ) -> Iterator[None]:
        """Hold keys down while executing a nested action (e.g. sprint while looking or clicking)."""
        if not keys:
            yield
            return
        vks = [resolve_vk(k) for k in keys]
        pressed: list[int] = []
        try:
            for vk in vks:
                if abort_check is not None:
                    abort_check()
                self._send_inputs([self._make_vk_event(vk, key_up=False, use_scancode=use_scancode)])
                pressed.append(vk)
                time.sleep(0.01)
            yield
        finally:
            for vk in reversed(pressed):
                try:
                    self._send_inputs([self._make_vk_event(vk, key_up=True, use_scancode=use_scancode)])
                    time.sleep(0.008)
                except OSError:
                    pass

    def click(
        self,
        abs_x: int,
        abs_y: int,
        button: str = "left",
        clicks: int = 1,
        hold_ms: int = 15,
        abort_check: Callable[[], None] | None = None,
    ) -> None:
        """Move to (abs_x, abs_y) and click/hold the requested button N times (always releasing on abort)."""
        if button not in BUTTON_FLAGS:
            raise ValueError(f"Unsupported mouse button: {button!r}")
        down_flag, up_flag = BUTTON_FLAGS[button]
        hold_s = max(0.0, hold_ms / 1000.0)

        self.move(abs_x, abs_y)
        time.sleep(0.015)

        for i in range(clicks):
            if abort_check is not None:
                abort_check()
            self._send_inputs([self._make_mouse_flag(down_flag)])
            try:
                self._sleep_with_abort(hold_s, abort_check=abort_check)
            finally:
                # Always release the mouse button even if aborted mid-hold
                self._send_inputs([self._make_mouse_flag(up_flag)])
            if i + 1 < clicks:
                time.sleep(0.035)

    def drag(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        button: str = "left",
        duration_ms: int = 250,
        abort_check: Callable[[int, int], None] | None = None,
    ) -> None:
        """Smoothly drag from start to end, always releasing the button even if aborted."""
        if button not in BUTTON_FLAGS:
            raise ValueError(f"Unsupported mouse button: {button!r}")
        down_flag, up_flag = BUTTON_FLAGS[button]

        steps = max(6, min(60, duration_ms // 12))
        step_sleep = (duration_ms / 1000.0) / steps

        self.move(start_x, start_y)
        time.sleep(0.02)
        self._send_inputs([self._make_mouse_flag(down_flag)])
        try:
            time.sleep(0.02)
            for step in range(1, steps + 1):
                ratio = step / steps
                cur_x = round(start_x + (end_x - start_x) * ratio)
                cur_y = round(start_y + (end_y - start_y) * ratio)
                if abort_check is not None:
                    abort_check(cur_x, cur_y)
                self.move(cur_x, cur_y)
                time.sleep(step_sleep)
        finally:
            # Always release button so it can never remain stuck down
            self._send_inputs([self._make_mouse_flag(up_flag)])

    def scroll(
        self,
        delta_y: int = 0,
        delta_x: int = 0,
        abs_x: int | None = None,
        abs_y: int | None = None,
    ) -> None:
        """Scroll vertically and/or horizontally, optionally moving the cursor first."""
        if abs_x is not None and abs_y is not None:
            self.move(abs_x, abs_y)
            time.sleep(0.015)

        events: list[INPUT] = []
        if delta_y != 0:
            events.append(self._make_mouse_flag(MOUSEEVENTF_WHEEL, delta_y * WHEEL_DELTA))
        if delta_x != 0:
            events.append(self._make_mouse_flag(MOUSEEVENTF_HWHEEL, delta_x * WHEEL_DELTA))
        if events:
            self._send_inputs(events)

    def type_text(
        self,
        text: str,
        interval_ms: int = 8,
        press_enter: bool = False,
        abort_check: Callable[[], None] | None = None,
    ) -> None:
        """Type arbitrary Unicode text independent of active keyboard layout (AZERTY/QWERTY/etc.)."""
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        delay_s = max(0.0, interval_ms / 1000.0)

        for char in normalized:
            if abort_check is not None:
                abort_check()

            if char == "\n":
                self._send_inputs(
                    [self._make_vk_event(VK_MAP["enter"], False), self._make_vk_event(VK_MAP["enter"], True)]
                )
            elif char == "\t":
                self._send_inputs(
                    [self._make_vk_event(VK_MAP["tab"], False), self._make_vk_event(VK_MAP["tab"], True)]
                )
            else:
                self._send_inputs(self._make_unicode_events(char))

            if delay_s > 0:
                time.sleep(delay_s)

        if press_enter:
            if abort_check is not None:
                abort_check()
            self._send_inputs(
                [self._make_vk_event(VK_MAP["enter"], False), self._make_vk_event(VK_MAP["enter"], True)]
            )

    def hotkey(
        self,
        keys: list[str],
        hold_ms: int = 20,
        use_scancode: bool = False,
        abort_check: Callable[[], None] | None = None,
    ) -> None:
        """Press and hold a combination of keys for hold_ms, always releasing all keys in reverse order."""
        if not keys:
            raise ValueError("Hotkey list cannot be empty.")

        vks = [resolve_vk(k) for k in keys]
        hold_s = max(0.0, hold_ms / 1000.0)
        pressed: list[int] = []
        try:
            for vk in vks:
                if abort_check is not None:
                    abort_check()
                self._send_inputs([self._make_vk_event(vk, key_up=False, use_scancode=use_scancode)])
                pressed.append(vk)
                time.sleep(0.012)
            self._sleep_with_abort(hold_s, abort_check=abort_check)
        finally:
            for vk in reversed(pressed):
                try:
                    self._send_inputs([self._make_vk_event(vk, key_up=True, use_scancode=use_scancode)])
                    time.sleep(0.008)
                except OSError:
                    pass
