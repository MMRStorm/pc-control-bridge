"""Unit tests for SafetyController kill switch, failsafe triggers, and log buffer."""

from __future__ import annotations

import pytest

from app.safety import ControlPausedError, SafetyController


def test_safe_mode_starts_paused_and_blocks_input() -> None:
    safety = SafetyController(start_paused=True, enable_background_watchers=False)
    status = safety.get_status()
    assert status.paused is True

    with pytest.raises(ControlPausedError):
        safety.assert_allowed("mouse", "click", "test click", monitor_id=1)

    logs = safety.get_logs()
    assert any(entry.status == "blocked" and entry.action == "click" for entry in logs)


def test_resume_and_pause_transitions() -> None:
    cursor = [500, 500]
    safety = SafetyController(
        start_paused=True,
        enable_background_watchers=False,
        cursor_provider=lambda: (cursor[0], cursor[1]),
    )
    assert safety.resume().paused is False
    safety.assert_allowed("keyboard", "type", "hello")

    st = safety.pause("Manual stop")
    assert st.paused is True
    assert st.pause_reason == "Manual stop"


def test_corner_failsafe_triggers_pause() -> None:
    cursor = [400, 400]
    safety = SafetyController(
        start_paused=False,
        corner_failsafe_enabled=True,
        failsafe_enabled=False,
        enable_background_watchers=False,
        cursor_provider=lambda: (cursor[0], cursor[1]),
    )
    assert safety.check_failsafe_once() is False
    assert safety.get_status().paused is False

    # Move cursor to top-left (0, 0)
    cursor[0], cursor[1] = 0, 1
    assert safety.check_failsafe_once() is True
    assert safety.get_status().paused is True
    assert "Corner failsafe" in safety.get_status().pause_reason


def test_human_takeover_mouse_jump_triggers_pause() -> None:
    cursor = [300, 300]
    safety = SafetyController(
        start_paused=False,
        corner_failsafe_enabled=False,
        failsafe_enabled=True,
        enable_background_watchers=False,
        cursor_provider=lambda: (cursor[0], cursor[1]),
    )
    safety.mark_action_start()
    safety.mark_action_end((300, 300))

    # Small jitter (<65px) should NOT pause
    cursor[0], cursor[1] = 310, 305
    assert safety.check_failsafe_once() is False

    # Large human mouse movement (>65px) MUST pause
    cursor[0], cursor[1] = 500, 450
    assert safety.check_failsafe_once() is True
    assert safety.get_status().paused is True
    assert "Human takeover" in safety.get_status().pause_reason


def test_secure_desktop_uac_cursor_none_triggers_auto_pause() -> None:
    safety = SafetyController(
        start_paused=False,
        corner_failsafe_enabled=True,
        failsafe_enabled=True,
        enable_background_watchers=False,
        cursor_provider=lambda: None,
    )
    assert safety.check_failsafe_once() is True
    status = safety.get_status()
    assert status.paused is True
    assert "Secure Desktop / UAC" in status.pause_reason


def test_log_ring_buffer_respects_max_entries() -> None:
    safety = SafetyController(start_paused=False, max_log_entries=5, enable_background_watchers=False)
    for i in range(12):
        safety.record_log(category="mouse", action="move", details=f"move {i}")
    logs = safety.get_logs(limit=100)
    assert len(logs) == 5
    assert logs[0].details == "move 7"
    assert logs[-1].details == "move 11"
