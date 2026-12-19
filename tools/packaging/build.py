"""Build a local package on its target OS. No uploads or tool downloads."""
import argparse
import os
import re
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def check_bundle(resources):
    for name in ("LICENSE", "licenses/NOTICES.md", "licenses/DISTRIBUTION.md", "licenses/GPL-3.0.txt", "licenses/LGPL-3.0.txt", "licenses/PLATFORM.txt", "licenses/FROZEN-FILES.txt", "licenses/DEPENDENCIES.txt", "licenses/CREDITS.txt",
                 "licenses/mouseinfo.txt", "licenses/pygetwindow.txt", "licenses/win10toast.txt", "core/prompt.txt", "config/xenox.ico",
                 "pwa/index.html", "pwa/manifest.webmanifest", "pwa/app.js",
                 "pwa/controller.js", "pwa/style.css", "pwa/sw.js",
                 "pwa/icon-192.png", "pwa/icon-512.png"):
        if not (resources / name).is_file():
            raise RuntimeError(f"Missing resource {name}")
    for package in ("actions", "plugins"):
        for path in (ROOT / package).glob("*.py"):
            if not path.name.startswith("_") and not (resources / package / path.name).is_file():
                raise RuntimeError(f"Missing bundled module {path.name}")
    for package in ("config", "memory", "gateway"):
        for entry in (resources / package).rglob("*"):
            if entry.suffix.lower() in {".json", ".exe", ".pem", ".key"} or ".db" in entry.name or ".sqlite" in entry.name:
                raise RuntimeError(f"Unexpected private or binary file {entry.name}")


def write_manifest(app):
    """Record staged files beside the candidate without following external links."""
    import hashlib
    import json
    manifest = app.parent / "bundle.jsonl"
    with manifest.open("x", encoding="utf8") as out:
        for path in sorted(app.rglob("*")):
            row = {"path": path.relative_to(app).as_posix()}
            if path.is_symlink():
                path.resolve(strict=True).relative_to(app.resolve())
                row["link"] = str(path.readlink())
            elif path.is_file():
                with path.open("rb") as stream:
                    row["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
            else:
                continue
            print(json.dumps(row), file=out)
    return manifest


def linux_layout(app):
    launch = app / "AppRun"
    launch.symlink_to("XenoX")
    (app / "XenoX.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=XenoX\nExec=XenoX\nIcon=XenoX\n"
        "Categories=Utility;\nTerminal=false\n", encoding="utf-8")
    from PIL import Image
    with Image.open(ROOT / "config/xenox.ico") as image:
        image.save(app / "XenoX.png")


def linux_preflight():
    from ctypes.util import find_library
    runtime = Path(os.getenv("APPIMAGE_RUNTIME", ""))
    if not runtime.is_absolute() or not runtime.is_file():
        raise SystemExit("Set APPIMAGE_RUNTIME to an absolute local runtime file")
    if not shutil.which("appimagetool"):
        raise SystemExit("Missing appimagetool on PATH")
    if not find_library("portaudio"):
        raise SystemExit("Install PortAudio before building")
    return runtime


def compile_installer(app, version):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version):
        raise ValueError("Expected numeric installer version, e.g. 0.1.0")
    compiler = shutil.which("ISCC.exe")
    if not compiler:
        for base in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            if not os.environ.get(base):
                continue
            for version_dir in ("Inno Setup 7", "Inno Setup 6"):
                path = Path(os.environ[base]) / version_dir / "ISCC.exe"
                if path.is_file():
                    compiler = str(path)
                    break
            if compiler:
                break
    if not compiler:
        raise SystemExit("Install Inno Setup 6 or 7 or add ISCC.exe to PATH")
    subprocess.run([compiler, f"/DStage={app}", f"/DVersion={version}",
                    f"/O{app.parent}", str(ROOT / "tools/packaging/windows.iss")],
                   check=True)
    return app.parent / "XenoX-Setup.exe"


