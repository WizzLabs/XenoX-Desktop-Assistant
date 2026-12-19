"""Direct HTTPS for one explicitly selected private IPv4 interface."""
import asyncio
import hashlib
from collections import deque
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
import socket
import ssl
import tempfile
import time

import psutil
import uvicorn
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
from fastapi import HTTPException, Request

from gateway.link import Connector, identity
from gateway.remote_control import controller_app

PORT = 8767
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")))


def interfaces():
    states = psutil.net_if_stats()
    for name, entries in psutil.net_if_addrs().items():
        if name not in states or not states[name].isup:
            continue
        for entry in entries:
            if entry.family != socket.AF_INET or not entry.netmask:
                continue
            address = ipaddress.ip_interface(f"{entry.address}/{entry.netmask}")
            if any(address.network.subnet_of(net) for net in PRIVATE):
                yield name, address


def certificates(directory, address, password):
    """Persist the encrypted leaf only. Never retain a signing CA key."""
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    anchor = directory / "XenoX-Link.cer"
    chain = directory / "server.pem"
    secret = directory / "server.key"
    now = datetime.now(timezone.utc)
    if all(path.is_file() for path in (anchor,chain,secret)):
        leaf = x509.load_pem_x509_certificate(chain.read_bytes())
        root = x509.load_der_x509_certificate(anchor.read_bytes())
        leaf.verify_directly_issued_by(root)
        if leaf.not_valid_after_utc > now+timedelta(days=1):
            return anchor,chain,secret
    ca = ec.generate_private_key(ec.SECP256R1())
    key = ec.generate_private_key(ec.SECP256R1())
    def name(label):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,label)])
    issuer = name("XenoX Link "+str(address)+" "+os.urandom(4).hex())
    def builder(subject, public, is_ca):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
            .public_key(public).serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(minutes=10))
            .not_valid_after(now+timedelta(days=366 if is_ca else 365))
            .add_extension(x509.BasicConstraints(ca=is_ca,path_length=0 if is_ca else None),True)
            .add_extension(x509.KeyUsage(not is_ca,False,False,False,False,is_ca,is_ca,False,False),True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public),False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()),False))
    root = builder(issuer,ca.public_key(),True).sign(ca,hashes.SHA256())
    leaf = (builder(name(str(address)),key.public_key(),False)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(address)]),False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),False)
            .sign(ca,hashes.SHA256()))
    for path,data in (
        (secret,key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                                  serialization.BestAvailableEncryption(password))),
        (chain,leaf.public_bytes(serialization.Encoding.PEM)),
        (anchor,root.public_bytes(serialization.Encoding.DER))):
        with tempfile.NamedTemporaryFile(dir=directory,delete=False) as f:
            f.write(data)
        os.replace(f.name,path)
    return anchor,chain,secret


def local_app(client):
    app = controller_app(client.origin,None,lan=client.address)
    attempts,issued = deque(),deque()

    @app.post("/control/{op}")
    async def control(op:str,req:Request):
        if client.stop.is_set() or not client.online:
            raise HTTPException(503)
        buf=bytearray()
        async for part in req.stream():
            if len(buf)+len(part)>3072:
                raise HTTPException(413)
            buf.extend(part)
        try:
            data=json.loads(buf)
            if type(data) is not dict or not all(isinstance(v,str) for v in data.values()):
                raise ValueError
            if op=="challenge":
                now=time.monotonic()
                code=data.get("code","")
                for budget,maximum in ((issued,60),(attempts,5)) if code else ((issued,60),):
                    while budget and budget[0]<=now-60:
                        budget.popleft()
                    if len(budget)>=maximum:
                        raise HTTPException(429)
                    budget.append(now)
                if not code and data.get("route") not in (None,client.route):
                    raise PermissionError
                result=await client.process(op,{"code":code})
                return dict(result,route=client.route)
            if op!="request":
                raise HTTPException(404)
            return await client.process(op,data)
        except (KeyError,TypeError,ValueError,InvalidSignature,PermissionError,RecursionError):
            raise HTTPException(403,"Request declined") from None
        except (TimeoutError,RuntimeError):
            raise HTTPException(503,"Desktop unavailable") from None
    return app


class LocalConnector(Connector):
    def __init__(self,panel,address):
        super().__init__(panel)
        self.address=address
        self.origin=f"https://{address.ip}:{PORT}"
        self.route=hashlib.sha256(self.origin.encode()).hexdigest()
        self.anchor=None
        self.nonces,self.tasks={},{}

    async def run(self):
        from memory.config_manager import CONFIG_DIR
        try:
            password=identity(self.origin).private_bytes_raw().hex()
            self.anchor,cert,key=certificates(CONFIG_DIR/"certs"/str(self.address.ip),
                                               self.address.ip,password.encode())
        except Exception:
            self.note="Cannot open local TLS keys. Check the OS credential store and certificate folder."
            return
        if self.stop.is_set():
            return
        try:
            config=uvicorn.Config(local_app(self),host=str(self.address.ip),port=PORT,
                ssl_keyfile=str(key),ssl_certfile=str(cert),ssl_keyfile_password=password,
                ssl_version=ssl.PROTOCOL_TLS_SERVER,proxy_headers=False,access_log=False,
                log_config=None,ws="none",limit_concurrency=24,timeout_graceful_shutdown=2)
            server=uvicorn.Server(config)
            sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
            sock.bind((str(self.address.ip),PORT))
            sock.setblocking(False)
            task=asyncio.create_task(server.serve(sockets=[sock]))
            while not task.done():
                if self.stop.is_set() or self.address not in (a for _,a in interfaces()):
                    self.online=False
                    server.should_exit=True
                    self.note="Local address changed. Choose the current network and enable again."
                    break
                if server.started:
                    self.online=True
                    self.note="Local network"
                    self.registered=self.offer
                await asyncio.sleep(.5)
            await task
        except (OSError,RuntimeError,SystemExit):
            self.note="Local HTTPS unavailable. Check the interface and port 8767."
        finally:
            self.online=False
            if "sock" in locals():
                sock.close()
