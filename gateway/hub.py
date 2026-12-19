"""In-memory connection/correlation layer; durable trust stays in GatewayStore."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import Any

from devices.protocol import DeviceCommand, DeviceEvent, DeviceResponse


class GatewayHub:
    def __init__(self, *, max_seen: int = 2048, max_pending: int = 1024, clock_ms=None):
        self._clock_ms = clock_ms or (lambda: time.time_ns() // 1_000_000)
        self._devices: dict[str, Any] = {}
        self._desktops: dict[str, set[Any]] = {}
        self._pending: OrderedDict[str, tuple[str, Any]] = OrderedDict()
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._max_seen = max(1, max_seen)
        self._max_pending = max(1, max_pending)
        self._last_seen: dict[str, int] = {}
        self._capability_events: dict[str, DeviceEvent] = {}
        self._lock = asyncio.Lock()

    async def register_device(self, device_id: str, socket: Any) -> None:
        async with self._lock:
            previous = self._devices.get(device_id)
            self._devices[device_id] = socket
            self._last_seen[device_id] = self._clock_ms()
            self._capability_events.pop(device_id, None)
            desktops = tuple(self._desktops.get(device_id, ()))
        if previous is not None and previous is not socket:
            await previous.close(code=4001, reason="replaced by a newer authenticated session")
        await self._broadcast_presence(desktops, device_id, "connected")

    async def unregister_device(self, device_id: str, socket: Any) -> None:
        failures: list[tuple[str, Any]] = []
        async with self._lock:
            if self._devices.get(device_id) is socket:
                self._devices.pop(device_id, None)
                self._last_seen[device_id] = self._clock_ms()
                for command_id, (target_id, desktop) in tuple(self._pending.items()):
                    if target_id == device_id:
                        self._pending.pop(command_id, None)
                        failures.append((command_id, desktop))
            desktops = tuple(self._desktops.get(device_id, ()))
        for command_id, desktop in failures:
            await desktop.send_json(self._response_frame(DeviceResponse.fail(
                command_id, "device_offline", "device disconnected", retryable=True
            )))
        await self._broadcast_presence(desktops, device_id, "disconnected")

    async def register_desktop(self, device_id: str, socket: Any) -> bool:
        async with self._lock:
            sockets = self._desktops.setdefault(device_id, set())
            if socket not in sockets and len(sockets) >= 8:
                return False
            sockets.add(socket)
            connected = device_id in self._devices
            last_seen = self._last_seen.get(device_id)
            capability_event = self._capability_events.get(device_id)
        await socket.send_json({
            "kind": "presence", "deviceId": device_id,
            "state": "connected" if connected else "disconnected", "lastSeen": last_seen,
        })
        if capability_event is not None:
            await socket.send_json({"kind": "event", "message": capability_event.to_dict()})
        return True

    async def unregister_desktop(self, device_id: str, socket: Any) -> None:
        async with self._lock:
            sockets = self._desktops.get(device_id)
            if sockets:
                sockets.discard(socket)
                if not sockets:
                    self._desktops.pop(device_id, None)
            for command_id, (_, desktop) in tuple(self._pending.items()):
                if desktop is socket:
                    self._pending.pop(command_id, None)

    async def route_command(self, command: DeviceCommand, desktop: Any) -> None:
        now = self._clock_ms()
        if command.is_expired(now):
            await desktop.send_json(self._response_frame(DeviceResponse.fail(
                command.id, "command_expired", "command has expired"
            )))
            return
        async with self._lock:
            if command.id in self._seen:
                device_socket = None
                error = DeviceResponse.fail(command.id, "replay_detected", "command id was already routed")
            else:
                self._remember(command.id)
                device_socket = self._devices.get(command.device_id)
                error = None if device_socket else DeviceResponse.fail(
                    command.id, "device_offline", "target device is offline", retryable=True
                )
                if device_socket and len(self._pending) >= self._max_pending:
                    device_socket = None
                    error = DeviceResponse.fail(
                        command.id, "gateway_busy", "gateway pending-command limit reached", retryable=True
                    )
                elif device_socket:
                    self._pending[command.id] = (command.device_id, desktop)
        if error:
            await desktop.send_json(self._response_frame(error))
        else:
            await device_socket.send_json({"kind": "command", "message": command.to_dict()})

    async def route_response(self, device_id: str, response: DeviceResponse) -> bool:
        async with self._lock:
            pending = self._pending.pop(response.id, None)
            if pending is None or pending[0] != device_id:
                return False
            self._last_seen[device_id] = self._clock_ms()
            desktop = pending[1]
        await desktop.send_json(self._response_frame(response))
        return True

    async def route_event(self, event: DeviceEvent) -> None:
        async with self._lock:
            self._last_seen[event.device_id] = self._clock_ms()
            if event.event == "device.capabilities.changed":
                self._capability_events[event.device_id] = event
            desktops = tuple(self._desktops.get(event.device_id, ()))
        for desktop in desktops:
            await desktop.send_json({"kind": "event", "message": event.to_dict()})

    async def disconnect_device(self, device_id: str) -> None:
        async with self._lock:
            socket = self._devices.get(device_id)
            desktops = tuple(self._desktops.get(device_id, ()))
        if socket is not None:
            await socket.close(code=4003, reason="device revoked")
        for desktop in desktops:
            await desktop.close(code=4003, reason="device revoked")

    def _remember(self, command_id: str) -> None:
        self._seen[command_id] = None
        self._seen.move_to_end(command_id)
        while len(self._seen) > self._max_seen:
            self._seen.popitem(last=False)

    @staticmethod
    def _response_frame(response: DeviceResponse) -> dict[str, Any]:
        return {"kind": "response", "message": response.to_dict()}

    @staticmethod
    async def _broadcast_presence(sockets, device_id: str, state: str) -> None:
        for socket in sockets:
            await socket.send_json({
                "kind": "presence", "deviceId": device_id, "state": state,
                "lastSeen": int(time.time_ns() // 1_000_000),
            })