def linux_deb(app, destination):
    """Use the same frozen tree for both Linux formats."""
    stage = app.parent / "debian"
    payload = stage / "opt" / "XenoX"
    shutil.copytree(app, payload, symlinks=True)
    command = stage / "usr/bin/xenox"
    command.parent.mkdir(parents=True)
    command.symlink_to("/opt/XenoX/XenoX")
    share = stage / "usr/share"
    desktop = share / "applications/XenoX.desktop"
    desktop.parent.mkdir(parents=True)
    desktop.write_text((app / "XenoX.desktop").read_text(encoding="utf8").replace(
        "Exec=XenoX", "Exec=/opt/XenoX/XenoX"), encoding="utf8")
    icons = share / "pixmaps"
    icons.mkdir()
    shutil.copy2(app / "XenoX.png", icons / "XenoX.png")
    docs = share / "doc/xenox"
    docs.mkdir(parents=True)
    shutil.copy2(ROOT / "LICENSE", docs / "copyright")
    shutil.copytree(ROOT / "licenses", docs / "licenses")
    arch = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
    control = stage / "DEBIAN/control"
    control.parent.mkdir(mode=0o755)
    control.write_text(
        "Package: xenox\nVersion: 0.1.0-1\nSection: utils\nPriority: optional\n"
        f"Architecture: {arch}\nMaintainer: WizzLabs <local@xenox.invalid>\n"
        "Depends: libc6, libstdc++6, libgl1, libegl1, libx11-6, libxkbcommon-x11-0, "
        "libxcb-cursor0, libfontconfig1, libdbus-1-3, libasound2t64, libportaudio2\n"
        "Description: XenoX personal desktop assistant\n", encoding="utf8")
    subprocess.run(["dpkg-deb", "--build", "--root-owner-group", "-Zxz",
                    str(stage), str(destination)], check=True)


def build(installer=None, release=False):
    system = platform.system()
    if system not in {"Windows", "Darwin", "Linux"}:
        raise SystemExit("Unsupported host platform")
    if installer is not None and system != "Windows":
        raise SystemExit("--installer is Windows only")
    if release:
        if system not in {"Linux", "Darwin"}:
            raise SystemExit("--release requires native Linux or macOS")
        destination = ROOT / "release" / ("linux" if system == "Linux" else "macos")
        destination.mkdir(parents=True, exist_ok=True)
        if system == "Darwin":
            os.environ.pop("XENOX_MAC_SIGN_IDENTITY", None)
    if system == "Linux":
        runtime = linux_preflight()
    subprocess.run([sys.executable, str(ROOT / "tools/packaging/notices.py")], check=True)
    target = ROOT / "dist"
    target.mkdir(exist_ok=True)
    # Never overwrite a previous candidate or include a stale build tree.
    output = Path(tempfile.mkdtemp(prefix=system + "-", dir=target))
    work = ROOT / "build" / output.name
    subprocess.run([sys.executable, "-m", "PyInstaller", "--workpath", str(work), "--distpath", str(output),
                    str(ROOT / "XenoX.spec")], cwd=ROOT, check=True)
    app = output / "XenoX"
    check_bundle(app / "_internal")
    if system == "Darwin":
        bundle = output / "XenoX.app"
        check_bundle(bundle / "Contents" / "Resources")
        stage = output / "volume"
        stage.mkdir()
        shutil.copytree(bundle, stage / bundle.name, symlinks=True)
        if release:
            staged_app = stage / bundle.name
            subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none",
                            "--entitlements", str(ROOT / "tools/packaging/macos.plist"),
                            str(staged_app)], check=True)
            subprocess.run(["codesign", "--verify", "--deep", "--strict", str(staged_app)], check=True)
        (stage / "Applications").symlink_to("/Applications")
        result = output / "XenoX.dmg"
        identity = os.environ.get("XENOX_MAC_SIGN_IDENTITY")
        if identity:
            subprocess.run(["codesign", "--verify", "--strict", "--deep", str(bundle)], check=True)
        subprocess.run(["hdiutil", "create", "-srcfolder", str(stage),
                        "-volname", "XenoX", "-format", "UDZO", str(result)], check=True)
        if identity:
            subprocess.run(["codesign", "--sign", identity, "--timestamp", str(result)], check=True)
        if release:
            subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none",
                            str(result)], check=True)
            shutil.copy2(result, destination / "XenoX.dmg")
    elif system == "Linux":
        linux_layout(app)
        if release:
            linux_deb(app, destination / "XenoX.deb")
        result = output / f"XenoX-{platform.machine()}.AppImage"
        # Newer appimagetool versions fetch a runtime unless explicitly supplied.
        subprocess.run(["appimagetool", "--runtime-file", str(runtime),
                        str(app), str(result)], check=True)
        if release:
            result.chmod(0o755)
            shutil.copy2(result, destination / "XenoX.AppImage")
    else:
        result = app / "XenoX.exe"
    if not result.is_file():
        raise RuntimeError(f"Missing build output {result}")
    write_manifest(bundle if system == 'Darwin' else app)
    print(result)
    if installer is not None:
        setup = compile_installer(app, installer)
        if not setup.is_file():
            raise RuntimeError(f"Missing installer {setup}")
        print(setup)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installer", metavar="VERSION",
                        help="Build Windows installer with Inno Setup 6")
    parser.add_argument("--release", action="store_true",
                        help="Stage native Linux packages or the ad-hoc signed macOS DMG")
    args = parser.parse_args()
    build(args.installer, args.release)
