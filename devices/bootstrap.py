"""Lazy composition for the current monolithic desktop runtime."""

from __future__ import annotations

import threading

from .manager import DeviceManager
from .mock import create_mock_device
from .capabilities import Capability, ResourceMode
from .gateway_transport import GatewayWebSocketTransport
from .models import Device
from .repository import DeviceRepository
from .repository import GatewayDeviceRecord

_manager: DeviceManager | None = None
_lock = threading.Lock()


def get_device_manager() -> DeviceManager:
    global _manager
    if _manager is None:
        with _lock:
            if _manager is None:
                manager = DeviceManager()
                device, transport = create_mock_device()
                manager.register_device(device, transport)
                for record in DeviceRepository().list():
                    try:
                        gateway_transport = GatewayWebSocketTransport(
                            record.gateway_url,
                            record.device_id,
                            record.desktop_token,
                            allow_insecure_localhost=True,
                        )
                        capabilities = {
                            name: Capability(name, ResourceMode.RESIDENT)
                            for name in record.capabilities
                        }
                        manager.register_device(
                            Device(
                                device_id=record.device_id,
                                name=record.name,
                                platform="android",
                                capabilities=capabilities,
                                metadata={"transport": "gateway-wss"},
                            ),
                            gateway_transport,
                        )
                    except Exception as exc:
                        print(f"[Devices] Could not initialize {record.device_id}: {exc}")
                _manager = manager
    return _manager


def register_gateway_record(record: GatewayDeviceRecord) -> Device:
    """Attach a newly approved device without requiring a desktop restart."""
    manager = get_device_manager()
    gateway_transport = GatewayWebSocketTransport(
        record.gateway_url,
        record.device_id,
        record.desktop_token,
        allow_insecure_localhost=True,
    )
    capabilities = {
        name: Capability(name, ResourceMode.RESIDENT)
        for name in record.capabilities
    }
    return manager.register_device(
        Device(
            device_id=record.device_id,
            name=record.name,
            platform="android",
            capabilities=capabilities,
            metadata={"transport": "gateway-wss"},
        ),
        gateway_transport,
    )


def reset_for_tests() -> None:
    global _manager
    with _lock:
        if _manager is not None:
            for device in _manager.list_devices():
                _manager.remove_device(device.device_id)
        _manager = None


def shutdown_device_manager() -> None:
    """Close transports owned by the lazy application-level device manager."""
    global _manager
    with _lock:
        manager, _manager = _manager, None
    if manager is not None:
        for device in manager.list_devices():
            manager.remove_device(device.device_id)
