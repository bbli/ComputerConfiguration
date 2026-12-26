#!/usr/bin/env python3
"""Recorded public-Herdr pane action helper for LIFE-REATTACH."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scroll_lifecycle_common as common


def run_capture(capture: Path, label: str, tag: str, argv: list[str], timeout: float = 15.0) -> dict:
    started = time.time()
    started_ns = time.time_ns()
    try:
        completed = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        status = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as error:
        status = "timeout"
        stdout, stderr = error.stdout or b"", error.stderr or b""
    ended = time.time()
    ended_ns = time.time_ns()
    stem = capture / f"lifecycle-action-{label}-{tag}"
    Path(str(stem) + ".stdout").write_bytes(stdout)
    Path(str(stem) + ".stderr").write_bytes(stderr)
    Path(str(stem) + ".status").write_text(str(status) + "\n", encoding="utf-8")
    return {
        "argv": argv,
        "status": status,
        "time": started,
        "time_ns": started_ns,
        "ended_time": ended,
        "ended_time_ns": ended_ns,
        "stdout": stdout.decode("utf-8", "replace"),
        "stderr": stderr.decode("utf-8", "replace"),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bindings", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    key = sub.add_parser("key")
    key.add_argument("--role", choices=("old", "new", "b"), required=True)
    key.add_argument("--label", required=True)
    key.add_argument("--key", action="append", required=True)
    text = sub.add_parser("text")
    text.add_argument("--role", choices=("old", "new", "b"), required=True)
    text.add_argument("--label", required=True)
    text.add_argument("--text", required=True)
    resize = sub.add_parser("resize")
    resize.add_argument("--role", choices=("old", "new", "b"), required=True)
    resize.add_argument("--label", required=True)
    resize.add_argument("--direction", choices=("left", "right", "up", "down"), required=True)
    resize.add_argument("--amount", type=float, required=True)
    args = parser.parse_args()
    bindings = common.load_json(args.bindings)
    if not isinstance(bindings, dict):
        raise SystemExit("bindings unavailable")
    capture = Path(bindings["capture_dir"]).resolve()
    herdr = bindings["herdr_bin"]
    session = bindings["session"]
    pane = bindings["roles"][args.role]["pane_id"]
    prefix = [herdr, "--session", session, "pane"]
    if args.command == "key":
        argv = [*prefix, "send-keys", pane, *args.key]
        result = run_capture(capture, args.label, "key", argv)
        record = {
            "kind": "key", "label": args.label, "role": args.role, "pane": pane,
            "keys": args.key, **result,
            "time": result["time"], "ended_time": result["ended_time"],
        }
        common.atomic_json(capture / f"lifecycle-action-{args.label}.json", record)
        print(json.dumps({"label": args.label, "status": result["status"]}))
        return 0 if result["status"] == 0 else 1
    if args.command == "text":
        text_result = run_capture(capture, args.label, "text", [*prefix, "send-text", pane, args.text])
        enter_result = run_capture(capture, args.label, "enter", [*prefix, "send-keys", pane, "enter"])
        status = 0 if text_result["status"] == 0 and enter_result["status"] == 0 else 1
        record = {
            "kind": "text", "label": args.label, "role": args.role, "pane": pane,
            "text": args.text, "text_action": text_result, "enter_action": enter_result,
            "status": status, "time": text_result["time"], "time_ns": text_result["time_ns"],
            "ended_time": enter_result["ended_time"], "ended_time_ns": enter_result["ended_time_ns"],
        }
        common.atomic_json(capture / f"lifecycle-action-{args.label}.json", record)
        print(json.dumps({"label": args.label, "status": status}))
        return 0 if status == 0 else 1
    argv = [*prefix, "resize", "--pane", pane, "--direction", args.direction, "--amount", str(args.amount)]
    result = run_capture(capture, args.label, "resize", argv)
    record = {
        "kind": "resize", "label": args.label, "role": args.role, "pane": pane,
        "direction": args.direction, "amount": args.amount, **result,
        "time": result["time"], "ended_time": result["ended_time"],
    }
    common.atomic_json(capture / f"lifecycle-action-{args.label}.json", record)
    print(json.dumps({"label": args.label, "status": result["status"]}))
    return 0 if result["status"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
