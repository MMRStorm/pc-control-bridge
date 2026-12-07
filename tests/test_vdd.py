"""Unit tests for optional Virtual Display Driver (VDD) detection and status aggregation."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.models import MonitorInfo, VddDeviceInfo
from app.vdd import (
    get_vdd_status,
    is_virtual_display_name,
    parse_pnp_display_devices,
    select_primary_vdd_device,
    set_virtual_monitor_resolution,
    validate_instance_id,
)


def test_is_virtual_display_name_matches_known_drivers() -> None:
    assert is_virtual_display_name("Virtual Display Driver") is True
    assert is_virtual_display_name("Meta Virtual Monitor") is True
    assert is_virtual_display_name("IddSampleDriver Device") is True
    assert is_virtual_display_name("Parsec Virtual Display Adapter") is True
    assert is_virtual_display_name("SudoVDA Virtual Display") is True
    assert is_virtual_display_name("MttVDD") is True
    assert is_virtual_display_name("NVIDIA GeForce RTX 4080") is False
    assert is_virtual_display_name("AMD Radeon RX 6900 XT") is False


def test_validate_instance_id_blocks_injection() -> None:
    assert validate_instance_id(r"ROOT\DISPLAY\0002") == r"ROOT\DISPLAY\0002"
    with pytest.raises(ValueError):
        validate_instance_id("ROOT\\DISPLAY\\0002'; Start-Process calc; #")
    with pytest.raises(ValueError):
        validate_instance_id("$(whoami)")


def test_select_primary_vdd_prefers_standalone_mtt_vdd_over_parsec() -> None:
    parsec = VddDeviceInfo(friendly_name="Parsec Virtual Display Adapter", instance_id=r"ROOT\DISPLAY\0000", status="OK", enabled=True)
    mtt = VddDeviceInfo(friendly_name="Virtual Display Driver", instance_id=r"ROOT\DISPLAY\0002", status="Disabled", enabled=False)
    chosen = select_primary_vdd_device([parsec, mtt])
    assert chosen is not None
    assert chosen.instance_id == r"ROOT\DISPLAY\0002"


def test_set_virtual_monitor_resolution_refuses_physical_monitor() -> None:
    physical = MonitorInfo(id=1, name="Monitor 1 — Primary", device_name=r"\\.\DISPLAY1", left=0, top=0, width=1920, height=1080, is_primary=True, is_virtual=False)
    with pytest.raises(ValueError, match="non-virtual"):
        set_virtual_monitor_resolution(physical, 1920, 1080)


def test_parse_pnp_display_devices_handles_enabled_and_disabled() -> None:
    raw = [
        {"FriendlyName": "AMD Radeon RX 6900 XT", "InstanceId": r"PCI\VEN_1002", "Status": "OK", "Problem": 0},
        {"FriendlyName": "Virtual Display Driver", "InstanceId": r"ROOT\DISPLAY\0000", "Status": "OK", "Problem": 0},
        {"FriendlyName": "Parsec Virtual Display", "InstanceId": r"ROOT\DISPLAY\0001", "Status": "Error", "Problem": 22},
    ]
    parsed = parse_pnp_display_devices(raw)
    assert len(parsed) == 2
    assert parsed[0].friendly_name == "Virtual Display Driver"
    assert parsed[0].enabled is True
    assert parsed[1].friendly_name == "Parsec Virtual Display"
    assert parsed[1].enabled is False
    assert parsed[1].status == "Disabled"


def test_get_vdd_status_combines_devices_and_active_monitors() -> None:
    monitors = [
        MonitorInfo(id=1, name="Monitor 1 — Primary", left=0, top=0, width=1920, height=1080, is_primary=True, is_virtual=False),
        MonitorInfo(id=2, name="Monitor 2 — Virtual (VDD)", left=1920, top=0, width=1920, height=1080, is_primary=False, is_virtual=True),
    ]
    devices = [
        VddDeviceInfo(
            friendly_name="Virtual Display Driver",
            instance_id=r"ROOT\DISPLAY\0000",
            status="OK",
            enabled=True,
        )
    ]
    st = get_vdd_status(monitors, devices=devices, config_path=Path("nonexistent_vdd_settings.xml"))
    assert st.installed is True
    assert st.enabled is True
    assert st.active_virtual_monitor_ids == [2]
    assert st.config_path is None
    assert "VirtualDrivers.Virtual-Display-Driver" in st.install_command


def test_get_vdd_status_when_not_installed() -> None:
    monitors = [
        MonitorInfo(id=1, name="Monitor 1 — Primary", left=0, top=0, width=1920, height=1080, is_primary=True, is_virtual=False),
    ]
    st = get_vdd_status(monitors, devices=[], config_path=Path("nonexistent_vdd_settings.xml"))
    assert st.installed is False
    assert st.enabled is False
    assert st.active_virtual_monitor_ids == []


def test_vdd_toggle_encoded_command_preserves_confirm_false_and_pnputil_fallback() -> None:
    import base64
    from app.vdd import _build_vdd_toggle_encoded_command

    encoded_off = _build_vdd_toggle_encoded_command(False, r"ROOT\DISPLAY\0002", r"C:\Temp\err.txt")
    decoded_off = base64.b64decode(encoded_off).decode("utf-16-le")
    assert "Disable-PnpDevice -InstanceId $id -Confirm:$false" in decoded_off
    assert "pnputil.exe /disable-device $id" in decoded_off

    encoded_on = _build_vdd_toggle_encoded_command(True, r"ROOT\DISPLAY\0002", r"C:\Temp\err.txt")
    decoded_on = base64.b64decode(encoded_on).decode("utf-16-le")
    assert "Enable-PnpDevice -InstanceId $id -Confirm:$false" in decoded_on
    assert "pnputil.exe /enable-device $id" in decoded_on
