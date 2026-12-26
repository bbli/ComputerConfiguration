#!/usr/bin/env python3
"""Run candidate hp in foreground and emit a fresh out-of-band return marker."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import tempfile
import time
from pathlib import Path


def write_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".exit-status-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".exit-sidecar-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", type=Path, required=True)
    parser.add_argument("--runtime-dir", required=True)
    parser.add_argument("--hp", required=True)
    parser.add_argument("hp_argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.status.is_absolute():
        parser.error("status path must be absolute")
    hp_argv = list(args.hp_argv)
    if hp_argv and hp_argv[0] == "--":
        hp_argv = hp_argv[1:]
    marker = "LE_LINK_WRAPPER_RETURNED_" + secrets.token_hex(8)
    env = os.environ.copy()
    env["XDG_RUNTIME_DIR"] = args.runtime_dir
    started_ns = time.time_ns()
    completed = subprocess.run([args.hp, *hp_argv], env=env)
    ended_ns = time.time_ns()
    status = int(completed.returncode)
    marker_line = f"{marker}_{status}"
    write_text(args.status, f"{status}\n")
    record = {
        "hp": args.hp,
        "hp_argv": hp_argv,
        "runtime_dir": args.runtime_dir,
        "marker": marker,
        "marker_line": marker_line,
        "status": status,
        "started_time_ns": started_ns,
        "ended_time_ns": ended_ns,
        "started_time": started_ns / 1_000_000_000,
        "ended_time": ended_ns / 1_000_000_000,
        "pid": os.getpid(),
    }
    try:
        raw = Path(f"/proc/{os.getpid()}/stat").read_text(encoding="utf-8")
        record["start"] = raw[raw.rfind(") ") + 2 :].split()[19]
    except Exception:
        pass
    write_json(args.status.with_name(args.status.name + ".json"), record)
    print(marker_line, flush=True)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
