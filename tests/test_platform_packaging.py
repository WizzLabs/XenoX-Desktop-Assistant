import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from actions import open_app
from memory import config_manager, memory_manager
from tools.packaging import build


class PackagedRuntimeTests(unittest.TestCase):
    def test_manifest_hashes_only_staged_files(self):
        import hashlib
        import json
        with tempfile.TemporaryDirectory() as folder:
            app = Path(folder) / "app"
            app.mkdir()
            (app / "LICENSE").write_bytes(b"test")
            (app.parent / "private.json").write_bytes(b"ignored")
            manifest = build.write_manifest(app)
            self.assertEqual(manifest.parent, app.parent)
            self.assertEqual(json.loads(manifest.read_text()), {
                "path": "LICENSE", "sha256": hashlib.sha256(b"test").hexdigest()})

    def test_frozen_state_is_writable_outside_program_files(self):
        for platform, variable in (("win32", "LOCALAPPDATA"), ("linux", "XDG_DATA_HOME")):
            root = Path.home() / "profile"
            with patch.object(sys, "platform", platform), patch.object(sys, "frozen", True, create=True), \
                    patch.dict(os.environ, {variable: str(root)}):
                self.assertEqual(config_manager.get_base_dir(), root / "XenoX")
                self.assertEqual(memory_manager.get_base_dir(), root / "XenoX")
        with patch.object(sys, "platform", "darwin"), patch.object(sys, "frozen", True, create=True):
            self.assertEqual(config_manager.get_base_dir(),
                             Path.home() / "Library" / "Application Support" / "XenoX")

    def test_packaging_manifest_with_mock_pyinstaller(self):
        analysis = Mock(return_value=Mock(pure=[], binaries=[], datas=[]))
        mock_api = {name: Mock() for name in ("EXE", "COLLECT", "PYZ", "BUNDLE")}
        mock_api.update(SPECPATH=str(build.ROOT), Analysis=analysis)
        with tempfile.TemporaryDirectory() as work:
            mock_api["workpath"] = work
            runpy.run_path(str(build.ROOT / "XenoX.spec"), init_globals=mock_api)
        self.assertIn("win10toast", analysis.call_args.kwargs["excludes"])
        options = analysis.call_args.kwargs
        self.assertIn("actions.open_app", options["hiddenimports"])
        self.assertIn("gateway.app", options["hiddenimports"])
        self.assertIn("gateway.remote_control", options["hiddenimports"])
        with tempfile.TemporaryDirectory() as directory:
            resources = Path(directory)
            for source, relative in options["datas"]:
                self.assertTrue(Path(source).is_file())
                path = resources / relative / Path(source).name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            (resources / "licenses/FROZEN-FILES.txt").touch()
            (resources / "licenses/PLATFORM.txt").touch()
            build.check_bundle(resources)
            (resources / "config" / "secrets.json").touch()
            with self.assertRaises(RuntimeError):
                build.check_bundle(resources)

    def test_appimage_layout_uses_executable_entry_and_png(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory)
            with patch.object(Path, "symlink_to") as symlink:
                build.linux_layout(app)
            symlink.assert_called_once_with("XenoX")
            self.assertIn("Exec=XenoX", (app / "XenoX.desktop").read_text())
            self.assertTrue((app / "XenoX.png").read_bytes().startswith(b"\x89PNG"))

    def test_frozen_gateway_binds_only_loopback(self):
        server, gateway = Mock(), Mock()
        with patch.dict(sys.modules, {"uvicorn": server, "gateway.app": gateway}), \
                patch.object(sys, "argv", ["XenoX", "-m", "gateway.app"]), \
                patch.dict(os.environ, {"XENOX_GATEWAY_ADMIN_TOKEN": "fake",
                                        "XENOX_GATEWAY_HOST": "0.0.0.0"}):
            with self.assertRaises(SystemExit) as exc:
                runpy.run_path(str(build.ROOT / "tools/packaging/frozen_gateway.py"))
            self.assertEqual(exc.exception.code, 0)
            self.assertEqual(server.run.call_args.kwargs["host"], "127.0.0.1")

    def test_frozen_gateway_requires_credentials(self):
        with patch.object(sys, "argv", ["XenoX", "-m", "gateway.app"]), \
                patch.dict(os.environ, {"XENOX_GATEWAY_ADMIN_TOKEN": ""}):
            with self.assertRaises(SystemExit) as exc:
                runpy.run_path(str(build.ROOT / "tools/packaging/frozen_gateway.py"))
            self.assertEqual(exc.exception.code, 2)


