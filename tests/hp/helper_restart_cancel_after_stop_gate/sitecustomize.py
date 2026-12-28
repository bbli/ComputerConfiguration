"""Test-only post-stop cancellation window for HELPER-RESTART-CANCEL-AFTER-STOP.

Loaded only into the explicit helper-restart CLI process through PYTHONPATH.
It wraps the real hp_lib.helper.stop_helper entry, invokes it unchanged for the
exact verified old helper, and pauses only after that real call has returned
with old-absent recorded and before restart_helper records start/spawns a
replacement. A real SIGINT interrupts the wait and propagates unchanged. A
companion wrapper records pidfd signal calls and spawn_helper invocations and
forwards them unchanged. It never writes product records or catches
KeyboardInterrupt.
"""
import json
import os
import signal
import sys
import tempfile
import time
from pathlib import Path

_activation = os.environ.get("HP_HELPER_RESTART_CANCEL_GATE")
_target_socket = os.environ.get("HP_HELPER_RESTART_CANCEL_SOCKET")
_target_state_parent = os.environ.get("HP_HELPER_RESTART_CANCEL_STATE_PARENT")
_target_pidfile = os.environ.get("HP_HELPER_RESTART_CANCEL_PIDFILE")
_target_launcher = os.environ.get("HP_HELPER_RESTART_CANCEL_LAUNCHER")
_signal_log = os.environ.get("HP_HELPER_RESTART_CANCEL_SIGNAL_LOG")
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
    fd, temporary = tempfile.mkstemp(prefix=".cancel-gate-", dir=parent)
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
        }
        _opened = {}
        _original_pidfd_open = os.pidfd_open
        _original_pidfd_send_signal = signal.pidfd_send_signal
        _original_stop_helper = _helper.stop_helper
        _original_spawn_helper = _helper.spawn_helper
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

        def _spawn_helper(store, context, attempt=None):
            record = {"event": "spawn-helper", "time_ns": time.time_ns(),
                      "process": _process_identity(),
                      "attempt_id": getattr(attempt, "data", {}).get("attempt_id") if attempt else None}
            _state["spawns"].append(record)
            if _signal_log:
                _append_event(_signal_log, record)
            return _original_spawn_helper(store, context, attempt)

        os.pidfd_open = _pidfd_open
        signal.pidfd_send_signal = _pidfd_send_signal
        _helper.spawn_helper = _spawn_helper

        def _stop_helper(identity, handle, fd, store, context, attempt):
            exact_target = (
                getattr(store, "socket", None) == _target_socket
                and str(store.path.parent) == _target_state_parent
                and getattr(attempt, "data", {}).get("kind") == "restart"
                and attempt.data.get("status") == "running"
                and attempt.data.get("stage") == "verified"
                and Path(attempt.file).is_file()
            )
            if not exact_target:
                return _original_stop_helper(identity, handle, fd, store, context, attempt)
            # Invoke the real stop unchanged. Its real signals, wait and
            # old-absent recording must all complete before the pause.
            result = _original_stop_helper(identity, handle, fd, store, context, attempt)
            if not (attempt.data.get("status") == "running"
                    and attempt.data.get("stage") == "old-absent"
                    and (attempt.data.get("old") or {}).get("process") == identity
                    and (attempt.data.get("old") or {}).get("disposition") == "absent"):
                return result
            marker = {
                "time": time.time(),
                "time_ns": time.time_ns(),
                "post_stop": True,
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
                "old_identity": identity,
                "old_disposition": (attempt.data.get("old") or {}).get("disposition"),
                "new": attempt.data.get("new"),
                "gate_env_keys": sorted(key for key in os.environ if key.startswith("HP_HELPER_RESTART_CANCEL_") or key == "PYTHONPATH"),
                "signal_log": _signal_log,
                "opened": list(_state["opened"]),
                "signals": list(_state["signals"]),
                "spawns": list(_state["spawns"]),
            }
            _atomic_json(_activation, marker)
            deadline = time.monotonic() + _wait_seconds
            while time.monotonic() < deadline:
                # The genuine stop signal is already in _state["signals"];
                # wait only for the real handled SIGINT interruption.
                time.sleep(0.02)
            # Reached only if no interruption occurred. Preserve the original
            # stop result; KeyboardInterrupt is never caught here.
            return result

        _helper.stop_helper = _stop_helper
