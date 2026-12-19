import unittest
from types import SimpleNamespace
from unittest.mock import patch

from devices.endpoint import EndpointPreparationError, EndpointStage
from devices.qr_pairing import decode_qr_pairing_payload
from main import XenoXLive


class PairingRuntimeFailureTests(unittest.TestCase):
    def test_manual_pairing_normalizes_and_bypasses_endpoint_manager(self):
        class Endpoint:
            admin_token = "admin-token"
            def ensure_reachable(self, **kwargs):
                raise AssertionError("manual pairing must not prepare an endpoint")

        class Client:
            gateway_url = "https://manual.trycloudflare.com"
            def start(self):
                return {"pairingId": "pair_manual", "code": "12345678"}

        endpoint = Endpoint()
        received = []
        runtime = SimpleNamespace(
            _gateway_endpoint=endpoint,
            _gateway_pairing_client=lambda url: received.append(url) or Client(),
        )

        result = XenoXLive._start_android_pairing(
            runtime, "  https://manual.trycloudflare.com/  "
        )

        self.assertEqual(["https://manual.trycloudflare.com"], received)
        self.assertEqual("https://manual.trycloudflare.com", result["gatewayUrl"])
        self.assertEqual("pair_manual", result["pairingId"])
        self.assertEqual("12345678", result["code"])

    def test_automatic_pairing_uses_verified_fresh_endpoint_once(self):
        class Endpoint:
            admin_token = "admin-token"
            def __init__(self): self.calls = []
            def ensure_reachable(self, **kwargs):
                self.calls.append(kwargs)
                return SimpleNamespace(gateway_url="https://fresh.trycloudflare.com")

        class Client:
            gateway_url = "https://fresh.trycloudflare.com"
            def __init__(self): self.starts = 0
            def start(self):
                self.starts += 1
                return {"pairingId": "pair_existing", "code": "12345678"}

        endpoint, client = Endpoint(), Client()
        runtime = SimpleNamespace(
            _gateway_endpoint=endpoint,
            _gateway_pairing_client=lambda url: client,
        )
        progress = []
        result = XenoXLive._start_android_pairing(runtime, progress=progress.append)
        payload = decode_qr_pairing_payload(result["payload"])
        self.assertEqual(1, len(endpoint.calls))
        self.assertTrue(endpoint.calls[0]["fresh_quick_tunnel"])
        self.assertTrue(callable(endpoint.calls[0]["progress"]))
        self.assertEqual(["Creating pairing session", "Pairing session created"], progress)
        self.assertEqual(1, client.starts)
        self.assertEqual("https://fresh.trycloudflare.com", payload.gateway_url)
        self.assertEqual("pair_existing", payload.pairing_id)
        self.assertEqual("12345678", payload.code)

    def test_pairing_start_authentication_failure_is_typed_and_safe(self):
        class Client:
            gateway_url = "https://gateway.example"
            def start(self): raise PermissionError("secret provider response")

        runtime = SimpleNamespace(_gateway_pairing_client=lambda url: Client())
        with self.assertRaises(EndpointPreparationError) as caught:
            XenoXLive._start_android_pairing(runtime, "https://gateway.example")
        self.assertIs(EndpointStage.PAIRING_AUTHENTICATION, caught.exception.stage)
        self.assertNotIn("secret provider response", str(caught.exception))

    def test_manual_pairing_failure_identifies_the_direct_request(self):
        class Client:
            gateway_url = "https://manual.trycloudflare.com"
            def start(self): raise ConnectionError("unreachable")

        runtime = SimpleNamespace(_gateway_pairing_client=lambda url: Client())
        with self.assertRaises(EndpointPreparationError) as caught:
            XenoXLive._start_android_pairing(runtime, "https://manual.trycloudflare.com")

        self.assertIs(EndpointStage.PAIRING_AUTHENTICATION, caught.exception.stage)
        self.assertEqual("https://manual.trycloudflare.com", caught.exception.endpoint)
        self.assertIn("direct pairing request", caught.exception.reason.lower())

    def test_manual_pairing_client_setup_failure_keeps_entered_endpoint(self):
        runtime = SimpleNamespace(
            _gateway_pairing_client=lambda url: (_ for _ in ()).throw(
                RuntimeError("missing local administrator token")
            )
        )
        with self.assertRaises(EndpointPreparationError) as caught:
            XenoXLive._start_android_pairing(runtime, "https://manual.trycloudflare.com")

        self.assertEqual("https://manual.trycloudflare.com", caught.exception.endpoint)
        self.assertIn("direct pairing request", caught.exception.reason.lower())

    def test_pairing_approval_failure_is_typed_and_safe(self):
        class Client:
            def approve(self, pairing_id): raise PermissionError("secret provider response")

        runtime = SimpleNamespace(_gateway_pairing_client=lambda url: Client())
        with self.assertRaises(EndpointPreparationError) as caught:
            XenoXLive._approve_android_pairing(runtime, "https://gateway.example", "pair_id")
        self.assertIs(EndpointStage.PAIRING_APPROVAL, caught.exception.stage)
        self.assertNotIn("secret provider response", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
