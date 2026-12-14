"""Shared atomic batch action executor for REST API and Antigravity MCP server."""

from __future__ import annotations

import time
from typing import Any, Callable

from app.capture import monitor_to_virtual
from app.models import BatchStep
from app.safety import SafetyController


def execute_batch_steps(
    *,
    steps: list[BatchStep],
    default_monitor_id: int,
    capture: Any,
    win_input: Any,
    safety: SafetyController,
    on_click: Callable[[int, int], None] | None = None,
    privacy_check: Callable[[int | None, str], None] | None = None,
) -> list[str]:
    """Execute a sequence of up to 20 mouse/keyboard/wait actions atomically.

    Checks Kill Switch and Monitor Lock before EVERY step, and aborts immediately
    on pause, corner failsafe, or human takeover.
    """
    summary: list[str] = []

    with safety.input_lock:
        for idx, step in enumerate(steps, start=1):
            mon_id = step.monitor_id or default_monitor_id

            if step.type == "wait":
                safety.assert_allowed("system", "batch_wait", f"Wait {step.wait_ms}ms")
                deadline = time.perf_counter() + (step.wait_ms / 1000.0)
                while True:
                    safety.assert_not_aborted()
                    rem = deadline - time.perf_counter()
                    if rem <= 0:
                        break
                    time.sleep(min(0.025, rem))
                detail = f"Wait {step.wait_ms}ms"
                summary.append(detail)
                continue

            if step.type == "move":
                if step.x is None or step.y is None:
                    raise ValueError(f"Batch step #{idx} (move) requires x and y.")
                mon = capture.get_monitor(mon_id)
                abs_x, abs_y = monitor_to_virtual(mon, step.x, step.y)
                detail = f"Move to ({step.x}, {step.y}) on monitor {mon_id}"
                safety.assert_allowed("mouse", "move", detail, monitor_id=mon_id)
                safety.mark_action_start()
                try:
                    win_input.move(abs_x, abs_y)
                finally:
                    safety.mark_action_end((abs_x, abs_y))
                safety.record_log(category="mouse", action="move", details=detail, monitor_id=mon_id)
                summary.append(detail)
                continue

            if step.type == "look":
                dx = int(step.dx or 0)
                dy = int(step.dy or 0)
                detail = f"Look ({dx:+d}, {dy:+d}) in {step.duration_ms}ms"
                if step.hold_keys:
                    detail += f" while holding [{'+'.join(step.hold_keys)}]"
                safety.assert_allowed("mouse", "look", detail, monitor_id=mon_id)
                if privacy_check:
                    privacy_check(mon_id, "look")
                safety.mark_action_start()
                try:
                    with win_input.hold_keys(
                        step.hold_keys,
                        use_scancode=step.use_scancode,
                        abort_check=lambda: safety.assert_not_aborted(),
                    ):
                        win_input.mouse_look(
                            dx,
                            dy,
                            steps=step.steps,
                            duration_ms=step.duration_ms,
                            abort_check=lambda: safety.assert_not_aborted(),
                        )
                finally:
                    safety.mark_action_end(None)
                safety.record_log(category="mouse", action="look", details=detail, monitor_id=mon_id)
                summary.append(detail)
                continue

            if step.type == "click":
                if step.x is None or step.y is None:
                    raise ValueError(f"Batch step #{idx} (click) requires x and y.")
                mon = capture.get_monitor(mon_id)
                abs_x, abs_y = monitor_to_virtual(mon, step.x, step.y)
                hold_ms = 15 if step.hold_ms is None else step.hold_ms
                detail = f"Click ({step.button}) at ({step.x}, {step.y}) on monitor {mon_id}"
                safety.assert_allowed("mouse", "click", detail, monitor_id=mon_id)
                if privacy_check:
                    privacy_check(mon_id, "click")
                safety.mark_action_start()
                try:
                    if on_click:
                        on_click(abs_x, abs_y)
                    if step.hold_keys and hasattr(win_input, "hold_keys"):
                        with win_input.hold_keys(
                            step.hold_keys,
                            use_scancode=step.use_scancode,
                            abort_check=lambda: safety.assert_not_aborted(),
                        ):
                            win_input.click(
                                abs_x,
                                abs_y,
                                button=step.button,
                                clicks=step.clicks,
                                hold_ms=hold_ms,
                                abort_check=lambda: safety.assert_not_aborted(),
                            )
                    else:
                        win_input.click(
                            abs_x,
                            abs_y,
                            button=step.button,
                            clicks=step.clicks,
                            hold_ms=hold_ms,
                            abort_check=lambda: safety.assert_not_aborted(),
                        )
                finally:
                    safety.mark_action_end((abs_x, abs_y))
                safety.record_log(category="mouse", action="click", details=detail, monitor_id=mon_id)
                summary.append(detail)
                continue

            if step.type == "drag":
                if None in (step.start_x, step.start_y, step.end_x, step.end_y):
                    raise ValueError(f"Batch step #{idx} (drag) requires start_x, start_y, end_x, end_y.")
                mon = capture.get_monitor(mon_id)
                s_abs = monitor_to_virtual(mon, int(step.start_x), int(step.start_y))
                e_abs = monitor_to_virtual(mon, int(step.end_x), int(step.end_y))
                detail = f"Drag ({step.button}) ({step.start_x},{step.start_y})->({step.end_x},{step.end_y}) on monitor {mon_id}"
                safety.assert_allowed("mouse", "drag", detail, monitor_id=mon_id)
                safety.mark_action_start()
                last_expected = s_abs

                def _abort(cx: int, cy: int) -> None:
                    nonlocal last_expected
                    safety.assert_not_aborted(expected_pos=last_expected)
                    last_expected = (cx, cy)

                try:
                    win_input.drag(
                        s_abs[0],
                        s_abs[1],
                        e_abs[0],
                        e_abs[1],
                        button=step.button,
                        duration_ms=step.duration_ms,
                        abort_check=_abort,
                    )
                finally:
                    safety.mark_action_end(e_abs)
                safety.record_log(category="mouse", action="drag", details=detail, monitor_id=mon_id)
                summary.append(detail)
                continue

            if step.type == "scroll":
                if step.delta_y == 0 and step.delta_x == 0:
                    raise ValueError(f"Batch step #{idx} (scroll) requires non-zero delta_y or delta_x.")
                abs_pos: tuple[int, int] | None = None
                if step.x is not None and step.y is not None:
                    mon = capture.get_monitor(mon_id)
                    abs_pos = monitor_to_virtual(mon, step.x, step.y)
                detail = f"Scroll (dy={step.delta_y}, dx={step.delta_x}) on monitor {mon_id}"
                safety.assert_allowed("mouse", "scroll", detail, monitor_id=mon_id if abs_pos else None)
                safety.mark_action_start()
                try:
                    win_input.scroll(
                        delta_y=step.delta_y,
                        delta_x=step.delta_x,
                        abs_x=abs_pos[0] if abs_pos else None,
                        abs_y=abs_pos[1] if abs_pos else None,
                    )
                finally:
                    safety.mark_action_end(abs_pos)
                safety.record_log(category="mouse", action="scroll", details=detail, monitor_id=mon_id if abs_pos else None)
                summary.append(detail)
                continue

            if step.type == "type":
                if not step.text:
                    raise ValueError(f"Batch step #{idx} (type) requires non-empty text.")
                preview = step.text if len(step.text) <= 32 else step.text[:29] + "..."
                detail = f'Type "{preview}" ({len(step.text)} chars{" + Enter" if step.press_enter else ""})'
                safety.assert_allowed("keyboard", "type", detail)
                if privacy_check:
                    privacy_check(None, "type")
                safety.mark_action_start()
                try:
                    win_input.type_text(
                        step.text,
                        interval_ms=step.interval_ms,
                        press_enter=step.press_enter,
                        abort_check=lambda: safety.assert_not_aborted(),
                    )
                finally:
                    safety.mark_action_end(None)
                safety.record_log(category="keyboard", action="type", details=detail)
                summary.append(detail)
                continue

            if step.type == "hotkey":
                if not step.keys:
                    raise ValueError(f"Batch step #{idx} (hotkey) requires keys list.")
                hold_ms = 20 if step.hold_ms is None else step.hold_ms
                detail = f"Hotkey [{'+'.join(step.keys)}]"
                safety.assert_allowed("keyboard", "hotkey", detail)
                if privacy_check:
                    privacy_check(None, "hotkey")
                safety.mark_action_start()
                try:
                    hk_kwargs: dict[str, Any] = {
                        "hold_ms": hold_ms,
                        "abort_check": lambda: safety.assert_not_aborted(),
                    }
                    if step.use_scancode:
                        hk_kwargs["use_scancode"] = True
                    win_input.hotkey(step.keys, **hk_kwargs)
                finally:
                    safety.mark_action_end(None)
                safety.record_log(category="keyboard", action="hotkey", details=detail)
                summary.append(detail)
                continue

    return summary
