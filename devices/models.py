"""Desktop representation of a paired or development device."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Mapping

from .capabilities import Capability


class ConnectionState(str, Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    REVOKED = "revoked"


@dataclass(frozen=True)
class Device:
    device_id: str
    name: str
    platform: str
    connection_state: ConnectionState = ConnectionState.DISCONNECTED
    capabilities: Mapping[str, Capability] = field(default_factory=dict)
    last_seen: int | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def with_state(self, state: ConnectionState, *, last_seen: int | None = None) -> "Device":
        return replace(
            self,
            connection_state=state,
            last_seen=self.last_seen if last_seen is None else last_seen,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "deviceId": self.device_id,
            "name": self.name,
            "platform": self.platform,
            "connectionState": self.connection_state.value,
            "capabilities": [c.to_dict() for c in self.capabilities.values()],
            "lastSeen": self.last_seen,
            "metadata": dict(self.metadata),
        }
