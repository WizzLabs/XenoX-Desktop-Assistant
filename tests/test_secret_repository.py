import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import gemini
from memory import config_manager
from memory.secret_repository import SecretRepository


class SecretRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "secrets.json"
        self.repository = SecretRepository(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_secret_read_write(self):
        self.repository.set_secret("gemini_api_key", "fake-current-key")

        self.assertTrue(self.repository.has_secret("gemini_api_key"))
        self.assertEqual(
            self.repository.get_secret("gemini_api_key"), "fake-current-key"
        )

    def test_secret_deletion(self):
        self.repository.set_secret("gemini_api_key", "fake-delete-key")

        self.assertTrue(self.repository.delete_secret("gemini_api_key"))
        self.assertFalse(self.repository.has_secret("gemini_api_key"))
        self.assertFalse(self.repository.delete_secret("gemini_api_key"))

    def test_missing_secret(self):
        self.assertIsNone(self.repository.get_secret("gemini_api_key"))
        self.assertFalse(self.repository.has_secret("gemini_api_key"))


class SecretMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.canonical = self.root / "xenox.json"
        self.legacy = self.root / "api_keys.json"
        self.secrets = self.root / "secrets.json"
        self.paths = patch.multiple(
            config_manager,
            CONFIG_DIR=self.root,
            CONFIG_FILE=self.canonical,
            LEGACY_CONFIG_FILE=self.legacy,
            SECRET_FILE=self.secrets,
            _migration_attempted=False,
        )
        self.paths.start()

    def tearDown(self):
        self.paths.stop()
        self.temp.cleanup()

    def _write_settings(self, data):
        self.canonical.write_text(json.dumps(data), encoding="utf-8")

    def _stored_settings(self):
        return json.loads(self.canonical.read_text(encoding="utf-8"))

    def test_existing_provider_keys_migrate_out_of_settings(self):
        self._write_settings(
            {
                "gemini_api_key": "fake-legacy-gemini",
                "elevenlabs_api_key": "fake-legacy-eleven",
                "user_name": "Ada",
            }
        )

        settings = config_manager.load_api_keys()

        self.assertEqual(config_manager.get_secret("gemini_api_key"), "fake-legacy-gemini")
        self.assertEqual(config_manager.get_secret("elevenlabs_api_key"), "fake-legacy-eleven")
        self.assertNotIn("gemini_api_key", self._stored_settings())
        self.assertNotIn("elevenlabs_api_key", self._stored_settings())
        self.assertEqual(settings["user_name"], "Ada")

    def test_migration_is_idempotent(self):
        self._write_settings({"gemini_api_key": "fake-once", "user_name": "Ada"})

        config_manager.load_api_keys()
        first_secret_file = self.secrets.read_text(encoding="utf-8")
        config_manager.load_api_keys()

        self.assertEqual(self.secrets.read_text(encoding="utf-8"), first_secret_file)
        self.assertEqual(config_manager.get_gemini_key(), "fake-once")
        self.assertEqual(self._stored_settings()["user_name"], "Ada")

    def test_existing_newer_secret_is_not_overwritten_by_stale_settings(self):
        self._write_settings({"gemini_api_key": "fake-stale-key"})
        config_manager.set_secret("gemini_api_key", "fake-newer-key")

        config_manager.load_api_keys()

        self.assertEqual(config_manager.get_gemini_key(), "fake-newer-key")
        self.assertNotIn("gemini_api_key", self._stored_settings())

    def test_failed_secret_store_load_keeps_embedded_credential_and_redacts_output(self):
        fake_secret = "fake-must-never-appear-in-output"
        self._write_settings({"gemini_api_key": fake_secret})
        self.secrets.write_text('{"secrets": {"broken": ', encoding="utf-8")
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            self.assertIsNone(config_manager.get_gemini_key())

        self.assertEqual(self._stored_settings()["gemini_api_key"], fake_secret)
        self.assertNotIn(fake_secret, output.getvalue())

    def test_gemini_initialization_resolves_key_from_secret_repository(self):
        self._write_settings({"user_name": "Ada"})
        config_manager.set_secret("gemini_api_key", "fake-gemini-initialization-key")
        old_cached = gemini._cached_key
        try:
            gemini._cached_key = None
            self.assertEqual(
                gemini.api_key(refresh=True), "fake-gemini-initialization-key"
            )
        finally:
            gemini._cached_key = old_cached


if __name__ == "__main__":
    unittest.main()
