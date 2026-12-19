"""Semantic AI-tool adapter for the desktop DeviceManager boundary."""

from __future__ import annotations

import json

from devices.bootstrap import get_device_manager
from devices.manager import DeviceManagerError
from devices.mock import MOCK_DEVICE_ID


def mobile_device(parameters=None, **_context) -> str:
    params = parameters or {}
    operation = str(params.get("operation", "device.ping")).strip().lower()
    device_id = str(params.get("device_id", "")).strip() or MOCK_DEVICE_ID
    manager = get_device_manager()

    try:
        if operation == "device.ping":
            response = manager.send_command(
                device_id,
                "device.ping",
                {"source": "xenox-desktop"},
            )
            return response.to_json()
        if operation == "device.list":
            return json.dumps(
                {"devices": [device.to_dict() for device in manager.list_devices()]},
                separators=(",", ":"),
                sort_keys=True,
            )
        if operation == "device.capabilities":
            return json.dumps(
                {
                    "deviceId": device_id,
                    "capabilities": [c.to_dict() for c in manager.get_capabilities(device_id)],
                },
                separators=(",", ":"),
                sort_keys=True,
            )
        return json.dumps(
            {
                "success": False,
                "error": {
                    "code": "unsupported_operation",
                    "message": f"The first milestone only implements device.ping; got {operation!r}.",
                    "retryable": False,
                    "details": {},
                },
            },
            separators=(",", ":"),
            sort_keys=True,
        )
    except DeviceManagerError as exc:
        return json.dumps(
            {
                "success": False,
                "error": {
                    "code": exc.code,
                    "message": str(exc),
                    "retryable": exc.code == "device_offline",
                    "details": {"deviceId": device_id},
                },
            },
            separators=(",", ":"),
            sort_keys=True,
        )


TOOL = {
    "name": "mobile_device",
    "description": (
        "Routes explicit mobile-device operations through XenoX DeviceManager. "
        "Supports device.ping through either the development mock or an explicitly paired "
        "XenoX Android agent, plus listing devices and advertised capabilities."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "operation": {
                "type": "STRING",
                "description": "device.ping | device.list | device.capabilities",
            },
            "device_id": {
                "type": "STRING",
                "description": "Registered device ID; omit to use the development mock.",
            },
        },
        "required": ["operation"],
    },
    "handler": mobile_device,
}
