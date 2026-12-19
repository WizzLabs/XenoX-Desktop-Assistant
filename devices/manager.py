"""Thread-safe registry, command router, and event ingress for device agents."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from typing import Any

from .capabilities import Capability
from .models import ConnectionState, Device
from .protocol import (
    DeviceCommand,
    DeviceEvent,
    DeviceResponse,
    ProtocolValidationError,
    validate_message_timestamp,
)
from .transport import DeviceTransport


class DeviceManagerError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class DeviceManager:
    """Owns device state and is the only desktop API allowed to route commands."""

    def __init__(self, *, clock_ms: Callable[[], int] | None = None, replay_window: int = 1024):
        self._clock_ms = clock_ms or (lambda: time.time_ns() // 1_000_000)
        self._devices: dict[str, Device] = {}
        self._transports: dict[str, DeviceTransport] = {}
        self._event_handlers: list[Callable[[DeviceEvent], None]] = []
        self._seen_event_ids: set[str] = set()
        self._event_order: deque[str] = deque(maxlen=max(1, replay_window))
        self._lock = threading.RLock()

    def register_device(self, device: Device, transport: DeviceTransport) -> Device:
        if device.connection_state is ConnectionState.REVOKED:
            raise DeviceManagerError("device_revoked", "a revoked device cannot be registered")
        with self._lock:
            previous = self._transports.get(device.device_id)
            if previous is not None and previous is not transport:
                previous.close()
            state = ConnectionState.CONNECTED if transport.connected else ConnectionState.DISCONNECTED
            registered = device.with_state(state, last_seen=self._clock_ms())
            self._devices[device.device_id] = registered
            self._transports[device.device_id] = transport
            event_source = getattr(transport, "on_event", None)
        if callable(event_source):
            event_source(self.receive_event)
        return registered

    def remove_device(self, device_id: str) -> bool:
        with self._lock:
            transport = self._transports.pop(device_id, None)
            removed = self._devices.pop(device_id, None)
            if transport is not None:
                transport.close()
            return removed is not None

    def revoke_device(self, device_id: str) -> Device:
        with self._lock:
            device = self._require_device(device_id)
            transport = self._transports.pop(device_id, None)
            if transport is not None:
                transport.close()
            revoked = device.with_state(ConnectionState.REVOKED, last_seen=self._clock_ms())
            self._devices[device_id] = revoked
            return revoked

    def list_devices(self) -> list[Device]:
        with self._lock:
            return [self._refresh_state(device_id, device) for device_id, device in self._devices.items()]

    def get_device(self, device_id: str) -> Device | None:
        with self._lock:
            device = self._devices.get(device_id)
            return self._refresh_state(device_id, device) if device else None

    def get_capabilities(self, device_id: str) -> list[Capability]:
        with self._lock:
            device = self._require_device(device_id)
            return list(device.capabilities.values())

    def get_connection_status(self, device_id: str) -> ConnectionState:
        with self._lock:
            device = self._require_device(device_id)
            return self._refresh_state(device_id, device).connection_state

    def send_command(
        self,
        device_id: str,
        capability: str,
        payload: Mapping[str, Any] | None = None,
        *,
        ttl_ms: int = 30_000,
    ) -> DeviceResponse:
        with self._lock:
            device = self._require_device(device_id)
            if device.connection_state is ConnectionState.REVOKED:
                raise DeviceManagerError("device_revoked", f"device {device_id!r} is revoked")
            advertised = device.capabilities.get(capability)
            if advertised is None:
                raise DeviceManagerError(
                    "capability_unavailable", f"device {device_id!r} does not advertise {capability!r}"
                )
            if not advertised.available:
                reason = advertised.reason_unavailable or "capability is currently unavailable"
                raise DeviceManagerError("capability_unavailable", reason)
            transport = self._transports.get(device_id)
            if transport is None:
                self._devices[device_id] = device.with_state(ConnectionState.DISCONNECTED)
                raise DeviceManagerError("device_offline", f"device {device_id!r} is offline")

        if not transport.connected:
            waiter = getattr(transport, "wait_until_connected", None)
            if not callable(waiter) or not waiter(min(5.0, max(0.1, ttl_ms / 1000))):
                with self._lock:
                    current = self._devices.get(device_id)
                    if current and current.connection_state is not ConnectionState.REVOKED:
                        state = (
                            ConnectionState.CONNECTING
                            if getattr(transport, "connecting", False)
                            else ConnectionState.DISCONNECTED
                        )
                        self._devices[device_id] = current.with_state(state)
                raise DeviceManagerError("device_offline", f"device {device_id!r} is offline")

        with self._lock:
            command = DeviceCommand.create(
                capability,
                device_id,
                payload,
                now_ms=self._clock_ms(),
                ttl_ms=ttl_ms,
            )

        response = transport.send_command(command)
        if response.id != command.id:
            raise DeviceManagerError("response_mismatch", "response id does not match command id")

        with self._lock:
            current = self._devices.get(device_id)
            if current and current.connection_state is not ConnectionState.REVOKED:
                self._devices[device_id] = current.with_state(
                    ConnectionState.CONNECTED, last_seen=self._clock_ms()
                )
        return response

    def _refresh_state(self, device_id: str, device: Device) -> Device:
        if device.connection_state is ConnectionState.REVOKED:
            return device
        transport = self._transports.get(device_id)
        if transport is None:
            state = ConnectionState.DISCONNECTED
        elif transport.connected:
            state = ConnectionState.CONNECTED
        elif getattr(transport, "connecting", False):
            state = ConnectionState.CONNECTING
        else:
            state = ConnectionState.DISCONNECTED
        if state is not device.connection_state:
            device = device.with_state(state)
            self._devices[device_id] = device
        return device

    def subscribe_events(self, handler: Callable[[DeviceEvent], None]) -> Callable[[], None]:
        with self._lock:
            self._event_handlers.append(handler)

        def unsubscribe() -> None:
            with self._lock:
                if handler in self._event_handlers:
                    self._event_handlers.remove(handler)

        return unsubscribe

    def receive_event(self, event: DeviceEvent) -> bool:
        validate_message_timestamp(event.timestamp, now_ms=self._clock_ms())
        with self._lock:
            device = self._require_device(event.device_id)
            if device.connection_state is ConnectionState.REVOKED:
                raise DeviceManagerError("device_revoked", "events from a revoked device are rejected")
            if event.id in self._seen_event_ids:
                return False
            updated_capabilities = None
            if event.event == "device.capabilities.changed":
                updated_capabilities = self._parse_capability_event(event)
            if len(self._event_order) == self._event_order.maxlen:
                self._seen_event_ids.discard(self._event_order[0])
            self._event_order.append(event.id)
            self._seen_event_ids.add(event.id)
            updated = device.with_state(
                ConnectionState.CONNECTED, last_seen=self._clock_ms()
            )
            if updated_capabilities is not None:
                updated = Device(
                    device_id=updated.device_id,
                    name=updated.name,
                    platform=updated.platform,
                    connection_state=updated.connection_state,
                    capabilities=updated_capabilities,
                    last_seen=updated.last_seen,
                    metadata=updated.metadata,
                )
            self._devices[event.device_id] = updated
            handlers = tuple(self._event_handlers)

        for handler in handlers:
            handler(event)
        return True

    @staticmethod
    def _parse_capability_event(event: DeviceEvent) -> dict[str, Capability]:
        raw = event.data.get("capabilities")
        if not isinstance(raw, list):
            raise DeviceManagerError(
                "invalid_payload", "device.capabilities.changed requires a capabilities array"
            )
        parsed: dict[str, Capability] = {}
        try:
            for descriptor in raw:
                capability = Capability.from_dict(descriptor)
                if capability.name in parsed:
                    raise ValueError("duplicate capability name")
                parsed[capability.name] = capability
        except ValueError as exc:
            raise DeviceManagerError("invalid_payload", str(exc)) from exc
        return parsed

    def _require_device(self, device_id: str) -> Device:
        device = self._devices.get(device_id)
        if device is None:
            raise DeviceManagerError("device_not_found", f"device {device_id!r} is not registered")
        return device
