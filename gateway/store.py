"""SQLite trust store for pairing, routing grants, tokens, and revocation."""

from __future__ import annotations

import sqlite3
import threading
import hashlib
import base64
import secrets
from dataclasses import dataclass
from pathlib import Path

from .security import secret_hash
from devices.capabilities import ANDROID_V0_1_CAPABILITIES, PROTOCOL_CAPABILITIES


@dataclass(frozen=True)
class TrustedDevice:
    device_id: str
    name: str
    public_key: str
    algorithm: str
    revoked: bool
    approved_at: int


class GatewayStore:
    def __init__(self, path: str | Path = "gateway/xenox-gateway.db"):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS pairing (
                pairing_id TEXT PRIMARY KEY,
                code_hash TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                status TEXT NOT NULL,
                device_id TEXT,
                device_name TEXT,
                public_key TEXT,
                algorithm TEXT
            );
            CREATE TABLE IF NOT EXISTS devices (
                device_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                public_key TEXT NOT NULL,
                algorithm TEXT NOT NULL,
                approved_at INTEGER NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0,
                desktop_token_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS device_capabilities (
                device_id TEXT NOT NULL,
                capability TEXT NOT NULL,
                PRIMARY KEY(device_id, capability),
                FOREIGN KEY(device_id) REFERENCES devices(device_id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS gateway_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        migrated = self._connection.execute(
            "SELECT 1 FROM gateway_meta WHERE key='phase1_capability_grants'"
        ).fetchone()
        if migrated is None:
            device_ids = self._connection.execute("SELECT device_id FROM devices").fetchall()
            self._connection.executemany(
                "INSERT OR IGNORE INTO device_capabilities(device_id,capability) VALUES(?,?)",
                [
                    (row["device_id"], capability)
                    for row in device_ids
                    for capability in sorted(ANDROID_V0_1_CAPABILITIES)
                ],
            )
            self._connection.execute(
                "INSERT INTO gateway_meta(key,value) VALUES('phase1_capability_grants','1')"
            )
        self._connection.commit()

    def create_pairing(self, pairing_id: str, code: str, expires_at: int) -> None:
        with self._lock:
            self._connection.execute(
                "DELETE FROM pairing WHERE status!='approved' AND expires_at<?",
                (expires_at - 10 * 60_000,),
            )
            self._connection.execute(
                "INSERT INTO pairing(pairing_id,code_hash,expires_at,status) VALUES(?,?,?,'pending')",
                (pairing_id, secret_hash(code), expires_at),
            )
            self._connection.commit()

    def claim_pairing(
        self,
        pairing_id: str,
        code: str,
        device_id: str,
        device_name: str,
        public_key: str,
        algorithm: str,
        now_ms: int,
    ) -> bool:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM pairing WHERE pairing_id=?", (pairing_id,)
            ).fetchone()
            if (
                row is None
                or row["status"] != "pending"
                or row["expires_at"] <= now_ms
                or not secrets.compare_digest(row["code_hash"], secret_hash(code))
            ):
                return False
            self._connection.execute(
                """UPDATE pairing SET status='claimed',device_id=?,device_name=?,
                   public_key=?,algorithm=? WHERE pairing_id=?""",
                (device_id, device_name, public_key, algorithm, pairing_id),
            )
            self._connection.commit()
            return True

    def approve_pairing(self, pairing_id: str, desktop_token: str, now_ms: int) -> TrustedDevice | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM pairing WHERE pairing_id=?", (pairing_id,)
            ).fetchone()
            if row is None or row["status"] != "claimed" or row["expires_at"] <= now_ms:
                return None
            self._connection.execute(
                """INSERT INTO devices(device_id,name,public_key,algorithm,approved_at,revoked,desktop_token_hash)
                   VALUES(?,?,?,?,?,0,?)
                   ON CONFLICT(device_id) DO UPDATE SET name=excluded.name,
                   public_key=excluded.public_key,algorithm=excluded.algorithm,
                   approved_at=excluded.approved_at,revoked=0,
                   desktop_token_hash=excluded.desktop_token_hash""",
                (
                    row["device_id"], row["device_name"], row["public_key"],
                    row["algorithm"], now_ms, secret_hash(desktop_token),
                ),
            )
            self._connection.execute(
                "UPDATE pairing SET status='approved',code_hash='' WHERE pairing_id=?",
                (pairing_id,),
            )
            self._connection.execute(
                "DELETE FROM device_capabilities WHERE device_id=?", (row["device_id"],)
            )
            self._connection.executemany(
                "INSERT INTO device_capabilities(device_id,capability) VALUES(?,?)",
                [(row["device_id"], name) for name in sorted(ANDROID_V0_1_CAPABILITIES)],
            )
            self._connection.commit()
            return self.get_device(row["device_id"])

    def capabilities_for_device(self, device_id: str) -> frozenset[str]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT capability FROM device_capabilities WHERE device_id=? ORDER BY capability",
                (device_id,),
            ).fetchall()
            return frozenset(row["capability"] for row in rows)

    def is_capability_authorized(self, device_id: str, capability: str) -> bool:
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM device_capabilities WHERE device_id=? AND capability=?",
                (device_id, capability),
            ).fetchone()
            return row is not None

    def set_capabilities(self, device_id: str, capabilities) -> None:
        if isinstance(capabilities, (str, bytes)):
            raise ValueError("capabilities must be a collection of names")
        requested = frozenset(capabilities)
        if not requested.issubset(PROTOCOL_CAPABILITIES):
            raise ValueError("capability grant contains an unknown protocol capability")
        with self._lock:
            exists = self._connection.execute(
                "SELECT 1 FROM devices WHERE device_id=?", (device_id,)
            ).fetchone()
            if exists is None:
                raise ValueError("device is not trusted")
            self._connection.execute(
                "DELETE FROM device_capabilities WHERE device_id=?", (device_id,)
            )
            self._connection.executemany(
                "INSERT INTO device_capabilities(device_id,capability) VALUES(?,?)",
                [(device_id, name) for name in sorted(requested)],
            )
            self._connection.commit()

    def pairing_status(self, pairing_id: str, now_ms: int) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM pairing WHERE pairing_id=?", (pairing_id,)
            ).fetchone()
            if row is None:
                return None
            status = "expired" if row["expires_at"] <= now_ms and row["status"] != "approved" else row["status"]
            fingerprint = None
            if row["public_key"]:
                fingerprint = hashlib.sha256(base64.b64decode(row["public_key"])).hexdigest()
            return {
                "pairingId": row["pairing_id"], "status": status,
                "expiresAt": row["expires_at"], "deviceId": row["device_id"],
                "deviceName": row["device_name"], "publicKeyFingerprint": fingerprint,
            }

    def get_device(self, device_id: str) -> TrustedDevice | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM devices WHERE device_id=?", (device_id,)
            ).fetchone()
            return self._to_device(row)

    def device_for_token(self, token: str) -> TrustedDevice | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM devices WHERE desktop_token_hash=? AND revoked=0",
                (secret_hash(token),),
            ).fetchone()
            return self._to_device(row)

    def revoke(self, device_id: str) -> bool:
        with self._lock:
            cur = self._connection.execute(
                "UPDATE devices SET revoked=1 WHERE device_id=?", (device_id,)
            )
            self._connection.commit()
            return cur.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    @staticmethod
    def _to_device(row) -> TrustedDevice | None:
        if row is None:
            return None
        return TrustedDevice(
            device_id=row["device_id"],
            name=row["name"],
            public_key=row["public_key"],
            algorithm=row["algorithm"],
            revoked=bool(row["revoked"]),
            approved_at=row["approved_at"],
        )
