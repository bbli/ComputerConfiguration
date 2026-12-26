"""Offline input fixture for the Markdown Herdr/Neovim runner contract.

This CLI never controls Herdr, tmux or Neovim. Invoke ``returned`` from the
embedded shell only after ``run`` returns, passing its immediately saved $?.
JSONL records are observations, not fixture-side acceptance verdicts.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transcript", type=Path, required=True)
    parser.add_argument("--token", required=True)
    commands = parser.add_subparsers(dest="operation", required=True)
    run = commands.add_parser("run")
    run.add_argument("--status", type=int, choices=range(256), default=0)
    run.add_argument("--delay", type=float, default=0)
    run.add_argument("values", nargs=argparse.REMAINDER)
    returned = commands.add_parser("returned")
    returned.add_argument("status", type=int, choices=range(256))
    args = parser.parse_args(argv)
    if not args.transcript.is_absolute() or not args.token:
        parser.error("transcript must be absolute and token nonempty")
    if args.operation == "run" and not 0 <= args.delay <= 60:
        parser.error("delay must be finite and within 0–60 seconds")
    return args


def append_event(args: argparse.Namespace, event: str, **observed: object) -> None:
    record = {
        "event": event,
        "token": args.token,
        "monotonic_ns": time.monotonic_ns(),
        "pid": os.getpid(),
        "ppid": os.getppid(),
        **observed,
    }
    payload = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(args.transcript, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        if os.write(fd, payload) != len(payload):
            raise OSError("short transcript write")
        os.fsync(fd)
    finally:
        os.close(fd)


def run_offline_cli(args: argparse.Namespace) -> int:
    values = args.values[1:] if args.values[:1] == ["--"] else args.values
    append_event(
        args,
        "start",
        argv=sys.argv,
        values=values,
        cwd=os.getcwd(),
        stdin_isatty=os.isatty(0),
        stdout_isatty=os.isatty(1),
    )
    time.sleep(args.delay)
    return args.status


def record_shell_return(args: argparse.Namespace) -> None:
    append_event(args, "returned", status=args.status)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.operation == "run":
        return run_offline_cli(args)
    record_shell_return(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
