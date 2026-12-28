"""Test-only ordinary-acquisition hold for HELPER-RESTART-ACQUIRE-BUSY.

Loaded only into the exact ordinary hp launch process through PYTHONPATH.
Wraps the real hp_lib.helper.spawn_helper call: invokes the original Popen first,
records the real J process identity and gate entry, then waits for an external
release marker before returning the unchanged child. This keeps the ordinary
helper-acquisition lock/metadata held while J starts, without synthesizing any
process, response or outcome.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

_gate_dir = os.environ.get("HP_HELPER_RESTART_ACQUIRE_GATE_DIR")
_pidfile = os.environ.get("HP_HELPER_RESTART_ACQUIRE_GATE_PIDFILE")
_launcher = os.environ.get("HP_HELPER_RESTART_ACQUIRE_GATE_LAUNCHER")
_socket = os.environ.get("HP_HELPER_RESTART_ACQUIRE_GATE_SOCKET")
_state_parent = os.environ.get("HP_HELPER_RESTART_ACQUIRE_GATE_STATE_PARENT")
_fixture = os.environ.get("HP_HELPER_RESTART_ACQUIRE_GATE_FIXTURE")


def _current_start(pid: int):
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        fields = raw[raw.rfind(") ") + 2:].split()
        return fields[19] if len(fields) >= 20 else None
    except (OSError, ValueError, IndexError):
        return None


def _identity(pid: int | None = None):
    pid = os.getpid() if pid is None else pid
    return {"pid": pid, "start": _current_start(pid)}


def _atomic(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".acquire-gate-", dir=path.parent)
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


def _target_pid():
    try:
        return int(Path(_pidfile).read_text(encoding="utf-8").strip())
    except (OSError, ValueError, AttributeError):
        return None


def _exact_process() -> bool:
    if not all((_gate_dir, _pidfile, _launcher, _socket, _state_parent, _fixture)):
        return False
    if _target_pid() != os.getpid():
        return False
    argv = list(sys.argv)
    if len(argv) < 3 or argv[1] != "run":
        return False
    if _fixture not in argv:
        return False
    try:
        return Path(argv[0]).resolve() == Path(_launcher).resolve()
    except OSError:
        return False


if _exact_process():
    try:
        import hp_lib.helper as _helper
    except Exception:
        _helper = None
    if _helper is not None:
        _original_spawn_helper = _helper.spawn_helper
        _gate = Path(_gate_dir)
        _append_control_keys = sorted(
            key for key in os.environ
            if key.startswith("HP_HELPER_RESTART_ACQUIRE_GATE_")
        )

        def _gated_spawn_helper(store, context, attempt=None):
            exact_target = (
                attempt is None
                and getattr(store, "socket", None) == _socket
                and str(store.path.parent) == _state_parent
            )
            if not exact_target:
                return _original_spawn_helper(store, context, attempt)
            child = _original_spawn_helper(store, context, attempt)
            child_identity = _identity(child.pid)
            entry = {
                "time_ns": time.time_ns(),
                "time": time.time(),
                "process": _identity(),
                "argv": list(sys.argv),
                "socket": store.socket,
                "state_path": str(store.path),
                "state_parent": str(store.path.parent),
                "store_identity": getattr(store, "identity", None),
                "child_process": child_identity,
                "child_pid": child.pid,
                "attempt_id": None,
                "gate_dir": str(_gate),
                "release_path": str(_gate / "release.json"),
                "gate_env_keys": _append_control_keys,
            }
            _atomic(_gate / "entered.json", entry)
            deadline = time.monotonic() + 30.0
            while not (_gate / "release.json").exists():
                if time.monotonic() >= deadline:
                    raise RuntimeError("ordinary acquisition gate release not observed within bound")
                time.sleep(0.01)
            release = json.loads((_gate / "release.json").read_text(encoding="utf-8"))
            _atomic(_gate / "released.json", {
                "time_ns": time.time_ns(),
                "time": time.time(),
                "process": _identity(),
                "child_process": _identity(child.pid),
                "release": release,
                "argv": list(sys.argv),
            })
            return child

        _helper.spawn_helper = _gated_spawn_helper
