"""Offline characterization of XenoXLive._listen_audio's current callback."""

import asyncio
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

import main


class _Events:
    def __init__(self, order):
        self.order = order
        self.levels = []
        self.logs = []

    def set_audio_level(self, level):
        self.order.append("level")
        self.levels.append(level)

    def write_log(self, text):
        self.logs.append(text)


class _Detector:
    def __init__(self, order):
        self.order = order
        self.frames = []

    def feed(self, frame):
        self.order.append("wake-feed")
        self.frames.append(frame)


class _Echo:
    def __init__(self, order, *, result=False, error=None, history=False):
        self.order = order
        self.result = result
        self.error = error
        self._hist = [object()] if history else []

    def is_user_speech(self, *_args):
        self.order.append("echo-check")
        if self.error:
            raise self.error
        return self.result

    def reset(self):
        self.order.append("echo-reset")
        self._hist.clear()


class _InputStream:
    def __init__(self, events):
        self.events = events

    def __enter__(self):
        self.events.append("stream-enter")
        return self

    def __exit__(self, *_args):
        self.events.append("stream-exit")


class MicrophoneCallbackCharacterizationTests(unittest.TestCase):
    @staticmethod
    def _runtime(**overrides):
        order = []
        runtime = main.XenoXLive.__new__(main.XenoXLive)
        runtime._wake_enabled = False
        runtime._awake = True
        runtime._wake_detector = _Detector(order)
        runtime._speaking_lock = threading.Lock()
        runtime._is_speaking = False
        runtime._tail_until = 0.0
        runtime._echo = _Echo(order)
        runtime._ptt_enabled = False
        runtime._ptt_held = False
        runtime.ui = SimpleNamespace(muted=False)
        runtime.events = _Events(order)
        for name, value in overrides.items():
            setattr(runtime, name, value)
        return runtime, order

    def _exercise(self, runtime, frame=None, *, selected_device=None,
                  fail_selected=False):
        frame = frame if frame is not None else np.full((64, 1), 1000, dtype=np.int16)

        async def run():
            runtime.out_queue = asyncio.Queue()
            captured = {}
            opened = []

            def input_stream(**kwargs):
                opened.append(kwargs["device"])
                if fail_selected and kwargs["device"] == selected_device:
                    raise OSError("selected input unavailable")
                captured["callback"] = kwargs["callback"]
                return _InputStream(runtime.events.order)

            with (
                patch.object(main, "get_input_device", return_value="Configured Mic"),
                patch.object(main.audio_devices, "resolve", return_value=selected_device),
                patch.object(main.sd, "InputStream", side_effect=input_stream),
            ):
                task = asyncio.create_task(runtime._listen_audio())
                for _ in range(20):
                    if "callback" in captured:
                        break
                    await asyncio.sleep(0)
                self.assertIn("callback", captured)
                captured["callback"](frame, len(frame), None, None)
                await asyncio.sleep(0)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            queued = []
            while not runtime.out_queue.empty():
                queued.append(runtime.out_queue.get_nowait())
            return queued, opened

        return asyncio.run(run())

    def test_asleep_with_wake_enabled_feeds_detector_then_returns(self):
        runtime, order = self._runtime(_wake_enabled=True, _awake=False)
        queued, _ = self._exercise(runtime)

        self.assertEqual(["stream-enter", "wake-feed", "stream-exit"], order)
        self.assertEqual([], queued)
        self.assertEqual([], runtime.events.levels)

    def test_awake_state_is_not_a_gate_when_wake_word_is_disabled(self):
        runtime, order = self._runtime(_wake_enabled=False, _awake=False)
        frame = np.full((64, 1), 1200, dtype=np.int16)
        queued, _ = self._exercise(runtime, frame)

        self.assertEqual(frame.tobytes(), queued[0]["data"])
        self.assertEqual("audio/pcm", queued[0]["mime_type"])
        self.assertEqual(1, len(runtime.events.levels))
        self.assertNotIn("wake-feed", order)

    def test_speaking_returns_before_echo_ptt_and_level_reporting(self):
        runtime, order = self._runtime(_is_speaking=True, _ptt_enabled=True)
        runtime._echo = _Echo(order, history=True)
        runtime._tail_until = time.monotonic() + 10
        queued, _ = self._exercise(runtime)

        self.assertEqual([], queued)
        self.assertNotIn("echo-check", order)
        self.assertNotIn("echo-reset", order)
        self.assertNotIn("level", order)

    def test_echo_tail_is_consulted_before_ptt_and_echo_rejection_returns(self):
        runtime, order = self._runtime(_ptt_enabled=True, _ptt_held=False)
        runtime._echo = _Echo(order, result=False, history=True)
        runtime._tail_until = time.monotonic() + 10
        queued, _ = self._exercise(runtime)

        self.assertEqual([], queued)
        self.assertIn("echo-check", order)
        self.assertNotIn("level", order)

    def test_echo_tail_user_speech_clears_tail_then_reaches_handoff(self):
        runtime, order = self._runtime()
        runtime._echo = _Echo(order, result=True, history=True)
        runtime._tail_until = time.monotonic() + 10
        queued, _ = self._exercise(runtime)

        self.assertEqual(1, len(queued))
        self.assertEqual(0.0, runtime._tail_until)
        self.assertLess(order.index("echo-check"), order.index("level"))

    def test_echo_tail_error_drops_frame_without_reaching_later_gates(self):
        runtime, order = self._runtime(_ptt_enabled=True, _ptt_held=True)
        runtime._echo = _Echo(order, error=RuntimeError("classification failed"), history=True)
        runtime._tail_until = time.monotonic() + 10
        queued, _ = self._exercise(runtime)

        self.assertEqual([], queued)
        self.assertIn("echo-check", order)
        self.assertNotIn("level", order)

    def test_expired_echo_history_resets_before_ptt_rejects_frame(self):
        runtime, order = self._runtime(_ptt_enabled=True, _ptt_held=False)
        runtime._echo = _Echo(order, history=True)
        queued, _ = self._exercise(runtime)

        self.assertEqual([], queued)
        self.assertIn("echo-reset", order)
        self.assertNotIn("level", order)

    def test_ptt_and_mute_gates_each_suppress_handoff_and_level(self):
        cases = (
            {"_ptt_enabled": True, "_ptt_held": False},
            {"ui": SimpleNamespace(muted=True)},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                runtime, order = self._runtime(**overrides)
                queued, _ = self._exercise(runtime)
                self.assertEqual([], queued)
                self.assertNotIn("level", order)

    def test_muted_microphone_skips_local_wake_detector(self):
        runtime, order = self._runtime(_wake_enabled=True, _awake=False, ui=SimpleNamespace(muted=True))
        queued, _ = self._exercise(runtime)
        self.assertEqual([], queued)
        self.assertNotIn("wake-feed", order)

    def test_held_ptt_allows_normal_pcm_handoff(self):
        runtime, _ = self._runtime(_ptt_enabled=True, _ptt_held=True)
        queued, _ = self._exercise(runtime)

        self.assertEqual(1, len(queued))
        self.assertEqual(1, len(runtime.events.levels))

    def test_selected_input_failure_falls_back_to_default_and_reports_it(self):
        runtime, _ = self._runtime()
        queued, opened = self._exercise(
            runtime, selected_device=7, fail_selected=True
        )

        self.assertEqual([7, None], opened)
        self.assertEqual(1, len(queued))
        self.assertEqual(
            ["SYS: Microphone 'Configured Mic' unavailable — using system default."],
            runtime.events.logs,
        )


if __name__ == "__main__":
    unittest.main()
