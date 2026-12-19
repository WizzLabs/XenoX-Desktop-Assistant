"""Offline checks for the redesigned desktop presentation boundaries."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import QApplication, QPushButton

from devices.models import ConnectionState, Device
from ui import MainWindow


class _DeviceManager:
    def __init__(self, devices=()):
        self.devices = list(devices)

    def list_devices(self):
        return list(self.devices)


class CommandCenterUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.manager = _DeviceManager()
        self.config = patch("ui._read_full_config", return_value={})
        self.ready = patch.object(MainWindow, "_check_config", return_value=True)
        self.devices = patch("devices.bootstrap.get_device_manager", return_value=self.manager)
        self.config.start()
        self.ready.start()
        self.devices.start()
        self.window = MainWindow()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.devices.stop()
        self.ready.stop()
        self.config.stop()

    def test_mobile_requires_explicit_enable_and_trusted_origin(self):
        self.window._mobile_button.click()
        panel = self.window._mobile_panel
        self.assertIsNone(panel.server)
        with patch.dict(os.environ, {"XENOX_CONTROLLER_ORIGIN": ""}):
            panel.start.click()
        self.assertIsNone(panel.server)
        self.assertIn("disabled", panel.note.text())
        panel.close()

    def test_mobile_qt_loopback_and_revoke(self):
        import time
        import json
        import urllib.request
        from PyQt6.QtTest import QTest

        def local_probe(origin, instance):
            request = urllib.request.Request("http://127.0.0.1:8766/control/health",
                                             headers={"Host": "mobile.example"})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=2) as reply:
                return "" if json.load(reply)["instance"] == instance else "wrong instance"

        self.window._mobile_button.click()
        panel = self.window._mobile_panel
        with patch.dict(os.environ, {"XENOX_CONTROLLER_ORIGIN": "https://mobile.example"}), \
                patch("gateway.controller_route.check_route", side_effect=local_probe):
            panel.start.click()
            try:
                deadline = time.monotonic() + 5
                while not panel.verified and time.monotonic() < deadline and panel.session:
                    QTest.qWait(50)
                self.assertTrue(panel.verified, panel.note.text())
                self.assertFalse(panel.qr.pixmap().isNull())
                owner = panel.session
                owner.handle("abc", "pair", owner.code)
                panel.refresh()
                panel.allow.setChecked(True)
                panel.accept.click()
                owner.handle("abc", "mute", "")
                self.assertTrue(self.window._muted)
                panel.stop.click()
                self.assertEqual(owner.state, "revoked")
                with self.assertRaises(PermissionError):
                    owner.handle("abc", "status", "")
            finally:
                panel.disable()
                panel.worker.join(3)
                self.assertFalse(panel.worker.is_alive())
                panel.close()

    def test_confirm_banner_routes_current_token_only(self):
        from core import confirm
        decisions = []
        with patch.multiple(confirm, _pending=None, _show_cb=self.window._show_confirm_banner,
                            _hide_cb=self.window._hide_confirm_banner, _log_cb=None):
            confirm.request("test", "Approve", "<b>literal</b>", lambda: None, decision=decisions.append)
            banner = self.window._confirm_overlay
            self.window._on_confirm_answered(True, "stale")
            self.assertIs(banner, self.window._confirm_overlay)
            self.assertFalse(decisions)
            next(b for b in banner.findChildren(QPushButton) if "CANCEL" in b.text()).click()
            self.assertEqual(decisions, ["cancelled"])
            self.assertIsNone(self.window._confirm_overlay)

    def test_real_calendar_and_single_composer_controls(self):
        self.assertEqual(QDate.currentDate(), self.window._calendar.selectedDate())
        self.assertIsNotNone(self.window._input)
        self.assertIs(self.window._drop_zone.parent(), self.window._attachment_area)
        self.assertFalse(self.window._attachment_area.isVisible())
        self.window._prompt_reminder()
        self.assertEqual("Remind me to ", self.window._input.text())

    def test_device_panel_excludes_mock_and_shows_real_connection_state(self):
        self.manager.devices = [Device("mock", "Development mock", "mock")]
        self.window._refresh_android_card()
        self.assertIn("No Android device", self.window._device_name.text())

        self.manager.devices = [Device(
            "android_test", "Pixel", "android", ConnectionState.CONNECTED,
        )]
        self.window._refresh_android_card()
        self.assertEqual("Pixel", self.window._device_name.text())
        self.assertEqual("Connected securely", self.window._device_status.text())
        self.window._apply_device_snapshot("android_test", {
            "battery": {"percent": 86}, "network": {"connected": True, "transport": "wifi"},
        })
        self.assertIn("Battery 86%", self.window._device_detail.text())
        self.manager.devices = [Device(
            "android_test", "Pixel", "android", ConnectionState.DISCONNECTED,
        )]
        self.window._refresh_android_card()
        self.assertEqual("Offline", self.window._device_status.text())
        self.assertNotIn("Battery 86%", self.window._device_detail.text())

    def test_supporting_rail_collapses_at_narrow_width(self):
        self.window.show()
        self.window.resize(1000, 700)
        self.app.processEvents()
        self.assertFalse(self.window._right_panel.isVisible())
        self.assertFalse(self.window._status_strip.isVisible())
        self.assertFalse(self.window._calendar.isVisible())
        self.window.resize(1400, 860)
        self.app.processEvents()
        self.assertTrue(self.window._right_panel.isVisible())
        self.assertTrue(self.window._status_strip.isVisible())
        self.assertTrue(self.window._calendar.isVisible())

    def test_provider_view_does_not_claim_saved_model_is_live(self):
        with patch("ui._read_full_config", return_value={
            "ai_provider_configuration": {
                "providers": {"nvidia": {"model_id": "example/model"}},
            },
        }):
            self.window._show_providers()
        content = self.window._content_display.toPlainText()
        self.assertIn("current desktop conversation uses Gemini Live", content)
        self.assertIn("nvidia — example/model", content)

    def test_runtime_messages_are_split_between_conversation_and_activity(self):
        self.window._route_runtime_log("You: hello")
        self.window._route_runtime_log("XenoX: Welcome back")
        self.window._route_runtime_log("SYS: Gateway ready")

        conversation_pending = "\n".join(
            [self.window._conversation._text, *self.window._conversation._queue]
        )
        activity_pending = "\n".join([self.window._log._text, *self.window._log._queue])
        self.assertIn("You: hello", conversation_pending)
        self.assertIn("XenoX: Welcome back", conversation_pending)
        self.assertNotIn("Gateway ready", conversation_pending)
        self.assertIn("Gateway ready", activity_pending)

    def test_memory_search_uses_existing_search_and_opens_results(self):
        self.window._search_input.setText("project")
        with patch("memory.memory_manager.search_memory", return_value="Stored project fact") as search:
            self.window._search_memory()

        search.assert_called_once_with("project")
        self.assertEqual("MEMORY SEARCH", self.window._content_title_lbl.text())
        self.assertEqual("Stored project fact", self.window._content_display.toPlainText())

    def test_orb_is_secondary_and_legacy_face_controls_are_absent(self):
        self.assertLessEqual(self.window.hud.maximumWidth(), 650)
        self.assertFalse(hasattr(self.window, "_hud_btn"))
        labels = [button.text() for button in self.window.findChildren(QPushButton)]
        self.assertFalse(any("ANIMATED FACE" in label or "HUD:" in label for label in labels))
        self.assertTrue(any(label == "Command Center" for label in labels))
        self.assertFalse(any(label == "Activity" for label in labels))

    def test_fixed_spatial_hierarchy_places_conversation_and_activity_in_right_rail(self):
        self.assertEqual(Qt.Orientation.Vertical, self.window._center_split.orientation())
        self.assertFalse(self.window._center_split.handle(1).isEnabled())
        self.assertFalse(self.window._center_split.handle(2).isEnabled())
        self.assertTrue(self.window._right_panel.isAncestorOf(self.window._conversation))
        self.assertTrue(self.window._right_panel.isAncestorOf(self.window._log))
        self.assertFalse(self.window._right_panel.isAncestorOf(self.window._device_name))
        self.assertEqual(27, self.window._bar_cpu.height())

    def test_result_workspace_shrinks_orb_and_uses_remaining_center_space(self):
        self.window.show()
        self.window.resize(1400, 860)
        self.app.processEvents()
        self.window._show_content("Result", "A substantial real result")
        self.app.processEvents()

        sizes = self.window._center_split.sizes()
        self.assertTrue(self.window.hud.isVisible())
        self.assertTrue(self.window._content_panel.isVisible())
        self.assertFalse(self.window._quick_actions_widget.isVisible())
        self.assertGreater(sizes[1], sizes[0])
        self.assertEqual(0, sizes[2])

        self.window._hide_content_panel()
        self.app.processEvents()
        self.assertTrue(self.window._quick_actions_widget.isVisible())

    def test_conversation_and_result_preserve_plain_text(self):
        self.window._route_runtime_log("You: <b>hello</b>")
        self.assertFalse(self.window._turns.isHidden())
        self.assertIn("<b>hello</b>",self.window._turns.toPlainText())
        self.window._show_content("Output","done")
        self.assertTrue(self.window._turns.isHidden())
        self.window._show_command_center()
        self.assertTrue(self.window._turns.isHidden())

    def test_collapse_preserves_mobile_access_indicator(self):
        with patch("glass.reduced",return_value=True):
            self.window._collapse()
            self.assertTrue(self.window._compact)
            self.assertFalse(self.window._mobile_button.isHidden())
            self.window._collapse()
            self.assertFalse(self.window._compact)

    def test_top_status_cards_use_live_sources(self):
        self.window._update_metrics()
        self.assertIn("CPU", self.window._system_status_value.text())
        self.assertEqual("Gemini Live", self.window._provider_status_value.text())
        self.window.set_tool_count(17)
        self.assertEqual("17 available", self.window._tools_status_value.text())


if __name__ == "__main__":
    unittest.main()
