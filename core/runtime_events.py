"""Thin runtime-to-UI compatibility boundary.

This module intentionally does not schedule, queue, transform, or publish
events.  It forwards the existing synchronous calls to the existing UI facade,
which retains ownership of Qt signal marshaling and cosmetic HUD updates.
"""

from __future__ import annotations

from typing import Any, Protocol


class RuntimeEvents(Protocol):
    """The runtime-to-UI operations currently used by ``XenoXLive``."""

    def set_state(self, state: str) -> None: ...
    def write_log(self, text: str) -> None: ...
    def set_audio_level(self, level: float) -> None: ...
    def push_visemes(self, frames: Any, hop: float, at: float) -> None: ...
    def show_content(self, title: str, text: str) -> None: ...
    def show_confirm(self, title: str, detail: str, token: str) -> None: ...
    def hide_confirm(self, token: str) -> None: ...
    def prompt_reconfig(self) -> None: ...


class XenoXUIRuntimeEventsAdapter:
    """Forward runtime events unchanged to the existing ``XenoXUI`` facade."""

    def __init__(self, ui: Any):
        self._ui = ui

    def set_state(self, state: str) -> None:
        self._ui.set_state(state)

    def write_log(self, text: str) -> None:
        self._ui.write_log(text)

    def set_audio_level(self, level: float) -> None:
        self._ui.set_audio_level(level)

    def push_visemes(self, frames: Any, hop: float, at: float) -> None:
        self._ui.push_visemes(frames, hop, at)

    def show_content(self, title: str, text: str) -> None:
        self._ui.show_content(title, text)

    def show_confirm(self, title: str, detail: str, token: str) -> None:
        self._ui.show_confirm(title, detail, token)

    def hide_confirm(self, token: str) -> None:
        self._ui.hide_confirm(token)

    def prompt_reconfig(self) -> None:
        self._ui.prompt_reconfig()
