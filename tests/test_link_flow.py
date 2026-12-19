"""In-process Link transport integration. No network or real user profile."""
import asyncio
import base64
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, utils
from fastapi.testclient import TestClient
from gateway.link import Connector, Trust
from gateway.link_relay import create_app


class LinkFlow(unittest.TestCase):
    def test_pair_resume_revoke(self):
        origin="https://link.example"
        with patch.dict(os.environ,XENOX_LINK_ORIGIN=origin):
            app=create_app()
        phone=ec.generate_private_key(ec.SECP256R1())
        desktop=ed25519.Ed25519PrivateKey.generate()
        window=SimpleNamespace(_muted=False,_log=Mock(),hud=SimpleNamespace(state="IDLE"))
        from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
        pub=base64.b64encode(phone.public_key().public_bytes(
            Encoding.DER,PublicFormat.SubjectPublicKeyInfo)).decode()
        with tempfile.TemporaryDirectory() as root, TestClient(app,base_url=origin) as http:
            path=Path(root)/"phones.sqlite"
            trust=Trust(path,window)
            trust.offer(True)
            client=Connector(None)
            client.nonces={}
            async def dispatch(*args):
                return trust.handle(*args)
            client.desktop=dispatch
            with http.websocket_connect("wss://link.example/link") as ws:
                challenge=bytes.fromhex(ws.receive_json()["challenge"])
                ws.send_json({"public":desktop.public_key().public_bytes_raw().hex(),
                              "proof":desktop.sign(challenge).hex()})
                route=ws.receive_json()["ready"]
                client.offer=client.registered=trust.code
                ws.send_json({"offer":trust.code})
                self.assertEqual(ws.receive_json()["registered"],trust.code)

                def forward(op,data):
                    replies=[]
                    thread=threading.Thread(target=lambda:replies.append(http.post(
                        "/control/"+op,json=data,headers={"Origin":origin})))
                    thread.start()
                    msg=ws.receive_json()
                    try:
                        result=asyncio.run(client.process(op,msg["data"]))
                    except PermissionError:
                        result=None
                    ws.send_json({"tag":msg["tag"],"result":result})
                    thread.join(5)
                    return replies[0]

                def request(action,code=""):
                    nonce=forward("challenge",{"route":route,"code":code}).json()["nonce"]
                    message="\n".join(["xenox-v1",nonce,action,pub,code]).encode()
                    r,s=utils.decode_dss_signature(phone.sign(message,ec.ECDSA(hashes.SHA256())))
                    sig=base64.b64encode(r.to_bytes(32,"big")+s.to_bytes(32,"big")).decode()
                    return forward("request",dict(action=action,publicKey=pub,code=code,nonce=nonce,signature=sig))

                self.assertEqual(request("pair",trust.code).json()["state"],"pending")
                trust.approve(["status"])
                self.assertEqual(request("status").json()["state"],"paired")
                trust.db.close()
                trust=Trust(path,window)
                self.assertEqual(request("status").json()["assistant"],"IDLE")
                self.assertEqual(request("revoke").json()["state"],"revoked")
                self.assertFalse(trust.rows())
                trust.db.close()
