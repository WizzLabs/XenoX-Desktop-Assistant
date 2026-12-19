import base64
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

import uvicorn
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from websockets.sync.client import connect

from devices.capabilities import Capability, ResourceMode
from devices.gateway_transport import GatewayWebSocketTransport
from devices.manager import DeviceManager
from devices.models import Device
from devices.protocol import DeviceCommand, DeviceResponse
from gateway.app import create_app
from gateway.security import auth_challenge_bytes
from gateway.store import GatewayStore


class RealTransportIntegrationTests(unittest.TestCase):
    def test_device_manager_ping_crosses_real_websocket_gateway(self):
        with tempfile.TemporaryDirectory() as directory:
            store = GatewayStore(Path(directory) / "gateway.db")
            private_key = ec.generate_private_key(ec.SECP256R1())
            public_key = base64.b64encode(private_key.public_key().public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )).decode("ascii")
            now = int(time.time() * 1000)
            store.create_pairing("pair_integration_12345678", "12345678", now + 60_000)
            self.assertTrue(store.claim_pairing(
                "pair_integration_12345678", "12345678", "android_network_001",
                "Network Android", public_key, "ec-p256-sha256", now,
            ))
            self.assertIsNotNone(store.approve_pairing(
                "pair_integration_12345678", "desktop-network-token", now
            ))

            port = _free_port()
            app = create_app(store=store, admin_token="admin", clock_ms=lambda: int(time.time() * 1000))
            server = uvicorn.Server(uvicorn.Config(
                app, host="127.0.0.1", port=port, log_level="error", lifespan="off"
            ))
            server_thread = threading.Thread(target=server.run, daemon=True)
            server_thread.start()
            _wait_for_server(server)

            agent_error = []
            agent_ready = threading.Event()
            agent = threading.Thread(
                target=_run_agent,
                args=(port, private_key, agent_error, agent_ready),
                daemon=True,
            )
            agent.start()
            self.assertTrue(agent_ready.wait(5), "device agent did not authenticate")
            transport = GatewayWebSocketTransport(
                f"http://127.0.0.1:{port}", "android_network_001",
                "desktop-network-token", allow_insecure_localhost=True,
            )
            try:
                self.assertTrue(transport.wait_until_connected(5), "desktop transport did not connect")
                manager = DeviceManager()
                capability = Capability("device.ping", ResourceMode.RESIDENT)
                manager.register_device(
                    Device(
                        "android_network_001", "Network Android", "android",
                        capabilities={capability.name: capability},
                    ),
                    transport,
                )
                response = manager.send_command("android_network_001", "device.ping")
                self.assertTrue(response.success)
                self.assertEqual("XenoX Android", response.data["agent"])
                self.assertEqual(1, response.data["protocolVersion"])
                agent.join(3)
                self.assertFalse(agent_error, agent_error)
            finally:
                transport.close()
                server.should_exit = True
                server_thread.join(5)
                store.close()


def _run_agent(port, private_key, errors, ready):
    try:
        with connect(f"ws://127.0.0.1:{port}/v1/ws/device", open_timeout=5) as websocket:
            websocket.send(json.dumps({
                "kind": "auth.begin", "role": "device", "deviceId": "android_network_001"
            }))
            challenge = json.loads(websocket.recv())
            signature = private_key.sign(
                auth_challenge_bytes("android_network_001", challenge["challenge"]),
                ec.ECDSA(hashes.SHA256()),
            )
            websocket.send(json.dumps({
                "kind": "auth.proof",
                "signature": base64.b64encode(signature).decode("ascii"),
            }))
            authenticated = json.loads(websocket.recv())
            if authenticated.get("kind") != "auth.ok":
                raise AssertionError(authenticated)
            ready.set()
            frame = json.loads(websocket.recv(timeout=10))
            command = DeviceCommand.from_dict(frame["message"])
            response = DeviceResponse.ok(command.id, {
                "deviceId": command.device_id,
                "agent": "XenoX Android",
                "protocolVersion": 1,
            })
            websocket.send(json.dumps({"kind": "response", "message": response.to_dict()}))
    except Exception as exc:
        errors.append(repr(exc))
        ready.set()


def _free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _wait_for_server(server):
    deadline = time.time() + 5
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    if not server.started:
        raise RuntimeError("gateway server did not start")


if __name__ == "__main__":
    unittest.main()
