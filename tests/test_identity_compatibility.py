import inspect
import unittest
from memory.settings_repository import LEGACY_ASSISTANT_NAMES

import main
from core.wake_word import WAKE_MODEL
from memory.settings_repository import _canonical_assistant_name
from ui import HudCanvas


class IdentityCompatibilityTests(unittest.TestCase):
    def test_current_user_facing_fallbacks_use_xenox(self):
        hud_default = inspect.signature(HudCanvas.__init__).parameters["assistant_name"].default

        self.assertEqual("XenoX", hud_default)
        self.assertIn('self._asst_name     = "XenoX"', inspect.getsource(main.XenoXLive.__init__))

    def test_configured_name_and_legacy_identity_migration_remain_compatible(self):
        self.assertEqual("Configured XenoX", _canonical_assistant_name("Configured XenoX"))
        self.assertEqual("XenoX", _canonical_assistant_name(LEGACY_ASSISTANT_NAMES[0]))
        self.assertEqual("XenoX", _canonical_assistant_name(LEGACY_ASSISTANT_NAMES[1].replace("liv", "-LIV")))

    def test_provider_wake_model_and_xenox_runtime_identity(self):
        self.assertEqual("hey_" + LEGACY_ASSISTANT_NAMES[0], WAKE_MODEL)
        self.assertEqual("XenoXLive", main.XenoXLive.__name__)


if __name__ == "__main__":
    unittest.main()
