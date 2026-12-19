"""FastAPI gateway: authenticated routing only, with no AI or capability execution."""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from collections import deque
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from devices.protocol import (
    DeviceCommand,
    DeviceEvent,
    DeviceResponse,
    ProtocolValidationError,
    validate_message_timestamp,
)

from .hub import GatewayHub
from .security import (
    ALGORITHM,
    auth_challenge_bytes,
    encode_b64,
    device_id_from_public_key,
    pairing_claim_bytes,
    verify_p256,
)
from .store import GatewayStore

MAX_MESSAGE_BYTES = 64 * 1024
PAIRING_TTL_MS = 10 * 60_000
_DEVICE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{2,127}$")


class PairingClaim(BaseModel):
    pairingId: str = Field(min_length=12, max_length=128)
    code: str = Field(min_length=6, max_length=32)
    deviceId: str = Field(min_length=3, max_length=128)
    deviceName: str = Field(min_length=1, max_length=120)
    publicKey: str = Field(min_length=32, max_length=4096)
    algorithm: str
    signature: str = Field(min_length=32, max_length=4096)


class PairingApproval(BaseModel):
    pairingId: str = Field(min_length=12, max_length=128)


class RevokeRequest(BaseModel):
    deviceId: str = Field(min_length=3, max_length=128)


