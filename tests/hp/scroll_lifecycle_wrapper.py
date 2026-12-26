#!/usr/bin/env python3
"""Run candidate hp in foreground and record exact local return status."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def write_status(path: Path, status: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".status-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(f"{status}\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", type=Path, required=True)
    parser.add_argument("--marker", required=True)
    parser.add_argument("--runtime-dir", required=True)
    parser.add_argument("--hp", required=True)
    parser.add_argument("hp_argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.status.is_absolute():
        parser.error("status path must be absolute")
    hp_argv = list(args.hp_argv)
    if hp_argv and hp_argv[0] == "--":
        hp_argv = hp_argv[1:]
    env = os.environ.copy()
    env["XDG_RUNTIME_DIR"] = args.runtime_dir
    started_ns = time.time_ns()
    completed = subprocess.run([args.hp, *hp_argv], env=env)
    ended_ns = time.time_ns()
    status = int(completed.returncode)
    write_status(args.status, status)
    record = {
        "hp": args.hp,
        "hp_argv": hp_argv,
        "runtime_dir": args.runtime_dir,
        "status": status,
        "started_time_ns": started_ns,
        "ended_time_ns": ended_ns,
        "marker": args.marker,
        "pid": os.getpid(),
    }
    try:
        p = Path(f"/proc/{os.getpid()}/stat").read_text()
        record["start"] = p[p.rfind(") ") + 2 :].split()[19]
    except Exception:
        pass
    sidecar = args.status.with_name(args.status.name + ".json")
    try:
        sidecar.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
    print(f"{args.marker}_{status}", flush=True)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
