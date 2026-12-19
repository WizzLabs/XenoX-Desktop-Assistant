"""Opt-in controller. No access to tool dispatch, shell, credentials or audio data."""
import asyncio
import base64
import hashlib
import json
import re
import secrets
import time
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

ROOT = Path(__file__).resolve().parents[1] / "pwa"
ASSETS = {"index.html", "app.js", "controller.js", "style.css", "sw.js",
          "manifest.webmanifest", "icon-192.png", "icon-512.png"}


class OwnerSession:
    """All state transitions and microphone changes run on the Qt thread."""
    def __init__(self, muted, mute, log, clock=time.monotonic):
        self.clock, self.muted, self.mute, self.log = clock, muted, mute, log
        self.code = secrets.token_urlsafe(24)
        self.state = "waiting"
        self.key = None
        self.permissions = []
        self.deadline = clock() + 120

    def revoke(self):
        if self.state == "revoked":
            return
        self.code = self.key = None
        self.state = "revoked"
        self.permissions = []
        self.log("REMOTE: Access closed.")

    def check(self):
        if self.state != "revoked" and self.clock() >= self.deadline:
            self.revoke()
        return self.state

    def approve(self, allow_mute, allow_ask=False):
        if self.check() != "pending":
            return
        self.permissions = ["status", "mute"] if allow_mute else ["status"]
        if allow_ask:
            self.permissions.append("ask")
        self.state = "paired"
        self.deadline = self.clock() + 8 * 3600
        self.log("REMOTE: Approved " + self.key[:16] + " for " + ", ".join(self.permissions))

    def handle(self, key, action, code):
        self.check()
        if action == "pair" and self.state == "waiting" and secrets.compare_digest(self.code, code):
            self.code = None
            self.key = key
            self.state = "pending"
            self.log("REMOTE: Compare phone fingerprint " + key[:16] + " before approving.")
        elif key != self.key or self.state not in {"pending", "paired"}:
            raise PermissionError
        elif action == "revoke":
            self.revoke()
        elif action == "status" and self.state == "pending":
            pass
        elif action in self.permissions:
            self.log("REMOTE: " + key[:16] + " requested " + action)
            if action == "mute" and not self.muted():
                self.mute()
                if not self.muted():
                    raise RuntimeError("Mute was not applied")
        else:
            raise PermissionError
        return {"state": self.state, "permissions": list(self.permissions),
                "expiresIn": max(0, int(self.deadline - self.clock())),
                "muted": self.muted() if self.state == "paired" else None}


def verify(data):
    expected = {"publicKey", "nonce", "action", "code", "signature"}
    if data.get("action") in {"ask","task"}:
        expected.add("question")
    if set(data) != expected:
        raise ValueError
    if not all(isinstance(v, str) and v.isascii() and "\n" not in v for v in data.values()):
        raise ValueError
    action = data["action"]
    if action not in {"pair", "status", "mute", "revoke", "ask", "task", "cancel"} or bool(data["code"]) != (action == "pair"):
        raise ValueError
    der = base64.b64decode(data["publicKey"], validate=True)
    sig = base64.b64decode(data["signature"], validate=True)
    if len(der) != 91 or len(sig) != 64:
        raise ValueError
    key = serialization.load_der_public_key(der)
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError
    message = "\n".join(["xenox-v1", data["nonce"], action, data["publicKey"], data["code"]])
    if action in {"ask","task"}:
        question = base64.b64decode(data["question"], validate=True).decode("utf-8")
        if not question.strip() or len(question.encode()) > 1024:
            raise ValueError
        message += "\n" + data["question"]
    signature = utils.encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
    key.verify(signature, message.encode(), ec.ECDSA(hashes.SHA256()))
    return hashlib.sha256(der).hexdigest()


def controller_app(origin, dispatch, clock=time.monotonic, *, ask=None, lan=None):
    # Dedicated HTTPS hostname, preserved by the tunnel. No forwarded header trust.
    if lan is None and not re.fullmatch(r"https://(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,63}", origin):
        raise ValueError("Set XENOX_CONTROLLER_ORIGIN to a dedicated HTTPS origin.")
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.state.origin = origin
    app.state.instance = secrets.token_urlsafe(32)
    challenges = {}
    issued = []
    questions = []
    asking = asyncio.Lock()

    @app.middleware("http")
    async def boundary(req, call_next):
        if lan is not None:
            import ipaddress
            if (req.url.scheme != "https" or not req.client or
                ipaddress.ip_address(req.client.host) not in lan.network):
                return JSONResponse({}, status_code=403)
        expected = app.state.origin
        if not expected or req.headers.get("host") != expected[8:]:
            return JSONResponse({}, status_code=403)
        if req.method == "POST" and (req.headers.get("origin") != expected or
                                     req.headers.get("content-type") != "application/json"):
            return JSONResponse({}, status_code=403)
        reply = await call_next(req)
        reply.headers["Cache-Control"] = "no-store"
        reply.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
        reply.headers["Referrer-Policy"] = "no-referrer"
        reply.headers["X-Content-Type-Options"] = "nosniff"
        return reply

    @app.get("/control/health")
    async def health():
        return {"instance": app.state.instance}

    @app.get("/pwa/")
    @app.get("/pwa/{asset}")
    async def files(asset: str = "index.html"):
        if asset not in ASSETS:
            raise HTTPException(404)
        mime = "text/javascript" if asset.endswith(".js") else None
        return FileResponse(ROOT / asset, media_type=mime)

    if lan is not None:
        return app

    @app.post("/control/challenge")
    async def challenge():
        now = clock()
        issued[:] = [t for t in issued if t > now - 60]
        if len(issued) >= 40:
            raise HTTPException(429)
        issued.append(now)
        for token, expiry in list(challenges.items()):
            if expiry <= now:
                del challenges[token]
        nonce = secrets.token_urlsafe(32)
        challenges[nonce] = now + 30
        return {"nonce": nonce}

    @app.post("/control/request")
    async def command(req: Request):
        buf = bytearray()
        async for part in req.stream():
            if len(buf) + len(part) > 2048:
                raise HTTPException(413)
            buf.extend(part)
        try:
            data = json.loads(buf)
            if not isinstance(data, dict) or challenges.pop(data.get("nonce"), 0) <= clock():
                raise ValueError
            key = verify(data)
            result = await asyncio.wait_for(dispatch(key, data["action"], data["code"]), 5)
            if data["action"] != "ask":
                return result
            if not ask or "ask" not in result["permissions"]:
                raise PermissionError
            questions[:] = [t for t in questions if t > clock() - 60]
            if asking.locked() or len(questions) >= 4:
                raise HTTPException(429)
            async with asking:
                questions.append(clock())
                question = base64.b64decode(data["question"]).decode("utf-8")
                reply = await asyncio.wait_for(ask(question), 15)
                # The desktop may have revoked the grant during inference.
                result = await asyncio.wait_for(dispatch(key, "status", ""), 5)
                if "ask" not in result["permissions"]:
                    raise PermissionError
                if not reply:
                    raise RuntimeError("No answer")
                return {**result, "answer": reply[:6000]}
        except (ValueError, TypeError, InvalidSignature, PermissionError, RecursionError):
            raise HTTPException(403, "Request declined") from None
        except (TimeoutError, RuntimeError):
            raise HTTPException(503, "Desktop unavailable") from None

    return app
