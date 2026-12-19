import json
import tempfile
import unittest
from pathlib import Path

from devices.pairing import resolve_gateway_url
from devices.qr_pairing import decode_qr_pairing_payload, encode_qr_pairing_payload
from devices.repository import DeviceRepository, GatewayDeviceRecord


class QrPairingPayloadTests(unittest.TestCase):
    def test_gateway_pairing_response_becomes_minimal_android_qr_payload(self):
        raw = encode_qr_pairing_payload(
            "https://gateway.example:8443/",
            {"pairingId": "pair_123456789012", "code": "12345678", "expiresAt": 9},
        )

        self.assertEqual(
            {
                "code": "12345678",
                "gatewayUrl": "https://gateway.example:8443",
                "pairingId": "pair_123456789012",
                "version": 1,
            },
            json.loads(raw),
        )
        self.assertEqual(
            "https://gateway.example:8443", decode_qr_pairing_payload(raw).gateway_url
        )

    def test_qr_payload_excludes_desktop_and_provider_secrets(self):
        raw = encode_qr_pairing_payload(
            "https://gateway.example",
            {
                "pairingId": "pair_123456789012",
                "code": "12345678",
                "desktopToken": "must-not-appear",
                "adminToken": "must-not-appear",
                "geminiKey": "must-not-appear",
            },
        )

        self.assertNotIn("must-not-appear", raw)
        self.assertNotIn("desktopToken", raw)
        self.assertNotIn("adminToken", raw)
        self.assertNotIn("geminiKey", raw)

    def test_qr_payload_rejects_non_https_or_non_gateway_urls(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            encode_qr_pairing_payload(
                "http://gateway.example", {"pairingId": "pair_123456789012", "code": "12345678"}
            )
        with self.assertRaisesRegex(ValueError, "path"):
            encode_qr_pairing_payload(
                "https://gateway.example/claim", {"pairingId": "pair_123456789012", "code": "12345678"}
            )

    def test_gateway_resolution_prefers_environment_then_existing_device(self):
        with tempfile.TemporaryDirectory() as temp:
            repository = DeviceRepository(Path(temp) / "devices.json")
            repository.save(GatewayDeviceRecord(
                "android_existing", "Pixel", "https://stored.gateway", "token"
            ))
            self.assertEqual(
                "https://configured.gateway",
                resolve_gateway_url(
                    environ={"XENOX_GATEWAY_URL": "https://configured.gateway/"},
                    repository=repository,
                ),
            )
            self.assertEqual(
                "https://stored.gateway",
                resolve_gateway_url(environ={}, repository=repository),
            )

    def test_gateway_resolution_does_not_invent_missing_configuration(self):
        with tempfile.TemporaryDirectory() as temp:
            repository = DeviceRepository(Path(temp) / "devices.json")
            self.assertEqual("", resolve_gateway_url(environ={}, repository=repository))


if __name__ == "__main__":
    unittest.main()
