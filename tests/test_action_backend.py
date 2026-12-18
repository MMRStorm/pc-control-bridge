"""Tests for the action_backend selector (auto / pc_control_bridge / deskdive)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.macros import MacroStore
from app.main import create_app
from app.overlay import VisualOverlay
from app.rules_store import RulesStore
from app.safety import SafetyController


def test_safety_controller_action_backend_default_and_updates() -> None:
    sc = SafetyController(start_paused=True, enable_background_watchers=False)
    assert sc.get_status().action_backend == "auto"

    for backend in ("pc_control_bridge", "deskdive", "auto"):
        st = sc.update_config(action_backend=backend)
        assert st.action_backend == backend
        assert sc.get_status().action_backend == backend

    with pytest.raises(ValueError, match="Invalid action_backend"):
        sc.update_config(action_backend="unknown_backend")


def test_api_safety_config_action_backend_validation(tmp_path: Path) -> None:
    app = create_app(
        settings=Settings(session_token="test-token-backend", start_paused=True),
        safety_controller=SafetyController(start_paused=True, enable_background_watchers=False),
        macro_store=MacroStore(path=tmp_path / "m.json"),
        rules_store=RulesStore(path=tmp_path / "r.json"),
        overlay_controller=VisualOverlay(allow_win32_window=False),
        enable_background_watchers=False,
    )
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"X-Session-Token": "test-token-backend"}

    r_get = client.get("/api/status", headers=headers)
    assert r_get.status_code == 200
    assert r_get.json()["safety"]["action_backend"] == "auto"

    r_ok = client.post("/api/safety/config", json={"action_backend": "deskdive"}, headers=headers)
    assert r_ok.status_code == 200
    assert r_ok.json()["action_backend"] == "deskdive"

    r_bad = client.post("/api/safety/config", json={"action_backend": "invalid"}, headers=headers)
    assert r_bad.status_code == 422


def test_mcp_app_panel_action_updates_action_backend(tmp_path: Path, monkeypatch) -> None:
    root = Path(__file__).resolve().parents[1]
    plugin_root = root / "antigravity-plugin"
    if str(plugin_root) not in sys.path:
        sys.path.insert(0, str(plugin_root))
    import server.mcp_server as mcp_mod

    ctrl = mcp_mod.PCControlBridgeMCP(
        safety_controller=SafetyController(start_paused=True, enable_background_watchers=False),
        macro_store=MacroStore(path=tmp_path / "m.json"),
        rules_store=RulesStore(path=tmp_path / "r.json", agents_md_path=tmp_path / "AGENTS.md"),
        overlay_controller=VisualOverlay(allow_win32_window=False),
        enable_background_watchers=False,
    )
    monkeypatch.setattr(mcp_mod, "get_foreground_window_info", lambda mons: None)
    monkeypatch.setattr(mcp_mod, "get_visible_windows_on_monitor", lambda mons, mid: [])

    async def _run() -> None:
        res = await ctrl.handle_tool(
            "app_panel_action",
            {"action": "update_safety_config", "action_backend": "pc_control_bridge"},
        )
        assert not res.isError
        assert res.structuredContent["safety"]["action_backend"] == "pc_control_bridge"

        res_dd = await ctrl.handle_tool(
            "app_panel_action",
            {"action": "update_safety_config", "action_backend": "deskdive"},
        )
        assert not res_dd.isError
        assert res_dd.structuredContent["safety"]["action_backend"] == "deskdive"

    asyncio.run(_run())
