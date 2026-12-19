# Native package builds

Use a clean checkout and isolated Python environment with requirements.txt and
PyInstaller 6.22.3 installed. Only build on the target OS. Review all files in
actions/, plugins/ and pwa/ before building. Keep personal configuration and
custom plugins out of the build tree. Run from the project root.

    python tools/packaging/build.py

Each run creates a fresh dist/<host>-<suffix>/ directory. Artifacts are unsigned by default.
Review bundle.jsonl beside the app for staged file hashes and internal links.
It describes the unpacked app at build time, excluding the disk image wrapper.

* Windows produces XenoX/XenoX.exe. Keep the entire XenoX directory together.
* macOS uses hdiutil for XenoX.dmg. Use Finder to copy the app to Applications.
* Linux requires appimagetool on PATH and APPIMAGE_RUNTIME set to an absolute
  path to the matching local AppImage runtime file. Use the oldest supported
  distribution and test the native PortAudio and Qt desktop dependencies.

Settings and memory are stored per user under LOCALAPPDATA/XenoX on Windows,
~/Library/Application Support/XenoX on macOS and XDG_DATA_HOME/XenoX on Linux
(default ~/.local/share/XenoX). The build never migrates source credentials.
Optional browsers, wake models and cloudflared are not provisioned by the build.
Review third-party redistribution rights and notices, sign final binaries and
validate installation, camera/screen and microphone permissions, launch,
action discovery and shutdown on clean native hosts before distribution.

Run `python tools/packaging/inventory.py` in the build environment to generate
`build/dependency-review.csv`. Compare this host metadata with the final bundle
and review third-party notices before distribution. The spec excludes optional
ML, scientific, notebook and alternate Qt stacks. Test any plugin requiring
those imports separately before claiming frozen support.

## Native release preparation

Freeze the source directory before running the build. Each invocation has a
separate analysis directory under build/ to avoid stale embedded modules.

Windows builds look for ISCC.exe on PATH and in standard Inno Setup 7 or 6 installation folders. For example, run
`python tools/packaging/build.py --installer 0.1.0` with the chosen version.
XenoX-Setup.exe beside the portable folder installs per user, adds a Start menu
shortcut and registers the uninstaller. Validate upgrades and removal on a clean
machine. Uninstall preserves the separate personal data folder.

Linux preflight checks the runtime path, appimagetool and system PortAudio.
Check Qt platform plugins and real audio I/O on both X11 and Wayland.

macOS generates an ICNS from the project icon. For approved local signing only,
set XENOX_MAC_SIGN_IDENTITY to the Developer ID Application identity in Keychain.
This enables PyInstaller signing with audio-input and Apple Events entitlements,
verifies the .app and signs the disk image. Timestamping may require network
access. Test OS permission prompts separately. Notarization requires a separate
authorized Apple submission with notarytool, stapling, and Gatekeeper validation
on a clean Mac. No submission occurs in this build.
