"""Low-level unit tests for Win32InputController packet generation (zero real OS input)."""

from __future__ import annotations

import pytest

from app.input_win32 import (
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    InputAbortedError,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_HWHEEL,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MIDDLEDOWN,
    MOUSEEVENTF_MIDDLEUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL,
    VK_MAP,
    WHEEL_DELTA,
    Win32InputController,
)


class RecordingWin32Controller(Win32InputController):
    """Subclasses real Win32InputController, recording generated INPUT packets instead of sending to OS."""

    def __init__(self, virtual_bounds: tuple[int, int, int, int] = (-1920, 0, 4480, 1440)) -> None:
        super().__init__()
        self._bounds = virtual_bounds
        self.sent_batches: list[list[INPUT]] = []
        self.fail_on_call_index: int | None = None
        self._call_count: int = 0

    def _get_virtual_bounds(self) -> tuple[int, int, int, int]:
        return self._bounds

    def _send_inputs(self, events: list[INPUT]) -> None:
        idx = self._call_count
        self._call_count += 1
        if self.fail_on_call_index is not None and idx == self.fail_on_call_index:
            raise OSError("Simulated SendInput failure")
        self.sent_batches.append(list(events))

    @property
    def all_events(self) -> list[INPUT]:
        return [ev for batch in self.sent_batches for ev in batch]


def test_move_generates_virtual_desktop_absolute_packet() -> None:
    ctrl = RecordingWin32Controller(virtual_bounds=(-1920, 0, 4480, 1440))
    ctrl.move(-960, 540)

    assert len(ctrl.all_events) == 1
    ev = ctrl.all_events[0]
    assert ev.type == INPUT_MOUSE
    assert ev.mi.dwFlags == (MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)
    # Verify decoded pixel matches (-960, 540)
    assert (ev.mi.dx * 4480) // 65536 - 1920 == -960
    assert (ev.mi.dy * 1440) // 65536 == 540


@pytest.mark.parametrize(
    ("button", "down_flag", "up_flag", "clicks"),
    [
        ("left", MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 1),
        ("right", MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 1),
        ("middle", MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 2),
        ("left", MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 3),
    ],
)
def test_click_generates_move_and_exact_down_up_pairs(button: str, down_flag: int, up_flag: int, clicks: int) -> None:
    ctrl = RecordingWin32Controller()
    ctrl.click(100, 200, button=button, clicks=clicks)

    evs = ctrl.all_events
    assert evs[0].mi.dwFlags & MOUSEEVENTF_MOVE
    click_flags = [e.mi.dwFlags for e in evs[1:]]
    assert click_flags == [down_flag, up_flag] * clicks


def test_click_rejects_unknown_button() -> None:
    ctrl = RecordingWin32Controller()
    with pytest.raises(ValueError, match="Unsupported mouse button"):
        ctrl.click(10, 10, button="side")


def test_drag_always_releases_button_even_when_aborted_midway() -> None:
    ctrl = RecordingWin32Controller()
    step_counter = {"n": 0}

    def abort_on_step_3(_x: int, _y: int) -> None:
        step_counter["n"] += 1
        if step_counter["n"] >= 3:
            raise InputAbortedError("Kill switch pressed mid-drag")

    with pytest.raises(InputAbortedError):
        ctrl.drag(100, 100, 600, 400, button="left", duration_ms=120, abort_check=abort_on_step_3)

    flags = [e.mi.dwFlags for e in ctrl.all_events]
    assert MOUSEEVENTF_LEFTDOWN in flags
    # Crucial safety guarantee: final mouse event MUST release the button
    assert flags[-1] == MOUSEEVENTF_LEFTUP


def test_scroll_encodes_positive_and_negative_wheel_deltas() -> None:
    ctrl = RecordingWin32Controller()
    ctrl.scroll(delta_y=3, delta_x=-2, abs_x=500, abs_y=300)

    evs = ctrl.all_events
    assert evs[0].mi.dwFlags & MOUSEEVENTF_MOVE
    assert evs[1].mi.dwFlags == MOUSEEVENTF_WHEEL
    assert evs[1].mi.mouseData == 3 * WHEEL_DELTA
    assert evs[2].mi.dwFlags == MOUSEEVENTF_HWHEEL
    # Negative delta stored as unsigned 32-bit two's complement
    assert evs[2].mi.mouseData == ((-2 * WHEEL_DELTA) & 0xFFFFFFFF)


