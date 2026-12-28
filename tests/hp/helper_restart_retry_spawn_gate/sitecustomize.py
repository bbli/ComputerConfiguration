"""Test-only pre-spawn gate for the explicit retry scenario.

When its opt-in environment is present in the foreground ``hp helper restart``
process, pause immediately at the existing ``hp_lib.helper.spawn_helper``
boundary before the replacement process is created.  The gate records its
actual process identity and waits for an explicit release file.  It never
fabricates a process, response, result or transition; after release it calls
the original implementation unchanged.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

GATE_DIR = os.environ.get("HP_HELPER_RESTART_RETRY_SPAWN_GATE_DIR")
LIBRARY = os.environ.get("HP_HELPER_RESTART_RETRY_SPAWN_GATE_LIBRARY")


def _atomic(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".retry-gate-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _identity(pid: int) -> dict:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        fields = raw[raw.rfind(") ") + 2:].split()
        return {"pid": pid, "start": fields[19], "state": fields[0]}
    except (OSError, IndexError, ValueError):
        return {"pid": pid, "start": None, "state": None}


def _install() -> None:
    if not GATE_DIR or not LIBRARY:
        return
    gate_dir = Path(GATE_DIR)
    if not gate_dir.is_absolute():
        return
    gate_dir.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, LIBRARY)
    import hp_lib.helper as helper

    original = helper.spawn_helper

    def gated_spawn_helper(store, context, attempt=None):
        entered = {
            "time_ns": time.time_ns(),
            "process": _identity(os.getpid()),
            "argv": list(sys.argv),
            "socket": getattr(store, "socket", None),
            "state_path": str(getattr(store, "path", "")),
            "attempt_id": (attempt.data.get("attempt_id") if attempt else None),
            "gate_dir": str(gate_dir),
        }
        _atomic(gate_dir / "entered.json", entered)
        release = gate_dir / "release.json"
        deadline = time.monotonic() + 30.0
        while not release.exists():
            if time.monotonic() >= deadline:
                raise RuntimeError("retry spawn gate release not observed within bound")
            time.sleep(0.01)
        _atomic(gate_dir / "released.json", {
            "time_ns": time.time_ns(),
            "process": _identity(os.getpid()),
            "release": json.loads(release.read_text(encoding="utf-8")),
        })
        return original(store, context, attempt)

    helper.spawn_helper = gated_spawn_helper


_install()
