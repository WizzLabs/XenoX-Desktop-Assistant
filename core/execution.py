"""Live execution boundaries. Never persist model arguments, outputs or credentials."""
import asyncio
import hashlib
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path

MAX_STEPS = 16
_current = ContextVar("current_operation", default=None)
# Detached executor work from a disconnected session must drain before another mutation.
_worker = threading.Lock()


class Stopped(BaseException):
    """Control flow that legacy handlers' broad except Exception must not swallow."""


@contextmanager
def operation(stop):
    marker = _current.set(stop)
    try:
        yield
    finally:
        _current.reset(marker)


def checkpoint():
    stop = _current.get()
    if stop is not None and stop.is_set():
        raise Stopped()


def pause(seconds):
    stop = _current.get()
    if stop is None:
        time.sleep(seconds)
    elif stop.wait(seconds):
        raise Stopped()


def _invoke(fn, args, kwargs):
    checkpoint()
    if not _worker.acquire(blocking=False):
        raise RuntimeError("Another operation is still finishing. Inspect its outcome first.")
    try:
        checkpoint()
        return fn(*args, **kwargs)
    finally:
        _worker.release()


async def run(fn, *args, **kwargs):
    # asyncio.to_thread propagates the operation token into synchronous action modules.
    try:
        return await asyncio.to_thread(_invoke, fn, args, kwargs)
    except asyncio.CancelledError:
        stop = _current.get()
        if stop is not None:
            stop.set()
        raise


def run_owned(command, *, timeout):
    """Bounded child for file conversion and probing. Never terminate unrelated processes."""
    checkpoint()
    deadline = time.monotonic() + timeout
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
        try:
            while True:
                checkpoint()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Processing deadline exceeded")
                try:
                    stdout, _ = child.communicate(timeout=min(0.15, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            checkpoint()
            if child.returncode != 0:
                raise RuntimeError(f"Processor returned exit code {child.returncode}")
            return stdout
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def wait_browser(future, timeout):
    deadline = time.monotonic() + timeout
    try:
        while True:
            checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Browser operation timed out")
            try:
                return future.result(timeout=min(remaining, 0.1))
            except TimeoutError:
                if future.done():
                    return future.result()
    except (Stopped, TimeoutError):
        future.cancel()
        raise


def fingerprint(call_id):
    return hashlib.sha256(call_id.encode()).hexdigest() if call_id else None


class Journal:
    """Closed steps are never auto-replayed. Unknown outcomes require owner review."""
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS steps(
                batch TEXT, step INTEGER, call_hash TEXT UNIQUE, tool TEXT,
                state TEXT, created INTEGER, PRIMARY KEY(batch, step))""")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            yield db

    def outstanding(self):
        with self.connection() as db:
            return db.execute("""SELECT batch, step, tool, state FROM steps
                WHERE state IN ('running','planned','interrupted','unknown')
                ORDER BY rowid DESC LIMIT 16""").fetchall()

    def plan(self, calls):
        if not 1 <= len(calls) <= MAX_STEPS:
            raise ValueError("Invalid operation count")
        batch = uuid.uuid4().hex
        with self.connection() as db:
            for index, call in enumerate(calls):
                # Accept the whole plan or none. A duplicate later step blocks the first too.
                name = call.name or ""
                if not name.isidentifier() or len(name) > 64:
                    raise ValueError("Invalid tool name")
                db.execute("INSERT INTO steps VALUES(?,?,?,?,?,?)",
                           (batch, index, fingerprint(call.id), name, "planned", int(time.time())))
            db.execute("""DELETE FROM steps WHERE batch IN (
                SELECT batch FROM steps GROUP BY batch
                HAVING SUM(state IN ('running','planned','interrupted','unknown'))=0
                ORDER BY MAX(rowid) DESC LIMIT -1 OFFSET 1024)""")
        return batch

    def record(self, batch, step, state):
        expected = "planned" if state in {"running", "skipped"} else "running"
        with self.connection() as db:
            update = db.execute("UPDATE steps SET state=? WHERE batch=? AND step=? AND state=?",
                                (state, batch, step, expected))
            if update.rowcount != 1:
                raise RuntimeError("Invalid operation transition")

    def close_batch(self, batch):
        with self.connection() as db:
            db.execute("""UPDATE steps SET state=CASE state
                WHEN 'running' THEN 'unknown' ELSE 'skipped' END
                WHERE batch=? AND state IN ('running','planned')""", (batch,))

    def reviewable(self):
        with self.connection() as db:
            return db.execute("""SELECT batch, step, tool, state FROM steps
                WHERE state IN ('interrupted','unknown') ORDER BY rowid DESC LIMIT 16""").fetchall()

    def acknowledge(self, rows):
        # Never change a running step, erase its outcome or permit replay.
        with self.connection() as db:
            for batch, step, tool, state in rows:
                if state not in {"unknown", "interrupted"}:
                    raise ValueError("Only terminal unresolved results can be reviewed")
                db.execute("""UPDATE steps SET state=? WHERE batch=? AND step=?
                            AND tool=? AND state=?""",
                           ("reviewed_" + state, batch, step, tool, state))

    def recent(self):
        with self.connection() as db:
            return db.execute("""SELECT batch, step, tool, state FROM steps
                WHERE batch IN (SELECT batch FROM steps GROUP BY batch
                    ORDER BY MAX(rowid) DESC LIMIT 8)
                ORDER BY rowid""").fetchall()

