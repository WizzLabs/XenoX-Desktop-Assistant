"""Established cryptographic primitives used by gateway pairing and auth."""

from __future__ import annotations

import base64
import hashlib

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

ALGORITHM = "ec-p256-sha256"


def secret_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def decode_b64(value: str) -> bytes:
    return base64.b64decode(value, validate=True)


def encode_b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def pairing_claim_bytes(pairing_id: str, device_id: str, public_key_b64: str) -> bytes:
    return f"xenox-pair-v1\n{pairing_id}\n{device_id}\n{public_key_b64}".encode("utf-8")


def auth_challenge_bytes(device_id: str, challenge_b64: str) -> bytes:
    return f"xenox-auth-v1\n{device_id}\n{challenge_b64}".encode("utf-8")


def device_id_from_public_key(public_key_b64: str) -> str:
    return "android_" + hashlib.sha256(decode_b64(public_key_b64)).hexdigest()[:24]


def verify_p256(public_key_b64: str, signature_b64: str, message: bytes) -> bool:
    try:
        key = serialization.load_der_public_key(decode_b64(public_key_b64))
        if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(
            key.curve, ec.SECP256R1
        ):
            return False
        key.verify(decode_b64(signature_b64), message, ec.ECDSA(hashes.SHA256()))
        return True
    except (ValueError, TypeError, InvalidSignature):
        return False
