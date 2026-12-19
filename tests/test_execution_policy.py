import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch, AsyncMock

from actions import file_controller as files
from core import confirm, tool_policy
from devices.repository import DeviceRepository, GatewayDeviceRecord
from main import XenoXLive
from memory.secret_repository import SecretRepository


class PolicyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.show = Mock()
        binding = patch.multiple(confirm, _pending=None, _show_cb=self.show, _hide_cb=Mock(), _log_cb=None)
        binding.start()
        self.addCleanup(binding.stop)
        self.runtime = SimpleNamespace(_cancel_epoch=0, _shutdown_requested=False,
            events=Mock(), ui=SimpleNamespace(muted=False), _action_registry=Mock(), _plugin_registry=Mock())
        self.runtime._action_registry.scheduling.return_value = None
        self.runtime._plugin_registry.scheduling.return_value = None
        self.runtime.speak = Mock()
        self.runtime._action_registry.run.return_value = "No outcome reported."

    async def call(self, name, **args):
        fc = SimpleNamespace(id="call1", name=name, args=args)
        return (await XenoXLive._execute_tool(self.runtime, fc)).response["status"]

    async def test_deny_generated_code_and_power(self):
        self.assertEqual(await self.call("desktop_control"), "disabled")
        self.assertEqual(await self.call("computer_settings", action="shutdown"), "disabled")
        self.runtime._action_registry.run.assert_not_called()

    async def test_execution_only_after_approval(self):
        task = asyncio.create_task(self.call("file_controller", action="delete", confirmed=True))
        await asyncio.sleep(0)
        self.runtime._action_registry.run.assert_not_called()
        confirm.resolve(True, self.show.call_args.args[-1])
        self.assertEqual(await task, "unverified")
        self.runtime._action_registry.run.assert_called_once()

    async def test_cancel_and_late_click(self):
        task = asyncio.create_task(self.call("send_message"))
        await asyncio.sleep(0)
        token = self.show.call_args.args[-1]
        confirm.cancel_pending()
        confirm.resolve(True, token)
        self.assertEqual(await task, "cancelled")
        self.runtime._action_registry.run.assert_not_called()

    async def test_session_loss_clears_prompt(self):
        task = asyncio.create_task(self.call("send_message"))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(confirm.pending_title())
        self.runtime._action_registry.run.assert_not_called()

    async def test_serial_dispatch_handles_cancellation_and_skips_duplicate(self):
        runtime = self.runtime
        runtime._tool_queue = asyncio.Queue()
        runtime._cancelled_tools = set()
        runtime._seen_tool_ids = {}
        runtime._execute_tool = XenoXLive._execute_tool.__get__(runtime)
        runtime._flush_pending_vision = AsyncMock()
        runtime.session = AsyncMock()
        call = SimpleNamespace(id="blocked", name="send_message", args={})
        runtime._tool_queue.put_nowait((0, [call]))
        task = asyncio.create_task(XenoXLive._dispatch_tools(runtime))
        try:
            await asyncio.sleep(0)
            self.assertTrue(confirm.pending_title())
            XenoXLive._cancel_tool_calls(runtime, ["blocked"])
            runtime._seen_tool_ids["already"] = None
            runtime._tool_queue.put_nowait((0, [SimpleNamespace(id="already", name="open_app")]))
            for _ in range(20):
                if runtime.session.send_tool_response.called:
                    break
                await asyncio.sleep(0)
            runtime.session.send_tool_response.assert_awaited_once()
            response = runtime.session.send_tool_response.call_args.kwargs["function_responses"][0]
            self.assertEqual(response.response["status"], "cancelled")
            runtime._action_registry.run.assert_not_called()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_timeout(self):
        with patch.object(confirm, "TIMEOUT_SECONDS", 0.01):
            self.assertEqual(await self.call("open_app"), "expired")
        self.assertFalse(confirm.pending_title())


class StorageTests(unittest.TestCase):
    def test_verify_file_content_including_append_and_failure(self):
        with tempfile.TemporaryDirectory() as root, patch.object(files, "push_undo"), \
                patch.object(files, "_SAFE_ROOTS", [Path(root)]):
            path = str(Path(root) / "test.txt")
            self.assertEqual(tool_policy.outcome(files.create_file(path, content="A\n")), "verified")
            self.assertEqual(tool_policy.outcome(files.write_file(path, content="B", append=True)), "verified")
            self.assertEqual(Path(path).read_text(), "A\nB")
            with patch.object(files, "_matches_write", return_value=False):
                self.assertEqual(tool_policy.outcome(files.write_file(path, content="C")), "failed")

    def test_create_never_overwrites_and_undo_preserves_later_edits(self):
        with tempfile.TemporaryDirectory() as root, patch.object(files, "push_undo") as push, \
                patch.object(files, "_SAFE_ROOTS", [Path(root)]):
            path = Path(root) / "document.txt"
            path.write_bytes(b"original\xff")
            self.assertIn("already exists", files.create_file(str(path), content="replace"))
            self.assertEqual(path.read_bytes(), b"original\xff")
            files.write_file(str(path), content="replacement")
            push.call_args.args[1]()
            self.assertEqual(path.read_bytes(), b"original\xff")
            files.write_file(str(path), content="second")
            path.write_text("later edits")
            with self.assertRaises(PermissionError):
                push.call_args.args[1]()
            self.assertEqual(path.read_text(), "later edits")

    def test_rename_outside_root_and_overwrite_copy_are_denied(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "docs"
            folder.mkdir()
            data = folder / "note"
            data.write_text("keep")
            with patch.object(files, "_SAFE_ROOTS", [folder]):
                self.assertIn("Access denied", files.rename_file(str(data), new_name="../outside"))
                self.assertIn("Access denied", files.copy_file(str(data), destination=str(data)))
                self.assertFalse(files._is_safe_path(folder / ".secret"))
                self.assertEqual(data.read_text(), "keep")

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_dpapi_migration_and_device_binding(self):
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / "secrets.json"
            file.write_text(json.dumps({"secrets": {"provider": "fake-test-secret"}}))
            self.assertEqual(SecretRepository(file).get_secret("provider"), "fake-test-secret")
            self.assertNotIn("fake-test-secret", file.read_text())
            repo = DeviceRepository(Path(root) / "devices.json")
            repo.save(GatewayDeviceRecord("id", "name", "https://a.test", "fake-test-token"))
            self.assertNotIn("fake-test-token", repo.path.read_text())
            self.assertEqual(repo.list()[0].desktop_token, "fake-test-token")
            repo.path.write_text(repo.path.read_text().replace("a.test", "b.test"))
            with self.assertRaises(RuntimeError):
                repo.list()

