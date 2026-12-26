#!/usr/bin/env python3
"""Public Herdr pane send-text plus explicit Enter action recorder for LIFE-LINK-ERROR."""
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
    stem = capture / f"lifecycle-link-action-{label}-{tag}"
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
    parser.add_argument("--label", required=True)
    parser.add_argument("--text", required=True)
    args = parser.parse_args()
    bindings = common.load_json(args.bindings)
    if not isinstance(bindings, dict):
        raise SystemExit("bindings unavailable")
    capture = Path(bindings["capture_dir"]).resolve()
    herdr = bindings["herdr_bin"]
    session = bindings["session"]
    pane = bindings["roles"]["origin"]["pane_id"]
    prefix = [herdr, "--session", session, "pane"]
    text_result = run_capture(capture, args.label, "text", [*prefix, "send-text", pane, args.text])
    enter_result = run_capture(capture, args.label, "enter", [*prefix, "send-keys", pane, "enter"])
    status = 0 if text_result["status"] == 0 and enter_result["status"] == 0 else 1
    record = {
        "kind": "text",
        "label": args.label,
        "role": "origin",
        "pane": pane,
        "text": args.text,
        "text_action": text_result,
        "enter_action": enter_result,
        "status": status,
        "time": text_result["time"],
        "time_ns": text_result["time_ns"],
        "ended_time": enter_result["ended_time"],
        "ended_time_ns": enter_result["ended_time_ns"],
    }
    common.atomic_json(capture / f"lifecycle-link-action-{args.label}.json", record)
    with open(capture / "procedure.log", "a", encoding="utf-8") as stream:
        stream.write(
            f"HP_HERDR_TUI_RUNNER: {time.time():.6f} action {args.label} text_argv={text_result['argv']!r} "
            f"text_status={text_result['status']} enter_argv={enter_result['argv']!r} "
            f"enter_status={enter_result['status']} status={status}\n"
        )
    print(json.dumps({"label": args.label, "status": status, "pane": pane}))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
