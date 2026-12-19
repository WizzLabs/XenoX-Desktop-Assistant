#!/usr/bin/env python3
"""Capture a repeatable process/RAM baseline without changing XenoX settings."""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

import psutil


def _live_processes(root: psutil.Process) -> list[psutil.Process]:
    processes = [root]
    try:
        processes.extend(root.children(recursive=True))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    live = []
    seen = set()
    for process in processes:
        if process.pid in seen:
            continue
        seen.add(process.pid)
        try:
            if process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
                live.append(process)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return live


def capture_process_tree(root: psutil.Process) -> dict:
    rows = []
    for process in _live_processes(root):
        try:
            memory = process.memory_info().rss
            rows.append({
                "pid": process.pid,
                "name": process.name(),
                "rss_bytes": memory,
                "rss_mib": round(memory / (1024 * 1024), 2),
                "threads": process.num_threads(),
                "is_root": process.pid == root.pid,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    rows.sort(key=lambda row: (-row["rss_bytes"], row["pid"]))
    return {
        "rss_bytes": sum(row["rss_bytes"] for row in rows),
        "process_count": len(rows),
        "thread_count": sum(row["threads"] for row in rows),
        "processes": rows,
    }


def summarize(samples: list[dict], *, root_pid: int, startup_seconds: float,
              readiness_method: str, interval: float) -> dict:
    rss = [sample["rss_bytes"] for sample in samples]
    process_counts = [sample["process_count"] for sample in samples]
    thread_counts = [sample["thread_count"] for sample in samples]
    last = samples[-1]
    return {
        "root_pid": root_pid,
        "startup_seconds": round(startup_seconds, 3),
        "readiness_method": readiness_method,
        "sample_count": len(samples),
        "sample_interval_seconds": interval,
        "idle_rss_mib": {
            "median": round(statistics.median(rss) / (1024 * 1024), 2),
            "minimum": round(min(rss) / (1024 * 1024), 2),
            "maximum": round(max(rss) / (1024 * 1024), 2),
        },
        "process_count": {
            "median": statistics.median(process_counts),
            "maximum": max(process_counts),
        },
        "thread_count": {
            "median": statistics.median(thread_counts),
            "maximum": max(thread_counts),
        },
        "final_process_tree": last["processes"],
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Measure XenoX startup-to-ready time plus idle process-tree RAM. "
            "Launch a command after '--', or attach to an existing --pid."
        )
    )
    parser.add_argument("--pid", type=int, help="Attach to an already-running XenoX process.")
    parser.add_argument("--sample-seconds", type=float, default=30.0)
    parser.add_argument("--interval", type=float, default=0.5)
    parser.add_argument(
        "--ready-after",
        type=float,
        help="Non-interactive verification mode: treat the process as ready after N seconds.",
    )
    parser.add_argument("--output", type=Path, help="Optional JSON output path.")
    parser.add_argument(
        "--observe-shutdown",
        action="store_true",
        help="After sampling, ask for a normal UI shutdown and record whether it exits.",
    )
    parser.add_argument("command", nargs=argparse.REMAINDER)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    command = list(args.command)
    if command and command[0] == "--":
        command.pop(0)
    if args.pid and command:
        raise SystemExit("Use either --pid or a launch command, not both.")
    if not args.pid and not command:
        raise SystemExit("Provide --pid or a launch command after '--'.")
    if args.sample_seconds <= 0 or args.interval <= 0:
        raise SystemExit("Sampling duration and interval must be positive.")

    launched = None
    started_monotonic = time.monotonic()
    if args.pid:
        root = psutil.Process(args.pid)
        started_wall = root.create_time()
        readiness_method = "attached-process-observed"
    else:
        launched = subprocess.Popen(command)
        root = psutil.Process(launched.pid)
        started_wall = time.time()
        readiness_method = "manual-ready-confirmation"

    if args.ready_after is not None:
        if args.ready_after < 0:
            raise SystemExit("--ready-after cannot be negative.")
        time.sleep(args.ready_after)
        readiness_method = f"fixed-delay-{args.ready_after:g}s"
    elif launched is not None:
        input("Press Enter when the XenoX window is usable and startup activity has settled: ")

    if launched is not None:
        startup_seconds = time.monotonic() - started_monotonic
    else:
        startup_seconds = max(0.0, time.time() - started_wall)

    samples = []
    deadline = time.monotonic() + args.sample_seconds
    while time.monotonic() < deadline:
        try:
            samples.append(capture_process_tree(root))
        except psutil.NoSuchProcess:
            break
        time.sleep(args.interval)
    if not samples:
        raise SystemExit("The target process exited before a sample could be captured.")

    result = summarize(
        samples,
        root_pid=root.pid,
        startup_seconds=startup_seconds,
        readiness_method=readiness_method,
        interval=args.interval,
    )

    if args.observe_shutdown and launched is not None:
        input("Close XenoX normally through its UI, then press Enter: ")
        shutdown_started = time.monotonic()
        try:
            exit_code = launched.wait(timeout=30)
            result["shutdown"] = {
                "exited": True,
                "seconds": round(time.monotonic() - shutdown_started, 3),
                "exit_code": exit_code,
            }
        except subprocess.TimeoutExpired:
            result["shutdown"] = {"exited": False, "timeout_seconds": 30}

    encoded = json.dumps(result, indent=2)
    print(encoded)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
