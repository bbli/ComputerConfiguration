#!/usr/bin/env python3
"""Offline real-TTY original for the helper-restart experiment.

Runs as a real child under the real hp supervisor. It reads stdin nonces and
replies with a deterministic transformation that includes its exact process
identity. It never inspects or changes hp, Herdr, tmux or Neovim state.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import sys
import tempfile
import time
from pathlib import Path


def identity() -> tuple[int, str]:
    raw = Path(f"/proc/{os.getpid()}/stat").read_text()
    fields = raw[raw.rfind(") ") + 2:].split()
    return os.getpid(), fields[19]


def save(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".fixture-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def response_for(nonce: str, pid: int, start: str) -> str:
    raw = f"helper-restart-v1\0{nonce}\0{pid}\0{start}".encode()
    return "HP-RSP-" + hashlib.sha256(raw).hexdigest()[:16]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--record-dir", type=Path, required=True)
    parser.add_argument("--label", required=True)
    args = parser.parse_args()
    if not args.record_dir.is_absolute() or not args.label:
        parser.error("record dir must be absolute; label must be nonempty")
    args.record_dir.mkdir(parents=True, exist_ok=True)
    pid, start = identity()
    stopping = False

    def stop(_number, _frame):
        nonlocal stopping
        stopping = True

    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, stop)
    save(args.record_dir / "startup.json", {
        "label": args.label, "pid": pid, "start": start,
        "argv": sys.argv, "time": time.time(), "time_ns": time.time_ns(),
        "stdin_isatty": os.isatty(0), "stdout_isatty": os.isatty(1),
        "stderr_isatty": os.isatty(2),
    })
    print(f"HP-LIVE-READY {args.label} pid={pid} start={start}", flush=True)
    while not stopping:
        line = sys.stdin.readline()
        if line == "":
            break
        nonce = line.strip()
        if not nonce:
            continue
        response = response_for(nonce, pid, start)
        save(args.record_dir / f"event-{time.time_ns()}.json", {
            "pid": pid, "start": start, "nonce": nonce,
            "response": response, "time": time.time(), "time_ns": time.time_ns(),
        })
        print(response, flush=True)
    print(f"HP-LIVE-STOP {args.label} pid={pid}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
