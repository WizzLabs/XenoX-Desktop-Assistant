import types
import unittest

from core import action_loader, plugin_loader


def _handler(parameters=None, **_kwargs):
    return parameters


def _plugin_run(parameters=None, **_kwargs):
    return parameters


class RegistryCharacterizationTests(unittest.TestCase):
    def test_action_validation_accepts_minimal_metadata_and_supplies_default_parameters(self):
        module = types.SimpleNamespace(TOOL={
            "name": "valid_action",
            "description": "  Current action description.  ",
            "handler": _handler,
        })

        record = action_loader._validate(module, "valid_action.py")

        self.assertTrue(record.valid)
        self.assertEqual("Current action description.", record.description)
        self.assertEqual({"type": "OBJECT", "properties": {}}, record.parameters)

    def test_action_validation_rejects_invalid_names_parameters_and_handlers(self):
        cases = (
            ({"name": "invalid-name", "description": "x", "handler": _handler}, "valid identifier"),
            ({"name": "valid", "description": "x", "parameters": {"type": "object"}, "handler": _handler}, "type"),
            ({"name": "valid", "description": "x", "handler": "not callable"}, "not callable"),
        )
        for metadata, message in cases:
            with self.subTest(metadata=metadata):
                record = action_loader._validate(types.SimpleNamespace(TOOL=metadata), "test.py")
                self.assertFalse(record.valid)
                self.assertIn(message, record.error)

    def test_unknown_action_behavior_and_scheduling_are_ignored_not_rejected(self):
        module = types.SimpleNamespace(TOOL={
            "name": "valid_action",
            "description": "description",
            "handler": _handler,
            "behavior": "future-mode",
            "scheduling": "later",
        })

        record = action_loader._validate(module, "valid_action.py")

        self.assertTrue(record.valid)
        self.assertIsNone(record.behavior)
        self.assertIsNone(record.scheduling)

    def test_plugin_validation_accepts_minimal_metadata_and_callable_run(self):
        module = types.SimpleNamespace(
            PLUGIN={"name": "valid_plugin", "description": " Plugin description "},
            run=_plugin_run,
        )

        record = plugin_loader._validate(module, "valid_plugin.py")

        self.assertTrue(record.valid)
        self.assertEqual("Plugin description", record.description)
        self.assertEqual({"type": "OBJECT", "properties": {}}, record.parameters)

    def test_malformed_plugin_settings_are_ignored_without_rejecting_plugin(self):
        module = types.SimpleNamespace(
            PLUGIN={"name": "valid_plugin", "description": "description"},
            PLUGIN_SETTINGS={"fields": "not a list"},
            run=_plugin_run,
        )

        record = plugin_loader._validate(module, "valid_plugin.py")

        self.assertTrue(record.valid)
        self.assertIsNone(record.settings)

    def test_plugin_validation_rejects_missing_callable_run(self):
        module = types.SimpleNamespace(
            PLUGIN={"name": "valid_plugin", "description": "description"}
        )

        record = plugin_loader._validate(module, "valid_plugin.py")

        self.assertFalse(record.valid)
        self.assertIn("Missing callable run", record.error)


if __name__ == "__main__":
    unittest.main()
