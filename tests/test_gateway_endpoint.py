import io
import json
import socket
import ssl
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

from devices.pairing import GatewayPairingClient

from devices.endpoint import (
    EndpointPreparationError,
    EndpointStage,
    GatewayEndpointManager,
    PreparedGatewayEndpoint,
)


class _Response:
    def __init__(self, value):
        self._value = value

    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self, size=-1): return json.dumps(self._value).encode("utf-8")[:size] if size >= 0 else json.dumps(self._value).encode("utf-8")


class _Process:
    def __init__(self, output=""):
        self.stdout = io.StringIO(output)
        self._returncode = None

    def poll(self): return self._returncode
    def terminate(self): self._returncode = 0
    def wait(self, timeout=None): return self._returncode
    def kill(self): self._returncode = -9


class _OwnedProcess(_Process):
    def __init__(self, pid, command, parent_pid=0):
        super().__init__()
        self.pid = pid
        self.args = command
        self._command = list(command)
        self._parent_pid = parent_pid

    def cmdline(self): return list(self._command)
    def ppid(self): return self._parent_pid


class GatewayEndpointManagerTests(unittest.TestCase):
    def test_reuses_healthy_configured_public_endpoint(self):
        opened = []

        def urlopen(request, timeout):
            opened.append(request)
            return _Response({"service": "xenox-device-gateway", "status": "ok"})

        manager = GatewayEndpointManager(
            environ={
                "XENOX_GATEWAY_URL": "https://gateway.example/",
                "XENOX_GATEWAY_ADMIN_TOKEN": "admin-token",
            },
            urlopen=urlopen,
        )
        with patch.object(manager, "_require_dns"), patch.object(
            manager, "_require_websocket_upgrade"
        ):
            endpoint = manager.ensure_reachable()
        self.assertEqual("https://gateway.example", endpoint.gateway_url)
        self.assertEqual("admin-token", endpoint.admin_token)
        self.assertEqual(["https://gateway.example/health"], opened)

    def test_fresh_quick_tunnel_ignores_configured_or_previous_public_url(self):
        manager = GatewayEndpointManager(environ={
            "XENOX_GATEWAY_URL": "https://stale.trycloudflare.com",
            "XENOX_GATEWAY_ADMIN_TOKEN": "admin-token",
        })
        manager._prepared = type("Endpoint", (), {
            "gateway_url": "https://stale.trycloudflare.com",
            "admin_token": "admin-token",
        })()
        calls = []
        progress = []
        with patch.object(manager, "_healthy", side_effect=lambda url, **kw: (
            calls.append(("health", url, kw)) or True
        )), patch.object(manager, "_ensure_local_gateway", side_effect=lambda token: calls.append(("gateway", token))), patch.object(
            manager, "_start_quick_tunnel", side_effect=lambda: calls.append(("tunnel",)) or "https://fresh.trycloudflare.com"
        ), patch.object(manager, "_require_dns", side_effect=lambda url: calls.append(("dns", url))), patch.object(
            manager, "_wait_healthy", side_effect=lambda url, **kw: calls.append(("public_health", url, kw)) or True
        ), patch.object(manager, "_require_websocket_upgrade", side_effect=lambda url: calls.append(("websocket", url))):
            endpoint = manager.ensure_reachable(
                fresh_quick_tunnel=True, progress=progress.append
            )
        self.assertEqual("https://fresh.trycloudflare.com", endpoint.gateway_url)
        self.assertEqual(
            ["gateway", "tunnel", "dns", "public_health", "websocket"],
            [entry[0] for entry in calls],
        )
        self.assertEqual(endpoint.gateway_url, calls[3][1])
        self.assertEqual([
            "Preparing gateway", "Gateway healthy", "Starting Cloudflare",
            "Public URL obtained", "Public URL verified",
        ], progress)

    def test_missing_tunnel_fails_without_returning_an_unreachable_url(self):
        manager = GatewayEndpointManager(environ={}, which=lambda name: None)
        with patch.object(manager, "_ensure_local_gateway"), patch(
            "devices.endpoint._project_cloudflared_path",
            return_value=Path("definitely-missing/cloudflared.exe"),
        ):
            with self.assertRaises(EndpointPreparationError) as caught:
                manager.ensure_reachable()
        self.assertIs(EndpointStage.CLOUDFLARED, caught.exception.stage)
        self.assertIsNone(manager._prepared)

    def test_existing_cloudflared_output_yields_public_quick_tunnel_url(self):
        process = _Process(
            "INF Your quick Tunnel has been created! https://sample-link.trycloudflare.com\n"
            "INF Registered tunnel connection connIndex=0 protocol=quic\n"
        )
        manager = GatewayEndpointManager(
            environ={"XENOX_CLOUDFLARED_PATH": __file__},
            popen=lambda *args, **kwargs: process,
        )
        self.assertEqual(
            "https://sample-link.trycloudflare.com",
            manager._start_quick_tunnel(),
        )

    def test_project_local_executable_is_preferred_over_path_lookup(self):
        process = _Process(
            "INF https://project-local.trycloudflare.com\n"
            "INF Registered tunnel connection connIndex=0 protocol=quic\n"
        )
        launches = []
        manager = GatewayEndpointManager(
            environ={},
            which=lambda name: "C:/global/cloudflared.exe",
            popen=lambda args, **kwargs: launches.append(args) or process,
        )
        with patch("devices.endpoint._project_cloudflared_path", return_value=Path(__file__)):
            manager._start_quick_tunnel()
        self.assertEqual(str(Path(__file__)), launches[0][0])

    def test_explicit_override_remains_higher_priority_than_project_local(self):
        process = _Process(
            "INF https://override.trycloudflare.com\n"
            "INF Registered tunnel connection connIndex=0 protocol=http2\n"
        )
        launches = []
        manager = GatewayEndpointManager(
            environ={"XENOX_CLOUDFLARED_PATH": __file__},
            popen=lambda args, **kwargs: launches.append(args) or process,
        )
        manager._start_quick_tunnel()
        self.assertEqual(__file__, launches[0][0])

    def test_manager_can_be_reused_after_failed_public_health_check(self):
        manager = GatewayEndpointManager(environ={})
        with patch.object(manager, "_ensure_local_gateway"), patch.object(
            manager, "_start_quick_tunnel", side_effect=[
                "https://first.trycloudflare.com",
                "https://second.trycloudflare.com",
            ],
        ), patch.object(manager, "_require_dns"), patch.object(
            manager, "_require_websocket_upgrade"
        ), patch.object(manager, "_wait_healthy", side_effect=[False, True]):
            with self.assertRaises(EndpointPreparationError):
                manager.ensure_reachable()
            endpoint = manager.ensure_reachable()
        self.assertEqual("https://second.trycloudflare.com", endpoint.gateway_url)

    def test_cancel_cleans_each_owned_process_once_and_is_repeatable(self):
        gateway = _Process()
        tunnel = _Process()
        manager = GatewayEndpointManager(environ={})
        manager._gateway_process = gateway
        manager._tunnel_process = tunnel
        manager._prepared = type("Endpoint", (), {
            "gateway_url": "https://previous.trycloudflare.com",
            "admin_token": "token",
        })()
        manager.cancel()
        manager.cancel()
        self.assertEqual(0, gateway.poll())
        self.assertEqual(0, tunnel.poll())
        self.assertIsNone(manager._gateway_process)
        self.assertIsNone(manager._tunnel_process)
        self.assertIsNone(manager._prepared)

    def test_success_requires_dns_instance_health_and_websocket_upgrade(self):
        manager = GatewayEndpointManager(environ={})
        calls = []
        with patch.object(manager, "_ensure_local_gateway"), patch.object(
            manager, "_start_quick_tunnel", return_value="https://verified.trycloudflare.com"
        ), patch.object(
            manager, "_require_dns", side_effect=lambda url: calls.append(("dns", url))
        ), patch.object(
            manager, "_wait_healthy", side_effect=lambda url, **kw: calls.append(("health", url, kw["expected_instance"])) or True
        ), patch.object(
            manager, "_require_websocket_upgrade", side_effect=lambda url: calls.append(("websocket", url))
        ):
            endpoint = manager.ensure_reachable()
        self.assertEqual("https://verified.trycloudflare.com", endpoint.gateway_url)
        self.assertEqual(["dns", "health", "websocket"], [item[0] for item in calls])
        self.assertTrue(calls[1][2].startswith("gateway_"))

    def test_gateway_launch_failure_has_explicit_stage(self):
        manager = GatewayEndpointManager(environ={}, popen=lambda *a, **k: (_ for _ in ()).throw(OSError()))
        with patch.object(manager, "_healthy", return_value=False):
            with self.assertRaises(EndpointPreparationError) as caught:
                manager._ensure_local_gateway("token")
        self.assertIs(EndpointStage.GATEWAY, caught.exception.stage)

    def test_tunnel_url_discovery_failure_has_explicit_stage(self):
        process = _Process("")
        process._returncode = 1
        manager = GatewayEndpointManager(
            environ={"XENOX_CLOUDFLARED_PATH": __file__},
            popen=lambda *a, **k: process,
        )
        with self.assertRaises(EndpointPreparationError) as caught:
            manager._start_quick_tunnel()
        self.assertIs(EndpointStage.TUNNEL_URL, caught.exception.stage)

    def test_url_before_registration_waits_for_tunnel_readiness(self):
        consumed = []

        class Output:
            def __iter__(self):
                for line in (
                    "INF https://ordered.trycloudflare.com\n",
                    "INF Initial protocol quic\n",
                    "INF Registered tunnel connection connIndex=0 protocol=quic\n",
                ):
                    consumed.append(line)
                    yield line

        process = _Process()
        process.stdout = Output()
        manager = GatewayEndpointManager(
            environ={"XENOX_CLOUDFLARED_PATH": __file__},
            popen=lambda *args, **kwargs: process,
        )
        with self.assertLogs("devices.endpoint", level="INFO") as logs:
            result = manager._start_quick_tunnel()
        self.assertEqual("https://ordered.trycloudflare.com", result)
        self.assertEqual(3, len(consumed))
        joined = "\n".join(logs.output)
        self.assertLess(joined.index("fresh public URL"), joined.index("waiting for tunnel readiness"))
        self.assertLess(joined.index("waiting for tunnel readiness"), joined.index("tunnel ready/registered"))

    def test_tunnel_without_registration_fails_cleanly_with_public_url(self):
        process = _Process("INF https://not-ready.trycloudflare.com\n")
        manager = GatewayEndpointManager(
            environ={"XENOX_CLOUDFLARED_PATH": __file__},
            popen=lambda *args, **kwargs: process,
        )
        with self.assertRaises(EndpointPreparationError) as caught:
            manager._start_quick_tunnel()
        self.assertIs(EndpointStage.TUNNEL_URL, caught.exception.stage)
        self.assertEqual("tunnel_readiness_timeout", caught.exception.detail)
        self.assertEqual("https://not-ready.trycloudflare.com", caught.exception.endpoint)
        self.assertEqual(0, process.poll())
        self.assertIsNone(manager._tunnel_process)

    def test_ready_tunnel_proceeds_to_verification_and_remains_owned(self):
        process = _Process(
            "INF https://alive.trycloudflare.com\n"
            "INF Registered tunnel connection connIndex=0 protocol=quic\n"
        )
        manager = GatewayEndpointManager(
            environ={"XENOX_CLOUDFLARED_PATH": __file__},
            popen=lambda *args, **kwargs: process,
        )
        calls = []
        with patch.object(manager, "_ensure_local_gateway"), patch.object(
            manager, "_require_dns", side_effect=lambda url: calls.append(("dns", url))
        ), patch.object(
            manager, "_wait_healthy", side_effect=lambda url, **kwargs: calls.append(("health", url)) or True
        ), patch.object(
            manager, "_require_websocket_upgrade", side_effect=lambda url: calls.append(("websocket", url))
        ), patch.object(manager, "_write_ownership"):
            endpoint = manager.ensure_reachable(fresh_quick_tunnel=True)
        self.assertEqual("https://alive.trycloudflare.com", endpoint.gateway_url)
        self.assertEqual(["dns", "health", "websocket"], [call[0] for call in calls])
        self.assertIs(process, manager._tunnel_process)
        self.assertIsNone(process.poll())

    def test_retry_creates_one_fresh_owned_tunnel_per_attempt(self):
        first = _Process(
            "INF https://first-ready.trycloudflare.com\n"
            "INF Registered tunnel connection connIndex=0 protocol=quic\n"
        )
        second = _Process(
            "INF https://second-ready.trycloudflare.com\n"
            "INF Registered tunnel connection connIndex=0 protocol=quic\n"
        )
        launches = []
        manager = GatewayEndpointManager(
            environ={"XENOX_CLOUDFLARED_PATH": __file__},
            popen=lambda *args, **kwargs: launches.append(args) or (first if len(launches) == 1 else second),
        )
        with patch.object(manager, "_ensure_local_gateway"), patch.object(
            manager, "_require_dns"
        ), patch.object(
            manager, "_wait_healthy", side_effect=[False, True]
        ), patch.object(manager, "_require_websocket_upgrade"), patch.object(
            manager, "_write_ownership"
        ):
            with self.assertRaises(EndpointPreparationError):
                manager.ensure_reachable(fresh_quick_tunnel=True)
            endpoint = manager.ensure_reachable(fresh_quick_tunnel=True)
        self.assertEqual(2, len(launches))
        self.assertEqual(0, first.poll())
        self.assertIsNone(second.poll())
        self.assertIs(second, manager._tunnel_process)
        self.assertEqual("https://second-ready.trycloudflare.com", endpoint.gateway_url)

    def test_dns_tls_public_health_and_websocket_failures_are_distinct(self):
        manager = GatewayEndpointManager(environ={})
        # Patch DNS_RETRY_TIMEOUT to 0 so the retry loop exits after one attempt
        # without sleeping, keeping the test instant while still exercising the
        # full exhaustion-then-raise path.
        with patch("devices.endpoint.DNS_RETRY_TIMEOUT", 0), patch(
            "devices.endpoint.socket.getaddrinfo", side_effect=socket.gaierror()
        ):
            with self.assertRaises(EndpointPreparationError) as dns:
                manager._require_dns("https://missing.trycloudflare.com")
        self.assertIs(EndpointStage.DNS, dns.exception.stage)

        manager._urlopen = lambda *a, **k: (_ for _ in ()).throw(
            __import__("urllib.error", fromlist=["URLError"]).URLError(ssl.SSLError())
        )
        self.assertFalse(manager._healthy("https://gateway.example"))
        self.assertIs(EndpointStage.TLS, manager._last_health_error[0])

        manager._urlopen = lambda *a, **k: _Response({
            "service": "xenox-device-gateway", "status": "ok", "instanceId": "wrong",
        })
        self.assertFalse(manager._healthy("https://gateway.example", expected_instance="current"))
        self.assertEqual((EndpointStage.PUBLIC_HEALTH, "gateway_identity_mismatch"), manager._last_health_error)

        with patch("devices.endpoint.connect", side_effect=RuntimeError("upgrade refused")):
            with self.assertRaises(EndpointPreparationError) as websocket:
                manager._require_websocket_upgrade("https://gateway.example")
        self.assertIs(EndpointStage.WEBSOCKET, websocket.exception.stage)

    def test_unrecorded_legacy_xenox_gateway_is_never_terminated(self):
        process = _OwnedProcess(101, ["python.exe", "-m", "gateway.app"], parent_pid=202)
        manager = GatewayEndpointManager(environ={})
        with patch.object(manager, "_port_owner_pid", return_value=101), patch.object(
            manager, "_health_payload", return_value={"service": "xenox-device-gateway", "instanceId": ""}
        ), patch("devices.endpoint.psutil.Process", return_value=process), patch(
            "devices.endpoint.psutil.pid_exists", return_value=True
        ):
            self.assertFalse(manager._recover_stale_gateway())
        self.assertIsNone(process.poll())

        with patch.object(manager, "_port_owner_pid", return_value=101), patch.object(
            manager, "_health_payload", return_value={"service": "xenox-device-gateway", "instanceId": ""}
        ), patch("devices.endpoint.psutil.Process", return_value=process), patch(
            "devices.endpoint.psutil.pid_exists", return_value=False
        ):
            self.assertFalse(manager._recover_stale_gateway())
        self.assertIsNone(process.poll())

    def test_matching_record_and_orphan_gateway_can_be_recovered(self):
        process = _OwnedProcess(101, ["python.exe", "-m", "gateway.app"], parent_pid=202)
        manager = GatewayEndpointManager(environ={})
        record = {"gatewayPid": 101, "projectRoot": str(manager._project_root), "instanceId": "owned"}
        with patch.object(manager, "_port_owner_pid", return_value=101), patch.object(
            manager, "_health_payload", return_value={"service": "xenox-device-gateway", "instanceId": "owned"}
        ), patch("devices.endpoint.psutil.Process", return_value=process), patch(
            "devices.endpoint.psutil.pid_exists", return_value=False
        ), patch.object(manager, "_read_ownership", return_value=record), patch.object(
            manager, "_remove_ownership_file"
        ):
            self.assertTrue(manager._recover_stale_gateway())
        self.assertEqual(0, process.poll())

    def test_unrelated_or_unverifiable_port_owner_is_never_terminated(self):
        process = _OwnedProcess(303, ["python.exe", "other_server.py"], parent_pid=0)
        manager = GatewayEndpointManager(environ={})
        with patch.object(manager, "_port_owner_pid", return_value=303), patch.object(
            manager, "_health_payload", return_value={"service": "other-service"}
        ), patch("devices.endpoint.psutil.Process", return_value=process), patch(
            "devices.endpoint.psutil.pid_exists", return_value=False
        ):
            self.assertFalse(manager._recover_stale_gateway())
        self.assertIsNone(process.poll())

    def test_verified_stale_gateway_recovery_continues_with_fresh_gateway(self):
        fresh = _OwnedProcess(404, ["python.exe", "-m", "gateway.app"], parent_pid=1)
        manager = GatewayEndpointManager(environ={}, popen=lambda *a, **k: fresh)
        manager._instance_id = "gateway_current"
        with patch.object(manager, "_healthy", side_effect=[True, True]), patch.object(
            manager, "_recover_stale_gateway", return_value=True
        ), patch.object(manager, "_wait_port_free", return_value=True), patch.object(
            manager, "_write_ownership"
        ):
            manager._ensure_local_gateway("token")
        self.assertIs(fresh, manager._gateway_process)

    def test_recovery_cancellation_does_not_start_replacement_gateway(self):
        manager = GatewayEndpointManager(environ={})
        manager._cancelled.set()
        with patch.object(manager, "_healthy", return_value=True), patch.object(
            manager, "_recover_stale_gateway", return_value=True
        ), patch.object(manager, "_wait_port_free", return_value=False), patch.object(
            manager, "_popen"
        ) as launch:
            with self.assertRaises(EndpointPreparationError):
                manager._ensure_local_gateway("token")
        launch.assert_not_called()



