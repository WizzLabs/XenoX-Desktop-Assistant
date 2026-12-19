"""Explicit lifetime registration for the existing desktop runtime.

This is deliberately descriptive plus a tiny TaskGroup helper.  It does not
start, stop, schedule, or re-home services beyond preserving the caller's
existing session-task creation order.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Iterable


class RuntimeLifetime(str, Enum):
    APPLICATION_RUNTIME = "application_runtime"
    SESSION_RUNTIME = "session_runtime"
    TASK_SCOPED = "task_scoped"
    DETACHED_BUT_APPLICATION_OWNED = "detached_but_application_owned"
    DETACHED_BUT_SESSION_OWNED = "detached_but_session_owned"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class RuntimeComponent:
    name: str
    lifetime: RuntimeLifetime
    detail: str


RUNTIME_COMPONENTS = (
    RuntimeComponent("desktop_ui_event_loop", RuntimeLifetime.APPLICATION_RUNTIME,
                     "Created by main() and persists until the desktop UI exits."),
    RuntimeComponent("runtime_events_adapter", RuntimeLifetime.APPLICATION_RUNTIME,
                     "Created with XenoXLive and reused across Live reconnects."),
    RuntimeComponent("confirmation_and_trim_bindings", RuntimeLifetime.APPLICATION_RUNTIME,
                     "Bound once before the Live connection loop."),
    RuntimeComponent("audio_device_prefetch", RuntimeLifetime.APPLICATION_RUNTIME,
                     "One daemon startup probe, independent of Live sessions."),
    RuntimeComponent("device_gateway_transports", RuntimeLifetime.APPLICATION_RUNTIME,
                     "Lazy singleton transports survive Live reconnects once created by device actions."),
    RuntimeComponent("wake_ptt_state_and_workers", RuntimeLifetime.APPLICATION_RUNTIME,
                     "Runtime state and optional daemon workers are not recreated by Live reconnects."),
    RuntimeComponent("system_monitor_state", RuntimeLifetime.APPLICATION_RUNTIME,
                     "Persistent SystemMonitor preserves cooldown state across sessions."),
    RuntimeComponent("proactive_engine_state", RuntimeLifetime.APPLICATION_RUNTIME,
                     "Persistent ProactiveEngine survives Live reconnects."),
    RuntimeComponent("gemini_live_connection", RuntimeLifetime.SESSION_RUNTIME,
                     "The async Live connection context defines one session."),
    RuntimeComponent("reconnect_watcher", RuntimeLifetime.SESSION_RUNTIME,
                     "Child of the Live TaskGroup."),
    RuntimeComponent("realtime_sender", RuntimeLifetime.SESSION_RUNTIME,
                     "Child of the Live TaskGroup using the session output queue."),
    RuntimeComponent("microphone_listener", RuntimeLifetime.SESSION_RUNTIME,
                     "Child of the Live TaskGroup owning the input stream."),
    RuntimeComponent("tool_dispatcher", RuntimeLifetime.SESSION_RUNTIME,
                     "Serialized tool calls owned by the active Live TaskGroup."),
    RuntimeComponent("gemini_receiver", RuntimeLifetime.SESSION_RUNTIME,
                     "Child of the Live TaskGroup reading the Live session."),
    RuntimeComponent("speaker_player", RuntimeLifetime.SESSION_RUNTIME,
                     "Child of the Live TaskGroup owning the output stream."),
    RuntimeComponent("system_monitor_task", RuntimeLifetime.SESSION_RUNTIME,
                     "Child of the Live TaskGroup; reads persistent monitor state."),
    RuntimeComponent("background_monitor_task", RuntimeLifetime.SESSION_RUNTIME,
                     "Child of the Live TaskGroup and sends through the active session."),
    RuntimeComponent("proactive_task", RuntimeLifetime.SESSION_RUNTIME,
                     "Child of the Live TaskGroup and sends through the active session."),
    RuntimeComponent("sleep_watcher", RuntimeLifetime.SESSION_RUNTIME,
                     "Child of the Live TaskGroup while wake mode is active or inactive."),
)


@dataclass(frozen=True)
class SessionTaskRegistration:
    component: str
    create: Callable[[], Any]


def register_session_tasks(task_group: Any, registrations: Iterable[SessionTaskRegistration]) -> None:
    """Create registered session tasks in the supplied order, unchanged."""
    for registration in registrations:
        task_group.create_task(registration.create())


def components_for(lifetime: RuntimeLifetime) -> tuple[RuntimeComponent, ...]:
    return tuple(component for component in RUNTIME_COMPONENTS if component.lifetime is lifetime)
