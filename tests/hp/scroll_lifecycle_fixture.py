#!/usr/bin/env python3
"""Offline original child for LIFE-REATTACH: genuine terminal output and input evidence."""
from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import sys
import tempfile
import termios
import threading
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


def terminal_observation() -> dict:
    try:
        size = os.get_terminal_size(0)
        return {"ok": True, "rows": max(int(size.lines), 8), "cols": max(int(size.columns), 20)}
    except OSError as error:
        return {"ok": False, "error": str(error), "rows": None, "cols": None}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", choices=("A", "B"), required=True)
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--emitted", type=Path, required=True)
    parser.add_argument("--size-ledger", type=Path, required=True)
    parser.add_argument("--response-ledger", type=Path)
    args = parser.parse_args()
    paths = [args.record, args.input, args.emitted, args.size_ledger]
    if args.response_ledger is not None:
        paths.append(args.response_ledger)
    for path in paths:
        if not path.is_absolute():
            parser.error("all ledger paths must be absolute")
    if args.role == "A" and args.response_ledger is None:
        parser.error("role A requires --response-ledger")

    # Real noncanonical single-byte reads without kernel echo contaminating output.
    tty.setcbreak(0)
    attrs = termios.tcgetattr(0)
    attrs[3] &= ~(termios.ECHO | termios.ECHONL)
    termios.tcsetattr(0, termios.TCSANOW, attrs)
    active = termios.tcgetattr(0)
    echo_disabled = not (active[3] & (termios.ECHO | termios.ECHONL))

    pid, start = identity()
    nonce = secrets.token_hex(6)
    role = args.role
    prefix = f"LC{role}"
    size0 = terminal_observation()
    rows = int(size0["rows"] or 24)
    cols = int(size0["cols"] or 80)
    try:
        cwd = os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        cwd = None
    record = {
        "role": role,
        "pid": pid,
        "start": start,
        "nonce": nonce,
        "argv": sys.argv,
        "script": sys.argv[0],
        "cwd": cwd,
        "stdin_isatty": os.isatty(0),
        "stdout_isatty": os.isatty(1),
        "stderr_isatty": os.isatty(2),
        "size": size0,
        "rows": rows,
        "cols": cols,
        "time": time.time(),
        "time_ns": time.time_ns(),
        "echo_disabled": echo_disabled,
        "echo_flag": bool(active[3] & termios.ECHO),
        "echonl_flag": bool(active[3] & termios.ECHONL),
        "response_ledger": str(args.response_ledger) if args.response_ledger is not None else None,
    }
    if not args.input.exists():
        fd = os.open(args.input, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    atomic_json(args.record, record)
    atomic_json(args.size_ledger, {
        "role": role, "pid": pid, "start": start, "nonce": nonce,
        "reason": "startup", "time": time.time(), **size0,
    })

    last = [size0]
    def watch_size() -> None:
        while True:
            time.sleep(0.1)
            now = terminal_observation()
            old = last[0]
            if (now.get("ok"), now.get("rows"), now.get("cols")) != (old.get("ok"), old.get("rows"), old.get("cols")):
                last[0] = now
                try:
                    atomic_json(args.size_ledger, {
                        "role": role, "pid": pid, "start": start, "nonce": nonce,
                        "reason": "change", "time": time.time(), **now,
                    })
                except OSError:
                    pass
    threading.Thread(target=watch_size, daemon=True).start()

    stale_prefix = f"{prefix}_STALE_{nonce}_"
    current_prefix = f"{prefix}_CUR_{nonce}_"
    stale_count = max(rows + 25, 80)
    stale_lines = [f"{stale_prefix}{index:04d}" for index in range(stale_count)]
    current_lines = [f"{current_prefix}{index:04d}" for index in range(4)] + [f"{current_prefix}END"]
    new_prefix = f"{prefix}_NEW_{nonce}_"
    new_count = max(3 * rows + 12, 80)
    new_lines = [f"{new_prefix}{index:04d}" for index in range(new_count)]
    new_late = f"{new_prefix}LATE"
    typed_payload = f"LC{role}_TYPED_{nonce}"
    response_text = f"LC{role}_RESPONSE_{nonce}_ACK"

    emitted = {
        "role": role,
        "pid": pid,
        "start": start,
        "nonce": nonce,
        "rows": rows,
        "cols": cols,
        "stale_prefix": stale_prefix,
        "stale_count": stale_count,
        "stale_first": stale_lines[0],
        "stale_last": stale_lines[-1],
        "current_prefix": current_prefix,
        "current_count": len(current_lines),
        "current_first": current_lines[0],
        "current_last": current_lines[-1],
        "current_lines": current_lines,
        "clear_sequence_hex": "1b5b324a1b5b48",
        "lines_have_ansi": True,
        "mouse_sequences_emitted": False,
        "new_prefix": new_prefix,
        "new_count": new_count,
        "new_first": new_lines[0],
        "new_late": new_late,
        "new_lines": [],
        "responded": False,
        "typed_payload": typed_payload if role == "A" else None,
        "response_text": response_text if role == "A" else None,
        "echo_disabled": echo_disabled,
        "time": time.time(),
        "time_ns": time.time_ns(),
    }
    atomic_json(args.emitted, emitted)
    if args.response_ledger is not None:
        atomic_json(args.response_ledger, {
            "role": role, "pid": pid, "start": start, "nonce": nonce,
            "typed_payload": typed_payload, "response_text": response_text,
            "echo_disabled": echo_disabled, "emitted": False,
            "receipt_time_ns": None, "emission_time_ns": None,
            "receipt_size": None,
        })

    # Genuine stale content scrolls off, then terminal clear/home establishes
    # the current screen for the later takeover to restore.
    stale_output = "\n".join(stale_lines) + "\n"
    sys.stdout.write(stale_output)
    sys.stdout.flush()
    sys.stdout.write("\x1b[2J\x1b[H")
    sys.stdout.write("\n".join(current_lines) + "\n")
    sys.stdout.flush()

    received = bytearray()
    responded = False
    count = 0
    while True:
        data = os.read(0, 4096)
        if not data:
            break
        count += 1
        read_time_ns = time.time_ns()
        size_now = terminal_observation()
        append_jsonl(args.input, {
            "role": role, "pid": pid, "start": start, "nonce": nonce,
            "index": count, "bytes_b64": base64.b64encode(data).decode("ascii"),
            "byte_length": len(data), "time": time.time(), "time_ns": read_time_ns,
            "size": size_now,
        })
        if role == "A" and args.response_ledger is not None:
            received.extend(data)
            allowed = [typed_payload.encode("ascii") + ending for ending in (b"\n", b"\r", b"\r\n")]
            if not responded and bytes(received) in allowed:
                new_count_now = max(3 * int(size_now["rows"] or rows) + 12, 80)
                new_lines_now = [f"{new_prefix}{index:04d}" for index in range(new_count_now)]
                sys.stdout.write("\n".join([*new_lines_now, new_late]) + "\n")
                sys.stdout.flush()
                emission_time_ns = time.time_ns()
                response = {
                    "role": role, "pid": pid, "start": start, "nonce": nonce,
                    "typed_payload": typed_payload, "response_text": response_text,
                    "echo_disabled": echo_disabled, "emitted": True,
                    "receipt_time_ns": read_time_ns, "emission_time_ns": emission_time_ns,
                    "receipt_size": size_now,
                    "new_count": new_count_now,
                    "new_first": new_lines_now[0],
                    "new_late": new_late,
                    "new_lines": new_lines_now,
                }
                atomic_json(args.response_ledger, response)
                emitted.update({
                    "responded": True,
                    "response_time_ns": emission_time_ns,
                    "response_size": size_now,
                    "new_count": new_count_now,
                    "new_first": new_lines_now[0],
                    "new_late": new_late,
                    "new_lines": new_lines_now,
                })
                atomic_json(args.emitted, emitted)
                responded = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
