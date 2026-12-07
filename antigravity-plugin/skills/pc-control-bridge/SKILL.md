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

3. **See Before Acting (Token-Efficient)**
   - Call `take_screenshot(monitor_id=<id>, grid=True)` to receive an image with physical-pixel coordinates.
   - Use `take_screenshot(monitor_id=<id>, grid=True, region={"x": ..., "y": ..., "width": ..., "height": ...})` to zoom into small UI elements at sharp resolution while saving tokens (grid labels remain in true monitor-local coordinates!).
   - Use `wait_for_screen_change(monitor_id=<id>, timeout_s=6)` after launching an app or clicking a slow link instead of polling multiple screenshots.

4. **Window Management & Token-Saving Batches**
   - Call `list_windows` and `move_window_to_monitor(hwnd, monitor_id=<virtual_id>, maximize=True)` to relocate an app straight onto the dedicated virtual screen cleanly.
   - Prefer `batch_actions(monitor_id=<id>, steps=[...])` to chain short obvious sequences (e.g. click search bar -> wait 120ms -> type text + Enter) in a single MCP call (checks Kill Switch & Monitor Lock before every step).
   - For single actions: `mouse_move`, `mouse_click` (`hold_ms=0..10000`), `mouse_drag`, `mouse_scroll`, `keyboard_type` (Unicode/AZERTY safe), `keyboard_hotkey` (`hold_ms=0..10000`), and opt-in `clipboard_get` / `clipboard_set` (only if the user enabled Clipboard in Safety settings).
   - Respect `locked_monitor_id` if the user locked the agent to a single monitor; if any call returns `PAUSED` or `BLOCKED`, stop immediately.

5. **Always Pause When Done**
   - Call `safety_pause(reason="Task completed")` as soon as you finish the requested desktop actions.
