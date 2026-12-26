#!/usr/bin/env python3
"""Passive history snapshot/provenance support layered over retained baseline capture."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scroll_input_snapshot as base


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".tmp-{__import__('os').getpid()}")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    temporary.replace(path)


def provenance(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    capture = Path(args.capture_dir).resolve()
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, timeout=10).strip()
    status = subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"], text=True, timeout=10)
    files = [
        ".local/bin/hp",
        ".local/share/hp/hp_lib/cli.py",
        ".local/share/hp/hp_lib/client.py",
        ".local/share/hp/hp_lib/output.py",
        ".local/share/hp/hp_lib/supervisor.py",
        ".local/share/hp/hp_lib/terminal.py",
        ".local/share/hp/hp_lib/state.py",
        ".local/share/hp/hp_lib/herdr.py",
        ".config/herdr/config.toml",
        "docs/hp.md",
        "tests/hp/scroll_input_snapshot.py",
        "tests/hp/scroll_history_fixture.py",
        "tests/hp/scroll_history_return_input.py",
        "tests/hp/scroll_history_observer.vim",
        "tests/hp/scroll_history_action.py",
        "tests/hp/scroll_history_wheel_action.py",
        "tests/hp/scroll_history_target.py",
        "tests/hp/scroll_history_wait.py",
        "tests/hp/scroll_history_snapshot.py",
        "tests/hp/test_scroll_history.py",
    ]
    hashes = {}
    missing = []
    empty = []
    for relative in files:
        path = repo / relative
        if not path.is_file():
            missing.append(relative)
            continue
        if path.stat().st_size == 0:
            empty.append(relative)
        hashes[relative] = sha256(path)
    cache = sorted(str(path.relative_to(repo)) for path in repo.rglob("__pycache__") if path.is_dir())
    value = {
        "repo": str(repo),
        "git_head": head,
        "git_status_porcelain": status.splitlines(),
        "files_sha256": hashes,
        "missing": missing,
        "empty": empty,
        "pycache_at_provenance": cache,
        "time": time.time(),
    }
    write_json(capture / "scroll-history-provenance.json", value)
    print(json.dumps({"repo": str(repo), "head": head, "missing": missing, "empty": empty}, indent=2))
    return 0 if not missing and not empty else 1


def records_from(path: Path):
    records = []
    malformed = 0
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except ValueError:
                malformed += 1
                continue
            if isinstance(value, dict):
                records.append(value)
    return records, malformed


def snapshot(args: argparse.Namespace) -> int:
    capture = Path(args.capture_dir).resolve()
    base_args = argparse.Namespace(
        label=args.label,
        capture_dir=args.capture_dir,
        repo=args.repo,
        store=args.store,
        herdr_bin=args.herdr_bin,
        tmux_bin=args.tmux_bin,
        session=args.session,
        tmux_socket=args.tmux_socket,
        tui_pane=args.tui_pane,
        origin=args.origin,
    )
    base.save_snapshot(base_args)
    observation_path = capture / f"scroll-input-{args.label}-observation.json"
    observation = json.loads(observation_path.read_text(encoding="utf-8"))
    observer_path = capture / "scroll-input-nvim-events.jsonl"
    copy_path = capture / f"scroll-history-{args.label}-observer.jsonl"
    if observer_path.is_file():
        shutil.copyfile(observer_path, copy_path)
    records, malformed = records_from(observer_path)
    latest = records[-1] if records else None
    key_path = capture / "scroll-history-nvim-keys.jsonl"
    key_copy = capture / f"scroll-history-{args.label}-keys.jsonl"
    if key_path.is_file():
        shutil.copyfile(key_path, key_copy)
    key_events, key_malformed = records_from(key_path)
    emitted = None
    emitted_path = capture / "scroll-input-emitted.json"
    if emitted_path.is_file():
        try:
            emitted = json.loads(emitted_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            emitted = None
    response = None
    response_path = capture / "scroll-history-return-response.json"
    if response_path.is_file():
        try:
            response = json.loads(response_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            response = None
    observation["events"] = records
    observation["latest_event"] = latest
    observation["history"] = {
        "emitted": emitted,
        "return_response": response,
        "return_response_path": str(response_path),
        "emitted_path": str(emitted_path),
        "observer_source_path": str(observer_path),
        "observer_copy_path": str(copy_path),
        "observer_record_count": len(records),
        "observer_malformed": malformed,
        "observer_latest": latest,
        "key_source_path": str(key_path),
        "key_copy_path": str(key_copy),
        "key_events": key_events,
        "key_record_count": len(key_events),
        "key_malformed": key_malformed,
    }
    output = capture / f"scroll-history-{args.label}-observation.json"
    write_json(output, observation)
    print(json.dumps({"label": args.label, "runs": len(observation.get("runs") or []), "observer_records": len(records)}, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    prov = sub.add_parser("provenance")
    prov.add_argument("--repo", required=True)
    prov.add_argument("--capture-dir", required=True)
    snap = sub.add_parser("snapshot")
    snap.add_argument("--label", required=True)
    snap.add_argument("--capture-dir", required=True)
    snap.add_argument("--repo", required=True)
    snap.add_argument("--store", required=True)
    snap.add_argument("--herdr-bin", required=True)
    snap.add_argument("--tmux-bin", required=True)
    snap.add_argument("--session", required=True)
    snap.add_argument("--tmux-socket", required=True)
    snap.add_argument("--tui-pane", required=True)
    snap.add_argument("--origin", required=True)
    args = parser.parse_args()
    if args.command == "provenance":
        return provenance(args)
    return snapshot(args)


if __name__ == "__main__":
    raise SystemExit(main())
