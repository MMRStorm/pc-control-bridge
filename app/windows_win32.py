"""Pure ctypes Win32 window management and Unicode clipboard helpers."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import sys

from app.models import MonitorInfo, WindowInfo

# Win32 constants
SW_RESTORE = 9
SW_MAXIMIZE = 3
SWP_NOZORDER = 0x0004
SWP_SHOWWINDOW = 0x0040
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

MAX_CLIPBOARD_CHARS = 16000


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


def _monitor_for_point(monitors: list[MonitorInfo], x: int, y: int) -> int | None:
    for m in monitors:
        if m.left <= x < m.left + m.width and m.top <= y < m.top + m.height:
            return m.id
    return monitors[0].id if monitors else None


def _get_process_name(pid: int) -> str:
    if sys.platform != "win32" or pid <= 0:
        return ""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(handle)


def list_windows(monitors: list[MonitorInfo], *, max_windows: int = 60) -> list[WindowInfo]:
    """Enumerate visible user top-level Windows applications with their assigned monitor ID."""
    if sys.platform != "win32":
        return []

    user32 = ctypes.windll.user32
    results: list[WindowInfo] = []

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if len(results) >= max_windows:
            return False
        if not user32.IsWindowVisible(hwnd):
            return True
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if ex_style & WS_EX_TOOLWINDOW:
            return True

        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True

        rect = _RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        width = int(rect.right - rect.left)
        height = int(rect.bottom - rect.top)
        is_min = bool(user32.IsIconic(hwnd))
        if not is_min and (width < 60 or height < 40):
            return True

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = _get_process_name(int(pid.value))
        if proc_name.lower() in {"textinputhost.exe", "applicationframehost.exe"} and width <= 0:
            return True

        cx = int(rect.left + width // 2)
        cy = int(rect.top + height // 2)
        mon_id = _monitor_for_point(monitors, cx, cy) if not is_min else None

        results.append(
            WindowInfo(
                hwnd=int(hwnd),
                title=title[:160],
                process_name=proc_name,
                monitor_id=mon_id,
                left=int(rect.left),
                top=int(rect.top),
                width=max(0, width),
                height=max(0, height),
                is_minimized=is_min,
                is_maximized=bool(user32.IsZoomed(hwnd)),
            )
        )
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return results


def get_foreground_window_monitor(monitors: list[MonitorInfo]) -> int | None:
    """Return the monitor_id containing the currently focused Windows window, if determinable."""
    if sys.platform != "win32" or not monitors:
        return None
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    rect = _RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    cx = int((rect.left + rect.right) // 2)
    cy = int((rect.top + rect.bottom) // 2)
    return _monitor_for_point(monitors, cx, cy)


def focus_window(hwnd: int) -> None:
    """Restore (if minimized) and bring a top-level window to the foreground."""
    if sys.platform != "win32":
        raise RuntimeError("Window management requires Windows.")
    user32 = ctypes.windll.user32
    if not user32.IsWindow(hwnd):
        raise ValueError(f"Window handle {hwnd} does not exist.")
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)


def move_window_to_monitor(hwnd: int, monitor: MonitorInfo, *, maximize: bool = True) -> None:
    """Move a top-level window cleanly onto the target monitor and optionally maximize it."""
    if sys.platform != "win32":
        raise RuntimeError("Window management requires Windows.")
    user32 = ctypes.windll.user32
    if not user32.IsWindow(hwnd):
        raise ValueError(f"Window handle {hwnd} does not exist.")

    # Restore first if minimized or maximized on another display so SetWindowPos relocates it reliably
    if user32.IsIconic(hwnd) or user32.IsZoomed(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)

    margin_x = min(40, monitor.width // 12)
    margin_y = min(30, monitor.height // 12)
    target_w = max(320, monitor.width - margin_x * 2)
    target_h = max(240, monitor.height - margin_y * 2)
    target_x = monitor.left + margin_x
    target_y = monitor.top + margin_y

    ok = user32.SetWindowPos(
        hwnd,
        0,
        target_x,
        target_y,
        target_w,
        target_h,
        SWP_NOZORDER | SWP_SHOWWINDOW,
    )
    if not ok:
        raise RuntimeError(f"SetWindowPos failed for window {hwnd} (elevated or protected window).")

    if maximize:
        user32.ShowWindow(hwnd, SW_MAXIMIZE)
    user32.SetForegroundWindow(hwnd)


def get_clipboard_text() -> str:
    """Read UTF-16 Unicode text from the Windows clipboard safely."""
    if sys.platform != "win32":
        return ""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]

    if not user32.OpenClipboard(None):
        raise RuntimeError("Could not open Windows clipboard (busy).")
    try:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            text = ctypes.wstring_at(ptr)
            return text[:MAX_CLIPBOARD_CHARS]
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text: str) -> None:
    """Write UTF-16 Unicode text to the Windows clipboard safely."""
    if sys.platform != "win32":
        raise RuntimeError("Windows clipboard requires Windows.")
    if len(text) > MAX_CLIPBOARD_CHARS:
        raise ValueError(f"Clipboard text exceeds maximum length ({MAX_CLIPBOARD_CHARS} chars).")

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE

    encoded = (text + "\x00").encode("utf-16-le")
    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
    if not hmem:
        raise RuntimeError("GlobalAlloc failed while setting clipboard.")
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        raise RuntimeError("GlobalLock failed while setting clipboard.")
    try:
        ctypes.memmove(ptr, encoded, len(encoded))
    finally:
        kernel32.GlobalUnlock(hmem)

    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(hmem)
        raise RuntimeError("Could not open Windows clipboard (busy).")
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
            kernel32.GlobalFree(hmem)
            raise RuntimeError("SetClipboardData failed.")
    finally:
        user32.CloseClipboard()
