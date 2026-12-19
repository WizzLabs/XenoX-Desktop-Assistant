from pathlib import Path
import unittest

from core.action_loader import discover_actions


class ActionInventoryTests(unittest.TestCase):
    def test_removed_actions_are_absent_and_protected_actions_remain_discoverable(self):
        actions_dir = Path(__file__).resolve().parents[1] / "actions"
        registry = discover_actions(actions_dir, logger=lambda _message: None)

        rejected = [record.error for record in registry._all_records if not record.valid]
        self.assertEqual([], rejected)
        names = registry.names()

        self.assertTrue({
            "browser_control",
            "code_helper",
            "computer_control",
            "computer_settings",
            "desktop_control",
            "file_controller",
            "file_processor",
            "mobile_device",
            "open_app",
            "reminder",
            "send_message",
            "web_search",
            "youtube_video",
        }.issubset(names))
        self.assertTrue({
            "dev_agent",
            "flight_finder",
            "game_updater",
            "weather_report",
        }.isdisjoint(names))


if __name__ == "__main__":
    unittest.main()
