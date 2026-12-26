#!/usr/bin/env python3
"""Bounded passive wait over the clean-Neovim observer and fixture ledger."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def latest_record(path: Path):
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - 2 * 1024 * 1024))
            tail = stream.read()
    except OSError:
        return None
    for raw in reversed(tail.splitlines()):
        if not raw.strip():
            continue
        try:
            value = json.loads(raw)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def evaluate(expect: str, record, emitted, before_topline: int | None, response=None):
    if not isinstance(record, dict) or not isinstance(emitted, dict):
        return False, "missing observer or emission ledger"
    if record.get("terminal") is not True:
        return False, "active buffer is not a terminal"
    if not isinstance(record.get("buffer_lines"), list) or not isinstance(record.get("visible_lines"), list):
        return False, "observer buffer lines unavailable"
    early = str(emitted.get("early_prefix") or "")
    late = str(emitted.get("late_final_line") or "")
    if not early or not late:
        return False, "incomplete emission ledger"
    visible = record["visible_lines"]
    all_lines = record["buffer_lines"]
    early_visible = [line for line in visible if isinstance(line, str) and line.startswith(early)]
    late_visible = late in visible
    early_in_buffer = any(isinstance(line, str) and line.startswith(early) for line in all_lines)
    if expect == "base":
        if record.get("mode") != "t":
            return False, "not in Terminal-mode"
        if not late_visible:
            return False, "late final marker not visible"
        if early_visible:
            return False, "early marker unexpectedly visible at baseline"
        if not early_in_buffer or late not in all_lines:
            return False, "early/late original lines missing from local buffer"
        if len(all_lines) <= int(record.get("height") or 0):
            return False, "buffer does not exceed viewport height"
        if int(record.get("topline") or 0) <= 1:
            return False, "buffer not scrolled to tail"
        return True, "tail baseline with offscreen original history"
    if expect == "normal":
        if record.get("mode") not in ("n", "nt"):
            return False, "not in Normal or Terminal-Normal mode"
        return True, "Normal mode established"
    if expect == "tail":
        if record.get("mode") not in ("n", "nt"):
            return False, "not in Normal or Terminal-Normal mode"
        if not late_visible or early_visible:
            return False, "tail/reset baseline not established"
        if int(record.get("topline") or 0) <= 1:
            return False, "tail topline not established"
        return True, "Normal-mode tail reset established"
    if expect == "scroll-up":
        if record.get("mode") not in ("n", "nt"):
            return False, "not in Normal or Terminal-Normal mode"
        if before_topline is None or int(record.get("topline") or 0) >= before_topline:
            return False, "topline did not move backward"
        if not early_visible:
            return False, "no earlier original marker visible"
        return True, "native viewport moved up to earlier original history"
    if expect == "wheel-up":
        if record.get("mode") not in ("n", "nt", "t"):
            return False, "unexpected natural mode after wheel"
        if before_topline is None or int(record.get("topline") or 0) >= before_topline:
            return False, "topline did not move backward after wheel up"
        if not early_visible:
            return False, "no earlier original marker visible after wheel up"
        return True, "wheel viewport moved up to earlier original history"
    if expect == "wheel-down":
        if record.get("mode") not in ("n", "nt", "t"):
            return False, "unexpected natural mode after wheel"
        if before_topline is None or int(record.get("topline") or 0) <= before_topline:
            return False, "topline did not move forward after wheel down"
        if not late_visible or early_visible:
            return False, "wheel down did not reach late tail with early markers offscreen"
        return True, "wheel viewport moved down to later original history"
    if expect == "response":
        if not isinstance(response, dict) or response.get("emitted") is not True:
            return False, "fixture response not emitted"
        marker = str(response.get("response_text") or "")
        if not marker or marker == str(response.get("typed_payload") or ""):
            return False, "distinct fixture response marker unavailable"
        if record.get("mode") != "t":
            return False, "not in Terminal-mode while awaiting response"
        if marker not in all_lines or marker not in visible:
            return False, "distinct fixture response marker not visible at local tail"
        return True, "fixture response emitted after receipt and visible in same terminal"
    return False, "unknown expectation"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--observer", type=Path, required=True)
    parser.add_argument("--emitted", type=Path, required=True)
    parser.add_argument("--expect", choices=("base", "normal", "tail", "scroll-up", "wheel-up", "wheel-down", "response"), required=True)
    parser.add_argument("--response-ledger", type=Path)
    parser.add_argument("--before-topline", type=int)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    started_mono = time.monotonic()
    deadline = started_mono + args.timeout
    started = time.time()
    matched = False
    reason = "not evaluated"
    record = None
    emitted = None
    response = None
    while True:
        emitted = read_json(args.emitted)
        response = read_json(args.response_ledger) if args.response_ledger else None
        record = latest_record(args.observer)
        matched, reason = evaluate(args.expect, record, emitted, args.before_topline, response)
        if matched or time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    ended = time.time()
    value = {
        "expect": args.expect,
        "matched": bool(matched),
        "timeout": bool(not matched and time.monotonic() >= deadline),
        "reason": reason,
        "started_at": started,
        "ended_at": ended,
        "elapsed": time.monotonic() - started_mono,
        "observer": str(args.observer),
        "emitted": str(args.emitted),
        "before_topline": args.before_topline,
        "record": record,
        "ledger": emitted,
        "response_ledger": response,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"expect": args.expect, "matched": bool(matched), "reason": reason}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
