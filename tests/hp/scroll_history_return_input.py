#!/usr/bin/env python3
"""Send ordinary typed text plus explicit Enter through public Herdr pane input."""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path


def run(argv: list[str], timeout: float = 15.0) -> dict:
    started_ns = time.time_ns()
    started = time.time()
    try:
        completed = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        status = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as error:
        status = "timeout"
        stdout, stderr = error.stdout or b"", error.stderr or b""
    ended_ns = time.time_ns()
    return {
        "argv": argv,
        "status": status,
        "time": started,
        "time_ns": started_ns,
        "ended_time": time.time(),
        "ended_time_ns": ended_ns,
        "stdout": stdout.decode("utf-8", "replace"),
        "stderr": stderr.decode("utf-8", "replace"),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--herdr-bin", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--pane", required=True)
    parser.add_argument("--capture-dir", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--text", required=True)
    args = parser.parse_args()
    capture = Path(args.capture_dir).resolve()
    capture.mkdir(parents=True, exist_ok=True)
    prefix = [args.herdr_bin, "--session", args.session]
    text = run([*prefix, "pane", "send-text", args.pane, args.text])
    enter = run([*prefix, "pane", "send-keys", args.pane, "enter"])
    for name, result in (("text", text), ("enter", enter)):
        stem = capture / f"scroll-history-return-input-{args.label}-{name}"
        stem.with_suffix(".stdout").write_bytes(result["stdout"].encode("utf-8"))
        stem.with_suffix(".stderr").write_bytes(result["stderr"].encode("utf-8"))
        stem.with_suffix(".status").write_text(str(result["status"]) + "\n", encoding="utf-8")
    record = {
        "label": args.label,
        "session": args.session,
        "pane": args.pane,
        "text": args.text,
        "text_action": text,
        "enter_action": enter,
        "status": 0 if text["status"] == 0 and enter["status"] == 0 else 1,
    }
    (capture / f"scroll-history-return-input-{args.label}.json").write_text(
        json.dumps(record, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"label": args.label, "status": record["status"]}))
    return record["status"]


if __name__ == "__main__":
    raise SystemExit(main())
