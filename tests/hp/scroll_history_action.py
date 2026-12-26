#!/usr/bin/env python3
"""Record one direct public Herdr pane key action; no private protocol."""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--herdr-bin", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--pane", required=True)
    parser.add_argument("--capture-dir", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--key", action="append", required=True)
    args = parser.parse_args()
    capture = Path(args.capture_dir).resolve()
    capture.mkdir(parents=True, exist_ok=True)
    argv = [args.herdr_bin, "--session", args.session, "pane", "send-keys", args.pane, *args.key]
    started = time.time()
    try:
        completed = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15.0)
        status = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as error:
        status = "timeout"
        stdout, stderr = error.stdout or b"", error.stderr or b""
    ended = time.time()
    stem = capture / f"scroll-history-action-{args.label}"
    stem.with_suffix(".stdout").write_bytes(stdout)
    stem.with_suffix(".stderr").write_bytes(stderr)
    stem.with_suffix(".status").write_text(str(status) + "\n", encoding="utf-8")
    record = {
        "label": args.label,
        "argv": argv,
        "keys": args.key,
        "session": args.session,
        "pane": args.pane,
        "status": status,
        "time": started,
        "ended_time": ended,
        "stdout": stdout.decode("utf-8", "replace"),
        "stderr": stderr.decode("utf-8", "replace"),
    }
    (capture / f"scroll-history-action-{args.label}.json").write_text(
        json.dumps(record, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"label": args.label, "status": status, "keys": args.key}))
    return 0 if status == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