class LauncherTests(unittest.TestCase):
    def test_no_shell_paths_urls_or_flags(self):
        with patch.object(open_app.subprocess, "Popen") as popen:
            for value in ("foo & bar", "C:/run.exe", "app --flag", "ms-settings:other"):
                self.assertIn("name only", open_app.open_app({"app_name": value}))
            popen.assert_not_called()

    def test_windows_without_shell(self):
        with patch.object(open_app.shutil, "which", return_value="Editor.exe"), \
                patch.object(open_app.subprocess, "Popen") as popen:
            self.assertTrue(open_app._launch_windows("Editor"))
            self.assertEqual(["Editor.exe"], popen.call_args.args[0])
            self.assertFalse(popen.call_args.kwargs.get("shell"))

    def test_linux_office_launch_with_fixed_arguments(self):
        with patch.object(open_app.shutil, "which", return_value="/usr/bin/libreoffice"), \
                patch.object(open_app.subprocess, "Popen") as popen:
            self.assertTrue(open_app._launch_linux("libreoffice --calc"))
            self.assertEqual(["/usr/bin/libreoffice", "--calc"], popen.call_args.args[0])

    def test_launcher_failures_are_not_successes(self):
        with patch.object(open_app.shutil, "which", return_value=None), \
                patch.object(open_app.subprocess, "run", return_value=Mock(returncode=1)):
            self.assertFalse(open_app._launch_linux("Unknown"))
            self.assertFalse(open_app._launch_macos("Unknown"))

class DistributionTests(unittest.TestCase):
    def test_windows_install_is_per_user_and_preserves_profile(self):
        script = (build.ROOT / "tools/packaging/windows.iss").read_text()
        for setting in ("PrivilegesRequired=lowest", "{userprograms}", "Uninstallable=yes",
                        r"{localappdata}\Programs\XenoX", r"{#Stage}\*"):
            self.assertIn(setting, script)
        self.assertNotIn("[UninstallDelete]", script)
        app = Path("build with spaces") / "XenoX"
        with patch.object(build.shutil, "which", return_value="ISCC.exe"), \
                patch.object(build.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                build.compile_installer(app, "0.2.0 /DStage=other")
            result = build.compile_installer(app, "0.2.0")
            self.assertEqual(result, app.parent / "XenoX-Setup.exe")
            self.assertIn(f"/DStage={app}", run.call_args.args[0])
            self.assertTrue(run.call_args.kwargs["check"])

    def test_linux_preflight(self):
        with patch.dict(os.environ, {"APPIMAGE_RUNTIME": "relative"}):
            with self.assertRaisesRegex(SystemExit, "APPIMAGE_RUNTIME"):
                build.linux_preflight()
        with tempfile.NamedTemporaryFile() as runtime, \
                patch.dict(os.environ, {"APPIMAGE_RUNTIME": runtime.name}), \
                patch.object(build.shutil, "which", return_value="appimagetool"), \
                patch("ctypes.util.find_library", return_value=None) as library:
            with self.assertRaisesRegex(SystemExit, "PortAudio"):
                build.linux_preflight()
            library.return_value = "libportaudio.so"
            self.assertEqual(build.linux_preflight(), Path(runtime.name))

    def test_macos_spec_generates_icns(self):
        api = {name: Mock() for name in ("Analysis", "EXE", "COLLECT", "PYZ", "BUNDLE")}
        with tempfile.TemporaryDirectory() as work, patch.object(sys, "platform", "darwin"):
            api["Analysis"].return_value = Mock(pure=[], binaries=[], datas=[])
            api.update(SPECPATH=str(build.ROOT), workpath=work)
            runpy.run_path(str(build.ROOT / "XenoX.spec"), init_globals=api)
            icon = Path(api["BUNDLE"].call_args.kwargs["icon"])
            self.assertEqual(icon.read_bytes()[:4], b"icns")



