"""Typed, versioned and atomic persistence for XenoX's normal settings store.

The public application still consumes dictionaries for compatibility.  The
``Settings`` model provides one documented set of existing fields and defaults,
while retaining the original mapping so unknown and future-compatible values
survive every migration and update.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping


# Existing profiles and OS startup registrations must remain readable.
LEGACY_ASSISTANT_NAMES = ("jarvis", "markliv")
LEGACY_WINDOWS_STARTUP = "JARVIS_AI"
LEGACY_MAC_STARTUP = "com.jarvis.assistant.plist"
LEGACY_LINUX_STARTUP = "jarvis.desktop"

CURRENT_SETTINGS_SCHEMA_VERSION = 1
SETTINGS_SCHEMA_VERSION_KEY = "settings_schema_version"
SECRET_SETTING_KEYS = frozenset({"gemini_api_key", "elevenlabs_api_key"})


def _canonical_assistant_name(value: Any) -> str:
    raw = str(value or "").strip()
    compact = "".join(ch for ch in raw.lower() if ch.isalnum())
    return "XenoX" if not raw or compact in LEGACY_ASSISTANT_NAMES else raw


@dataclass(frozen=True)
class TurnTuningSettings:
    enabled: bool = False
    silence_ms: int = 550
    prefix_ms: int = 150
    end_sensitivity: str = "high"
    start_sensitivity: str = "default"

    @classmethod
    def from_value(cls, value: Any) -> "TurnTuningSettings":
        data = value if isinstance(value, dict) else {}

        def bounded_int(key: str, default: int, low: int, high: int) -> int:
            try:
                return max(low, min(high, int(data.get(key, default))))
            except (TypeError, ValueError):
                return default

        return cls(
            enabled=bool(data.get("enabled", False)),
            silence_ms=bounded_int("silence_ms", 550, 200, 3000),
            prefix_ms=bounded_int("prefix_ms", 150, 0, 1000),
            end_sensitivity=str(data.get("end_sensitivity", "high")).lower(),
            start_sensitivity=str(data.get("start_sensitivity", "default")).lower(),
        )


@dataclass(frozen=True)
class Settings:
    """Typed view of every setting currently consumed by XenoX Desktop.

    ``source`` deliberately preserves the on-disk representation, including
    unknown keys and invalid-but-previously-tolerated values.  Typed attributes
    expose the current effective defaults without making a read rewrite those
    values or silently change existing semantics.
    """

    schema_version: int = CURRENT_SETTINGS_SCHEMA_VERSION
    assistant_name: str = "XenoX"
    user_name: str = ""
    os_system: str = ""
    ui_color: str = ""
    voice_name: str = "Charon"
    wake_word_enabled: bool = False
    push_to_talk_enabled: bool = False
    thinking_enabled: bool = False
    proactive_audio: bool = True
    proactive_checkins: bool = False
    media_resolution: str = "medium"
    input_device: str = ""
    output_device: str = ""
    turn_tuning: TurnTuningSettings = field(default_factory=TurnTuningSettings)
    plugins_enabled: dict[str, Any] = field(default_factory=dict)
    plugin_config: dict[str, Any] = field(default_factory=dict)
    llm_provider: str = "ollama"
    llm_url: str = "http://localhost:11434"
    llm_model: str = "llama3.2"
    source: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any] | None) -> "Settings":
        data = dict(value or {})

        def text(key: str, default: str) -> str:
            candidate = data.get(key, default)
            return candidate if isinstance(candidate, str) else default

        def mapping(key: str) -> dict[str, Any]:
            candidate = data.get(key)
            return dict(candidate) if isinstance(candidate, dict) else {}

        raw_version = data.get(SETTINGS_SCHEMA_VERSION_KEY, 0)
        try:
            schema_version = int(raw_version)
        except (TypeError, ValueError):
            schema_version = 0

        assistant_name = _canonical_assistant_name(data.get("assistant_name"))
        compatible_source = {
            key: value for key, value in data.items() if key not in SECRET_SETTING_KEYS
        }
        compatible_source["assistant_name"] = assistant_name

        voice = text("voice_name", "Charon")
        media_resolution = text("media_resolution", "medium").strip().lower()

        return cls(
            schema_version=schema_version,
            proactive_checkins=data.get("proactive_checkins") is True,
            assistant_name=assistant_name,
            user_name=text("user_name", ""),
            os_system=text("os_system", ""),
            ui_color=text("ui_color", ""),
            voice_name=voice if voice in {"Charon", "Puck", "Kore", "Fenrir", "Aoede"} else "Charon",
            wake_word_enabled=bool(data.get("wake_word_enabled", False)),
            push_to_talk_enabled=bool(data.get("push_to_talk_enabled", False)),
            thinking_enabled=bool(data.get("thinking_enabled", False)),
            proactive_audio=bool(data.get("proactive_audio", True)),
            media_resolution=(
                media_resolution
                if media_resolution in {"default", "low", "medium", "high"}
                else "medium"
            ),
            input_device=text("input_device", ""),
            output_device=text("output_device", ""),
            turn_tuning=TurnTuningSettings.from_value(data.get("turn_tuning")),
            plugins_enabled=mapping("plugins_enabled"),
            plugin_config=mapping("plugin_config"),
            llm_provider=text("llm_provider", "ollama"),
            llm_url=text("llm_url", "http://localhost:11434"),
            llm_model=text("llm_model", "llama3.2"),
            source=compatible_source,
        )

    def to_compatible_dict(self) -> dict[str, Any]:
        """Return the historical sparse dictionary view used by callers."""
        return dict(self.source)


class SettingsRepository:
    """The single reader/writer for ``config/xenox.json``."""

    def __init__(
        self,
        path: Path,
        legacy_path: Path,
        *,
        lock: threading.RLock | None = None,
        reporter: Callable[[str], None] = print,
    ) -> None:
        self.path = Path(path)
        self.legacy_path = Path(legacy_path)
        self._lock = lock or threading.RLock()
        self._report = reporter

    def load(self) -> Settings:
        """Load settings, upgrading an unversioned file without dropping data."""
        with self._lock:
            if not self.path.exists():
                return Settings()
            data = self._read_mapping(self.path)
            version = self._version(data)
            if version <= 0:
                data[SETTINGS_SCHEMA_VERSION_KEY] = CURRENT_SETTINGS_SCHEMA_VERSION
                self._atomic_write(data)
            # A future schema is preserved and exposed; this release must never
            # downgrade or destructively rewrite a file it does not understand.
            return Settings.from_mapping(data)

    def load_compatible_dict(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        return self.load().to_compatible_dict()

    def update(self, fields: Mapping[str, Any]) -> Settings:
        """Atomically merge fields with the latest disk state under one lock."""
        forbidden = SECRET_SETTING_KEYS.intersection(fields)
        if forbidden:
            raise ValueError("provider credentials do not belong in normal settings")
        return self.mutate(lambda data: data.update(dict(fields)))

    def embedded_secrets(self) -> dict[str, str]:
        """Read legacy provider keys solely for the one-way secret migration."""
        with self._lock:
            if not self.path.exists():
                return {}
            data = self._read_mapping(self.path)
            return {
                key: value
                for key in SECRET_SETTING_KEYS
                if isinstance((value := data.get(key)), str) and value
            }

    def remove_embedded_secrets(self, names: set[str]) -> None:
        """Remove migrated keys while preserving every other settings field."""
        targets = SECRET_SETTING_KEYS.intersection(names)
        if not targets or not self.path.exists():
            return

        def remove(data: dict[str, Any]) -> None:
            for key in targets:
                data.pop(key, None)

        self.mutate(remove)

    def mutate(self, operation: Callable[[dict[str, Any]], None]) -> Settings:
        """Atomically apply a read-modify-write operation to the latest state."""
        with self._lock:
            try:
                data = self._read_mapping(self.path) if self.path.exists() else {}
            except (OSError, ValueError, json.JSONDecodeError):
                # Historical setters recovered a corrupt file by starting over.
                data = {}
            operation(data)
            if self._version(data) <= 0:
                data[SETTINGS_SCHEMA_VERSION_KEY] = CURRENT_SETTINGS_SCHEMA_VERSION
            self._atomic_write(data)
            return Settings.from_mapping(data)

    def migrate_legacy(self) -> bool:
        """Copy the retained legacy file only when no canonical file exists."""
        with self._lock:
            if self.path.exists():
                self._read_mapping(self.path)
                return True
            if not self.legacy_path.exists():
                return False
            data = self._read_mapping(self.legacy_path)
            data["assistant_name"] = _canonical_assistant_name(
                data.get("assistant_name")
            )
            data[SETTINGS_SCHEMA_VERSION_KEY] = CURRENT_SETTINGS_SCHEMA_VERSION
            self._atomic_write(data)
            return True

    @staticmethod
    def _version(data: Mapping[str, Any]) -> int:
        try:
            return int(data.get(SETTINGS_SCHEMA_VERSION_KEY, 0))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _read_mapping(path: Path) -> dict[str, Any]:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("root value must be an object")
        return data

    def _atomic_write(self, data: Mapping[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                dir=self.path.parent,
                delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                json.dump(dict(data), handle, indent=4)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
            temp_path = None
            if os.name != "nt":
                directory_fd = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink()
                except FileNotFoundError:
                    pass
