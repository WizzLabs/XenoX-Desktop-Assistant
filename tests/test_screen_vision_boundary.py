"""Focused safety net for screen vision after desktop webcam removal."""

import io
import inspect
import unittest

import main
import ui
from PIL import Image
from actions import screen_processor
from core.runtime_events import XenoXUIRuntimeEventsAdapter
from core.runtime_lifetime import RUNTIME_COMPONENTS


class ScreenVisionBoundaryTests(unittest.TestCase):
    def test_screen_capture_and_compression_remain_available(self):
        self.assertTrue(callable(screen_processor._capture_screen))

        source = io.BytesIO()
        Image.new("RGB", (1, 1), "black").save(source, format="PNG")
        compressed, mime_type = screen_processor._compress(source.getvalue())

        self.assertTrue(compressed)
        self.assertEqual("image/jpeg", mime_type)

    def test_live_tool_advertises_screen_capture_only(self):
        declarations = {item["name"]: item for item in main.TOOL_DECLARATIONS}

        self.assertIn("screen_process", declarations)
        self.assertNotIn("close_camera", declarations)
        self.assertEqual({"text"}, set(declarations["screen_process"]["parameters"]["properties"]))
        self.assertNotIn("camera", declarations["screen_process"]["description"].lower())
        self.assertNotIn("webcam", declarations["screen_process"]["description"].lower())

    def test_camera_capture_runtime_ui_and_lifetime_boundaries_are_absent(self):
        self.assertFalse(hasattr(screen_processor, "_capture_camera"))
        self.assertFalse(hasattr(screen_processor, "_cv2_backend"))
        self.assertFalse(hasattr(main.XenoXLive, "_capture_camera"))
        self.assertFalse(hasattr(ui.MainWindow, "start_camera_stream"))
        self.assertFalse(hasattr(ui.MainWindow, "stop_camera_stream"))
        self.assertFalse(hasattr(XenoXUIRuntimeEventsAdapter, "start_camera_stream"))
        self.assertFalse(hasattr(XenoXUIRuntimeEventsAdapter, "stop_camera_stream"))
        self.assertNotIn("delayed_camera_close", {item.name for item in RUNTIME_COMPONENTS})

        runtime_source = inspect.getsource(main.XenoXLive)
        self.assertNotIn("_vision_cam_active", runtime_source)
        self.assertNotIn("_vision_close_pending", runtime_source)
        self.assertNotIn("cv2", inspect.getsource(screen_processor))


if __name__ == "__main__":
    unittest.main()
