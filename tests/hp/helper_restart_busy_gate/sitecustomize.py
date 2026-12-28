"""Test-only passive observation for the busy second restart process.

Loaded only into the explicit B `hp helper restart` process through PYTHONPATH.
It wraps process-control entry points used by the implementation and forwards
all arguments, return values, exceptions and timing unchanged, recording calls
for this exact process identity in a bounded attempt-scoped NDJSON file. It
never modifies product state, returns, signals or spawn behavior.
"""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

_log = os.environ.get("HP_HELPER_RESTART_BUSY_GATE_LOG")
_pidfile = os.environ.get("HP_HELPER_RESTART_BUSY_GATE_PIDFILE")
_launcher = os.environ.get("HP_HELPER_RESTART_BUSY_GATE_LAUNCHER")
_socket = os.environ.get("HP_HELPER_RESTART_BUSY_GATE_SOCKET")
_state_parent = os.environ.get("HP_HELPER_RESTART_BUSY_GATE_STATE_PARENT")


def _current_start(pid):
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        fields = raw[raw.rfind(")") + 2:].split()
        return fields[19] if len(fields) >= 20 else None
    except (OSError, ValueError, IndexError):
        return None


def _process_identity(pid=None):
    pid = os.getpid() if pid is None else pid
    return {"pid": pid, "start": _current_start(pid)}


def _target_pid():
    try:
        return int(Path(_pidfile).read_text().strip())
    except (OSError, ValueError, AttributeError):
        return None


def _exact_process():
    if not all((_log, _pidfile, _launcher, _socket, _state_parent)):
        return False
    if _target_pid() != os.getpid():
        return False
    argv = list(sys.argv)
    if len(argv) < 3:
        return False
    try:
        launcher_ok = Path(argv[0]).resolve() == Path(_launcher).resolve()
    except OSError:
        launcher_ok = False
    return launcher_ok and argv[1:3] == ["helper", "restart"]


def _append(value):
    line = (json.dumps(value, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(_log, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    try:
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)


def _cmdline():
    try:
        parts = Path(f"/proc/{os.getpid()}/cmdline").read_bytes().split(b"\0")
        return [os.fsdecode(value) for value in parts if value]
    except OSError:
        return []


if _exact_process():
    _original_pidfd_open = os.pidfd_open
    _original_pidfd_send_signal = signal.pidfd_send_signal
    _original_os_kill = os.kill
    _original_os_killpg = os.killpg
    _original_popen = subprocess.Popen
    _opened = {}
    _append({"event": "gate-loaded", "time_ns": time.time_ns(),
             "process": _process_identity(), "socket": _socket,
             "state_parent": _state_parent, "launcher": _launcher,
             "cmdline": _cmdline(), "python_argv": list(sys.argv)})

    def _pidfd_open(pid, flags=0):
        result = _original_pidfd_open(pid, flags)
        try:
            pid_value = int(pid)
        except (TypeError, ValueError):
            pid_value = None
        record = {"event": "pidfd-open", "time_ns": time.time_ns(),
                  "process": _process_identity(), "target": _process_identity(pid_value) if pid_value is not None else {"pid": pid_value, "start": None},
                  "fd": result, "flags": flags}
        _opened[result] = record
        _append(record)
        return result

    def _pidfd_send_signal(pidfd, sig, *args, **kwargs):
        record = {"event": "pidfd-send-signal", "time_ns": time.time_ns(),
                  "process": _process_identity(), "fd": pidfd,
                  "target": _opened.get(pidfd, {}).get("target"), "signal": int(sig)}
        _append(record)
        return _original_pidfd_send_signal(pidfd, sig, *args, **kwargs)

    def _os_kill(pid, sig):
        try:
            pid_value = int(pid)
        except (TypeError, ValueError):
            pid_value = pid
        record = {"event": "os-kill", "time_ns": time.time_ns(),
                  "process": _process_identity(),
                  "target": _process_identity(pid_value) if isinstance(pid_value, int) else {"pid": pid_value, "start": None},
                  "signal": int(sig)}
        _append(record)
        return _original_os_kill(pid, sig)

    def _os_killpg(pgid, sig):
        record = {"event": "os-killpg", "time_ns": time.time_ns(),
                  "process": _process_identity(), "pgid": pgid, "signal": int(sig)}
        _append(record)
        return _original_os_killpg(pgid, sig)

    def _popen(*args, **kwargs):
        argv = args[0] if args else kwargs.get("args")
        if isinstance(argv, (list, tuple)):
            safe = [str(item) for item in argv[:12]]
        else:
            safe = [str(argv)[:1000]] if argv is not None else []
        record = {"event": "subprocess-popen", "time_ns": time.time_ns(),
                  "process": _process_identity(), "argv": safe}
        _append(record)
        return _original_popen(*args, **kwargs)

    os.pidfd_open = _pidfd_open
    signal.pidfd_send_signal = _pidfd_send_signal
    os.kill = _os_kill
    os.killpg = _os_killpg
    subprocess.Popen = _popen
