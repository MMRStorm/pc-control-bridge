"""Multi-monitor Windows screen capture with Per-Monitor V2 DPI awareness."""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import io
import logging
import sys
import time
from typing import AsyncGenerator

import mss
from PIL import Image, ImageChops, ImageDraw

from app.models import MonitorInfo
from app.vdd import is_virtual_display_name

logger = logging.getLogger(__name__)
_MSS_CLS = getattr(mss, "MSS", mss.mss)

_DPI_INITIALIZED = False

# Win32 constants
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
PROCESS_PER_MONITOR_DPI_AWARE = 2
MDT_EFFECTIVE_DPI = 0
MONITORINFOF_PRIMARY = 0x00000001
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", ctypes.c_wchar * 32),
    ]


class _DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("DeviceName", ctypes.c_wchar * 32),
        ("DeviceString", ctypes.c_wchar * 128),
        ("StateFlags", wintypes.DWORD),
        ("DeviceID", ctypes.c_wchar * 128),
        ("DeviceKey", ctypes.c_wchar * 128),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


def init_dpi_awareness() -> str:
    """Enable Per-Monitor V2 DPI awareness so all capture and input coordinates are physical pixels."""
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED or sys.platform != "win32":
        return "already_initialized" if _DPI_INITIALIZED else "non_windows"

    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            _DPI_INITIALIZED = True
            return "per_monitor_v2"
    except (AttributeError, OSError):
        pass

    try:
        shcore = ctypes.windll.shcore
        if shcore.SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE) == 0:
            _DPI_INITIALIZED = True
            return "per_monitor_v1"
    except (AttributeError, OSError):
        pass

    try:
        user32.SetProcessDPIAware()
        _DPI_INITIALIZED = True
        return "system_aware"
    except (AttributeError, OSError):
        return "unavailable"


def get_virtual_desktop_bounds() -> dict[str, int]:
    """Return physical pixel bounds of the entire Windows virtual desktop."""
    if sys.platform == "win32":
        user32 = ctypes.windll.user32
        left = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        top = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        width = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        height = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        if width > 0 and height > 0:
            return {"left": left, "top": top, "width": width, "height": height}

    with _MSS_CLS() as sct:
        v = sct.monitors[0]
        return {
            "left": int(v["left"]),
            "top": int(v["top"]),
            "width": int(v["width"]),
            "height": int(v["height"]),
        }


def get_cursor_position_checked() -> tuple[int, int] | None:
    """Return physical cursor position, or None if Windows blocked GetCursorPos (e.g. UAC / Secure Desktop)."""
    if sys.platform != "win32":
        return (0, 0)
    pt = _POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return None


def get_cursor_position() -> tuple[int, int]:
    """Return current Windows cursor position in physical virtual-desktop coordinates."""
    pos = get_cursor_position_checked()
    return pos if pos is not None else (0, 0)