def test_type_text_unicode_azerty_newlines_tabs_and_surrogate_emoji() -> None:
    ctrl = RecordingWin32Controller()
    ctrl.type_text("é€@\t\r\n🚀", interval_ms=0, press_enter=True)

    evs = ctrl.all_events
    assert all(e.type == INPUT_KEYBOARD for e in evs)

    # First 3 chars ('é', '€', '@'): Unicode down+up pairs (6 events)
    unicode_chars = [ord("é"), ord("€"), ord("@")]
    for idx, expected_code in enumerate(unicode_chars):
        down_ev = evs[idx * 2]
        up_ev = evs[idx * 2 + 1]
        assert down_ev.ki.wVk == 0
        assert down_ev.ki.wScan == expected_code
        assert down_ev.ki.dwFlags == KEYEVENTF_UNICODE
        assert up_ev.ki.dwFlags == (KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)

    # Tab -> VK_TAB down/up
    assert evs[6].ki.wVk == VK_MAP["tab"] and evs[6].ki.dwFlags == 0
    assert evs[7].ki.wVk == VK_MAP["tab"] and (evs[7].ki.dwFlags & KEYEVENTF_KEYUP)

    # \r\n normalized to single Enter -> VK_RETURN down/up
    assert evs[8].ki.wVk == VK_MAP["enter"]
    assert evs[9].ki.wVk == VK_MAP["enter"] and (evs[9].ki.dwFlags & KEYEVENTF_KEYUP)

    # 🚀 (U+1F680) -> UTF-16-LE surrogate pair (0xD83D, 0xDE80) = 4 events
    assert evs[10].ki.wScan == 0xD83D and evs[10].ki.dwFlags == KEYEVENTF_UNICODE
    assert evs[11].ki.wScan == 0xD83D and evs[11].ki.dwFlags == (KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
    assert evs[12].ki.wScan == 0xDE80 and evs[12].ki.dwFlags == KEYEVENTF_UNICODE
    assert evs[13].ki.wScan == 0xDE80 and evs[13].ki.dwFlags == (KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)

    # press_enter=True appends final VK_RETURN down/up
    assert evs[14].ki.wVk == VK_MAP["enter"]
    assert evs[15].ki.wVk == VK_MAP["enter"] and (evs[15].ki.dwFlags & KEYEVENTF_KEYUP)


def test_type_text_aborts_immediately_mid_string() -> None:
    ctrl = RecordingWin32Controller()
    seen = {"n": 0}

    def abort_after_two() -> None:
        seen["n"] += 1
        if seen["n"] > 2:
            raise InputAbortedError("Stopped")

    with pytest.raises(InputAbortedError):
        ctrl.type_text("abcdef", interval_ms=0, abort_check=abort_after_two)

    # Only 'a' and 'b' (2 chars = 4 events) were sent
    assert len(ctrl.all_events) == 4


def test_hotkey_presses_in_order_sets_extended_flag_and_releases_in_reverse() -> None:
    ctrl = RecordingWin32Controller()
    ctrl.hotkey(["ctrl", "shift", "delete"])

    evs = ctrl.all_events
    assert len(evs) == 6
    # Press order: ctrl, shift, delete
    assert [e.ki.wVk for e in evs[:3]] == [VK_MAP["ctrl"], VK_MAP["shift"], VK_MAP["delete"]]
    assert all((e.ki.dwFlags & KEYEVENTF_KEYUP) == 0 for e in evs[:3])
    # Delete is an extended key
    assert (evs[2].ki.dwFlags & KEYEVENTF_EXTENDEDKEY) != 0

    # Release order: delete, shift, ctrl
    assert [e.ki.wVk for e in evs[3:]] == [VK_MAP["delete"], VK_MAP["shift"], VK_MAP["ctrl"]]
    assert all((e.ki.dwFlags & KEYEVENTF_KEYUP) != 0 for e in evs[3:])


def test_hotkey_releases_already_pressed_modifiers_on_mid_combo_error() -> None:
    ctrl = RecordingWin32Controller()
    # Fail once on the 3rd SendInput call (when pressing 's' after 'ctrl' and 'shift' are already down)
    ctrl.fail_on_call_index = 2

    with pytest.raises(OSError, match="Simulated SendInput failure"):
        ctrl.hotkey(["ctrl", "shift", "s"])

    # 'shift' and 'ctrl' MUST still be released in reverse order in finally
    released = [(e.ki.wVk, bool(e.ki.dwFlags & KEYEVENTF_KEYUP)) for e in ctrl.all_events[2:]]
    assert released == [(VK_MAP["shift"], True), (VK_MAP["ctrl"], True)]


def test_click_hold_always_releases_button_when_aborted_mid_hold() -> None:
    ctrl = RecordingWin32Controller()
    checks = {"n": 0}

    def abort_during_hold() -> None:
        checks["n"] += 1
        # 1st check is pre-press, 2nd check is inside _sleep_with_abort while button is held
        if checks["n"] >= 2:
            raise InputAbortedError("Kill switch during click hold")

    with pytest.raises(InputAbortedError):
        ctrl.click(100, 100, button="left", clicks=1, hold_ms=500, abort_check=abort_during_hold)

    flags = [e.mi.dwFlags for e in ctrl.all_events]
    assert MOUSEEVENTF_LEFTDOWN in flags
    assert flags[-1] == MOUSEEVENTF_LEFTUP


def test_hotkey_hold_always_releases_keys_in_reverse_when_aborted_mid_hold() -> None:
    ctrl = RecordingWin32Controller()
    checks = {"n": 0}

    def abort_during_hold() -> None:
        checks["n"] += 1
        # Allow 2 key presses ('shift', 'w'), then abort during hold sleep
        if checks["n"] >= 3:
            raise InputAbortedError("Kill switch during key hold")

    with pytest.raises(InputAbortedError):
        ctrl.hotkey(["shift", "w"], hold_ms=500, abort_check=abort_during_hold)

    evs = ctrl.all_events
    assert [e.ki.wVk for e in evs[:2]] == [VK_MAP["shift"], VK_MAP["w"]]
    assert [(e.ki.wVk, bool(e.ki.dwFlags & KEYEVENTF_KEYUP)) for e in evs[2:]] == [
        (VK_MAP["w"], True),
        (VK_MAP["shift"], True),
    ]
