"""Optional Windows Virtual Display Driver (VDD) detection helpers.

Read-only by design: inspecting installed PnP virtual display adapters requires no admin
privileges, while installing/enabling/disabling kernel display drivers is intentionally kept
as an explicit human action via scripts/vdd.ps1 or setup-vdd.bat.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import subprocess
import sys
from typing import Any

from app.models import MonitorInfo, VddDeviceInfo, VddStatusResponse

logger = logging.getLogger(__name__)

# Known open-source / streaming Windows Indirect Display Driver keywords
VDD_NAME_KEYWORDS: tuple[str, ...] = (
    "virtual display",
    "mttvdd",
    "iddsampledriver",
    "parsec virtual",
    "sudovda",
    "sunshine",
    "indirect display",
    "amyuni",
    "luminoncore",
)

VDD_INSTALL_COMMAND = "winget install --id=VirtualDrivers.Virtual-Display-Driver -e"
DEFAULT_VDD_CONFIG_PATH = Path(r"C:\VirtualDisplayDriver\vdd_settings.xml")


def is_virtual_display_name(*texts: str) -> bool:
    """Return True if any monitor/adapter/device string matches a known Virtual Display Driver."""
    combined = " ".join(t for t in texts if t).lower()
    if not combined:
        return False
    return any(keyword in combined for keyword in VDD_NAME_KEYWORDS)


def parse_pnp_display_devices(raw_items: list[dict[str, Any]]) -> list[VddDeviceInfo]:
    """Filter raw PowerShell Get-PnpDevice JSON rows down to Virtual Display Driver adapters."""
    devices: list[VddDeviceInfo] = []
    for row in raw_items:
        friendly = str(row.get("FriendlyName") or "").strip()
        instance_id = str(row.get("InstanceId") or "").strip()
        status = str(row.get("Status") or "Unknown").strip()
        problem_raw = row.get("Problem")
        try:
            problem_code = int(problem_raw) if problem_raw is not None else 0
        except (TypeError, ValueError):
            problem_code = 0

        if not is_virtual_display_name(friendly, instance_id):
            continue

        # Windows ConfigManager problem code 22 = CM_PROB_DISABLED
        enabled = status.upper() == "OK" and problem_code != 22
        if problem_code == 22 and status.upper() != "DISABLED":
            status = "Disabled"

        devices.append(
            VddDeviceInfo(
                friendly_name=friendly or "Virtual Display Driver",
                instance_id=instance_id,
                status=status,
                enabled=enabled,
            )
        )
    return devices


def query_pnp_vdd_devices() -> list[VddDeviceInfo]:
    """Query Windows PnP Display class adapters via PowerShell without requiring elevation."""
    if sys.platform != "win32":
        return []

    ps_script = (
        "$devs = @(Get-PnpDevice -Class Display -ErrorAction SilentlyContinue | "
        "Select-Object FriendlyName, InstanceId, Status, Problem); "
        "ConvertTo-Json -InputObject $devs -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        parsed = json.loads(proc.stdout)
        rows = parsed if isinstance(parsed, list) else [parsed] if isinstance(parsed, dict) else []
        return parse_pnp_display_devices(rows)
    except Exception as exc:
        logger.debug("PnP VDD query failed: %s", exc)
        return []


def get_vdd_status(
    monitors: list[MonitorInfo],
    *,
    devices: list[VddDeviceInfo] | None = None,
    config_path: Path = DEFAULT_VDD_CONFIG_PATH,
) -> VddStatusResponse:
    """Build combined Virtual Display Driver installation & active monitor status."""
    vdd_devices = query_pnp_vdd_devices() if devices is None else devices
    active_virtual_ids = [m.id for m in monitors if m.is_virtual]
    installed = bool(vdd_devices) or bool(active_virtual_ids)
    enabled = any(d.enabled for d in vdd_devices) or bool(active_virtual_ids)

    return VddStatusResponse(
        installed=installed,
        enabled=enabled,
        devices=vdd_devices,
        active_virtual_monitor_ids=active_virtual_ids,
        config_path=str(config_path) if config_path.exists() else None,
        install_command=VDD_INSTALL_COMMAND,
    )
