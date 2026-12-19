"""Single-process XenoX Link rendezvous. Run behind a dedicated TLS proxy."""
import asyncio
import hashlib
import json
import os
import re
import secrets
import time
from collections import deque
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from gateway.remote_control import ASSETS, ROOT


class Peer:
    def __init__(self, socket, route):
        self.socket, self.route = socket, route
        self.pending = {}
        self.lock = asyncio.Lock()
        self.code = None
        self.until = 0
        self.offers = deque()

    async def send(self, packet):
        async with self.lock:
            await asyncio.wait_for(self.socket.send_json(packet), 5)

    async def call(self, op, data):
        if len(self.pending) >= 12:
            raise HTTPException(429)
        tag = secrets.token_hex(16)
        future = self.pending[tag] = asyncio.get_running_loop().create_future()
        try:
            await self.send(dict(tag=tag, op=op, data=data))
            reply = await asyncio.wait_for(future, 65 if op == "request" else 6)
            if not isinstance(reply, dict):
                raise HTTPException(403)
            return reply
        except (RuntimeError, TimeoutError, OSError, WebSocketDisconnect):
            raise HTTPException(503) from None
        finally:
            self.pending.pop(tag, None)


def create_app():
    origin = os.environ["XENOX_LINK_ORIGIN"]
    if not re.fullmatch(r"https://(?:[a-z0-9-]+\.)+[a-z]{2,63}", origin):
        raise ValueError("Dedicated HTTPS origin required")
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    peers, codes, tickets, limits = {}, {}, {}, {}

    def limit(ip, action, maximum):
        now = int(time.monotonic() // 60)
        if len(limits) >= 20000:
            for k in list(limits):
                if k[0] != now:
                    del limits[k]
        key = (now, ip, action)
        if len(limits) >= 20000 or limits.get(key, 0) >= maximum:
            raise HTTPException(429)
        limits[key] = limits.get(key, 0) + 1

    @app.middleware("http")
    async def boundary(req, next_handler):
        if req.headers.get("host") != origin[8:] or (req.method == "POST" and
                (req.headers.get("origin") != origin or req.headers.get("content-type") != "application/json")):
            return JSONResponse({}, 403)
        response = await next_handler(req)
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options":"nosniff", "Permissions-Policy":"camera=(self), microphone=()",
            "Content-Security-Policy":"default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"})
        return response

    @app.get("/pwa/")
    @app.get("/pwa/{asset}")
    async def files(asset: str = "index.html"):
        if asset not in ASSETS:
            raise HTTPException(404)
        return FileResponse(ROOT / asset, media_type="text/javascript" if asset.endswith(".js") else None)

    @app.websocket("/link")
    async def link(ws: WebSocket):
        try:
            limit(ws.client.host, "connect", 30)
        except HTTPException:
            return await ws.close()
        if ws.headers.get("host") != origin[8:] or "origin" in ws.headers or len(peers) >= 2000:
            return await ws.close()
        await ws.accept()
        peer = None
        try:
            challenge = secrets.token_bytes(32)
            await ws.send_json({"challenge":challenge.hex()})
            proof = await asyncio.wait_for(ws.receive_json(), 8)
            public = bytes.fromhex(proof["public"])
            Ed25519PublicKey.from_public_bytes(public).verify(bytes.fromhex(proof["proof"]), challenge)
            route = hashlib.sha256(public).hexdigest()
            if route in peers:
                return
            peer = peers[route] = Peer(ws, route)
            await peer.send({"ready":route})
            while True:
                packet = await ws.receive_json()
                if "offer" in packet:
                    now = time.monotonic()
                    while peer.offers and peer.offers[0] <= now-60:
                        peer.offers.popleft()
                    if len(peer.offers) >= 12:
                        break
                    peer.offers.append(now)
                    if codes.get(peer.code) is peer:
                        del codes[peer.code]
                    code = packet["offer"]
                    peer.code = None
                    if code:
                        if not re.fullmatch("[0-9]{6}",code):
                            break
                        if code in codes and codes[code].until > now:
                            await peer.send({"collision":code})
                            continue
                        codes[code] = peer
                        peer.code, peer.until = code, now+120
                    await peer.send({"registered":code})
                else:
                    f = peer.pending.get(packet.get("tag"))
                    if f and not f.done():
                        f.set_result(packet.get("result"))
        except (WebSocketDisconnect, TimeoutError, InvalidSignature, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            pass
        finally:
            if peer:
                peers.pop(peer.route, None)
                if codes.get(peer.code) is peer:
                    del codes[peer.code]
                for f in peer.pending.values():
                    if not f.done():
                        f.set_result(None)
            try:
                await ws.close()
            except (RuntimeError, OSError):
                pass

    @app.post("/control/{op}")
    async def control(op: str, req: Request):
        limit(req.client.host,"all",90)
        buf = bytearray()
        async for part in req.stream():
            if len(buf)+len(part)>3072:
                raise HTTPException(413)
            buf.extend(part)
        try:
            data=json.loads(buf)
            if type(data) is not dict or not all(type(x) is str for x in data.values()):
                raise ValueError
        except (ValueError, RecursionError):
            raise HTTPException(400) from None
        now=time.monotonic()
        if op=="challenge":
            for nonce in list(tickets):
                if tickets[nonce][1]<=now:
                    del tickets[nonce]
            if len(tickets)>=8192:
                raise HTTPException(429)
            code=data.get("code","")
            if code:
                limit(req.client.host,"pair",5)
                limit("*","guesses",300)
                peer=codes.get(code)
                if not peer or peer.until<=now:
                    raise HTTPException(403)
            else:
                peer=peers.get(data.get("route"))
                if not peer:
                    raise HTTPException(503)
            response=await peer.call(op,{"code":code})
            tickets[response["nonce"]]=(peer,now+30,code)
            return {"nonce":response["nonce"], "route":peer.route}
        if op!="request":
            raise HTTPException(404)
        ticket=tickets.pop(data.get("nonce"),None)
        if not ticket or ticket[1]<=now or ticket[2]!=data.get("code"):
            raise HTTPException(403)
        return await ticket[0].call(op,data)

    return app
