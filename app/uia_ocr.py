"""Native Windows UI Automation (UIA) inspector and offline WinRT OCR helpers.

Uses Windows 10/11 built-in .NET UIAutomationClient and Windows.Media.Ocr with
zero external Python packages or cloud calls. All parameters are passed through
process environment variables (never interpolated into PowerShell scripts).
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
import tempfile
import time
from typing import Any

from app.models import FastObserveResponse, MonitorInfo, OcrMatch, OcrResponse, UiElementInfo, UiTreeResponse

_UIA_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class PcbUiaWin32 {
    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();
}
"@

$hwndVal = 0L
if ($env:PCB_UIA_HWND) { [long]::TryParse($env:PCB_UIA_HWND, [ref]$hwndVal) | Out-Null }
$maxDepth = 5
if ($env:PCB_UIA_MAX_DEPTH) { [int]::TryParse($env:PCB_UIA_MAX_DEPTH, [ref]$maxDepth) | Out-Null }
$maxElements = 80
if ($env:PCB_UIA_MAX_ELEMENTS) { [int]::TryParse($env:PCB_UIA_MAX_ELEMENTS, [ref]$maxElements) | Out-Null }
$interactiveOnly = ($env:PCB_UIA_INTERACTIVE_ONLY -eq '1')
$query = if ($env:PCB_UIA_QUERY) { $env:PCB_UIA_QUERY.Trim().ToLowerInvariant() } else { '' }

if ($hwndVal -le 0) {
    $hwndVal = [PcbUiaWin32]::GetForegroundWindow().ToInt64()
}
if ($hwndVal -le 0) {
    @{ window_hwnd = 0; window_title = ''; elements = @(); truncated = $false } | ConvertTo-Json -Depth 4 -Compress
    exit 0
}

$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$hwndVal)
if ($null -eq $root) {
    @{ window_hwnd = $hwndVal; window_title = ''; elements = @(); truncated = $false } | ConvertTo-Json -Depth 4 -Compress
    exit 0
}

$winTitle = ''
try { $winTitle = [string]$root.Current.Name } catch {}

$interactiveTypes = @(
    'ControlType.Button', 'ControlType.Edit', 'ControlType.Hyperlink',
    'ControlType.MenuItem', 'ControlType.TabItem', 'ControlType.ListItem',
    'ControlType.TreeItem', 'ControlType.CheckBox', 'ControlType.RadioButton',
    'ControlType.ComboBox', 'ControlType.Slider', 'ControlType.SplitButton',
    'ControlType.DataItem', 'ControlType.Text'
)

$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$queue = New-Object 'System.Collections.Generic.Queue[object]'
$queue.Enqueue(@{ el = $root; depth = 0 })

$results = New-Object System.Collections.ArrayList
$visited = 0
$maxVisited = 1500
$truncated = $false

while ($queue.Count -gt 0 -and $visited -lt $maxVisited) {
    $item = $queue.Dequeue()
    $el = $item.el
    $depth = [int]$item.depth
    $visited++

    if ($depth -gt 0) {
        try {
            $cur = $el.Current
            if (-not $cur.IsOffscreen) {
                $rect = $cur.BoundingRectangle
                if (-not $rect.IsEmpty -and -not [double]::IsInfinity($rect.Width) -and $rect.Width -ge 4 -and $rect.Height -ge 4) {
                    $ctype = [string]$cur.ControlType.ProgrammaticName
                    $shortType = $ctype -replace '^ControlType\.', ''
                    $name = if ($cur.Name) { [string]$cur.Name } else { '' }
                    $autoId = if ($cur.AutomationId) { [string]$cur.AutomationId } else { '' }

                    $keep = $true
                    if ($interactiveOnly -and ($interactiveTypes -notcontains $ctype)) {
                        $keep = $false
                    }
                    if ($keep -and $query) {
                        $hay = ($name + ' ' + $autoId).ToLowerInvariant()
                        if (-not $hay.Contains($query)) {
                            $keep = $false
                        }
                    } elseif ($keep -and -not $name -and -not $autoId) {
                        $keep = $false
                    }

                    if ($keep) {
                        $null = $results.Add(@{
                            name = if ($name.Length -gt 120) { $name.Substring(0, 120) } else { $name }
                            control_type = $shortType
                            automation_id = if ($autoId.Length -gt 80) { $autoId.Substring(0, 80) } else { $autoId }
                            is_enabled = [bool]$cur.IsEnabled
                            left = [int][Math]::Round($rect.Left)
                            top = [int][Math]::Round($rect.Top)
                            width = [int][Math]::Round($rect.Width)
                            height = [int][Math]::Round($rect.Height)
                        })
                        if ($results.Count -ge $maxElements) {
                            $truncated = $true
                            break
                        }
                    }
                }
            }
        } catch {}
    }

    if ($depth -lt $maxDepth) {
        try {
            $child = $walker.GetFirstChild($el)
            $siblingGuard = 0
            while ($null -ne $child -and $siblingGuard -lt 120) {
                $queue.Enqueue(@{ el = $child; depth = ($depth + 1) })
                $child = $walker.GetNextSibling($child)
                $siblingGuard++
            }
        } catch {}
    }
}

if ($visited -ge $maxVisited) { $truncated = $true }
@{
    window_hwnd = $hwndVal
    window_title = if ($winTitle.Length -gt 160) { $winTitle.Substring(0, 160) } else { $winTitle }
    elements = @($results)
    truncated = $truncated
} | ConvertTo-Json -Depth 4 -Compress
"""

