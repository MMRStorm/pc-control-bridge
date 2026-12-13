"""Tests for customizable Agent Rules store, AGENTS.md sync, REST API, and human-only MCP panel actions."""

from __future__ import annotations

import asyncio
from importlib import import_module
from pathlib import Path
import sys

from fastapi.testclient import TestClient

from app.config import Settings
from app.macros import MacroStore
from app.main import create_app
from app.models import MonitorInfo
from app.overlay import VisualOverlay
from app.rules_store import DEFAULT_AGENT_RULES, RulesStore
from app.safety import SafetyController


class _MinimalCapture:
    def list_monitors(self) -> list[MonitorInfo]:
        return [MonitorInfo(id=1, name="Monitor 1", is_primary=True, left=0, top=0, width=1920, height=1080)]

    def get_monitor(self, monitor_id: int) -> MonitorInfo:
        return self.list_monitors()[0]


def test_rules_store_seeds_11_defaults_toggles_edits_and_syncs_agents_md(tmp_path: Path) -> None:
    rules_json = tmp_path / "rules.json"
    agents_md = tmp_path / "AGENTS.md"
    store = RulesStore(path=rules_json, agents_md_path=agents_md)

    rules = store.list_rules()
    assert len(rules) == len(DEFAULT_AGENT_RULES) == 11
    assert all(r.enabled for r in rules)
    assert agents_md.exists()
    md_initial = agents_md.read_text(encoding="utf-8")
    assert "Core Safety Invariants" in md_initial
    assert "Dedicated browser window with tabs" in md_initial
    assert "AZERTY (FR) layout aware" in md_initial

    # Toggle one off and verify AGENTS.md removes it while keeping Core Safety Invariants
    updated, synced = store.update_rule("azerty_layout_aware", enabled=False)
    assert synced is True
    assert updated.enabled is False
    md_after = agents_md.read_text(encoding="utf-8")
    assert "Core Safety Invariants" in md_after
    assert "AZERTY (FR) layout aware" not in md_after

    # Edit a rule's title and text
    edited, _ = store.update_rule("dedicated_browser", title="Dedicated PC-Bridge Browser", text="Always use a separate window.")
    assert edited.title == "Dedicated PC-Bridge Browser"
    assert "Dedicated PC-Bridge Browser" in agents_md.read_text(encoding="utf-8")

    # Add a custom rule and verify persistence across reloads
    added, _ = store.add_rule("No Discord DMs", "Never send direct messages on Discord.")
    assert added.builtin is False
    reloaded = RulesStore(path=rules_json, agents_md_path=agents_md)
    assert any(r.id == added.id and r.title == "No Discord DMs" for r in reloaded.list_rules())

    # Delete custom rule & reset defaults
    deleted, _ = reloaded.delete_rule(added.id)
    assert deleted is True
    restored, _ = reloaded.reset_defaults()
    assert len(restored) == 11
    assert all(r.enabled for r in restored)


def test_rules_rest_api_crud_and_reset(tmp_path: Path) -> None:
    store = RulesStore(path=tmp_path / "api_rules.json", agents_md_path=tmp_path / "AGENTS.md")
    app = create_app(
        settings=Settings(session_token="rules-token", start_paused=True),
        capture_service=_MinimalCapture(),
        safety_controller=SafetyController(start_paused=True, enable_background_watchers=False),
        macro_store=MacroStore(path=tmp_path / "macros.json"),
        rules_store=store,
        overlay_controller=VisualOverlay(allow_win32_window=False),
        enable_background_watchers=False,
    )
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    headers = {"X-Session-Token": "rules-token"}

    r_get = client.get("/api/rules", headers=headers)
    assert r_get.status_code == 200
    assert len(r_get.json()["rules"]) == 11

    r_put = client.put("/api/rules/confirm_irreversible", json={"enabled": False}, headers=headers)
    assert r_put.status_code == 200
    assert r_put.json()["agents_md_synced"] is True
    rule_map = {r["id"]: r for r in r_put.json()["rules"]}
    assert rule_map["confirm_irreversible"]["enabled"] is False

    r_add = client.post("/api/rules", json={"title": "Keep volume low", "text": "Do not raise PC volume."}, headers=headers)
    assert r_add.status_code == 200
    assert len(r_add.json()["rules"]) == 12
    custom_id = r_add.json()["rules"][-1]["id"]

    r_del = client.delete(f"/api/rules/{custom_id}", headers=headers)
    assert r_del.status_code == 200
    assert len(r_del.json()["rules"]) == 11

    r_reset = client.post("/api/rules/reset", headers=headers)
    assert r_reset.status_code == 200
    assert all(r["enabled"] for r in r_reset.json()["rules"])


def test_mcp_app_panel_action_rules_and_safety_status_live_visibility(tmp_path: Path) -> None:
    plugin_dir = Path(__file__).resolve().parent.parent / "antigravity-plugin"
    if str(plugin_dir) not in sys.path:
        sys.path.insert(0, str(plugin_dir))
    mcp_mod = import_module("server.mcp_server")

    # Still <= 32 tools and rules management stays strictly inside visibility: ["app"]
    tools = {t.name: t.model_dump(by_alias=True) for t in mcp_mod._build_tool_definitions()}
    assert len(tools) <= 32
    assert "rules" in tools["app_panel_action"]["inputSchema"]["properties"]["action"]["enum"]
    assert tools["app_panel_action"]["_meta"]["ui"]["visibility"] == ["app"]

    store = RulesStore(path=tmp_path / "mcp_rules.json", agents_md_path=tmp_path / "AGENTS.md")
    ctrl = mcp_mod.PCControlBridgeMCP(
        capture_service=_MinimalCapture(),
        safety_controller=SafetyController(start_paused=True, enable_background_watchers=False),
        macro_store=MacroStore(path=tmp_path / "macros.json"),
        rules_store=store,
        overlay_controller=VisualOverlay(allow_win32_window=False),
        enable_background_watchers=False,
    )

    async def _run() -> None:
        r_status = await ctrl.handle_tool("safety_status", {})
        assert len(r_status.structuredContent["active_rules"]) == 11

        r_off = await ctrl.handle_tool(
            "app_panel_action",
            {"action": "rules", "rules_op": "toggle", "rule_id": "preserve_user_apps", "enabled": False},
        )
        assert not r_off.isError
        assert len(r_off.structuredContent["active_rules"]) == 10

        r_add = await ctrl.handle_tool(
            "app_panel_action",
            {"action": "rules", "rules_op": "add", "title": "Stay on Chrome", "text": "Use Chrome only."},
        )
        assert not r_add.isError
        assert len(r_add.structuredContent["rules"]) == 12
        assert any(r["title"] == "Stay on Chrome" for r in r_add.structuredContent["active_rules"])

        r_reset = await ctrl.handle_tool("app_panel_action", {"action": "rules", "rules_op": "reset"})
        assert not r_reset.isError
        assert len(r_reset.structuredContent["active_rules"]) == 11

    asyncio.run(_run())
