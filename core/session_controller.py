"""Minimal provider-session lifecycle scope for the desktop runtime.

Reconnect policy, configuration, resumption state, audio, tools, and UI remain
with ``XenoXLive``.  This controller only preserves the existing nesting of a
provider connection and its session TaskGroup.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator


class SessionController:
    """Enter one provider session with the existing session-task boundary."""

    @asynccontextmanager
    async def session_scope(self, connection: Any, shutdown_watcher=None) -> AsyncIterator[tuple[Any, Any]]:
        """Yield ``(session, task_group)`` with current cancellation semantics."""
        if shutdown_watcher is None:
            async with connection as session, asyncio.TaskGroup() as task_group:
                yield session, task_group
            return

        # Watch the handshake as well as the established session.
        async with asyncio.TaskGroup() as lifecycle:
            watcher = lifecycle.create_task(shutdown_watcher())
            try:
                async with connection as session, asyncio.TaskGroup() as task_group:
                    yield session, task_group
            finally:
                watcher.cancel()
