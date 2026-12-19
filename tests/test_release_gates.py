import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from core.execution import Journal
from core.session_controller import SessionController
from memory.settings_repository import Settings
from tools.preferences import export_file, import_file


class ReleaseTests(unittest.TestCase):
    def test_review_preserves_failure_and_does_not_repeat(self):
        with tempfile.TemporaryDirectory() as root:
            journal = Journal(Path(root) / "steps.sqlite")
            batch = journal.plan([SimpleNamespace(name="open_app", id="test")])
            journal.record(batch, 0, "running")
            with self.assertRaises(ValueError):
                journal.acknowledge(journal.outstanding())
            journal.close_batch(batch)
            journal.acknowledge(journal.reviewable())
            self.assertEqual(journal.outstanding(), [])
            self.assertEqual(journal.recent()[0][-1], "reviewed_unknown")

    def test_shutdown_during_connection(self):
        class Stop(Exception):
            pass

        async def check():
            started = asyncio.Event()
            stopped = asyncio.Event()
            class Connection:
                async def __aenter__(self):
                    started.set()
                    try:
                        await asyncio.Future()
                    finally:
                        stopped.set()

                async def __aexit__(self, *args):
                    raise AssertionError("Never connected")
            async def watcher():
                await started.wait()
                raise Stop()
            with self.assertRaises(ExceptionGroup) as caught:
                async with SessionController().session_scope(Connection(), watcher):
                    self.fail("Unexpected connection")
            self.assertIsInstance(caught.exception.exceptions[0], Stop)
            self.assertTrue(stopped.is_set())

        asyncio.run(asyncio.wait_for(check(), 2))

    def test_preferences_exclude_private_fields_and_reject_injected_settings(self):
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / "prefs.json"
            repository = Mock()
            repository.load.return_value = Settings.from_mapping({
                "voice_name": "Puck", "plugin_config": {"token": "private"},
                "user_name": "private", "llm_url": "private"})
            export_file(repository, file)
            self.assertNotIn("private", file.read_text())
            import_file(repository, file)
            self.assertEqual(repository.update.call_args.args[0]["voice_name"], "Puck")
            data = json.loads(file.read_text())
            data["preferences"]["plugins_enabled"] = {"unsafe": True}
            file.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                import_file(repository, file)
            repository.update.assert_called_once()



class BrowserDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_smart_click_never_replays_after_dispatch_timeout(self):
        from unittest.mock import AsyncMock, call
        from actions.browser_control import _BrowserSession
        page = Mock()
        locator = page.get_by_role.return_value
        locator.count = AsyncMock(return_value=1)
        locator.first.click = AsyncMock(side_effect=[None, TimeoutError()])
        session = SimpleNamespace(_get_page=AsyncMock(return_value=page))
        result = await _BrowserSession.smart_click(session, "Submit")
        self.assertIn("unverified", result)
        self.assertEqual(locator.first.click.await_args_list,
                         [call(trial=True, timeout=5000), call(timeout=5000)])
        page.get_by_text.return_value.count.assert_not_called()

    async def test_smart_type_stops_after_uncertain_fill(self):
        from unittest.mock import AsyncMock
        from actions.browser_control import _BrowserSession
        page=Mock()
        first=page.get_by_placeholder.return_value.first
        first.count=AsyncMock(return_value=1)
        first.fill=AsyncMock(side_effect=TimeoutError())
        session=SimpleNamespace(_get_page=AsyncMock(return_value=page))
        outcome=await _BrowserSession.smart_type(session,"Query","example")
        self.assertIn("unverified",outcome)
        first.fill.assert_awaited_once()
        page.get_by_label.return_value.first.count.assert_not_called()
