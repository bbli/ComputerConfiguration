"""Test-only procfs observation ambiguity for HELPER-RESTART-UNSAFE.

Loaded only into the explicit helper-restart CLI process through PYTHONPATH.
Denies one exact live old-helper cmdline read with a real PermissionError and
records the attempted read. It never changes helper/Herdr/agent state.
"""
import json
import os
import tempfile
import time
from pathlib import Path

_activation = os.environ.get("HP_HELPER_RESTART_UNSAFE_GATE")
_target_pid_text = os.environ.get("HP_HELPER_RESTART_UNSAFE_PID")
_target_start = os.environ.get("HP_HELPER_RESTART_UNSAFE_START")

if _activation and _target_pid_text and _target_start:
    _target_pid = int(_target_pid_text)
    _target_path = f"/proc/{_target_pid}/cmdline"

    def _current_start(pid):
        try:
            fd = os.open(f"/proc/{pid}/stat", os.O_RDONLY)
            with os.fdopen(fd, "r") as stream:
                raw = stream.read()
            fields = raw[raw.rfind(")") + 2:].split()
            return fields[19] if len(fields) >= 20 else None
        except (OSError, ValueError, IndexError):
            return None

    def _record(method, path, error):
        record = {
            "time_ns": time.time_ns(),
            "process": {"pid": os.getpid(), "start": _current_start(os.getpid())},
            "target_path": str(path),
            "target_pid": _target_pid,
            "target_start": _target_start,
            "method": method,
            "exception": type(error).__name__,
            "message": str(error),
        }
        parent = os.path.dirname(_activation) or "."
        fd, temporary = tempfile.mkstemp(prefix=".unsafe-gate-", dir=parent)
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

    _original_read_bytes = Path.read_bytes
    _original_read_text = Path.read_text

    def _is_target(path):
        try:
            return str(path) == _target_path and _current_start(_target_pid) == _target_start
        except Exception:
            return False

    def _read_bytes(self):
        if _is_target(self):
            error = PermissionError(f"HP-UNSAFE-GATE: denied exact cmdline read {self}")
            _record("read_bytes", self, error)
            raise error
        return _original_read_bytes(self)

    def _read_text(self, *args, **kwargs):
        if _is_target(self):
            error = PermissionError(f"HP-UNSAFE-GATE: denied exact cmdline read {self}")
            _record("read_text", self, error)
            raise error
        return _original_read_text(self, *args, **kwargs)

    Path.read_bytes = _read_bytes
    Path.read_text = _read_text
