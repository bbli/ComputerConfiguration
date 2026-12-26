#!/usr/bin/env python3
"""Poll the fixture's own input journal; passive observation only."""
from __future__ import annotations

import argparse
import base64
import json
import time
from pathlib import Path


def read_bytes(journal: Path, startup: Path | None):
    records = []
    malformed = 0
    if journal.is_file():
        for line in journal.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                malformed += 1
    data = bytearray()
    valid = True
    for item in records:
        try:
            chunk = base64.b64decode(item["bytes_b64"], validate=True)
        except (KeyError, ValueError, TypeError):
            valid = False
            continue
        if item.get("byte_length") != len(chunk):
            valid = False
        data.extend(chunk)
    if startup is not None:
        try:
            fixture = json.loads(startup.read_text(encoding="utf-8"))
            for item in records:
                if any(item.get(k) != fixture.get(k) for k in ("pid", "start", "nonce")):
                    valid = False
        except (OSError, ValueError):
            valid = False
    return records, bytes(data), valid and malformed == 0, malformed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--startup", type=Path)
    parser.add_argument("--expect", choices=("ctrl-b", "full", "f12"), required=True)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    started = time.monotonic()
    deadline = started + args.timeout
    matched = False
    records = []
    data = b""
    valid = False
    malformed = 0
    while True:
        records, data, valid, malformed = read_bytes(args.journal, args.startup)
        if args.expect == "ctrl-b":
            matched = valid and b"\x02" in data
        elif args.expect == "f12":
            matched = valid and data == b"\x1b[24~"
        else:
            matched = valid and data == b"\x02q"
        if matched or time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    ended = time.time()
    value = {
        "expect": args.expect,
        "matched": bool(matched),
        "timeout": bool(not matched and time.monotonic() >= deadline),
        "started_at": time.time() - (time.monotonic() - started),
        "ended_at": ended,
        "journal": str(args.journal),
        "exists": args.journal.is_file(),
        "records": records,
        "record_identity_and_shape_valid": bool(valid),
        "malformed": malformed,
        "bytes_b64": base64.b64encode(data).decode("ascii"),
        "bytes_hex": data.hex(),
        "byte_length": len(data),
    }
    if args.expect == "ctrl-b":
        value["ctrl_b_received_before_q"] = bool(matched)
        value["q_sent"] = False
    elif args.expect == "f12":
        value["f12_received"] = bool(matched)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"expect": args.expect, "matched": matched, "bytes_hex": data.hex()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
