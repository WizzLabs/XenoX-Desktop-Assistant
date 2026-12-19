import json
import unittest

from devices.protocol import (
    DeviceCommand,
    DeviceEvent,
    DeviceResponse,
    ProtocolValidationError,
)


class DeviceProtocolTests(unittest.TestCase):
    def test_command_round_trip_uses_wire_field_names(self):
        command = DeviceCommand.create(
            "device.ping",
            "android_test_001",
            {"nonce": "hello"},
            now_ms=1_700_000_000_000,
            ttl_ms=5_000,
        )

        encoded = command.to_json()
        decoded = DeviceCommand.from_json(encoded)

        self.assertEqual(command, decoded)
        payload = json.loads(encoded)
        self.assertEqual(1, payload["version"])
        self.assertEqual("android_test_001", payload["deviceId"])
        self.assertEqual(1_700_000_005_000, payload["expiresAt"])

    def test_response_round_trip_preserves_structured_error(self):
        response = DeviceResponse.fail(
            "cmd_12345678",
            "permission_denied",
            "User consent is required.",
            details={"capability": "camera.capture"},
        )

        decoded = DeviceResponse.from_json(response.to_json())

        self.assertFalse(decoded.success)
        self.assertEqual("permission_denied", decoded.error.code)
        self.assertEqual("camera.capture", decoded.error.details["capability"])

    def test_success_response_cannot_contain_error(self):
        with self.assertRaises(ProtocolValidationError):
            DeviceResponse.from_dict(
                {
                    "version": 1,
                    "id": "cmd_12345678",
                    "success": True,
                    "data": {},
                    "error": {
                        "code": "bad",
                        "message": "bad",
                        "retryable": False,
                        "details": {},
                    },
                }
            )

    def test_unsupported_version_is_rejected(self):
        with self.assertRaisesRegex(ProtocolValidationError, "not supported"):
            DeviceCommand.from_dict(
                {
                    "version": 2,
                    "id": "cmd_12345678",
                    "type": "device.ping",
                    "deviceId": "android_test_001",
                    "timestamp": 1,
                    "expiresAt": 2,
                    "payload": {},
                }
            )

    def test_event_round_trip_has_replay_id(self):
        event = DeviceEvent.create(
            "android_test_001",
            "battery.changed",
            {"percent": 87},
            now_ms=1_700_000_000_000,
        )

        decoded = DeviceEvent.from_json(event.to_json())

        self.assertEqual(event, decoded)
        self.assertTrue(decoded.id.startswith("evt_"))
        self.assertEqual("device.event", decoded.type)

    def test_command_expiry_is_explicit(self):
        command = DeviceCommand.create(
            "device.ping", "android_test_001", now_ms=1_000, ttl_ms=100
        )
        self.assertFalse(command.is_expired(1_099))
        self.assertTrue(command.is_expired(1_100))

    def test_excessive_command_lifetime_is_rejected(self):
        with self.assertRaises(ProtocolValidationError) as caught:
            DeviceCommand.create(
                "device.ping", "android_test_001", now_ms=1_000, ttl_ms=60_001
            )
        self.assertEqual("invalid_expiry", caught.exception.code)


if __name__ == "__main__":
    unittest.main()
