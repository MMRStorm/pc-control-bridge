"""Runtime configuration and strict localhost security settings."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field

ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Immutable runtime configuration generated fresh on each startup."""

    host: str = "127.0.0.1"
    port: int = 8765
    session_token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    start_paused: bool = True
    failsafe_enabled: bool = True
    corner_failsafe_enabled: bool = True
    default_fps: int = 12
    default_quality: int = 75
    max_log_entries: int = 200
    cookie_name: str = "pcb_session"

    def __post_init__(self) -> None:
        if self.host not in ALLOWED_LOOPBACK_HOSTS:
            raise ValueError(
                f"Security policy violation: host must be strictly localhost "
                f"({', '.join(sorted(ALLOWED_LOOPBACK_HOSTS))}), got {self.host!r}. "
                f"Binding to 0.0.0.0 or LAN interfaces is forbidden."
            )
        if not (1024 <= self.port <= 65535):
            raise ValueError(f"Port must be between 1024 and 65535, got {self.port}")

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def launch_url(self) -> str:
        return f"{self.base_url}/?token={self.session_token}"


def load_settings() -> Settings:
    """Build settings from environment variables with strict localhost enforcement."""
    host = os.environ.get("PCB_HOST", "127.0.0.1").strip()
    port_raw = os.environ.get("PCB_PORT", "8765").strip()
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise ValueError(f"Invalid PCB_PORT value: {port_raw!r}") from exc

    return Settings(
        host=host,
        port=port,
        session_token=secrets.token_urlsafe(32),
        start_paused=_parse_bool(os.environ.get("PCB_START_PAUSED"), default=True),
        failsafe_enabled=_parse_bool(os.environ.get("PCB_FAILSAFE_ENABLED"), default=True),
        corner_failsafe_enabled=_parse_bool(
            os.environ.get("PCB_CORNER_FAILSAFE_ENABLED"), default=True
        ),
    )
