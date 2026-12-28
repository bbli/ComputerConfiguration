"""Dormant test-only fault gate for CLEAN-STOP-INCOMPLETE.

Loaded only into the owned Herdr session's Python environment through
PYTHONPATH. It activates only for the exact hp ``_supervise <run_path>``
process when the explicit fault-directory environment marker is present. It
records its activation and replaces ``signal.pidfd_send_signal`` with a
recording no-op for that supervisor only. It never writes or synthesizes
stop.json, stop-result.json, retirement-status.json, or any other product
state.
"""
from __future__ import annotations

import json
import os
import signal
import sys
import tempfile
import time
from pathlib import Path

_FAULT_DIR = os.environ.get("HP_STOP_INCOMPLETE_FAULT_DIR")
_ORIGINAL_PIDFD_SEND_SIGNAL = signal.pidfd_send_signal


def _supervisor_run_path() -> str | None:
    if not _FAULT_DIR:
        return None
    try:
        index = sys.argv.index("_supervise")
    except ValueError:
        return None
    # hp launches the supervisor as: <python> <hp-launcher> _supervise <run_path>
    if index != 1 or index + 1 >= len(sys.argv):
        return None
    try:
        return str(Path(sys.argv[index + 1]).resolve())
    except OSError:
        return None


_RUN_PATH = _supervisor_run_path()


def _identity() -> dict:
    try:
        raw = Path(f"/proc/{os.getpid()}/stat").read_text(encoding="utf-8")
        fields = raw[raw.rfind(") ") + 2 :].split()
        return {"pid": os.getpid(), "start": fields[19], "state": fields[0]}
    except (OSError, IndexError):
        return {"pid": os.getpid(), "start": None, "state": None}


_START = _identity()


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".stop-incomplete-fault-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _attempt_file() -> Path:
    return Path(_FAULT_DIR) / "signal-attempts.json"


def _record_signal(pidfd, signum, *args, **kwargs):
    """Record the attempted process-group signal without delivering it."""
    now_ns = time.time_ns()
    path = _attempt_file()
    document = _read_json(path, {})
    if not isinstance(document, dict):
        document = {}
    attempts = list(document.get("attempts") or [])
    attempts.append({
        "phase": "attempt",
        "pid": _START.get("pid"),
        "start": _START.get("start"),
        "run_path": _RUN_PATH,
        "pidfd": int(pidfd) if isinstance(pidfd, int) else pidfd,
        "signal": int(signum) if isinstance(signum, int) else signum,
        "delivered": False,
        "time": time.time(),
        "time_ns": now_ns,
        "completion_emitted": False,
    })
    _atomic_json(path, {
        "run_path": _RUN_PATH,
        "pid": _START.get("pid"),
        "start": _START.get("start"),
        "attempts": attempts,
        "updated_ns": now_ns,
    })
    return None


if _FAULT_DIR and _RUN_PATH:
    fault = Path(_FAULT_DIR)
    fault.mkdir(parents=True, exist_ok=True)
    _atomic_json(fault / "activation.json", {
        "phase": "active",
        "pid": _START.get("pid"),
        "start": _START.get("start"),
        "run_path": _RUN_PATH,
        "fault_dir": str(fault),
        "argv": list(sys.argv),
        "signal_pidfd_send_signal_replaced": True,
        "time": time.time(),
        "time_ns": time.time_ns(),
    })
    signal.pidfd_send_signal = _record_signal
