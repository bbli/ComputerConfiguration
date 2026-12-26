#!/usr/bin/env python3
"""Offline interactive original child for observing delivered input bytes."""
from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import sys
import tempfile
import time
import tty
from pathlib import Path


def identity() -> tuple[int, str]:
    pid = os.getpid()
    raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    fields = raw[raw.rfind(") ") + 2 :].split()
    return pid, fields[19]


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".fixture-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def append_jsonl(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        payload = (json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8")
        if os.write(fd, payload) != len(payload):
            raise OSError("short fixture journal write")
        os.fsync(fd)
    finally:
        os.close(fd)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    args = parser.parse_args()
    if not args.record.is_absolute() or not args.input.is_absolute():
        parser.error("record and input paths must be absolute")
    pid, start = identity()
    nonce = secrets.token_hex(8)
    try:
        cwd = os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        cwd = None
    record = {
        "pid": pid,
        "start": start,
        "nonce": nonce,
        "argv": sys.argv,
        "script": sys.argv[0],
        "cwd": cwd,
        "stdin_isatty": os.isatty(0),
        "stdout_isatty": os.isatty(1),
        "stderr_isatty": os.isatty(2),
        "time": time.time(),
    }
    if not args.input.exists():
        fd = os.open(args.input, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    atomic_json(args.record, record)
    print(f"HP_FIXTURE_READY_{nonce}", flush=True)
    tty.setcbreak(0)
    count = 0
    while True:
        data = os.read(0, 4096)
        if not data:
            break
        count += 1
        append_jsonl(
            args.input,
            {
                "pid": pid,
                "start": start,
                "nonce": nonce,
                "index": count,
                "bytes_b64": base64.b64encode(data).decode("ascii"),
                "byte_length": len(data),
                "time": time.time(),
            },
        )
        print(f"HP_FIXTURE_INPUT_{nonce}:{len(data)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
