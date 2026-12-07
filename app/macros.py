"""Macro recorder and persistent preset library for zero-token action replay."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading

from app.models import BatchStep, MacroDefinition, MacroSaveRequest, RecorderStatus


def _default_macros_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "PCControlBridge" / "macros.json"


class MacroStore:
    """Thread-safe macro library + live action recorder."""

    def __init__(self, path: Path | str | None = None) -> None:
        self._path = Path(path) if path is not None else _default_macros_path()
        self._lock = threading.RLock()
        self._macros: dict[str, MacroDefinition] = {}
        self._recording: bool = False
        self._recorded_steps: list[BatchStep] = []
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not self._path.exists():
                return
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    for item in raw:
                        macro = MacroDefinition.model_validate(item)
                        self._macros[macro.name] = macro
            except Exception:
                # Never crash server startup on corrupted user macro file
                self._macros = {}

    def _persist(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = [m.model_dump() for m in self._macros.values()]
        self._path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    def list_macros(self) -> list[MacroDefinition]:
        with self._lock:
            return sorted(self._macros.values(), key=lambda m: m.name.lower())

    def get_macro(self, name: str) -> MacroDefinition:
        with self._lock:
            key = name.strip()
            if key not in self._macros:
                raise KeyError(f"Macro '{key}' not found.")
            return self._macros[key]

    def save_macro(self, req: MacroSaveRequest) -> MacroDefinition:
        with self._lock:
            name = req.name.strip()
            if not name:
                raise ValueError("Macro name cannot be empty.")
            macro = MacroDefinition(
                name=name,
                description=req.description.strip(),
                default_monitor_id=req.default_monitor_id,
                steps=list(req.steps[:20]),
                created_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            )
            self._macros[name] = macro
            self._persist()
            return macro

    def delete_macro(self, name: str) -> bool:
        with self._lock:
            key = name.strip()
            if key not in self._macros:
                return False
            del self._macros[key]
            self._persist()
            return True

    def start_recording(self, *, clear: bool = True) -> RecorderStatus:
        with self._lock:
            if clear:
                self._recorded_steps = []
            self._recording = True
            return self.get_recorder_status()

    def stop_recording(self) -> RecorderStatus:
        with self._lock:
            self._recording = False
            return self.get_recorder_status()

    def clear_recording(self) -> RecorderStatus:
        with self._lock:
            self._recorded_steps = []
            return self.get_recorder_status()

    def record_step(self, step: BatchStep) -> None:
        """Append an executed action step if recording is currently active."""
        with self._lock:
            if not self._recording:
                return
            if len(self._recorded_steps) < 20:
                self._recorded_steps.append(step)

    def get_recorder_status(self) -> RecorderStatus:
        with self._lock:
            return RecorderStatus(
                recording=self._recording,
                recorded_steps=list(self._recorded_steps),
            )
