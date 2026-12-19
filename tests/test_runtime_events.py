import unittest

from core.runtime_events import XenoXUIRuntimeEventsAdapter


class _FakeUI:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def record(*args):
            self.calls.append((name, args))
        return record


class RuntimeEventsTests(unittest.TestCase):
    def test_adapter_forwards_existing_ui_events_unchanged_and_in_order(self):
        ui = _FakeUI()
        events = XenoXUIRuntimeEventsAdapter(ui)
        frames = [(0.4, 0.2, -0.1)]

        events.set_state("LISTENING")
        events.write_log("SYS: ready")
        events.set_audio_level(0.25)
        events.push_visemes(frames, 0.02, 12.5)
        events.show_content("TITLE", "body")
        events.show_confirm("Confirm", "detail", "id")
        events.hide_confirm("id")
        events.prompt_reconfig()

        self.assertEqual([
            ("set_state", ("LISTENING",)),
            ("write_log", ("SYS: ready",)),
            ("set_audio_level", (0.25,)),
            ("push_visemes", (frames, 0.02, 12.5)),
            ("show_content", ("TITLE", "body")),
            ("show_confirm", ("Confirm", "detail", "id")),
            ("hide_confirm", ("id",)),
            ("prompt_reconfig", ()),
        ], ui.calls)

    def test_adapter_does_not_change_ui_exceptions(self):
        class FailingUI:
            def set_state(self, _state):
                raise RuntimeError("existing failure")

        with self.assertRaisesRegex(RuntimeError, "existing failure"):
            XenoXUIRuntimeEventsAdapter(FailingUI()).set_state("SLEEPING")


if __name__ == "__main__":
    unittest.main()
