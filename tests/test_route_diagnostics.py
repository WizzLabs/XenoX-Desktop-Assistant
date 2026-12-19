import socket
import ssl
import unittest
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from unittest.mock import Mock, patch

from gateway.controller_route import ControllerRoute, check_route, _connector_issue, QUICK


class Diagnostics(unittest.TestCase):
    def test_dns_tls_and_route_errors_are_distinct_without_leaking_details(self):
        origin = "https://mobile.example"
        with patch("gateway.controller_route.gateway_opener") as opener:
            for failure, text in [
                (URLError(socket.gaierror("private")), "resolved"),
                (URLError(ssl.SSLError("private")), "certificate"),
                (HTTPError(origin, 302, "private", {}, None), "redirected"),
                (HTTPError(origin, 403, "private", {}, None), "Host"),
                (HTTPError(origin, 502, "private", {}, None), "8766"),
                (HTTPError(origin, 530, "private", {}, None), "connector"),
            ]:
                opener.return_value.open.side_effect = failure
                reason = check_route(origin, "id")
                self.assertIn(text, reason)
                self.assertNotIn("private", reason)

    def test_explicit_route_denial_fails_closed(self):
        app = SimpleNamespace(state=SimpleNamespace(instance="test", origin=None))
        route = ControllerRoute("https://mobile.example")
        with patch("gateway.controller_route.check_route", return_value="HTTP 403. Denied") as probe:
            route.prepare(app)
        probe.assert_called_once()
        self.assertIsNone(app.state.origin)
        self.assertFalse(route.ready)
        self.assertTrue(route.stop.is_set())

    def test_cancel_during_check_never_publishes_invite(self):
        app = SimpleNamespace(state=SimpleNamespace(instance="test", origin=None))
        route = ControllerRoute("https://mobile.example")
        def cancel(*args):
            route.close()
            return ""
        with patch("gateway.controller_route.check_route", side_effect=cancel):
            route.prepare(app)
        self.assertFalse(route.ready)
        self.assertIsNone(app.state.origin)

    def test_temporary_hostname_and_sanitized_diagnostic(self):
        self.assertIsNone(QUICK.search("https://name.trycloudflare.com.malicious.test"))
        self.assertEqual(QUICK.search('url="https://short.trycloudflare.com/"').group(),
                         "https://short.trycloudflare.com")
        detail = _connector_issue("failed to dial secret-token")
        self.assertIn("edge", detail)
        self.assertNotIn("secret", detail)

