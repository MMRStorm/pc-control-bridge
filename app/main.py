"""FastAPI server for PC Control Bridge."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
import secrets
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.batch import execute_batch_steps
from app.capture import (
    ScreenCaptureService,
    get_cursor_position,
    get_virtual_desktop_bounds,
    monitor_to_virtual,
)
from app.config import Settings, load_settings
from app.input_win32 import InputAbortedError, Win32InputController
from app.models import (
    ActionLogEntry,
    ActionResponse,
    BatchActionsRequest,
    BatchActionsResponse,
    ClipboardRequest,
    ClipboardResponse,
    KeyboardHotkeyRequest,
    KeyboardTypeRequest,
    LoginRequest,
    MonitorsResponse,
    MouseClickRequest,
    MouseDragRequest,
    MouseMoveRequest,
    MouseScrollRequest,
    SafetyConfigRequest,
    SafetyStatus,
    StatusResponse,
    VddResolutionRequest,
    VddStatusResponse,
    VddToggleRequest,
    WaitChangeRequest,
    WaitChangeResponse,
    WindowFocusRequest,
    WindowMoveRequest,
    WindowsResponse,
)
from app.safety import ControlPausedError, SafetyController
from app.security import (
    ConcurrencyGuard,
    LoginRateLimiter,
    MUTATING_METHODS,
    STRICT_UI_CSP,
    SWAGGER_DOCS_CSP,
    install_log_redaction,
    is_valid_localhost_host,
    is_valid_mutating_origin,
)
from app.vdd import get_vdd_status, set_vdd_enabled, set_virtual_monitor_resolution
from app.windows_win32 import (
    focus_window,
    get_clipboard_text,
    list_windows,
    move_window_to_monitor,
    set_clipboard_text,
)

logger = logging.getLogger("pc_control_bridge")
STATIC_DIR = Path(__file__).resolve().parent / "static"


def _extract_request_token(request: Request, *, allow_query: bool = True) -> str | None:
    """Extract session token from HttpOnly cookie, header, Bearer auth, or (for GET only) query string."""
    cookie_name: str = request.app.state.settings.cookie_name
    cookie_token = request.cookies.get(cookie_name)
    if cookie_token:
        return cookie_token

    header_token = request.headers.get("X-Session-Token")
    if header_token:
        return header_token.strip()

    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()

    if allow_query and request.method.upper() == "GET":
        query_token = request.query_params.get("token")
        if query_token:
            return query_token.strip()

    return None


def _is_token_valid(request: Request, token: str | None) -> bool:
    if not token:
        return False
    expected: str = request.app.state.settings.session_token
    return secrets.compare_digest(token, expected)


def require_auth(request: Request) -> None:
    """FastAPI dependency enforcing valid per-startup session authentication."""
    allow_query = request.method.upper() == "GET"
    token = _extract_request_token(request, allow_query=allow_query)
    if not _is_token_valid(request, token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid session token. Open the launch URL printed in the server console or send X-Session-Token.",
        )


def _set_session_cookie(response: Response, settings: Settings) -> None:
    response.set_cookie(
        key=settings.cookie_name,
        value=settings.session_token,
        httponly=True,
        samesite="strict",
        secure=False,  # Localhost HTTP only
        path="/",
    )


def create_app(
    *,
    settings: Settings | None = None,
    capture_service: ScreenCaptureService | None = None,
    input_controller: Win32InputController | None = None,
    safety_controller: SafetyController | None = None,
    enable_background_watchers: bool = True,
    max_mjpeg_streams: int = 4,
    max_sse_clients: int = 10,
) -> FastAPI:
    """Application factory supporting dependency injection for clean testing."""
    cfg = settings or load_settings()
    capture = capture_service or ScreenCaptureService()
    win_input = input_controller or Win32InputController()
    safety = safety_controller or SafetyController(
        start_paused=cfg.start_paused,
        failsafe_enabled=cfg.failsafe_enabled,
        corner_failsafe_enabled=cfg.corner_failsafe_enabled,
        max_log_entries=cfg.max_log_entries,
        enable_background_watchers=enable_background_watchers,
    )
    login_limiter = LoginRateLimiter(max_failures=8, window_seconds=60.0)
    stream_guard = ConcurrencyGuard(max_slots=max_mjpeg_streams)
    sse_guard = ConcurrencyGuard(max_slots=max_sse_clients)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        install_log_redaction()
        loop = asyncio.get_running_loop()
        safety.start(loop=loop)
        print("\n" + "=" * 72)
        print(f"  PC Control Bridge v{__version__}  (Localhost Only)")
        print(f"  Open UI:      {cfg.launch_url}")
        print(f"  Swagger Docs: {cfg.base_url}/docs  (requires active session)")
        print(f"  Session Token: {cfg.session_token}")
        print("  Emergency Kill Switch: Ctrl+Alt+F12  or  Pause key")
        print("=" * 72 + "\n", flush=True)
        try:
            yield
        finally:
            safety.stop()

    app = FastAPI(
        title="PC Control Bridge",
        version=__version__,
        description=(
            "Localhost-only Windows screen streaming and safe mouse/keyboard control bridge "
            "designed for AI browser agents (e.g. Antigravity) and multi-monitor / Sunshine virtual displays."
        ),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    app.state.settings = cfg
    app.state.capture = capture
    app.state.input = win_input
    app.state.safety = safety
    app.state.login_limiter = login_limiter
    app.state.stream_guard = stream_guard
    app.state.sse_guard = sse_guard

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        # 1. Anti-DNS-rebinding: strictly require localhost / 127.0.0.1 Host header
        if not is_valid_localhost_host(request.headers.get("host")):
            return JSONResponse(
                {"detail": "Forbidden Host header (DNS rebinding protection)."},
                status_code=status.HTTP_403_FORBIDDEN,
            )

        # 2. Anti-CSRF: validate Origin and Sec-Fetch-Site on all mutating methods
        if request.method.upper() in MUTATING_METHODS:
            if not is_valid_mutating_origin(
                request.headers.get("origin"),
                request.headers.get("sec-fetch-site"),
            ):
                return JSONResponse(
                    {"detail": "Cross-origin mutating requests are forbidden."},
                    status_code=status.HTTP_403_FORBIDDEN,
                )

        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path == "/docs":
            response.headers["Content-Security-Policy"] = SWAGGER_DOCS_CSP
        else:
            response.headers["Content-Security-Policy"] = STRICT_UI_CSP
        if request.url.path.startswith("/api/") or request.url.path in ("/docs", "/openapi.json"):
            response.headers["Cache-Control"] = "no-store"
        return response

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # ── Authenticated OpenAPI & Swagger Docs ────────────────────────────────

    @app.get("/openapi.json", include_in_schema=False, dependencies=[Depends(require_auth)])
    async def get_openapi_schema():
        return JSONResponse(app.openapi())

    @app.get("/docs", include_in_schema=False, dependencies=[Depends(require_auth)])
    async def get_swagger_docs():
        return get_swagger_ui_html(
            openapi_url="/openapi.json",
            title=f"{app.title} - Swagger UI",
        )

    # ── Web UI & Authentication ─────────────────────────────────────────────

    @app.get("/", include_in_schema=False)
    async def index(request: Request, token: str | None = Query(default=None)):
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            return HTMLResponse("<h1>PC Control Bridge UI not found</h1>", status_code=500)

        # Exchange valid ?token= for HttpOnly SameSite=Strict cookie and immediately 303 redirect to /
        if token and _is_token_valid(request, token):
            redirect = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
            redirect.headers["Cache-Control"] = "no-store"
            _set_session_cookie(redirect, cfg)
            return redirect

        response = FileResponse(index_path, media_type="text/html; charset=utf-8")
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/api/auth/login", tags=["Auth"])
    async def auth_login(payload: LoginRequest, request: Request):
        """Validate the startup session token and issue an HttpOnly SameSite=Strict session cookie."""
        allowed, retry_after = login_limiter.check_allowed()
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Too many failed login attempts. Try again in {retry_after}s.",
                headers={"Retry-After": str(retry_after)},
            )

        if not _is_token_valid(request, payload.token.strip()):
            login_limiter.record_failure()
            safety.record_log(
                category="safety",
                action="auth_failed",
                details="Rejected invalid session token on /api/auth/login",
                status="blocked",
            )
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session token.")

        login_limiter.reset()
        response = JSONResponse({"ok": True})
        _set_session_cookie(response, cfg)
        return response

    @app.get("/api/auth/check", tags=["Auth"])
    async def auth_check(request: Request):
        """Check whether the current browser session is authenticated (never reveals the token)."""
        token = _extract_request_token(request)
        return {"authenticated": _is_token_valid(request, token)}

    # ── Status & Monitors ───────────────────────────────────────────────────

    @app.get("/api/status", response_model=StatusResponse, tags=["System"], dependencies=[Depends(require_auth)])
    async def get_status():
        """Return server status, Kill Switch state, cursor coordinates, and monitor count."""
        cx, cy = get_cursor_position()
        monitors = capture.list_monitors()
        return StatusResponse(
            version=__version__,
            authenticated=True,
            safety=safety.get_status(),
            cursor={"x": cx, "y": cy},
            monitors_count=len(monitors),
        )

    @app.get("/api/monitors", response_model=MonitorsResponse, tags=["Display"], dependencies=[Depends(require_auth)])
    async def get_monitors():
        """List all detected physical and virtual monitors with DPI scaling and physical pixel bounds."""
        return MonitorsResponse(
            monitors=capture.list_monitors(),
            virtual_desktop=get_virtual_desktop_bounds(),
        )

    @app.get("/api/vdd", response_model=VddStatusResponse, tags=["Display"], dependencies=[Depends(require_auth)])
    async def get_virtual_display_status():
        """Inspect optional Windows Virtual Display Driver (VDD/Sunshine/Parsec) installation and active monitors."""
        monitors = capture.list_monitors()
        return await asyncio.to_thread(get_vdd_status, monitors)

    @app.post("/api/vdd/toggle", response_model=VddStatusResponse, tags=["Display"], dependencies=[Depends(require_auth)])
    async def toggle_virtual_display(req: VddToggleRequest):
        """Enable or disable the Virtual Display Driver PnP adapter (triggers Windows UAC confirmation if non-admin)."""
        try:
            dev = await asyncio.to_thread(set_vdd_enabled, req.enabled, instance_id=req.instance_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

        verb = "Enabled" if req.enabled else "Disabled"
        safety.record_log(
            category="system",
            action="vdd_toggle",
            details=f"{verb} {dev.friendly_name} ({dev.instance_id})",
            status="ok",
        )
        monitors = await asyncio.to_thread(capture.list_monitors)
        return await asyncio.to_thread(get_vdd_status, monitors)

    @app.post("/api/vdd/resolution", response_model=ActionResponse, tags=["Display"], dependencies=[Depends(require_auth)])
    async def set_virtual_display_resolution(req: VddResolutionRequest):
        """Change resolution on an active virtual monitor instantly (no UAC required)."""
        try:
            mon = await asyncio.to_thread(capture.get_monitor, req.monitor_id)
            await asyncio.to_thread(set_virtual_monitor_resolution, mon, req.width, req.height)
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

        details = f"Set Virtual Monitor #{req.monitor_id} resolution to {req.width}x{req.height}"
        safety.record_log(category="system", action="vdd_resolution", details=details, monitor_id=req.monitor_id)
        return ActionResponse(action="vdd_resolution", details=details, monitor_id=req.monitor_id)

    @app.get("/api/screenshot", tags=["Display"], dependencies=[Depends(require_auth)])
    async def get_screenshot(
        monitor_id: int = Query(1, ge=1, description="1-based monitor index"),
        format: str = Query("jpeg", pattern="^(jpeg|jpg|png)$"),
        quality: int = Query(85, ge=25, le=95),
        grid: bool = Query(False, description="Overlay a coordinate grid for AI visual targeting"),
        max_width: int | None = Query(None, ge=320, le=7680),
        crop_x: int | None = Query(None, ge=0, description="Optional zoom crop left X (monitor pixels)"),
        crop_y: int | None = Query(None, ge=0, description="Optional zoom crop top Y (monitor pixels)"),
        crop_w: int | None = Query(None, ge=32, description="Optional zoom crop width"),
        crop_h: int | None = Query(None, ge=32, description="Optional zoom crop height"),
    ):
        """Capture a single screenshot (full monitor or zoomed sub-region)."""
        region: tuple[int, int, int, int] | None = None
        if any(v is not None for v in (crop_x, crop_y, crop_w, crop_h)):
            if None in (crop_x, crop_y, crop_w, crop_h):
                raise HTTPException(status_code=422, detail="Provide all 4 crop_x, crop_y, crop_w, crop_h parameters.")
            region = (int(crop_x), int(crop_y), int(crop_w), int(crop_h))

        kwargs: dict[str, Any] = {
            "monitor_id": monitor_id,
            "fmt": "png" if format == "png" else "jpeg",
            "quality": quality,
            "grid": grid,
            "max_width": max_width,
        }
        if region is not None:
            kwargs["region"] = region

        try:
            img_bytes, content_type, mon = await asyncio.to_thread(capture.capture_bytes, **kwargs)
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

        return Response(
            content=img_bytes,
            media_type=content_type,
            headers={
                "X-Monitor-Id": str(mon.id),
                "X-Monitor-Width": str(mon.width),
                "X-Monitor-Height": str(mon.height),
                "X-Monitor-Dpi": str(mon.dpi),
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/screen/wait-change", response_model=WaitChangeResponse, tags=["Display"], dependencies=[Depends(require_auth)])
    async def wait_screen_change(req: WaitChangeRequest):
        """Wait until the selected monitor (or crop region) visually changes or timeout expires."""
        region: tuple[int, int, int, int] | None = None
        if any(v is not None for v in (req.crop_x, req.crop_y, req.crop_w, req.crop_h)):
            if None in (req.crop_x, req.crop_y, req.crop_w, req.crop_h):
                raise HTTPException(status_code=422, detail="Provide all 4 crop_x, crop_y, crop_w, crop_h parameters.")
            region = (int(req.crop_x), int(req.crop_y), int(req.crop_w), int(req.crop_h))

        try:
            changed, elapsed_ms, diff_score = await asyncio.to_thread(
                capture.wait_for_screen_change,
                monitor_id=req.monitor_id,
                timeout_s=req.timeout_s,
                poll_interval_ms=req.poll_interval_ms,
                threshold=req.threshold,
                region=region,
            )
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

        return WaitChangeResponse(
            changed=changed,
            elapsed_ms=elapsed_ms,
            diff_score=diff_score,
            monitor_id=req.monitor_id,
        )

    @app.get("/api/stream", tags=["Display"], dependencies=[Depends(require_auth)])
    async def stream_monitor(
        monitor_id: int = Query(1, ge=1),
        fps: int = Query(12, ge=1, le=30),
        quality: int = Query(75, ge=25, le=95),
        max_width: int | None = Query(None, ge=320, le=7680),
    ):
        """Stream live MJPEG video of the selected monitor."""
        try:
            capture.get_monitor(monitor_id)
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

        if not stream_guard.acquire():
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Maximum concurrent MJPEG streams ({stream_guard.max_slots}) reached.",
            )

        async def _guarded_stream():
            try:
                async for chunk in capture.mjpeg_stream(
                    monitor_id=monitor_id,
                    fps=fps,
                    quality=quality,
                    max_width=max_width,
                ):
                    yield chunk
            finally:
                stream_guard.release()

        return StreamingResponse(
            _guarded_stream(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers={"Cache-Control": "no-store"},
        )

    # ── Mouse Control Endpoints ─────────────────────────────────────────────

    def _resolve_target(monitor_id: int, x: int, y: int) -> tuple[int, int]:
        try:
            mon = capture.get_monitor(monitor_id)
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
        try:
            return monitor_to_virtual(mon, x, y)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/mouse/move", response_model=ActionResponse, tags=["Mouse"], dependencies=[Depends(require_auth)])
    async def mouse_move(req: MouseMoveRequest):
        """Move the mouse cursor to monitor-local physical pixels (x, y)."""
        abs_x, abs_y = _resolve_target(req.monitor_id, req.x, req.y)
        details = f"Move to ({req.x}, {req.y}) on monitor {req.monitor_id}"

        def _exec() -> None:
            with safety.input_lock:
                safety.assert_allowed("mouse", "move", details, monitor_id=req.monitor_id)
                safety.mark_action_start()
                try:
                    win_input.move(abs_x, abs_y)
                finally:
                    safety.mark_action_end((abs_x, abs_y))
                safety.record_log(category="mouse", action="move", details=details, monitor_id=req.monitor_id)

        try:
            await asyncio.to_thread(_exec)
        except ControlPausedError as exc:
            raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=str(exc)) from exc

        return ActionResponse(action="move", details=details, monitor_id=req.monitor_id)

    @app.post("/api/mouse/click", response_model=ActionResponse, tags=["Mouse"], dependencies=[Depends(require_auth)])
    async def mouse_click(req: MouseClickRequest):
        """Move and click/hold (left/right/middle, single/double, optional hold_ms) at monitor-local pixels (x, y)."""
        abs_x, abs_y = _resolve_target(req.monitor_id, req.x, req.y)
        click_label = "Double-click" if req.clicks == 2 else f"{req.clicks}x click" if req.clicks > 2 else "Click"
        hold_str = f", hold={req.hold_ms}ms" if req.hold_ms != 15 else ""
        details = f"{click_label} ({req.button}{hold_str}) at ({req.x}, {req.y}) on monitor {req.monitor_id}"

        def _exec() -> None:
            with safety.input_lock:
                safety.assert_allowed("mouse", "click", details, monitor_id=req.monitor_id)
                safety.mark_action_start()
                try:
                    win_input.click(
                        abs_x,
                        abs_y,
                        button=req.button,
                        clicks=req.clicks,
                        hold_ms=req.hold_ms,
                        abort_check=lambda: safety.assert_not_aborted(),
                    )
                finally:
                    safety.mark_action_end((abs_x, abs_y))
                safety.record_log(category="mouse", action="click", details=details, monitor_id=req.monitor_id)

        try:
            await asyncio.to_thread(_exec)
        except (ControlPausedError, InputAbortedError) as exc:
            raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=str(exc)) from exc

        return ActionResponse(action="click", details=details, monitor_id=req.monitor_id)

    @app.post("/api/mouse/drag", response_model=ActionResponse, tags=["Mouse"], dependencies=[Depends(require_auth)])
    async def mouse_drag(req: MouseDragRequest):
        """Drag from (start_x, start_y) to (end_x, end_y) on the selected monitor."""
        start_abs_x, start_abs_y = _resolve_target(req.monitor_id, req.start_x, req.start_y)
        end_abs_x, end_abs_y = _resolve_target(req.monitor_id, req.end_x, req.end_y)
        details = (
            f"Drag ({req.button}) ({req.start_x},{req.start_y}) -> "
            f"({req.end_x},{req.end_y}) [{req.duration_ms}ms] on monitor {req.monitor_id}"
        )

        def _exec() -> None:
            with safety.input_lock:
                safety.assert_allowed("mouse", "drag", details, monitor_id=req.monitor_id)
                safety.mark_action_start()
                last_expected = (start_abs_x, start_abs_y)

                def _abort_check(cur_x: int, cur_y: int) -> None:
                    nonlocal last_expected
                    safety.assert_not_aborted(expected_pos=last_expected)
                    last_expected = (cur_x, cur_y)

                try:
                    win_input.drag(
                        start_abs_x,
                        start_abs_y,
                        end_abs_x,
                        end_abs_y,
                        button=req.button,
                        duration_ms=req.duration_ms,
                        abort_check=_abort_check,
                    )
                finally:
                    safety.mark_action_end((end_abs_x, end_abs_y))
                safety.record_log(category="mouse", action="drag", details=details, monitor_id=req.monitor_id)

        try:
            await asyncio.to_thread(_exec)
        except (ControlPausedError, InputAbortedError) as exc:
            raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=str(exc)) from exc

        return ActionResponse(action="drag", details=details, monitor_id=req.monitor_id)

    @app.post("/api/mouse/scroll", response_model=ActionResponse, tags=["Mouse"], dependencies=[Depends(require_auth)])
    async def mouse_scroll(req: MouseScrollRequest):
        """Scroll vertically and/or horizontally (optionally positioning the cursor first)."""
        if req.delta_y == 0 and req.delta_x == 0:
            raise HTTPException(
                status_code=422,
                detail="At least one of delta_y or delta_x must be non-zero.",
            )

        abs_pos: tuple[int, int] | None = None
        if req.x is not None and req.y is not None:
            abs_pos = _resolve_target(req.monitor_id, req.x, req.y)
            loc_str = f" at ({req.x}, {req.y}) on monitor {req.monitor_id}"
        else:
            loc_str = ""
        details = f"Scroll (dy={req.delta_y}, dx={req.delta_x}){loc_str}"

        def _exec() -> None:
            with safety.input_lock:
                safety.assert_allowed("mouse", "scroll", details, monitor_id=req.monitor_id if abs_pos else None)
                safety.mark_action_start()
                try:
                    win_input.scroll(
                        delta_y=req.delta_y,
                        delta_x=req.delta_x,
                        abs_x=abs_pos[0] if abs_pos else None,
                        abs_y=abs_pos[1] if abs_pos else None,
                    )
                finally:
                    safety.mark_action_end(abs_pos)
                safety.record_log(
                    category="mouse",
                    action="scroll",
                    details=details,
                    monitor_id=req.monitor_id if abs_pos else None,
                )

        try:
            await asyncio.to_thread(_exec)
        except ControlPausedError as exc:
            raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=str(exc)) from exc

        return ActionResponse(action="scroll", details=details, monitor_id=req.monitor_id if abs_pos else None)

    # ── Keyboard Control Endpoints ──────────────────────────────────────────

    @app.post("/api/keyboard/type", response_model=ActionResponse, tags=["Keyboard"], dependencies=[Depends(require_auth)])
    async def keyboard_type(req: KeyboardTypeRequest):
        """Type Unicode text cleanly on any keyboard layout (AZERTY, QWERTY, accents, symbols)."""
        preview = req.text if len(req.text) <= 40 else req.text[:37] + "..."
        preview = preview.replace("\n", "\\n")
        suffix = " + Enter" if req.press_enter else ""
        details = f'Type "{preview}" ({len(req.text)} chars{suffix})'

        def _exec() -> None:
            with safety.input_lock:
                safety.assert_allowed("keyboard", "type", details)
                safety.mark_action_start()
                try:
                    win_input.type_text(
                        req.text,
                        interval_ms=req.interval_ms,
                        press_enter=req.press_enter,
                        abort_check=lambda: safety.assert_not_aborted(),
                    )
                finally:
                    safety.mark_action_end(None)
                safety.record_log(category="keyboard", action="type", details=details)

        try:
            await asyncio.to_thread(_exec)
        except (ControlPausedError, InputAbortedError) as exc:
            raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=str(exc)) from exc

        return ActionResponse(action="type", details=details)

    @app.post("/api/keyboard/hotkey", response_model=ActionResponse, tags=["Keyboard"], dependencies=[Depends(require_auth)])
    async def keyboard_hotkey(req: KeyboardHotkeyRequest):
        """Send a special key or simultaneous hotkey combination (optional hold_ms up to 10s)."""
        combo = "+".join(req.keys)
        hold_str = f" (hold={req.hold_ms}ms)" if req.hold_ms != 20 else ""
        details = f"Hotkey [{combo}]{hold_str}"

        def _exec() -> None:
            with safety.input_lock:
                safety.assert_allowed("keyboard", "hotkey", details)
                safety.mark_action_start()
                try:
                    win_input.hotkey(
                        req.keys,
                        hold_ms=req.hold_ms,
                        abort_check=lambda: safety.assert_not_aborted(),
                    )
                finally:
                    safety.mark_action_end(None)
                safety.record_log(category="keyboard", action="hotkey", details=details)

        try:
            await asyncio.to_thread(_exec)
        except (ControlPausedError, InputAbortedError) as exc:
            raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=str(exc)) from exc
        except ValueError as exc:
            safety.record_log(category="keyboard", action="hotkey", details=f"Invalid hotkey: {exc}", status="error")
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        return ActionResponse(action="hotkey", details=details)

    # ── Safety / Kill Switch & Live Event Log ───────────────────────────────

    @app.post("/api/safety/pause", response_model=SafetyStatus, tags=["Safety"], dependencies=[Depends(require_auth)])
    async def safety_pause(reason: str = Query("Paused via UI / API", max_length=200)):
        """Immediately engage the Kill Switch to block all mouse and keyboard input."""
        return safety.pause(reason=reason)

    @app.post("/api/safety/resume", response_model=SafetyStatus, tags=["Safety"], dependencies=[Depends(require_auth)])
    async def safety_resume():
        """Disengage the Kill Switch and allow mouse/keyboard control."""
        return safety.resume()

    @app.post("/api/safety/config", response_model=SafetyStatus, tags=["Safety"], dependencies=[Depends(require_auth)])
    async def safety_config(req: SafetyConfigRequest):
        """Update failsafe toggles, Monitor Lock sandbox, and opt-in clipboard permission."""
        return safety.update_config(
            failsafe_enabled=req.failsafe_enabled,
            corner_failsafe_enabled=req.corner_failsafe_enabled,
            locked_monitor_id=req.locked_monitor_id,
            clipboard_enabled=req.clipboard_enabled,
        )

    # ── Batch Actions, Window Manager & Opt-in Clipboard ────────────────────

    @app.post("/api/actions/batch", response_model=BatchActionsResponse, tags=["Mouse"], dependencies=[Depends(require_auth)])
    async def batch_actions(req: BatchActionsRequest):
        """Execute up to 20 mouse/keyboard/wait steps atomically with per-step Kill Switch & Monitor Lock checks."""
        try:
            executed_details = await asyncio.to_thread(
                execute_batch_steps,
                steps=req.steps,
                default_monitor_id=req.monitor_id,
                capture=capture,
                win_input=win_input,
                safety=safety,
            )
        except (ControlPausedError, InputAbortedError) as exc:
            raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        return BatchActionsResponse(executed=len(executed_details), details=executed_details)

    @app.get("/api/windows", response_model=WindowsResponse, tags=["Windows"], dependencies=[Depends(require_auth)])
    async def get_windows():
        """List visible top-level Windows applications and which monitor each is on."""
        monitors = await asyncio.to_thread(capture.list_monitors)
        wins = await asyncio.to_thread(list_windows, monitors)
        return WindowsResponse(windows=wins)

    @app.post("/api/windows/focus", response_model=ActionResponse, tags=["Windows"], dependencies=[Depends(require_auth)])
    async def focus_win(req: WindowFocusRequest):
        """Focus/restore a top-level Windows window by HWND."""
        details = f"Focus window hwnd={req.hwnd}"
        try:
            await asyncio.to_thread(safety.assert_allowed, "system", "focus_window", details)
            await asyncio.to_thread(focus_window, req.hwnd)
        except ControlPausedError as exc:
            raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

        safety.record_log(category="system", action="focus_window", details=details)
        return ActionResponse(action="focus_window", details=details)

    @app.post("/api/windows/move", response_model=ActionResponse, tags=["Windows"], dependencies=[Depends(require_auth)])
    async def move_win(req: WindowMoveRequest):
        """Move a top-level window straight onto the target monitor (e.g. Virtual Display)."""
        try:
            mon = await asyncio.to_thread(capture.get_monitor, req.monitor_id)
        except KeyError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

        details = f"Move window hwnd={req.hwnd} to monitor {req.monitor_id} (maximize={req.maximize})"
        try:
            await asyncio.to_thread(move_window_to_monitor, req.hwnd, mon, maximize=req.maximize)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

        safety.record_log(category="system", action="move_window", details=details, monitor_id=req.monitor_id)
        return ActionResponse(action="move_window", details=details, monitor_id=req.monitor_id)

    @app.get("/api/clipboard", response_model=ClipboardResponse, tags=["Clipboard"], dependencies=[Depends(require_auth)])
    async def read_clipboard():
        """Read Unicode text from the Windows clipboard (requires opt-in clipboard_enabled + control armed)."""
        try:
            safety.assert_clipboard_allowed("clipboard_get")
            text = await asyncio.to_thread(get_clipboard_text)
        except ControlPausedError as exc:
            raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

        safety.record_log(category="system", action="clipboard_get", details=f"Read clipboard ({len(text)} chars)")
        return ClipboardResponse(text=text)

    @app.post("/api/clipboard", response_model=ActionResponse, tags=["Clipboard"], dependencies=[Depends(require_auth)])
    async def write_clipboard(req: ClipboardRequest):
        """Write Unicode text to the Windows clipboard (requires opt-in clipboard_enabled + control armed)."""
        try:
            safety.assert_clipboard_allowed("clipboard_set")
            await asyncio.to_thread(set_clipboard_text, req.text)
        except ControlPausedError as exc:
            raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

        details = f"Set clipboard ({len(req.text)} chars)"
        safety.record_log(category="system", action="clipboard_set", details=details)
        return ActionResponse(action="clipboard_set", details=details)

    @app.get("/api/logs", response_model=list[ActionLogEntry], tags=["Safety"], dependencies=[Depends(require_auth)])
    async def get_logs(limit: int = Query(100, ge=1, le=200)):
        """Retrieve recent logged actions."""
        return safety.get_logs(limit=limit)

    @app.delete("/api/logs", tags=["Safety"], dependencies=[Depends(require_auth)])
    async def clear_logs():
        """Clear the in-memory live action log."""
        safety.clear_logs()
        return {"ok": True}

    @app.get("/api/events", tags=["Safety"], dependencies=[Depends(require_auth)])
    async def stream_events(request: Request):
        """Server-Sent Events stream delivering real-time Kill Switch updates and action log entries."""
        if not sse_guard.acquire():
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Maximum concurrent SSE connections ({sse_guard.max_slots}) reached.",
            )
        queue = safety.subscribe()

        async def _event_gen():
            try:
                # Initial snapshot
                init_payload = {
                    "type": "init",
                    "data": {
                        "safety": safety.get_status().model_dump(),
                        "logs": [entry.model_dump() for entry in safety.get_logs(limit=100)],
                    },
                }
                yield f"data: {json.dumps(init_payload)}\n\n"

                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event: dict[str, Any] = await asyncio.wait_for(queue.get(), timeout=15.0)
                        yield f"data: {json.dumps(event)}\n\n"
                    except asyncio.TimeoutError:
                        # Heartbeat comment to keep connection alive
                        yield ": keepalive\n\n"
            except asyncio.CancelledError:
                return
            finally:
                safety.unsubscribe(queue)
                sse_guard.release()

        return StreamingResponse(
            _event_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return app


app = create_app()
