import json
import tempfile
import unittest
from memory.settings_repository import LEGACY_ASSISTANT_NAMES
from pathlib import Path
from unittest.mock import patch

from memory import config_manager
from memory.secret_repository import SecretRepository


class ConfigMigrationTests(unittest.TestCase):
    def _paths(self, root: Path):
        return root / "xenox.json", root / "api_keys.json", root / "secrets.json"

    def test_legacy_config_is_copied_without_losing_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            canonical, legacy, secrets = self._paths(root)
            original = {
                "gemini_api_key": "secret-value-that-must-survive",
                "assistant_name": LEGACY_ASSISTANT_NAMES[0].upper(),
                "plugin_config": {"example": {"token": "plugin-secret"}},
            }
            legacy.write_text(json.dumps(original), encoding="utf-8")

            with patch.multiple(
                config_manager,
                CONFIG_DIR=root,
                CONFIG_FILE=canonical,
                LEGACY_CONFIG_FILE=legacy,
                SECRET_FILE=secrets,
                _migration_attempted=False,
            ):
                self.assertTrue(config_manager.migrate_legacy_config())

            migrated = json.loads(canonical.read_text(encoding="utf-8"))
            self.assertNotIn("gemini_api_key", migrated)
            self.assertEqual(
                SecretRepository(secrets).get_secret("gemini_api_key"),
                original["gemini_api_key"],
            )
            self.assertEqual(migrated["plugin_config"], original["plugin_config"])
            self.assertEqual(migrated["assistant_name"], "XenoX")
            self.assertTrue(legacy.exists(), "legacy source must be retained")

    def test_existing_canonical_config_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            canonical, legacy, secrets = self._paths(root)
            canonical.write_text('{"gemini_api_key": "canonical"}', encoding="utf-8")
            legacy.write_text('{"gemini_api_key": "legacy"}', encoding="utf-8")

            with patch.multiple(
                config_manager,
                CONFIG_DIR=root,
                CONFIG_FILE=canonical,
                LEGACY_CONFIG_FILE=legacy,
                SECRET_FILE=secrets,
                _migration_attempted=False,
            ):
                self.assertTrue(config_manager.migrate_legacy_config())

            self.assertNotIn(
                "gemini_api_key", json.loads(canonical.read_text(encoding="utf-8"))
            )
            self.assertEqual(
                SecretRepository(secrets).get_secret("gemini_api_key"),
                "canonical",
            )

    def test_invalid_legacy_config_fails_without_creating_partial_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            canonical, legacy, secrets = self._paths(root)
            legacy.write_text("not-json", encoding="utf-8")

            with patch.multiple(
                config_manager,
                CONFIG_DIR=root,
                CONFIG_FILE=canonical,
                LEGACY_CONFIG_FILE=legacy,
                SECRET_FILE=secrets,
                _migration_attempted=False,
            ):
                self.assertFalse(config_manager.migrate_legacy_config())

            self.assertFalse(canonical.exists())
            self.assertFalse(canonical.with_suffix(".json.migrating").exists())
            self.assertTrue(legacy.exists())


if __name__ == "__main__":
    unittest.main()
