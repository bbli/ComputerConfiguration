#!/usr/bin/env python3
"""Real owned DEAD-helper restart scenario: old deployed hp establishes a
running original/client, then its recorded helper is demonstrably stopped and
its absence verified before an updated replacement is started."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tests.hp.place_a_support import (  # noqa: E402
    Deadline, PlaceARuntime, SetupError, _all_stat_rows, _live_process,
    _process_stat, _proc_cmdline, strip_ansi,
)
from tests.hp.helper_restart_state import fresh_state_capture  # noqa: E402

GATE_KEYS = (
    "HP_HELPER_RESTART_UNSAFE_GATE",
    "HP_HELPER_RESTART_UNSAFE_PID",
    "HP_HELPER_RESTART_UNSAFE_START",
    "HP_HELPER_RESTART_STOP_GATE",
    "HP_HELPER_RESTART_STOP_PID",
    "HP_HELPER_RESTART_STOP_START",
    "HP_HELPER_RESTART_START_GATE",
    "HP_HELPER_RESTART_START_SOCKET",
    "HP_HELPER_RESTART_START_STATE_PARENT",
)


def env_keys(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return []
    keys = []
    for item in raw.split(b"\0"):
        if b"=" in item:
            keys.append(item.split(b"=", 1)[0].decode("utf-8", "replace"))
    return sorted(set(keys))


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".helper-live-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, default=str)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(root: Path) -> dict[str, Any]:
    files = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        files[path.relative_to(root).as_posix()] = {
            "sha256": sha256(path), "mode": oct(path.stat().st_mode & 0o777),
        }
    return {"root": str(root), "files": files}


def install_tree(source: Path, destination: Path) -> None:
    if destination.exists():
        shutil.rmtree(destination)
    bin_dir = destination / ".local" / "bin"
    lib_dir = destination / ".local" / "share" / "hp" / "hp_lib"
    bin_dir.mkdir(parents=True)
    lib_dir.mkdir(parents=True)
    shutil.copy2(source / "bin" / "hp", bin_dir / "hp")
    for path in sorted((source / "lib").glob("*.py")):
        shutil.copy2(path, lib_dir / path.name)


def install_candidate(repo: Path, destination: Path) -> None:
    bin_path = repo / ".local" / "bin" / "hp"
    source_lib = repo / ".local" / "share" / "hp" / "hp_lib"
    lib_dir = destination / ".local" / "share" / "hp" / "hp_lib"
    shutil.copy2(bin_path, destination / ".local" / "bin" / "hp")
    if lib_dir.exists():
        shutil.rmtree(lib_dir)
    lib_dir.mkdir(parents=True)
    for path in sorted(source_lib.glob("*.py")):
        shutil.copy2(path, lib_dir / path.name)
    for cache in destination.rglob("__pycache__"):
        if cache.is_dir():
            shutil.rmtree(cache)


def process_info(pid: int) -> dict[str, Any] | None:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        left, right = raw.rfind("("), raw.rfind(")")
        fields = raw[right + 2:].split()
        if len(fields) < 20:
            return None
        uid = Path(f"/proc/{pid}").stat().st_uid
        return {"pid": pid, "state": fields[0], "ppid": int(fields[1]),
                "start": fields[19], "uid": uid,
                "live": fields[0] != "Z", "argv": _proc_cmdline(pid)}
    except (OSError, ValueError, IndexError):
        return None


def identity(pid: int) -> dict[str, Any]:
    info = process_info(pid)
    if not info:
        raise SetupError(f"process {pid} unavailable for identity")
    return {"pid": pid, "start": info["start"]}


def proc_alive(identity_value: dict[str, Any] | None) -> bool:
    if not identity_value:
        return False
    info = process_info(int(identity_value["pid"]))
    return bool(info and info["live"] and info["start"] == str(identity_value["start"]))


def start_wall(identity_value: dict[str, Any]) -> float | None:
    try:
        text = Path("/proc/stat").read_text()
        btime = next(int(line.split()[1]) for line in text.splitlines() if line.startswith("btime "))
        ticks = os.sysconf("SC_CLK_TCK")
        return btime + int(identity_value["start"]) / ticks
    except (OSError, ValueError, StopIteration):
        return None


def socket_store(socket_path: str, runtime_root: Path) -> Path:
    info = os.stat(socket_path)
    key = f"{os.path.realpath(socket_path)}:{info.st_dev}:{info.st_ino}"
    digest = hashlib.sha256(key.encode()).hexdigest()[:24]
    return runtime_root / "hp" / digest


def lock_owners(lock_path: Path) -> dict[str, Any]:
    info = os.stat(lock_path)
    key = (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino)
    held, waiting = [], []
    for line in Path("/proc/locks").read_text().splitlines():
        fields = line.split()
        blocked = len(fields) > 1 and fields[1] == "->"
        if blocked:
            fields.pop(1)
        if len(fields) < 8 or fields[1] != "FLOCK":
            continue
        dev = fields[5].split(":")
        if len(dev) != 3:
            continue
        if (int(dev[0], 16), int(dev[1], 16), int(dev[2])) == key:
            (waiting if blocked else held).append({"pid": int(fields[4]), "line": line.strip()})
    return {"held": held, "waiting": waiting, "inode": info.st_ino,
            "device": [os.major(info.st_dev), os.minor(info.st_dev)]}


def fd_contains(pid: int, target: Path) -> bool:
    info = os.stat(target)
    try:
        for entry in Path(f"/proc/{pid}/fd").iterdir():
            try:
                stat = entry.stat()
            except OSError:
                continue
            if (stat.st_dev, stat.st_ino) == (info.st_dev, info.st_ino):
                return True
    except OSError:
        return False
    return False


def socket_identity(path: str) -> dict[str, Any]:
    info = os.stat(path)
    return {"path": path, "dev": info.st_dev, "ino": info.st_ino}


def write_json_file(path: Path, value: Any) -> None:
    atomic_json(path, value)


def find_children(pid: int) -> list[dict[str, Any]]:
    rows = _all_stat_rows()
    result = []
    for child_pid, row in rows.items():
        if row.get("ppid") == pid:
            result.append(process_info(child_pid) or {"pid": child_pid})
    return result


class HelperRuntime(PlaceARuntime):
    def submit_line(self, origin, line: str, label: str) -> None:
        self.save(f"{label}-line.txt", line + "\n")
        text = self.session_command(f"{label}-text", ["pane", "send-text", origin.pane_id, line], allow_failure=False)
        self.log(f"{label}-text status={text.returncode}")
        enter = self.session_command(f"{label}-enter", ["pane", "send-keys", origin.pane_id, "enter"], allow_failure=False)
        self.log(f"{label}-enter status={enter.returncode}")

    def stop_owned_helper(self) -> dict[str, Any]:
        if self.store_path is None:
            return {"already_gone": True, "reason": "no hp state established"}
        helper = self._read_json(self.store_path / "helper.json")
        if not helper:
            return {"already_gone": True, "reason": "no helper published"}
        helper_socket = getattr(self, "helper_socket_path", self.socket_path)
        identity_value = helper.get("process") or {}
        pid, start = identity_value.get("pid"), identity_value.get("start")
        if not pid or not start or helper.get("socket") != helper_socket:
            raise SetupError("refusing ambiguous helper teardown identity")
        if not _live_process(int(pid), str(start)):
            return {"already_gone": True, "process": identity_value}
        argv = _proc_cmdline(int(pid))
        valid = (len(argv) in (5, 6) and Path(argv[1]).resolve() == Path(self.hp_bin).resolve()
                 and argv[2:5] == ["_helper", helper_socket, str(self.store_path.parent)])
        if not valid:
            raise SetupError(f"refusing helper teardown: command identity changed for {pid}: {argv}")
        record = {"process": identity_value, "socket": helper_socket, "argv": argv}
        try:
            handle = os.pidfd_open(int(pid))
        except ProcessLookupError:
            record["stopped"] = True
            return record
        current = process_info(int(pid))
        if not current or current["start"] != str(start):
            os.close(handle); raise SetupError("helper identity changed while pinning")
        try:
            signal.pidfd_send_signal(handle, signal.SIGTERM)
            deadline = Deadline(3)
            while deadline.remaining() > 0 and _live_process(int(pid), str(start)):
                deadline.sleep(0.05)
            if _live_process(int(pid), str(start)):
                signal.pidfd_send_signal(handle, signal.SIGKILL)
                deadline = Deadline(3)
                while deadline.remaining() > 0 and _live_process(int(pid), str(start)):
                    deadline.sleep(0.05)
        finally:
            os.close(handle)
        record["stopped"] = not _live_process(int(pid), str(start))
        self.save(f"cleanup-helper-before-{pid}.json", json.dumps(record, indent=2) + "\n")
        if not record["stopped"]:
            raise SetupError("owned helper still active; private fixture retained")
        return record


class Driver:
    def __init__(self, args: argparse.Namespace):
        self.capture = args.capture.resolve()
        self.repo = args.repository.resolve()
        self.run_id = hashlib.sha256(str(time.time_ns()).encode()).hexdigest()[:8]
        self.primary_capture = self.capture / "primary"
        self.secondary_capture = self.capture / "secondary"
        self.primary_capture.mkdir(exist_ok=True)
        self.secondary_capture.mkdir(exist_ok=True)
        self.primary: HelperRuntime | None = None
        self.secondary: HelperRuntime | None = None
        self.proxy: subprocess.Popen | None = None
        self.proxy_identity: dict[str, Any] | None = None
        self.proxy_socket: str | None = None
        self.proxy_capture = self.capture / "observer"
        self.watcher_stop = threading.Event()
        self.watcher_thread: threading.Thread | None = None
        self.watcher_records: list[dict[str, Any]] = []
        self.stages: dict[str, Any] = {"run_id": self.run_id}
        self.deployments: dict[str, Any] = {}
        self.recorded_identities: dict[str, dict[str, Any]] = {}
        self.extra_cleanup: dict[str, Any] = {}
        self.error: str | None = None

    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HELPER_RESTART_DEAD: {time.time():.6f} {message}\n")

    def scan_session_herdr_processes(self) -> list[int]:
        pids = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            argv = _proc_cmdline(pid)
            if not argv:
                continue
            joined = " ".join(argv)
            if "herdr" in argv[0] or any("herdr" in value for value in argv[:2]):
                if self.primary is not None and self.primary.session_name in joined:
                    pids.append(pid)
        return sorted(set(pids))

    def gate_environment_check(self, identities: dict[str, Any], tag: str) -> dict[str, Any]:
        records = []
        for role in ("H", "J", "S", "A", "C", "K"):
            value = identities.get(role)
            if not value or not value.get("pid"):
                records.append({"role": role, "pid": None, "present": [], "available": False})
                continue
            pid = int(value["pid"])
            keys = env_keys(pid)
            records.append({"role": role, "pid": pid, "available": bool(keys),
                            "present": [key for key in GATE_KEYS if key in keys]})
        for pid in self.scan_session_herdr_processes():
            keys = env_keys(pid)
            records.append({"role": "herdr", "pid": pid, "available": bool(keys),
                            "present": [key for key in GATE_KEYS if key in keys]})
        result = {"time_ns": time.time_ns(), "keys": list(GATE_KEYS), "records": records,
                  "all_absent": all(not item["present"] for item in records)}
        self.save(f"gate-env-{tag}.json", result)
        return result

    def save(self, name: str, value: Any) -> None:
        atomic_json(self.capture / name, value)

    def wait_until(self, label: str, predicate, timeout: float = 30.0, interval: float = 0.1):
        deadline = Deadline(timeout)
        last = None
        while deadline.remaining() > 0:
            last = predicate()
            if last:
                return last
            deadline.sleep(interval)
        raise SetupError(f"timed out waiting for {label}")

    def runtime_for(self, role: str, capture: Path, deploy: Path) -> HelperRuntime:
        runtime = HelperRuntime(self.repo, capture)
        runtime.hp_bin = str(deploy / ".local" / "bin" / "hp")
        runtime.helper_socket_path = runtime.socket_path
        return runtime

    def start_observer(self, runtime: HelperRuntime) -> None:
        observer_dir = Path(runtime.private) / "observer"
        observer_dir.mkdir(mode=0o700, exist_ok=True)
        self.proxy_capture.mkdir(mode=0o700, exist_ok=True)
        proxy_socket = str(observer_dir / "herdr.sock")
        real_socket = Path(runtime.socket_path or "")
        if not real_socket.exists():
            raise SetupError("primary real socket unavailable before observer")
        real_client = (real_socket.with_name(real_socket.name[:-5] + "-client.sock")
                       if real_socket.name.endswith(".sock")
                       else real_socket.with_name(real_socket.name + "-client.sock"))
        client_link = observer_dir / "herdr-client.sock"
        if not real_client.exists():
            candidates = sorted(real_socket.parent.glob("*client*.sock"))
            if candidates:
                real_client = candidates[0]
        if not real_client.exists():
            raise SetupError(f"real Herdr client socket absent for observer: {real_socket}")
        client_link.symlink_to(real_client)
        proxy_script = self.repo / "tests" / "hp" / "helper_restart_proxy.py"
        with open(self.proxy_capture / "proxy.stdout", "ab") as out, open(self.proxy_capture / "proxy.stderr", "ab") as err:
            self.proxy = subprocess.Popen(
                [sys.executable, str(proxy_script), "--real-socket", str(real_socket),
                 "--proxy-socket", proxy_socket, "--capture", str(self.proxy_capture)],
                env=runtime.clean_env, cwd=str(runtime.private), stdin=subprocess.DEVNULL,
                stdout=out, stderr=err, start_new_session=True)
        self.proxy_identity = identity(self.proxy.pid)
        self.recorded_identities["proxy"] = self.proxy_identity
        write_json_file(self.proxy_capture / "proxy-launcher.json", {
            "process": self.proxy_identity, "time_ns": time.time_ns(),
            "real_socket": str(real_socket), "real_client": str(real_client),
            "proxy_socket": proxy_socket, "client_link": str(client_link),
        })

        def ready():
            state = read_json(self.proxy_capture / "proxy-state.json")
            return (state and state.get("process") == self.proxy_identity
                    and Path(proxy_socket).exists() and state)
        self.wait_until("observer listening", ready)
        self.proxy_socket = proxy_socket

    def export_shell(self, runtime: HelperRuntime, origin, envs: dict[str, str], probe_name: str) -> dict[str, Any]:
        exports = " ".join(f"{key}={shlex.quote(value)}" for key, value in envs.items())
        probe = Path(runtime.private) / probe_name
        command = (f"export {exports} && printf '%s\\n' \"$HERDR_SOCKET_PATH|$XDG_RUNTIME_DIR|$FIXTURE_RECORD_DIR\" > "
                   f"{shlex.quote(str(probe))}")
        runtime.submit_line(origin, command, probe_name)
        def ok():
            try:
                return probe.is_file() and probe.read_text().strip()
            except OSError:
                return None
        value = self.wait_until(f"{probe_name} shell export", ok)
        expected = "|".join(envs.get(key, "") for key in ("HERDR_SOCKET_PATH", "XDG_RUNTIME_DIR", "FIXTURE_RECORD_DIR"))
        if value != expected:
            raise SetupError(f"caller shell exports mismatch: {value!r} != {expected!r}")
        return {"probe": str(probe), "value": value}

    def launch_old(self, runtime: HelperRuntime, origin, deploy: Path, fixture_records: Path, label: str,
                   record_dir: Path) -> None:
        command = shlex.join([str(deploy / ".local" / "bin" / "hp"), "run",
                              str(self.repo / "tests" / "hp" / "helper_restart_fixture.py"),
                              "--record-dir", str(fixture_records), "--label", label])
        runtime.save(f"{label}-old-hp-command.txt", command + "\n")
        runtime.submit_line(origin, command, f"{label}-old-hp")
        # PlaceARuntime's publication wait uses the direct owned P/Q socket, so
        # this method itself is not used for helper readiness; wait explicitly.
        deadline = Deadline(30)
        state = None
        while deadline.remaining() > 0:
            runs_dir = runtime.store_path / "runs"
            candidates = []
            if runs_dir.is_dir():
                for run_dir in sorted(runs_dir.iterdir()):
                    if run_dir.is_dir():
                        candidates.append({
                            "path": run_dir,
                            "run": read_json(run_dir / "run.json"),
                            "config": read_json(run_dir / "config.json"),
                            "ready": read_json(run_dir / "ready.json"),
                            "controller": read_json(run_dir / "controller.json"),
                        })
            if len(candidates) == 1 and all(candidates[0].get(key) for key in ("run", "config", "ready", "controller")):
                state = candidates[0]
                break
            if candidates and any(p.name in ("failure.json", "withdrawn.json", "result.json")
                                  for c in candidates for p in c["path"].iterdir()):
                break
            deadline.sleep(0.25)
        if not state:
            raise SetupError(f"{label}: old hp run did not establish controller")
        runtime.hp_state = state
        runtime.origin = origin

    def wait_fixture(self, records: Path, label: str, nonce: str | None = None) -> dict[str, Any]:
        def find():
            startup = read_json(records / "startup.json")
            if not startup:
                return None
            if nonce is not None:
                for path in sorted(records.glob("event-*.json")):
                    value = read_json(path)
                    if value and value.get("nonce") == nonce:
                        return {"startup": startup, "event": value, "path": str(path)}
                return None
            return {"startup": startup, "event": None}
        return self.wait_until(f"{label} fixture record", find)

    def rendered_contains(self, runtime: HelperRuntime, pane_id: str, marker: str, label: str) -> dict[str, Any]:
        counter = [0]
        def check():
            counter[0] += 1
            payload = runtime.socket_call(f"{label}-read-{counter[0]}", "pane.read", {
                "pane_id": pane_id, "source": "recent_unwrapped",
                "format": "text", "strip_ansi": True,
            }, timeout=5)
            read = payload.get("result", {}).get("read") or payload.get("result") or {}
            text = strip_ansi(read.get("text", ""))
            if marker in text:
                return {"text": text, "read": read}
            return None
        result = self.wait_until(f"{label} rendered marker {marker}", check)
        runtime.save(f"{label}-rendered.txt", result["text"])
        return {"found": True, "marker": marker, "text_tail": result["text"][-6000:], "read": result["read"]}

    def roundtrip(self, runtime: HelperRuntime, origin, records: Path, nonce: str, label: str) -> dict[str, Any]:
        fixture = self.wait_fixture(records, label + "-startup")
        pid, start = fixture["startup"]["pid"], fixture["startup"]["start"]
        expected = "HP-RSP-" + hashlib.sha256(
            f"helper-restart-v1\0{nonce}\0{pid}\0{start}".encode()).hexdigest()[:16]
        runtime.submit_line(origin, nonce, label)
        event = self.wait_fixture(records, label, nonce)
        if event["event"].get("response") != expected:
            raise SetupError(f"{label}: fixture response mismatch {event}")
        rendered = self.rendered_contains(runtime, origin.pane_id, expected, label)
        return {"nonce": nonce, "expected": expected, "received": event["event"],
                "rendered": rendered, "time_ns": time.time_ns()}

    def scan_selected_helpers(self, socket_path: str, store_root: Path) -> list[dict[str, Any]]:
        matches = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            info = process_info(int(entry.name))
            if not info or not info["live"]:
                continue
            argv = info.get("argv") or []
            if (len(argv) >= 5 and argv[2:3] == ["_helper"]
                    and argv[3:4] == [socket_path] and argv[4:5] == [str(store_root)]):
                matches.append({"pid": info["pid"], "start": info["start"], "argv": argv})
        return matches

    def inspect_helper_state(self, runtime: HelperRuntime, store: Path, label: str, save: bool = True) -> dict[str, Any]:
        helper_path = store / "helper.json"
        lock_path = store / "helper.lock"
        ready_path = store / "helper-ready.json"
        helper = read_json(helper_path)
        ready = read_json(ready_path)
        identity_value = (helper or {}).get("process")
        info = process_info(int(identity_value["pid"])) if identity_value and identity_value.get("pid") else None
        locks = lock_owners(lock_path) if lock_path.exists() else {"held": [], "waiting": []}
        record = {
            "label": label, "helper_path": str(helper_path), "helper": helper,
            "helper_live": bool(info and info["live"] and info["start"] == str(identity_value.get("start"))),
            "process": info,
            "lifetime_lock": locks,
            "fd_has_lock": bool(identity_value and lock_path.exists() and fd_contains(identity_value["pid"], lock_path)),
            "ready": ready,
            "ready_path_exists": ready_path.exists(),
            "time_ns": time.time_ns(),
        }
        if save:
            runtime.save(f"{label}-helper-inspection.json", json.dumps(record, indent=2, default=str) + "\n")
        return record

    def start_watcher(self, primary: HelperRuntime, store: Path, h_identity: dict[str, Any]) -> None:
        lock_path = store / "helper.lock"
        wrapper = str(previous_deploy := Path(primary.hp_bin).resolve())

        def scan():
            found = []
            for entry in Path("/proc").iterdir():
                if not entry.name.isdigit():
                    continue
                pid = int(entry.name)
                info = process_info(pid)
                if not info or not info["live"]:
                    continue
                argv = info.get("argv") or []
                if len(argv) >= 5 and argv[2:3] == ["_helper"]:
                    try:
                        matches = Path(argv[1]).resolve() == Path(wrapper)
                    except OSError:
                        matches = False
                    if matches:
                        found.append({"pid": pid, "start": info["start"],
                                      "argv": argv, "new_style": len(argv) >= 6})
            h_found = any(x["pid"] == h_identity["pid"] and x["start"] == h_identity["start"] for x in found)
            j_found = next((x for x in found if x["new_style"]), None)
            locks = lock_owners(lock_path) if lock_path.exists() else {"held": [], "waiting": []}
            return {"time_ns": time.time_ns(), "helpers": found, "h_live": h_found,
                    "j": j_found, "lifetime_lock": locks}

        def observe():
            last_signature = None
            while not self.watcher_stop.is_set():
                try:
                    value = scan()
                except Exception as error:  # recording failure is visible, not product verdict
                    value = {"time_ns": time.time_ns(), "scan_error": str(error)}
                signature = (
                    value.get("h_live"), bool(value.get("j")),
                    tuple((x["pid"], x["start"]) for x in value.get("helpers", [])),
                    tuple((x["pid"], x["line"]) for x in (value.get("lifetime_lock") or {}).get("held", [])),
                    value.get("scan_error"),
                )
                if signature != last_signature:
                    self.watcher_records.append(value)
                    last_signature = signature
                time.sleep(0.01)
        self.watcher_thread = threading.Thread(target=observe, daemon=True)
        self.watcher_thread.start()

    def find_control_child(self, controller_pid: int) -> dict[str, Any] | None:
        for child in find_children(controller_pid):
            argv = child.get("argv") or []
            if "terminal" in argv and "session" in argv and "control" in argv:
                return child
        return None

    def snapshot_processes(self, runtime: HelperRuntime, origin, state: dict[str, Any], store: Path, tag: str) -> dict[str, Any]:
        ready = state["ready"]
        controller = state["controller"]
        identity_map = {
            "helper": read_json(store / "helper.json"),
            "supervisor": {"process": ready.get("supervisor")},
            "original": {"process": ready.get("child")},
            "client": {"process": controller.get("process")},
        }
        result = {}
        for role, value in identity_map.items():
            identity_value = (value or {}).get("process")
            info = process_info(int(identity_value["pid"])) if identity_value and identity_value.get("pid") else None
            result[role] = {"identity": identity_value, "process": info,
                            "live": bool(info and info["live"] and info["start"] == str((identity_value or {}).get("start")))}
        control = self.find_control_child(int(controller["process"]["pid"])) if controller.get("process") else None
        result["control_child"] = control
        result["controller_record"] = controller
        result["run_files"] = sorted(p.name for p in state["path"].iterdir()) if state.get("path") else []
        result["public_tabs"] = runtime.session_command(f"state-tabs-{tag}", ["tab", "list", "--workspace", origin.workspace_id], allow_failure=False).stdout.decode()
        result["public_panes"] = runtime.session_command(f"state-panes-{tag}", ["pane", "list", "--workspace", origin.workspace_id], allow_failure=False).stdout.decode()
        result["public_snapshot"] = runtime.session_command(f"state-snapshot-{tag}", ["api", "snapshot"], allow_failure=False).stdout.decode()
        result["time_ns"] = time.time_ns()
        return result

    def run(self) -> None:
        old_source = self.repo / "tests" / "hp" / "helper_restart_old_hp"
        old_primary = self.capture / "deployment-primary"
        old_secondary = self.capture / "deployment-secondary"
        install_tree(old_source, old_primary)
        install_tree(old_source, old_secondary)
        self.deployments = {
            "primary_old": manifest(old_primary), "secondary_old": manifest(old_secondary),
            "old_source_snapshot": str(old_source),
        }
        atomic_json(self.capture / "deployment-old.json", self.deployments)
        self.log("old deployments prepared from retained genuine HEAD snapshot")

        # Primary server + origin + real clean Neovim.
        primary = HelperRuntime(self.repo, self.primary_capture)
        primary.hp_bin = str(old_primary / ".local" / "bin" / "hp")
        self.primary = primary
        primary.start_server()
        origin = primary.create_origin(f"HelperRestartDead{self.run_id}", "Editor")
        primary.start_neovim(origin)
        self.start_observer(primary)
        primary.helper_socket_path = self.proxy_socket
        primary.store_path = socket_store(self.proxy_socket, primary.private / "runtime")
        primary_fixture = self.primary_capture / "fixture"
        primary_fixture.mkdir(exist_ok=True)
        self.export_shell(primary, origin, {
            "HERDR_SOCKET_PATH": self.proxy_socket,
            "XDG_RUNTIME_DIR": str(primary.private / "runtime"),
            "FIXTURE_RECORD_DIR": str(primary_fixture),
        }, "primary-export")
        self.launch_old(primary, origin, old_primary, primary_fixture, "primary", self.primary_capture)
        fixture_start = self.wait_fixture(primary_fixture, "primary-startup")
        self.recorded_identities["A"] = {"pid": fixture_start["startup"]["pid"], "start": fixture_start["startup"]["start"]}
        primary_ready = primary.hp_state["ready"]
        self.recorded_identities["S"] = primary_ready["supervisor"]
        self.recorded_identities["C"] = primary.hp_state["controller"]["process"]
        control_child = self.find_control_child(int(self.recorded_identities["C"]["pid"]))
        self.recorded_identities["K"] = (
            {"pid": control_child["pid"], "start": control_child["start"]} if control_child else None)

        # Helper H must be old live lifetime owner before the update.
        def expected_old_helper():
            value = self.inspect_helper_state(primary, primary.store_path, f"h-wait-{time.time_ns()}")
            helper_process = (value["helper"] or {}).get("process") or {}
            argv = (value["process"] or {}).get("argv") or []
            owned = (
                value["helper_live"] and len(value["lifetime_lock"].get("held", [])) == 1
                and not value["lifetime_lock"].get("waiting") and value["fd_has_lock"]
                and value["lifetime_lock"]["held"][0]["pid"] == helper_process.get("pid")
                and len(argv) == 5 and argv[2:5] == [
                    "_helper", self.proxy_socket, str(primary.store_path.parent)]
            )
            return value if owned else None
        h_info = self.wait_until("old primary helper kernel ownership", expected_old_helper)
        h_identity = {"pid": h_info["helper"]["process"]["pid"], "start": h_info["helper"]["process"]["start"]}
        self.recorded_identities["H"] = h_identity
        h_argv = h_info["process"]["argv"]
        # No pending cleanup exists before establishing the dead-helper precondition.
        pending_files = []
        for run_dir in sorted((primary.store_path / "runs").iterdir()):
            if not run_dir.is_dir():
                continue
            found = [name for name in ("retirement.json", "withdrawn.json", "result.json", "failure.json")
                     if (run_dir / name).exists()]
            if found:
                pending_files.append({"run": run_dir.name, "files": found})
        if pending_files:
            raise SetupError(f"primary established run has unexpected terminal/retirement record: {pending_files}")
        # Stop only the verified experiment-owned old helper H. This creates the
        # real dead-helper precondition; originals and their client remain live.
        stop_record = primary.stop_owned_helper()
        if not stop_record.get("stopped") and not stop_record.get("already_gone"):
            raise SetupError(f"failed to establish dead old helper: {stop_record}")
        # A stopped helper's task can become a zombie before the kernel's
        # /proc/locks view drops its lifetime flock entry.  Wait boundedly for
        # both observations required by the precondition: H non-live and the
        # lifetime lock unheld/unwaited.  Do not accept either stale half.
        deadline = Deadline(5)
        while deadline.remaining() > 0:
            h_after = self.inspect_helper_state(
                primary, primary.store_path, "dead-helper-precondition", save=False)
            if (not proc_alive(h_identity) and not h_after["helper_live"]
                    and not h_after["lifetime_lock"].get("held")
                    and not h_after["lifetime_lock"].get("waiting")):
                break
            deadline.sleep(0.05)
        h_after = self.inspect_helper_state(primary, primary.store_path, "dead-helper-precondition")
        h_proc = process_info(int(h_identity["pid"]))
        selected_helpers = self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent)
        acquisition_path = primary.store_path / "helper-acquisition.json"
        acquisition = read_json(acquisition_path)
        dead_precondition = {
            "time_ns": time.time_ns(),
            "h_identity": h_identity,
            "h_live_before_stop": True,
            "stop_operation": stop_record,
            "h_process_after": h_proc,
            "h_live_after": proc_alive(h_identity),
            "helper_inspection": h_after,
            "selected_helper_processes": selected_helpers,
            "acquisition_path": str(acquisition_path),
            "acquisition_exists": acquisition_path.exists(),
            "acquisition": acquisition,
            "stale_helper_record": read_json(primary.store_path / "helper.json"),
            "pending_terminal_or_retirement": pending_files,
            "run_files": {p.name: sorted(x.name for x in p.iterdir()) for p in sorted((primary.store_path / "runs").iterdir()) if p.is_dir()},
        }
        if (dead_precondition["h_live_after"] or dead_precondition["helper_inspection"]["helper_live"]
                or dead_precondition["helper_inspection"]["lifetime_lock"].get("held")
                or dead_precondition["helper_inspection"]["lifetime_lock"].get("waiting")
                or selected_helpers or acquisition):
            raise SetupError(f"dead-helper precondition not established: {dead_precondition}")
        self.save("helper-dead-precondition.json", dead_precondition)
        self.log("old helper demonstrably absent with lifetime lock free; originals retained")
        # Existing client still reaches the same original with H absent.
        before_nonce = f"before-{self.run_id}"
        before_roundtrip = self.roundtrip(primary, origin, primary_fixture, before_nonce, "roundtrip-before")
        # Independent second real owned server with old deployment/helper/run.
        secondary = HelperRuntime(self.repo, self.secondary_capture)
        secondary.hp_bin = str(old_secondary / ".local" / "bin" / "hp")
        self.secondary = secondary
        secondary.start_server()
        q_origin = secondary.create_origin(f"HelperRestartCompare{self.run_id}", "Review")
        secondary.start_neovim(q_origin)
        secondary.store_path = secondary._store_for_socket()
        secondary.helper_socket_path = secondary.socket_path
        secondary_fixture = self.secondary_capture / "fixture"
        secondary_fixture.mkdir(exist_ok=True)
        self.export_shell(secondary, q_origin, {
            "HERDR_SOCKET_PATH": secondary.socket_path,
            "XDG_RUNTIME_DIR": str(secondary.private / "runtime"),
            "FIXTURE_RECORD_DIR": str(secondary_fixture),
        }, "secondary-export")
        self.launch_old(secondary, q_origin, old_secondary, secondary_fixture, "secondary", self.secondary_capture)
        q_start = self.wait_fixture(secondary_fixture, "secondary-startup")
        self.recorded_identities["A2"] = {"pid": q_start["startup"]["pid"], "start": q_start["startup"]["start"]}
        self.recorded_identities["S2"] = secondary.hp_state["ready"]["supervisor"]
        def expected_secondary_helper():
            value = self.inspect_helper_state(secondary, secondary.store_path, f"h2-wait-{time.time_ns()}")
            helper_process = (value["helper"] or {}).get("process") or {}
            owned = (
                value["helper_live"] and len(value["lifetime_lock"].get("held", [])) == 1
                and not value["lifetime_lock"].get("waiting") and value["fd_has_lock"]
                and value["lifetime_lock"]["held"][0]["pid"] == helper_process.get("pid")
            )
            return value if owned else None
        q_h = self.wait_until("secondary old helper kernel ownership", expected_secondary_helper)
        self.recorded_identities["H2"] = q_h["helper"]["process"]
        secondary_pre = self.inspect_helper_state(secondary, secondary.store_path, "secondary-pre")
        q_public = secondary.session_command("secondary-pre-snapshot", ["api", "snapshot"], allow_failure=False).stdout.decode()
        q_runs = secondary.hp_state
        q_processes = self.snapshot_processes(secondary, q_origin, q_runs, secondary.store_path, "secondary-pre")

        # Ordinary restart command shell M, created before handoff and left unfocused.
        create = primary.session_command("restart-shell-create", [
            "tab", "create", "--workspace", origin.workspace_id, "--cwd", str(self.repo),
            "--label", "RestartShell", "--no-focus",
        ], allow_failure=False)
        created = json.loads(create.stdout).get("result", {})
        m_tab = created["tab"]
        m_root = created["root_pane"]
        m_pane_id = m_root["pane_id"] if isinstance(m_root, dict) else m_root
        m_info = json.loads(primary.session_command("restart-shell-pane", ["pane", "get", m_pane_id], allow_failure=False).stdout)
        m_terminal = (m_info.get("result", {}).get("pane") or m_info.get("result") or m_info)["terminal_id"]
        m_counter = [0]
        def shell_ready():
            m_counter[0] += 1
            return primary._process_info(f"m-shell-{m_counter[0]}", m_pane_id).get("shell_pid")
        self.wait_until("restart-shell shell ready", shell_ready)
        primary.session_command("m-ready-text", ["pane", "send-text", m_pane_id, "echo HELPER_M_READY"], allow_failure=False)
        primary.session_command("m-ready-enter", ["pane", "send-keys", m_pane_id, "enter"], allow_failure=False)
        read_counter = [0]
        def m_rendered():
            read_counter[0] += 1
            return "HELPER_M_READY" in primary.pane_read(f"m-ready-read-{read_counter[0]}", m_pane_id)[1]
        self.wait_until("restart-shell rendered prompt", m_rendered)
        primary_pre = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "primary-pre-final")
        if not all(primary_pre[role]["live"] for role in ("supervisor", "original", "client")):
            raise SetupError("primary pre-restart preserved process set not all live")
        if primary_pre["helper"]["live"]:
            raise SetupError("old helper unexpectedly live after dead precondition")
        if self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent):
            raise SetupError("unexpected selected helper process before restart")
        if not primary_pre.get("control_child"):
            raise SetupError("primary established control child missing")
        gate_env_pre = self.gate_environment_check(self.recorded_identities, "pre")

        pre_state = {
            "primary_session": {"name": primary.session_name, "socket_path": primary.socket_path,
                                "session_dir": str(primary.session_dir), "tmux_socket": primary.tmux_socket,
                                "tmux_session": primary.tmux_session, "tmux_session_id": primary.tmux_session_id,
                                "tui_pane_id": primary.tui_pane_id},
            "real_socket_identity": socket_identity(primary.socket_path),
            "observer": {"socket": self.proxy_socket, "socket_identity": socket_identity(self.proxy_socket),
                         "process": self.proxy_identity,
                         "live_process": process_info(int(self.proxy_identity["pid"])),
                         "client_link": str(Path(primary.private) / "observer" / "herdr-client.sock")},
            "state_root": str(primary.store_path),
            "deployment": str(old_primary),
            "helper": h_info,
            "helper_argv": h_argv,
            "helper_start_wall": start_wall(h_identity),
            "dead_precondition": dead_precondition,
            "gate_env_pre": gate_env_pre,
            "origin": {"workspace_id": origin.workspace_id, "tab_id": origin.tab_id,
                       "pane_id": origin.pane_id, "terminal_id": origin.terminal_id, "label": origin.label},
            "restart_shell": {"tab_id": m_tab["tab_id"], "pane_id": m_pane_id, "terminal_id": m_terminal},
            "run_id": primary.hp_state["run"]["id"],
            "run": primary.hp_state["run"],
            "run_record": primary.hp_state,
            "fixture_startup": fixture_start["startup"],
            "before_roundtrip": before_roundtrip,
            "processes": primary_pre,
            "counter": read_json(primary.store_path / "counter.json"),
        }
        self.save("primary-pre.json", pre_state)
        self.save("primary-state-pre.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H")}))
        self.save("secondary-pre.json", {
            "session": {"name": secondary.session_name, "socket_path": secondary.socket_path,
                        "session_dir": str(secondary.session_dir), "tmux_socket": secondary.tmux_socket,
                        "tmux_session": secondary.tmux_session, "tmux_session_id": secondary.tmux_session_id,
                        "tui_pane_id": secondary.tui_pane_id},
            "socket_identity": socket_identity(secondary.socket_path),
            "deployment": str(old_secondary), "state_root": str(secondary.store_path),
            "helper": secondary_pre, "helper_argv": q_h["process"]["argv"],
            "run_id": q_runs["run"]["id"], "run": q_runs["run"],
            "ready": q_runs["ready"], "controller": q_runs["controller"],
            "processes": q_processes, "public_snapshot": q_public,
            "origin": {"workspace_id": q_origin.workspace_id, "tab_id": q_origin.tab_id,
                       "pane_id": q_origin.pane_id, "terminal_id": q_origin.terminal_id},
        })
        self.save("secondary-state-pre.json", fresh_state_capture(
            secondary.store_path, q_runs["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A2", "S2", "H2")}))

        # Deploy updated candidate source in place while H stays dead and the
        # existing client/supervisor remain loaded with old code.
        update_start_wall = time.time()
        update_start_ns = time.time_ns()
        install_candidate(self.repo, old_primary)
        update_end_ns = time.time_ns()
        self.deployments["primary_updated"] = manifest(old_primary)
        atomic_json(self.capture / "deployment-updated.json", self.deployments["primary_updated"])
        if (old_primary / ".local" / "share" / "hp" / "hp_lib" / "helper.py").is_file() is False:
            raise SetupError("updated deployment lacks helper.py")
        # deployment hash in updated source differs from genuine old primary snapshot
        if self.deployments["primary_updated"]["files"] == self.deployments["primary_old"]["files"]:
            raise SetupError("deployment update did not change package source")
        old_install_log = update_start_wall
        self.log(f"updated deployment {old_primary} start={update_start_wall} end_ns={update_end_ns}")

        # Passive exact process/lock monitor for H absence versus J appearance.
        # For DEAD, H was already stopped before this monitor began.
        self.start_watcher(primary, primary.store_path, h_identity)

        # Invoke explicit restart from managed shell M with redirected streams.
        restart_stdout = self.primary_capture / "restart.stdout"
        restart_stderr = self.primary_capture / "restart.stderr"
        restart_status = self.primary_capture / "restart.status"
        for path in (restart_stdout, restart_stderr, restart_status):
            path.unlink(missing_ok=True)
        command = (f"cd {shlex.quote(str(self.repo))} && env "
                   f"XDG_RUNTIME_DIR={shlex.quote(str(primary.private / 'runtime'))} "
                   f"HERDR_SOCKET_PATH={shlex.quote(self.proxy_socket)} "
                   f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
                   f"{shlex.quote(str(old_primary / '.local' / 'bin' / 'hp'))} helper restart "
                   f"> {shlex.quote(str(restart_stdout))} 2> {shlex.quote(str(restart_stderr))} < /dev/null; "
                   f"printf '%s\\n' $? > {shlex.quote(str(restart_status))}")
        self.save("restart-command.txt", command + "\n")
        command_start_ns = time.time_ns()
        primary.session_command("restart-command-text", ["pane", "send-text", m_pane_id, command], allow_failure=False)
        primary.session_command("restart-command-enter", ["pane", "send-keys", m_pane_id, "enter"], allow_failure=False)

        def proxy_held():
            state = read_json(self.proxy_capture / "proxy-state.json")
            if state and (state.get("held") or {}).get("status") in ("holding", "released", "released_by_proxy_bound"):
                return state
            return None
        held_state = self.wait_until("real J subscription then held initial pane.list response", proxy_held)
        if held_state["held"]["status"] != "holding":
            raise SetupError(f"hold already ended before capture: {held_state['held']}")
        j_identity = held_state["target_helper"]["identity"]
        if not proc_alive(j_identity) or j_identity == h_identity:
            raise SetupError("replacement J identity not live/distinct during hold")
        self.recorded_identities["J"] = j_identity
        # Capture bounded pre-ready interval before releasing unchanged real response.
        held_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "during-hold")
        held_snapshot = {
            "proxy_state": held_state,
            "processes": held_processes,
            "command_status_absent": not restart_status.exists(),
            "command_stdout": restart_stdout.read_text(errors="replace") if restart_stdout.exists() else "",
            "command_stderr": restart_stderr.read_text(errors="replace") if restart_stderr.exists() else "",
            "helper": self.inspect_helper_state(primary, primary.store_path, "held-helper"),
            "j_process": process_info(int(j_identity["pid"])),
            "h_live": proc_alive(h_identity),
        }
        attempt_files = sorted((primary.store_path / "helper-commands").glob("*/attempt.json"))
        if attempt_files:
            held_snapshot["attempt_path"] = str(attempt_files[-1])
            held_snapshot["attempt"] = read_json(attempt_files[-1])
        ready_now = read_json(primary.store_path / "helper-ready.json")
        held_snapshot["ready_matches_j_attempt"] = bool(
            ready_now and ready_now.get("process") == j_identity
            and ready_now.get("attempt_id") == ((held_snapshot.get("attempt") or {}).get("attempt_id"))
            and ready_now.get("initial_pass_completed"))
        if held_snapshot["ready_matches_j_attempt"]:
            raise SetupError("matching replacement readiness observed while real pane.list response held")
        if held_snapshot["helper"]["helper_live"] and held_snapshot["helper"]["process"]:
            if held_snapshot["helper"]["helper"]["process"] != j_identity:
                raise SetupError("held helper is not the observed J identity")
        self.save("held-window.json", held_snapshot)
        self.save("primary-state-held.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J")}))
        # During hold, existing same client/agent remains interactive.
        during_nonce = f"during-{self.run_id}"
        during_roundtrip = self.roundtrip(primary, origin, primary_fixture, during_nonce, "roundtrip-during")
        # Release only the unchanged real response.
        release = {"time_ns": time.time_ns(), "request_id": held_state["held"]["request"].get("id")}
        atomic_json(self.proxy_capture / "proxy-release.json", release)
        self.save("release.json", release)

        def command_done():
            return restart_status.read_text().strip() if restart_status.exists() else None
        status_value = self.wait_until("restart command completion", lambda: command_done() if command_done() is not None else None)
        command_end_ns = time.time_ns()
        stdout = restart_stdout.read_text(encoding="utf-8", errors="replace") if restart_stdout.exists() else ""
        stderr = restart_stderr.read_text(encoding="utf-8", errors="replace") if restart_stderr.exists() else ""
        self.save("restart-disposition.json", {
            "command": command, "start_ns": command_start_ns, "status_time_ns": command_end_ns,
            "shell_status": status_value, "stdout": stdout, "stderr": stderr,
            "attempt_paths": [str(p) for p in attempt_files],
        })
        if status_value != "0":
            raise SetupError(f"restart command failed status={status_value}: {stderr}")
        def final_observer_state():
            value = read_json(self.proxy_capture / "proxy-state.json")
            if (value and value.get("held")
                    and value["held"].get("status") in ("released", "released_by_proxy_bound")
                    and value["held"].get("forwarded_to_client") and value.get("release_observed_ns")):
                return value
            return None
        final_proxy = self.wait_until("observer final released state", final_observer_state)
        attempt_files2 = sorted((primary.store_path / "helper-commands").glob("*/attempt.json"))
        if not attempt_files2:
            raise SetupError("no restart diagnostic attempt record exists")
        attempt_path = attempt_files2[-1]
        attempt = read_json(attempt_path)
        j_ready = read_json(primary.store_path / "helper-ready.json")
        j_state = self.inspect_helper_state(primary, primary.store_path, "post-success-helper")
        j_state["start_wall"] = start_wall(j_identity)
        attempt_stat = None
        if attempt_path and attempt_path.exists():
            info = attempt_path.stat()
            dir_info = attempt_path.parent.stat()
            commands_info = attempt_path.parent.parent.stat()
            attempt_stat = {
                "path": str(attempt_path), "exists": True,
                "file_mode": oct(info.st_mode & 0o777), "uid": info.st_uid,
                "dir_mode": oct(dir_info.st_mode & 0o777), "dir_uid": dir_info.st_uid,
                "commands_mode": oct(commands_info.st_mode & 0o777),
                "commands_uid": commands_info.st_uid,
            }
        diag_paths = {}
        for key, value in (attempt.get("paths") or {}).items() if attempt else []:
            path = Path(value)
            try:
                info = path.stat()
                diag_paths[key] = {"path": value, "exists": True, "is_file": path.is_file(),
                                   "mode": oct(info.st_mode & 0o777), "size": info.st_size,
                                   "uid": info.st_uid}
            except OSError:
                diag_paths[key] = {"path": value, "exists": False, "is_file": False,
                                   "mode": None, "size": None, "uid": None}
        gate_env_post = self.gate_environment_check(self.recorded_identities, "post")
        # Post-success same-client/interaction and preservation.
        after_nonce = f"after-{self.run_id}"
        after_roundtrip = self.roundtrip(primary, origin, primary_fixture, after_nonce, "roundtrip-after")
        primary_post = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "primary-post")
        if not all(primary_post[role]["live"] for role in ("helper", "supervisor", "original", "client")):
            raise SetupError("post-restart preserved process set not all live")
        primary_post["helper_state"] = j_state
        primary_post["response_attempt"] = attempt
        primary_post["response_ready"] = j_ready
        primary_post["run_files"] = sorted(p.name for p in primary.hp_state["path"].iterdir())
        primary_post["parent_run_files"] = sorted(p.name for p in primary.hp_state["path"].parent.iterdir())
        primary_post["counter"] = read_json(primary.store_path / "counter.json")
        primary_post["gate_env_post"] = gate_env_post
        # bounded settled observation
        time.sleep(1.1)
        primary_post["settled"] = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "primary-settled")
        self.save("primary-post.json", primary_post)
        self.save("primary-state-post.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J")}))
        self.save("traces.json", {"proxy": final_proxy,
                                  "attempt": attempt,
                                  "attempt_path": str(attempt_path) if attempt_path else None,
                                  "attempt_stat": attempt_stat,
                                  "diag_paths": diag_paths,
                                  "ready": j_ready})
        self.stages.update({
            "primary_ready_hold": True, "command_success": True,
            "during_roundtrip": during_roundtrip, "after_roundtrip": after_roundtrip,
            "update_start_wall": update_start_wall, "update_start_ns": update_start_ns,
            "update_end_ns": update_end_ns,
        })
        # Secondary independent comparison must be unchanged.
        secondary_post_state = self.inspect_helper_state(secondary, secondary.store_path, "secondary-post")
        q_public_after = secondary.session_command("secondary-post-snapshot", ["api", "snapshot"], allow_failure=False).stdout.decode()
        q_processes_after = self.snapshot_processes(secondary, q_origin, secondary.hp_state, secondary.store_path, "secondary-post")
        self.save("secondary-post.json", {
            "session_entry": (secondary.sessions("secondary-post-sessions", allow_failure=False)[0]),
            "helper": secondary_post_state, "processes": q_processes_after,
            "public_snapshot": q_public_after,
            "run_files": sorted(p.name for p in secondary.hp_state["path"].iterdir()),
        })
        self.save("secondary-state-post.json", fresh_state_capture(
            secondary.store_path, q_runs["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A2", "S2", "H2")}))
        self.stages["secondary_unchanged"] = (
            proc_alive(self.recorded_identities["H2"])
            and proc_alive(self.recorded_identities["A2"])
            and proc_alive(self.recorded_identities["S2"]))
        self.save("scenario.json", {
            "ok": True,
            "run_id": self.run_id,
            "deployments": self.deployments,
            "stages": self.stages,
            "watcher": self.watcher_records,
            "identities": self.recorded_identities,
        })

    def establish_secondary(self, old_source: Path) -> HelperRuntime:
        """Create an independent old-deployment server Q with its own helper/run."""
        old_secondary = self.capture / "deployment-secondary"
        install_tree(old_source, old_secondary)
        self.deployments["secondary_old"] = manifest(old_secondary)
        atomic_json(self.capture / "deployment-old.json", self.deployments)
        secondary = HelperRuntime(self.repo, self.secondary_capture)
        secondary.hp_bin = str(old_secondary / ".local" / "bin" / "hp")
        self.secondary = secondary
        secondary.start_server()
        q_origin = secondary.create_origin(f"HelperRestartCompare{self.run_id}", "Review")
        self.q_origin = q_origin
        secondary.start_neovim(q_origin)
        secondary.store_path = secondary._store_for_socket()
        secondary.helper_socket_path = secondary.socket_path
        secondary_fixture = self.secondary_capture / "fixture"
        secondary_fixture.mkdir(exist_ok=True)
        self.export_shell(secondary, q_origin, {
            "HERDR_SOCKET_PATH": secondary.socket_path,
            "XDG_RUNTIME_DIR": str(secondary.private / "runtime"),
            "FIXTURE_RECORD_DIR": str(secondary_fixture),
        }, "secondary-export")
        self.launch_old(secondary, q_origin, old_secondary, secondary_fixture, "secondary", self.secondary_capture)
        q_start = self.wait_fixture(secondary_fixture, "secondary-startup")
        self.recorded_identities["A2"] = {"pid": q_start["startup"]["pid"], "start": q_start["startup"]["start"]}
        self.recorded_identities["S2"] = secondary.hp_state["ready"]["supervisor"]
        def expected_secondary_helper():
            value = self.inspect_helper_state(secondary, secondary.store_path, f"h2-wait-{time.time_ns()}")
            helper_process = (value["helper"] or {}).get("process") or {}
            argv = (value["process"] or {}).get("argv") or []
            owned = (
                value["helper_live"] and len(value["lifetime_lock"].get("held", [])) == 1
                and not value["lifetime_lock"].get("waiting") and value["fd_has_lock"]
                and value["lifetime_lock"]["held"][0]["pid"] == helper_process.get("pid")
            )
            return value if owned else None
        q_h = self.wait_until("secondary old helper kernel ownership", expected_secondary_helper)
        self.recorded_identities["H2"] = q_h["helper"]["process"]
        secondary_pre = self.inspect_helper_state(secondary, secondary.store_path, "secondary-pre")
        q_public = secondary.session_command("secondary-pre-snapshot", ["api", "snapshot"], allow_failure=False).stdout.decode()
        q_runs = secondary.hp_state
        self.q_runs = q_runs
        q_processes = self.snapshot_processes(secondary, q_origin, q_runs, secondary.store_path, "secondary-pre")
        self.save("secondary-pre.json", {
            "session": {"name": secondary.session_name, "socket_path": secondary.socket_path,
                        "session_dir": str(secondary.session_dir), "tmux_socket": secondary.tmux_socket,
                        "tmux_session": secondary.tmux_session, "tmux_session_id": secondary.tmux_session_id,
                        "tui_pane_id": secondary.tui_pane_id},
            "socket_identity": socket_identity(secondary.socket_path),
            "deployment": str(old_secondary), "state_root": str(secondary.store_path),
            "helper": secondary_pre, "helper_argv": q_h["process"]["argv"],
            "run_id": q_runs["run"]["id"], "run": q_runs["run"],
            "ready": q_runs["ready"], "controller": q_runs["controller"],
            "processes": q_processes, "public_snapshot": q_public,
            "origin": {"workspace_id": q_origin.workspace_id, "tab_id": q_origin.tab_id,
                       "pane_id": q_origin.pane_id, "terminal_id": q_origin.terminal_id},
        })
        self.save("secondary-state-pre.json", fresh_state_capture(
            secondary.store_path, q_runs["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A2", "S2", "H2")}))
        return secondary

    def capture_secondary_post(self) -> None:
        secondary = self.secondary
        q_origin = getattr(self, "q_origin", None)
        q_runs = getattr(self, "q_runs", None)
        if not secondary or not q_origin or not q_runs:
            return
        secondary_post_state = self.inspect_helper_state(secondary, secondary.store_path, "secondary-post")
        q_public_after = secondary.session_command("secondary-post-snapshot", ["api", "snapshot"], allow_failure=False).stdout.decode()
        q_processes_after = self.snapshot_processes(secondary, q_origin, q_runs, secondary.store_path, "secondary-post")
        self.save("secondary-post.json", {
            "session_entry": secondary.sessions("secondary-post-sessions", allow_failure=False)[0],
            "helper": secondary_post_state, "processes": q_processes_after,
            "public_snapshot": q_public_after,
            "run_files": sorted(p.name for p in q_runs["path"].iterdir()),
        })
        self.save("secondary-state-post.json", fresh_state_capture(
            secondary.store_path, q_runs["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A2", "S2", "H2")}))
        self.stages["secondary_unchanged"] = (
            proc_alive(self.recorded_identities.get("H2"))
            and proc_alive(self.recorded_identities.get("A2"))
            and proc_alive(self.recorded_identities.get("S2")))

    def cleanup_exact_identity(self, role: str, value: dict[str, Any] | None) -> dict[str, Any]:
        record = {"role": role, "identity": value}
        if not value or not value.get("pid") or value.get("start") is None:
            record["disposition"] = "not_recorded"; return record
        if not proc_alive(value):
            record["disposition"] = "absent"; return record
        pid = int(value["pid"])
        try:
            handle = os.pidfd_open(pid)
        except ProcessLookupError:
            record["disposition"] = "absent"; return record
        current = process_info(pid)
        if not current or current["start"] != str(value["start"]):
            os.close(handle); record["disposition"] = "identity_changed_not_signaled"; return record
        try:
            signal.pidfd_send_signal(handle, signal.SIGTERM)
            deadline = Deadline(2)
            while deadline.remaining() > 0 and _live_process(pid, str(value["start"])):
                deadline.sleep(0.05)
            if _live_process(pid, str(value["start"])):
                signal.pidfd_send_signal(handle, signal.SIGKILL)
                deadline = Deadline(2)
                while deadline.remaining() > 0 and _live_process(pid, str(value["start"])):
                    deadline.sleep(0.05)
        except ProcessLookupError:
            pass
        finally:
            os.close(handle)
        record["disposition"] = "absent" if not _live_process(pid, str(value["start"])) else "still_live"
        return record

    def cleanup(self) -> None:
        self.watcher_stop.set()
        if self.watcher_thread:
            self.watcher_thread.join(timeout=2)
        self.save("watcher.json", self.watcher_records)
        # Archive selected hp state before teardown; no request/environment dumps.
        for role, runtime in (("primary", self.primary), ("secondary", self.secondary)):
            if runtime and runtime.store_path and runtime.store_path.exists():
                archive = self.capture / "state-archive" / role
                archive.mkdir(parents=True, exist_ok=True)
                for name in ("helper.json", "helper-ready.json", "counter.json",
                             "reconcile-status.json", "associations.json"):
                    src = runtime.store_path / name
                    if src.is_file():
                        (archive / name).write_bytes(src.read_bytes())
                for src in sorted(runtime.store_path.rglob("attempt.json")):
                    dst = archive / "helper-commands" / src.parent.name / "attempt.json"
                    dst.parent.mkdir(parents=True, exist_ok=True); dst.write_bytes(src.read_bytes())
                for src in sorted((runtime.store_path / "runs").glob("*/*.json")):
                    if src.name in {"request.json", "config.json"}:
                        continue
                    dst = archive / "runs" / src.parent.name / src.name
                    dst.parent.mkdir(parents=True, exist_ok=True); dst.write_bytes(src.read_bytes())
        for role, runtime in (("primary", self.primary), ("secondary", self.secondary)):
            if runtime:
                try:
                    self.extra_cleanup[role + "_runtime"] = runtime.cleanup()
                except Exception as error:
                    self.extra_cleanup[role + "_runtime_error"] = f"{type(error).__name__}: {error}"
        if self.proxy:
            self.extra_cleanup["proxy"] = self.cleanup_exact_identity("proxy", self.proxy_identity)
            try:
                self.proxy.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try: self.proxy.kill(); self.proxy.wait(timeout=2)
                except Exception: pass
        # Exact cleanup of any remaining observed owned process identities.
        for role in ("J", "H", "A", "S", "C", "K", "A2", "S2", "H2"):
            self.extra_cleanup[role] = self.cleanup_exact_identity(role, self.recorded_identities.get(role))
        if self.proxy_socket:
            observer_dir = Path(self.proxy_socket).parent
            if observer_dir.name == "observer" and str(observer_dir).startswith("/tmp/hp-pa-"):
                if observer_dir.exists():
                    try:
                        shutil.rmtree(observer_dir)
                        self.extra_cleanup["observer_dir"] = "removed"
                    except OSError as error:
                        self.extra_cleanup["observer_dir_error"] = str(error)
                else:
                    self.extra_cleanup["observer_dir"] = "already_gone"
        self.save("cleanup.json", self.extra_cleanup)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--repository", type=Path, required=True)
    args = parser.parse_args()
    if not args.capture.is_absolute() or not args.capture.is_dir():
        parser.error("capture must be an existing absolute directory")
    if not args.repository.is_absolute() or not args.repository.is_dir():
        parser.error("repository must be an existing absolute directory")
    driver = Driver(args)
    status = {"ok": False, "error": None, "cleanup_exception": None}
    try:
        driver.run()
        status = {"ok": True, "error": None, "cleanup_exception": None, **driver.stages}
    except BaseException as error:
        driver.error = f"{type(error).__name__}: {error}"
        status["error"] = driver.error
        status.update(driver.stages)
        print(f"HELPER_RESTART_DEAD_ERROR: {driver.error}", file=sys.stderr)
        driver.save("scenario.json", {
            "ok": False, "error": driver.error, "run_id": driver.run_id,
            "deployments": driver.deployments, "stages": driver.stages,
            "identities": driver.recorded_identities,
        })
    finally:
        try:
            driver.cleanup()
        except BaseException as cleanup_error:
            status["cleanup_exception"] = f"{type(cleanup_error).__name__}: {cleanup_error}"
        runtime_ok = all(
            v.get("ok") is not False for k, v in driver.extra_cleanup.items()
            if k in ("primary_runtime", "secondary_runtime") and isinstance(v, dict)
        ) and not any(k.endswith("runtime_error") for k in driver.extra_cleanup)
        exact_ok = not any(
            isinstance(v, dict) and v.get("disposition") in ("still_live", "identity_changed_not_signaled")
            for v in driver.extra_cleanup.values()
        )
        status["cleanup_ok"] = runtime_ok and exact_ok
        status["cleanup"] = driver.extra_cleanup
        atomic_json(args.capture / "driver-status.json", status)
    return 0 if status.get("ok") and status.get("cleanup_exception") is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
