import base64
import hashlib
import unittest
from unittest.mock import AsyncMock, Mock, patch
from gateway.controller_route import ControllerRoute, check_route

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from fastapi.testclient import TestClient
from gateway.remote_control import OwnerSession, controller_app


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.muted = False
        self.events = []
        def mute():
            self.muted = True
        self.owner = OwnerSession(lambda: self.muted, mute, self.events.append, lambda: self.now)
        async def dispatch(*args):
            return self.owner.handle(*args)
        origin = "https://mobile.example"
        self.ask = AsyncMock(return_value="Reply")
        app = controller_app(origin, dispatch, lambda: self.now, ask=self.ask)
        self.client = TestClient(app, base_url=origin, headers={"origin": origin})
        self.addCleanup(self.client.close)
        self.key = ec.generate_private_key(ec.SECP256R1())

    def signed(self, action, code=""):
        nonce = self.client.post("/control/challenge", json={}).json()["nonce"]
        raw = self.key.public_key().public_bytes(serialization.Encoding.DER,
                                                serialization.PublicFormat.SubjectPublicKeyInfo)
        public = base64.b64encode(raw).decode()
        message = "\n".join(["xenox-v1", nonce, action, public, code])
        extra = {}
        if action == "ask":
            extra["question"] = base64.b64encode(b"question").decode()
            message += "\n" + extra["question"]
        sig = self.key.sign(message.encode(), ec.ECDSA(hashes.SHA256()))
        r, s = utils.decode_dss_signature(sig)
        wire = base64.b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).decode()
        self.identity = hashlib.sha256(raw).hexdigest()
        return dict(publicKey=public, nonce=nonce, action=action, signature=wire, code=code, **extra)

    def send(self, data):
        return self.client.post("/control/request", json=data)

    def pair(self):
        data = self.signed("pair", self.owner.code)
        pending = self.send(data).json()
        self.assertEqual(pending["state"], "pending")
        self.assertEqual(pending["expiresIn"], 120)
        self.assertEqual(self.owner.key, self.identity)
        self.assertIsNone(self.owner.code)
        self.assertEqual(self.send(data).status_code, 403)

    def test_question_signed_granted_and_rechecked_after_reply(self):
        self.pair()
        self.owner.approve(False, True)
        invalid = dict(self.signed("ask"), question="dGFtcGVy")
        self.assertEqual(self.send(invalid).status_code, 403)
        self.ask.assert_not_called()
        self.assertEqual(self.send(self.signed("ask")).json()["answer"], "Reply")
        self.ask.assert_awaited_once_with("question")
        async def revoke(question):
            self.owner.revoke()
            return "Stale reply"
        self.ask.side_effect = revoke
        self.assertEqual(self.send(self.signed("ask")).status_code, 403)

    def test_pair_approve_mute_and_revoke(self):
        self.pair()
        self.assertEqual(self.send(self.signed("mute")).status_code, 403)
        self.owner.approve(True)
        self.assertFalse(self.send(self.signed("status")).json()["muted"])
        self.assertTrue(self.send(self.signed("mute")).json()["muted"])
        old = self.signed("status")
        self.assertEqual(self.send(self.signed("revoke")).json()["state"], "revoked")
        self.assertEqual(self.send(old).status_code, 403)
        self.assertTrue(any("requested mute" in line for line in self.events))

    def test_permission_identity_and_expiry(self):
        self.pair()
        self.owner.approve(False)
        self.assertEqual(self.send(self.signed("ask")).status_code, 403)
        self.ask.assert_not_called()
        self.assertEqual(self.send(self.signed("mute")).status_code, 403)
        old = self.signed("status")
        self.now += 31
        self.assertEqual(self.send(old).status_code, 403)
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.assertEqual(self.send(self.signed("status")).status_code, 403)
        self.now += 8 * 3600
        self.assertEqual(self.owner.check(), "revoked")
        self.assertFalse(self.muted)

    def test_status_cannot_extend_session(self):
        self.pair()
        self.owner.approve(False)
        self.now += 700
        status = self.send(self.signed("status")).json()
        self.assertEqual(status["expiresIn"], 8 * 3600 - 700)
        self.now += status["expiresIn"]
        self.assertEqual(self.send(self.signed("status")).status_code, 403)

    def test_wrong_origin_code_tamper_and_expired_invite(self):
        self.assertEqual(self.client.post("/control/challenge", json={},
                                         headers={"origin": "https://other.example"}).status_code, 403)
        self.assertEqual(self.send(self.signed("pair", "wrong")).status_code, 403)
        self.assertEqual(self.send(dict(self.signed("status"), action="mute")).status_code, 403)
        code = self.owner.code
        self.now += 121
        self.assertEqual(self.send(self.signed("pair", code)).status_code, 403)
        self.assertFalse(self.muted)

    def test_route_rejects_wrong_instance_then_retries(self):
        origin = "https://mobile.example"
        route = ControllerRoute(origin)
        response = Mock(status=200)
        response.read.return_value = b'{"instance":"other"}'
        with patch("gateway.controller_route.gateway_opener") as make:
            make.return_value.open.return_value.__enter__.return_value = response
            self.assertIn("another service", check_route(origin, "current"))
            response.read.return_value = b'{"instance":"current"}'
            self.assertEqual(check_route(origin, "current"), "")
        with patch("gateway.controller_route.check_route", side_effect=["DNS", ""]), \
                patch.object(route.stop, "wait", return_value=False):
            route.prepare(self.client.app)
        self.assertTrue(route.ready)
        self.assertEqual(self.client.get("/control/health").json()["instance"], self.client.app.state.instance)

    def test_temporary_tunnel_is_session_owned_and_does_not_inherit_tokens(self):
        route = ControllerRoute("")
        child = Mock()
        child.poll.return_value = None
        from io import StringIO
        child.stdout = StringIO("Visit https://test-name.trycloudflare.com now")
        with patch("gateway.controller_route.executable", return_value="fake"), \
                patch("gateway.controller_route.subprocess.Popen", return_value=child) as launch, \
                patch("gateway.controller_route.check_route", return_value=""):
            route.prepare(self.client.app)
        self.assertTrue(route.ready)
        self.assertEqual(self.client.app.state.origin, "https://test-name.trycloudflare.com")
        self.assertNotIn("XENOX_GATEWAY_ADMIN_TOKEN", launch.call_args.kwargs["env"])
        route.close()
        child.terminate.assert_called_once()

    def test_static_allowlist_and_limits(self):
        self.assertEqual(self.client.get("/pwa/").status_code, 200)
        self.assertEqual(self.client.get("/pwa/sw.js").headers["cache-control"], "no-store")
        self.assertEqual(self.client.get("/pwa/tests/controller.test.mjs").status_code, 404)
        self.assertEqual(self.send({"big": "x" * 3000}).status_code, 413)
        for _ in range(40):
            self.assertEqual(self.client.post("/control/challenge", json={}).status_code, 200)
        self.assertEqual(self.client.post("/control/challenge", json={}).status_code, 429)

