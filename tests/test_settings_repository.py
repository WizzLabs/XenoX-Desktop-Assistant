import json
import os
import tempfile
import threading
import unittest
from memory.settings_repository import LEGACY_ASSISTANT_NAMES
from pathlib import Path
from unittest.mock import patch

from memory.settings_repository import (
    CURRENT_SETTINGS_SCHEMA_VERSION,
    SETTINGS_SCHEMA_VERSION_KEY,
    Settings,
    SettingsRepository,
)


class BackgroundConsentTests(unittest.TestCase):
    def test_checkins_require_explicit_boolean_true(self):
        for value in (False, "false", "true", None, 1):
            self.assertFalse(Settings.from_mapping({"proactive_checkins": value}).proactive_checkins)
        self.assertTrue(Settings.from_mapping({"proactive_checkins": True}).proactive_checkins)


class SettingsModelTests(unittest.TestCase):
    def test_default_settings_match_current_application_defaults(self):
        settings = Settings()

        self.assertEqual(settings.assistant_name, "XenoX")
        self.assertEqual(settings.voice_name, "Charon")
        self.assertFalse(settings.wake_word_enabled)
        self.assertFalse(settings.push_to_talk_enabled)
        self.assertFalse(hasattr(settings, "hud_style"))
        self.assertFalse(settings.thinking_enabled)
        self.assertTrue(settings.proactive_audio)
        self.assertEqual(settings.media_resolution, "medium")
        self.assertFalse(hasattr(settings, "morning_brief_enabled"))
        self.assertEqual(settings.input_device, "")
        self.assertEqual(settings.output_device, "")
        self.assertFalse(settings.turn_tuning.enabled)
        self.assertEqual(settings.turn_tuning.silence_ms, 550)
        self.assertEqual(settings.turn_tuning.prefix_ms, 150)
        self.assertEqual(settings.turn_tuning.end_sensitivity, "high")
        self.assertEqual(settings.turn_tuning.start_sensitivity, "default")
        self.assertEqual(settings.llm_provider, "ollama")
        self.assertEqual(settings.llm_url, "http://localhost:11434")
        self.assertEqual(settings.llm_model, "llama3.2")

    def test_invalid_values_use_existing_effective_fallbacks_without_data_loss(self):
        raw = {
            "voice_name": "Unknown",
            "media_resolution": "enormous",
            "camera_index": "not-an-index",
            "hud_style": "face",
            "turn_tuning": "invalid",
        }

        settings = Settings.from_mapping(raw)

        self.assertEqual(settings.voice_name, "Charon")
        self.assertEqual(settings.media_resolution, "medium")
        self.assertFalse(hasattr(settings, "camera_index"))
        self.assertFalse(hasattr(settings, "hud_style"))
        self.assertEqual(settings.to_compatible_dict()["camera_index"], "not-an-index")
        self.assertEqual(settings.to_compatible_dict()["hud_style"], "face")
        self.assertFalse(settings.turn_tuning.enabled)
        self.assertEqual(settings.turn_tuning.silence_ms, 550)
        self.assertEqual(settings.to_compatible_dict()["voice_name"], "Unknown")
        self.assertEqual(settings.to_compatible_dict()["turn_tuning"], "invalid")


class SettingsRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "xenox.json"
        self.legacy = self.root / "api_keys.json"
        self.repository = SettingsRepository(
            self.path, self.legacy, lock=threading.RLock(), reporter=lambda _: None
        )

    def tearDown(self):
        self.temp.cleanup()

    def _write(self, path: Path, value: dict):
        path.write_text(json.dumps(value), encoding="utf-8")

    def test_loading_current_settings_preserves_values_and_unknown_fields(self):
        original = {
            SETTINGS_SCHEMA_VERSION_KEY: CURRENT_SETTINGS_SCHEMA_VERSION,
            "assistant_name": "Nova",
            "voice_name": "Kore",
            "wake_word_enabled": True,
            "future_extension": {"kept": True},
        }
        self._write(self.path, original)

        settings = self.repository.load()

        self.assertEqual(settings.schema_version, CURRENT_SETTINGS_SCHEMA_VERSION)
        self.assertEqual(settings.assistant_name, "Nova")
        self.assertEqual(settings.voice_name, "Kore")
        self.assertTrue(settings.wake_word_enabled)
        self.assertEqual(settings.to_compatible_dict(), original)

    def test_unversioned_settings_migrate_forward_without_losing_data(self):
        original = {
            "plugin_config": {"sample": {"token": "also-kept"}},
            "unknown_legacy_field": [1, 2, 3],
        }
        self._write(self.path, original)

        loaded = self.repository.load_compatible_dict()
        stored = json.loads(self.path.read_text(encoding="utf-8"))

        self.assertEqual(
            stored[SETTINGS_SCHEMA_VERSION_KEY], CURRENT_SETTINGS_SCHEMA_VERSION
        )
        for key, value in original.items():
            self.assertEqual(stored[key], value)
            self.assertEqual(loaded[key], value)

    def test_future_schema_is_recognized_and_not_downgraded(self):
        future_version = CURRENT_SETTINGS_SCHEMA_VERSION + 7
        original = {
            SETTINGS_SCHEMA_VERSION_KEY: future_version,
            "future_only": "preserved",
        }
        self._write(self.path, original)

        settings = self.repository.load()

        self.assertEqual(settings.schema_version, future_version)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), original)

    def test_legacy_source_migration_preserves_secrets_unknowns_and_source(self):
        original = {
            "gemini_api_key": "legacy-secret",
            "assistant_name": LEGACY_ASSISTANT_NAMES[0].upper(),
            "legacy_extension": {"value": 4},
        }
        self._write(self.legacy, original)

        self.assertTrue(self.repository.migrate_legacy())

        stored = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(stored["gemini_api_key"], "legacy-secret")
        self.assertNotIn("gemini_api_key", self.repository.load_compatible_dict())
        self.assertEqual(stored["assistant_name"], "XenoX")
        self.assertEqual(stored["legacy_extension"], {"value": 4})
        self.assertEqual(
            stored[SETTINGS_SCHEMA_VERSION_KEY], CURRENT_SETTINGS_SCHEMA_VERSION
        )
        self.assertTrue(self.legacy.exists())

    def test_provider_credentials_are_not_ordinary_typed_settings(self):
        self._write(
            self.path,
            {
                SETTINGS_SCHEMA_VERSION_KEY: CURRENT_SETTINGS_SCHEMA_VERSION,
                "gemini_api_key": "fake-settings-key",
                "elevenlabs_api_key": "fake-tts-key",
                "user_name": "Ada",
            },
        )

        settings = self.repository.load()

        self.assertFalse(hasattr(settings, "gemini_api_key"))
        self.assertNotIn("gemini_api_key", settings.to_compatible_dict())
        self.assertNotIn("elevenlabs_api_key", settings.to_compatible_dict())
        self.assertEqual(settings.user_name, "Ada")
        with self.assertRaises(ValueError):
            self.repository.update({"gemini_api_key": "not-allowed"})

    def test_existing_canonical_file_wins_over_legacy(self):
        self._write(self.path, {"user_name": "canonical"})
        self._write(self.legacy, {"user_name": "legacy"})

        self.assertTrue(self.repository.migrate_legacy())

        self.assertEqual(self.repository.load().user_name, "canonical")

    def test_atomic_write_flushes_temp_then_replaces_canonical_file(self):
        self._write(
            self.path,
            {SETTINGS_SCHEMA_VERSION_KEY: 1, "preserved": "yes"},
        )
        real_replace = os.replace
        observed = {}

        def inspect_replace(source, destination):
            source_path = Path(source)
            observed["source"] = source_path
            observed["destination"] = Path(destination)
            observed["payload"] = json.loads(source_path.read_text(encoding="utf-8"))
            self.assertEqual(source_path.parent, self.path.parent)
            real_replace(source, destination)

        with patch("memory.settings_repository.os.replace", side_effect=inspect_replace) as replace:
            self.repository.update({"new_value": 9})

        replace.assert_called_once()
        self.assertEqual(observed["destination"], self.path)
        self.assertEqual(observed["payload"]["preserved"], "yes")
        self.assertEqual(observed["payload"]["new_value"], 9)
        self.assertFalse(observed["source"].exists())

    def test_failed_replace_leaves_previous_file_intact_and_cleans_temp(self):
        original = {SETTINGS_SCHEMA_VERSION_KEY: 1, "stable": True}
        self._write(self.path, original)

        with patch(
            "memory.settings_repository.os.replace", side_effect=OSError("replace failed")
        ):
            with self.assertRaises(OSError):
                self.repository.update({"stable": False})

        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), original)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_multiple_repository_reads_and_writes_preserve_each_update(self):
        self.repository.update({"assistant_name": "Nova"})
        self.repository.update({"user_name": "Ada"})
        self.repository.update({"plugins_enabled": {"one": False}})

        first = self.repository.load()
        second = self.repository.load_compatible_dict()

        self.assertEqual(first.assistant_name, "Nova")
        self.assertEqual(first.user_name, "Ada")
        self.assertEqual(second["plugins_enabled"], {"one": False})
        self.assertEqual(
            second[SETTINGS_SCHEMA_VERSION_KEY], CURRENT_SETTINGS_SCHEMA_VERSION
        )


if __name__ == "__main__":
    unittest.main()