_OCR_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRt($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]

$imgPath = $env:PCB_OCR_IMAGE_PATH
if (-not $imgPath -or -not (Test-Path -LiteralPath $imgPath)) {
    throw "OCR image path not found."
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    $langs = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
    if ($langs -and $langs.Count -gt 0) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langs[0])
    }
}
if ($null -eq $engine) {
    throw "No Windows OCR language pack installed."
}

$file = Await-WinRt ([Windows.Storage.StorageFile]::GetFileFromPathAsync($imgPath)) ([Windows.Storage.StorageFile])
$stream = Await-WinRt ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try {
    $decoder = Await-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await-WinRt ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $result = Await-WinRt ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
} finally {
    $stream.Dispose()
}

$lines = New-Object System.Collections.ArrayList
foreach ($line in $result.Lines) {
    $words = New-Object System.Collections.ArrayList
    foreach ($w in $line.Words) {
        $null = $words.Add(@{
            text = [string]$w.Text
            x = [int][Math]::Round($w.BoundingRect.X)
            y = [int][Math]::Round($w.BoundingRect.Y)
            w = [int][Math]::Round($w.BoundingRect.Width)
            h = [int][Math]::Round($w.BoundingRect.Height)
        })
    }
    $null = $lines.Add(@{
        text = [string]$line.Text
        words = @($words)
    })
}

