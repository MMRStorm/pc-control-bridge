"""Unit tests for multi-monitor DPI coordinate mapping, Win32 struct layout, and config security."""

from __future__ import annotations

import ctypes
import pytest

from app.capture import monitor_to_virtual, virtual_to_monitor
from app.config import Settings
from app.input_win32 import INPUT, normalize_virtual_coords, resolve_vk
from app.models import MonitorInfo


def test_input_struct_size_matches_windows_abi() -> None:
    expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(INPUT) == expected


def test_strict_localhost_enforcement() -> None:
    cfg = Settings(host="127.0.0.1", port=8765)
    assert cfg.host == "127.0.0.1"
    assert len(cfg.session_token) >= 32

    with pytest.raises(ValueError, match="strictly localhost"):
        Settings(host="0.0.0.0", port=8765)

    with pytest.raises(ValueError, match="strictly localhost"):
        Settings(host="192.168.1.50", port=8765)


def test_monitor_to_virtual_and_bounds_check() -> None:
    # Secondary monitor positioned to the LEFT of primary (negative X offset)
    secondary = MonitorInfo(
        id=2,
        name="Monitor 2 — Virtual Display",
        left=-1920,
        top=0,
        width=1920,
        height=1080,
        dpi=96,
        scale_percent=100,
    )

    assert monitor_to_virtual(secondary, 0, 0) == (-1920, 0)
    assert monitor_to_virtual(secondary, 1919, 1079) == (-1, 1079)
    assert virtual_to_monitor(secondary, -100, 50) == (1820, 50)
    assert virtual_to_monitor(secondary, 10, 50) is None

    with pytest.raises(ValueError):
        monitor_to_virtual(secondary, 1920, 0)
    with pytest.raises(ValueError):
        monitor_to_virtual(secondary, -1, 50)


def test_virtual_desktop_normalization_bijective_single_and_dual_monitor() -> None:
    # Single 1920x1080 monitor
    for x in (0, 1, 500, 960, 1918, 1919):
        for y in (0, 1, 540, 1078, 1079):
            nx, ny = normalize_virtual_coords(x, y, 0, 0, 1920, 1080)
            decoded_x = (nx * 1920) // 65536
            decoded_y = (ny * 1080) // 65536
            assert decoded_x == x
            assert decoded_y == y

    # Dual monitor: secondary 1920x1080 on the left (-1920..0), primary 2560x1440 on right (0..2560)
    v_left, v_top, v_width, v_height = -1920, 0, 4480, 1440
    sample_points = [(-1920, 0), (-960, 540), (-1, 1079), (0, 0), (1280, 720), (2559, 1439)]
    for abs_x, abs_y in sample_points:
        nx, ny = normalize_virtual_coords(abs_x, abs_y, v_left, v_top, v_width, v_height)
        decoded_x = (nx * v_width) // 65536 + v_left
        decoded_y = (ny * v_height) // 65536 + v_top
        assert decoded_x == abs_x
        assert decoded_y == abs_y


def test_resolve_vk_keys() -> None:
    assert resolve_vk("ctrl") == 0x11
    assert resolve_vk("Ctrl") == 0x11
    assert resolve_vk("enter") == 0x0D
    assert resolve_vk("esc") == 0x1B
    assert resolve_vk("f12") == 0x7B
    assert resolve_vk("z") == 0x5A
    with pytest.raises(ValueError):
        resolve_vk("nonexistent_super_key")
