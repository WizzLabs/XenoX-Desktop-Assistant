import asyncio
import unittest

from core.runtime_lifetime import SessionTaskRegistration, register_session_tasks
from core.session_controller import SessionController


class _Connection:
    def __init__(self, events):
        self.events = events
        self.session = object()
        self.exit_type = None

    async def __aenter__(self):
        self.events.append("connection-enter")
        return self.session

    async def __aexit__(self, exc_type, _exc, _traceback):
        self.exit_type = exc_type
        self.events.append("connection-exit")


class SessionControllerTests(unittest.TestCase):
    def test_scope_enters_connection_then_runs_registered_tasks_in_order(self):
        events = []
        connection = _Connection(events)

        async def task(name):
            events.append(name)

        async def run():
            async with SessionController().session_scope(connection) as (session, task_group):
                self.assertIs(connection.session, session)
                events.append("scope-body")
                register_session_tasks(task_group, [
                    SessionTaskRegistration("first", lambda: task("first-task")),
                    SessionTaskRegistration("second", lambda: task("second-task")),
                ])

        asyncio.run(run())

        self.assertEqual(
            ["connection-enter", "scope-body", "first-task", "second-task", "connection-exit"],
            events,
        )
        self.assertIsNone(connection.exit_type)

    def test_taskgroup_exception_propagates_out_of_the_connection_scope(self):
        events = []
        connection = _Connection(events)

        async def fail():
            raise RuntimeError("session task failure")

        async def run():
            async with SessionController().session_scope(connection) as (_session, task_group):
                register_session_tasks(task_group, [
                    SessionTaskRegistration("failing", fail),
                ])

        with self.assertRaises(ExceptionGroup) as raised:
            asyncio.run(run())

        self.assertIsInstance(raised.exception.exceptions[0], RuntimeError)
        self.assertIsNotNone(connection.exit_type)

    def test_cancellation_is_not_swallowed(self):
        events = []
        connection = _Connection(events)

        async def run_until_cancelled():
            async with SessionController().session_scope(connection) as (_session, task_group):
                task_group.create_task(asyncio.sleep(60))
                await asyncio.sleep(60)

        async def cancel():
            task = asyncio.create_task(run_until_cancelled())
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        asyncio.run(cancel())
        self.assertIsNotNone(connection.exit_type)


if __name__ == "__main__":
    unittest.main()
