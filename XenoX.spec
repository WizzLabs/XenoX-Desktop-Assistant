# -*- mode: python ; coding: utf-8 -*-
import os
import sys
from pathlib import Path

root = Path(SPECPATH)
assets = ["LICENSE", "core/prompt.txt", "config/xenox.ico"]
# Discovery reads source from disk. Hidden imports also make PyInstaller trace
# the dependencies of those entry points. Never bundle mutable settings.
modules = ["gateway.app", "gateway.remote_control", "uvicorn", "core.provider_configuration"]
for package in ("actions", "plugins"):
    for source in sorted((root / package).glob("*.py")):
        if source.stem.startswith("_") and source.stem != "__init__":
            continue
        assets.append(source.relative_to(root).as_posix())
        modules.append(f"{package}.{source.stem}")
for source in sorted((root / "pwa").glob("*")):
    if source.suffix in {".html", ".js", ".css", ".webmanifest", ".svg", ".png"}:
        assets.append(source.relative_to(root).as_posix())
datas = [(str(root / asset), str(Path(asset).parent)) for asset in assets]
datas.extend((str(path), "licenses") for path in sorted((root / "licenses").iterdir()) if path.suffix in {".txt", ".md"})
native = []
if sys.platform.startswith("linux"):
    from PyInstaller.depend.bindepend import resolve_library_path
    audio = resolve_library_path("libportaudio.so.2")
    if not audio:
        raise SystemExit("Cannot locate libportaudio.so.2")
    native.append((audio, "."))
if sys.platform in ("linux", "darwin"):
    modules.extend(["glass", "filament", "PyQt6.QtSvg"])
a = Analysis(
    [str(root / "main.py")], pathex=[str(root)], binaries=native, datas=datas,
    hiddenimports=modules,
    runtime_hooks=[str(root / "tools/packaging/frozen_gateway.py")],
    excludes=["win10toast","pypiwin32","pytest", "IPython", "tkinter.test", "torch", "tensorflow", "keras",
              "pandas", "scipy", "matplotlib", "mediapipe", "PySide6", "PyQt5",
              "jupyter", "notebook", "sklearn", "transformers", "onnxruntime"],
)
# Only bundle the native, non-ASIO PortAudio backend.
def native_file(row):
    name = row[0].lower()
    return "-asio.dll" not in name and not (sys.platform != "win32" and name.endswith(".dll"))
a.binaries = [row for row in a.binaries if native_file(row)]
a.datas = [row for row in a.datas if native_file(row)]
assert not any(row[0].split(".")[0] in {"win10toast","pypiwin32"} for row in a.pure)
inventory = Path(workpath) / "frozen-files.txt"
inventory.write_text("\n".join(sorted(row[0] for row in [*a.pure,*a.datas,*a.binaries])),encoding="utf8")
a.datas.append(("licenses/FROZEN-FILES.txt", str(inventory), "DATA"))
pyz = PYZ(a.pure)
identity = os.environ.get("XENOX_MAC_SIGN_IDENTITY") if sys.platform == "darwin" else None
exe = EXE(
    pyz, a.scripts, [],
    codesign_identity=identity,
    entitlements_file=str(root / "tools/packaging/macos.plist") if identity else None,
    exclude_binaries=True, name="XenoX", console=False,
    icon=str(root / "config/xenox.ico") if sys.platform == "win32" else None,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="XenoX")
if sys.platform == "darwin":
    from PIL import Image
    mac_icon = Path(workpath) / "XenoX.icns"
    with Image.open(root / "config/xenox.ico") as source:
        source.convert("RGBA").save(mac_icon, format="ICNS")
    app = BUNDLE(
        coll, name="XenoX.app", icon=str(mac_icon), bundle_identifier="local.xenox.desktop",
        info_plist={
            "NSHumanReadableCopyright": "Copyright (c) 2026 WizzLabs. See bundled licenses for additional notices.",
            "NSLocalNetworkUsageDescription": "Connect your approved phone to this assistant on the same network.",
            "NSMicrophoneUsageDescription": "XenoX uses the microphone for voice commands.",
            "NSAppleEventsUsageDescription": "XenoX uses Apple Events for approved desktop actions.",
        },
    )