@{
    language = [string]$engine.RecognizerLanguage.LanguageTag
    full_text = [string]$result.Text
    lines = @($lines)
} | ConvertTo-Json -Depth 5 -Compress
"""


def _encode_ps(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


_UIA_ENCODED = _encode_ps(_UIA_PS_SCRIPT)
_OCR_ENCODED = _encode_ps(_OCR_PS_SCRIPT)


def _run_encoded_ps(encoded_script: str, env_overrides: dict[str, str], timeout_s: float = 12.0) -> dict[str, Any]:
    if sys.platform != "win32":
        raise RuntimeError("Windows UI Automation and WinRT OCR require Windows.")
    env = os.environ.copy()
    env.update(env_overrides)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
        env=env,
        creationflags=creationflags,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Windows native helper failed: {err[:300]}")
    raw = (proc.stdout or "").strip()
    if not raw:
        return {}
    # Find last JSON object line in case anything emitted harmless startup chatter
    start = raw.find("{")
    if start == -1:
        raise RuntimeError(f"Unexpected helper output: {raw[:200]}")
    return json.loads(raw[start:])


def _find_monitor_for_point(monitors: list[MonitorInfo], x: int, y: int) -> MonitorInfo | None:
    for m in monitors:
        if m.left <= x < m.left + m.width and m.top <= y < m.top + m.height:
            return m
    return monitors[0] if monitors else None


def inspect_ui_tree(
    monitors: list[MonitorInfo],
    *,
    hwnd: int | None = None,
    query: str | None = None,
    max_depth: int = 5,
    max_elements: int = 80,
    interactive_only: bool = True,
) -> UiTreeResponse:
    """Inspect UI elements of a window via Windows UI Automation (zero screenshots needed)."""
    env_vars = {
        "PCB_UIA_HWND": str(hwnd) if hwnd else "",
        "PCB_UIA_QUERY": (query or "").strip(),
        "PCB_UIA_MAX_DEPTH": str(max(1, min(10, int(max_depth)))),
        "PCB_UIA_MAX_ELEMENTS": str(max(1, min(200, int(max_elements)))),
        "PCB_UIA_INTERACTIVE_ONLY": "1" if interactive_only else "0",
    }
    data = _run_encoded_ps(_UIA_ENCODED, env_vars, timeout_s=15.0)
    raw_elements = data.get("elements") or []
    if isinstance(raw_elements, dict):
        raw_elements = [raw_elements]

    elements: list[UiElementInfo] = []
    for item in raw_elements:
        left = int(item.get("left", 0))
        top = int(item.get("top", 0))
        width = max(1, int(item.get("width", 1)))
        height = max(1, int(item.get("height", 1)))
        cx = left + width // 2
        cy = top + height // 2
        mon = _find_monitor_for_point(monitors, cx, cy)
        mon_id = mon.id if mon else None
        mon_x = max(0, min(mon.width - 1, cx - mon.left)) if mon else None
        mon_y = max(0, min(mon.height - 1, cy - mon.top)) if mon else None
        elements.append(
            UiElementInfo(
                name=str(item.get("name", "")),
                control_type=str(item.get("control_type", "")),
                automation_id=str(item.get("automation_id", "")),
                is_enabled=bool(item.get("is_enabled", True)),
                monitor_id=mon_id,
                x=mon_x,
                y=mon_y,
                width=width,
                height=height,
            )
        )

    return UiTreeResponse(
        window_hwnd=int(data.get("window_hwnd", 0) or 0),
        window_title=str(data.get("window_title", "")),
        elements=elements,
        truncated=bool(data.get("truncated", False)),
    )


def match_ocr_lines(
    lines: list[dict[str, Any]],
    *,
    query: str | None = None,
    offset_x: int = 0,
    offset_y: int = 0,
    max_matches: int = 60,
) -> list[OcrMatch]:
    """Extract bounding boxes from WinRT OCR output (supports multi-word phrase queries)."""
    needle = (query or "").strip().lower()
    needle_tokens = [tok for tok in needle.split() if tok] if needle else []
    matches: list[OcrMatch] = []

    for line in lines:
        if len(matches) >= max_matches:
            break
        line_text = str(line.get("text", "")).strip()
        raw_words = line.get("words") or []
        if isinstance(raw_words, dict):
            raw_words = [raw_words]
        if not raw_words:
            continue

        if not needle:
            x0 = min(int(w["x"]) for w in raw_words) + offset_x
            y0 = min(int(w["y"]) for w in raw_words) + offset_y
            x1 = max(int(w["x"]) + int(w["w"]) for w in raw_words) + offset_x
            y1 = max(int(w["y"]) + int(w["h"]) for w in raw_words) + offset_y
            matches.append(
                OcrMatch(
                    text=line_text,
                    x=x0,
                    y=y0,
                    width=max(1, x1 - x0),
                    height=max(1, y1 - y0),
                    center_x=(x0 + x1) // 2,
                    center_y=(y0 + y1) // 2,
                )
            )
            continue

        # Multi-word phrase search across contiguous words in this line
        if len(needle_tokens) > 1:
            word_lowers = [str(w.get("text", "")).lower() for w in raw_words]
            span = len(needle_tokens)
            for idx in range(0, max(0, len(word_lowers) - span + 1)):
                window = word_lowers[idx : idx + span]
                if all(tok in w_txt for tok, w_txt in zip(needle_tokens, window)):
                    sub = raw_words[idx : idx + span]
                    x0 = min(int(w["x"]) for w in sub) + offset_x
                    y0 = min(int(w["y"]) for w in sub) + offset_y
                    x1 = max(int(w["x"]) + int(w["w"]) for w in sub) + offset_x
                    y1 = max(int(w["y"]) + int(w["h"]) for w in sub) + offset_y
                    matches.append(
                        OcrMatch(
                            text=" ".join(str(w.get("text", "")) for w in sub),
                            x=x0,
                            y=y0,
                            width=max(1, x1 - x0),
                            height=max(1, y1 - y0),
                            center_x=(x0 + x1) // 2,
                            center_y=(y0 + y1) // 2,
                        )
                    )
                    if len(matches) >= max_matches:
                        break
            continue

        # Single-word / substring match on individual words
        for w in raw_words:
            w_text = str(w.get("text", ""))
            if needle in w_text.lower():
                x0 = int(w["x"]) + offset_x
                y0 = int(w["y"]) + offset_y
                ww = max(1, int(w["w"]))
                hh = max(1, int(w["h"]))
                matches.append(
                    OcrMatch(
                        text=w_text,
                        x=x0,
                        y=y0,
                        width=ww,
                        height=hh,
                        center_x=x0 + ww // 2,
                        center_y=y0 + hh // 2,
                    )
                )
                if len(matches) >= max_matches:
                    break

    return matches


def ocr_image_bytes(
    image_bytes: bytes,
    *,
    monitor_id: int = 1,
    query: str | None = None,
    offset_x: int = 0,
    offset_y: int = 0,
    max_matches: int = 60,
) -> OcrResponse:
    """Run native offline Windows 10/11 OCR on PNG/JPEG bytes and return click coordinates."""
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix="pcb_ocr_", suffix=".png", delete=False) as fp:
            fp.write(image_bytes)
            tmp_path = fp.name

        data = _run_encoded_ps(_OCR_ENCODED, {"PCB_OCR_IMAGE_PATH": tmp_path}, timeout_s=15.0)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    raw_lines = data.get("lines") or []
    if isinstance(raw_lines, dict):
        raw_lines = [raw_lines]

    matches = match_ocr_lines(
        raw_lines,
        query=query,
        offset_x=offset_x,
        offset_y=offset_y,
        max_matches=max_matches,
    )
    full_text = str(data.get("full_text", ""))
    return OcrResponse(
        monitor_id=monitor_id,
        language=str(data.get("language", "")),
        query=query or "",
        full_text=full_text[:4000],
        matches=matches,
    )


def fast_observe(
    monitors: list[MonitorInfo],
    capture_service: Any,
    *,
    monitor_id: int = 1,
    hwnd: int | None = None,
    query: str | None = None,
    max_elements: int = 45,
    max_matches: int = 40,
) -> FastObserveResponse:
    """Run Windows UI Automation + offline WinRT OCR concurrently in 2 local threads (~180-250ms).

    Returns pure compact JSON coordinates (zero image tokens) for ultra-fast Turbo navigation.
    """
    t0 = time.perf_counter()
    errors: list[str] = []

    def _run_uia() -> UiTreeResponse:
        return inspect_ui_tree(
            monitors,
            hwnd=hwnd,
            query=query,
            max_depth=5,
            max_elements=max_elements,
            interactive_only=True,
        )

    def _run_ocr() -> OcrResponse:
        raw, _ctype, _mon = capture_service.capture_bytes(
            monitor_id=monitor_id,
            fmt="png",
            grid=False,
            max_width=None,
        )
        return ocr_image_bytes(
            raw,
            monitor_id=monitor_id,
            query=query,
            max_matches=max_matches,
        )

    ui_tree: UiTreeResponse | None = None
    ocr_res: OcrResponse | None = None
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="pcb-fast-obs") as pool:
        fut_uia = pool.submit(_run_uia)
        fut_ocr = pool.submit(_run_ocr)
        try:
            ui_tree = fut_uia.result(timeout=15.0)
        except Exception as exc:
            errors.append(f"uia: {exc}")
        try:
            ocr_res = fut_ocr.result(timeout=15.0)
        except Exception as exc:
            errors.append(f"ocr: {exc}")

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return FastObserveResponse(
        monitor_id=monitor_id,
        elapsed_ms=elapsed_ms,
        window_hwnd=ui_tree.window_hwnd if ui_tree else 0,
        window_title=ui_tree.window_title if ui_tree else "",
        ui_elements=ui_tree.elements if ui_tree else [],
        ocr_matches=ocr_res.matches if ocr_res else [],
        ocr_language=ocr_res.language if ocr_res else "",
        errors=errors,
    )
