"""Persistent customizable Agent Rules manager with live AGENTS.md synchronization.

Stores user-toggleable / editable behavioral rules for PC Control Bridge in
`%LOCALAPPDATA%/PCControlBridge/rules.json` and mirrors enabled rules into the
installed Antigravity plugin's `rules/AGENTS.md` while keeping core Kill Switch
safety invariants intact.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import threading
import uuid

from app.models import AgentRule

CORE_SAFETY_RULES_MD = """# PC Control Bridge Safety Rules

When using the `pc_control_bridge` MCP tools to inspect or control the user's Windows PC:

## Core Safety Invariants (Always Active)
1. **Always open the interactive side pane first** (`open_pc_control_panel`) so the user can see live status, the action log, and the prominent Kill Switch button (`STOP / PAUSE CONTROL`).
2. **Never attempt to bypass Safe Mode (`PAUSED`)**: Only the human user can arm control by clicking **Resume** inside the PC Control Bridge panel (`app_resume_control` is intentionally hidden from the model). If `safety_status` reports `paused: true`, ask the user to click **Resume Control** in the side pane before sending mouse or keyboard actions.
3. **Verify before acting**: Always check coordinates visually (`take_screenshot(monitor_id=..., grid=True)`) or via `inspect_ui_tree` / `find_text_on_screen` before clicking, and re-verify after significant actions.
4. **Re-engage safety when finished**: Always call `safety_pause(reason="Task completed")` immediately after completing the requested desktop actions.
"""

DEFAULT_AGENT_RULES: tuple[dict[str, object], ...] = (
    {
        "id": "dedicated_browser",
        "title": "Dedicated browser window with tabs",
        "text": "When using a web browser on the PC, always open a new dedicated browser window on the target/virtual monitor (never disturb the user's personal browser windows) and work inside it using tabs (Ctrl+T).",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "existing_accounts",
        "title": "Use existing browser accounts; ask otherwise",
        "text": "When a website requires signing in, use an already-existing account or active session in the browser when appropriate; otherwise (missing account, password/2FA, CAPTCHA, or sign-up), stop and ask the user.",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "confirm_irreversible",
        "title": "Confirm before irreversible, public, or paid actions",
        "text": "Always ask explicit confirmation before purchases/payments, sending emails/messages/public posts, permanent file/account deletions, or uninstalling applications.",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "no_unknown_downloads",
        "title": "No unknown executables or scripts",
        "text": "Never download or execute unknown .exe, .msi, .bat, or script files from the web without explicit user approval (except trusted launchers explicitly requested such as Steam or Epic).",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "no_system_security_changes",
        "title": "Do not change Windows security/system settings",
        "text": "Never modify Windows Defender, firewall, registry, user accounts, or network settings unless explicitly requested by the user.",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "strict_virtual_monitor",
        "title": "Strictly use Virtual Display when active",
        "text": "Whenever a Virtual Display (is_virtual: true) is active, keep all clicks and launched/moved windows exclusively on it and never click on physical monitors unless explicitly asked.",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "preserve_user_apps",
        "title": "Never close user's existing apps or tabs",
        "text": "Only close windows or browser tabs opened by the agent during the task; never close pre-existing user apps or tabs unless explicitly asked.",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "token_saver_first",
        "title": "Token-saver mode by default",
        "text": "Prefer inspect_ui_tree, find_text_on_screen (offline OCR), batch_actions, zoomed region crops, and wait_for_screen_change before taking full-screen screenshots.",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "no_secret_leak",
        "title": "Never leak sensitive data in chat",
        "text": "If passwords, 2FA codes, API keys, bank details, or private secrets appear on screen, never repeat or copy them into chat responses.",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "azerty_layout_aware",
        "title": "AZERTY (FR) layout aware",
        "text": "Account for French AZERTY keybinds in games/apps (e.g. Z/Q/S/D movement, scroll wheel for hotbars) and use keyboard_type for Unicode/accented text.",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "stop_on_repeated_failure",
        "title": "Stop and pause after repeated failures",
        "text": "If an action fails twice in a row (unresponsive window, CAPTCHA, unexpected pop-up), stop immediately, call safety_pause, and notify the user instead of looping.",
        "enabled": True,
        "builtin": True,
    },
)


def _default_rules_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "PCControlBridge" / "rules.json"


def render_agents_markdown(rules: list[AgentRule]) -> str:
    """Render the full AGENTS.md combining immutable Core Safety Invariants + active user rules."""
    active = [r for r in rules if r.enabled]
    lines = [CORE_SAFETY_RULES_MD.rstrip(), "", "## Customizable Agent Rules"]
    if not active:
        lines.append("_No additional custom rules currently enabled._")
    else:
        for idx, rule in enumerate(active, start=1):
            clean_title = rule.title.replace("\n", " ").strip()
            clean_text = rule.text.replace("\n", " ").strip()
            lines.append(f"{idx}. **{clean_title}**: {clean_text}")
    return "\n".join(lines) + "\n"


def _slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:36]
    return slug or f"rule_{uuid.uuid4().hex[:8]}"


class RulesStore:
    """Thread-safe persistent store for user-editable Agent Rules with AGENTS.md sync."""

    def __init__(
        self,
        path: Path | str | None = None,
        agents_md_path: Path | str | None = None,
    ) -> None:
        self._path = Path(path) if path is not None else _default_rules_path()
        self._agents_md_path = Path(agents_md_path) if agents_md_path is not None else None
        self._lock = threading.RLock()
        self._rules: list[AgentRule] = []
        self._load_or_seed()

    def _default_rules_list(self) -> list[AgentRule]:
        return [AgentRule.model_validate(item) for item in DEFAULT_AGENT_RULES]

    def _load_or_seed(self) -> None:
        with self._lock:
            if self._path.exists():
                try:
                    raw = json.loads(self._path.read_text(encoding="utf-8"))
                    if isinstance(raw, list) and raw:
                        self._rules = [AgentRule.model_validate(item) for item in raw]
                        return
                except Exception:
                    pass
            self._rules = self._default_rules_list()
            self._persist()

    def _persist(self) -> bool:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = [r.model_dump() for r in self._rules]
        self._path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return self._sync_agents_md()

    def _sync_agents_md(self) -> bool:
        if self._agents_md_path is None:
            return False
        try:
            self._agents_md_path.parent.mkdir(parents=True, exist_ok=True)
            self._agents_md_path.write_text(render_agents_markdown(self._rules), encoding="utf-8")
            return True
        except OSError:
            return False

    def list_rules(self) -> list[AgentRule]:
        with self._lock:
            return [r.model_copy() for r in self._rules]

    def active_rules(self) -> list[AgentRule]:
        with self._lock:
            return [r.model_copy() for r in self._rules if r.enabled]

    def update_rule(
        self,
        rule_id: str,
        *,
        title: str | None = None,
        text: str | None = None,
        enabled: bool | None = None,
    ) -> tuple[AgentRule, bool]:
        with self._lock:
            for idx, rule in enumerate(self._rules):
                if rule.id == rule_id:
                    updated = AgentRule(
                        id=rule.id,
                        title=(title.strip()[:100] if title is not None else rule.title),
                        text=(text.strip()[:400] if text is not None else rule.text),
                        enabled=(bool(enabled) if enabled is not None else rule.enabled),
                        builtin=rule.builtin,
                    )
                    if not updated.title or not updated.text:
                        raise ValueError("Rule title and text cannot be empty.")
                    self._rules[idx] = updated
                    synced = self._persist()
                    return updated.model_copy(), synced
        raise KeyError(f"Rule '{rule_id}' not found.")

    def add_rule(self, title: str, text: str, *, enabled: bool = True) -> tuple[AgentRule, bool]:
        clean_title = title.strip()[:100]
        clean_text = text.strip()[:400]
        if not clean_title or not clean_text:
            raise ValueError("Rule title and text cannot be empty.")
        with self._lock:
            if len(self._rules) >= 40:
                raise ValueError("Maximum of 40 agent rules reached.")
            base_id = _slugify(clean_title)
            existing_ids = {r.id for r in self._rules}
            new_id = base_id
            suffix = 2
            while new_id in existing_ids:
                new_id = f"{base_id}_{suffix}"
                suffix += 1
            rule = AgentRule(
                id=new_id,
                title=clean_title,
                text=clean_text,
                enabled=bool(enabled),
                builtin=False,
            )
            self._rules.append(rule)
            synced = self._persist()
            return rule.model_copy(), synced

    def delete_rule(self, rule_id: str) -> tuple[bool, bool]:
        with self._lock:
            before = len(self._rules)
            self._rules = [r for r in self._rules if r.id != rule_id]
            if len(self._rules) == before:
                return False, False
            synced = self._persist()
            return True, synced

    def reset_defaults(self) -> tuple[list[AgentRule], bool]:
        with self._lock:
            self._rules = self._default_rules_list()
            synced = self._persist()
            return self.list_rules(), synced
