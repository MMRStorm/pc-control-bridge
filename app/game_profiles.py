"""Persistent Game Profiles store with built-in presets (Minecraft AZERTY, etc.) and auto-detection."""

from __future__ import annotations

import json
import os
from pathlib import Path
import threading

from app.models import GameProfile, WindowInfo

BUILTIN_GAME_PROFILES: tuple[dict[str, object], ...] = (
    {
        "name": "minecraft-java-azerty",
        "process_names": ["javaw.exe", "java.exe"],
        "title_keywords": ["minecraft"],
        "recommended_resolution": "800x600",
        "use_scancode": False,
        "keybinds": {
            "forward": "z",
            "back": "s",
            "left": "q",
            "right": "d",
            "jump": "space",
            "sprint": "ctrl",
            "sneak": "shift",
            "inventory": "e",
            "pause": "esc",
            "hotbar_switch": "scroll_wheel",
            "break_wood_hold_ms": "3600",
        },
        "ui_coords": {
            "title_singleplayer": [400, 270],
            "select_create_world": [560, 470],
            "create_world_confirm": [240, 520],
            "inv_craft_tl": [436, 179],
            "inv_craft_tr": [472, 179],
            "inv_craft_bl": [436, 217],
            "inv_craft_br": [472, 217],
            "inv_craft_out": [547, 196],
            "inv_hotbar_1": [256, 418],
            "inv_hotbar_2": [291, 418],
        },
        "notes": (
            "Use mouse_look(dx, dy) for 3D camera (~dx=180 for 45 deg, ~dx=360 for 90 deg). "
            "Use hold_keys=['z'] with mouse_look to walk while steering, and scroll wheel for hotbar slots on AZERTY. "
            "Use watch_and_trigger(condition='change') on bobber region for 30ms fishing reflexes."
        ),
        "builtin": True,
    },
    {
        "name": "fps-tps-azerty",
        "process_names": [],
        "title_keywords": ["sea of thieves", "valorant", "counter-strike", "apex", "overwatch", "fortnite"],
        "recommended_resolution": "1280x720",
        "use_scancode": True,
        "keybinds": {
            "forward": "z",
            "back": "s",
            "left": "q",
            "right": "d",
            "jump": "space",
            "sprint": "shift",
            "interact": "f",
            "reload": "r",
        },
        "ui_coords": {},
        "notes": (
            "Enable use_scancode=True for DirectInput/Unreal/Unity titles and use mouse_look(dx, dy, hold_keys=['z']) "
            "for smooth 3D movement + aiming."
        ),
        "builtin": True,
    },
    {
        "name": "steam-client",
        "process_names": ["steam.exe", "steamwebhelper.exe"],
        "title_keywords": ["steam"],
        "recommended_resolution": "1366x768",
        "use_scancode": False,
        "keybinds": {"back": "alt+left", "search_focus": "click_search"},
        "ui_coords": {},
        "notes": (
            "Prefer find_text_on_screen (offline OCR) over UIA on Steam's Chromium views, and launch games directly "
            "with launch_app_on_monitor('steam://rungameid/<appid>')."
        ),
        "builtin": True,
    },
)


def _default_profiles_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "PCControlBridge" / "game_profiles.json"


class GameProfileStore:
    """Thread-safe persistent game profiles library with built-in defaults & window auto-detection."""

    def __init__(self, path: Path | str | None = None) -> None:
        self._path = Path(path) if path is not None else _default_profiles_path()
        self._lock = threading.RLock()
        self._custom: dict[str, GameProfile] = {}
        self._load()

    def _builtins(self) -> dict[str, GameProfile]:
        return {str(item["name"]): GameProfile.model_validate(item) for item in BUILTIN_GAME_PROFILES}

    def _load(self) -> None:
        with self._lock:
            if not self._path.exists():
                return
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    for item in raw:
                        prof = GameProfile.model_validate(item)
                        prof.builtin = False
                        self._custom[prof.name.lower()] = prof
            except Exception:
                self._custom = {}

    def _persist(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = [p.model_dump() for p in self._custom.values()]
        self._path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    def list_profiles(self) -> list[GameProfile]:
        with self._lock:
            merged = {k.lower(): v for k, v in self._builtins().items()}
            merged.update(self._custom)
            return sorted(merged.values(), key=lambda p: p.name.lower())

    def get_profile(self, name: str) -> GameProfile:
        key = name.strip().lower()
        with self._lock:
            if key in self._custom:
                return self._custom[key].model_copy()
            for b in self._builtins().values():
                if b.name.lower() == key:
                    return b.model_copy()
        raise KeyError(f"Game profile '{name}' not found.")

    def save_profile(self, profile: GameProfile) -> GameProfile:
        clean_name = profile.name.strip()
        if not clean_name:
            raise ValueError("Profile name cannot be empty.")
        saved = profile.model_copy(update={"name": clean_name, "builtin": False})
        with self._lock:
            self._custom[clean_name.lower()] = saved
            self._persist()
        return saved.model_copy()

    def delete_profile(self, name: str) -> bool:
        key = name.strip().lower()
        with self._lock:
            if key not in self._custom:
                return False
            del self._custom[key]
            self._persist()
            return True

    def detect_profile(
        self,
        windows: list[WindowInfo],
        *,
        monitor_id: int | None = None,
        process_name: str | None = None,
    ) -> GameProfile | None:
        """Auto-detect a matching game profile from running windows (preferring target monitor)."""
        profiles = self.list_profiles()
        if process_name:
            proc_low = process_name.strip().lower()
            for p in profiles:
                if any(pn.lower() == proc_low for pn in p.process_names):
                    return p

        candidates = list(windows)
        if monitor_id is not None:
            on_mon = [w for w in candidates if w.monitor_id == monitor_id and not w.is_minimized]
            if on_mon:
                candidates = on_mon

        # Prefer title keyword matches first (distinguishes Minecraft from generic javaw.exe)
        for win in candidates:
            title_low = win.title.lower()
            for p in profiles:
                if any(kw.lower() in title_low for kw in p.title_keywords):
                    return p

        for win in candidates:
            proc_low = win.process_name.lower()
            if not proc_low:
                continue
            for p in profiles:
                if any(pn.lower() == proc_low for pn in p.process_names):
                    return p
        return None