def _query_win32_monitor_metadata() -> dict[tuple[int, int, int, int], dict[str, object]]:
    """Query Win32 EnumDisplayMonitors + GetDpiForMonitor + EnumDisplayDevicesW keyed by rect."""
    if sys.platform != "win32":
        return {}

    user32 = ctypes.windll.user32
    shcore = getattr(ctypes.windll, "shcore", None)
    metadata: dict[tuple[int, int, int, int], dict[str, object]] = {}

    adapter_by_device: dict[str, str] = {}
    try:
        idx = 0
        while True:
            dd = _DISPLAY_DEVICEW()
            dd.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
            if not user32.EnumDisplayDevicesW(None, idx, ctypes.byref(dd), 0):
                break
            if dd.DeviceName:
                adapter_by_device[dd.DeviceName] = dd.DeviceString.strip()
            idx += 1
    except OSError:
        pass

    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(_RECT),
        wintypes.LPARAM,
    )

    def _callback(hmonitor: int, _hdc: int, _rect_ptr: object, _lparam: int) -> bool:
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if not user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            return True

        left = int(info.rcMonitor.left)
        top = int(info.rcMonitor.top)
        width = int(info.rcMonitor.right - info.rcMonitor.left)
        height = int(info.rcMonitor.bottom - info.rcMonitor.top)
        device_name = info.szDevice.strip()
        is_primary = bool(info.dwFlags & MONITORINFOF_PRIMARY)

        dpi = 96
        if shcore is not None:
            dpi_x = wintypes.UINT(96)
            dpi_y = wintypes.UINT(96)
            try:
                if shcore.GetDpiForMonitor(hmonitor, MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
                    dpi = int(dpi_x.value) or 96
            except (AttributeError, OSError):
                dpi = 96

        monitor_friendly = ""
        try:
            dd_mon = _DISPLAY_DEVICEW()
            dd_mon.cb = ctypes.sizeof(_DISPLAY_DEVICEW)
            if user32.EnumDisplayDevicesW(device_name, 0, ctypes.byref(dd_mon), 0):
                monitor_friendly = dd_mon.DeviceString.strip()
        except OSError:
            pass

        adapter_name = adapter_by_device.get(device_name, "")
        metadata[(left, top, width, height)] = {
            "device_name": device_name,
            "monitor_friendly": monitor_friendly,
            "adapter_name": adapter_name,
            "is_primary": is_primary,
            "dpi": dpi,
            "scale_percent": round(dpi * 100 / 96),
        }
        return True

    try:
        cb = MONITORENUMPROC(_callback)
        user32.EnumDisplayMonitors(0, 0, cb, 0)
    except OSError as exc:
        logger.warning("EnumDisplayMonitors failed: %s", exc)

    return metadata


def monitor_to_virtual(monitor: MonitorInfo, x: int, y: int) -> tuple[int, int]:
    """Validate and convert monitor-local physical pixels (x, y) to virtual desktop coordinates."""
    if not (0 <= x < monitor.width and 0 <= y < monitor.height):
        raise ValueError(
            f"Coordinates ({x}, {y}) are outside monitor {monitor.id} bounds "
            f"(0..{monitor.width - 1}, 0..{monitor.height - 1})."
        )
    return (monitor.left + x, monitor.top + y)


def virtual_to_monitor(monitor: MonitorInfo, abs_x: int, abs_y: int) -> tuple[int, int] | None:
    """Convert virtual desktop coordinates to monitor-local pixels, or None if outside monitor."""
    local_x = abs_x - monitor.left
    local_y = abs_y - monitor.top
    if 0 <= local_x < monitor.width and 0 <= local_y < monitor.height:
        return (local_x, local_y)
    return None


def _draw_coordinate_grid(
    image: Image.Image,
    step: int = 200,
    origin_x: int = 0,
    origin_y: int = 0,
) -> Image.Image:
    """Draw a semi-transparent coordinate grid labeled in true monitor-local physical pixels."""
    base = image.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    width, height = base.size

    # Use a finer 50-100px step when zoomed into a small crop region
    effective_step = 50 if width <= 400 else 100 if width <= 800 else step
    line_color = (56, 189, 248, 115)
    label_bg = (15, 23, 42, 190)
    label_fg = (241, 245, 249, 245)

    first_x = ((origin_x // effective_step) + 1) * effective_step
    for mon_x in range(first_x, origin_x + width, effective_step):
        x = mon_x - origin_x
        draw.line([(x, 0), (x, height)], fill=line_color, width=1)
        draw.rectangle([(x + 2, 2), (x + 42, 16)], fill=label_bg)
        draw.text((x + 5, 4), str(mon_x), fill=label_fg)

    first_y = ((origin_y // effective_step) + 1) * effective_step
    for mon_y in range(first_y, origin_y + height, effective_step):
        y = mon_y - origin_y
        draw.line([(0, y), (width, y)], fill=line_color, width=1)
        draw.rectangle([(2, y + 2), (42, y + 16)], fill=label_bg)
        draw.text((5, y + 4), str(mon_y), fill=label_fg)

    return Image.alpha_composite(base, overlay).convert("RGB")


def compute_frame_diff_score(img_a: Image.Image, img_b: Image.Image) -> float:
    """Compute fast mean-absolute grayscale pixel difference (0..255) between two frames."""
    size = (160, 90)
    a = img_a.convert("L").resize(size, Image.Resampling.BILINEAR).tobytes()
    b = img_b.convert("L").resize(size, Image.Resampling.BILINEAR).tobytes()
    total = sum(abs(x - y) for x, y in zip(a, b))
    return total / len(a)


def compute_changed_bbox(
    img_before: Image.Image,
    img_after: Image.Image,
    *,
    pixel_threshold: int = 18,
    pad: int = 48,
    min_size: int = 180,
    max_area_ratio: float = 0.65,
) -> tuple[int, int, int, int] | None:
    """Return a padded (x, y, w, h) bounding box of the visually changed region, or None for full frame.

    Uses Pillow C-level ImageChops.difference on a downscaled grayscale proxy (~3ms) and maps back
    to native monitor pixels. Returns None if nothing changed or if >65% of the screen changed.
    """
    if img_before.size != img_after.size:
        return None
    full_w, full_h = img_after.size
    if full_w < 64 or full_h < 64:
        return None

    proxy_w = min(320, full_w)
    proxy_h = max(1, int(full_h * (proxy_w / full_w)))
    a = img_before.convert("L").resize((proxy_w, proxy_h), Image.Resampling.BILINEAR)
    b = img_after.convert("L").resize((proxy_w, proxy_h), Image.Resampling.BILINEAR)
    diff = ImageChops.difference(a, b)
    mask = diff.point(lambda p: 255 if p >= pixel_threshold else 0)
    bbox = mask.getbbox()
    if bbox is None:
        return None

    sx = full_w / proxy_w
    sy = full_h / proxy_h
    x0 = max(0, int(bbox[0] * sx) - pad)
    y0 = max(0, int(bbox[1] * sy) - pad)
    x1 = min(full_w, int(bbox[2] * sx) + pad)
    y1 = min(full_h, int(bbox[3] * sy) + pad)

    rw = x1 - x0
    rh = y1 - y0
    if rw < min_size:
        extra = (min_size - rw) // 2
        x0 = max(0, x0 - extra)
        x1 = min(full_w, x0 + min_size)
        rw = x1 - x0
    if rh < min_size:
        extra = (min_size - rh) // 2
        y0 = max(0, y0 - extra)
        y1 = min(full_h, y0 + min_size)
        rh = y1 - y0

    if (rw * rh) / float(full_w * full_h) > max_area_ratio:
        return None
    return (x0, y0, max(32, rw), max(32, rh))


def compute_color_match_percent(
    img: Image.Image,
    target_rgb: tuple[int, int, int],
    *,
    tolerance: int = 35,
) -> float:
    """Compute percentage (0..100) of pixels in `img` matching `target_rgb` within `tolerance`."""
    thumb = img.convert("RGB")
    if thumb.width > 64 or thumb.height > 64:
        thumb = thumb.resize((min(64, thumb.width), min(64, thumb.height)), Image.Resampling.BILINEAR)
    tr, tg, tb = int(target_rgb[0]), int(target_rgb[1]), int(target_rgb[2])
    tol = max(1, int(tolerance))
    raw = thumb.tobytes()
    total = len(raw) // 3
    if total == 0:
        return 0.0
    hits = 0
    for i in range(0, len(raw), 3):
        if abs(raw[i] - tr) <= tol and abs(raw[i + 1] - tg) <= tol and abs(raw[i + 2] - tb) <= tol:
            hits += 1
    return (hits * 100.0) / total


TURBO_MAX_WIDTH = 768
TURBO_QUALITY = 55


class ScreenCaptureService:
    """Thread-safe multi-monitor capture service built on mss + Pillow."""

    def __init__(self) -> None:
        self.dpi_mode = init_dpi_awareness()

    def list_monitors(self) -> list[MonitorInfo]:
        """Enumerate all connected physical and virtual monitors with DPI & friendly names."""
        win32_meta = _query_win32_monitor_metadata()
        monitors: list[MonitorInfo] = []

        with _MSS_CLS() as sct:
            for idx, mon in enumerate(sct.monitors[1:], start=1):
                left = int(mon["left"])
                top = int(mon["top"])
                width = int(mon["width"])
                height = int(mon["height"])
                meta = win32_meta.get((left, top, width, height), {})

                device_name = str(meta.get("device_name", f"DISPLAY{idx}"))
                adapter_name = str(meta.get("adapter_name", ""))
                friendly = str(mon.get("name") or meta.get("monitor_friendly") or "").strip()
                is_primary = bool(meta.get("is_primary", mon.get("is_primary", left == 0 and top == 0)))
                is_virtual = is_virtual_display_name(adapter_name, friendly, device_name)
                dpi = int(meta.get("dpi", 96))
                scale_percent = int(meta.get("scale_percent", 100))

                # Build a clear, human-readable monitor label highlighting virtual displays
                label_parts = [f"Monitor {idx}"]
                if is_primary:
                    label_parts.append("Primary")
                if is_virtual:
                    label_parts.append(f"Virtual ({adapter_name or friendly or 'VDD'})")
                elif friendly and friendly.lower() != "generic pnp monitor":
                    label_parts.append(friendly)
                elif not is_primary and adapter_name:
                    label_parts.append(adapter_name)

                monitors.append(
                    MonitorInfo(
                        id=idx,
                        name=" — ".join(label_parts),
                        device_name=device_name,
                        adapter_name=adapter_name,
                        is_primary=is_primary,
                        is_virtual=is_virtual,
                        left=left,
                        top=top,
                        width=width,
                        height=height,
                        dpi=dpi,
                        scale_percent=scale_percent,
                    )
                )

        return monitors

    def get_monitor(self, monitor_id: int) -> MonitorInfo:
        """Fetch a single monitor by 1-based ID or raise KeyError if missing."""
        monitors = self.list_monitors()
        for mon in monitors:
            if mon.id == monitor_id:
                return mon
        raise KeyError(f"Monitor {monitor_id} not found (available: {[m.id for m in monitors]})")

    def _render_unavailable_frame(self, mon: MonitorInfo, reason: str, fmt: str = "jpeg", quality: int = 75) -> bytes:
        """Render a clean diagnostic frame matching monitor aspect ratio when Windows blocks screen grab."""
        img = Image.new("RGB", (mon.width, mon.height), color=(11, 17, 32))
        draw = ImageDraw.Draw(img)

        draw.rectangle([(12, 12), (mon.width - 13, mon.height - 13)], outline=(51, 65, 85), width=2)
        cx, cy = mon.width // 2, mon.height // 2
        box_w = min(760, mon.width - 80)
        box_h = 170
        x0, y0 = cx - box_w // 2, cy - box_h // 2
        draw.rectangle([(x0, y0), (x0 + box_w, y0 + box_h)], fill=(17, 24, 39), outline=(56, 189, 248), width=2)

        lines = [
            "PC Control Bridge — Display Capture Temporarily Unavailable",
            f"Target: {mon.name} ({mon.width}x{mon.height}, {mon.scale_percent}% DPI)",
            "Cause: Windows blocked GDI BitBlt (Lock Screen, UAC prompt, or isolated session).",
            "Live video resumes automatically when run on an unlocked interactive Windows desktop.",
            f"Detail: {reason[:95]}",
        ]
        ty = y0 + 24
        for idx, line in enumerate(lines):
            color = (56, 189, 248) if idx == 0 else (226, 232, 240) if idx < 3 else (148, 163, 184)
            draw.text((x0 + 24, ty), line, fill=color)
            ty += 26

        buf = io.BytesIO()
        if fmt.lower() == "png":
            img.save(buf, format="PNG")
        else:
            img.save(buf, format="JPEG", quality=max(25, min(95, quality)))
        return buf.getvalue()

    def _validate_region(
        self, mon: MonitorInfo, region: tuple[int, int, int, int] | None
    ) -> tuple[int, int, int, int]:
        if region is None:
            return (0, 0, mon.width, mon.height)
        rx, ry, rw, rh = region
        if rx < 0 or ry < 0 or rw <= 0 or rh <= 0:
            raise ValueError(f"Invalid crop region: {region}")
        rx = min(rx, mon.width - 1)
        ry = min(ry, mon.height - 1)
        rw = min(rw, mon.width - rx)
        rh = min(rh, mon.height - ry)
        if rw < 16 or rh < 16:
            raise ValueError(f"Crop region too small after clamping to monitor bounds: {(rx, ry, rw, rh)}")
        return (rx, ry, rw, rh)

    def capture_pil(
        self,
        monitor_id: int = 1,
        *,
        region: tuple[int, int, int, int] | None = None,
    ) -> tuple[Image.Image, MonitorInfo, tuple[int, int, int, int]]:
        """Capture a PIL RGB image of a monitor (or cropped monitor-local region)."""
        mon = self.get_monitor(monitor_id)
        rx, ry, rw, rh = self._validate_region(mon, region)
        rect = {"left": mon.left + rx, "top": mon.top + ry, "width": rw, "height": rh}
        try:
            with _MSS_CLS() as sct:
                raw = sct.grab(rect)
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception as exc:
            raise RuntimeError(
                f"Screen capture unavailable on monitor {monitor_id} "
                f"(Windows lock screen, UAC prompt, or isolated desktop): {exc}"
            ) from exc
        return img, mon, (rx, ry, rw, rh)

    def encode_pil_bytes(
        self,
        img: Image.Image,
        *,
        fmt: str = "jpeg",
        quality: int = 80,
        grid: bool = False,
        origin_x: int = 0,
        origin_y: int = 0,
        max_width: int | None = None,
    ) -> tuple[bytes, str]:
        """Encode a PIL RGB image to JPEG/PNG with optional true-coordinate grid and downscaling."""
        out = img
        if grid:
            out = _draw_coordinate_grid(out, origin_x=origin_x, origin_y=origin_y)
        if max_width and out.width > max_width:
            ratio = max_width / out.width
            out = out.resize((max_width, max(1, int(out.height * ratio))), Image.Resampling.BILINEAR)

        buf = io.BytesIO()
        fmt_lower = fmt.lower()
        if fmt_lower == "png":
            out.save(buf, format="PNG", optimize=False)
            return buf.getvalue(), "image/png"
        clamped_q = max(25, min(95, quality))
        out.save(buf, format="JPEG", quality=clamped_q, subsampling=0 if clamped_q >= 85 else 2)
        return buf.getvalue(), "image/jpeg"

    def capture_bytes(
        self,
        monitor_id: int = 1,
        fmt: str = "jpeg",
        quality: int = 80,
        grid: bool = False,
        max_width: int | None = None,
        region: tuple[int, int, int, int] | None = None,
    ) -> tuple[bytes, str, MonitorInfo]:
        """Capture a single monitor frame (or zoomed sub-region) encoded as JPEG or PNG."""
        img, mon, (rx, ry, _rw, _rh) = self.capture_pil(monitor_id=monitor_id, region=region)
        raw, content_type = self.encode_pil_bytes(
            img,
            fmt=fmt,
            quality=quality,
            grid=grid,
            origin_x=rx,
            origin_y=ry,
            max_width=max_width,
        )
        return raw, content_type, mon

    def capture_after_action(
        self,
        monitor_id: int = 1,
        *,
        before_img: Image.Image | None = None,
        settle_ms: int = 200,
        max_wait_ms: int = 900,
        poll_interval_ms: int = 60,
        diff_threshold: float = 1.5,
        turbo: bool = False,
        diff_crop: bool = False,
        grid: bool = True,
        quality: int = 80,
        max_width: int | None = 1280,
    ) -> tuple[bytes, str, MonitorInfo, dict[str, Any]]:
        """Smart-settle capture right after an action (eliminates a full LLM round-trip!).

        If `before_img` is given, polls rapidly until the screen changes (or `max_wait_ms` expires),
        then optionally crops to the changed bounding box (`diff_crop=True`) and applies the
        low-latency Turbo encoding preset (`768px`, `quality=55`) when `turbo=True`.
        """
        t0 = time.perf_counter()
        changed = False
        diff_score = 0.0
        after_img: Image.Image | None = None
        mon: MonitorInfo | None = None

        if before_img is not None:
            deadline = t0 + max(0.08, min(3.0, max_wait_ms / 1000.0))
            step_s = max(0.03, poll_interval_ms / 1000.0)
            # Initial brief yield so Windows finishes painting immediate click feedback
            time.sleep(min(step_s, max(0.04, settle_ms / 1000.0)))
            while True:
                after_img, mon, _ = self.capture_pil(monitor_id=monitor_id)
                diff_score = compute_frame_diff_score(before_img, after_img)
                if diff_score >= diff_threshold:
                    changed = True
                    # Tiny 60ms settle so half-drawn animations/menus complete
                    time.sleep(0.06)
                    after_img, mon, _ = self.capture_pil(monitor_id=monitor_id)
                    break
                if time.perf_counter() >= deadline:
                    break
                time.sleep(step_s)
        else:
            if settle_ms > 0:
                time.sleep(min(2.0, settle_ms / 1000.0))
            after_img, mon, _ = self.capture_pil(monitor_id=monitor_id)

        assert after_img is not None and mon is not None

        crop_region: tuple[int, int, int, int] | None = None
        origin_x, origin_y = 0, 0
        img_to_encode = after_img
        if diff_crop and before_img is not None and changed:
            bbox = compute_changed_bbox(before_img, after_img)
            if bbox is not None:
                rx, ry, rw, rh = bbox
                crop_region = bbox
                origin_x, origin_y = rx, ry
                img_to_encode = after_img.crop((rx, ry, rx + rw, ry + rh))

        eff_quality = min(quality, TURBO_QUALITY) if turbo else quality
        eff_max_width = min(max_width or TURBO_MAX_WIDTH, TURBO_MAX_WIDTH) if turbo else max_width
        raw, content_type = self.encode_pil_bytes(
            img_to_encode,
            fmt="jpeg",
            quality=eff_quality,
            grid=grid,
            origin_x=origin_x,
            origin_y=origin_y,
            max_width=eff_max_width,
        )
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        meta: dict[str, Any] = {
            "monitor_id": mon.id,
            "native_width": mon.width,
            "native_height": mon.height,
            "changed": changed,
            "diff_score": round(diff_score, 3),
            "elapsed_ms": elapsed_ms,
            "turbo": turbo,
            "diff_cropped": crop_region is not None,
            "region": (
                {"x": crop_region[0], "y": crop_region[1], "width": crop_region[2], "height": crop_region[3]}
                if crop_region
                else None
            ),
            "bytes": len(raw),
        }
        return raw, content_type, mon, meta

    def wait_for_screen_change(
        self,
        monitor_id: int = 1,
        *,
        timeout_s: float = 6.0,
        poll_interval_ms: int = 250,
        threshold: float = 2.0,
        region: tuple[int, int, int, int] | None = None,
    ) -> tuple[bool, int, float]:
        """Poll monitor until visual diff exceeds threshold or timeout_s expires."""
        baseline, _mon, _reg = self.capture_pil(monitor_id=monitor_id, region=region)
        t0 = time.perf_counter()
        deadline = t0 + max(0.2, timeout_s)
        sleep_s = max(0.05, poll_interval_ms / 1000.0)
        last_score = 0.0

        while time.perf_counter() < deadline:
            time.sleep(sleep_s)
            current, _m, _r = self.capture_pil(monitor_id=monitor_id, region=region)
            last_score = compute_frame_diff_score(baseline, current)
            if last_score >= threshold:
                return (True, int((time.perf_counter() - t0) * 1000), round(last_score, 3))

        return (False, int((time.perf_counter() - t0) * 1000), round(last_score, 3))

    def capture_motion_strip_bytes(
        self,
        monitor_id: int = 1,
        *,
        frames: int = 3,
        interval_ms: int = 200,
        quality: int = 60,
        max_width: int = 1080,
        grid: bool = False,
        region: tuple[int, int, int, int] | None = None,
    ) -> tuple[bytes, str, MonitorInfo, list[int]]:
        """Capture 2-4 frames spaced by interval_ms and stitch them side-by-side into 1 Motion Strip JPEG."""
        n_frames = max(2, min(4, int(frames)))
        step_s = max(0.05, min(1.0, interval_ms / 1000.0))
        captured: list[tuple[Image.Image, int]] = []
        mon: MonitorInfo | None = None
        origin_x, origin_y = 0, 0
        t0 = time.perf_counter()

        for i in range(n_frames):
            if i > 0:
                time.sleep(step_s)
            img, mon, (rx, ry, _rw, _rh) = self.capture_pil(monitor_id=monitor_id, region=region)
            origin_x, origin_y = rx, ry
            if grid:
                img = _draw_coordinate_grid(img, origin_x=origin_x, origin_y=origin_y)
            captured.append((img, int((time.perf_counter() - t0) * 1000)))

        assert mon is not None
        gap = 4
        tile_w = max(160, (max_width - gap * (n_frames - 1)) // n_frames)
        first = captured[0][0]
        tile_h = max(90, int(first.height * (tile_w / first.width)))

        strip_w = tile_w * n_frames + gap * (n_frames - 1)
        strip = Image.new("RGB", (strip_w, tile_h), (15, 23, 42))
        draw = ImageDraw.Draw(strip)
        timestamps: list[int] = []

        for idx, (frame_img, ts_ms) in enumerate(captured):
            timestamps.append(ts_ms)
            resized = frame_img.resize((tile_w, tile_h), Image.Resampling.BILINEAR)
            x_off = idx * (tile_w + gap)
            strip.paste(resized, (x_off, 0))
            if idx > 0:
                draw.rectangle([(x_off - gap, 0), (x_off - 1, tile_h)], fill=(56, 189, 248))
            tag = f"F{idx + 1} (+{ts_ms}ms)"
            draw.rectangle([(x_off + 4, 4), (x_off + 94, 20)], fill=(15, 23, 42))
            draw.text((x_off + 8, 6), tag, fill=(56, 189, 248))

        raw, content_type = self.encode_pil_bytes(strip, fmt="jpeg", quality=quality, grid=False, max_width=None)
        return raw, content_type, mon, timestamps

    def watch_region_condition(
        self,
        monitor_id: int,
        region: tuple[int, int, int, int],
        *,
        condition: str = "change",
        threshold: float = 4.0,
        target_rgb: tuple[int, int, int] | None = None,
        color_tolerance: int = 35,
        timeout_s: float = 10.0,
        poll_ms: int = 33,
        abort_check: Any = None,
    ) -> tuple[bool, int, float]:
        """High-frequency (~30 FPS) local zero-token visual reflex watcher on a screen sub-region."""
        if condition in ("color_match", "color_absent") and target_rgb is None:
            raise ValueError(f"condition={condition!r} requires target_rgb=(r, g, b).")

        baseline, _mon, _reg = self.capture_pil(monitor_id=monitor_id, region=region)
        t0 = time.perf_counter()
        deadline = t0 + max(0.2, min(30.0, float(timeout_s)))
        sleep_s = max(0.015, min(0.5, poll_ms / 1000.0))
        last_metric = 0.0

        while True:
            if abort_check is not None:
                abort_check()

            cur, _m, _r = self.capture_pil(monitor_id=monitor_id, region=region)
            if condition == "change":
                last_metric = compute_frame_diff_score(baseline, cur)
                if last_metric >= threshold:
                    return (True, int((time.perf_counter() - t0) * 1000), round(last_metric, 3))
            elif condition == "color_match":
                assert target_rgb is not None
                last_metric = compute_color_match_percent(cur, target_rgb, tolerance=color_tolerance)
                if last_metric >= threshold:
                    return (True, int((time.perf_counter() - t0) * 1000), round(last_metric, 2))
            elif condition == "color_absent":
                assert target_rgb is not None
                last_metric = compute_color_match_percent(cur, target_rgb, tolerance=color_tolerance)
                if last_metric <= threshold:
                    return (True, int((time.perf_counter() - t0) * 1000), round(last_metric, 2))
            else:
                raise ValueError(f"Unsupported watch condition: {condition!r}")

            if time.perf_counter() >= deadline:
                return (False, int((time.perf_counter() - t0) * 1000), round(last_metric, 3))
            time.sleep(sleep_s)

    def _grab_single_jpeg(
        self,
        sct: mss.mss,
        rect: dict[str, int],
        quality: int,
        max_width: int | None = None,
    ) -> bytes:
        raw = sct.grab(rect)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        if max_width and img.width > max_width:
            ratio = max_width / img.width
            img = img.resize((max_width, max(1, int(img.height * ratio))), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return buf.getvalue()

    async def mjpeg_stream(
        self,
        monitor_id: int = 1,
        fps: int = 12,
        quality: int = 75,
        max_width: int | None = None,
    ) -> AsyncGenerator[bytes, None]:
        """Yield MJPEG multipart frames using a dedicated thread-bound mss context."""
        from concurrent.futures import ThreadPoolExecutor

        clamped_fps = max(1, min(30, fps))
        clamped_quality = max(25, min(95, quality))
        frame_interval = 1.0 / clamped_fps
        mon = self.get_monitor(monitor_id)
        rect = {"left": mon.left, "top": mon.top, "width": mon.width, "height": mon.height}

        loop = asyncio.get_running_loop()
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"pcb-cap-{monitor_id}")
        sct_holder: list[mss.mss] = []

        def _init_sct() -> None:
            sct_holder.append(_MSS_CLS())

        def _capture_once() -> bytes:
            return self._grab_single_jpeg(sct_holder[0], rect, clamped_quality, max_width=max_width)

        def _close_sct() -> None:
            if sct_holder:
                try:
                    sct_holder[0].close()
                except Exception:
                    pass
                sct_holder.clear()

        boundary = b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
        await loop.run_in_executor(executor, _init_sct)
        try:
            while True:
                t0 = time.perf_counter()
                try:
                    jpeg_bytes = await loop.run_in_executor(executor, _capture_once)
                except Exception as exc:
                    logger.warning("Frame capture unavailable on monitor %s: %s", monitor_id, exc)
                    jpeg_bytes = await loop.run_in_executor(
                        executor,
                        self._render_unavailable_frame,
                        mon,
                        str(exc),
                        "jpeg",
                        clamped_quality,
                    )
                    header = boundary + str(len(jpeg_bytes)).encode("ascii") + b"\r\n\r\n"
                    yield header + jpeg_bytes + b"\r\n"
                    await asyncio.sleep(1.0)
                    continue

                header = boundary + str(len(jpeg_bytes)).encode("ascii") + b"\r\n\r\n"
                yield header + jpeg_bytes + b"\r\n"

                elapsed = time.perf_counter() - t0
                sleep_for = frame_interval - elapsed
                if sleep_for > 0:
                    await asyncio.sleep(sleep_for)
        except asyncio.CancelledError:
            return
        finally:
            try:
                await loop.run_in_executor(executor, _close_sct)
            finally:
                executor.shutdown(wait=False)
