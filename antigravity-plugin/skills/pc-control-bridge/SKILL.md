---
name: pc-control-bridge
description: >-
  Safely view and control a local Windows desktop (physical monitors or optional
  Virtual Display Driver screens) directly via PC Control Bridge MCP tools and
  its interactive Antigravity side-pane UI. Use when the user asks to see their
  screen, click/drag/scroll in a desktop app, type Unicode text (AZERTY/QWERTY),
  or send Windows shortcuts.
---

# PC Control Bridge Workflow

Use the `pc-control-bridge_pc_control_bridge` MCP server tools to inspect and safely operate the user's Windows desktop.

## Recommended Step-by-Step Procedure

1. **Open the Side Pane & Discover Displays**
   - Call `open_pc_control_panel` so the user has the live preview, action log, and instant Kill Switch visible beside the chat.
   - Call `list_monitors` to inspect resolutions, DPI scaling, and whether a dedicated secondary or Virtual Display (`is_virtual: true`) is active. Prefer the virtual/secondary monitor when appropriate.

2. **Check Safety Status**
   - Call `safety_status`.
   - The bridge always starts in **Safe Mode (`PAUSED`)**. Only the human user can click **Resume Control** in the side pane (`app_resume_control` is app-only and intentionally inaccessible to the model).
   - If `paused` is `true`, stop and ask the user to click **Resume Control** in the PC Control Bridge side pane.

3. **See Before Acting**
   - Call `take_screenshot(monitor_id=<id>, grid=True)` to receive an image of the target monitor with a physical-pixel coordinate grid.
   - All `(x, y)` coordinates are **monitor-local physical pixels** (`0..width-1`, `0..height-1`). Out-of-bounds coordinates are rejected to prevent spilling onto another monitor.

4. **Execute Precise Actions**
   - Mouse: `mouse_move`, `mouse_click` (supports `button`, `clicks=1..3`, `hold_ms=0..10000`), `mouse_drag` (`duration_ms`), `mouse_scroll`.
   - Keyboard:
     - Use `keyboard_type(text, press_enter=...)` for any text — it uses Win32 `KEYEVENTF_UNICODE` and works identically on AZERTY, QWERTY, accents, and symbols.
     - Use `keyboard_hotkey(keys, hold_ms=...)` for shortcuts (`["ctrl", "c"]`, `["alt", "tab"]`, `["win"]`) or held keys (`["w"]`, `hold_ms=500`).
   - If any call returns a `PAUSED` / blocked error, stop immediately — the user engaged the Kill Switch, moved the mouse (human takeover failsafe), or a Windows UAC prompt appeared.

5. **Always Pause When Done**
   - Call `safety_pause(reason="Task completed")` as soon as you finish the requested desktop actions.
