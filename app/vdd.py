"""Optional Windows Virtual Display Driver (VDD) detection & mini-controller.

Features:
- Read-only PnP detection of installed virtual display adapters (MTT VDD, IddSampleDriver,
  Parsec VDD, Sunshine/Apollo SudoVDA, Meta Virtual Monitor).
- Explicit human-triggered enable/disable of the primary Virtual Display Driver via
  standard Windows UAC (`Enable-PnpDevice` / `Disable-PnpDevice` with strict InstanceId validation).
- Instant resolution switching on active virtual monitors via Win32 `ChangeDisplaySettingsExW`
  (no UAC required, strictly restricted to `is_virtual=True` monitors).
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any

from app.models import MonitorInfo, VddDeviceInfo, VddStatusResponse

logger = logging.getLogger(__name__)

# Known open-source / streaming Windows Indirect Display Driver keywords
VDD_NAME_KEYWORDS: tuple[str, ...] = (
    "virtual display",
    "virtual monitor",
    "mttvdd",
    "iddsampledriver",
    "parsec virtual",
    "sudovda",
    "sunshine",
    "indirect display",
    "amyuni",
    "luminoncore",
)

# Standalone persistent VDD drivers preferred when toggling ON/OFF
_PRIMARY_VDD_PRIORITY: tuple[str, ...] = (
    "virtual display driver",
    "mttvdd",
    "iddsampledriver",
    "sudovda",
    "indirect display",
)

_SAFE_INSTANCE_ID_RE = re.compile(r"^[A-Za-z0-9\\_&-]{3,200}$")

VDD_INSTALL_COMMAND = "winget install --id=VirtualDrivers.Virtual-Display-Driver -e"
DEFAULT_VDD_CONFIG_PATH = Path(r"C:\VirtualDisplayDriver\vdd_settings.xml")

# Win32 ChangeDisplaySettingsExW constants
DM_PELSWIDTH = 0x00080000
DM_PELSHEIGHT = 0x00100000
CDS_UPDATEREGISTRY = 0x00000001
DISP_CHANGE_SUCCESSFUL = 0
ENUM_CURRENT_SETTINGS = -1


class _DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", ctypes.c_wchar * 32),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD),
        ("dmPositionX", wintypes.LONG),
        ("dmPositionY", wintypes.LONG),
        ("dmDisplayOrientation", wintypes.DWORD),
        ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", ctypes.c_wchar * 32),
        ("dmLogPixels", wintypes.WORD),
        ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD),
        ("dmPelsHeight", wintypes.DWORD),
        ("dmDisplayFlags", wintypes.DWORD),
        ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD),
        ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD),
        ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD),
        ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD),
        ("dmPanningHeight", wintypes.DWORD),
    ]


def is_virtual_display_name(*texts: str) -> bool:
    """Return True if any monitor/adapter/device string matches a known Virtual Display Driver."""
    combined = " ".join(t for t in texts if t).lower()
    if not combined:
        return False
    return any(keyword in combined for keyword in VDD_NAME_KEYWORDS)


def validate_instance_id(instance_id: str) -> str:
    """Strictly validate a Windows PnP InstanceId to prevent any shell/argument injection."""
    cleaned = instance_id.strip()
    if not _SAFE_INSTANCE_ID_RE.match(cleaned):
        raise ValueError(f"Invalid PnP InstanceId format: {instance_id!r}")
    return cleaned


def select_primary_vdd_device(devices: list[VddDeviceInfo]) -> VddDeviceInfo | None:
    """Choose the best standalone VDD adapter to toggle (preferring MTT VDD over Parsec/Meta)."""
    if not devices:
        return None
    for kw in _PRIMARY_VDD_PRIORITY:
        for dev in devices:
            name_low = dev.friendly_name.lower()
            if kw in name_low and "parsec" not in name_low:
                return dev
    return devices[0]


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


def list_display_resolutions(device_name: str) -> list[str]:
    """Query supported WxH resolutions advertised by a Windows display device."""
    if sys.platform != "win32" or not device_name:
        return []
    user32 = ctypes.windll.user32
    dm = _DEVMODEW()
    dm.dmSize = ctypes.sizeof(_DEVMODEW)
    modes: set[tuple[int, int]] = set()
    idx = 0
    while user32.EnumDisplaySettingsW(device_name, idx, ctypes.byref(dm)):
        w, h = int(dm.dmPelsWidth), int(dm.dmPelsHeight)
        if w >= 640 and h >= 480:
            modes.add((w, h))
        idx += 1
        if idx > 512:
            break
    return [f"{w}x{h}" for w, h in sorted(modes)]


def set_virtual_monitor_resolution(monitor: MonitorInfo, width: int, height: int) -> None:
    """Change resolution on an active virtual monitor via Win32 ChangeDisplaySettingsExW (no UAC)."""
    if not monitor.is_virtual:
        raise ValueError(f"Refusing to change resolution on non-virtual monitor #{monitor.id} ({monitor.name}).")
    if sys.platform != "win32":
        raise RuntimeError("Changing Windows display resolution requires Windows.")
    if not monitor.device_name:
        raise ValueError(f"Monitor #{monitor.id} has no Windows device name.")

    user32 = ctypes.windll.user32
    cur_dm = _DEVMODEW()
    cur_dm.dmSize = ctypes.sizeof(_DEVMODEW)
    if not user32.EnumDisplaySettingsW(monitor.device_name, ENUM_CURRENT_SETTINGS, ctypes.byref(cur_dm)):
        raise RuntimeError(f"Could not read current display mode for {monitor.device_name}.")

    # Prefer an exact enumerated DEVMODEW matching width x height (highest refresh rate & 32bpp)
    best_dm: _DEVMODEW | None = None
    best_score = (-1, -1)
    probe = _DEVMODEW()
    probe.dmSize = ctypes.sizeof(_DEVMODEW)
    idx = 0
    while user32.EnumDisplaySettingsW(monitor.device_name, idx, ctypes.byref(probe)):
        if int(probe.dmPelsWidth) == int(width) and int(probe.dmPelsHeight) == int(height):
            score = (int(probe.dmBitsPerPel), int(probe.dmDisplayFrequency))
            if score > best_score:
                best_score = score
                best_dm = _DEVMODEW()
                ctypes.memmove(ctypes.byref(best_dm), ctypes.byref(probe), ctypes.sizeof(_DEVMODEW))
        idx += 1
        if idx > 512:
            break

    target_dm = best_dm if best_dm is not None else cur_dm
    target_dm.dmPelsWidth = int(width)
    target_dm.dmPelsHeight = int(height)
    target_dm.dmPositionX = cur_dm.dmPositionX
    target_dm.dmPositionY = cur_dm.dmPositionY
    target_dm.dmFields = DM_PELSWIDTH | DM_PELSHEIGHT | (0x00400000 if best_dm is not None else 0)

    rc = int(user32.ChangeDisplaySettingsExW(monitor.device_name, ctypes.byref(target_dm), None, CDS_UPDATEREGISTRY, None))
    if rc != DISP_CHANGE_SUCCESSFUL:
        raise RuntimeError(
            f"Windows rejected resolution {width}x{height} on {monitor.device_name} (code={rc})."
        )


def _build_vdd_toggle_encoded_command(enable: bool, safe_id: str, err_file: str) -> str:
    """Build a UTF-16LE base64 PowerShell command immune to quoting and $false expansion."""
    cmdlet = "Enable-PnpDevice" if enable else "Disable-PnpDevice"
    pnp_flag = "/enable-device" if enable else "/disable-device"
    safe_err = err_file.replace("'", "''")
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        f"$id = '{safe_id}'\n"
        "try {\n"
        f"    {cmdlet} -InstanceId $id -Confirm:$false -ErrorAction Stop\n"
        "    exit 0\n"
        "} catch {\n"
        "    $primaryErr = $_.Exception.Message\n"
        f"    $pnpOut = & pnputil.exe {pnp_flag} $id 2>&1 | Out-String\n"
        "    if ($LASTEXITCODE -eq 0) { exit 0 }\n"
        f"    Set-Content -LiteralPath '{safe_err}' -Value ($primaryErr + ' | pnputil: ' + $pnpOut.Trim()) -Encoding UTF8\n"
        "    exit 1\n"
        "}\n"
    )
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def set_vdd_enabled(enable: bool, *, instance_id: str | None = None) -> VddDeviceInfo:
    """Enable or disable the Virtual Display Driver PnP device (triggers standard Windows UAC if non-admin)."""
    if sys.platform != "win32":
        raise RuntimeError("Virtual Display Driver toggle requires Windows.")

    devices = query_pnp_vdd_devices()
    if not devices:
        raise RuntimeError("No Virtual Display Driver found. Run setup-vdd.bat or .\\scripts\\vdd.ps1 install first.")

    if instance_id:
        safe_id = validate_instance_id(instance_id)
        target = next((d for d in devices if d.instance_id.lower() == safe_id.lower()), None)
        if target is None:
            raise ValueError(f"Virtual Display Driver device {safe_id!r} not found.")
    else:
        target = select_primary_vdd_device(devices)
        if target is None:
            raise RuntimeError("No toggleable Virtual Display Driver device found.")
        safe_id = validate_instance_id(target.instance_id)

    # Check if already elevated; otherwise invoke standard Windows UAC RunAs prompt
    is_admin = False
    try:
        is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        is_admin = False

    err_path = ""
    try:
        with tempfile.NamedTemporaryFile(prefix="pcb_vdd_", suffix=".txt", delete=False) as tf:
            err_path = tf.name

        encoded_cmd = _build_vdd_toggle_encoded_command(enable, safe_id, err_path)
        if is_admin:
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded_cmd],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        else:
            elev_script = (
                "$p = Start-Process -FilePath 'powershell.exe' "
                f"-ArgumentList @('-NoProfile','-NonInteractive','-WindowStyle','Hidden','-EncodedCommand','{encoded_cmd}') "
                "-Verb RunAs -Wait -PassThru; exit $p.ExitCode"
            )
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", elev_script],
                capture_output=True,
                text=True,
                timeout=35,
                check=False,
            )

        if proc.returncode != 0:
            inner_err = ""
            if err_path and os.path.exists(err_path):
                try:
                    inner_err = Path(err_path).read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    inner_err = ""
            err = inner_err or (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(
                f"Failed to {'enable' if enable else 'disable'} {target.friendly_name} "
                f"(UAC cancelled or error code {proc.returncode}): {err[:220]}"
            )
    finally:
        if err_path and os.path.exists(err_path):
            try:
                os.unlink(err_path)
            except OSError:
                pass

    time.sleep(1.5)
    refreshed = query_pnp_vdd_devices()
    updated = next((d for d in refreshed if d.instance_id.lower() == safe_id.lower()), target)
    return updated


def get_vdd_status(
    monitors: list[MonitorInfo],
    *,
    devices: list[VddDeviceInfo] | None = None,
    config_path: Path = DEFAULT_VDD_CONFIG_PATH,
) -> VddStatusResponse:
    """Build combined Virtual Display Driver installation, active monitor, and resolution status."""
    vdd_devices = query_pnp_vdd_devices() if devices is None else devices
    primary_dev = select_primary_vdd_device(vdd_devices)
    active_virtual_mons = [m for m in monitors if m.is_virtual]
    active_virtual_ids = [m.id for m in active_virtual_mons]
    installed = bool(vdd_devices) or bool(active_virtual_ids)
    enabled = (primary_dev.enabled if primary_dev else False) or bool(active_virtual_ids)

    resolutions: list[str] = []
    if active_virtual_mons and active_virtual_mons[0].device_name:
        resolutions = list_display_resolutions(active_virtual_mons[0].device_name)

    return VddStatusResponse(
        installed=installed,
        enabled=enabled,
        devices=vdd_devices,
        primary_device=primary_dev,
        active_virtual_monitor_ids=active_virtual_ids,
        virtual_resolutions=resolutions,
        config_path=str(config_path) if config_path.exists() else None,
        install_command=VDD_INSTALL_COMMAND,
    )
