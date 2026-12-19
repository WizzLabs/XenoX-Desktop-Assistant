import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from devices.capabilities import ANDROID_V0_1_CAPABILITIES
from devices.repository import DeviceRepository, GatewayDeviceRecord
from gateway.store import GatewayStore


class Phase1CapabilityPersistenceTests(unittest.TestCase):
    def test_existing_gateway_device_receives_phase1_grants_only_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gateway.db"
            connection = sqlite3.connect(path)
            connection.executescript(
                """
                CREATE TABLE devices (
                    device_id TEXT PRIMARY KEY, name TEXT NOT NULL,
                    public_key TEXT NOT NULL, algorithm TEXT NOT NULL,
                    approved_at INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
                    desktop_token_hash TEXT NOT NULL
                );
                INSERT INTO devices VALUES(
                    'android_existing_001','Existing','key','ec-p256-sha256',1,0,'hash'
                );
                """
            )
            connection.commit()
            connection.close()

            store = GatewayStore(path)
            self.assertEqual(
                ANDROID_V0_1_CAPABILITIES,
                store.capabilities_for_device("android_existing_001"),
            )
            store.set_capabilities("android_existing_001", set())
            store.close()

            reopened = GatewayStore(path)
            self.assertEqual(frozenset(), reopened.capabilities_for_device("android_existing_001"))
            reopened.close()

    def test_repository_round_trips_grants_and_defaults_legacy_rows_to_ping(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "devices.json"
            repository = DeviceRepository(path)
            repository.save(GatewayDeviceRecord(
                "android_new_001", "New", "https://gateway.example", "token",
                tuple(sorted(ANDROID_V0_1_CAPABILITIES)),
            ))
            self.assertEqual(
                ANDROID_V0_1_CAPABILITIES,
                frozenset(repository.list()[0].capabilities),
            )

            path.write_text(json.dumps({
                "version": 1,
                "devices": [{
                    "device_id": "android_old_001", "name": "Old",
                    "gateway_url": "https://gateway.example", "desktop_token": "token",
                }],
            }), encoding="utf-8")
            self.assertEqual(("device.ping",), repository.list()[0].capabilities)


if __name__ == "__main__":
    unittest.main()
