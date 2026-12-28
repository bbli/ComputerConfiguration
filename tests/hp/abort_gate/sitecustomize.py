"""Dormant test-only gate for ORIGIN-START-ABORT readiness publication.

Loaded only into the owned Herdr session's Python environment through
PYTHONPATH. It activates only for the exact hp ``_supervise <run_path>``
process and only for the atomic replacement of ``<run_path>/ready.json``.
It records the real blocked/released/published boundary and yields while
blocked, then performs the original os.replace exactly once.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

_ORIGINAL_REPLACE = os.replace
_GATE_DIR = os.environ.get("ORIGIN_ABORT_GATE_DIR")


def _run_path() -> str | None:
    if _GATE_DIR and "_supervise" in sys.argv[1:]:
        try:
            index = sys.argv.index("_supervise")
            if index + 1 < len(sys.argv):
                return str(Path(sys.argv[index + 1]).resolve())
        except (ValueError, OSError):
            return None
    return None


_RUN_PATH = _run_path()
_TARGET = str(Path(_RUN_PATH, "ready.json").resolve()) if _RUN_PATH else None


def _identity() -> dict:
    try:
        raw = Path(f"/proc/{os.getpid()}/stat").read_text(encoding="utf-8")
        fields = raw[raw.rfind(") ") + 2 :].split()
        return {"pid": os.getpid(), "start": fields[19]}
    except (OSError, IndexError):
        return {"pid": os.getpid(), "start": None}


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".abort-gate-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        _ORIGINAL_REPLACE(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _gated_replace(source, destination):
    if not (_GATE_DIR and _RUN_PATH and _TARGET):
        return _ORIGINAL_REPLACE(source, destination)
    try:
        destination_abs = os.path.abspath(os.fspath(destination))
    except (TypeError, ValueError):
        return _ORIGINAL_REPLACE(source, destination)
    source_abs = os.path.abspath(os.fspath(source))
    source_name = os.path.basename(source_abs)
    if destination_abs != _TARGET or not source_name.startswith(".publish-"):
        return _ORIGINAL_REPLACE(source, destination)

    gate = Path(_GATE_DIR)
    gate.mkdir(parents=True, exist_ok=True)
    identity = _identity()
    blocked = {
        "phase": "blocked",
        **identity,
        "time": time.time(),
        "time_ns": time.time_ns(),
        "run_path": _RUN_PATH,
        "destination": destination_abs,
        "source": source_abs,
        "admission_present": Path(_RUN_PATH, "admission.json").exists(),
        "ready_present": Path(_RUN_PATH, "ready.json").exists(),
        "retirement_present": Path(_RUN_PATH, "retirement.json").exists(),
        "stop_present": Path(_RUN_PATH, "stop.json").exists(),
        "argv": sys.argv,
        "gate_dir": str(gate),
    }
    _atomic_json(gate / "ready-blocked.json", blocked)
    release = gate / "release-ready"
    # Allow the execution worker's native-close round trip after baseline;
    # the successful close removes the origin and its launch waiter before its
    # 15s readiness timeout. A missing test release still stays bounded.
    deadline = time.monotonic() + 25.0
    while not release.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    released = {
        "phase": "released",
        **identity,
        "time": time.time(),
        "time_ns": time.time_ns(),
        "run_path": _RUN_PATH,
        "destination": destination_abs,
        "release_marker": str(release),
        "release_marker_present": release.exists(),
    }
    _atomic_json(gate / "ready-released.json", released)
    try:
        result = _ORIGINAL_REPLACE(source, destination)
    except Exception as error:
        _atomic_json(gate / "ready-published.json", {
            "phase": "publish-failed",
            **identity,
            "time": time.time(),
            "time_ns": time.time_ns(),
            "run_path": _RUN_PATH,
            "destination": destination_abs,
            "error": f"{type(error).__name__}: {error}",
        })
        raise
    _atomic_json(gate / "ready-published.json", {
        "phase": "published",
        **identity,
        "time": time.time(),
        "time_ns": time.time_ns(),
        "run_path": _RUN_PATH,
        "destination": destination_abs,
        "ready_present": Path(_RUN_PATH, "ready.json").exists(),
    })
    return result


if _GATE_DIR and "_supervise" in sys.argv[1:] and _RUN_PATH and _TARGET:
    os.replace = _gated_replace
