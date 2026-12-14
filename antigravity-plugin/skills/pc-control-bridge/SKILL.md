---
name: pc-control-bridge
description: >-
  Safely view and control a local Windows desktop (physical monitors or optional
  Virtual Display Driver screens) directly via PC Control Bridge MCP tools and
  its interactive Antigravity side-pane UI. Use when the user asks to see their
  screen, click/drag/scroll in a desktop app, inspect Windows UI Automation trees,
  locate text via offline Windows OCR, replay macros, type Unicode text (AZERTY/QWERTY),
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

3. **Turbo Mode & Zero-Image Perception First (3x–10x Faster!)**
   - **Turbo Action + Capture (2x fewer LLM turns!)**: Pass `return_screenshot=True, turbo=True` directly to `batch_actions`, `mouse_click`, `keyboard_hotkey`, or `click_ui_element` so the server smart-settles (~180ms) and returns the updated low-latency 768px/q55 gridded frame in the **same call**!
   - **Parallel Zero-Image Observe**: Call `fast_observe(monitor_id=<id>, query=...)` to run Windows UI Automation + offline WinRT OCR concurrently on 2 local threads (~180ms, zero image tokens!).
   - **Dual-Agent Turbo Pilot (`Flash` subagent)**: For multi-step desktop/game UI loops, delegate the rapid eye-hand execution to the bundled **`pc-turbo-pilot`** subagent using `invoke_subagent(TypeName="pc-turbo-pilot", Model="flash", ...)` while you plan or work in parallel.
   - **Windows UI Automation & OCR**: Call `inspect_ui_tree` / `click_ui_element` or `find_text_on_screen` directly when targeting a single known element or phrase.
   - **Screenshots & Zoom Crops**: Call `take_screenshot(monitor_id=<id>, grid=True, turbo=True)` for fast visual inspection, or pass `region={"x": ..., "y": ..., "width": ..., "height": ...}` for a crisp zoomed crop.
   - **3D Gaming & Reflex Tools**:
     - Call `game_profile(action="detect", monitor_id=<id>)` to load built-in or saved AZERTY keybinds, ScanCode settings, and menu coordinates (includes `minecraft-java-azerty`, `fps-tps-azerty`, `steam-client`).
     - Use `mouse_look(dx, dy, hold_keys=[...], return_screenshot=True)` (or `type: "look"` in `batch_actions`) for smooth relative 3D camera rotation + simultaneous movement/actions; pass `use_scancode=True` for DirectInput/Unreal/Unity titles.
     - Pass `frames=3, frame_interval_ms=200` to `take_screenshot` to get a **Motion Strip** (3 timestamped frames stitched in 1 image to perceive movement/direction).
     - Use `watch_and_trigger(monitor_id=<id>, region={...}, condition="change"|"color_match"|"color_absent", actions=[...])` for local **30 FPS zero-token reflexes** (~30ms reaction time).
   - **Wait for Change**: Call `wait_for_screen_change(monitor_id=<id>, timeout_s=6)` after launching a slow app instead of polling multiple screenshots.

4. **Window Management, Browser Workspace, App Launching, Macros & Batches**
   - **Dedicated Browser Window**: When using a browser on the PC, always open a **new dedicated browser window** on the target/virtual monitor and work exclusively inside it using tabs (`Ctrl+T`) so the user's personal browser windows stay untouched.
   - **Website Logins**: On sites requiring sign-in, use an already-existing account/session available in the browser when appropriate; otherwise (missing account, password/2FA, CAPTCHA, or sign-up), stop and ask the user.
   - Call `launch_app_on_monitor(target="...", monitor_id=<virtual_id>)` to launch an app or `https://`/`steam://` URI and automatically teleport + maximize its window onto the dedicated virtual monitor.
   - Call `list_windows` and `move_window_to_monitor(hwnd, monitor_id=<virtual_id>, maximize=True)` to move already-open apps onto the virtual screen cleanly.
   - Call `list_macros` / `run_macro(name="...")` to replay saved routines with **zero vision tokens**.
   - Prefer `batch_actions(monitor_id=<id>, steps=[...])` to chain short obvious sequences (e.g. click search bar -> wait 120ms -> type text + Enter) in a single MCP call.
   - Respect **Monitor Lock** (`locked_monitor_id`) and **Privacy Shield** (`blocked_apps`); if any call returns `PAUSED`, `BLOCKED`, or `PRIVACY SHIELD`, stop immediately.

5. **Always Pause When Done**
   - Call `safety_pause(reason="Task completed")` as soon as you finish the requested desktop actions.
