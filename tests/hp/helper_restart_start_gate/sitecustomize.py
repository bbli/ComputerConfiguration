"""Test-only exact replacement spawn failure for HELPER-RESTART-START-FAIL.

Loaded only into the explicit helper-restart CLI process through PYTHONPATH.
Intercepts only the candidate helper subprocess.Popen after verified old-helper
absence and raises a real PermissionError; it never modifies product source or
synthesizes a helper/replacement. Unrelated Popen calls pass through.
"""
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

_activation = os.environ.get("HP_HELPER_RESTART_START_GATE")
_target_socket = os.environ.get("HP_HELPER_RESTART_START_SOCKET")
_target_state_parent = os.environ.get("HP_HELPER_RESTART_START_STATE_PARENT")


def _current_start(pid):
    try:
        fd = os.open(f"/proc/{pid}/stat", os.O_RDONLY)
        with os.fdopen(fd, "r") as stream:
            raw = stream.read()
        fields = raw[raw.rfind(")") + 2:].split()
        return fields[19] if len(fields) >= 20 else None
    except (OSError, ValueError, IndexError):
        return None


def _record(args, error):
    argv = list(args) if isinstance(args, (list, tuple)) else [str(args)]
    record = {
        "time_ns": time.time_ns(),
        "process": {"pid": os.getpid(), "start": _current_start(os.getpid())},
        "argv": argv,
        "attempt_id": os.fsdecode(argv[5]) if len(argv) >= 6 else None,
        "target_socket": _target_socket,
        "target_state_parent": _target_state_parent,
        "exception": type(error).__name__,
        "message": str(error),
    }
    parent = os.path.dirname(_activation) or "."
    # Append-only attempt log closes the overwrite-only gap for repeated spawns.
    append_path = os.path.join(parent, "gate-activations.ndjson")
    line = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
    append_fd = os.open(append_path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    try:
        os.write(append_fd, line)
        os.fsync(append_fd)
    finally:
        os.close(append_fd)
    fd, temporary = tempfile.mkstemp(prefix=".start-gate-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, _activation)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


if _activation and _target_socket and _target_state_parent:
    _original_popen = subprocess.Popen

    def _is_target(args):
        if not isinstance(args, (list, tuple)) or len(args) < 6:
            return False
        values = [os.fsdecode(item) for item in args]
        return (values[2:3] == ["_helper"]
                and values[3] == _target_socket
                and values[4] == _target_state_parent
                and bool(values[5]))

    def _popen(*args, **kwargs):
        if args and _is_target(args[0]):
            error = PermissionError(f"HP-START-GATE: denied exact helper spawn after old absence: {args[0]!r}")
            _record(args[0], error)
            raise error
        return _original_popen(*args, **kwargs)

    subprocess.Popen = _popen
