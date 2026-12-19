"""Small self-hosted gateway pairing client for the desktop approval step."""

from __future__ import annotations

import json
import os
import re
import urllib.request
from urllib.parse import urlsplit
from collections.abc import Mapping

from .repository import DeviceRepository, GatewayDeviceRecord


def resolve_gateway_url(
    explicit: str = "",
    *,
    environ: Mapping[str, str] | None = None,
    repository: DeviceRepository | None = None,
) -> str:
    """Resolve the normal pairing gateway without exposing configuration UI.

    Explicit advanced input wins, followed by the documented environment
    setting, then the most recently stored paired-device gateway.  Returning an
    empty string lets the UI offer advanced setup without inventing an address.
    """
    candidate = explicit.strip()
    if candidate:
        return candidate.rstrip("/")
    environment = os.environ if environ is None else environ
    candidate = str(environment.get("XENOX_GATEWAY_URL", "")).strip()
    if candidate:
        return candidate.rstrip("/")
    records = (repository or DeviceRepository()).list()
    for record in reversed(records):
        candidate = record.gateway_url.strip()
        if candidate:
            return candidate.rstrip("/")
    return ""


def gateway_origin(value: str, *, allow_local: bool = False) -> str:
    """Accept one exact origin. Never accept credentials, escapes or URL routes."""
    if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/?", value):
        raise ValueError("a gateway origin without a path or credentials is required")
    parts = urlsplit(value)
    host = parts.hostname
    if not host or parts.port == 0 or len(host) > 253 or any(
        not label or len(label) > 63 or label.startswith("-") or label.endswith("-")
        for label in host.split(".")
    ):
        raise ValueError("invalid gateway origin")
    if parts.scheme != "https" and not (allow_local and host in {"127.0.0.1", "localhost"}):
        raise ValueError("pairing requires HTTPS except on loopback")
    return value.rstrip("/").lower()


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def gateway_opener(origin: str):
    handlers = [_RejectRedirects()]
    if urlsplit(origin).hostname in {"127.0.0.1", "localhost"}:
        # Loopback admin credentials must never pass through a configured proxy.
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


class GatewayPairingClient:
    def __init__(self, gateway_url: str, admin_token: str, repository=None, *, admin_origin=None):
        self.gateway_url = gateway_origin(gateway_url, allow_local=True)
        self._admin_origin = gateway_origin(admin_origin or self.gateway_url, allow_local=True)
        if not admin_token or not admin_token.strip():
            raise ValueError("pairing requires an administrator credential")
        self._opener = gateway_opener(self._admin_origin)
        self.admin_token = admin_token
        self.repository = repository or DeviceRepository()

    def start(self) -> dict:
        return self._post("/v1/pairing/start", {}, admin=True)

    def approve(self, pairing_id: str) -> GatewayDeviceRecord:
        result = self._post("/v1/pairing/approve", {"pairingId": pairing_id}, admin=True)
        record = GatewayDeviceRecord(
            device_id=result["deviceId"],
            name=result["deviceName"],
            gateway_url=self.gateway_url,
            desktop_token=result["desktopToken"],
            capabilities=tuple(result.get("capabilities", ("device.ping",))),
        )
        self.repository.save(record)
        return record

    def status(self, pairing_id: str) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", pairing_id):
            raise ValueError("invalid pairing identifier")
        request = urllib.request.Request(
            self._admin_origin + f"/v1/pairing/{pairing_id}",
            headers={"Authorization": f"Bearer {self.admin_token}"},
        )
        with self._opener.open(request, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))

    def revoke(self, device_id: str) -> None:
        self._post("/v1/devices/revoke", {"deviceId": device_id}, admin=True)
        self.repository.remove(device_id)

    def _post(self, path: str, data: dict, *, admin: bool) -> dict:
        headers = {"Content-Type": "application/json"}
        if admin:
            headers["Authorization"] = f"Bearer {self.admin_token}"
        request = urllib.request.Request(
            self._admin_origin + path,
            data=json.dumps(data).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with self._opener.open(request, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))


def _main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Pair XenoX Desktop with an Android agent")
    parser.add_argument("command", choices=("start", "status", "approve", "revoke"))
    parser.add_argument("--gateway", required=True)
    parser.add_argument("--pairing-id")
    parser.add_argument("--device-id")
    args = parser.parse_args()
    token = os.getenv("XENOX_GATEWAY_ADMIN_TOKEN", "")
    if not token:
        parser.error("set XENOX_GATEWAY_ADMIN_TOKEN; tokens are not accepted on the command line")
    client = GatewayPairingClient(args.gateway, token)
    if args.command == "start":
        print(json.dumps(client.start(), indent=2))
    elif args.command == "status":
        if not args.pairing_id:
            parser.error("--pairing-id is required")
        print(json.dumps(client.status(args.pairing_id), indent=2))
    elif args.command == "approve":
        if not args.pairing_id:
            parser.error("--pairing-id is required")
        record = client.approve(args.pairing_id)
        print(json.dumps({
            "approved": True,
            "deviceId": record.device_id,
            "deviceName": record.name,
            "gatewayUrl": record.gateway_url,
            "storedIn": str(client.repository.path),
        }, indent=2))
    else:
        if not args.device_id:
            parser.error("--device-id is required")
        client.revoke(args.device_id)
        print(json.dumps({"revoked": True, "deviceId": args.device_id}))


if __name__ == "__main__":
    _main()
