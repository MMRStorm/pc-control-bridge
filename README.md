# PC Control Bridge

[![CI](https://github.com/MMRStorm/pc-control-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/MMRStorm/pc-control-bridge/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6.svg)](#)
[![Python: 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](#)

**PC Control Bridge** is a lightweight, localhost-only Windows web application that streams any physical or virtual monitor in real time and exposes reliable mouse & keyboard controls (UI + OpenAPI REST API) so an AI browser agent — such as **Antigravity's built-in browser** — can safely see and operate your PC.

> **Version française** : Un résumé d'installation et d'utilisation en français est disponible en bas de ce document ([Guide rapide FR](#-guide-rapide-français)).

---

## Why PC Control Bridge?

- **Multi-monitor & Virtual Display ready**: Select a secondary physical monitor or a **Sunshine / Virtual Display Driver (VDD)** virtual screen so the AI agent works on its own display without any hall-of-mirrors feedback loop.
- **DPI-accurate coordinates**: Runs with Windows **Per-Monitor V2 DPI Awareness** (`SetProcessDpiAwarenessContext`) and virtual-desktop `SendInput` normalization so clicked coordinates always match true physical pixels — even with mixed scaling (e.g., 150% laptop screen + 100% virtual display) or negative monitor offsets.
- **Layout-independent Unicode typing**: Uses native Windows `ctypes` `SendInput` (`KEYEVENTF_UNICODE`), so typing accents, symbols, and code works identically on **AZERTY, QWERTY, QWERTZ**, and any other keyboard layout.
- **Built for Browser Agents**: Explicit coordinate controls, direct click modes (`Left`, `Right`, `Double`, `Move`, `Drag`), toggleable coordinate grid + live `(x, y)` crosshair, dedicated special-key & hotkey buttons (bypassing browser shortcut interception), and full Swagger/OpenAPI docs.
- **Safety first**: Strictly bound to `127.0.0.1` (never `0.0.0.0`), random per-startup session token, **Safe Mode (starts PAUSED)**, big UI Kill Switch, global Windows emergency hotkeys (`Ctrl+Alt+F12` and `Pause`), human mouse-takeover failsafe, and live SSE action log.

---

## Architecture

```mermaid
flowchart LR
    Agent["Browser / AI Agent\n(Antigravity, Chrome, etc.)"]
    subgraph Local["PC Control Bridge (127.0.0.1:8765 only)"]
        Auth["Per-Startup Token\n(HttpOnly Cookie / Header)"]
        Cap["ScreenCaptureService\nmss + Win32 DPI V2"]
        Safe["SafetyController\nKill Switch + Global Hotkeys\n+ Takeover Failsafe + SSE Log"]
        Win["Win32InputController\nctypes SendInput\n(VirtualDesk + Unicode)"]
    end
    OS["Windows Desktop\n(2nd Monitor / Sunshine Virtual Display)"]

    Agent -- "MJPEG Stream + SSE Events" --> Auth --> Cap
    Agent -- "REST /api/mouse/* & /api/keyboard/*" --> Auth --> Safe --> Win --> OS
    OS --> Cap
```

---

## Quick Start (3 Steps)

### Prerequisites
- **Windows 10 / 11**
- **Python 3.10+** (or [`uv`](https://docs.astral.sh/uv/))

### 1. Clone the repository
```powershell
git clone https://github.com/MMRStorm/pc-control-bridge.git
cd pc-control-bridge
```

### 2. Run the one-click launcher
Double-click **`start.bat`** or run in PowerShell:
```powershell
.\start.ps1
```
The script automatically creates a local `.venv`, installs dependencies, selects the next free localhost port if `8765` is busy, and starts the server on `http://127.0.0.1:8765`.

> Optional flags: `.\start.ps1 -Port 8765` or `.\start.ps1 -StartActive` (starts armed instead of Safe Mode).

### 3. Open the launch URL printed in the terminal
```text
========================================================================
  PC Control Bridge v1.0.0  (Localhost Only)
  Open UI:      http://127.0.0.1:8765/?token=<random-session-token>
  Swagger Docs: http://127.0.0.1:8765/docs
  Emergency Kill Switch: Ctrl+Alt+F12  or  Pause key
========================================================================
```
Open the printed `Open UI` URL in your browser (or Antigravity's browser). The token is exchanged for an `HttpOnly; SameSite=Strict` cookie and immediately stripped from the address bar.

---

## Native Antigravity Plugin (MCP Server + Side-Pane App)

Want **zero browser overhead** and direct native control inside **Google Antigravity**? PC Control Bridge ships as a full **Antigravity Plugin** with:

- **Native MCP Tools (v1.0.0)**:
  - **3x–10x Turbo & Token Savers**: **⚡ Turbo Mode** (`768px / q=55` low-latency captures + optional **Auto Diff-Crop**), fused **`return_screenshot=True`** with smart-settle on `batch_actions`/`mouse_click`/`keyboard_hotkey`/`click_ui_element` (cuts LLM round-trips in half!), parallel **`fast_observe`** (Windows UIA + offline WinRT OCR in 2 concurrent local threads), bundled **`pc-turbo-pilot` (`flash`) subagent**, zoomed crop screenshots, and saved zero-token **Macros**.
  - **Display & Window Control**: `list_monitors`, `list_windows`, `focus_window`, `move_window_to_monitor`, and `launch_app_on_monitor` (launches apps / `https://` / `steam://` URLs straight onto your Virtual Display).
  - **3D Gaming & Zero-Token Reflexes**: Smooth relative 3D camera control (**`mouse_look`** with simultaneous **`hold_keys`** combos), raw hardware **ScanCode** (`KEYEVENTF_SCANCODE`) support for DirectInput/Unreal/Unity games, **Motion Strip** (`take_screenshot(..., frames=3)` stitching 3 frames into 1 image to perceive motion), **30 FPS local `watch_and_trigger`** reflex watcher (~30 ms reaction, 0 tokens), and auto-detected **Game Profiles** (built-in **Minecraft Java AZERTY**, FPS/TPS AZERTY, Steam + custom profiles).
  - **Precision Input & Safety**: `mouse_move/click/drag/scroll`, `keyboard_type` (Unicode/AZERTY), `keyboard_hotkey` (with `hold_ms` & `use_scancode`), opt-in `clipboard_get`/`clipboard_set`, `safety_status`, and `safety_pause`.
- **Interactive Side-Pane MCP App**: live monitor preview, coordinate grid, mini Virtual Display Control, Quick App Launcher + Window mover, Macro Recorder, **Monitor Lock**, **Privacy Shield** (blocks password managers from AI capture/input), **Click-Through Visual Overlay** (monitor border + click ripples), live action log with **Markdown/JSON audit export**, and your prominent **Kill Switch** button.
- **Human-Only Unlock (`visibility: ["app"]`)**: `app_resume_control`, `app_update_safety_config`, `app_toggle_vdd`, and `app_recorder_action` are hidden from the AI model — **only you** clicking inside the side pane can arm control or change safety rules.

### 1-Click Install (Antigravity, Claude Desktop, Cursor, Windsurf)
```powershell
.\install-plugin.ps1                 # Native Google Antigravity Plugin + Side-Pane App
.\install-mcp.ps1 -Client claude     # Claude Desktop
.\install-mcp.ps1 -Client cursor     # Cursor
.\install-mcp.ps1 -Client windsurf   # Windsurf
.\install-mcp.ps1 -Client all        # All supported MCP clients
```
*(No Node.js required — a pre-built single-file `antigravity-plugin/ui/dist/app.html` bundle is included. Pass `-RebuildUI` if you modify the TypeScript UI.)*

To remove it later:
```powershell
.\uninstall-plugin.ps1
```

---

## Optional: Built-in Virtual Display Driver (VDD) Support

Don't have a 2nd physical monitor? You can optionally pair **PC Control Bridge** with an open-source Windows **Virtual Display Driver** ([VirtualDrivers / MTT VDD](https://github.com/VirtualDrivers/Virtual-Display-Driver), **IddSampleDriver**, **Parsec VDD**, or **Sunshine/Apollo SudoVDA**) so the AI agent works on a dedicated virtual screen without any mirror feedback loop.

### Easy Setup (Optional)
1. **Install or toggle the driver** — double-click **`setup-vdd.bat`** (interactive menu) or run in PowerShell:
   ```powershell
   .\scripts\vdd.ps1 install   # Installs VirtualDrivers.Virtual-Display-Driver via winget (Admin)
   .\scripts\vdd.ps1 enable    # Enables the virtual display (Admin)
   .\scripts\vdd.ps1 disable   # Disables the virtual display when done (Admin)
   .\scripts\vdd.ps1 status    # Checks installed VDD adapters (no admin required)
   ```
2. **Or auto-toggle with `start.ps1`**:
   ```powershell
   .\start.ps1 -WithVirtualDisplay -DisableVirtualDisplayOnExit
   ```
3. In Windows **Display Settings**, set multiple displays to **Extend these displays** (100% scale recommended on the virtual screen).
4. **Automatic detection in UI**: When a virtual display is active, PC Control Bridge automatically detects it (`[Virtual]` badge + **Virtual Display** sidebar card) and pre-selects it on startup so you avoid the mirror effect automatically.

> **Security note**: Driver install/enable/disable operations require standard Windows UAC confirmation and are intentionally exposed only through local helper scripts (`scripts/vdd.ps1` / `setup-vdd.bat`) — never via REST API endpoints — so a browser agent cannot trigger elevated driver changes.

---

## Using with Antigravity & a 2nd / Virtual Display

1. **Launch PC Control Bridge** via `start.bat` or `.\start.ps1` (or `.\start.ps1 -WithVirtualDisplay`) and open the launch URL in Antigravity's browser on **Monitor 1**.
2. **Select Monitor 2 (or your Virtual Display)** from the top dropdown (auto-selected if a virtual display is active).
3. **Enable the Grid & Coords toggles** if you want visual `(x, y)` reference lines on the preview.
4. **Click `PAUSED — CLICK TO RESUME`** when you are ready to grant mouse & keyboard control. Hit **`Ctrl+Alt+F12`**, **`Pause`**, or the big red **`STOP / PAUSE CONTROL`** button at any moment to instantly lock all input.

---

## REST API Reference

Interactive OpenAPI / Swagger documentation is available at `http://127.0.0.1:8765/docs`.

Authenticate API calls using the session cookie or the `X-Session-Token: <token>` / `Authorization: Bearer <token>` header.

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/monitors` | List connected physical & virtual monitors (resolution, virtual offset, DPI, scale %, `is_virtual`) |
| `GET` | `/api/vdd` | Inspect optional Windows Virtual Display Driver status, primary adapter, and supported resolutions |
| `POST` | `/api/vdd/toggle` | Enable or disable the Virtual Display Driver (triggers standard Windows UAC confirmation) |
| `POST` | `/api/vdd/resolution` | Switch resolution on an active virtual monitor instantly (no UAC required, virtual monitors only) |
| `GET` | `/api/screenshot` | Capture JPEG/PNG screenshot (`monitor_id`, `format`, `quality`, `grid`, optional `crop_x/y/w/h` zoom) |
| `POST` | `/api/screen/wait-change` | Wait until the target monitor visually changes (saves tokens vs manual polling) |
| `GET` | `/api/stream` | Live MJPEG video stream (`monitor_id`, `fps`, `quality`) |
| `GET` | `/api/status` | Server status, Kill Switch, Monitor Lock, and current OS cursor position |
| `POST` | `/api/mouse/move` | Move cursor to monitor-local physical pixels `(x, y)` |
| `POST` | `/api/mouse/look` | Smooth relative 3D camera rotation `(dx, dy)` with optional simultaneous `hold_keys` + `use_scancode` |
| `POST` | `/api/screen/watch-trigger` | Local 30 FPS zero-token reflex loop watching a region (`change`/`color_match`/`color_absent`) and firing actions |
| `GET` / `POST` / `DELETE` | `/api/game-profiles` | Auto-detect and manage per-game profiles (keybinds, ScanCode flag, UI coords — includes Minecraft AZERTY) |
| `POST` | `/api/mouse/click` | Click or press-and-hold (`left` / `right` / `middle`, `clicks=1..3`, `hold_ms=0..10000`) at `(x, y)` |
| `POST` | `/api/mouse/drag` | Smooth drag-and-drop from `(start_x, start_y)` to `(end_x, end_y)` (`duration_ms`) |
| `POST` | `/api/mouse/scroll` | Vertical/horizontal scroll (`delta_y`, `delta_x`, optional `(x, y)`) |
| `POST` | `/api/actions/batch` | Execute up to 20 mouse/keyboard/wait actions atomically with per-step Kill Switch & Monitor Lock checks |
| `POST` | `/api/keyboard/type` | Type arbitrary Unicode text (`AZERTY`/`QWERTY`/accents safe, optional `press_enter`) |
| `POST` | `/api/keyboard/hotkey` | Send/hold special keys or shortcuts (e.g. `["ctrl", "c"]`, `["w"]`, `hold_ms=0..10000`) |
| `GET` | `/api/ui/tree` | Inspect Windows UI Automation tree of a window (5x–10x fewer tokens than screenshots) |
| `POST` | `/api/ui/click` | Locate a Windows UI element by name/AutomationId and click its exact center |
| `POST` | `/api/ocr` | Offline native Windows 10/11 OCR (`Windows.Media.Ocr`) returning exact click coordinates |
| `POST` | `/api/observe/fast` | Parallel local UIA + WinRT OCR (~180ms, zero image tokens) |
| `GET` / `POST` / `PUT` / `DELETE` | `/api/rules` | Manage customizable Agent Rules (check/uncheck, edit, add, delete, reset; synced to `AGENTS.md`) |
| `POST` | `/api/apps/launch` | Safely launch an app or `https://`/`steam://` URI and move its window to a target monitor |
| `GET` / `POST` | `/api/macros` | List or save reusable zero-token action macros (plus `/api/macros/{name}/run` & recorder endpoints) |
| `GET` | `/api/windows` | List visible top-level Windows apps (`hwnd`, `title`, `process_name`, `monitor_id`) |
| `POST` | `/api/windows/focus` | Restore and focus a window by `hwnd` |
| `POST` | `/api/windows/move` | Move an open window directly onto a target monitor (e.g. Virtual Display) |
| `GET` / `POST` | `/api/clipboard` | Read/write Windows clipboard text (disabled by default — requires opt-in Safety toggle + armed control) |
| `POST` | `/api/safety/pause` | Engage Kill Switch immediately (blocks all input with `HTTP 423 Locked`) |
| `POST` | `/api/safety/resume` | Disengage Kill Switch and arm control |
| `POST` | `/api/safety/config` | Toggle failsafes, Monitor Lock, Privacy Shield blocklist, Click-Through Visual Overlay, and opt-in clipboard |
| `GET` | `/api/logs` | Retrieve recent live action log entries |
| `GET` | `/api/logs/export` | Download the full action audit log as Markdown (`?format=markdown`) or JSON (`?format=json`) |
| `GET` | `/api/events` | Server-Sent Events stream for real-time Kill Switch & action log updates |

---

## Security

PC Control Bridge grants full local mouse and keyboard control on your Windows session. Treat it with care:

- **Localhost only (`127.0.0.1`) + Anti-DNS-Rebinding**: The server refuses to bind to `0.0.0.0` or any LAN/public IP address, and middleware rejects any non-localhost `Host` header (`HTTP 403`). **Never expose this port through a reverse proxy, tunnel, or port-forward without strong external authentication and isolation.**
- **Per-startup random token + Anti-Brute-Force**: A fresh 256-bit token (`secrets.token_urlsafe(32)`) is generated in memory on every launch. Opening `/?token=...` immediately exchanges it for an `HttpOnly; SameSite=Strict` cookie and redirects (`303 See Other`) to `/`; query tokens are rejected on mutating (`POST`/`DELETE`) endpoints, redacted from Uvicorn access logs, and `/api/auth/login` enforces sliding-window rate limiting (`HTTP 429`) with audit logging.
- **Authenticated Swagger & Strict Headers**: Even `/docs` and `/openapi.json` require a valid session cookie/token. All responses enforce `Content-Security-Policy`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, anti-CSRF `Origin`/`Sec-Fetch-Site` validation, and bounded MJPEG/SSE concurrency limits (`HTTP 429`).
- **Safe Mode by default**: Control starts **PAUSED** (`HTTP 423 Locked` on all mouse/keyboard endpoints) until you explicitly click **Resume**.
- **Instant Kill Switch (3 layers)**:
  1. Prominent **`STOP / PAUSE CONTROL`** button in the web UI.
  2. Global Windows emergency hotkeys (**`Ctrl+Alt+F12`** and **`Pause`**), active even when the browser is not focused.
  3. **Human takeover failsafe**: Automatically pauses control if the cursor moves to the top-left corner `(0, 0)` or jumps unexpectedly during/right after an injected mouse action.
- **Monitor bounds enforcement**: Coordinates outside the target monitor's physical dimensions are rejected (`HTTP 422`) so actions cannot spill onto another screen.
- **Elevation note (UIPI)**: Windows blocks standard-privilege `SendInput` into Administrator windows (UAC/elevated apps). Running PC Control Bridge as a standard (non-admin) user is recommended so an agent cannot interact with elevated system prompts.

---

## Development & Tests

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -v
```

---

## Guide rapide (Français)

1. **Cloner et lancer** :
   - **Application web locale** : double-cliquez sur `start.bat` (ou `.\start.ps1`), puis ouvrez l'URL `http://127.0.0.1:8765/?token=...` affichée dans la console.
   - **Plugin natif Antigravity (MCP + panneau latéral)** : exécutez `.\install-plugin.ps1` pour installer le plugin dans `%USERPROFILE%\.gemini\config\plugins\pc-control-bridge\`, puis ouvrez l'onglet **PC Control Bridge** depuis le menu **`+`** du panneau latéral d'Antigravity.
2. **Écran virtuel optionnel (Virtual Display Driver)** : si vous n'avez pas de 2ᵉ écran physique, double-cliquez sur `setup-vdd.bat` (ou lancez `.\scripts\vdd.ps1 install` puis `.\start.ps1 -WithVirtualDisplay`). L'écran virtuel est détecté et pré-sélectionné automatiquement dans l'interface pour éviter l'effet miroir.
3. **Sécurité & Kill Switch** : le pont démarre en mode **PAUSED** (en mode plugin, le bouton *Resume* est même invisible au modèle IA via `visibility: ["app"]`). À tout moment, cliquez sur **`STOP / PAUSE CONTROL`**, appuyez sur **`Ctrl+Alt+F12`** ou la touche **`Pause`**, ou déplacez votre souris dans le coin haut-gauche `(0, 0)` pour couper immédiatement le contrôle.

---

## License

MIT — see [LICENSE](LICENSE).
