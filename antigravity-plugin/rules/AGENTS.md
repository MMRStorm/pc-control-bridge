# PC Control Bridge Safety Rules

When using the `pc_control_bridge` MCP tools to inspect or control the user's Windows PC:

1. **Always open the interactive side pane first** (`open_pc_control_panel`) so the user can see live status, the action log, and the prominent Kill Switch button (`STOP / PAUSE CONTROL`).
2. **Never attempt to bypass Safe Mode (`PAUSED`)**: Only the human user can arm control by clicking **Resume** inside the PC Control Bridge panel (`app_resume_control` is intentionally hidden from the model). If `safety_status` reports `paused: true`, ask the user to click **Resume Control** in the side pane before sending mouse or keyboard actions.
3. **Prefer a secondary or Virtual Display (`is_virtual: true`)** whenever available so your actions do not interfere with the user's primary Antigravity window.
4. **Always verify coordinates visually** using `take_screenshot(monitor_id=..., grid=True)` before clicking, and re-verify after significant actions.
5. **Re-engage safety when finished**: Always call `safety_pause(reason="Task completed")` immediately after completing the requested desktop actions.
