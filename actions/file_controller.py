import os
import hashlib
import shutil
import tempfile
from core.execution import checkpoint
import platform
from pathlib import Path
from datetime import datetime

try:
    import send2trash
    _SEND2TRASH = True
except ImportError:
    _SEND2TRASH = False

from core.undo import push_undo
from core.tool_policy import VerifiedResult, FailedResult

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"

# Undo keeps a file's previous contents in memory so `write` can be reversed.
# Above this size it does not — a 200 MB log would sit in RAM for the rest of
# the session to protect an edit nobody is going to take back.
_UNDO_CONTENT_LIMIT = 1_000_000


def _undo_move(src: Path, dst: Path):
    """Reverse of a move: put it back where it came from."""
    stamp = _revision(dst)
    def _fn():
        checkpoint()
        if src.exists() or not _is_safe_path(src) or not _is_safe_path(dst):
            raise PermissionError("Original location occupied or outside approved folders")
        if not dst.exists() or _revision(dst) != stamp:
            raise PermissionError("Moved item changed or no longer exists")
        src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dst), str(src))
        return _verify_move(dst, src, stamp, f"Restored {src.name}")
    return _fn


def _revision(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _undo_create(target: Path):
    """Reverse of a create: remove what we made — and only if we still made it.

    Deliberately refuses to touch a directory that has since been filled: the
    undo for 'create a folder' is not 'delete whatever ended up in it'."""
    stamp = _revision(target)
    def _fn():
        if not _is_safe_path(target) or _revision(target) != stamp:
            raise PermissionError("File changed after creation")
        if not target.exists():
            return f"'{target.name}' is already gone."
        if target.is_dir():
            if any(target.iterdir()):
                return (f"'{target.name}' is not empty any more — "
                        f"leaving it alone rather than deleting your files.")
            target.rmdir()
        else:
            target.unlink()
        if os.path.lexists(target):
            return FailedResult("Verification failed: created item still exists.")
        return VerifiedResult(f"Removed '{target.name}'.")
    return _fn


def _undo_write(target: Path, previous: bytes | None):
    """Reverse of a write: restore the old contents, or remove a file that did
    not exist before the write created it."""
    stamp = _revision(target)
    def _fn():
        if not _is_safe_path(target) or _revision(target) != stamp:
            raise PermissionError("File changed after the write")
        if previous is None:
            if target.exists():
                target.unlink()
                if os.path.lexists(target):
                    return FailedResult("Verification failed: new file still exists.")
                return VerifiedResult(f"Removed '{target.name}' — it did not exist before.")
            return f"'{target.name}' is already gone."
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(previous)
        if target.read_bytes() != previous:
            return FailedResult("Verification failed: restored bytes differ.")
        return VerifiedResult(f"Restored the previous contents of '{target.name}'.")
    return _fn


def _restore_from_trash(original: Path) -> str:
    """Best-effort undelete.

    delete_file uses send2trash, which is the right call: the file lands in the
    Recycle Bin / Trash where the person can also find it themselves. Getting it
    back out again is shell work and only reliable on Windows, where pywin32 is
    already a dependency. Everywhere else this says where the file is instead of
    pretending it failed — the file is not lost either way."""
    if _OS == "Windows":
        try:
            import win32com.client
            shell = win32com.client.Dispatch("Shell.Application")
            bin_folder = shell.NameSpace(10)      # ssfBITBUCKET
            for item in bin_folder.Items():
                if str(bin_folder.GetDetailsOf(item, 1)).strip().lower() == \
                        str(original.parent).strip().lower():
                    if str(item.Name).strip().lower() == original.name.strip().lower():
                        item.InvokeVerb("UNDELETE")
                        return f"'{original.name}' restored from the Recycle Bin."
        except Exception as e:
            print(f"[file] Recycle Bin restore failed: {e}")
    return (f"'{original.name}' is in the Recycle Bin — I could not pull it back "
            f"automatically, but it is there and can be restored by hand.")


_SAFE_ROOTS: list[Path] = [Path.home() / name for name in
                           ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos")]

def _is_safe_path(target: Path) -> bool:
    """Is the given path inside _SAFE_ROOTS? If not, reject the operation."""
    try:
        resolved = target.resolve()
        if target.is_symlink() or getattr(target, "is_junction", lambda: False)() or any(part.startswith(".") for part in resolved.parts):
            return False
        if resolved.is_relative_to(Path(__file__).resolve().parents[1]):
            return False
        if target.exists() and target.is_file() and target.stat().st_nlink > 1:
            return False
        return any(
            resolved == root.resolve() or resolved.is_relative_to(root.resolve())
            for root in _SAFE_ROOTS
        )
    except Exception:
        return False

def _get_desktop() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_DESKTOP_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Desktop"

def _get_downloads() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_DOWNLOAD_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Downloads"

def _get_documents() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_DOCUMENTS_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Documents"

def _get_pictures() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_PICTURES_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Pictures"

def _get_music() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_MUSIC_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Music"

def _get_videos() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_VIDEOS_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Videos"


def _resolve_path(raw: str) -> Path:
    shortcuts: dict[str, Path] = {
        "desktop":   _get_desktop(),
        "downloads": _get_downloads(),
        "documents": _get_documents(),
        "pictures":  _get_pictures(),
        "music":     _get_music(),
        "videos":    _get_videos(),
        "home":      Path.home(),
    }
    raw   = raw.strip().strip('"').strip("'")
    lower = raw.lower()
    if lower in shortcuts:
        return shortcuts[lower]

    # "desktop/notes/a.md" and "desktop\notes\a.md" — a shortcut followed by a
    # sub-path.  Without this branch the whole string falls through to the
    # relative-path return below and is resolved against the process CWD instead
    # of the real Desktop: an "Access denied" when the project lives outside the
    # home directory, or — worse — a silent write into a stray "desktop" folder
    # inside the project when it lives inside it.
    head, sep, rest = raw.replace("\\", "/").partition("/")
    if sep and head.lower() in shortcuts:
        rest = rest.strip("/")
        return shortcuts[head.lower()] / rest if rest else shortcuts[head.lower()]

    return Path(raw).expanduser()

def _format_size(b: int) -> str:
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if b < 1024:
            return f"{b:.1f} {unit}"
        b /= 1024
    return f"{b:.1f} TB"

def _safe_trash(target: Path) -> str:

    if not _SEND2TRASH:
        return (
            "send2trash is not installed. "
            "Run: pip install send2trash — "
            "Permanent deletion is disabled for safety."
        )
    checkpoint()
    send2trash.send2trash(str(target))
    return f"Moved to Trash: {target.name}"


def list_files(path: str = "desktop", show_hidden: bool = False) -> str:
    try:
        target = _resolve_path(path)
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"Path not found: {target}"
        if not target.is_dir():
            return f"Not a directory: {target}"

        items = []
        for item in sorted(target.iterdir()):
            if not show_hidden and item.name.startswith("."):
                continue
            if item.is_dir():
                items.append(f"📁 {item.name}/")
            else:
                size = _format_size(item.stat().st_size)
                items.append(f"📄 {item.name} ({size})")

        if not items:
            return f"Directory is empty: {target.name}/"

        return f"Contents of {target.name}/ ({len(items)} items):\n" + "\n".join(items)

    except PermissionError:
        return f"Permission denied: {path}"
    except Exception as e:
        return f"Error listing files: {e}"


def _matches_write(target: Path, content: str, offset: int = 0) -> bool:
    expected = content.replace("\n", os.linesep).encode("utf-8")
    with target.open("rb") as saved:
        saved.seek(offset)
        return saved.read(len(expected) + 1) == expected


def create_file(path: str, name: str = "", content: str = "") -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        target.parent.mkdir(parents=True, exist_ok=True)
        # Creation must never truncate an existing file, even in a race.
        with target.open("x", encoding="utf-8") as output:
            output.write(content)
        push_undo(f"created {target.name}", _undo_create(target))
        if not _matches_write(target, content):
            return "Verification failed: created file differs from requested content."
        return VerifiedResult(f"File created: {target.name}")
    except FileExistsError:
        return "Could not create file: already exists. Use an approved write to replace it."
    except Exception as e:
        return f"Could not create file: {e}"


def create_folder(path: str, name: str = "") -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        already = target.exists()
        target.mkdir(parents=True, exist_ok=True)
        # Only offer to undo a folder we actually made. "mkdir -p" on something
        # that was already there is not a change, and undoing it would delete a
        # directory the user has had for years.
        if not already:
            push_undo(f"created folder {target.name}", _undo_create(target))
        if not target.is_dir():
            return "Verification failed: directory is missing."
        return VerifiedResult(f"Folder ready: {target.name}")
    except Exception as e:
        return f"Could not create folder: {e}"


def delete_file(path: str, name: str = "") -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"Not found: {target.name}"

        # Safe-directory check — protect critical user folders
        protected = {
            _get_desktop(), _get_downloads(), _get_documents(),
            _get_pictures(), _get_music(), _get_videos(), Path.home()
        }
        if target.resolve() in {p.resolve() for p in protected}:
            return f"Protected directory, cannot delete: {target.name}"

        original = target.resolve()
        result   = _safe_trash(target)
        if not result.startswith("Moved to Trash"):
            return FailedResult(result)
        if os.path.lexists(target):
            return FailedResult("Verification failed: original path still exists after trash request.")
        push_undo(f"deleted {original.name}", lambda p=original: _restore_from_trash(p))
        return VerifiedResult(f"Trash request accepted. Original path cleared: {target.name}")

    except PermissionError:
        return f"Permission denied: {path}"
    except Exception as e:
        return f"Could not delete: {e}"


def _verify_move(src, dst, stamp, label):
    if os.path.lexists(src) or not dst.exists() or _revision(dst) != stamp:
        return FailedResult("Verification failed: expected item not found exclusively at destination.")
    return VerifiedResult(label)


def _copy_checked(src, dst):
    """Read back staged bytes before publishing. Never replace the requested destination."""
    src, dst = Path(src), Path(dst)
    checkpoint()
    if not src.is_file() or not _is_safe_path(src):
        raise PermissionError("Only regular files in allowed folders can be copied")
    revision = _revision(src)
    digest = hashlib.sha256()
    with src.open("rb") as source, dst.open("xb") as output:
        while chunk := source.read(1024 * 1024):
            checkpoint()
            output.write(chunk)
            digest.update(chunk)
    actual = hashlib.sha256()
    with dst.open("rb") as saved:
        while chunk := saved.read(1024 * 1024):
            checkpoint()
            actual.update(chunk)
    if digest.digest() != actual.digest() or revision != _revision(src):
        raise OSError("Source changed or copy verification failed")
    shutil.copystat(src, dst)
    return str(dst)


def move_file(path: str, name: str = "", destination: str = "") -> str:
    try:
        base   = _resolve_path(path)
        src    = (base / name) if name else base
        dst    = _resolve_path(destination) if destination else None

        if not src.exists():
            return f"Source not found: {src.name}"
        if dst is None:
            return "No destination specified."
        if not _is_safe_path(src):
            return f"Access denied (source): {src}"
        if not _is_safe_path(dst):
            return f"Access denied (destination): {dst}"

        if dst.is_dir():
            dst = dst / src.name
        if not _is_safe_path(dst) or dst.exists() or dst.is_symlink():
            return "Access denied: destination is outside the workspace or already exists."
        if src.resolve() in {root.resolve() for root in _SAFE_ROOTS}:
            return "Access denied: protected workspace root."

        dst.parent.mkdir(parents=True, exist_ok=True)
        origin = src.resolve()
        stamp = _revision(src)
        if stamp[0] != dst.parent.stat().st_dev:
            return FailedResult("Cross-volume move requires a verified copy before deletion.")
        checkpoint()
        src.rename(dst)
        result = _verify_move(src, dst, stamp, f"Moved: {src.name} → {dst.parent.name}/")
        if not isinstance(result, VerifiedResult):
            return result
        push_undo(f"moved {origin.name} to {dst.parent.name}/",
                  _undo_move(origin, dst.resolve()))
        return result

    except Exception as e:
        return f"Could not move: {e}"


def copy_file(path: str, name: str = "", destination: str = "") -> str:
    try:
        base = _resolve_path(path)
        src  = (base / name) if name else base
        dst  = _resolve_path(destination) if destination else None

        if not src.exists():
            return f"Source not found: {src.name}"
        if dst is None:
            return "No destination specified."
        if not _is_safe_path(src):
            return f"Access denied (source): {src}"
        if not _is_safe_path(dst):
            return f"Access denied (destination): {dst}"

        if dst.is_dir():
            dst = dst / src.name
        if not _is_safe_path(dst) or dst.exists() or dst.is_symlink():
            return "Access denied: destination is outside the workspace or already exists."
        if src.resolve() in {root.resolve() for root in _SAFE_ROOTS}:
            return "Access denied: protected workspace root."

        dst.parent.mkdir(parents=True, exist_ok=True)

        if src.is_dir() and dst.resolve().is_relative_to(src.resolve()):
            return FailedResult("Cannot copy a directory into itself.")
        with tempfile.TemporaryDirectory(prefix=".xenox-copy-", dir=dst.parent) as temp:
            staged = Path(temp) / "content"
            if src.is_dir():
                def validate(directory, names):
                    checkpoint()
                    for child in names:
                        item = Path(directory) / child
                        if not _is_safe_path(item) or getattr(item, "is_junction", lambda: False)():
                            raise PermissionError("Folder contains protected paths")
                    return []
                shutil.copytree(src, staged, copy_function=_copy_checked, ignore=validate)
            else:
                _copy_checked(src, staged)
            checkpoint()
            if not _is_safe_path(dst) or os.path.lexists(dst):
                return FailedResult("Copy destination changed while staging.")
            stamp = _revision(staged)
            if staged.is_file() and os.name != "nt":
                os.link(staged, dst)
                staged.unlink()
            else:
                staged.rename(dst)
            if _revision(dst) != stamp:
                return FailedResult("Copy destination could not be verified.")

        # The undo for a copy is deleting the copy — never the original.
        if dst.is_file():
            push_undo(f"copied {src.name} to {dst.parent.name}/", _undo_create(dst))
        else:
            return VerifiedResult(f"Copied folder: {src.name}. Folder copies cannot be undone automatically.")

        return VerifiedResult(f"Copied: {src.name} → {dst.parent.name}/")

    except Exception as e:
        return f"Could not copy: {e}"


def rename_file(path: str, name: str = "", new_name: str = "") -> str:
    try:
        base     = _resolve_path(path)
        target   = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"Not found: {target.name}"
        if not new_name:
            return "No new name provided."

        new_path = target.parent / new_name
        if (Path(new_name).name != new_name or not _is_safe_path(new_path)
                or target.resolve() in {root.resolve() for root in _SAFE_ROOTS}):
            return "Access denied: invalid rename destination."
        if new_path.exists() or new_path.is_symlink():
            return f"A file named '{new_name}' already exists here."

        old_path = target.resolve()
        stamp = _revision(target)
        checkpoint()
        target.rename(new_path)
        result = _verify_move(target, new_path, stamp, f"Renamed: {target.name} → {new_name}")
        if not isinstance(result, VerifiedResult):
            return result
        push_undo(f"renamed {old_path.name} to {new_name}",
                  _undo_move(old_path, new_path.resolve()))
        return result

    except Exception as e:
        return f"Could not rename: {e}"


def read_file(path: str, name: str = "", max_chars: int = 4000) -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"File not found: {target.name}"
        if not target.is_file():
            return f"Not a file: {target.name}"

        content = target.read_text(encoding="utf-8", errors="ignore")
        if len(content) > max_chars:
            content = content[:max_chars] + f"\n\n[Truncated — {len(content)} total chars]"
        return VerifiedResult(content or "Empty file.")

    except Exception as e:
        return f"Could not read file: {e}"


def write_file(path: str, name: str = "", content: str = "",
               append: bool = False) -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        target.parent.mkdir(parents=True, exist_ok=True)

        # Snapshot before writing. None means "did not exist", which is a
        # different undo (delete it) from "existed and had this in it".
        previous: bytes | None = None
        undoable = True
        if target.exists():
            try:
                if target.stat().st_size > _UNDO_CONTENT_LIMIT:
                    undoable = False       # too large to hold in memory
                else:
                    previous = target.read_bytes()
            except Exception:
                undoable = False           # binary, locked, unreadable

        offset = target.stat().st_size if append and target.exists() else 0
        mode = "a" if append else "w"
        checkpoint()
        with open(target, mode, encoding="utf-8") as f:
            f.write(content)

        action = "Appended to" if append else "Written to"
        if undoable:
            push_undo(f"wrote to {target.name}", _undo_write(target, previous))
        if not _matches_write(target, content, offset):
            return "Verification failed: saved bytes differ from requested content."
        if undoable:
            return VerifiedResult(f"{action}: {target.name}")
        return VerifiedResult(f"{action}: {target.name}. "
                f"(Too large to keep a copy of the old contents, so this one "
                f"cannot be undone.)")
    except Exception as e:
        return f"Could not write file: {e}"


def find_files(name: str = "", extension: str = "",
               path: str = "home", max_results: int = 20) -> str:
    try:
        search_path = _resolve_path(path)
        if not _is_safe_path(search_path):
            return f"Access denied: {search_path}"
        if not search_path.exists():
            return f"Search path not found: {path}"

        results    = []
        dir_count  = 0
        max_dirs   = 500  # performance + safety limit

        for item in search_path.rglob("*"):
            checkpoint()
            if item.is_dir():
                dir_count += 1
                if dir_count > max_dirs:
                    break
                continue
            if not item.is_file():
                continue
            if extension and item.suffix.lower() != extension.lower():
                continue
            if name and name.lower() not in item.name.lower():
                continue
            size = _format_size(item.stat().st_size)
            results.append(f"📄 {item.name} ({size}) — {item.parent}")
            if len(results) >= max_results:
                break

        if not results:
            query = name or extension or "files"
            return f"No {query} found in {search_path.name}/"

        return f"Found {len(results)} file(s):\n" + "\n".join(results)

    except Exception as e:
        return f"Search error: {e}"


def get_largest_files(path: str = "downloads", count: int = 10) -> str:
    count = min(count, 50)  # maksimum 50
    try:
        search_path = _resolve_path(path)
        if not _is_safe_path(search_path):
            return f"Access denied: {search_path}"
        if not search_path.exists():
            return f"Path not found: {path}"

        files = []
        for item in search_path.rglob("*"):
            checkpoint()
            if item.is_file():
                try:
                    files.append((item.stat().st_size, item))
                except Exception:
                    continue

        files.sort(reverse=True)
        top = files[:count]

        if not top:
            return "No files found."

        lines = [f"Top {len(top)} largest files in {search_path.name}/:"]
        for size, f in top:
            lines.append(f"  {_format_size(size):>10}  {f.name}  ({f.parent})")

        return "\n".join(lines)

    except Exception as e:
        return f"Error: {e}"


def get_disk_usage(path: str = "home") -> str:
    try:
        target = _resolve_path(path)
        usage  = shutil.disk_usage(target)
        pct    = usage.used / usage.total * 100
        return (
            f"Disk usage ({target}):\n"
            f"  Total : {_format_size(usage.total)}\n"
            f"  Used  : {_format_size(usage.used)} ({pct:.1f}%)\n"
            f"  Free  : {_format_size(usage.free)}"
        )
    except Exception as e:
        return f"Could not get disk usage: {e}"


def organize_desktop() -> str:
    type_map = {
        "Images":    {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".ico", ".heic"},
        "Documents": {".pdf", ".doc", ".docx", ".txt", ".xls", ".xlsx",
                      ".ppt", ".pptx", ".csv", ".odt", ".ods", ".odp"},
        "Videos":    {".mp4", ".avi", ".mkv", ".mov", ".wmv", ".flv", ".webm", ".m4v"},
        "Music":     {".mp3", ".wav", ".flac", ".aac", ".ogg", ".wma", ".m4a"},
        "Archives":  {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"},
        "Code":      {".py", ".js", ".ts", ".html", ".css", ".json", ".xml",
                      ".cpp", ".java", ".cs", ".go", ".rs", ".sh"},
    }

    desktop = _get_desktop()
    moved, skipped = [], []
    journal = []
    created_dirs = set()

    try:
        for item in desktop.iterdir():
            checkpoint()
            # Leave folders, hidden files and organize-folders untouched
            if item.is_dir() or item.name.startswith("."):
                continue
            if item.name in {k for k in type_map}:
                continue

            ext        = item.suffix.lower()
            target_dir = desktop / "Others"
            for folder, exts in type_map.items():
                if ext in exts:
                    target_dir = desktop / folder
                    break

            if not _is_safe_path(item) or not _is_safe_path(target_dir / item.name) or item.is_symlink():
                skipped.append(item.name)
                continue
            if not target_dir.exists():
                target_dir.mkdir()
                created_dirs.add(target_dir)
            new_path = target_dir / item.name

            if new_path.exists() or new_path.is_symlink():
                skipped.append(item.name)
                continue

            origin = item.resolve()
            stamp = _revision(item)
            checkpoint()
            item.rename(new_path)
            if not isinstance(_verify_move(item, new_path, stamp, "moved"), VerifiedResult):
                return FailedResult("Organization interrupted. Review the destination before retrying.")
            journal.append((origin, new_path.resolve(), stamp))
            moved.append(f"{item.name} → {target_dir.name}/")

        result = f"Desktop organized: {len(moved)} files moved."
        if moved:
            preview = moved[:8]
            result += "\n" + "\n".join(preview)
            if len(moved) > 8:
                result += f"\n... and {len(moved) - 8} more."
        if skipped:
            result += f"\n{len(skipped)} file(s) skipped (name conflict)."
        return result if skipped else VerifiedResult(result)
    except Exception as e:
        return FailedResult(f"Could not organize desktop: {e}")
    finally:
        # Interrupted plans still offer one explicit undo for completed moves.
        if journal:
            def restore(entries=tuple(journal), folders=tuple(created_dirs)):
                restored = 0
                for origin, moved_to, stamp in reversed(entries):
                    checkpoint()
                    try:
                        if (not os.path.lexists(origin) and _is_safe_path(origin)
                                and _is_safe_path(moved_to) and _revision(moved_to) == stamp):
                            moved_to.rename(origin)
                            if isinstance(_verify_move(moved_to, origin, stamp, "restored"), VerifiedResult):
                                restored += 1
                    except OSError:
                        continue
                for folder in folders:
                    try:
                        if _is_safe_path(folder):
                            folder.rmdir()  # only succeeds if empty
                    except OSError:
                        pass
                message = f"Restored {restored}/{len(entries)} desktop items."
                return VerifiedResult(message) if restored == len(entries) else FailedResult(message)
            push_undo(f"desktop organization ({len(journal)} files)", restore)


def get_file_info(path: str, name: str = "") -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"Not found: {target.name}"

        stat = target.stat()
        info = {
            "Name":      target.name,
            "Type":      "Folder" if target.is_dir() else "File",
            "Size":      _format_size(stat.st_size),
            "Location":  str(target.parent),
            "Created":   datetime.fromtimestamp(stat.st_ctime).strftime("%Y-%m-%d %H:%M"),
            "Modified":  datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
            "Extension": target.suffix or "—",
        }
        return VerifiedResult("\n".join(f"  {k}: {v}" for k, v in info.items()))

    except Exception as e:
        return f"Could not get file info: {e}"

def approval_targets(params):
    """Bind a decision to the selected objects even if a path is replaced while waiting."""
    action = str(params.get("action", "")).strip().lower()
    if action not in {"create_file", "create_folder", "read", "info", "write", "delete",
                      "move", "copy", "rename"}:
        return ()
    source = _resolve_path(params.get("path", "desktop")) / (params.get("name") or "")
    paths = [source]
    if action in ("move", "copy") and params.get("destination"):
        dst = _resolve_path(params["destination"])
        paths.append(dst / source.name if dst.is_dir() else dst)
    if action == "rename" and params.get("new_name"):
        paths.append(source.parent / params["new_name"])
    return tuple((str(path.resolve()), _revision(path) if path.exists() else None)
                 for path in paths)


def file_controller(
    parameters: dict = None,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    action = params.get("action", "").lower().strip()
    path   = params.get("path", "desktop")
    name   = params.get("name", "")

    if player:
        player.write_log(f"[file] {action} {name or path}")

    try:
        if action == "list":
            return list_files(path)

        elif action == "create_file":
            return create_file(path, name=name, content=params.get("content", ""))

        elif action == "create_folder":
            return create_folder(path, name=name)

        elif action == "delete":
            return delete_file(path, name=name)

        elif action == "move":
            return move_file(path, name=name, destination=params.get("destination", ""))

        elif action == "copy":
            return copy_file(path, name=name, destination=params.get("destination", ""))

        elif action == "rename":
            return rename_file(path, name=name, new_name=params.get("new_name", ""))

        elif action == "read":
            return read_file(path, name=name)

        elif action == "write":
            return write_file(
                path, name=name,
                content=params.get("content", ""),
                append=params.get("append", False)
            )

        elif action == "find":
            return find_files(
                name=name or params.get("name", ""),
                extension=params.get("extension", ""),
                path=path,
                max_results=min(int(params.get("max_results", 20)), 50),
            )

        elif action == "largest":
            return get_largest_files(
                path=path,
                count=int(params.get("count", 10)),
            )

        elif action == "disk_usage":
            return get_disk_usage(path)

        elif action == "organize_desktop":
            return organize_desktop()

        elif action == "info":
            return get_file_info(path, name=name)

        else:
            return f"Unknown action: '{action}'"

    except Exception as e:
        return f"File controller error ({action}): {e}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "file_controller",
    "description": "Manages files and folders: list, create, delete, move, copy, rename, read, write, find, disk usage.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "list | create_file | create_folder | delete | move | copy | rename | read | write | find | largest | disk_usage | organize_desktop | info"
            },
            "path": {
                "type": "STRING",
                "description": "File/folder path or shortcut: desktop, downloads, documents, home"
            },
            "destination": {
                "type": "STRING",
                "description": "Destination path for move/copy"
            },
            "new_name": {
                "type": "STRING",
                "description": "New name for rename"
            },
            "content": {
                "type": "STRING",
                "description": "Content for create_file/write"
            },
            "name": {
                "type": "STRING",
                "description": "File name to search for"
            },
            "extension": {
                "type": "STRING",
                "description": "File extension to search (e.g. .pdf)"
            },
            "count": {
                "type": "INTEGER",
                "description": "Number of results for largest"
            }
        },
        "required": [
            "action"
        ]
    },
    "handler": file_controller,
}
