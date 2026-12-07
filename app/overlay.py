"""Click-through Win32 visual overlay showing AI-controlled monitor border and click ripples.

Pure ctypes Win32 GDI implementation using WS_EX_LAYERED | WS_EX_TRANSPARENT |
WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE with color-key transparency.
Never steals focus, never blocks user clicks, and degrades safely on headless runners.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import sys
import threading
import time
from typing import Any

from app.models import MonitorInfo

logger = logging.getLogger(__name__)

# Win32 window & GDI constants
WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

LWA_COLORKEY = 0x00000001
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
HWND_TOPMOST = -1

WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_TIMER = 0x0113
WM_USER_UPDATE = 0x0400 + 42

PS_SOLID = 0
NULL_BRUSH = 5
TRANSPARENT_BK = 1
DT_CENTER = 0x0001
DT_VCENTER = 0x0004
DT_SINGLELINE = 0x0020

# Color-key magenta (RGB(255, 0, 255) -> 0x00FF00FF in COLORREF BGR)
COLORKEY_BGR = 0x00FF00FF
COLOR_ACTIVE_BGR = 0x0081B910   # Emerald #10b981 in BGR
COLOR_PAUSED_BGR = 0x004444EF   # Crimson #ef4444 in BGR
COLOR_PILL_BG_BGR = 0x00221811  # Dark slate #111822 in BGR
COLOR_TEXT_BGR = 0x00FFFFFF     # White
COLOR_RIPPLE_BGR = 0x00F6B538   # Sky/cyan #38b5f6 in BGR

RIPPLE_DURATION_S = 0.50


def _rgb(r: int, g: int, b: int) -> int:
    return (r & 0xFF) | ((g & 0xFF) << 8) | ((b & 0xFF) << 16)


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", _RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", wintypes.BYTE * 32),
    ]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class VisualOverlay:
    """Thread-safe click-through overlay highlighting the AI-controlled monitor."""

    def __init__(self, *, allow_win32_window: bool = True) -> None:
        self._lock = threading.RLock()
        self._allow_win32 = allow_win32_window and (sys.platform == "win32")
        self._enabled: bool = False
        self._paused: bool = True
        self._monitor: MonitorInfo | None = None
        self._ripples: list[tuple[int, int, float]] = []

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd: int | None = None
        self._wndproc_ref: Any = None

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled: bool, *, monitor: MonitorInfo | None = None, paused: bool | None = None) -> bool:
        """Enable or disable the click-through overlay cleanly."""
        with self._lock:
            if monitor is not None:
                self._monitor = monitor
            if paused is not None:
                self._paused = paused
            prev = self._enabled
            self._enabled = bool(enabled)

        if self._enabled and not prev:
            self._start_thread()
        elif not self._enabled and prev:
            self.stop()
        elif self._enabled:
            self._signal_redraw()
        return self._enabled

    def update_state(self, *, monitor: MonitorInfo | None = None, paused: bool | None = None) -> None:
        with self._lock:
            if monitor is not None:
                self._monitor = monitor
            if paused is not None:
                self._paused = paused
            active = self._enabled
        if active:
            self._signal_redraw()

    def notify_click(self, abs_x: int, abs_y: int) -> None:
        """Record a click ripple at virtual-desktop coordinates (abs_x, abs_y)."""
        now = time.monotonic()
        with self._lock:
            if not self._enabled:
                return
            self._ripples = [r for r in self._ripples if now - r[2] < RIPPLE_DURATION_S]
            self._ripples.append((int(abs_x), int(abs_y), now))
        self._signal_redraw()

    def stop(self) -> None:
        self._stop_event.set()
        hwnd = self._hwnd
        if hwnd and self._allow_win32:
            try:
                ctypes.windll.user32.PostMessageW(hwnd, WM_DESTROY, 0, 0)
            except Exception:
                pass
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=1.5)
        self._thread = None
        self._hwnd = None

    def _start_thread(self) -> None:
        if not self._allow_win32:
            return
        if self._thread and self._thread.is_alive():
            self._signal_redraw()
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._window_loop, name="pcb-visual-overlay", daemon=True)
        self._thread.start()

    def _signal_redraw(self) -> None:
        hwnd = self._hwnd
        if hwnd and self._allow_win32:
            try:
                ctypes.windll.user32.PostMessageW(hwnd, WM_USER_UPDATE, 0, 0)
            except Exception:
                pass

    def _window_loop(self) -> None:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t

        hinstance = kernel32.GetModuleHandleW(None)
        class_name = f"PcbVisualOverlay_{threading.get_ident()}"

        def _paint(hwnd: int) -> None:
            ps = _PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            if not hdc:
                return
            try:
                with self._lock:
                    mon = self._monitor
                    paused = self._paused
                    now = time.monotonic()
                    self._ripples = [r for r in self._ripples if now - r[2] < RIPPLE_DURATION_S]
                    ripples = list(self._ripples)

                w = mon.width if mon else 800
                h = mon.height if mon else 600
                mon_left = mon.left if mon else 0
                mon_top = mon.top if mon else 0

                # Clear full window with transparent color key
                bg_brush = gdi32.CreateSolidBrush(COLORKEY_BGR)
                full_rc = _RECT(0, 0, w, h)
                user32.FillRect(hdc, ctypes.byref(full_rc), bg_brush)
                gdi32.DeleteObject(bg_brush)

                # Border around controlled monitor
                border_color = COLOR_PAUSED_BGR if paused else COLOR_ACTIVE_BGR
                pen = gdi32.CreatePen(PS_SOLID, 6, border_color)
                old_pen = gdi32.SelectObject(hdc, pen)
                old_brush = gdi32.SelectObject(hdc, gdi32.GetStockObject(NULL_BRUSH))
                gdi32.Rectangle(hdc, 3, 3, max(10, w - 3), max(10, h - 3))
                gdi32.SelectObject(hdc, old_brush)
                gdi32.SelectObject(hdc, old_pen)
                gdi32.DeleteObject(pen)

                # Compact top-center status pill
                pill_w = min(380, max(200, w - 40))
                pill_h = 26
                pill_x = max(8, (w - pill_w) // 2)
                pill_rc = _RECT(pill_x, 8, pill_x + pill_w, 8 + pill_h)
                pill_brush = gdi32.CreateSolidBrush(COLOR_PILL_BG_BGR)
                user32.FillRect(hdc, ctypes.byref(pill_rc), pill_brush)
                gdi32.DeleteObject(pill_brush)

                pill_pen = gdi32.CreatePen(PS_SOLID, 2, border_color)
                old_p2 = gdi32.SelectObject(hdc, pill_pen)
                old_b2 = gdi32.SelectObject(hdc, gdi32.GetStockObject(NULL_BRUSH))
                gdi32.Rectangle(hdc, pill_rc.left, pill_rc.top, pill_rc.right, pill_rc.bottom)
                gdi32.SelectObject(hdc, old_b2)
                gdi32.SelectObject(hdc, old_p2)
                gdi32.DeleteObject(pill_pen)

                mon_label = f"#{mon.id}" if mon else ""
                label = (
                    f"AI PAUSED {mon_label} — Safe Mode"
                    if paused
                    else f"AI CONTROL ACTIVE {mon_label} — Ctrl+Alt+F12 / Pause"
                )
                gdi32.SetBkMode(hdc, TRANSPARENT_BK)
                gdi32.SetTextColor(hdc, COLOR_TEXT_BGR)
                user32.DrawTextW(hdc, label, -1, ctypes.byref(pill_rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)

                # Draw active click ripples
                for rx, ry, ts in ripples:
                    lx = rx - mon_left
                    ly = ry - mon_top
                    if 0 <= lx <= w and 0 <= ly <= h:
                        progress = min(1.0, max(0.0, (now - ts) / RIPPLE_DURATION_S))
                        radius = int(10 + progress * 28)
                        r_pen = gdi32.CreatePen(PS_SOLID, 3, COLOR_RIPPLE_BGR)
                        old_rp = gdi32.SelectObject(hdc, r_pen)
                        old_rb = gdi32.SelectObject(hdc, gdi32.GetStockObject(NULL_BRUSH))
                        gdi32.Ellipse(hdc, lx - radius, ly - radius, lx + radius, ly + radius)
                        gdi32.SelectObject(hdc, old_rb)
                        gdi32.SelectObject(hdc, old_rp)
                        gdi32.DeleteObject(r_pen)
            finally:
                user32.EndPaint(hwnd, ctypes.byref(ps))

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_PAINT:
                _paint(hwnd)
                return 0
            if msg == WM_USER_UPDATE:
                with self._lock:
                    mon = self._monitor
                if mon is not None:
                    user32.SetWindowPos(
                        hwnd,
                        HWND_TOPMOST,
                        mon.left,
                        mon.top,
                        mon.width,
                        mon.height,
                        SWP_NOACTIVATE | SWP_SHOWWINDOW,
                    )
                user32.InvalidateRect(hwnd, None, True)
                return 0
            if msg == WM_TIMER:
                with self._lock:
                    has_ripples = bool(self._ripples)
                if has_ripples:
                    user32.InvalidateRect(hwnd, None, True)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = WNDPROC(_wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinstance
        wc.lpszClassName = class_name
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            logger.debug("Overlay RegisterClassExW failed")
            return

        with self._lock:
            mon = self._monitor
        x = mon.left if mon else 0
        y = mon.top if mon else 0
        w = mon.width if mon else 800
        h = mon.height if mon else 600

        ex_style = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        hwnd = user32.CreateWindowExW(
            ex_style,
            class_name,
            "PC Control Bridge Overlay",
            WS_POPUP | WS_VISIBLE,
            x,
            y,
            w,
            h,
            None,
            None,
            hinstance,
            None,
        )
        if not hwnd:
            logger.debug("Overlay CreateWindowExW failed (headless or restricted desktop)")
            user32.UnregisterClassW(class_name, hinstance)
            return

        self._hwnd = int(hwnd)
        user32.SetLayeredWindowAttributes(hwnd, COLORKEY_BGR, 0, LWA_COLORKEY)
        user32.SetTimer(hwnd, 1, 45, None)
        user32.InvalidateRect(hwnd, None, True)

        msg = _MSG()
        try:
            while not self._stop_event.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            try:
                user32.KillTimer(hwnd, 1)
                user32.DestroyWindow(hwnd)
                user32.UnregisterClassW(class_name, hinstance)
            except Exception:
                pass
            self._hwnd = None
