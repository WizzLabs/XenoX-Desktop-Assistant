"""Provider-agnostic session PCM output playback."""

from __future__ import annotations

import asyncio
from typing import Any, Callable


class AudioPlaybackService:
    """Owns one output stream, batching and writing already-produced PCM."""

    def __init__(self, stream_factory: Callable[[Any], Any], resolve_device: Callable[[str, str], Any],
                 output_device_name: Callable[[], str], notify: Callable[[str], None],
                 logger: Callable[[str], None]):
        self._stream_factory = stream_factory
        self._resolve_device = resolve_device
        self._output_device_name = output_device_name
        self._notify = notify
        self._logger = logger

    async def play(self, queue: asyncio.Queue, turn_done: asyncio.Event | None,
                   set_speaking: Callable[[bool], None], before_write: Callable[[bytes], None],
                   after_open: Callable[[Any], None] | None = None) -> None:
        name = self._output_device_name()
        device = self._resolve_device(name, "output")
        if device is not None:
            self._logger(f"[XenoX] 🔊 Output device: {name}")
        try:
            stream = self._stream_factory(device)
        except Exception as error:
            if device is None:
                raise
            self._logger(f"[XenoX] ⚠️  Output device '{name}' failed: {error} — using default")
            self._notify(f"SYS: Speaker '{name}' unavailable — using system default.")
            stream = self._stream_factory(None)
        if after_open is not None:
            after_open(stream)
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    if turn_done and turn_done.is_set() and queue.empty():
                        set_speaking(False)
                        turn_done.clear()
                    continue
                set_speaking(True)
                batch = bytearray(chunk)
                while len(batch) < 9600:
                    try:
                        batch.extend(queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break
                data = bytes(batch)
                before_write(data)
                try:
                    await asyncio.to_thread(stream.write, data)
                except (RuntimeError, asyncio.CancelledError):
                    break
        except Exception as error:
            self._logger(f"[XenoX] ❌ Play: {error}")
            raise
        finally:
            set_speaking(False)
            stream.stop()
            stream.close()
