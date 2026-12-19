import os
import time
import threading
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QInputDialog, QPushButton

from devices.qr_pairing import encode_qr_pairing_payload
from devices.endpoint import EndpointPreparationError, EndpointStage
from ui import AndroidPairingOverlay, MainWindow


class AndroidPairingOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.pairing_id = "pair_123456789012"
        self.payload = encode_qr_pairing_payload(
            "https://gateway.example",
            {"pairingId": self.pairing_id, "code": "12345678"},
        )
        self.overlay = AndroidPairingOverlay(
            self.payload, "https://gateway.example", self.pairing_id, "12345678"
        )

    def tearDown(self):
        self.overlay._do_close()
        self.overlay.deleteLater()
        self.app.processEvents()

    def _wait_until(self, predicate, timeout=2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def test_ready_screen_has_large_rendered_qr_without_showing_manual_details(self):
        pixmap = self.overlay._qr_label.pixmap()
        self.assertIsNotNone(pixmap)
        self.assertGreaterEqual(pixmap.width(), 280)
        self.assertFalse(self.overlay._details.isVisible())
        self.assertIn("Waiting for phone", self.overlay._state_lbl.text())

    def test_manual_details_show_existing_gateway_pairing_id_and_code(self):
        self.overlay.show()
        self.overlay._manual_pairing()

        self.assertTrue(self.overlay._details.isVisible())
        self.assertEqual("https://gateway.example", self.overlay._url_lbl.text())
        self.assertEqual("Pairing ID", self.overlay._pairing_id_title.text())
        self.assertEqual(self.pairing_id, self.overlay._pairing_id_lbl.text())
        self.assertEqual("12345678", self.overlay._key_lbl.text())

    def test_prepared_pairing_updates_manual_pairing_id_without_new_session(self):
        self.overlay._apply_new_pairing({
            "payload": self.payload,
            "gatewayUrl": "https://gateway.example",
            "pairingId": "pair_existing_session",
            "code": "87654321",
        })

        self.assertEqual("pair_existing_session", self.overlay._pairing_id)
        self.assertEqual("pair_existing_session", self.overlay._pairing_id_lbl.text())
        self.assertEqual("87654321", self.overlay._key_lbl.text())

    def test_normal_preparation_exposes_manual_fallback_and_failed_retry_clears_qr(self):
        self.overlay._do_close()
        self.overlay.deleteLater()
        self.overlay = AndroidPairingOverlay()
        self.overlay._apply_new_pairing({
            "payload": self.payload,
            "gatewayUrl": "https://gateway.example",
            "pairingId": self.pairing_id,
            "code": "12345678",
        })
        self.overlay.show()
        self.assertTrue(self.overlay._manual_btn.isVisible())
        self.overlay._manual_pairing()
        self.assertEqual(self.pairing_id, self.overlay._pairing_id_lbl.text())
        self.overlay._on_preparation_failed(EndpointPreparationError(
            EndpointStage.DNS, "Public URL could not be resolved."
        ))
        self.assertEqual("", self.overlay._payload)
        self.assertTrue(self.overlay._qr_label.pixmap().isNull())

    def test_claim_requires_explicit_approval_then_can_show_connected(self):
        approved = []
        self.overlay.set_pairing_approve_callback(approved.append)
        self.overlay._apply_pairing_status((self.pairing_id, {
            "status": "claimed",
            "deviceName": "Pixel",
            "publicKeyFingerprint": "abcdef0123456789",
        }))
        self.assertIn("Pairing request received", self.overlay._state_lbl.text())
        self.assertEqual("APPROVE CLAIM", self.overlay._status_btn.text())
        self.overlay._check_or_approve()
        self.assertTrue(self._wait_until(lambda: "Pairing approved" in self.overlay._state_lbl.text()))
        self.assertEqual([self.pairing_id], approved)

        self.overlay._apply_pairing_status((self.pairing_id, {
            "status": "approved", "deviceConnected": True,
        }))
        self.assertIn("Device connected", self.overlay._state_lbl.text())

    def test_approval_runs_off_qt_thread_and_cannot_be_submitted_twice(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def approve(pairing_id):
            calls.append(pairing_id)
            entered.set()
            release.wait(1)

        self.overlay.set_pairing_approve_callback(approve)
        self.overlay._claimed = True
        try:
            self.overlay._check_or_approve()
            self.assertTrue(entered.wait(1))
            self.overlay._check_or_approve()
            self.assertEqual([self.pairing_id], calls)
        finally:
            release.set()
        self.assertTrue(self._wait_until(lambda: "Pairing approved" in self.overlay._state_lbl.text()))

    def test_expiration_failure_and_cancellation_are_human_readable(self):
        self.overlay._expiry = time.time() - 1
        self.overlay._tick()
        self.assertIn("expired", self.overlay._state_lbl.text())
        self.overlay._on_status_failed(self.pairing_id)
        self.assertIn("Unable to check pairing", self.overlay._state_lbl.text())
        closed = []
        self.overlay.closed.connect(lambda: closed.append(True))
        self.overlay._do_close()
        self.assertEqual([True], closed)

    def test_advanced_setup_is_available_only_inside_pairing_surface(self):
        self.overlay._do_close()
        self.overlay.deleteLater()
        self.overlay = AndroidPairingOverlay()
        self.overlay._on_preparation_failed(EndpointPreparationError(
            EndpointStage.DNS,
            "The secure tunnel address could not be resolved.",
            detail="gaierror",
            endpoint="https://example.trycloudflare.com",
        ))
        self.overlay.show()
        self.overlay._manual_pairing()
        self.assertTrue(self.overlay._details.isVisible())
        self.assertIn("example.trycloudflare.com", self.overlay._url_lbl.text())
        self.assertIn("gaierror", self.overlay._diag_lbl.text())

    def test_pair_button_opens_manual_connection_without_creating_a_session(self):
        calls = []

        class Signal:
            def connect(self, callback):
                self.callback = callback

        class FakeOverlay:
            _OW, _OH = 500, 570

            def __init__(self, *args, **kwargs):
                calls.append((args, kwargs))
                self.closed = Signal()
                self._preparation_progress = type("Progress", (), {"emit": lambda self, stage: None})()

            def set_new_pairing_callback(self, callback): self.new = callback
            def set_pairing_status_callback(self, callback): self.status = callback
            def set_pairing_approve_callback(self, callback): self.approve = callback
            def set_pairing_cancel_callback(self, callback): self.cancel = callback
            def setGeometry(self, *args): self.geometry = args
            def show(self): self.shown = True
            def begin_preparation(self): self.started = True

        class Surface:
            def width(self): return 900
            def height(self): return 700

        class Log:
            def append_log(self, message): pass

        class Window:
            on_android_pairing_gateway = staticmethod(lambda: "https://stored.gateway")
            on_android_pairing_clicked = staticmethod(lambda gateway, progress: {
                "payload": "payload", "gatewayUrl": gateway,
                "pairingId": "pair_123456789012", "code": "12345678",
            })
            on_android_pairing_status = staticmethod(lambda gateway, pairing_id: {})
            on_android_pairing_approve = staticmethod(lambda gateway, pairing_id: {})
            on_android_pairing_cancel = staticmethod(lambda: None)
            _android_pairing_overlay = None
            _log = Log()

            def centralWidget(self): return Surface()

        window = Window()
        with patch("ui.AndroidPairingOverlay", FakeOverlay), patch.object(
            QInputDialog, "getText"
        ) as prompt:
            MainWindow._open_android_pairing(window)

        prompt.assert_not_called()
        self.assertEqual((), calls[0][0])
        self.assertTrue(calls[0][1]["manual_mode"])
        self.assertFalse(hasattr(window._android_pairing_overlay, "started"))
        result = window._android_pairing_overlay.new("https://fresh.trycloudflare.com")
        self.assertEqual("https://fresh.trycloudflare.com", result["gatewayUrl"])

    def test_manual_mode_requires_https_and_displays_real_pairing_values(self):
        self.overlay._do_close()
        self.overlay.deleteLater()
        self.overlay = AndroidPairingOverlay(manual_mode=True)
        self.overlay.show()
        calls = []
        self.overlay.set_new_pairing_callback(lambda url: calls.append(url) or {
            "payload": self.payload,
            "gatewayUrl": url,
            "pairingId": self.pairing_id,
            "code": "12345678",
        })
        self.overlay.begin_preparation()
        self.assertIn("HTTPS", self.overlay._state_lbl.text())
        self.assertEqual([], calls)
        self.overlay._gateway_input.setText("https://fresh.trycloudflare.com")
        self.overlay.begin_preparation()
        self.assertTrue(self._wait_until(lambda: self.overlay._ready))
        self.assertEqual(["https://fresh.trycloudflare.com"], calls)
        self.assertTrue(self.overlay._details.isVisible())
        self.assertEqual(self.pairing_id, self.overlay._pairing_id_lbl.text())
        self.assertEqual("12345678", self.overlay._key_lbl.text())
        self.assertFalse(self.overlay._qr_label.isVisible())
        copy_id = next(button for button in self.overlay.findChildren(QPushButton)
                       if button.accessibleName() == "Copy Pairing ID")
        copy_id.click()
        self.assertEqual(self.pairing_id, QApplication.clipboard().text())
        self.overlay.begin_preparation()
        self.assertEqual(1, len(calls))

    def test_retry_after_preparation_failure_is_async_and_reuses_same_ui(self):
        attempts = []

        def prepare():
            attempts.append(threading.get_ident())
            if len(attempts) == 1:
                raise RuntimeError("diagnostic detail")
            return {
                "payload": self.payload,
                "gatewayUrl": "https://gateway.example",
                "pairingId": self.pairing_id,
                "code": "12345678",
            }

        cancelled = []
        self.overlay._do_close()
        self.overlay.deleteLater()
        self.overlay = AndroidPairingOverlay()
        self.overlay.set_new_pairing_callback(prepare)
        self.overlay.set_pairing_cancel_callback(lambda: cancelled.append(True))
        self.overlay.begin_preparation()
        self.assertTrue(self._wait_until(lambda: not self.overlay._preparing))
        self.assertIn("Secure connection failed", self.overlay._state_lbl.text())

        self.overlay._refresh_pairing()
        self.assertTrue(self._wait_until(lambda: self.overlay._ready))
        self.assertEqual(2, len(attempts))
        self.assertNotEqual(threading.get_ident(), attempts[1])
        self.assertEqual([True], cancelled)

    def test_cancellation_invalidates_preparation_and_calls_cleanup(self):
        cancelled = []
        self.overlay.set_pairing_cancel_callback(lambda: cancelled.append(True))
        generation = self.overlay._preparation_generation
        self.overlay._do_close()
        self.assertEqual([True], cancelled)
        self.assertGreater(self.overlay._preparation_generation, generation)


if __name__ == "__main__":
    unittest.main()
