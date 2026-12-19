"""Outbound-only Link client. No listener or auto-start."""
import asyncio
import base64
import hashlib
import json
import os
import random
import re
import secrets
import sqlite3
import sys
import threading
import time
from concurrent.futures import Future
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from gateway.remote_control import verify

# Set once by the distributor when the relay has an approved HTTPS address.
ORIGIN = os.getenv("XENOX_LINK_ORIGIN", "").strip().rstrip("/")


def identity(origin):
    if sys.platform == "win32":
        from memory.config_manager import CONFIG_DIR
        from memory.credential_protection import protect, reveal
        file=CONFIG_DIR/("link-"+hashlib.sha256(origin.encode()).hexdigest()[:16]+".json")
        if not file.exists():
            new=Ed25519PrivateKey.generate().private_bytes_raw().hex()
            with file.open("x",encoding="utf8") as out:
                json.dump(protect(new,origin),out)
        blob=json.loads(file.read_text(encoding="utf8"))
        if not isinstance(blob,dict):
            raise ValueError
        return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(reveal(blob,origin)))
    elif sys.platform == "darwin":
        from keyring.backends.macOS import Keyring as Backend
    else:
        from keyring.backends.SecretService import Keyring as Backend
    vault = Backend()
    service = "XenoX Link " + origin
    saved = vault.get_password(service, "desktop")
    if saved is None:
        saved = Ed25519PrivateKey.generate().private_bytes_raw().hex()
        vault.set_password(service, "desktop", saved)
    return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(saved))


class Trust:
    """Qt-thread state. Only public fingerprints and grants are persisted."""
    def __init__(self, path, window):
        self.window = window
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS phones (key TEXT PRIMARY KEY, name TEXT, grants TEXT, seen INTEGER)")
        self.active = {}
        self.blocked = set()
        self.reset()

    def reset(self):
        self.active.clear()
        self.blocked.clear()
        self.offer(False)

    def offer(self, enabled):
        self.code = f"{secrets.randbelow(1000000):06d}" if enabled else ""
        self.pending = None
        self.deadline = time.monotonic()+120 if enabled else 0

    def rows(self):
        return self.db.execute("SELECT key,name,grants,seen FROM phones ORDER BY name").fetchall()

    def rename(self, key, name):
        if name.strip():
            with self.db:
                self.db.execute("UPDATE phones SET name=? WHERE key=?", (name.strip()[:40],key))

    def approve(self, grants):
        if not self.pending or time.monotonic() >= self.deadline:
            return
        key = self.pending
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO phones VALUES (?,?,?,?)",
                            (key, "Phone "+key[:6], ",".join(grants), int(time.time())))
        self.blocked.discard(key)
        self.active[key] = time.monotonic()+28800
        self.offer(False)
        self.log(key,"approved")

    def log(self,key,what):
        self.window._log.append_log("REMOTE: "+key[:12]+" · "+what)

    def disconnect(self,key,forget=False):
        self.active.pop(key,None)
        self.blocked.add(key)
        if self.pending == key:
            self.offer(False)
        if forget:
            with self.db:
                self.db.execute("DELETE FROM phones WHERE key=?",(key,))
        self.log(key,"revoked" if forget else "disconnected")

    def handle(self,key,action,code="",text="",epoch=None):
        now=time.monotonic()
        if action=="pair":
            if not self.code or now>=self.deadline or not secrets.compare_digest(code,self.code):
                raise PermissionError
            if self.db.execute("SELECT 1 FROM phones WHERE key=?",(key,)).fetchone():
                raise PermissionError
            self.pending,self.code=key,""
            self.log(key,"awaiting fingerprint comparison")
        if key==self.pending and now<self.deadline and action in ("pair","status"):
            return dict(state="pending",permissions=[],expiresIn=int(self.deadline-now))
        row=self.db.execute("SELECT grants FROM phones WHERE key=?",(key,)).fetchone()
        if not row or key in self.blocked:
            raise PermissionError
        if action=="revoke":
            self.disconnect(key,True)
            return {"state":"revoked"}
        if key not in self.active and action=="status" and epoch is None:
            self.active[key]=now+28800
            self.log(key,"authenticated")
        end=self.active.get(key,0)
        grants=row[0].split(",")
        required={"submit":"task","cancel":"status"}.get(action,action)
        if end<=now or required not in grants or (epoch is not None and end!=epoch):
            raise PermissionError
        with self.db:
            self.db.execute("UPDATE phones SET seen=? WHERE key=?",(int(time.time()),key))
        if action!="status":
            self.log(key,action)
        if action=="mute" and not self.window._muted:
            self.window._toggle_mute()
            if not self.window._muted:
                raise RuntimeError
        if action=="submit":
            if self.window._drop_zone.current_file():
                raise PermissionError
            if not self.window.on_text_command or self.window.on_text_command(text) is not True:
                raise RuntimeError
        return dict(state="paired",permissions=grants,expiresIn=int(end-now),muted=self.window._muted,
                    assistant=self.window.hud.state, _epoch=end)


