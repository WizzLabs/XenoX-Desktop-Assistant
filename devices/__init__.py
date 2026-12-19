"""Desktop-side device boundary for XenoX agents."""

from .manager import DeviceManager
from .models import ConnectionState, Device
from .protocol import DeviceCommand, DeviceEvent, DeviceResponse, ProtocolError

__all__ = [
    "ConnectionState",
    "Device",
    "DeviceCommand",
    "DeviceEvent",
    "DeviceManager",
    "DeviceResponse",
    "ProtocolError",
]