def create_app(
    *,
    store: GatewayStore | None = None,
    hub: GatewayHub | None = None,
    admin_token: str | None = None,
    clock_ms=None,
) -> FastAPI:
    clock = clock_ms or (lambda: time.time_ns() // 1_000_000)
    trust = store or GatewayStore(os.getenv("XENOX_GATEWAY_DB", "gateway/xenox-gateway.db"))
    relay = hub or GatewayHub(clock_ms=clock)
    expected_admin = admin_token or os.getenv("XENOX_GATEWAY_ADMIN_TOKEN", "")
    app = FastAPI(title="XenoX Device Gateway", docs_url=None, redoc_url=None)
    app.state.store = trust
    app.state.hub = relay

    def require_admin(authorization: str | None = Header(default=None)) -> None:
        supplied = _bearer(authorization)
        if not expected_admin or not supplied or not secrets.compare_digest(supplied, expected_admin):
            raise HTTPException(401, "administrator authentication required")

    @app.get("/health")
    async def health():
        return {
            "service": "xenox-device-gateway", "status": "ok", "protocolVersion": 1,
            "instanceId": os.getenv("XENOX_GATEWAY_INSTANCE_ID", ""),
        }

    @app.post("/v1/pairing/start", dependencies=[Depends(require_admin)])
    async def start_pairing():
        pairing_id = "pair_" + secrets.token_urlsafe(24)
        code = f"{secrets.randbelow(100_000_000):08d}"
        expires_at = clock() + PAIRING_TTL_MS
        trust.create_pairing(pairing_id, code, expires_at)
        return {"pairingId": pairing_id, "code": code, "expiresAt": expires_at}

    @app.post("/v1/pairing/claim")
    async def claim_pairing(claim: PairingClaim):
        try:
            derived_device_id = device_id_from_public_key(claim.publicKey)
        except (ValueError, TypeError):
            raise HTTPException(400, "public key is not valid base64") from None
        if (
            claim.algorithm != ALGORITHM
            or not _DEVICE_ID.fullmatch(claim.deviceId)
            or claim.deviceId != derived_device_id
        ):
            raise HTTPException(400, "unsupported identity or invalid device ID")
        signed = pairing_claim_bytes(claim.pairingId, claim.deviceId, claim.publicKey)
        if not verify_p256(claim.publicKey, claim.signature, signed):
            raise HTTPException(401, "identity proof failed")
        if not trust.claim_pairing(
            claim.pairingId, claim.code, claim.deviceId, claim.deviceName,
            claim.publicKey, claim.algorithm, clock(),
        ):
            raise HTTPException(400, "pairing request is invalid, expired, or already used")
        return {"status": "awaiting_approval", "deviceId": claim.deviceId}

    @app.post("/v1/pairing/approve", dependencies=[Depends(require_admin)])
    async def approve_pairing(approval: PairingApproval):
        desktop_token = secrets.token_urlsafe(48)
        device = trust.approve_pairing(approval.pairingId, desktop_token, clock())
        if device is None:
            raise HTTPException(400, "pairing claim is invalid, expired, or not claimed")
        return {
            "status": "approved", "deviceId": device.device_id,
            "deviceName": device.name, "desktopToken": desktop_token,
            "capabilities": sorted(trust.capabilities_for_device(device.device_id)),
        }

    @app.get("/v1/pairing/{pairing_id}", dependencies=[Depends(require_admin)])
    async def pairing_status(pairing_id: str):
        result = trust.pairing_status(pairing_id, clock())
        if result is None:
            raise HTTPException(404, "pairing request not found")
        return result

    @app.post("/v1/devices/revoke", dependencies=[Depends(require_admin)])
    async def revoke_device(request: RevokeRequest):
        if not trust.revoke(request.deviceId):
            raise HTTPException(404, "device not found")
        await relay.disconnect_device(request.deviceId)
        return {"revoked": True, "deviceId": request.deviceId}

    @app.websocket("/v1/ws/device")
    async def device_socket(websocket: WebSocket):
        await websocket.accept()
        device_id = ""
        authenticated = False
        budget = _MessageBudget()
        try:
            begin = await _receive_json(websocket, budget)
            if begin.get("kind") != "auth.begin" or begin.get("role") != "device":
                await websocket.close(4401, "device authentication required")
                return
            device_id = str(begin.get("deviceId", ""))
            device = trust.get_device(device_id)
            if device is None or device.revoked:
                await websocket.close(4403, "device is not trusted")
                return
            challenge = encode_b64(secrets.token_bytes(32))
            await websocket.send_json({"kind": "auth.challenge", "challenge": challenge})
            proof = await _receive_json(websocket, budget)
            if proof.get("kind") != "auth.proof" or not verify_p256(
                device.public_key,
                str(proof.get("signature", "")),
                auth_challenge_bytes(device_id, challenge),
            ):
                await websocket.close(4403, "identity proof failed")
                return
            authenticated = True
            await relay.register_device(device_id, websocket)
            await websocket.send_json({"kind": "auth.ok", "deviceId": device_id})
            while True:
                frame = await _receive_json(websocket, budget)
                if frame.get("kind") == "response":
                    response = DeviceResponse.from_dict(frame.get("message", {}))
                    await relay.route_response(device_id, response)
                elif frame.get("kind") == "event":
                    event = DeviceEvent.from_dict(frame.get("message", {}))
                    if event.device_id != device_id:
                        raise ProtocolValidationError("wrong_device", "event identity mismatch")
                    validate_message_timestamp(event.timestamp, now_ms=clock())
                    await relay.route_event(event)
                else:
                    raise ProtocolValidationError("invalid_message", "unsupported device frame")
        except (WebSocketDisconnect, RuntimeError):
            pass
        except (ProtocolValidationError, ValueError, TypeError, json.JSONDecodeError):
            if websocket.client_state.name == "CONNECTED":
                await websocket.close(4400, "invalid protocol message")
        finally:
            if authenticated:
                await relay.unregister_device(device_id, websocket)

    @app.websocket("/v1/ws/desktop")
    async def desktop_socket(websocket: WebSocket):
        token = _bearer(websocket.headers.get("authorization"))
        device = trust.device_for_token(token or "") if token else None
        if device is None or device.revoked:
            await websocket.close(4403, "desktop authentication failed")
            return
        await websocket.accept()
        await websocket.send_json({"kind": "auth.ok", "deviceId": device.device_id})
        if not await relay.register_desktop(device.device_id, websocket):
            await websocket.close(4429, "desktop connection limit reached")
            return
        budget = _MessageBudget()
        try:
            while True:
                frame = await _receive_json(websocket, budget)
                if frame.get("kind") != "command":
                    raise ProtocolValidationError("invalid_message", "desktop may only send commands")
                raw_command = frame.get("message", {})
                try:
                    command = DeviceCommand.from_dict(raw_command)
                    validate_message_timestamp(command.timestamp, now_ms=clock())
                except ProtocolValidationError as exc:
                    command_id = raw_command.get("id") if isinstance(raw_command, dict) else None
                    try:
                        response = DeviceResponse.fail(
                            command_id, exc.code, str(exc), details={"field": exc.field_name}
                        )
                    except ProtocolValidationError:
                        raise exc
                    await websocket.send_json({"kind": "response", "message": response.to_dict()})
                    continue
                if command.device_id != device.device_id:
                    response = DeviceResponse.fail(
                        command.id, "wrong_device", "desktop token is not authorized for target device"
                    )
                    await websocket.send_json({"kind": "response", "message": response.to_dict()})
                    continue
                if not trust.is_capability_authorized(device.device_id, command.type):
                    response = DeviceResponse.fail(
                        command.id,
                        "permission_denied",
                        "capability is not granted for this device",
                        details={"capability": command.type},
                    )
                    await websocket.send_json({"kind": "response", "message": response.to_dict()})
                    continue
                await relay.route_command(command, websocket)
        except (WebSocketDisconnect, RuntimeError):
            pass
        except (ProtocolValidationError, ValueError, TypeError, json.JSONDecodeError):
            if websocket.client_state.name == "CONNECTED":
                await websocket.close(4400, "invalid protocol message")
        finally:
            await relay.unregister_desktop(device.device_id, websocket)

    return app


class _MessageBudget:
    def __init__(self, limit: int = 120, window_seconds: float = 60.0):
        self.limit = limit
        self.window_seconds = window_seconds
        self.timestamps = deque()

    def consume(self) -> bool:
        now = time.monotonic()
        while self.timestamps and self.timestamps[0] <= now - self.window_seconds:
            self.timestamps.popleft()
        if len(self.timestamps) >= self.limit:
            return False
        self.timestamps.append(now)
        return True


async def _receive_json(websocket: WebSocket, budget: _MessageBudget) -> dict:
    if not budget.consume():
        raise ProtocolValidationError("rate_limited", "connection message rate exceeded")
    raw = await websocket.receive_text()
    if len(raw.encode("utf-8")) > MAX_MESSAGE_BYTES:
        raise ProtocolValidationError("message_too_large", "message exceeds gateway limit")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ProtocolValidationError("invalid_message", "message must be an object")
    return value


def _bearer(value: str | None) -> str | None:
    if not value or not value.lower().startswith("bearer "):
        return None
    token = value[7:].strip()
    return token or None


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        create_app(),
        host=os.getenv("XENOX_GATEWAY_HOST", "127.0.0.1"),
        port=8765,
        proxy_headers=True,
    )
