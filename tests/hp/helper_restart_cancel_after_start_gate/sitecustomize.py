"""Test-only post-start cancellation window for HELPER-RESTART-CANCEL-AFTER-START.

Loaded only into the explicit helper-restart CLI process through PYTHONPATH.
It wraps the real hp_lib.helper.wait_helper_ready entry, writes a marker after
restart_helper has recorded the live replacement J, and pauses before delegating
to the real readiness loop. A real SIGINT interrupts the pause and propagates
unchanged. Companion wrappers passively record subprocess.Popen, os.kill and
pidfd signal calls while forwarding them unchanged. It never writes product
records, fake readiness or catches KeyboardInterrupt.
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_activation = os.environ.get("HP_HELPER_RESTART_AFTER_START_GATE")
_target_socket = os.environ.get("HP_HELPER_RESTART_AFTER_START_SOCKET")
_target_state_parent = os.environ.get("HP_HELPER_RESTART_AFTER_START_STATE_PARENT")
_target_pidfile = os.environ.get("HP_HELPER_RESTART_AFTER_START_PIDFILE")
_target_launcher = os.environ.get("HP_HELPER_RESTART_AFTER_START_LAUNCHER")
_signal_log = os.environ.get("HP_HELPER_RESTART_AFTER_START_SIGNAL_LOG")
_wait_seconds = 20.0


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


def _atomic_json(path, value):
    parent = os.path.dirname(path) or "."
    fd, temporary = tempfile.mkstemp(prefix=".astart-gate-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _append_event(path, value):
    line = (json.dumps(value, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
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


def _target_pid():
    try:
        return int(Path(_target_pidfile).read_text().strip())
    except (OSError, ValueError):
        return None


def _exact_process():
    if not all((_activation, _target_socket, _target_state_parent, _target_pidfile,
                _target_launcher, _signal_log)):
        return False
    if _target_pid() != os.getpid():
        return False
    argv = list(sys.argv)
    if len(argv) < 3:
        return False
    try:
        launcher_ok = Path(argv[0]).resolve() == Path(_target_launcher).resolve()
    except OSError:
        launcher_ok = False
    return launcher_ok and argv[1:3] == ["helper", "restart"]


if _exact_process():
    try:
        import hp_lib.helper as _helper
    except Exception:
        _helper = None
    if _helper is not None:
        _state = {
            "process": _process_identity(),
            "socket": _target_socket,
            "state_parent": _target_state_parent,
            "launcher": _target_launcher,
            "opened": [],
            "signals": [],
            "spawns": [],
            "kills": [],
        }
        _opened = {}
        _original_pidfd_open = os.pidfd_open
        _original_pidfd_send_signal = signal.pidfd_send_signal
        _original_os_kill = os.kill
        _original_popen = subprocess.Popen
        _original_wait_helper_ready = _helper.wait_helper_ready
        _append_event(_signal_log, {"event": "gate-loaded", "process": _state["process"],
                                    "time_ns": time.time_ns()})

        def _pidfd_open(pid, flags=0):
            result = _original_pidfd_open(pid, flags)
            try:
                pid_value = int(pid)
            except (TypeError, ValueError):
                pid_value = None
            current_start = _current_start(pid_value) if pid_value is not None else None
            record = {"time_ns": time.time_ns(), "process": _process_identity(),
                      "pid": pid_value, "start": current_start, "fd": result,
                      "flags": flags}
            _opened[result] = record
            _state["opened"].append(record)
            if _signal_log:
                _append_event(_signal_log, {"event": "pidfd-open", **record})
            return result

        def _pidfd_send_signal(pidfd, sig, *args, **kwargs):
            opened = _opened.get(pidfd)
            record = {
                "time_ns": time.time_ns(),
                "process": _process_identity(),
                "fd": pidfd,
                "signal": int(sig),
                "target": None if not opened else {
                    "pid": opened.get("pid"), "start": opened.get("start"),
                },
            }
            _state["signals"].append(record)
            if _signal_log:
                _append_event(_signal_log, {"event": "pidfd-send-signal", **record})
            return _original_pidfd_send_signal(pidfd, sig, *args, **kwargs)

        def _os_kill(pid, sig):
            record = {"time_ns": time.time_ns(), "process": _process_identity(),
                      "pid": pid, "signal": int(sig)}
            _state["kills"].append(record)
            if _signal_log:
                _append_event(_signal_log, {"event": "os-kill", **record})
            return _original_os_kill(pid, sig)

        def _popen(*args, **kwargs):
            argv = args[0] if args else kwargs.get("args")
            if isinstance(argv, (list, tuple)):
                safe_argv = [str(item) for item in argv[:12]]
            else:
                safe_argv = [str(argv)[:1000]] if argv is not None else []
            record = {"time_ns": time.time_ns(), "process": _process_identity(),
                      "argv": safe_argv}
            _state["spawns"].append(record)
            if _signal_log:
                _append_event(_signal_log, {"event": "subprocess-popen", **record})
            return _original_popen(*args, **kwargs)

        os.pidfd_open = _pidfd_open
        signal.pidfd_send_signal = _pidfd_send_signal
        os.kill = _os_kill
        subprocess.Popen = _popen

        def _wait_helper_ready(store, child, attempt):
            exact_target = (
                getattr(store, "socket", None) == _target_socket
                and str(store.path.parent) == _target_state_parent
                and getattr(attempt, "data", {}).get("kind") == "restart"
                and attempt.data.get("status") == "running"
                and attempt.data.get("stage") == "readiness"
                and Path(attempt.file).is_file()
                and (attempt.data.get("new") or {}).get("disposition") == "live"
            )
            if not exact_target:
                return _original_wait_helper_ready(store, child, attempt)
            marker = {
                "time": time.time(),
                "time_ns": time.time_ns(),
                "after_start": True,
                "process": _process_identity(),
                "cmdline": _cmdline(),
                "python_argv": list(sys.argv),
                "socket": store.socket,
                "state_parent": str(store.path.parent),
                "store_identity": getattr(store, "identity", None),
                "attempt_id": attempt.data.get("attempt_id"),
                "attempt_path": str(attempt.file),
                "attempt_stage": attempt.data.get("stage"),
                "attempt_status": attempt.data.get("status"),
                "attempt_transitions": list(attempt.data.get("transitions") or []),
                "old": attempt.data.get("old"),
                "new": attempt.data.get("new"),
                "child_pid": child.pid if child is not None else None,
                "gate_env_keys": sorted(key for key in os.environ
                                        if key.startswith("HP_HELPER_RESTART_AFTER_START_") or key == "PYTHONPATH"),
                "signal_log": _signal_log,
                "opened": list(_state["opened"]),
                "signals": list(_state["signals"]),
                "spawns": list(_state["spawns"]),
                "kills": list(_state["kills"]),
            }
            _atomic_json(_activation, marker)
            deadline = time.monotonic() + _wait_seconds
            while time.monotonic() < deadline:
                # The real product invocation has created J and is waiting at
                # the readiness loop. Stop only for a real handled SIGINT.
                time.sleep(0.02)
            # If no interruption occurred, delegate to the real readiness loop.
            return _original_wait_helper_ready(store, child, attempt)

        _helper.wait_helper_ready = _wait_helper_ready
