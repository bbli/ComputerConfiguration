"""Test-only termination-delivery failure for HELPER-RESTART-STOP-INCOMPLETE.

Loaded only into the explicit helper-restart CLI process through PYTHONPATH.
It maps pidfds opened for the exact prepared old-helper PID+start and suppresses
only pidfd signals directed at that exact live old helper, recording every
attempt. It never changes helper/Herdr/agent state or writes product records.
"""
import json
import os
import signal
import tempfile
import time
from pathlib import Path

_activation = os.environ.get("HP_HELPER_RESTART_STOP_GATE")
_target_pid_text = os.environ.get("HP_HELPER_RESTART_STOP_PID")
_target_start = os.environ.get("HP_HELPER_RESTART_STOP_START")

if _activation and _target_pid_text and _target_start:
    _target_pid = int(_target_pid_text)
    _state = {"target": {"pid": _target_pid, "start": str(_target_start)},
              "opened": [], "attempts": [], "unexpected": []}
    _opened = {}

    def _current_start(pid):
        try:
            fd = os.open(f"/proc/{pid}/stat", os.O_RDONLY)
            with os.fdopen(fd, "r") as stream:
                raw = stream.read()
            fields = raw[raw.rfind(")") + 2:].split()
            return fields[19] if len(fields) >= 20 else None
        except (OSError, ValueError, IndexError):
            return None

    def _process_identity():
        return {"pid": os.getpid(), "start": _current_start(os.getpid())}

    def _write_state():
        text = json.dumps(_state, sort_keys=True, indent=2) + "\n"
        parent = os.path.dirname(_activation) or "."
        fd, temporary = tempfile.mkstemp(prefix=".stop-gate-", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, _activation)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    _original_pidfd_open = os.pidfd_open
    _original_pidfd_send_signal = signal.pidfd_send_signal

    def _pidfd_open(pid, flags=0):
        result = _original_pidfd_open(pid, flags)
        try:
            pid_value = int(pid)
        except (TypeError, ValueError):
            pid_value = None
        current_start = _current_start(pid_value) if pid_value is not None else None
        matched = (pid_value == _target_pid and current_start == str(_target_start))
        record = {
            "time_ns": time.time_ns(),
            "process": _process_identity(),
            "pid": pid_value,
            "start": current_start,
            "fd": result,
            "flags": flags,
            "target_match": matched,
        }
        _opened[result] = record
        _state["opened"].append(record)
        _write_state()
        return result

    def _pidfd_send_signal(pidfd, sig, *args, **kwargs):
        opened = _opened.get(pidfd)
        target_match = bool(
            opened and opened.get("target_match")
            and opened.get("pid") == _target_pid
            and opened.get("start") == str(_target_start)
            and _current_start(_target_pid) == str(_target_start)
        )
        record = {
            "time_ns": time.time_ns(),
            "process": _process_identity(),
            "fd": pidfd,
            "target": None if not opened else {
                "pid": opened.get("pid"), "start": opened.get("start"),
            },
            "signal": int(sig),
            "suppressed": target_match,
            "forwarded": not target_match,
        }
        if target_match:
            _state["attempts"].append(record)
            _write_state()
            return None
        _state["unexpected"].append(record)
        _write_state()
        return _original_pidfd_send_signal(pidfd, sig, *args, **kwargs)

    os.pidfd_open = _pidfd_open
    signal.pidfd_send_signal = _pidfd_send_signal
    _write_state()
