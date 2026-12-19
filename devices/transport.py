"""Transport boundary. AI/tool code depends on DeviceManager, never this layer."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .protocol import DeviceCommand, DeviceResponse


@runtime_checkable
class DeviceTransport(Protocol):
    @property
    def connected(self) -> bool: ...

    def send_command(self, command: DeviceCommand) -> DeviceResponse: ...

    def close(self) -> None: ...