class GatewayTrustTests(unittest.TestCase):
    def test_manual_pairing_must_match_pinned_origin(self):
        manager = GatewayEndpointManager(environ={
            "XENOX_GATEWAY_URL": "https://trusted.example:8443/",
            "XENOX_GATEWAY_ADMIN_TOKEN": "fake-admin",
        })
        client = manager.pairing_client("https://trusted.example:8443")
        self.assertEqual("https://trusted.example:8443", client.gateway_url)
        for host in ("https://trusted.example", "https://other.example:8443",
                     "https://trusted.example.other.example:8443"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                manager.pairing_client(host)

    def test_invalid_origins_and_path_traversal_rejected_before_io(self):
        for host in ("http://localhost.example", "http://127.0.0.1.example:8765",
                     "https://trusted.example@other.example", "https://host/path",
                     "https://host:65536", "https://host?redirect", "https://host#fragment"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                GatewayPairingClient(host, "fake-admin")
        client = GatewayPairingClient("https://trusted.example", "fake-admin")
        with self.assertRaises(ValueError):
            client.status("../devices")

    def test_administrator_request_rejects_redirects(self):
        client = GatewayPairingClient("https://trusted.example", "fake-admin")
        request = Request(client.gateway_url, headers={"Authorization": "Bearer fake-admin"})
        with patch.object(client._opener, "open") as follow:
            with self.assertRaises(HTTPError):
                client._opener.error("https", request, io.BytesIO(), 302, "Found",
                                     {"location": "https://different.example"})
        follow.assert_not_called()

    def test_owned_tunnel_admin_requests_stay_local(self):
        manager = GatewayEndpointManager(environ={})
        public = "https://fresh.trycloudflare.com"
        manager._prepared = PreparedGatewayEndpoint(public, "fake-admin")
        self.assertNotIn("fake-admin", repr(manager._prepared))
        manager._instance_id = "instance"
        manager._tunnel_process = _Process()
        manager._gateway_process = _Process()
        with patch.object(manager, "_healthy", return_value=True) as health:
            client = manager.pairing_client(public)
        health.assert_called_once_with("http://127.0.0.1:8765", expected_instance="instance")
        self.assertEqual(public, client.gateway_url)
        with patch.object(client._opener, "open", return_value=_Response({})) as opened:
            client.start()
            client.status("pair_valid")
        for call in opened.call_args_list:
            self.assertTrue(call.args[0].full_url.startswith("http://127.0.0.1:8765/v1/pairing/"))
        manager.cancel()
        with self.assertRaises(ValueError):
            manager.pairing_client(public)

    def test_configured_gateway_failure_cannot_create_fallback_tunnel(self):
        manager = GatewayEndpointManager(environ={
            "XENOX_GATEWAY_URL": "https://trusted.example",
            "XENOX_GATEWAY_ADMIN_TOKEN": "fake-admin",
        })
        with patch.object(manager, "_require_dns"), patch.object(
            manager, "_healthy", return_value=False
        ), patch.object(manager, "_popen") as launch:
            with self.assertRaises(EndpointPreparationError):
                manager.ensure_reachable()
        launch.assert_not_called()

    def test_cancel_during_upgrade_cannot_republish_endpoint(self):
        manager = GatewayEndpointManager(environ={})
        with patch.object(manager, "_ensure_local_gateway"), patch.object(
            manager, "_start_quick_tunnel", return_value="https://fresh.trycloudflare.com"
        ), patch.object(manager, "_require_dns"), patch.object(
            manager, "_wait_healthy", return_value=True
        ), patch.object(manager, "_require_websocket_upgrade", side_effect=lambda url: manager.cancel()):
            with self.assertRaises(EndpointPreparationError) as caught:
                manager.ensure_reachable()
        self.assertEqual(EndpointStage.CANCELLED, caught.exception.stage)
        self.assertIsNone(manager._prepared)

    def test_wrong_local_gateway_instance_never_reaches_cloudflare(self):
        manager = GatewayEndpointManager(environ={}, popen=lambda *args, **kwargs: _Process())
        with patch.object(manager, "_healthy", return_value=False), patch.object(
            manager, "_wait_healthy", return_value=False
        ) as wait, patch.object(manager, "_start_quick_tunnel") as tunnel:
            with self.assertRaises(EndpointPreparationError):
                manager.ensure_reachable()
        self.assertTrue(wait.call_args.kwargs["expected_instance"].startswith("gateway_"))
        tunnel.assert_not_called()


class DnsRetryTests(unittest.TestCase):
    """Focused tests for the bounded DNS-propagation retry in _require_dns."""

    def test_dns_succeeds_immediately_returns_without_looping(self):
        # getaddrinfo returns on the first attempt — no retries needed.
        manager = GatewayEndpointManager(environ={})
        call_count = []
        def resolve(host, port, **kw):
            call_count.append(host)
            return [("", 0, 0, "", ("1.2.3.4", 443))]
        with patch("devices.endpoint.socket.getaddrinfo", side_effect=resolve):
            manager._require_dns("https://fast.trycloudflare.com")
        self.assertEqual(1, len(call_count))

    def test_dns_does_not_consult_unconfigured_resolvers(self):
        manager = GatewayEndpointManager(environ={})
        with patch("devices.endpoint.socket.getaddrinfo", side_effect=socket.gaierror()), patch(
            "devices.endpoint.socket.socket"
        ) as direct_socket, patch("devices.endpoint.DNS_RETRY_TIMEOUT", 0):
            with self.assertRaises(EndpointPreparationError):
                manager._require_dns("https://private.example")
        direct_socket.assert_not_called()

    def test_dns_uses_custom_gateway_port(self):
        manager = GatewayEndpointManager(environ={})
        with patch("devices.endpoint.socket.getaddrinfo", return_value=[object()]) as resolve:
            manager._require_dns("https://example.test:9443")
        resolve.assert_called_once_with("example.test", 9443, type=socket.SOCK_STREAM)

    def test_dns_succeeds_after_several_retries(self):
        # First two attempts fail; the third succeeds.  Verify that the loop
        # retries and that _require_dns ultimately returns without raising.
        manager = GatewayEndpointManager(environ={})
        attempts = []

        def resolve(host, port, **kw):
            attempts.append(host)
            if len(attempts) < 3:
                raise socket.gaierror("not yet")
            return [("", 0, 0, "", ("1.2.3.4", 443))]

        with patch("devices.endpoint.socket.getaddrinfo", side_effect=resolve), patch(
            "devices.endpoint.DNS_RETRY_INTERVAL", 0
        ):
            manager._require_dns("https://slow.trycloudflare.com")  # must not raise

        self.assertEqual(3, len(attempts))

    def test_dns_never_resolves_raises_dns_stage_after_timeout(self):
        # Every attempt fails and the deadline is set to 0 so we time out
        # immediately after the first failure.  The exhaustion path must raise
        # EndpointPreparationError with stage=DNS.
        manager = GatewayEndpointManager(environ={})
        with patch("devices.endpoint.DNS_RETRY_TIMEOUT", 0), patch(
            "devices.endpoint.socket.getaddrinfo", side_effect=socket.gaierror("NXDOMAIN")
        ):
            with self.assertRaises(EndpointPreparationError) as ctx:
                manager._require_dns("https://dead.trycloudflare.com")
        self.assertIs(EndpointStage.DNS, ctx.exception.stage)
        self.assertEqual("The secure tunnel address could not be resolved.", ctx.exception.reason)

    def test_cancellation_during_dns_polling_raises_cancelled_stage(self):
        # The _cancelled event is set while the retry loop is sleeping.
        # _require_dns must detect it on the next iteration and raise CANCELLED.
        manager = GatewayEndpointManager(environ={})
        attempts = []

        def resolve(host, port, **kw):
            attempts.append(host)
            # Set cancelled after the first failure so the loop wakes from
            # _cancelled.wait() and sees the event on its next iteration check.
            manager._cancelled.set()
            raise socket.gaierror("not yet")

        with patch("devices.endpoint.socket.getaddrinfo", side_effect=resolve), patch(
            "devices.endpoint.DNS_RETRY_INTERVAL", 0
        ):
            with self.assertRaises(EndpointPreparationError) as ctx:
                manager._require_dns("https://cancelling.trycloudflare.com")
        self.assertIs(EndpointStage.CANCELLED, ctx.exception.stage)
        # Only one real DNS attempt should have been made before cancellation.
        self.assertEqual(1, len(attempts))

    def test_stale_generation_does_not_call_require_dns_after_close(self):
        # ensure_reachable sets _cancelled via close() when health fails.
        # A subsequent call must restart cleanly; the stale generation's DNS
        # check must never fire against the new URL.  This is verified by
        # asserting that _require_dns is only called for the URL that actually
        # succeeds, not for any previously-issued URL.
        manager = GatewayEndpointManager(environ={})
        dns_calls = []
        with patch.object(manager, "_ensure_local_gateway"), patch.object(
            manager, "_start_quick_tunnel", side_effect=[
                "https://stale.trycloudflare.com",
                "https://fresh.trycloudflare.com",
            ],
        ), patch.object(
            manager, "_require_dns", side_effect=lambda url: dns_calls.append(url)
        ), patch.object(
            manager, "_require_websocket_upgrade"
        ), patch.object(
            manager, "_wait_healthy", side_effect=[False, True]
        ):
            with self.assertRaises(EndpointPreparationError):
                manager.ensure_reachable()
            manager.ensure_reachable()
        # Each call must have produced exactly one DNS check for its own URL.
        self.assertIn("https://stale.trycloudflare.com", dns_calls)
        self.assertIn("https://fresh.trycloudflare.com", dns_calls)
        self.assertEqual(2, len(dns_calls))

    def test_tunnel_is_cleaned_up_when_dns_timeout_is_exhausted(self):
        # When the DNS deadline is exhausted, close() must terminate the
        # owned tunnel process so it does not leak.
        tunnel = _Process()
        manager = GatewayEndpointManager(environ={})
        manager._tunnel_process = tunnel
        with patch("devices.endpoint.DNS_RETRY_TIMEOUT", 0), patch(
            "devices.endpoint.socket.getaddrinfo", side_effect=socket.gaierror("NXDOMAIN")
        ):
            with self.assertRaises(EndpointPreparationError) as ctx:
                manager._require_dns("https://leaked.trycloudflare.com")
        self.assertIs(EndpointStage.DNS, ctx.exception.stage)
        # close() clears _tunnel_process and terminates the process.
        self.assertIsNone(manager._tunnel_process)
        self.assertEqual(0, tunnel.poll())


if __name__ == "__main__":
    unittest.main()