class Connector:
    def __init__(self, panel):
        self.panel=panel
        self.stop=threading.Event()
        self.offer=""
        self.registered=""
        self.note="Connecting…"
        self.online=False
        self.recent=[]
        self.thread=threading.Thread(target=lambda: asyncio.run(self.run()),daemon=True,name="XenoX-Link")

    async def desktop(self,*args):
        f=Future()
        self.panel.packet.emit((self,f,time.monotonic()+4,args))
        return await asyncio.wait_for(asyncio.wrap_future(f),5)

    async def process(self,op,data):
        now=time.monotonic()
        if op=="challenge":
            code=data["code"]
            if code and (code!=self.offer or code!=self.registered):
                raise PermissionError
            self.nonces={k:v for k,v in self.nonces.items() if v[0]>now}
            if len(self.nonces)>=64:
                raise PermissionError
            token=secrets.token_urlsafe(32)
            self.nonces[token]=(now+30,code)
            return {"nonce":token}
        end,code=self.nonces.pop(data["nonce"])
        if now>=end or code!=data["code"]:
            raise PermissionError
        key=verify(data)
        action=data["action"]
        result=await self.desktop(key,action,code)
        epoch=result.pop("_epoch",None)
        if action=="status" and key in self.tasks:
            result["progress"]="Mobile request in progress"
        if action=="cancel":
            if key in self.tasks:
                self.tasks[key].cancel()
                result["progress"]="Cancellation requested"
            else:
                result["progress"]="No pending mobile request"
            return result
        if action not in ("ask","task"):
            return result
        self.recent=[t for t in self.recent if t>now-60]
        if self.tasks or len(self.recent)>=4:
            raise PermissionError
        self.recent.append(now)
        self.tasks[key]=asyncio.current_task()
        text=base64.b64decode(data["question"]).decode()
        try:
            if action=="ask":
                from core.remote_panel import answer_question
                reply=await asyncio.wait_for(answer_question(text),15)
                if not reply:
                    raise RuntimeError
                result=await self.desktop(key,"status","","",epoch)
                result["answer"]=reply[:6000]
            else:
                from core.confirm import ask
                decision=await asyncio.wait_for(ask("Mobile task · "+key[:12],
                    "Send this request to the current desktop conversation?\n\n"+text),48)
                if decision!="approved":
                    raise PermissionError
                result=await self.desktop(key,"submit","",text,epoch)
                result["answer"]="Submitted to the desktop assistant. Execution is not verified."
            result.pop("_epoch",None)
            return result
        finally:
            self.tasks.pop(key,None)

    async def connection(self,ws,private):
        challenge=bytes.fromhex(json.loads(await asyncio.wait_for(ws.recv(),8))["challenge"])
        public=private.public_key().public_bytes_raw()
        await ws.send(json.dumps(dict(public=public.hex(),proof=private.sign(challenge).hex())))
        if json.loads(await asyncio.wait_for(ws.recv(),8))["ready"]!=hashlib.sha256(public).hexdigest():
            raise PermissionError
        self.nonces,self.tasks={},{}
        self.online=True
        self.note="Online"
        sent=""
        pending=set()

        async def respond(packet):
            try:
                result=await self.process(packet["op"],packet["data"])
            except (Exception,asyncio.CancelledError):
                result=None
            try:
                await ws.send(json.dumps(dict(tag=packet["tag"],result=result)))
            except Exception:
                pass

        try:
            while not self.stop.is_set():
                if sent!=self.offer:
                    sent=self.offer
                    await ws.send(json.dumps({"offer":sent}))
                try:
                    packet=json.loads(await asyncio.wait_for(ws.recv(),.4))
                except TimeoutError:
                    continue
                if "registered" in packet:
                    self.registered=packet["registered"]
                elif "collision" in packet:
                    self.panel.collision.emit((self,packet["collision"]))
                elif len(pending)<12:
                    job=asyncio.create_task(respond(packet))
                    pending.add(job)
                    job.add_done_callback(pending.discard)
        finally:
            self.online=False
            self.registered=""
            for job in pending:
                job.cancel()
            await asyncio.gather(*pending,return_exceptions=True)

    async def run(self):
        from websockets.asyncio.client import connect
        try:
            private=identity(ORIGIN)
        except Exception:
            self.note="Secure device storage unavailable. Unlock the system keyring."
            return
        delay=1
        while not self.stop.is_set():
            started=time.monotonic()
            try:
                async with connect("wss://"+ORIGIN[8:]+"/link", open_timeout=10, close_timeout=2,
                                   max_size=8192,compression=None,ping_interval=20,ping_timeout=15) as ws:
                    await self.connection(ws,private)
            except Exception:
                pass
            self.online=False
            self.note="Offline · reconnecting…"
            if time.monotonic()-started>60:
                delay=1
            if self.stop.wait(random.uniform(.5,1)*delay):
                return
            delay=min(60,delay*2)
