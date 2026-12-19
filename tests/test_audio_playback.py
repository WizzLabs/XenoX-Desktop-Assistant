"""Deterministic lifecycle coverage for session PCM output playback."""

import asyncio
import unittest

from core.audio_playback import AudioPlaybackService


class _Stream:
    def __init__(self, fail_write=False):
        self.fail_write = fail_write
        self.writes = []
        self.stopped = False
        self.closed = False
        self.latency = 0.25

    def write(self, data):
        if self.fail_write:
            raise RuntimeError("device stopped")
        self.writes.append(data)

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class AudioPlaybackServiceTests(unittest.TestCase):
    def _service(self, factory, resolve=lambda name, direction: "chosen",
                 name=lambda: "Speakers"):
        self.logs = []
        self.notifications = []
        return AudioPlaybackService(factory, resolve, name,
                                    self.notifications.append, self.logs.append)

    def test_submits_batched_pcm_and_cleans_up_on_cancellation(self):
        stream = _Stream()
        service = self._service(lambda device: stream)

        async def run():
            queue = asyncio.Queue()
            await queue.put(b"a" * 4800)
            await queue.put(b"b" * 4800)
            speaking = []
            prepared = []
            task = asyncio.create_task(
                service.play(queue, None, speaking.append, prepared.append)
            )
            for _ in range(50):
                if stream.writes:
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            return speaking, prepared

        speaking, prepared = asyncio.run(run())
        self.assertEqual(stream.writes, [b"a" * 4800 + b"b" * 4800])
        self.assertEqual(prepared, stream.writes)
        self.assertEqual(speaking, [True, False])
        self.assertTrue(stream.stopped)
        self.assertTrue(stream.closed)

    def test_falls_back_to_default_output_after_selected_device_failure(self):
        stream = _Stream(fail_write=True)
        devices = []

        def factory(device):
            devices.append(device)
            if device == "chosen":
                raise OSError("exclusive device")
            return stream

        service = self._service(factory)

        async def run():
            queue = asyncio.Queue()
            await queue.put(b"pcm")
            await service.play(queue, None, lambda value: None, lambda data: None)

        asyncio.run(run())
        self.assertEqual(devices, ["chosen", None])
        self.assertEqual(
            self.notifications,
            ["SYS: Speaker 'Speakers' unavailable — using system default."],
        )
        self.assertTrue(stream.stopped)
        self.assertTrue(stream.closed)

    def test_turn_complete_clears_after_queue_is_drained(self):
        stream = _Stream()
        service = self._service(lambda device: stream)

        async def run():
            queue = asyncio.Queue()
            turn_done = asyncio.Event()
            turn_done.set()
            speaking = []
            task = asyncio.create_task(
                service.play(queue, turn_done, speaking.append, lambda data: None)
            )
            await asyncio.sleep(0.12)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            return speaking, turn_done.is_set()

        speaking, still_set = asyncio.run(run())
        self.assertFalse(still_set)
        self.assertIn(False, speaking)
        self.assertTrue(stream.stopped)
        self.assertTrue(stream.closed)

    def test_pre_write_failure_propagates_and_still_cleans_up(self):
        stream = _Stream()
        service = self._service(lambda device: stream)

        async def run():
            queue = asyncio.Queue()
            await queue.put(b"pcm")
            with self.assertRaisesRegex(ValueError, "analysis failed"):
                await service.play(queue, None, lambda value: None,
                                   lambda data: (_ for _ in ()).throw(ValueError("analysis failed")))

        asyncio.run(run())
        self.assertTrue(stream.stopped)
        self.assertTrue(stream.closed)
        self.assertIn("[XenoX] ❌ Play: analysis failed", self.logs)


if __name__ == "__main__":
    unittest.main()
