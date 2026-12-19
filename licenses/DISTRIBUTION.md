# XenoX v0.1.0 distribution and source

Copyright (c) 2026 WizzLabs. Original XenoX source and replacement artwork
are available under the accompanying MIT license. The combined application
using PyQt6 is distributed under GNU GPL version 3. You may copy, modify
and redistribute the covered work under GPLv3. No warranty is provided.
See GPL-3.0.txt, LGPL-3.0.txt, NOTICES.md and the platform inventory.
Independent libraries retain their own notices and terms.

## Builds

* Windows x86-64 desktop payload, Inno Setup EXE. The installer bootstrap
  architecture does not specify the application architecture.
* Linux x86-64 AppImage and Debian amd64 package, from the same frozen tree.
* Apple silicon macOS arm64 DMG, ad-hoc signed without notarization.
  No Intel Mac or universal binary is supplied.

These are build targets. Runtime compatibility requires native validation.
PyQt6 is GPL-3.0-only. Windows uses PyQt6 6.11.0, Qt 6.11.1 and
PyQt6-sip 13.12.0. Linux and macOS use PyQt6 and Qt 6.12.1 and
PyQt6-sip 13.13.2. The wheels supply shared Qt libraries. WizzLabs
makes no source changes to Qt or PyQt. Packaging may relocate shared
libraries, adjust runtime paths and apply ad-hoc signatures.

## Corresponding source and modifications

Release location: https://github.com/WizzLabs/XenoX-Desktop-Assistant/releases/tag/v0.1.0
For distribution, provide the matching project archive, third-party source
archives and SHA-256 index alongside the packages at no extra charge.
The project includes XenoX.spec, tools/packaging and the native workflow.
Use Python 3.13, the platform dependencies and PyInstaller 6.22.3.
Follow tools/packaging/README.md and the workflow for required host tools.
Build Windows with python tools/packaging/build.py --installer 0.1.0.
Build Linux and macOS on their respective hosts with
python tools/packaging/build.py --release.

For LGPL-covered libraries you may modify the libraries and reverse engineer
the application for debugging your modifications. To replace Qt, build an
ABI-compatible shared Qt for the same platform and architecture, preserving
module and plugin paths. Use a writable copy of the installed directory,
extracted AppImage or unpacked DEB, or rebuild with replacement libraries
in the build environment's PyQt6/Qt6 directory. Keep plugins consistent
with their shared libraries. See the platform inventory for the packaged
paths. On macOS rebuild the app bundle and sign your modified copy with
your own identity or use the ad-hoc workflow. No vendor key is required
to build from source. Modified packages have different hashes.

Qt upstream: https://download.qt.io/archive/qt/
PyQt and SIP upstream: https://www.riverbankcomputing.com/software/pyqt/


## Additional source locations

Download XenoX-source-0.1.0.zip, XenoX-dependency-sources.zip,
XenoX-native-notices-and-sources.zip, native-build-inventory.zip and the
two qt-everywhere-src archives from the same release. The native notices
include the matching OpenCV FFmpeg plugin source and build scripts,
PortAudio source, Ubuntu package notices and versioned source locations.
Use Ubuntu/correspondence.tsv for the exact source package URLs.
Windows uses standard PortAudio only. ASIO-enabled DLLs are excluded.
See the release checksum manifest for integrity verification.

Ubuntu sources are supplied in ubuntu-sources.tar. For the nine superseded
versions listed in its INDEX.txt, use the direct upstream files in
licenses/ubuntu-source-files.json. Download all files listed for the package
into one directory and run dpkg-source -x on the .dsc. The source index is
also available from the v0.1.0 tag. The Linux packages were frozen before the
Windows and macOS ASIO exclusion. Neither Linux package contained ASIO.
