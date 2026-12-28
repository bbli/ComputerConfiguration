#!/usr/bin/env python3
"""Offline original-agent fixture for ORIGIN-CLOSE-ALL.

This is the real child executable launched by hp.  It owns a TTY, records its
kernel PID/start identity once, stays alive until explicitly signaled, and does
not inspect or mutate Herdr, hp state, tmux or Neovim.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path


def identity() -> tuple[int, str]:
    pid = os.getpid()
    raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    fields = raw[raw.rfind(") ") + 2 :].split()
    return pid, fields[19]


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".origin-close-fixture-", dir=path.parent)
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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--marker", required=True)
    args = parser.parse_args()
    if not args.record.is_absolute() or not args.marker:
        parser.error("record must be an absolute path and marker nonempty")

    stopping = threading.Event()

    def stop(_signum, _frame):
        stopping.set()

    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT):
        signal.signal(number, stop)

    pid, start = identity()
    try:
        cwd = os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        cwd = None
    try:
        size = os.get_terminal_size(0)
        tty_size = {"rows": size.lines, "cols": size.columns}
    except OSError as error:
        tty_size = {"error": str(error)}
    record = {
        "pid": pid,
        "start": start,
        "marker": args.marker,
        "argv": sys.argv,
        "cwd": cwd,
        "stdin_isatty": os.isatty(0),
        "stdout_isatty": os.isatty(1),
        "stderr_isatty": os.isatty(2),
        "tty_size": tty_size,
        "time": time.time(),
        "time_ns": time.time_ns(),
    }
    atomic_json(args.record, record)
    print(f"{args.marker}_READY pid={pid} start={start}", flush=True)
    while not stopping.wait(0.2):
        pass
    print(f"{args.marker}_STOPPING pid={pid}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
