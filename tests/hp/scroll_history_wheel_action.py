#!/usr/bin/env python3
"""Inject one real outer-terminal SGR mouse-wheel report through private tmux -H."""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import time
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tmux-bin", required=True)
    parser.add_argument("--tmux-socket", required=True)
    parser.add_argument("--tui-pane", required=True)
    parser.add_argument("--capture-dir", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--direction", choices=("up", "down"), required=True)
    parser.add_argument("--target-json", type=Path, required=True)
    args = parser.parse_args()
    capture = Path(args.capture_dir).resolve()
    capture.mkdir(parents=True, exist_ok=True)
    target = json.loads(args.target_json.read_text(encoding="utf-8"))
    x = int(target["x"])
    y = int(target["y"])
    if x < 1 or y < 1:
        raise SystemExit("target coordinates must be positive 1-based screen cells")
    cb = 64 if args.direction == "up" else 65
    decoded = f"\x1b[<{cb};{x};{y}M".encode("ascii")
    hex_args = [f"{byte:02x}" for byte in decoded]
    argv = [
        args.tmux_bin,
        "-L",
        args.tmux_socket,
        "send-keys",
        "-t",
        args.tui_pane,
        "-H",
        *hex_args,
    ]
    started = time.time()
    try:
        completed = subprocess.run(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15.0,
        )
        status = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as error:
        status = "timeout"
        stdout, stderr = error.stdout or b"", error.stderr or b""
    ended = time.time()
    stem = capture / f"scroll-history-wheel-action-{args.label}"
    stem.with_suffix(".stdout").write_bytes(stdout)
    stem.with_suffix(".stderr").write_bytes(stderr)
    stem.with_suffix(".status").write_text(str(status) + "\n", encoding="utf-8")
    record = {
        "label": args.label,
        "direction": args.direction,
        "cb": cb,
        "x": x,
        "y": y,
        "target_json": str(args.target_json),
        "decoded_bytes_hex": decoded.hex(),
        "decoded_bytes_b64": base64.b64encode(decoded).decode("ascii"),
        "decoded_bytes_repr": repr(decoded),
        "hex_args": hex_args,
        "tmux_bin": args.tmux_bin,
        "tmux_socket": args.tmux_socket,
        "tui_pane": args.tui_pane,
        "argv": argv,
        "status": status,
        "time": started,
        "ended_time": ended,
        "stdout": stdout.decode("utf-8", "replace"),
        "stderr": stderr.decode("utf-8", "replace"),
    }
    (capture / f"scroll-history-wheel-action-{args.label}.json").write_text(
        json.dumps(record, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({
        "label": args.label,
        "direction": args.direction,
        "x": x,
        "y": y,
        "status": status,
        "decoded_bytes_hex": decoded.hex(),
    }))
    return 0 if status == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
