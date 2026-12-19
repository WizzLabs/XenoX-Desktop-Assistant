"""Generate platform-specific notices before freezing, without host paths."""
from importlib import metadata
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[2]
expected = ("6.11.0","6.11.1","13.12.0") if sys.platform=="win32" else ("6.12.1","6.12.1","13.13.2")
assert tuple(metadata.version(p) for p in ("PyQt6","PyQt6-Qt6","PyQt6-sip")) == expected
out = root / "licenses" / "PLATFORM.txt"
with out.open("w", encoding="utf8") as stream:
    print("Build environment notices. Build-only packages may also appear.", file=stream)
    if sys.platform == "win32":
        for name in ("LICENSE.txt","LICENSE-3RD-PARTY.txt"):
            print((Path(sys.prefix)/"Lib/site-packages/cv2"/name).read_text(encoding="utf8"), file=stream)
    for dist in sorted(metadata.distributions(),key=lambda d:d.name.lower()):
        if dist.name.lower() in {"win10toast","pypiwin32"}:
            continue
        if sys.platform=="win32" and dist.name.lower() not in {"pyqt6","pyqt6-qt6","pyqt6-sip","pyinstaller","pywin32","pymsgbox","pygetwindow","mouseinfo"}:
            continue
        print("\n",dist.name,dist.version,file=stream)
        for f in dist.files or ():
            if not any(s in f.name.lower() for s in ("license","copying","notice","copyright")):
                continue
            if f.suffix.lower() not in {"",".txt",".md",".rst",".license"} or ".." in f.parts:
                continue
            path = dist.locate_file(f)
            if path.is_file():
                print(f.name,path.read_text(encoding="utf8",errors="replace"),file=stream)

