"""In-process Android-like device used for the first vertical slice."""

from __future__ import annotations

import threading
import time
from collections import deque

from .capabilities import Capability, ResourceMode
from .models import Device
from .protocol import DeviceCommand, DeviceResponse, validate_message_timestamp

MOCK_DEVICE_ID = "android_mock_001"


class MockDeviceTransport:
    def __init__(self, device_id: str = MOCK_DEVICE_ID, *, clock_ms=None, replay_window: int = 1024):
        self.device_id = device_id
        self._clock_ms = clock_ms or (lambda: time.time_ns() // 1_000_000)
        self._connected = True
        self._seen_commands: set[str] = set()
        self._command_order: deque[str] = deque(maxlen=max(1, replay_window))
        self._lock = threading.Lock()

    @property
    def connected(self) -> bool:
        return self._connected

    def close(self) -> None:
        self._connected = False

    def send_command(self, command: DeviceCommand) -> DeviceResponse:
        now = self._clock_ms()
        if not self._connected:
            return DeviceResponse.fail(command.id, "device_offline", "mock device is offline", retryable=True)
        if command.device_id != self.device_id:
            return DeviceResponse.fail(command.id, "wrong_device", "command targets another device")
        if command.is_expired(now):
            return DeviceResponse.fail(command.id, "command_expired", "command has expired")
        try:
            validate_message_timestamp(command.timestamp, now_ms=now)
        except Exception:
            return DeviceResponse.fail(command.id, "clock_skew", "command timestamp is invalid")

        with self._lock:
            if command.id in self._seen_commands:
                return DeviceResponse.fail(command.id, "replay_detected", "command id was already processed")
            if len(self._command_order) == self._command_order.maxlen:
                self._seen_commands.discard(self._command_order[0])
            self._command_order.append(command.id)
            self._seen_commands.add(command.id)

        if command.type == "device.ping":
            return DeviceResponse.ok(
                command.id,
                {
                    "pong": True,
                    "deviceId": self.device_id,
                    "agent": "XenoX Android Mock",
                    "protocolVersion": 1,
                    "receivedAt": now,
                    "echo": dict(command.payload),
                },
            )
        return DeviceResponse.fail(
            command.id,
            "capability_not_implemented",
            f"mock device does not implement {command.type}",
        )


def create_mock_device(device_id: str = MOCK_DEVICE_ID) -> tuple[Device, MockDeviceTransport]:
    capability = Capability("device.ping", ResourceMode.RESIDENT)
    device = Device(
        device_id=device_id,
        name="XenoX Mock Android",
        platform="android-mock",
        capabilities={capability.name: capability},
        metadata={"mock": True, "purpose": "device.ping development slice"},
    )
    return device, MockDeviceTransport(device_id)
