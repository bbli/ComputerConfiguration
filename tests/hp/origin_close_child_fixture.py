#!/usr/bin/env python3
"""Offline original/covered-child fixture for ORIGIN-CLOSE-CHILD.

The parent A stays busy on its real TTY and spawns a real child C in the same
process group/session. A exits on TERM. C records TERM and deliberately does not
exit, providing the A-before-C continuation discriminator. Neither inspects or
mutates Herdr or hp state.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


def proc_identity(pid: int | None = None) -> dict:
    pid = pid or os.getpid()
    raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    fields = raw[raw.rfind(") ") + 2 :].split()
    return {
        "pid": pid,
        "start": fields[19],
        "state": fields[0],
        "group": int(fields[2]),
        "session": int(fields[3]),
    }


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".origin-close-child-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def record_signal(path: Path, identity: dict, signum: int, phase: str) -> None:
    previous = read_json(path)
    events = list(previous.get("events") or [])
    event = {
        **identity,
        "signal": signum,
        "time": time.time(),
        "time_ns": time.time_ns(),
        "phase": phase,
        "busy_phase": phase,
        "completion_emitted": False,
    }
    events.append(event)
    atomic_json(path, {**event, "events": events})


def derived(record: Path) -> tuple[Path, Path, Path]:
    stem = record.with_suffix("")
    return (
        Path(f"{stem}-child.json"),
        Path(f"{stem}-signals-a.json"),
        Path(f"{stem}-signals-c.json"),
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--marker", required=True)
    parser.add_argument("--child", action="store_true")
    args = parser.parse_args()
    if not args.record.is_absolute() or not args.marker:
        parser.error("record must be an absolute path and marker nonempty")
    child_record, signals_a, signals_c = derived(args.record)

    if args.child:
        identity = proc_identity()
        stopping = threading.Event()

        def record_c_signal(signum, _frame):
            record_signal(signals_c, identity, signum, "busy")
            # Deliberately return without exiting: a cooperative handler must
            # not establish C termination. Only uncatchable force ends C.

        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT):
            signal.signal(number, record_c_signal)
        atomic_json(child_record, {
            **identity,
            "marker": args.marker,
            "ready": True,
            "phase": "busy",
            "handlers_installed": True,
            "time": time.time(),
            "time_ns": time.time_ns(),
        })
        print(f"{args.marker}_BUSY pid={identity['pid']} start={identity['start']}", flush=True)
        # No self-exit path. The outer test never signals this process.
        while True:
            time.sleep(0.1)

    # Original A.
    identity = proc_identity()
    stopping = threading.Event()

    def stop_a(signum, _frame):
        record_signal(signals_a, identity, signum, "busy" if not stopping.is_set() else "stopping")
        stopping.set()

    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT):
        signal.signal(number, stop_a)

    # Inherit A's process group and session: no setsid/setpgid.
    child = subprocess.Popen([
        sys.executable, __file__, "--child", "--record", str(args.record),
        "--marker", args.marker + "_CHILD",
    ])
    deadline = time.monotonic() + 10
    child_info = None
    while time.monotonic() < deadline:
        child_info = None
        try:
            child_info = json.loads(child_record.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            child_info = None
        if isinstance(child_info, dict) and child_info.get("ready"):
            break
        if child.poll() is not None:
            raise RuntimeError("covered child exited before readiness")
        time.sleep(0.02)
    if not isinstance(child_info, dict) or not child_info.get("ready"):
        child.kill()
        raise RuntimeError("covered child readiness timeout")
    current_child = proc_identity(child_info["pid"])
    if not current_child or current_child["start"] != str(child_info["start"]):
        child.kill()
        raise RuntimeError("covered child identity changed at startup")
    if current_child["group"] != identity["pid"] or current_child["session"] != identity["pid"]:
        child.kill()
        raise RuntimeError("covered child escaped original group/session")

    record = {
        "pid": identity["pid"],
        "start": identity["start"],
        "group": identity["group"],
        "session": identity["session"],
        "marker": args.marker,
        "phase": "busy",
        "child_ready": True,
        "child": {
            "pid": current_child["pid"],
            "start": current_child["start"],
            "group": current_child["group"],
            "session": current_child["session"],
            "marker": child_info.get("marker"),
        },
        "argv": sys.argv,
        "stdin_isatty": os.isatty(0),
        "stdout_isatty": os.isatty(1),
        "stderr_isatty": os.isatty(2),
        "time": time.time(),
        "time_ns": time.time_ns(),
    }
    atomic_json(args.record, record)
    print(f"{args.marker}_BUSY pid={identity['pid']} start={identity['start']} child={current_child['pid']}", flush=True)
    # Active busy state until a real OS termination signal; never self-completes.
    while not stopping.wait(0.2):
        pass
    print(f"{args.marker}_STOPPING pid={identity['pid']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
