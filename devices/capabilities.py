"""Capability descriptors shared by the desktop registry and transports."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping


class ResourceMode(str, Enum):
    RESIDENT = "RESIDENT"
    WARM = "WARM"
    DEMAND = "DEMAND"


@dataclass(frozen=True)
class Capability:
    name: str
    resource_mode: ResourceMode = ResourceMode.DEMAND
    requires_user_consent: bool = False
    high_impact: bool = False
    available: bool = True
    reason_unavailable: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "resourceMode": self.resource_mode.value,
            "requiresUserConsent": self.requires_user_consent,
            "highImpact": self.high_impact,
            "available": self.available,
            "reasonUnavailable": self.reason_unavailable,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Capability":
        if not isinstance(value, Mapping):
            raise ValueError("capability descriptor must be an object")
        name = value.get("name")
        if not isinstance(name, str) or name not in PROTOCOL_CAPABILITIES:
            raise ValueError("capability name is unknown")
        try:
            resource_mode = ResourceMode(value.get("resourceMode", ResourceMode.DEMAND.value))
        except (TypeError, ValueError) as exc:
            raise ValueError("capability resourceMode is invalid") from exc
        requires_consent = value.get("requiresUserConsent", False)
        high_impact = value.get("highImpact", False)
        available = value.get("available", True)
        reason = value.get("reasonUnavailable")
        metadata = value.get("metadata", {})
        if not isinstance(requires_consent, bool) or not isinstance(high_impact, bool):
            raise ValueError("capability policy flags must be booleans")
        if not isinstance(available, bool):
            raise ValueError("capability available must be a boolean")
        if reason is not None and not isinstance(reason, str):
            raise ValueError("capability reasonUnavailable must be a string or null")
        if not isinstance(metadata, Mapping):
            raise ValueError("capability metadata must be an object")
        return cls(
            name=name,
            resource_mode=resource_mode,
            requires_user_consent=requires_consent,
            high_impact=high_impact,
            available=available,
            reason_unavailable=reason if not available else None,
            metadata=dict(metadata),
        )


PROTOCOL_CAPABILITIES = frozenset(
    {
        "device.ping", "device.info", "device.status", "device.battery",
        "device.network", "device.capabilities",
        "app.list", "app.launch", "app.open_url",
        "clipboard.read", "clipboard.write",
        "notification.list", "notification.read", "notification.dismiss", "notification.action",
        "file.list", "file.info", "file.read", "file.download", "file.upload",
        "camera.capture", "camera.list",
        "microphone.record", "audio.play", "location.get",
        "sensor.list", "sensor.read", "screen.capture", "screen.stream",
        "ui.inspect", "ui.tap", "ui.swipe", "ui.type", "ui.back", "ui.home",
    }
)

ANDROID_V0_1_CAPABILITIES = frozenset(
    {
        "device.ping",
        "device.info",
        "device.status",
        "device.battery",
        "device.network",
        "device.capabilities",
    }
)
