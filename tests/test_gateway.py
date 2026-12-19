import base64
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from devices.capabilities import ANDROID_V0_1_CAPABILITIES
from devices.protocol import DeviceCommand, DeviceResponse
from gateway.app import create_app
from gateway.security import auth_challenge_bytes, device_id_from_public_key, pairing_claim_bytes
from gateway.store import GatewayStore


NOW = 1_700_000_000_000
DEVICE_ID = "android_real_test_001"


class GatewayIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = GatewayStore(Path(self.temp.name) / "gateway.db")
        self.client = TestClient(
            create_app(store=self.store, admin_token="admin-secret", clock_ms=lambda: NOW)
        )
        self.client.__enter__()
        self.private_key = ec.generate_private_key(ec.SECP256R1())
        public_der = self.private_key.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.public_key = base64.b64encode(public_der).decode("ascii")
        global DEVICE_ID
        DEVICE_ID = device_id_from_public_key(self.public_key)

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.store.close()
        self.temp.cleanup()

    def _pair(self):
        headers = {"Authorization": "Bearer admin-secret"}
        started = self.client.post("/v1/pairing/start", headers=headers, json={})
        self.assertEqual(200, started.status_code)
        pairing = started.json()
        signature = self.private_key.sign(
            pairing_claim_bytes(pairing["pairingId"], DEVICE_ID, self.public_key),
            ec.ECDSA(hashes.SHA256()),
        )
        claimed = self.client.post(
            "/v1/pairing/claim",
            json={
                "pairingId": pairing["pairingId"],
                "code": pairing["code"],
                "deviceId": DEVICE_ID,
                "deviceName": "Test XenoX Android",
                "publicKey": self.public_key,
                "algorithm": "ec-p256-sha256",
                "signature": base64.b64encode(signature).decode("ascii"),
            },
        )
        self.assertEqual(200, claimed.status_code, claimed.text)
        status = self.client.get(
            f"/v1/pairing/{pairing['pairingId']}", headers=headers
        ).json()
        self.assertEqual("claimed", status["status"])
        self.assertEqual(DEVICE_ID, status["deviceId"])
        self.assertTrue(status["publicKeyFingerprint"])
        approved = self.client.post(
            "/v1/pairing/approve",
            headers=headers,
            json={"pairingId": pairing["pairingId"]},
        )
        self.assertEqual(200, approved.status_code, approved.text)
        self.last_approval = approved.json()
        return approved.json()["desktopToken"]

    def _authenticate_device(self, websocket):
        websocket.send_json({"kind": "auth.begin", "role": "device", "deviceId": DEVICE_ID})
        challenge = websocket.receive_json()
        self.assertEqual("auth.challenge", challenge["kind"])
        signature = self.private_key.sign(
            auth_challenge_bytes(DEVICE_ID, challenge["challenge"]),
            ec.ECDSA(hashes.SHA256()),
        )
        websocket.send_json(
            {"kind": "auth.proof", "signature": base64.b64encode(signature).decode("ascii")}
        )
        self.assertEqual("auth.ok", websocket.receive_json()["kind"])

    def test_pair_auth_route_ping_and_replay_rejection(self):
        desktop_token = self._pair()
        with self.client.websocket_connect("/v1/ws/device") as device:
            self._authenticate_device(device)
            with self.client.websocket_connect(
                "/v1/ws/desktop",
                headers={"Authorization": f"Bearer {desktop_token}"},
            ) as desktop:
                self.assertEqual("auth.ok", desktop.receive_json()["kind"])
                presence = desktop.receive_json()
                self.assertEqual("connected", presence["state"])

                command = DeviceCommand.create(
                    "device.ping", DEVICE_ID, now_ms=NOW, ttl_ms=30_000
                )
                desktop.send_json({"kind": "command", "message": command.to_dict()})
                forwarded = device.receive_json()
                self.assertEqual(command.to_dict(), forwarded["message"])
                response = DeviceResponse.ok(
                    command.id,
                    {"deviceId": DEVICE_ID, "agent": "XenoX Android", "protocolVersion": 1},
                )
                device.send_json({"kind": "response", "message": response.to_dict()})
                routed = desktop.receive_json()
                self.assertTrue(routed["message"]["success"])
                self.assertEqual(command.id, routed["message"]["id"])

                desktop.send_json({"kind": "command", "message": command.to_dict()})
                replay = desktop.receive_json()
                self.assertEqual("replay_detected", replay["message"]["error"]["code"])

    def test_per_device_authorization_allows_stage_capabilities_and_denies_ungranted(self):
        desktop_token = self._pair()
        self.assertEqual(ANDROID_V0_1_CAPABILITIES, frozenset(self.last_approval["capabilities"]))
        with self.client.websocket_connect(
            "/v1/ws/desktop",
            headers={"Authorization": f"Bearer {desktop_token}"},
        ) as desktop:
            desktop.receive_json()
            desktop.receive_json()
            for capability in sorted(ANDROID_V0_1_CAPABILITIES):
                command = DeviceCommand.create(capability, DEVICE_ID, now_ms=NOW)
                desktop.send_json({"kind": "command", "message": command.to_dict()})
                response = desktop.receive_json()["message"]
                self.assertEqual("device_offline", response["error"]["code"])

            self.store.set_capabilities(DEVICE_ID, {"device.ping"})
            denied = DeviceCommand.create("device.info", DEVICE_ID, now_ms=NOW)
            desktop.send_json({"kind": "command", "message": denied.to_dict()})
            failure = desktop.receive_json()["message"]
            self.assertEqual("permission_denied", failure["error"]["code"])
            self.assertEqual("device.info", failure["error"]["details"]["capability"])

    def test_offline_device_returns_correlated_structured_error(self):
        desktop_token = self._pair()
        with self.client.websocket_connect(
            "/v1/ws/desktop", headers={"Authorization": f"Bearer {desktop_token}"}
        ) as desktop:
            self.assertEqual("auth.ok", desktop.receive_json()["kind"])
            self.assertEqual("disconnected", desktop.receive_json()["state"])
            command = DeviceCommand.create("device.ping", DEVICE_ID, now_ms=NOW, ttl_ms=30_000)
            desktop.send_json({"kind": "command", "message": command.to_dict()})
            response = desktop.receive_json()["message"]
            self.assertEqual(command.id, response["id"])
            self.assertEqual("device_offline", response["error"]["code"])

            invalid_version = command.to_dict()
            invalid_version["id"] = "cmd_badversion1"
            invalid_version["version"] = 2
            desktop.send_json({"kind": "command", "message": invalid_version})
            invalid = desktop.receive_json()["message"]
            self.assertEqual("unsupported_version", invalid["error"]["code"])

            expired = DeviceCommand(
                id="cmd_expired001", type="device.ping", device_id=DEVICE_ID,
                timestamp=NOW - 60_000, expires_at=NOW - 30_000,
            )
            desktop.send_json({"kind": "command", "message": expired.to_dict()})
            stale = desktop.receive_json()["message"]
            self.assertEqual("command_expired", stale["error"]["code"])

    def test_pairing_rejects_signature_from_another_key(self):
        headers = {"Authorization": "Bearer admin-secret"}
        pairing = self.client.post("/v1/pairing/start", headers=headers, json={}).json()
        other_key = ec.generate_private_key(ec.SECP256R1())
        signature = other_key.sign(b"wrong message", ec.ECDSA(hashes.SHA256()))
        response = self.client.post(
            "/v1/pairing/claim",
            json={
                "pairingId": pairing["pairingId"], "code": pairing["code"],
                "deviceId": DEVICE_ID, "deviceName": "Untrusted",
                "publicKey": self.public_key, "algorithm": "ec-p256-sha256",
                "signature": base64.b64encode(signature).decode("ascii"),
            },
        )
        self.assertEqual(401, response.status_code)

    def test_revocation_is_durable_and_invalidates_desktop_token(self):
        desktop_token = self._pair()
        response = self.client.post(
            "/v1/devices/revoke",
            headers={"Authorization": "Bearer admin-secret"},
            json={"deviceId": DEVICE_ID},
        )
        self.assertEqual(200, response.status_code)
        self.assertTrue(self.store.get_device(DEVICE_ID).revoked)
        self.assertIsNone(self.store.device_for_token(desktop_token))


if __name__ == "__main__":
    unittest.main()
