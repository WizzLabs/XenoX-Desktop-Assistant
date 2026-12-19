"""Persistent WSS DeviceTransport with correlation and bounded reconnect backoff."""

from __future__ import annotations

import json
import queue
import threading
import time
from urllib.parse import urlparse

from websockets.sync.client import connect
from websockets.exceptions import ConnectionClosed

from .protocol import DeviceCommand, DeviceEvent, DeviceResponse


class GatewayWebSocketTransport:
    def __init__(
        self,
        gateway_url: str,
        device_id: str,
        desktop_token: str,
        *,
        request_timeout: float = 30.0,
        allow_insecure_localhost: bool = False,
        autostart: bool = True,
    ):
        self.device_id = device_id
        self._url = _websocket_url(gateway_url, allow_insecure_localhost)
        self._token = desktop_token
        self._request_timeout = request_timeout
        self._connected = threading.Event()
        self._stop = threading.Event()
        self._send_lock = threading.Lock()
        self._pending: dict[str, queue.Queue[DeviceResponse]] = {}
        self._pending_lock = threading.Lock()
        self._event_lock = threading.Lock()
        self._event_handler = None
        self._event_backlog: list[DeviceEvent] = []
        self._socket = None
        self._thread = threading.Thread(
            target=self._run, name=f"xenox-device-{device_id}", daemon=True
        )
        if autostart:
            self._thread.start()

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    @property
    def connecting(self) -> bool:
        return not self._stop.is_set() and not self._connected.is_set()

    def wait_until_connected(self, timeout: float = 5.0) -> bool:
        return self._connected.wait(max(0.0, timeout))

    def send_command(self, command: DeviceCommand) -> DeviceResponse:
        remaining = max(0.0, (command.expires_at - time.time_ns() // 1_000_000) / 1000)
        timeout = min(self._request_timeout, remaining)
        if timeout <= 0:
            return DeviceResponse.fail(command.id, "command_expired", "command expired before delivery")
        if not self.wait_until_connected(min(5.0, timeout)):
            return DeviceResponse.fail(
                command.id, "device_offline", "gateway transport is not connected", retryable=True
            )

        response_queue: queue.Queue[DeviceResponse] = queue.Queue(maxsize=1)
        with self._pending_lock:
            self._pending[command.id] = response_queue
        try:
            frame = json.dumps(
                {"kind": "command", "message": command.to_dict()},
                separators=(",", ":"),
            )
            with self._send_lock:
                if self._socket is None:
                    raise ConnectionError("gateway socket closed")
                self._socket.send(frame)
            try:
                return response_queue.get(timeout=timeout)
            except queue.Empty:
                return DeviceResponse.fail(
                    command.id, "transport_timeout", "gateway response timed out", retryable=True
                )
        except Exception:
            return DeviceResponse.fail(
                command.id, "device_offline", "gateway transport disconnected", retryable=True
            )
        finally:
            with self._pending_lock:
                self._pending.pop(command.id, None)

    def on_event(self, handler) -> None:
        with self._event_lock:
            self._event_handler = handler
            backlog = tuple(self._event_backlog)
            self._event_backlog.clear()
        for event in backlog:
            handler(event)

    def close(self) -> None:
        self._stop.set()
        self._connected.clear()
        socket = self._socket
        if socket is not None:
            try:
                socket.close()
            except ConnectionClosed as exc:
                if exc.code in {4401, 4403}:
                    self._stop.set()
            except Exception:
                pass
        self._fail_pending("transport_closed", "gateway transport closed")
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=3.0)

    def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                with connect(
                    self._url,
                    additional_headers={"Authorization": f"Bearer {self._token}"},
                    open_timeout=10,
                    close_timeout=2,
                    max_size=64 * 1024,
                ) as socket:
                    self._socket = socket
                    first = json.loads(socket.recv(timeout=10))
                    if first.get("kind") != "auth.ok" or first.get("deviceId") != self.device_id:
                        raise ConnectionError("gateway authentication failed")
                    self._connected.set()
                    backoff = 1.0
                    while not self._stop.is_set():
                        try:
                            raw = socket.recv(timeout=1)
                        except TimeoutError:
                            continue
                        self._handle_frame(json.loads(raw))
            except Exception:
                pass
            finally:
                self._socket = None
                self._connected.clear()
                self._fail_pending("device_offline", "gateway connection was lost")
            if not self._stop.wait(backoff):
                backoff = min(backoff * 2.0, 30.0)

    def _handle_frame(self, frame: dict) -> None:
        kind = frame.get("kind")
        if kind == "response":
            response = DeviceResponse.from_dict(frame.get("message", {}))
            with self._pending_lock:
                target = self._pending.get(response.id)
            if target is not None:
                try:
                    target.put_nowait(response)
                except queue.Full:
                    pass
        elif kind == "event":
            event = DeviceEvent.from_dict(frame.get("message", {}))
            with self._event_lock:
                handler = self._event_handler
                if handler is None:
                    if len(self._event_backlog) >= 32:
                        self._event_backlog.pop(0)
                    self._event_backlog.append(event)
            if handler is not None:
                handler(event)
        # Presence is transport state only and does not authorize AI behavior.

    def _fail_pending(self, code: str, message: str) -> None:
        with self._pending_lock:
            pending = tuple(self._pending.items())
        for command_id, target in pending:
            try:
                target.put_nowait(DeviceResponse.fail(command_id, code, message, retryable=True))
            except queue.Full:
                pass


def _websocket_url(gateway_url: str, allow_insecure_localhost: bool) -> str:
    raw = gateway_url.strip().rstrip("/")
    parsed = urlparse(raw)
    if parsed.scheme in {"https", "wss"}:
        base = raw.replace("https://", "wss://", 1)
    elif parsed.scheme in {"http", "ws"} and allow_insecure_localhost and parsed.hostname in {
        "127.0.0.1", "localhost", "::1"
    }:
        base = raw.replace("http://", "ws://", 1)
    else:
        raise ValueError("gateway URL must use HTTPS/WSS; insecure mode is localhost-only")
    return base + "/v1/ws/desktop"
