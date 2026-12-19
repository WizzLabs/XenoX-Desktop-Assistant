"""Small explicit owner for asyncio tasks outside a TaskGroup."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any


class OwnedTasks:
    """Track, observe, and cooperatively cancel owner-lifetime tasks."""

    def __init__(self, owner: str, logger: Callable[[str], None] = print):
        self.owner = owner
        self._logger = logger
        self._tasks: set[asyncio.Task[Any]] = set()
        self._closed = False

    def create(self, awaitable: Awaitable[Any], *, name: str) -> asyncio.Task[Any]:
        if self._closed:
            if asyncio.iscoroutine(awaitable):
                awaitable.close()
            raise RuntimeError(f"task owner {self.owner!r} is closed")
        task = asyncio.create_task(awaitable, name=f"{self.owner}:{name}")
        self._tasks.add(task)
        task.add_done_callback(self._observe)
        return task

    def _observe(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        try:
            error = task.exception()
        except asyncio.CancelledError:
            return
        if error is not None:
            self._logger(f"[Tasks:{self.owner}] {task.get_name()} failed: {error}")

    @property
    def pending_count(self) -> int:
        return sum(not task.done() for task in self._tasks)

    async def cancel_and_wait(self) -> None:
        self._closed = True
        tasks = tuple(self._tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

