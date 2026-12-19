import unittest

from devices.capabilities import Capability, ResourceMode
from devices.manager import DeviceManager, DeviceManagerError
from devices.mock import MockDeviceTransport
from devices.models import ConnectionState, Device
from devices.protocol import DeviceEvent


NOW = 1_700_000_000_000
DEVICE_ID = "android_test_001"


def make_manager():
    manager = DeviceManager(clock_ms=lambda: NOW)
    capability = Capability("device.ping", ResourceMode.RESIDENT)
    device = Device(
        device_id=DEVICE_ID,
        name="Test Android",
        platform="android-mock",
        capabilities={capability.name: capability},
    )
    transport = MockDeviceTransport(DEVICE_ID, clock_ms=lambda: NOW)
    manager.register_device(device, transport)
    return manager, transport


class DeviceManagerTests(unittest.TestCase):
    def test_ping_vertical_slice(self):
        manager, _ = make_manager()

        response = manager.send_command(DEVICE_ID, "device.ping", {"nonce": "n1"})

        self.assertTrue(response.success)
        self.assertTrue(response.data["pong"])
        self.assertEqual("n1", response.data["echo"]["nonce"])
        self.assertEqual(ConnectionState.CONNECTED, manager.get_connection_status(DEVICE_ID))

    def test_unadvertised_capability_is_rejected_before_transport(self):
        manager, _ = make_manager()

        with self.assertRaisesRegex(DeviceManagerError, "does not advertise") as caught:
            manager.send_command(DEVICE_ID, "camera.capture")

        self.assertEqual("capability_unavailable", caught.exception.code)

    def test_revoke_closes_transport_and_blocks_commands(self):
        manager, transport = make_manager()

        revoked = manager.revoke_device(DEVICE_ID)

        self.assertEqual(ConnectionState.REVOKED, revoked.connection_state)
        self.assertFalse(transport.connected)
        with self.assertRaises(DeviceManagerError) as caught:
            manager.send_command(DEVICE_ID, "device.ping")
        self.assertEqual("device_revoked", caught.exception.code)

    def test_event_is_first_class_and_duplicate_is_dropped(self):
        manager, _ = make_manager()
        received = []
        manager.subscribe_events(received.append)
        event = DeviceEvent.create(
            DEVICE_ID,
            "battery.changed",
            {"percent": 87},
            now_ms=NOW,
        )

        self.assertTrue(manager.receive_event(event))
        self.assertFalse(manager.receive_event(event))
        self.assertEqual([event], received)

    def test_remove_forgets_device(self):
        manager, _ = make_manager()
        self.assertTrue(manager.remove_device(DEVICE_ID))
        self.assertIsNone(manager.get_device(DEVICE_ID))

    def test_capability_event_replaces_advertised_state_and_preserves_ping(self):
        manager, _ = make_manager()
        event = DeviceEvent.create(
            DEVICE_ID,
            "device.capabilities.changed",
            {
                "capabilities": [
                    {
                        "name": "device.ping", "resourceMode": "RESIDENT",
                        "requiresUserConsent": False, "highImpact": False,
                        "available": True,
                    },
                    {
                        "name": "device.network", "resourceMode": "RESIDENT",
                        "requiresUserConsent": False, "highImpact": False,
                        "available": False, "reasonUnavailable": "network API unavailable",
                    },
                ]
            },
            now_ms=NOW,
        )

        self.assertTrue(manager.receive_event(event))
        capabilities = {item.name: item for item in manager.get_capabilities(DEVICE_ID)}
        self.assertEqual({"device.ping", "device.network"}, set(capabilities))
        self.assertFalse(capabilities["device.network"].available)
        self.assertEqual("network API unavailable", capabilities["device.network"].reason_unavailable)
        self.assertTrue(manager.send_command(DEVICE_ID, "device.ping").success)

        with self.assertRaises(DeviceManagerError) as caught:
            manager.send_command(DEVICE_ID, "device.network")
        self.assertEqual("capability_unavailable", caught.exception.code)

    def test_malformed_capability_event_is_rejected_without_consuming_id(self):
        manager, _ = make_manager()
        event = DeviceEvent.create(
            DEVICE_ID,
            "device.capabilities.changed",
            {"capabilities": [{"name": "device.ping", "available": "yes"}]},
            now_ms=NOW,
        )
        with self.assertRaises(DeviceManagerError) as caught:
            manager.receive_event(event)
        self.assertEqual("invalid_payload", caught.exception.code)
        self.assertEqual(["device.ping"], [item.name for item in manager.get_capabilities(DEVICE_ID)])

        corrected = DeviceEvent(
            id=event.id,
            device_id=event.device_id,
            event=event.event,
            timestamp=event.timestamp,
            data={"capabilities": [{"name": "device.ping", "available": True}]},
        )
        self.assertTrue(manager.receive_event(corrected))

    def test_duplicate_and_unknown_capabilities_are_malformed(self):
        manager, _ = make_manager()
        malformed = (
            [{"name": "device.ping"}, {"name": "device.ping"}],
            [{"name": "device.unknown"}],
        )
        for index, capabilities in enumerate(malformed):
            with self.subTest(index=index):
                event = DeviceEvent.create(
                    DEVICE_ID,
                    "device.capabilities.changed",
                    {"capabilities": capabilities},
                    now_ms=NOW,
                )
                with self.assertRaises(DeviceManagerError) as caught:
                    manager.receive_event(event)
                self.assertEqual("invalid_payload", caught.exception.code)

    def test_capability_event_from_revoked_device_is_rejected(self):
        manager, _ = make_manager()
        manager.revoke_device(DEVICE_ID)
        event = DeviceEvent.create(
            DEVICE_ID,
            "device.capabilities.changed",
            {"capabilities": [{"name": "device.ping"}]},
            now_ms=NOW,
        )
        with self.assertRaises(DeviceManagerError) as caught:
            manager.receive_event(event)
        self.assertEqual("device_revoked", caught.exception.code)


if __name__ == "__main__":
    unittest.main()
