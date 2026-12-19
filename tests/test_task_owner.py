import asyncio
import unittest

from core.task_owner import OwnedTasks


class OwnedTasksTests(unittest.TestCase):
    def test_tracks_and_removes_completed_task(self):
        async def run():
            owner = OwnedTasks("application")
            task = owner.create(asyncio.sleep(0, result=7), name="done")
            self.assertEqual(1, owner.pending_count)
            self.assertEqual(7, await task)
            await asyncio.sleep(0)
            self.assertEqual(0, owner.pending_count)

        asyncio.run(run())

    def test_cancel_and_wait_cancels_owned_tasks_and_is_repeatable(self):
        async def run():
            owner = OwnedTasks("session")
            stopped = asyncio.Event()

            async def worker():
                try:
                    await asyncio.sleep(60)
                finally:
                    stopped.set()

            task = owner.create(worker(), name="worker")
            await asyncio.sleep(0)
            await owner.cancel_and_wait()
            await owner.cancel_and_wait()
            self.assertTrue(task.cancelled())
            self.assertTrue(stopped.is_set())
            self.assertEqual(0, owner.pending_count)

        asyncio.run(run())

    def test_task_exception_is_observed_and_logged(self):
        async def run():
            logs = []
            owner = OwnedTasks("application", logs.append)

            async def fail():
                raise ValueError("boom")

            task = owner.create(fail(), name="failure")
            with self.assertRaises(ValueError):
                await task
            await asyncio.sleep(0)
            self.assertEqual(0, owner.pending_count)
            self.assertEqual(
                ["[Tasks:application] application:failure failed: boom"], logs
            )

        asyncio.run(run())

    def test_closed_owner_rejects_new_task_without_coroutine_warning(self):
        async def run():
            owner = OwnedTasks("session")
            await owner.cancel_and_wait()
            with self.assertRaisesRegex(RuntimeError, "is closed"):
                owner.create(asyncio.sleep(0), name="late")

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
