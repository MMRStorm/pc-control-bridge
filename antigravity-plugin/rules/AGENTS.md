# PC Control Bridge Safety Rules

When using the `pc_control_bridge` MCP tools to inspect or control the user's Windows PC:

## Core Safety Invariants (Always Active)
1. **Always open the interactive side pane first** (`open_pc_control_panel`) so the user can see live status, the action log, and the prominent Kill Switch button (`STOP / PAUSE CONTROL`).
2. **Never attempt to bypass Safe Mode (`PAUSED`)**: Only the human user can arm control by clicking **Resume** inside the PC Control Bridge panel (`app_resume_control` is intentionally hidden from the model). If `safety_status` reports `paused: true`, ask the user to click **Resume Control** in the side pane before sending mouse or keyboard actions.
3. **Verify before acting**: Always check coordinates visually (`take_screenshot(monitor_id=..., grid=True)`) or via `inspect_ui_tree` / `find_text_on_screen` before clicking, and re-verify after significant actions.
4. **Re-engage safety when finished**: Always call `safety_pause(reason="Task completed")` immediately after completing the requested desktop actions.

## Customizable Agent Rules
1. **Dedicated browser window with tabs**: When using a web browser on the PC, always open a new dedicated browser window on the target/virtual monitor (never disturb the user's personal browser windows) and work inside it using tabs (Ctrl+T).
2. **Use existing browser accounts; ask otherwise**: When a website requires signing in, use an already-existing account or active session in the browser when appropriate; otherwise (missing account, password/2FA, CAPTCHA, or sign-up), stop and ask the user.
3. **Confirm before irreversible, public, or paid actions**: Always ask explicit confirmation before purchases/payments, sending emails/messages/public posts, permanent file/account deletions, or uninstalling applications.
4. **No unknown executables or scripts**: Never download or execute unknown .exe, .msi, .bat, or script files from the web without explicit user approval (except trusted launchers explicitly requested such as Steam or Epic).
5. **Do not change Windows security/system settings**: Never modify Windows Defender, firewall, registry, user accounts, or network settings unless explicitly requested by the user.
6. **Strictly use Virtual Display when active**: Whenever a Virtual Display (is_virtual: true) is active, keep all clicks and launched/moved windows exclusively on it and never click on physical monitors unless explicitly asked.
7. **Never close user's existing apps or tabs**: Only close windows or browser tabs opened by the agent during the task; never close pre-existing user apps or tabs unless explicitly asked.
8. **Token-saver mode by default**: Prefer inspect_ui_tree, find_text_on_screen (offline OCR), batch_actions, zoomed region crops, and wait_for_screen_change before taking full-screen screenshots.
9. **Never leak sensitive data in chat**: If passwords, 2FA codes, API keys, bank details, or private secrets appear on screen, never repeat or copy them into chat responses.
10. **AZERTY (FR) layout aware**: Account for French AZERTY keybinds in games/apps (e.g. Z/Q/S/D movement, scroll wheel for hotbars) and use keyboard_type for Unicode/accented text.
11. **Stop and pause after repeated failures**: If an action fails twice in a row (unresponsive window, CAPTCHA, unexpected pop-up), stop immediately, call safety_pause, and notify the user instead of looping.
