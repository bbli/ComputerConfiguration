"""Fresh read-only state and kernel observations for helper-restart validation.

This module only reads retained run files, /proc metadata and flock ownership;
it does not inspect or change product behavior or fabricate expected conclusions.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def process_info(pid: int) -> dict[str, Any] | None:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        left, right = raw.rfind("("), raw.rfind(")")
        fields = raw[right + 2:].split()
        if len(fields) < 20:
            return None
        return {
            "pid": pid,
            "state": fields[0],
            "ppid": int(fields[1]),
            "pgrp": int(fields[2]),
            "session": int(fields[3]),
            "start": fields[19],
            "live": fields[0] != "Z",
        }
    except (OSError, ValueError, IndexError):
        return None


def observation(identity_value: dict[str, Any] | None) -> dict[str, Any]:
    if not identity_value or not identity_value.get("pid"):
        return {"identity": identity_value, "present": False, "live": False}
    pid = int(identity_value["pid"])
    proc_dir = Path(f"/proc/{pid}")
    info = process_info(pid)
    return {
        "identity": identity_value,
        "proc_dir_exists": proc_dir.exists(),
        "stat_exists": proc_dir.joinpath("stat").exists(),
        "process": info,
        "live": bool(info and info["live"] and info["start"] == str(identity_value.get("start"))),
        "cmdline": [part.decode("utf-8", "replace")
                    for part in (proc_dir / "cmdline").read_bytes().split(b"\0")
                    if part] if proc_dir.joinpath("cmdline").is_file() else None,
    }


def lock_owners(lock_path: Path) -> dict[str, Any]:
    if not lock_path.exists():
        return {"exists": False, "held": [], "waiting": []}
    info = os.stat(lock_path)
    key = (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino)
    held, waiting = [], []
    for line in Path("/proc/locks").read_text().splitlines():
        fields = line.split()
        blocked = len(fields) > 1 and fields[1] == "->"
        if blocked:
            fields.pop(1)
        if len(fields) < 8 or fields[1] != "FLOCK":
            continue
        dev = fields[5].split(":")
        if len(dev) != 3:
            continue
        if (int(dev[0], 16), int(dev[1], 16), int(dev[2])) == key:
            (waiting if blocked else held).append({"pid": int(fields[4]), "line": line.strip()})
    return {"exists": True, "inode": info.st_ino,
            "device": [os.major(info.st_dev), os.minor(info.st_dev)],
            "held": held, "waiting": waiting}


def fd_contains(pid: int, target: Path) -> bool:
    if not target.exists():
        return False
    info = os.stat(target)
    try:
        for entry in Path(f"/proc/{pid}/fd").iterdir():
            try:
                stat = entry.stat()
            except OSError:
                continue
            if (stat.st_dev, stat.st_ino) == (info.st_dev, info.st_ino):
                return True
    except OSError:
        return False
    return False


def fresh_state_capture(store_path: Path, run_id: str,
                        roles: dict[str, dict[str, Any] | None]) -> dict[str, Any]:
    run_dir = store_path / "runs" / run_id
    files = {}
    if run_dir.exists():
        for path in sorted(run_dir.iterdir()):
            if path.is_file():
                files[path.name] = {
                    "sha256": sha256(path),
                    "size": path.stat().st_size,
                    "mode": oct(path.stat().st_mode & 0o777),
                }
    lock_path = store_path / "helper.lock"
    role_records = {}
    for role, identity_value in roles.items():
        record = observation(identity_value)
        if identity_value and identity_value.get("pid"):
            record["lifetime_lock_fd"] = fd_contains(int(identity_value["pid"]), lock_path)
        role_records[role] = record
    return {
        "store": str(store_path),
        "run_id": run_id,
        "captured_at_ns": time.time_ns(),
        "controller": read_json(run_dir / "controller.json"),
        "ready": read_json(run_dir / "ready.json"),
        "run": read_json(run_dir / "run.json"),
        "run_files": sorted(files),
        "file_hashes": files,
        "processes": role_records,
        "helper_lock": lock_owners(lock_path),
    }
