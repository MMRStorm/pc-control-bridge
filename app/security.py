"""Defensive security controls for PC Control Bridge.

Provides:
- Strict localhost Host validation (anti-DNS-rebinding)
- Origin / Sec-Fetch-Site validation on mutating requests (anti-CSRF)
- Sliding-window rate limiting on login attempts (anti brute-force)
- Concurrency limits for MJPEG streams and SSE clients (anti local DoS)
- Log redaction filter preventing ?token=... leakage in Uvicorn access logs
"""

from __future__ import annotations

from collections import deque
import logging
import re
import threading
import time
from urllib.parse import urlparse

_LOCALHOST_HOST_RE = re.compile(r"^(127\.0\.0\.1|localhost)(:\d{1,5})?$", re.IGNORECASE)
_TOKEN_QUERY_RE = re.compile(r"([?&]token=)[^&\s\"']+", re.IGNORECASE)

ALLOWED_ORIGIN_HOSTS = frozenset({"127.0.0.1", "localhost"})
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

STRICT_UI_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'self'"
)

SWAGGER_DOCS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' data: https://fastapi.tiangolo.com; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'"
)


def is_valid_localhost_host(host_header: str | None) -> bool:
    """Reject non-localhost Host headers to prevent DNS rebinding attacks."""
    if not host_header:
        return False
    m = _LOCALHOST_HOST_RE.match(host_header.strip())
    if not m:
        return False
    port_part = m.group(2)
    if port_part:
        port_num = int(port_part[1:])
        if not (1 <= port_num <= 65535):
            return False
    return True


def is_valid_mutating_origin(origin: str | None, sec_fetch_site: str | None) -> bool:
    """Validate Origin and Sec-Fetch-Site headers on mutating HTTP requests (anti-CSRF)."""
    if sec_fetch_site and sec_fetch_site.strip().lower() == "cross-site":
        return False
    if origin is None or origin.strip() == "":
        return True
    try:
        parsed = urlparse(origin.strip())
    except ValueError:
        return False
    if parsed.scheme != "http":
        return False
    if (parsed.hostname or "").lower() not in ALLOWED_ORIGIN_HOSTS:
        return False
    return True


class LoginRateLimiter:
    """Thread-safe sliding-window rate limiter for failed session login attempts."""

    def __init__(self, max_failures: int = 8, window_seconds: float = 60.0) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._failures: deque[float] = deque()
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._failures and self._failures[0] <= cutoff:
            self._failures.popleft()

    def check_allowed(self) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            if len(self._failures) >= self.max_failures:
                retry_after = max(1, int(self.window_seconds - (now - self._failures[0])) + 1)
                return (False, retry_after)
            return (True, 0)

    def record_failure(self) -> None:
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            self._failures.append(now)

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()


class ConcurrencyGuard:
    """Bounded slot counter preventing local DoS via unbounded MJPEG streams or SSE clients."""

    def __init__(self, max_slots: int) -> None:
        self.max_slots = max_slots
        self._active = 0
        self._lock = threading.Lock()

    def acquire(self) -> bool:
        with self._lock:
            if self._active >= self.max_slots:
                return False
            self._active += 1
            return True

    def release(self) -> None:
        with self._lock:
            if self._active > 0:
                self._active -= 1

    @property
    def active(self) -> int:
        with self._lock:
            return self._active


def redact_token_text(text: str) -> str:
    """Replace any `?token=...` or `&token=...` query secret with a safe redacted placeholder."""
    return _TOKEN_QUERY_RE.sub(r"\1***", text)


class TokenRedactionFilter(logging.Filter):
    """Logging filter that strips query-string session tokens from Uvicorn access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_token_text(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_token_text(a) if isinstance(a, str) else a
                    for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: redact_token_text(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


def install_log_redaction() -> None:
    """Attach TokenRedactionFilter once to Uvicorn loggers."""
    for logger_name in ("uvicorn.access", "uvicorn.error"):
        lg = logging.getLogger(logger_name)
        if not any(isinstance(f, TokenRedactionFilter) for f in lg.filters):
            lg.addFilter(TokenRedactionFilter())
