import asyncio
import sqlite3
import sys
import subprocess
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from actions import browser_control, computer_settings, file_controller as files, file_processor, reminder
from core import execution, tool_policy, undo
from main import XenoXLive


def call(identity):
    return SimpleNamespace(name="file_controller", args={"content": "private text"}, id=identity)


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "history.sqlite"
        self.journal = execution.Journal(self.path)

    def test_restart_duplicate_and_private_fields(self):
        batch = self.journal.plan([call("first-secret"), call("second-secret")])
        self.journal.record(batch, 0, "running")
        self.journal.record(batch, 0, "verified")
        self.journal.record(batch, 1, "running")
        reopened = execution.Journal(self.path)
        self.assertEqual(reopened.outstanding(), [(batch, 1, "file_controller", "running")])
        with self.assertRaises(sqlite3.IntegrityError):
            reopened.plan([call("new-first"), call("first-secret")])
        self.assertEqual(len(reopened.recent()), 2)
        self.assertNotIn(b"secret", self.path.read_bytes())
        self.assertNotIn(b"private text", self.path.read_bytes())
        with self.assertRaises(ValueError):
            reopened.plan([call(str(n)) for n in range(17)])

    async def test_unknown_effect_stops_plan_and_restart_replay(self):
        done = asyncio.Event()
        async def send(**kwargs):
            done.set()
        runtime = SimpleNamespace(
            _tool_queue=asyncio.Queue(), _journal=self.journal, _cancel_epoch=0,
            _shutdown_requested=False, _cancelled_tools=set(), _seen_tool_ids={},
            _execute_tool=AsyncMock(side_effect=[
                SimpleNamespace(response={"status":"verified"}),
                SimpleNamespace(response={"status":"unverified"})]),
            session=SimpleNamespace(send_tool_response=send), events=Mock(),
            _flush_pending_vision=AsyncMock())
        calls = [call("a"), call("b"), call("c")]
        runtime._tool_queue.put_nowait((0, calls))
        task = asyncio.create_task(XenoXLive._dispatch_tools(runtime))
        try:
            await asyncio.wait_for(done.wait(), 3)
            self.assertEqual([row[-1] for row in self.journal.recent()],
                             ["verified", "unverified", "skipped"])
            done.clear()
            runtime._seen_tool_ids.clear()
            runtime._tool_queue.put_nowait((0, calls))
            await asyncio.wait_for(done.wait(), 3)
            self.assertEqual(runtime._execute_tool.await_count, 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_delayed_exit_obeys_cancellation_and_session_replacement(self):
        runtime = SimpleNamespace(_shutdown_requested=False, _cancel_epoch=1, _cancelled_tools=set(),
            session=AsyncMock(), events=Mock(), request_shutdown=Mock(), ui=Mock())
        session = runtime.session
        async def cancel(delay):
            runtime._cancelled_tools.add("exit")
        with patch("main.asyncio.sleep", side_effect=cancel):
            await XenoXLive._finish_tool_shutdown(runtime, session, "exit", 1)
        runtime.session = AsyncMock()
        await XenoXLive._finish_tool_shutdown(runtime, session, "other", 1)
        runtime.request_shutdown.assert_not_called()
        runtime.ui._app.quit.assert_not_called()
        session.send_client_content.assert_awaited_once()

    async def test_cancel_running_worker(self):
        started = threading.Event()
        stop = threading.Event()
        side_effect = Mock()
        def work():
            started.set()
            execution.pause(10)
            side_effect()
        with execution.operation(stop):
            task = asyncio.create_task(execution.run(work))
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            stop.set()
            with self.assertRaises(execution.Stopped):
                await asyncio.wait_for(task, 1)
        side_effect.assert_not_called()

    async def test_cancel_owned_subprocess(self):
        stop = threading.Event()
        children = []
        spawn = subprocess.Popen
        def start(*args, **kwargs):
            child = spawn(*args, **kwargs)
            children.append(child)
            stop.set()
            return child
        with execution.operation(stop), patch.object(execution.subprocess, "Popen", side_effect=start):
            with self.assertRaises(execution.Stopped):
                await execution.run(execution.run_owned,
                                    [sys.executable, "-c", "import time; time.sleep(15)"], timeout=20)
        self.assertIsNotNone(children[0].poll())

    async def test_cancel_browser_future(self):
        future = Mock()
        stop = threading.Event()
        stop.set()
        with execution.operation(stop), self.assertRaises(execution.Stopped):
            execution.wait_browser(future, 2)
        future.cancel.assert_called_once()

    async def test_navigation_failure_does_not_claim_old_page(self):
        page = SimpleNamespace(url="https://old.example", goto=AsyncMock(side_effect=OSError()))
        session = SimpleNamespace(_get_page=AsyncMock(return_value=page))
        result = await browser_control._BrowserSession.go_to(session, "https://new.example")
        self.assertEqual(tool_policy.outcome(result), "failed")

    async def test_approval_invalidated_by_file_change(self):
        target = self.path.parent / "test.txt"
        target.write_text("one")
        async def decide(name, args):
            target.write_text("changed while waiting")
            return "approved"
        fc = call("one")
        fc.args = {"path":str(target), "action":"delete"}
        runtime = SimpleNamespace(_cancel_epoch=0, _shutdown_requested=False, events=Mock(),
            ui=SimpleNamespace(muted=False), speak=Mock(), _action_registry=Mock(),
            _plugin_registry=Mock())
        runtime._action_registry.scheduling.return_value = None
        runtime._plugin_registry.scheduling.return_value = None
        with patch.object(tool_policy, "authorize", decide):
            reply = await XenoXLive._execute_tool(runtime, fc)
        self.assertEqual(reply.response["status"], "failed")
        runtime._action_registry.run.assert_not_called()


class VerificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        roots = patch.object(files, "_SAFE_ROOTS", [self.root])
        roots.start()
        self.addCleanup(roots.stop)
        self.source = self.root / "a.txt"
        self.source.write_bytes(b"test")
        undo.clear()
        self.addCleanup(undo.clear)

    def test_copy_move_rename_and_undo(self):
        dst = self.root / "b.txt"
        src = str(self.source)
        for fn in (files.copy_file, files.move_file):
            self.assertIsInstance(fn(src, destination=str(dst)), tool_policy.VerifiedResult)
            self.assertEqual(dst.read_bytes(), b"test")
            self.assertIsInstance(undo.undo_last(), tool_policy.VerifiedResult)
            self.assertFalse(dst.exists())
            self.assertEqual(self.source.read_bytes(), b"test")
        self.assertIsInstance(files.rename_file(src, new_name=dst.name), tool_policy.VerifiedResult)
        dst.write_bytes(b"changed after move")
        self.assertEqual(tool_policy.outcome(undo.undo_last()), "failed")
        self.assertTrue(dst.exists())

    def test_cancel_mid_copy_cleans_staging(self):
        self.source.write_bytes(b"x" * 2_000_000)
        dst = self.root / "b"
        with patch.object(files, "checkpoint", side_effect=[None, None, execution.Stopped()]):
            with self.assertRaises(execution.Stopped):
                files.copy_file(str(self.source), destination=str(dst))
        self.assertEqual(list(self.root.iterdir()), [self.source])
        self.assertFalse(undo.can_undo())

    def test_partial_organization_can_undo_verified_prefix(self):
        (self.root / "b.txt").write_text("more")
        with patch.object(files, "_get_desktop", return_value=self.root), \
                patch.object(files, "checkpoint", side_effect=[None, None, execution.Stopped()]):
            with self.assertRaises(execution.Stopped):
                files.organize_desktop()
        self.assertEqual(len(list(self.root.glob("*.txt"))), 1)
        self.assertIsInstance(undo.undo_last(), tool_policy.VerifiedResult)
        self.assertEqual(len(list(self.root.glob("*.txt"))), 2)

    def test_false_trash_success_does_not_push_undo(self):
        with patch.object(files, "_safe_trash", return_value="Moved to Trash: a"):
            self.assertIsInstance(files.delete_file(str(self.source)), tool_policy.FailedResult)
        self.assertFalse(undo.can_undo())

    def test_undo_identity_check(self):
        undo.push_undo("first", Mock())
        expected = undo.current_entry()
        second = Mock()
        undo.push_undo("next", second)
        self.assertIsInstance(undo.undo_last(expected), tool_policy.FailedResult)
        second.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "media tools unavailable")
    def test_media_output_is_probed_before_publish(self):
        source = self.root / "clip.mp4"
        ffmpeg = file_processor._media_program("ffmpeg")
        if not ffmpeg or not file_processor._media_program("ffprobe"):
            self.skipTest("Working media tools unavailable")
        execution.run_owned([ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi",
                             "-i", "color=size=64x64:duration=1", "-c:v", "mpeg4", str(source)], timeout=10)
        result = file_processor._process_video(source, "extract_frame", {"timestamp": "00:00:00"})
        self.assertIsInstance(result, tool_policy.VerifiedResult)
        self.assertTrue((self.root / "clip_frame_000000.jpg").is_file())
        with self.assertRaises(FileExistsError):
            file_processor._process_video(source, "extract_frame", {"timestamp": "00:00:00"})
        with self.assertRaises(ValueError):
            file_processor._output_path(source, "../outside", ".mp4")

    def test_volume_readback_failure(self):
        with patch.multiple(computer_settings, _PYAUTOGUI=True, volume_get=Mock(return_value=20),
                            volume_set=Mock()):
            result = computer_settings.computer_settings({"action":"volume_set", "value":40})
        self.assertIsInstance(result, tool_policy.FailedResult)

    def test_reminder_readback_is_separate_from_submission(self):
        with patch.object(reminder.subprocess, "run", return_value=Mock(returncode=1)) as run:
            self.assertFalse(reminder._registered("windows", "fake"))
            self.assertIn("/Query", run.call_args.args[0])

