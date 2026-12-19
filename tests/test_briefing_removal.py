"""Focused boundary tests for removal of automatic morning briefings."""

import inspect
import unittest

import main
import ui
from actions.background_monitor import check_all
from actions.proactive import ProactiveEngine
from actions.system_monitor import SystemMonitor
from actions.web_search import _news
from core.runtime_lifetime import RUNTIME_COMPONENTS
from memory import config_manager, memory_manager
from memory.settings_repository import Settings


class BriefingRemovalTests(unittest.TestCase):
    def test_briefing_runtime_lifetime_and_settings_are_absent(self):
        source = inspect.getsource(main.XenoXLive)
        components = {component.name for component in RUNTIME_COMPONENTS}

        self.assertNotIn("_send_startup_briefing", source)
        self.assertNotIn("_save_session_summary", source)
        self.assertNotIn("_briefing_sent", source)
        self.assertNotIn("startup_briefing", components)
        self.assertNotIn("briefing_news_followup", components)
        self.assertFalse(hasattr(config_manager, "get_brief_enabled"))
        self.assertFalse(hasattr(config_manager, "save_brief_enabled"))
        self.assertFalse(hasattr(Settings(), "morning_brief_enabled"))
        self.assertFalse(hasattr(memory_manager, "save_session_summary"))
        self.assertFalse(hasattr(memory_manager, "pop_last_session"))
        self.assertFalse(hasattr(ui.MainWindow, "_toggle_brief"))

    def test_retained_monitoring_proactive_news_content_and_session_log_boundaries(self):
        self.assertIn("self._session_log", inspect.getsource(main.XenoXLive.__init__))
        self.assertTrue(callable(check_all))
        self.assertTrue(callable(_news))
        self.assertTrue(callable(ProactiveEngine))
        self.assertTrue(callable(SystemMonitor))
        self.assertTrue(hasattr(ui.MainWindow, "_build_content_panel"))


if __name__ == "__main__":
    unittest.main()
