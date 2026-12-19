"""Versioned, transport-neutral wire messages for XenoX device agents."""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping

PROTOCOL_VERSION = 1
DEFAULT_COMMAND_TTL_MS = 30_000
MAX_COMMAND_TTL_MS = 60_000
MAX_CLOCK_SKEW_MS = 5 * 60_000

_MESSAGE_ID = re.compile(r"^(cmd|evt)_[A-Za-z0-9_-]{8,128}$")
_CAPABILITY = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_DEVICE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{2,127}$")


class ProtocolValidationError(ValueError):
    """Raised when a wire envelope is malformed or violates protocol v1."""

    def __init__(self, code: str, message: str, field_name: str | None = None):
        super().__init__(message)
        self.code = code
        self.field_name = field_name


@dataclass(frozen=True)
class ProtocolError:
    code: str
    message: str
    retryable: bool = False
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.code or not isinstance(self.code, str):
            raise ProtocolValidationError("invalid_error", "error code is required", "error.code")
        if not self.message or not isinstance(self.message, str):
            raise ProtocolValidationError("invalid_error", "error message is required", "error.message")
        if not isinstance(self.details, Mapping):
            raise ProtocolValidationError("invalid_error", "error details must be an object", "error.details")

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "details": dict(self.details),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ProtocolError":
        _require_mapping(value, "error")
        return cls(
            code=_require_string(value.get("code"), "error.code"),
            message=_require_string(value.get("message"), "error.message"),
            retryable=_require_bool(value.get("retryable", False), "error.retryable"),
            details=_require_mapping(value.get("details", {}), "error.details"),
        )


@dataclass(frozen=True)
class DeviceCommand:
    id: str
    type: str
    device_id: str
    timestamp: int
    expires_at: int
    payload: Mapping[str, Any] = field(default_factory=dict)
    version: int = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        _validate_version(self.version)
        _validate_id(self.id, "cmd", "id")
        _validate_capability(self.type, "type")
        _validate_device_id(self.device_id)
        _require_timestamp(self.timestamp, "timestamp")
        _require_timestamp(self.expires_at, "expiresAt")
        if self.expires_at <= self.timestamp:
            raise ProtocolValidationError(
                "invalid_expiry", "expiresAt must be later than timestamp", "expiresAt"
            )
        if self.expires_at - self.timestamp > MAX_COMMAND_TTL_MS:
            raise ProtocolValidationError(
                "invalid_expiry", "command lifetime exceeds protocol limit", "expiresAt"
            )
        _require_mapping(self.payload, "payload")

    @classmethod
    def create(
        cls,
        capability: str,
        device_id: str,
        payload: Mapping[str, Any] | None = None,
        *,
        now_ms: int | None = None,
        ttl_ms: int = DEFAULT_COMMAND_TTL_MS,
    ) -> "DeviceCommand":
        if ttl_ms <= 0:
            raise ProtocolValidationError("invalid_expiry", "ttl_ms must be positive", "expiresAt")
        now = _now_ms() if now_ms is None else now_ms
        return cls(
            id=f"cmd_{uuid.uuid4().hex}",
            type=capability,
            device_id=device_id,
            timestamp=now,
            expires_at=now + ttl_ms,
            payload=dict(payload or {}),
        )

    def is_expired(self, now_ms: int | None = None) -> bool:
        return (now_ms if now_ms is not None else _now_ms()) >= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "id": self.id,
            "type": self.type,
            "deviceId": self.device_id,
            "timestamp": self.timestamp,
            "expiresAt": self.expires_at,
            "payload": dict(self.payload),
        }

    def to_json(self) -> str:
        return _to_json(self.to_dict())

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "DeviceCommand":
        _require_mapping(value, "command")
        return cls(
            version=_require_int(value.get("version"), "version"),
            id=_require_string(value.get("id"), "id"),
            type=_require_string(value.get("type"), "type"),
            device_id=_require_string(value.get("deviceId"), "deviceId"),
            timestamp=_require_int(value.get("timestamp"), "timestamp"),
            expires_at=_require_int(value.get("expiresAt"), "expiresAt"),
            payload=_require_mapping(value.get("payload", {}), "payload"),
        )

    @classmethod
    def from_json(cls, raw: str) -> "DeviceCommand":
        return cls.from_dict(_from_json(raw))


