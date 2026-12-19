"""Atomic local storage for XenoX provider credentials.

Windows uses per-user DPAPI. Other systems use owner-only file permissions.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from memory.credential_protection import protect, reveal


CURRENT_SECRETS_SCHEMA_VERSION = 1


class SecretRepository:
    def __init__(self, path: Path, *, lock: threading.RLock | None = None) -> None:
        self.path = Path(path)
        self._lock = lock or threading.RLock()

    def get_secret(self, name: str) -> str | None:
        with self._lock:
            value = self._load_payload()["secrets"].get(self._name(name))
            return value if isinstance(value, str) else None

    def has_secret(self, name: str) -> bool:
        return self.get_secret(name) is not None

    def set_secret(self, name: str, value: str) -> None:
        key = self._name(name)
        if not isinstance(value, str):
            raise TypeError("secret value must be a string")
        with self._lock:
            payload = self._load_payload()
            payload["secrets"][key] = value
            self._atomic_write(payload)

    def delete_secret(self, name: str) -> bool:
        key = self._name(name)
        with self._lock:
            payload = self._load_payload()
            if key not in payload["secrets"]:
                return False
            del payload["secrets"][key]
            self._atomic_write(payload)
            return True

    @staticmethod
    def _name(name: str) -> str:
        value = str(name or "").strip()
        if not value:
            raise ValueError("secret name must not be empty")
        return value

    def _load_payload(self) -> dict[str, Any]:
        if not self.path.exists():
            return {
                "secrets_schema_version": CURRENT_SECRETS_SCHEMA_VERSION,
                "secrets": {},
            }
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("secret store root must be an object")
        secrets = data.get("secrets")
        if not isinstance(secrets, dict):
            raise ValueError("secret store entries must be an object")
        payload = {**data, "secrets": {
            key: reveal(value, "provider:" + key) for key, value in secrets.items()
        }}
        if os.name == "nt" and any(isinstance(v, str) for v in secrets.values()):
            self._atomic_write(payload)
        return payload

    def _atomic_write(self, payload: dict[str, Any]) -> None:
        payload = {**payload, "secrets": {
            key: protect(value, "provider:" + key) for key, value in payload["secrets"].items()
        }}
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
                json.dump(payload, handle, indent=4)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(temp_path, 0o600)
            except OSError:
                # Windows chmod is not an ACL implementation; failure must not
                # turn a successful credential save into credential loss.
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
