"""Dormant test-only pre-admission gate for ORIGIN-START-WITHDRAW.

Loaded only into the owned Herdr server's Python environment through PYTHONPATH.
It activates only for the hp `_supervise` entrypoint when the explicit gate
marker directory environment variable is present, and wraps fcntl.flock only
for that run's admission.lock. It never changes the product guard or spawn path.
"""
import fcntl
import json
import os
import sys
import tempfile
import time
from pathlib import Path

_ORIGINAL_FLOCK = fcntl.flock
_GATE_DIR = os.environ.get("ORIGIN_WITHDRAW_GATE_DIR") or os.environ.get("HP_WITHDRAW_GATE_DIR")


def _identity():
    try:
        raw = Path(f"/proc/{os.getpid()}/stat").read_text(encoding="utf-8")
        fields = raw[raw.rfind(") ") + 2 :].split()
        return {"pid": os.getpid(), "start": fields[19]}
    except (OSError, IndexError):
        return {"pid": os.getpid(), "start": None}


def _atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".withdraw-gate-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _supervisor_run_path():
    if _GATE_DIR and "_supervise" in sys.argv[1:]:
        try:
            index = sys.argv.index("_supervise")
            if index + 1 < len(sys.argv):
                return str(Path(sys.argv[index + 1]).resolve())
        except ValueError:
            pass
    return None


def _gated_flock(fd, operation):
    run_path = _supervisor_run_path()
    if run_path and _GATE_DIR:
        try:
            resolved = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            resolved = None
        if resolved:
            wanted = str(Path(run_path) / "admission.lock")
            if str(Path(resolved)) == wanted:
                gate = Path(_GATE_DIR)
                gate.mkdir(parents=True, exist_ok=True)
                identity = _identity()
                blocked = {
                    "phase": "blocked",
                    "time": time.time(),
                    "time_ns": time.time_ns(),
                    "pid": identity["pid"],
                    "start": identity["start"],
                    "run_path": run_path,
                    "fd_path": str(Path(resolved).resolve()),
                    "fd": int(fd),
                    "argv": sys.argv,
                    "gate_dir": str(gate),
                }
                _atomic_json(gate / "blocked.json", blocked)
                release = gate / "release-supervisor"
                deadline = time.monotonic() + 20.0
                while not release.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                released = {
                    **identity,
                    "phase": "released" if release.exists() else "timeout",
                    "time": time.time(),
                    "time_ns": time.time_ns(),
                    "run_path": run_path,
                    "fd_path": blocked["fd_path"],
                    "release_marker": str(release),
                }
                _atomic_json(gate / "released.json", released)
                result = _ORIGINAL_FLOCK(fd, operation)
                acquired = {
                    **identity,
                    "phase": "acquired",
                    "time": time.time(),
                    "time_ns": time.time_ns(),
                    "run_path": run_path,
                    "fd_path": blocked["fd_path"],
                }
                _atomic_json(gate / "acquired.json", acquired)
                return result
    return _ORIGINAL_FLOCK(fd, operation)


if _GATE_DIR and "_supervise" in sys.argv[1:]:
    fcntl.flock = _gated_flock
