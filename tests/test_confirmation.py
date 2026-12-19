import threading
import unittest
from unittest.mock import Mock, patch

from core import confirm


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.show = Mock()
        self.hide = Mock()
        bindings = patch.multiple(confirm, _pending=None, _show_cb=self.show,
                                  _hide_cb=self.hide, _log_cb=None)
        bindings.start()
        self.addCleanup(bindings.stop)

    def ask(self, action):
        confirm.request("same", "Title", "Detail", action)
        return self.show.call_args.args[-1]

    def test_overlap_cancel_and_replay(self):
        action = Mock()
        first = self.ask(action)
        self.ask(action)
        self.show.assert_called_once()
        confirm.resolve(False, first)
        done = threading.Event()
        second = self.ask(done.set)
        confirm.resolve(True, first)
        self.assertTrue(confirm.is_current(second))
        confirm.resolve(True, second)
        confirm.resolve(True, second)
        self.assertTrue(done.wait(2))
        self.assertEqual(self.hide.call_count, 2)
        action.assert_not_called()

    def test_expired_click_cannot_authorize_replacement(self):
        action = Mock()
        with patch.object(confirm.time, "monotonic", return_value=0) as clock:
            first = self.ask(action)
            clock.return_value = confirm.TIMEOUT_SECONDS
            second = self.ask(action)
            confirm.resolve(True, first)
            self.assertTrue(confirm.is_current(second))
            clock.return_value *= 2
            confirm.resolve(True, second)
        action.assert_not_called()
        self.assertFalse(confirm.is_current(second))

    def test_display_failure_clears_request(self):
        self.show.side_effect = RuntimeError("offline")
        self.ask(Mock())
        self.assertEqual(confirm.pending_title(), "")
