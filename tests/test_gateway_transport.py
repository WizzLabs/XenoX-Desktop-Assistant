import unittest
from unittest.mock import patch

from devices import bootstrap
from devices.capabilities import Capability, ResourceMode
from devices.gateway_transport import GatewayWebSocketTransport, _websocket_url
from devices.manager import DeviceManager
from devices.models import Device
from devices.protocol import DeviceEvent
from devices.repository import GatewayDeviceRecord


class GatewayTransportTests(unittest.TestCase):
    def tearDown(self):
        bootstrap.reset_for_tests()

    def test_https_becomes_wss(self):
        self.assertEqual(
            "wss://gateway.example/v1/ws/desktop",
            _websocket_url("https://gateway.example", False),
        )

    def test_insecure_remote_gateway_is_rejected(self):
        with self.assertRaises(ValueError):
            _websocket_url("http://gateway.example", True)

    def test_localhost_development_exception_is_explicit(self):
        self.assertEqual(
            "ws://127.0.0.1:8765/v1/ws/desktop",
            _websocket_url("http://127.0.0.1:8765", True),
        )

    def test_capability_event_backlog_synchronizes_when_manager_registers(self):
        now = 1_700_000_000_000
        device_id = "android_transport_001"
        transport = GatewayWebSocketTransport(
            "https://gateway.example", device_id, "token", autostart=False
        )
        event = DeviceEvent.create(
            device_id,
            "device.capabilities.changed",
            {
                "capabilities": [
                    {"name": "device.ping", "resourceMode": "RESIDENT", "available": True},
                    {"name": "device.info", "resourceMode": "RESIDENT", "available": True},
                ]
            },
            now_ms=now,
        )
        transport._handle_frame({"kind": "event", "message": event.to_dict()})
        manager = DeviceManager(clock_ms=lambda: now)
        ping = Capability("device.ping", ResourceMode.RESIDENT)
        manager.register_device(
            Device(device_id, "Android", "android", capabilities={ping.name: ping}),
            transport,
        )

        self.assertEqual(
            {"device.ping", "device.info"},
            {item.name for item in manager.get_capabilities(device_id)},
        )

    def test_newly_approved_pairing_is_attached_without_restart(self):
        class FakeGatewayTransport:
            def __init__(self, gateway_url, device_id, desktop_token, **kwargs):
                self.connected = False
                self.closed = False

            def close(self):
                self.closed = True

        record = GatewayDeviceRecord(
            device_id="android_newly_approved",
            name="Pixel",
            gateway_url="https://gateway.example",
            desktop_token="desktop-routing-token",
            capabilities=("device.ping", "device.info"),
        )

        with patch.object(bootstrap, "GatewayWebSocketTransport", FakeGatewayTransport):
            device = bootstrap.register_gateway_record(record)

        self.assertEqual("android_newly_approved", device.device_id)
        self.assertEqual(
            {"device.ping", "device.info"},
            {item.name for item in bootstrap.get_device_manager().get_capabilities(device.device_id)},
        )


if __name__ == "__main__":
    unittest.main()
