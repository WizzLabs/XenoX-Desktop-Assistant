"""Versioned, atomic persistence boundary for XenoX long-term memory."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Mapping


CURRENT_MEMORY_SCHEMA_VERSION = 1
MEMORY_SCHEMA_VERSION_KEY = "memory_schema_version"
_CORE_CATEGORIES = (
    "identity",
    "preferences",
    "projects",
    "relationships",
    "wishes",
    "notes",
)


class MemoryDataError(ValueError):
    """Persistent memory cannot be decoded without risking data loss."""


def empty_memory() -> dict[str, Any]:
    return {name: {} for name in _CORE_CATEGORIES}


class MemoryRepository:
    def __init__(self, path: Path, *, lock: threading.RLock | None = None) -> None:
        self.path = Path(path)
        self._lock = lock or threading.RLock()

    def load(self) -> dict[str, Any]:
        """Return the historical memory dictionary without schema metadata."""
        with self._lock:
            if not self.path.exists():
                return empty_memory()
            raw = self._read_mapping()
            version = self._version(raw)
            if version <= 0:
                upgraded = dict(raw)
                upgraded[MEMORY_SCHEMA_VERSION_KEY] = CURRENT_MEMORY_SCHEMA_VERSION
                self._atomic_write(upgraded)
            # Future versions are readable but never rewritten just for loading.
            return self._compatible_view(raw)

    def save(self, memory: Mapping[str, Any]) -> None:
        if not isinstance(memory, Mapping):
            raise TypeError("memory root must be an object")
        with self._lock:
            version = CURRENT_MEMORY_SCHEMA_VERSION
            if self.path.exists():
                existing = self._read_mapping()
                existing_version = self._version(existing)
                if existing_version > CURRENT_MEMORY_SCHEMA_VERSION:
                    version = existing_version
            payload = dict(memory)
            payload.pop(MEMORY_SCHEMA_VERSION_KEY, None)
            payload[MEMORY_SCHEMA_VERSION_KEY] = version
            self._atomic_write(payload)

    def mutate(
        self, operation: Callable[[dict[str, Any]], bool | None]
    ) -> dict[str, Any]:
        """Apply an operation to the latest state under one read/write lock.

        Returning ``False`` means no change and avoids an unnecessary write.
        Any malformed source raises before the callback and remains untouched.
        """
        with self._lock:
            if self.path.exists():
                raw = self._read_mapping()
                version = self._version(raw)
            else:
                raw = {}
                version = 0
            memory = self._compatible_view(raw)
            changed = operation(memory)
            if changed is False:
                return memory
            payload = dict(memory)
            payload[MEMORY_SCHEMA_VERSION_KEY] = (
                version
                if version > CURRENT_MEMORY_SCHEMA_VERSION
                else CURRENT_MEMORY_SCHEMA_VERSION
            )
            self._atomic_write(payload)
            return memory

    @staticmethod
    def _version(data: Mapping[str, Any]) -> int:
        try:
            return int(data.get(MEMORY_SCHEMA_VERSION_KEY, 0))
        except (TypeError, ValueError):
            return 0

    def _read_mapping(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise MemoryDataError(f"memory file is unreadable: {type(error).__name__}") from error
        if not isinstance(data, dict):
            raise MemoryDataError("memory root must be an object")
        return data

    @staticmethod
    def _compatible_view(data: Mapping[str, Any]) -> dict[str, Any]:
        memory = {
            key: value
            for key, value in data.items()
            if key != MEMORY_SCHEMA_VERSION_KEY
        }
        for category in _CORE_CATEGORIES:
            memory.setdefault(category, {})
        return memory

    def _atomic_write(self, payload: Mapping[str, Any]) -> None:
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
                json.dump(dict(payload), handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(temp_path, 0o600)
            except OSError:
                pass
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
