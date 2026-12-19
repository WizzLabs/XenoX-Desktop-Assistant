"""Atomic local repository for paired-device routing credentials."""

from __future__ import annotations

import json
import os
import threading
import tempfile
from memory.credential_protection import protect, reveal
from dataclasses import asdict, dataclass, field
from pathlib import Path

from memory.config_manager import CONFIG_DIR

DEVICE_STORE = CONFIG_DIR / "devices.json"


@dataclass(frozen=True)
class GatewayDeviceRecord:
    device_id: str
    name: str
    gateway_url: str
    desktop_token: str = field(repr=False)
    capabilities: tuple[str, ...] = ("device.ping",)


class DeviceRepository:
    def __init__(self, path: Path = DEVICE_STORE):
        self.path = path
        self._lock = threading.RLock()

    def list(self) -> list[GatewayDeviceRecord]:
        with self._lock:
            if not self.path.exists():
                return []
            try:
                value = json.loads(self.path.read_text(encoding="utf-8"))
                rows = value.get("devices", []) if isinstance(value, dict) else []
                records = []
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    normalized = dict(row)
                    normalized["desktop_token"] = reveal(row["desktop_token"], self._scope(row))
                    normalized["capabilities"] = tuple(
                        normalized.get("capabilities", ("device.ping",))
                    )
                    records.append(GatewayDeviceRecord(**normalized))
                if os.name == "nt" and len(records) == len(rows) and any(
                    isinstance(row["desktop_token"], str) for row in rows
                ):
                    self._write(records)
                return records
            except (OSError, ValueError, TypeError, KeyError) as error:
                raise RuntimeError("Unable to read paired device store") from error

    def save(self, record: GatewayDeviceRecord) -> None:
        with self._lock:
            records = {item.device_id: item for item in self.list()}
            records[record.device_id] = record
            self._write(records.values())

    def remove(self, device_id: str) -> bool:
        with self._lock:
            current = self.list()
            kept = [item for item in current if item.device_id != device_id]
            if len(kept) == len(current):
                return False
            self._write(kept)
            return True

    @staticmethod
    def _scope(row):
        return "device:" + json.dumps([row["device_id"], row["gateway_url"]])

    def _write(self, records):
        rows = []
        for record in records:
            row = asdict(record)
            row["desktop_token"] = protect(record.desktop_token, self._scope(row))
            rows.append(row)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=".devices.", suffix=".tmp", delete=False) as file:
                temp = Path(file.name)
                json.dump({"version": 2, "devices": rows}, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, self.path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
