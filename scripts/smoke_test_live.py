r"""Optional local smoke-test script to benchmark real Windows screen capture & VDD detection.

Run from a normal unlocked Windows PowerShell terminal (never moves mouse or presses keys):
    .\.venv\Scripts\python.exe scripts\smoke_test_live.py
"""

from __future__ import annotations

from pathlib import Path
import sys
import time

# Ensure repository root is importable when invoked as `python scripts/smoke_test_live.py`
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.capture import ScreenCaptureService, get_virtual_desktop_bounds
from app.vdd import get_vdd_status


def main() -> int:
    print("=== PC Control Bridge — Live Read-Only Smoke Test ===")
    capture = ScreenCaptureService()
    print(f"DPI Awareness Mode : {capture.dpi_mode}")
    print(f"Virtual Desktop    : {get_virtual_desktop_bounds()}")

    monitors = capture.list_monitors()
    print(f"\nDetected Monitors ({len(monitors)}):")
    for m in monitors:
        flags = []
        if m.is_primary:
            flags.append("PRIMARY")
        if m.is_virtual:
            flags.append("VIRTUAL")
        flag_str = f" [{', '.join(flags)}]" if flags else ""
        print(
            f"  #{m.id}{flag_str}: {m.name} — {m.width}x{m.height} "
            f"@ ({m.left}, {m.top}), {m.scale_percent}% DPI"
        )

    vdd = get_vdd_status(monitors)
    print(f"\nVirtual Display Driver: installed={vdd.installed}, enabled={vdd.enabled}")
    for d in vdd.devices:
        print(f"  - {d.friendly_name} ({d.instance_id}) -> {d.status}")

    print("\nBenchmarking live JPEG capture (15 frames per monitor)...")
    exit_code = 0
    for m in monitors:
        t0 = time.perf_counter()
        total_bytes = 0
        try:
            for _ in range(15):
                raw, _ctype, _mon = capture.capture_bytes(monitor_id=m.id, fmt="jpeg", quality=75)
                total_bytes += len(raw)
            elapsed = time.perf_counter() - t0
            fps = 15.0 / elapsed
            avg_kb = (total_bytes / 15) / 1024
            print(f"  [OK] Monitor #{m.id}: {fps:.1f} FPS ({elapsed / 15 * 1000:.1f} ms/frame, avg {avg_kb:.0f} KB)")
        except Exception as exc:
            print(f"  [WARN] Monitor #{m.id} capture failed: {exc}")
            exit_code = 1

    print("\nDone (zero mouse/keyboard inputs were sent).")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