@dataclass(frozen=True)
class DeviceResponse:
    id: str
    success: bool
    data: Mapping[str, Any] = field(default_factory=dict)
    error: ProtocolError | None = None
    version: int = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        _validate_version(self.version)
        _validate_id(self.id, "cmd", "id")
        _require_bool(self.success, "success")
        _require_mapping(self.data, "data")
        if self.success and self.error is not None:
            raise ProtocolValidationError("invalid_response", "successful response cannot contain error", "error")
        if not self.success and self.error is None:
            raise ProtocolValidationError("invalid_response", "failed response requires error", "error")

    @classmethod
    def ok(cls, command_id: str, data: Mapping[str, Any] | None = None) -> "DeviceResponse":
        return cls(id=command_id, success=True, data=dict(data or {}))

    @classmethod
    def fail(
        cls,
        command_id: str,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: Mapping[str, Any] | None = None,
    ) -> "DeviceResponse":
        return cls(
            id=command_id,
            success=False,
            error=ProtocolError(code, message, retryable, dict(details or {})),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "id": self.id,
            "success": self.success,
            "data": dict(self.data),
            "error": self.error.to_dict() if self.error else None,
        }

    def to_json(self) -> str:
        return _to_json(self.to_dict())

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "DeviceResponse":
        _require_mapping(value, "response")
        raw_error = value.get("error")
        return cls(
            version=_require_int(value.get("version"), "version"),
            id=_require_string(value.get("id"), "id"),
            success=_require_bool(value.get("success"), "success"),
            data=_require_mapping(value.get("data", {}), "data"),
            error=ProtocolError.from_dict(raw_error) if raw_error is not None else None,
        )

    @classmethod
    def from_json(cls, raw: str) -> "DeviceResponse":
        return cls.from_dict(_from_json(raw))


@dataclass(frozen=True)
class DeviceEvent:
    id: str
    device_id: str
    event: str
    timestamp: int
    data: Mapping[str, Any] = field(default_factory=dict)
    version: int = PROTOCOL_VERSION
    type: str = "device.event"

    def __post_init__(self) -> None:
        _validate_version(self.version)
        _validate_id(self.id, "evt", "id")
        _validate_device_id(self.device_id)
        _validate_capability(self.event, "event")
        _require_timestamp(self.timestamp, "timestamp")
        _require_mapping(self.data, "data")
        if self.type != "device.event":
            raise ProtocolValidationError("invalid_event_type", "type must be device.event", "type")

    @classmethod
    def create(
        cls,
        device_id: str,
        event: str,
        data: Mapping[str, Any] | None = None,
        *,
        now_ms: int | None = None,
    ) -> "DeviceEvent":
        return cls(
            id=f"evt_{uuid.uuid4().hex}",
            device_id=device_id,
            event=event,
            timestamp=_now_ms() if now_ms is None else now_ms,
            data=dict(data or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "id": self.id,
            "type": self.type,
            "deviceId": self.device_id,
            "event": self.event,
            "timestamp": self.timestamp,
            "data": dict(self.data),
        }

    def to_json(self) -> str:
        return _to_json(self.to_dict())

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "DeviceEvent":
        _require_mapping(value, "event")
        return cls(
            version=_require_int(value.get("version"), "version"),
            id=_require_string(value.get("id"), "id"),
            type=_require_string(value.get("type"), "type"),
            device_id=_require_string(value.get("deviceId"), "deviceId"),
            event=_require_string(value.get("event"), "event"),
            timestamp=_require_int(value.get("timestamp"), "timestamp"),
            data=_require_mapping(value.get("data", {}), "data"),
        )

    @classmethod
    def from_json(cls, raw: str) -> "DeviceEvent":
        return cls.from_dict(_from_json(raw))


def validate_message_timestamp(timestamp: int, *, now_ms: int | None = None) -> None:
    """Reject messages too far in the future; expiry is command-specific."""
    now = _now_ms() if now_ms is None else now_ms
    if timestamp > now + MAX_CLOCK_SKEW_MS:
        raise ProtocolValidationError("clock_skew", "message timestamp is too far in the future", "timestamp")


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _validate_version(version: int) -> None:
    if version != PROTOCOL_VERSION:
        raise ProtocolValidationError(
            "unsupported_version", f"protocol version {version!r} is not supported", "version"
        )


def _validate_id(value: str, prefix: str, field_name: str) -> None:
    if not isinstance(value, str) or not _MESSAGE_ID.fullmatch(value) or not value.startswith(prefix + "_"):
        raise ProtocolValidationError("invalid_id", f"{field_name} is not a valid {prefix} id", field_name)


def _validate_capability(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not _CAPABILITY.fullmatch(value):
        raise ProtocolValidationError("invalid_capability", f"{field_name} is not a capability name", field_name)


def _validate_device_id(value: str) -> None:
    if not isinstance(value, str) or not _DEVICE_ID.fullmatch(value):
        raise ProtocolValidationError("invalid_device_id", "deviceId is invalid", "deviceId")


def _require_string(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ProtocolValidationError("invalid_field", f"{field_name} must be a non-empty string", field_name)
    return value


def _require_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolValidationError("invalid_field", f"{field_name} must be an integer", field_name)
    return value


def _require_timestamp(value: Any, field_name: str) -> int:
    value = _require_int(value, field_name)
    if value <= 0:
        raise ProtocolValidationError("invalid_timestamp", f"{field_name} must be positive", field_name)
    return value


def _require_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ProtocolValidationError("invalid_field", f"{field_name} must be a boolean", field_name)
    return value


def _require_mapping(value: Any, field_name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ProtocolValidationError("invalid_field", f"{field_name} must be an object", field_name)
    return value


def _from_json(raw: str) -> Mapping[str, Any]:
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ProtocolValidationError("invalid_json", "message is not valid JSON") from exc
    return _require_mapping(value, "message")


def _to_json(value: Mapping[str, Any]) -> str:
    try:
        return json.dumps(value, separators=(",", ":"), sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise ProtocolValidationError("invalid_payload", "message contains non-JSON data") from exc
