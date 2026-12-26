#!/usr/bin/env python3
"""Offline original child producing genuine plain output for SCROLL-NORMAL."""
from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import sys
import tempfile
import termios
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


def terminal_size() -> tuple[int, int]:
    try:
        size = os.get_terminal_size(sys.stdout.fileno())
        return max(size.columns, 20), max(size.lines, 8)
    except OSError:
        return 80, 24


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--emitted", type=Path, required=True)
    parser.add_argument("--response-ledger", type=Path)
    args = parser.parse_args()
    paths = [args.record, args.input, args.emitted]
    if args.response_ledger is not None:
        paths.append(args.response_ledger)
    for path in paths:
        if not path.is_absolute():
            parser.error("record, input, emitted and response ledger paths must be absolute")
    # Preserve noncanonical single-byte reads but prevent kernel line-discipline
    # echo from masquerading as a real fixture response or modifying display.
    tty.setcbreak(0)
    attrs = termios.tcgetattr(0)
    attrs[3] &= ~(termios.ECHO | termios.ECHONL)
    termios.tcsetattr(0, termios.TCSANOW, attrs)
    active = termios.tcgetattr(0)
    echo_disabled = not (active[3] & (termios.ECHO | termios.ECHONL))
    pid, start = identity()
    nonce = secrets.token_hex(6)
    cols, rows = terminal_size()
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
        "cols": cols,
        "rows": rows,
        "time": time.time(),
        "time_ns": time.time_ns(),
        "return_ack": args.response_ledger is not None,
        "echo_disabled": echo_disabled,
        "echo_flag": bool(active[3] & termios.ECHO),
        "echonl_flag": bool(active[3] & termios.ECHONL),
        "lflag": active[3],
        "typed_payload": f"SR_TYPED_{nonce}" if args.response_ledger is not None else None,
        "response_text": f"SR_RESPONSE_{nonce}_ACK" if args.response_ledger is not None else None,
        "response_ledger": str(args.response_ledger) if args.response_ledger is not None else None,
    }
    if not args.input.exists():
        fd = os.open(args.input, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    atomic_json(args.record, record)

    # A late tail block at least as tall as the PTY keeps all early markers
    # offscreen at baseline; one extra tail line lies just above the viewport.
    early_prefix = f"SN_E_{nonce}_"
    late_prefix = f"SN_L_{nonce}_"
    early_count = max(3 * rows + 12, 80)
    late_count = rows + 1
    early_lines = [f"{early_prefix}{index:04d}" for index in range(early_count)]
    late_lines = [f"{late_prefix}{index:04d}" for index in range(late_count)]
    output = [f"SN_READY_{nonce}", *early_lines, *late_lines]
    ledger = {
        "nonce": nonce,
        "rows": rows,
        "cols": cols,
        "early_prefix": early_prefix,
        "late_prefix": late_prefix,
        "early_count": early_count,
        "late_count": late_count,
        "first_early": early_lines[0],
        "last_early": early_lines[-1],
        "first_late": late_lines[0],
        "late_final_line": late_lines[-1],
        "lines_have_ansi": any("\x1b" in line for line in output),
        "mouse_sequences_emitted": any("\x1b[?100" in line for line in output),
        "time": time.time(),
        "time_ns": time.time_ns(),
        "return_ack": args.response_ledger is not None,
        "echo_disabled": echo_disabled,
        "typed_payload": f"SR_TYPED_{nonce}" if args.response_ledger is not None else None,
        "response_text": f"SR_RESPONSE_{nonce}_ACK" if args.response_ledger is not None else None,
    }
    atomic_json(args.emitted, ledger)
    typed_payload = f"SR_TYPED_{nonce}"
    response_text = f"SR_RESPONSE_{nonce}_ACK"
    if args.response_ledger is not None:
        # Initial fixture-owned ledger; emission is recorded only after the
        # exact ordinary payload and explicit newline arrive on real stdin.
        atomic_json(args.response_ledger, {
            "pid": pid,
            "start": start,
            "nonce": nonce,
            "typed_payload": typed_payload,
            "response_text": response_text,
            "echo_disabled": echo_disabled,
            "echo_flag": bool(active[3] & termios.ECHO),
            "echonl_flag": bool(active[3] & termios.ECHONL),
            "emitted": False,
            "receipt_time_ns": None,
            "emission_time_ns": None,
        })
    sys.stdout.write("\n".join(output) + "\n")
    sys.stdout.flush()
    count = 0
    received = bytearray()
    responded = False
    while True:
        data = os.read(0, 4096)
        if not data:
            break
        count += 1
        read_time_ns = time.time_ns()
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
                "time_ns": read_time_ns,
            },
        )
        if args.response_ledger is not None:
            received.extend(data)
            allowed = [typed_payload.encode("ascii") + ending for ending in (b"\n", b"\r", b"\r\n")]
            if not responded and bytes(received) in allowed:
                sys.stdout.write(response_text + "\n")
                sys.stdout.flush()
                emission_time_ns = time.time_ns()
                atomic_json(args.response_ledger, {
                    "pid": pid,
                    "start": start,
                    "nonce": nonce,
                    "typed_payload": typed_payload,
                    "response_text": response_text,
                    "echo_disabled": echo_disabled,
                    "echo_flag": bool(active[3] & termios.ECHO),
                    "echonl_flag": bool(active[3] & termios.ECHONL),
                    "emitted": True,
                    "receipt_time_ns": read_time_ns,
                    "emission_time_ns": emission_time_ns,
                })
                responded = True
        else:
            print(f"HP_FIXTURE_INPUT_{nonce}:{len(data)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
