"""QR bootstrap data for the existing gateway pairing flow.

The QR code is deliberately not an authentication credential.  It conveys the
short-lived pairing request created by the administrator-authenticated gateway;
the Android agent still proves possession of its Android Keystore key when it
claims the request and again when it opens the device WebSocket.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import urlsplit


QR_PAIRING_VERSION = 1


@dataclass(frozen=True)
class QrPairingPayload:
    """The only values Android needs to make its existing pairing claim."""

    gateway_url: str
    pairing_id: str
    code: str


def encode_qr_pairing_payload(gateway_url: str, pairing: Mapping[str, object]) -> str:
    """Serialize an existing gateway pairing response for a QR code.

    Only a production HTTPS gateway can be placed in a phone-facing QR code.
    This intentionally does not carry any desktop token, administrator secret,
    provider credential, or Android identity material.
    """
    payload = QrPairingPayload(
        gateway_url=_validate_gateway_url(gateway_url),
        pairing_id=_require_text(pairing.get("pairingId"), "pairingId"),
        code=_require_text(pairing.get("code"), "code"),
    )
    return json.dumps(
        {
            "version": QR_PAIRING_VERSION,
            "gatewayUrl": payload.gateway_url,
            "pairingId": payload.pairing_id,
            "code": payload.code,
        },
        separators=(",", ":"),
        sort_keys=True,
    )


def decode_qr_pairing_payload(raw: str) -> QrPairingPayload:
    """Decode the intentionally small QR bootstrap document for tests/tools."""
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("QR pairing payload must be JSON") from exc
    if not isinstance(value, dict) or value.get("version") != QR_PAIRING_VERSION:
        raise ValueError("unsupported QR pairing payload")
    return QrPairingPayload(
        gateway_url=_validate_gateway_url(value.get("gatewayUrl")),
        pairing_id=_require_text(value.get("pairingId"), "pairingId"),
        code=_require_text(value.get("code"), "code"),
    )


def _validate_gateway_url(value: object) -> str:
    url = _require_text(value, "gatewayUrl").rstrip("/")
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("QR pairing requires an HTTPS gateway URL")
    if parsed.path or parsed.query or parsed.fragment:
        raise ValueError("gateway URL must not include a path, query, or fragment")
    return url


def _require_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is required")
    return value.strip()
