import tempfile
from pathlib import Path
import unittest
from unittest import mock

from actions import desktop


class DesktopControlTests(unittest.TestCase):
    def test_tool_metadata_advertises_only_retained_modes(self):
        properties = desktop.TOOL["parameters"]["properties"]
        metadata = str(desktop.TOOL).lower()

        for mode in ("organize", "clean", "list", "stats", "task"):
            self.assertIn(mode, metadata)
        for removed in ("wallpaper", "wallpaper_url", "current_wallpaper"):
            self.assertNotIn(removed, metadata)
        self.assertNotIn("path", properties)
        self.assertNotIn("url", properties)

    def test_removed_modes_do_not_fall_through_to_generated_tasks(self):
        for action in ("wallpaper", "wallpaper_url", "current_wallpaper"):
            with self.subTest(action=action), mock.patch.object(
                desktop, "_ask_gemini_for_desktop_action"
            ) as generate:
                result = desktop.desktop_control({"action": action})

                self.assertEqual(f"Unsupported desktop action: '{action}'.", result)
                generate.assert_not_called()

    def test_list_and_stats_modes_use_the_retained_desktop_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop_dir = Path(tmp)
            (desktop_dir / "note.txt").write_text("hello", encoding="utf-8")
            (desktop_dir / "Folder").mkdir()

            with mock.patch.object(desktop, "_get_desktop", return_value=desktop_dir):
                listing = desktop.desktop_control({"action": "list"})
                stats = desktop.desktop_control({"action": "stats"})

            self.assertIn("note.txt", listing)
            self.assertIn("Folder", listing)
            self.assertIn("Files   : 1", stats)
            self.assertIn("Folders : 1", stats)

    def test_organize_and_clean_modes_remain_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            desktop_dir = Path(tmp)
            (desktop_dir / "note.txt").write_text("hello", encoding="utf-8")

            with mock.patch.object(desktop, "_get_desktop", return_value=desktop_dir):
                organized = desktop.desktop_control({"action": "organize"})
                self.assertIn("1 files moved", organized)
                self.assertTrue((desktop_dir / "Documents" / "note.txt").exists())

                (desktop_dir / "second.txt").write_text("world", encoding="utf-8")
                cleaned = desktop.desktop_control({"action": "clean"})
                self.assertIn("1 files archived", cleaned)

    def test_task_mode_keeps_existing_generation_and_execution_path(self):
        with mock.patch.object(
            desktop, "_ask_gemini_for_desktop_action", return_value="print('done')"
        ) as generate:
            result = desktop.desktop_control({"action": "task", "task": "inspect desktop"})

        self.assertEqual("done", result)
        generate.assert_called_once_with("inspect desktop")


if __name__ == "__main__":
    unittest.main()
