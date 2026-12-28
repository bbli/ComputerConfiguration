#!/usr/bin/env python3
"""Real owned HELPER-RESTART-CANCEL-AFTER-START scenario.

An old live helper H owns an established original/client runtime. The updated
public restart verifies and stops H, creates the real updated replacement J,
and enters its real readiness wait. A transparent target-only proxy holds J's
real initial pane.list response while a test-only gate pauses the exact
foreground restart process R at wait_helper_ready after the live J is recorded.
A real SIGINT to R must leave the same live J running, record a truthful
interrupted outcome, stop further handoff actions, preserve the agent/client,
and keep that failed record immutable when the same J later becomes ready.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tests.hp.helper_restart_dead_driver import (  # noqa: E402
    Driver as BaseDriver,
    HelperRuntime,
    atomic_json,
    fd_contains,
    find_children,
    identity,
    install_candidate,
    install_tree,
    lock_owners,
    manifest,
    process_info,
    proc_alive,
    read_json,
    socket_identity,
    socket_store,
    start_wall,
)
from tests.hp.helper_restart_state import fresh_state_capture  # noqa: E402
from tests.hp.place_a_support import Deadline, SetupError, _live_process, _proc_cmdline  # noqa: E402

CONTROL_KEYS = (
    "PYTHONPATH",
    "HP_HELPER_RESTART_CAPTURE_MAP",
    "HP_HELPER_RESTART_NOT_READY_PROXY",
    "HP_HELPER_RESTART_START_GATE",
    "HP_HELPER_RESTART_STOP_GATE",
    "HP_HELPER_RESTART_UNSAFE_GATE",
    "HP_HELPER_RESTART_AFTER_START_GATE",
    "HP_HELPER_RESTART_AFTER_START_SOCKET",
    "HP_HELPER_RESTART_AFTER_START_STATE_PARENT",
    "HP_HELPER_RESTART_AFTER_START_PIDFILE",
    "HP_HELPER_RESTART_AFTER_START_LAUNCHER",
    "HP_HELPER_RESTART_AFTER_START_SIGNAL_LOG",
)


def read_json_lines(path: Path) -> list[dict[str, Any]]:
    result = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return result
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            result.append(json.loads(line))
        except ValueError:
            result.append({"invalid_line": line})
    return result


def helper_source_hash(root: Path) -> dict[str, Any]:
    launcher = (root / ".local" / "bin" / "hp").resolve()
    library = root / ".local" / "share" / "hp" / "hp_lib"
    digest = hashlib.sha256()
    for path in [launcher, *sorted(library.glob("*.py"))]:
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return {"launcher": str(launcher), "sha256": digest.hexdigest()}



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


class Driver(BaseDriver):
    def __init__(self, args: argparse.Namespace):
        super().__init__(args)
        self.branch = "cancel-after-start"

    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HELPER_RESTART_CANCEL_AFTER_START: {time.time():.6f} {message}\n")

    def cleanup_exact_identity(self, role: str, value: dict[str, Any] | None) -> dict[str, Any]:
        record = {"role": role, "identity": value}
        if not value or not value.get("pid") or value.get("start") is None:
            record["disposition"] = "not_recorded"
            return record
        if not proc_alive(value):
            record["disposition"] = "absent"
            return record
        pid = int(value["pid"])
        try:
            handle = os.pidfd_open(pid)
        except ProcessLookupError:
            record["disposition"] = "absent"
            return record
        current = process_info(pid)
        if not current or str(current["start"]) != str(value["start"]):
            os.close(handle)
            record["disposition"] = "identity_changed_not_signaled"
            return record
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
        super().cleanup()
        if self.recorded_identities.get("R"):
            self.extra_cleanup["R"] = self.cleanup_exact_identity("R", self.recorded_identities.get("R"))
            self.save("cleanup.json", self.extra_cleanup)

    def wait_for_marker(self, path: Path) -> dict[str, Any]:
        def ready():
            value = read_json(path)
            return value if isinstance(value, dict) and value.get("attempt_path") else None
        return self.wait_until("post-start cancellation marker", ready)

    def make_m_shell(self, primary: HelperRuntime, origin) -> dict[str, Any]:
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
        counter = [0]

        def shell_ready():
            counter[0] += 1
            return primary._process_info(f"m-shell-{counter[0]}", m_pane_id).get("shell_pid")

        self.wait_until("restart-shell shell ready", shell_ready)
        primary.session_command("m-ready-text", ["pane", "send-text", m_pane_id, "echo HELPER_AFTER_START_READY"], allow_failure=False)
        primary.session_command("m-ready-enter", ["pane", "send-keys", m_pane_id, "enter"], allow_failure=False)
        read_counter = [0]

        def rendered():
            read_counter[0] += 1
            return "HELPER_AFTER_START_READY" in primary.pane_read(f"m-ready-read-{read_counter[0]}", m_pane_id)[1]

        self.wait_until("restart-shell rendered prompt", rendered)
        return {"tab_id": m_tab["tab_id"], "pane_id": m_pane_id, "terminal_id": m_terminal}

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

    def control_environment_check(self, identities: dict[str, Any], tag: str) -> dict[str, Any]:
        records = []
        for role in ("H", "J", "S", "A", "C", "K"):
            value = identities.get(role)
            if not value or not value.get("pid"):
                records.append({"role": role, "pid": None, "present": [], "available": False})
                continue
            pid = int(value["pid"])
            keys = env_keys(pid)
            records.append({"role": role, "pid": pid, "available": bool(keys),
                            "present": [key for key in CONTROL_KEYS if key in keys]})
        for pid in self.scan_session_herdr_processes():
            keys = env_keys(pid)
            records.append({"role": "herdr", "pid": pid, "available": bool(keys),
                            "present": [key for key in CONTROL_KEYS if key in keys]})
        result = {"time_ns": time.time_ns(), "keys": list(CONTROL_KEYS), "records": records,
                  "all_absent": all(not item["present"] for item in records)}
        self.save(f"control-env-{tag}.json", result)
        return result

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
        proxy_script = self.repo / "tests" / "hp" / "helper_restart_not_ready_proxy.py"
        with open(self.proxy_capture / "proxy.stdout", "ab") as out, open(self.proxy_capture / "proxy.stderr", "ab") as err:
            self.proxy = subprocess.Popen(
                [sys.executable, str(proxy_script), "--real-socket", str(real_socket),
                 "--proxy-socket", proxy_socket, "--capture", str(self.proxy_capture)],
                env=runtime.clean_env, cwd=str(runtime.private), stdin=subprocess.DEVNULL,
                stdout=out, stderr=err, start_new_session=True)
        self.proxy_identity = identity(self.proxy.pid)
        self.recorded_identities["proxy"] = self.proxy_identity
        atomic_json(self.proxy_capture / "proxy-launcher.json", {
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

    def latest_attempt(self, store: Path) -> tuple[Path | None, dict[str, Any] | None]:
        files = sorted((store / "helper-commands").glob("*/attempt.json"))
        if not files:
            return None, None
        path = files[-1]
        return path, read_json(path)

    def run(self) -> None:
        old_source = self.repo / "tests" / "hp" / "helper_restart_old_hp"
        old_primary = self.capture / "deployment-primary"
        install_tree(old_source, old_primary)
        self.deployments = {"primary_old": manifest(old_primary),
                            "old_source_snapshot": str(old_source)}
        atomic_json(self.capture / "deployment-old.json", self.deployments)
        self.log("old deployment prepared from retained genuine old snapshot")

        primary = HelperRuntime(self.repo, self.primary_capture)
        primary.hp_bin = str(old_primary / ".local" / "bin" / "hp")
        self.primary = primary
        primary.start_server()
        origin = primary.create_origin(f"HelperRestartAfterStart{self.run_id}", "Editor")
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
        self.recorded_identities["A"] = {"pid": fixture_start["startup"]["pid"],
                                         "start": fixture_start["startup"]["start"]}
        primary_ready = primary.hp_state["ready"]
        self.recorded_identities["S"] = primary_ready["supervisor"]
        self.recorded_identities["C"] = primary.hp_state["controller"]["process"]
        control_child = self.find_control_child(int(self.recorded_identities["C"]["pid"]))
        self.recorded_identities["K"] = (
            {"pid": control_child["pid"], "start": control_child["start"]} if control_child else None)

        def expected_old_helper():
            value = self.inspect_helper_state(primary, primary.store_path, f"h-wait-{time.time_ns()}", save=False)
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
        h_identity = {"pid": h_info["helper"]["process"]["pid"],
                      "start": h_info["helper"]["process"]["start"]}
        self.recorded_identities["H"] = h_identity
        h_argv = h_info["process"]["argv"]
        self.establish_secondary(old_source)

        pending_files = []
        for run_dir in sorted((primary.store_path / "runs").iterdir()):
            if not run_dir.is_dir():
                continue
            found = [name for name in ("retirement.json", "withdrawn.json", "result.json",
                                       "failure.json", "stop.json", "stop-result.json")
                     if (run_dir / name).exists()]
            if found:
                pending_files.append({"run": run_dir.name, "files": found})
        if pending_files:
            raise SetupError(f"primary established run has unexpected terminal/retirement record: {pending_files}")

        before_nonce = f"before-after-start-{self.run_id}"
        before_roundtrip = self.roundtrip(primary, origin, primary_fixture, before_nonce, "roundtrip-before")
        m_shell = self.make_m_shell(primary, origin)

        primary_pre = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "primary-pre-final")
        if not all(primary_pre[role]["live"] for role in ("helper", "supervisor", "original", "client")):
            raise SetupError("primary pre-restart preserved process set not all live")
        if not primary_pre.get("control_child"):
            raise SetupError("primary established control child missing")
        control_env_pre = self.control_environment_check(self.recorded_identities, "pre")
        state_root = Path(primary.store_path)
        state_root_info = state_root.stat()
        preamble = {
            "time_ns": time.time_ns(),
            "h_identity": h_identity, "h_live": proc_alive(h_identity),
            "helper_inspection": h_info,
            "selected_helper_processes": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "helper_start_lock": (lock_owners(primary.store_path / "helper-start.lock")
                                  if (primary.store_path / "helper-start.lock").exists() else {"exists": False, "held": [], "waiting": []}),
            "acquisition_path": str(primary.store_path / "helper-acquisition.json"),
            "acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "acquisition": read_json(primary.store_path / "helper-acquisition.json"),
            "helper_record": read_json(primary.store_path / "helper.json"),
            "pending_terminal_or_retirement": pending_files,
            "run_files": {p.name: sorted(x.name for x in p.iterdir()) for p in sorted((primary.store_path / "runs").iterdir()) if p.is_dir()},
            "control_env_pre": control_env_pre,
            "state_root_stat": {"path": str(state_root), "mode": oct(state_root_info.st_mode & 0o777),
                                "uid": state_root_info.st_uid},
        }
        if (not preamble["h_live"] or not h_info["helper_live"]
                or not h_info["lifetime_lock"].get("held") or preamble["acquisition"]):
            raise SetupError(f"live-helper precondition not established: {preamble}")
        self.save("readiness-precondition.json", preamble)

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
            "state_root_stat": preamble["state_root_stat"],
            "deployment": str(old_primary),
            "helper": h_info, "helper_argv": h_argv, "helper_start_wall": start_wall(h_identity),
            "precondition": preamble,
            "origin": {"workspace_id": origin.workspace_id, "tab_id": origin.tab_id,
                       "pane_id": origin.pane_id, "terminal_id": origin.terminal_id, "label": origin.label},
            "restart_shell": {"tab_id": m_shell["tab_id"], "pane_id": m_shell["pane_id"],
                              "terminal_id": m_shell["terminal_id"]},
            "run_id": primary.hp_state["run"]["id"], "run": primary.hp_state["run"],
            "run_record": primary.hp_state,
            "fixture_startup": fixture_start["startup"],
            "before_roundtrip": before_roundtrip,
            "processes": primary_pre,
            "counter": read_json(primary.store_path / "counter.json"),
            "control_env_pre": control_env_pre,
        }
        self.save("primary-pre.json", pre_state)
        self.save("primary-state-pre.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H")}))

        update_start_wall = time.time()
        update_start_ns = time.time_ns()
        install_candidate(self.repo, old_primary)
        update_end_ns = time.time_ns()
        self.deployments["primary_updated"] = manifest(old_primary)
        atomic_json(self.capture / "deployment-updated.json", self.deployments["primary_updated"])
        if not (old_primary / ".local" / "share" / "hp" / "hp_lib" / "helper.py").is_file():
            raise SetupError("updated deployment lacks helper.py")
        if self.deployments["primary_updated"]["files"] == self.deployments["primary_old"]["files"]:
            raise SetupError("deployment update did not change package source")
        source_updated = helper_source_hash(old_primary)
        source_repo = helper_source_hash(self.repo)
        self.save("source-hashes.json", {
            "repo": source_repo, "deployment_updated": source_updated,
            "deployment_matches_repo": source_repo.get("sha256") == source_updated.get("sha256"),
        })
        self.log(f"updated deployment {old_primary} start={update_start_wall} end_ns={update_end_ns}")
        self.start_watcher(primary, primary.store_path, h_identity)

        gate_dir = self.capture / "cancel-after-start-gate"
        gate_dir.mkdir(mode=0o700, exist_ok=True)
        shutil.copy2(self.repo / "tests" / "hp" / "helper_restart_cancel_after_start_gate" / "sitecustomize.py",
                     gate_dir / "sitecustomize.py")
        marker_path = gate_dir / "cancel-marker.json"
        pidfile = gate_dir / "restart.pid"
        signal_log = gate_dir / "signal-log.ndjson"
        wrapper = gate_dir / "restart-wrapper.sh"
        restart_stdout = self.primary_capture / "restart.stdout"
        restart_stderr = self.primary_capture / "restart.stderr"
        restart_status = self.primary_capture / "restart.status"
        for path in (marker_path, pidfile, signal_log, restart_stdout, restart_stderr, restart_status):
            path.unlink(missing_ok=True)
        launcher = old_primary / ".local" / "bin" / "hp"
        deployed_share = old_primary / ".local" / "share" / "hp"
        pythonpath = f"{gate_dir}:{deployed_share}"
        wrapper.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$$\" > {shlex.quote(str(pidfile))}\n"
            "exec env "
            f"PYTHONPATH={shlex.quote(pythonpath)} "
            f"XDG_RUNTIME_DIR={shlex.quote(str(primary.private / 'runtime'))} "
            f"HERDR_SOCKET_PATH={shlex.quote(self.proxy_socket)} "
            f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
            f"HP_HELPER_RESTART_AFTER_START_GATE={shlex.quote(str(marker_path))} "
            f"HP_HELPER_RESTART_AFTER_START_SOCKET={shlex.quote(self.proxy_socket)} "
            f"HP_HELPER_RESTART_AFTER_START_STATE_PARENT={shlex.quote(str(primary.store_path.parent))} "
            f"HP_HELPER_RESTART_AFTER_START_PIDFILE={shlex.quote(str(pidfile))} "
            f"HP_HELPER_RESTART_AFTER_START_LAUNCHER={shlex.quote(str(launcher))} "
            f"HP_HELPER_RESTART_AFTER_START_SIGNAL_LOG={shlex.quote(str(signal_log))} "
            f"{shlex.quote(str(launcher))} helper restart\n",
            encoding="utf-8")
        wrapper.chmod(0o700)
        first_command = (
            f"cd {shlex.quote(str(self.repo))} && /bin/sh {shlex.quote(str(wrapper))} "
            f"> {shlex.quote(str(restart_stdout))} 2> {shlex.quote(str(restart_stderr))} < /dev/null; "
            f"printf '%s\\n' $? > {shlex.quote(str(restart_status))}"
        )
        self.save("restart-command.txt", first_command + "\n")
        first_start_ns = time.time_ns()
        primary.session_command("restart-command-text", ["pane", "send-text", m_shell["pane_id"], first_command], allow_failure=False)
        primary.session_command("restart-command-enter", ["pane", "send-keys", m_shell["pane_id"], "enter"], allow_failure=False)

        marker = self.wait_for_marker(marker_path)
        marker_time_ns = time.time_ns()
        self.save("cancel-marker.json", marker)
        r_identity = marker.get("process") or {}
        r_pid = int(r_identity["pid"])
        self.recorded_identities["R"] = r_identity

        def proxy_holding():
            state = read_json(self.proxy_capture / "proxy-state.json") or {}
            held_list = state.get("held_responses") or []
            active = [x for x in held_list if x.get("status") == "holding"]
            target = state.get("target_helper") or {}
            ack = state.get("subscription_acknowledged") or {}
            if (active and target.get("identity")
                    and ack.get("peer", {}).get("identity") == target.get("identity")):
                return {"state": state, "active": active, "target": target}
            return None
        first_hold = self.wait_until("real J subscription then held real pane.list response", proxy_holding)
        hold_time_ns = time.time_ns()
        j_identity = first_hold["target"]["identity"]
        if not proc_alive(j_identity) or j_identity == h_identity:
            raise SetupError("replacement J identity not live/distinct during hold")
        self.recorded_identities["J"] = j_identity

        attempt_path = Path(marker["attempt_path"])
        marker_attempt = read_json(attempt_path)
        if not marker_attempt or (marker_attempt.get("new") or {}).get("process") != j_identity:
            raise SetupError(f"marker/attempt J identity mismatch: {marker_attempt}")
        if any(item.get("peer", {}).get("identity") != j_identity for item in first_hold["active"]):
            raise SetupError("held real pane.list response is not from exact J")
        if (first_hold["state"].get("subscription_acknowledged") or {}).get("peer", {}).get("identity") != j_identity:
            raise SetupError("proxy subscription acknowledgment is not from exact J")

        marker_acq = read_json(primary.store_path / "helper-acquisition.json")
        marker_start_lock = lock_owners(primary.store_path / "helper-start.lock")
        marker_signals = read_json_lines(signal_log)
        marker_process = process_info(r_pid)
        marker_helpers = self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent)
        marker_helper_state = self.inspect_helper_state(primary, primary.store_path, "marker-helper")
        ready_at_marker = read_json(primary.store_path / "helper-ready.json")
        ready_matches = bool(ready_at_marker and ready_at_marker.get("process") == j_identity
                             and ready_at_marker.get("attempt_id") == marker_attempt.get("attempt_id")
                             and ready_at_marker.get("initial_pass_completed"))
        marker_observation = {
            "observed_ns": marker_time_ns,
            "hold_observed_ns": hold_time_ns,
            "marker": marker,
            "r_process": marker_process,
            "r_environ_keys": env_keys(r_pid),
            "attempt_at_marker": marker_attempt,
            "acquisition": marker_acq,
            "acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "helper_start_lock": marker_start_lock,
            "signal_events": marker_signals,
            "signal_calls": [item for item in marker_signals if item.get("event") == "pidfd-send-signal"],
            "spawn_events": [item for item in marker_signals if item.get("event") == "subprocess-popen"],
            "kills": [item for item in marker_signals if item.get("event") == "os-kill"],
            "helpers": marker_helpers,
            "helper_state": marker_helper_state,
            "proxy_state": first_hold["state"],
            "held_responses": first_hold["state"].get("held_responses", []),
            "j_identity": j_identity,
            "j_process": process_info(int(j_identity["pid"])),
            "h_live": proc_alive(h_identity),
            "ready": ready_at_marker,
            "ready_matches_j_attempt": ready_matches,
            "command_status_absent": not restart_status.exists(),
            "command_stdout": restart_stdout.read_text(errors="replace") if restart_stdout.exists() else "",
            "command_stderr": restart_stderr.read_text(errors="replace") if restart_stderr.exists() else "",
        }
        self.save("marker-observation.json", marker_observation)

        allowed_stages = {"created", "cleanup-check", "verify", "verified", "stop-requested",
                          "stop-escalation", "old-absent", "start", "readiness"}
        marker_stage = marker.get("attempt_stage")
        marker_transitions = [item.get("stage") for item in (marker.get("attempt_transitions") or [])]
        marker_signal_calls = marker_observation["signal_calls"]
        signal_targets = [(item.get("target") or {}).get("pid") for item in marker_signal_calls]
        signal_values = [item.get("signal") for item in marker_signal_calls]
        if (not marker_process or str(marker_process.get("start")) != str(r_identity.get("start"))
                or marker.get("socket") != self.proxy_socket
                or marker.get("state_parent") != str(primary.store_path.parent)
                or marker.get("store_identity") != (
                    f"{os.path.realpath(self.proxy_socket)}:{socket_identity(self.proxy_socket)['dev']}:{socket_identity(self.proxy_socket)['ino']}")
                or marker.get("after_start") is not True
                or marker_stage != "readiness" or marker.get("attempt_status") != "running"
                or (marker.get("old") or {}).get("process") != h_identity
                or (marker.get("old") or {}).get("disposition") != "absent"
                or (marker.get("new") or {}).get("process") != j_identity
                or (marker.get("new") or {}).get("disposition") != "live"
                or marker_transitions.count("stop-requested") != 1
                or marker_transitions.count("old-absent") != 1
                or marker_transitions.count("start") != 1
                or marker_transitions[-1] != "readiness"
                or marker_transitions.index("stop-requested") >= marker_transitions.index("old-absent")
                or marker_transitions.index("old-absent") >= marker_transitions.index("start")
                or marker_transitions.index("start") >= marker_transitions.index("readiness")
                or any(stage not in allowed_stages for stage in marker_transitions)
                or not marker_acq or marker_acq.get("kind") != "restart"
                or marker_acq.get("process") != r_identity
                or marker_acq.get("attempt_id") != marker.get("attempt_id")
                or not marker_start_lock.get("held")
                or [item.get("pid") for item in marker_start_lock.get("held", [])] != [r_pid]
                or marker_start_lock.get("waiting")
                or not marker_signal_calls
                or any(target != h_identity.get("pid") for target in signal_targets)
                or any(sig not in (signal.SIGTERM, signal.SIGKILL) for sig in signal_values)
                or signal.SIGTERM not in signal_values
                or len(marker_observation["spawn_events"]) != 1
                or marker_observation["kills"]
                or [{"pid": x["pid"], "start": x["start"]} for x in marker_helpers] != [j_identity]
                or not marker_helper_state["helper_live"]
                or marker_helper_state["helper"]["process"] != j_identity
                or not marker_helper_state["lifetime_lock"].get("held")
                or [x.get("pid") for x in marker_helper_state["lifetime_lock"]["held"]] != [j_identity["pid"]]
                or marker_helper_state["lifetime_lock"].get("waiting")
                or not marker_helper_state["fd_has_lock"]
                or proc_alive(h_identity)
                or ready_matches
                or not marker_observation["j_process"] or not marker_observation["j_process"].get("live")
                or marker_observation["j_process"].get("start") != str(j_identity["start"])):
            raise SetupError(f"post-start cancellation boundary not established: {marker_observation}")

        current = process_info(r_pid)
        if not current or str(current.get("start")) != str(r_identity.get("start")):
            raise SetupError("verified restart process identity changed before SIGINT")
        send_ns = time.time_ns()
        os.kill(r_pid, signal.SIGINT)
        sender = identity(os.getpid())
        self.save("signal-send.json", {
            "time_ns": send_ns, "sender": sender, "target": r_identity,
            "signal": int(signal.SIGINT), "method": "os.kill(pid, SIGINT)", "return": "sent",
        })

        def status_ready():
            text = restart_status.read_text().strip() if restart_status.exists() else ""
            return text if text else None
        status_value = self.wait_until("cancelled restart command status", status_ready)
        command_end_ns = time.time_ns()
        stdout = restart_stdout.read_text(encoding="utf-8", errors="replace") if restart_stdout.exists() else ""
        stderr = restart_stderr.read_text(encoding="utf-8", errors="replace") if restart_stderr.exists() else ""
        self.save("cancellation.json", {
            "command": first_command, "start_ns": first_start_ns, "marker_observed_ns": marker_time_ns,
            "hold_observed_ns": hold_time_ns, "signal_send_ns": send_ns,
            "status_time_ns": command_end_ns, "shell_status": status_value,
            "stdout": stdout, "stderr": stderr,
        })

        immediate = read_json(attempt_path) if attempt_path.exists() else None
        immediate_bytes = attempt_path.read_bytes() if attempt_path.exists() else b""
        immediate_hash = hashlib.sha256(immediate_bytes).hexdigest() if immediate_bytes else None
        path_disclosure = {}
        if immediate:
            for key, value in (immediate.get("paths") or {}).items():
                path = Path(value)
                try:
                    info = path.stat()
                    path_disclosure[key] = {"path": value, "exists": True, "is_file": path.is_file(),
                                            "mode": oct(info.st_mode & 0o777), "uid": info.st_uid,
                                            "size": info.st_size}
                except OSError:
                    path_disclosure[key] = {"path": value, "exists": False, "is_file": False,
                                            "mode": None, "uid": None, "size": None}
        self.save("path-disclosure.json", path_disclosure)
        self.save("attempt-immediate.json", {
            "path": str(attempt_path), "exists": attempt_path.exists(),
            "sha256": immediate_hash, "size": len(immediate_bytes), "attempt": immediate,
            "mtime_ns": attempt_path.stat().st_mtime_ns if attempt_path.exists() else None,
            "mode": oct(attempt_path.stat().st_mode & 0o777) if attempt_path.exists() else None,
            "uid": attempt_path.stat().st_uid if attempt_path.exists() else None,
            "dir_mode": oct(attempt_path.parent.stat().st_mode & 0o777) if attempt_path.parent.exists() else None,
            "dir_uid": attempt_path.parent.stat().st_uid if attempt_path.parent.exists() else None,
            "commands_mode": oct(attempt_path.parent.parent.stat().st_mode & 0o777) if attempt_path.parent.parent.exists() else None,
            "commands_uid": attempt_path.parent.parent.stat().st_uid if attempt_path.parent.parent.exists() else None,
        })

        immediate_helper_state = self.inspect_helper_state(primary, primary.store_path, "post-cancel-helper-1")
        immediate_helpers = self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent)
        immediate_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "post-cancel-1")
        immediate_state = fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J")})
        after_nonce = f"after-cancel-{self.run_id}"
        after_roundtrip = self.roundtrip(primary, origin, primary_fixture, after_nonce, "roundtrip-after-cancel")
        time.sleep(1.1)
        second_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "post-cancel-2")
        second_helper_state = self.inspect_helper_state(primary, primary.store_path, "post-cancel-helper-2")
        second_helpers = self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent)
        second_state = fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J")})
        second_bytes = attempt_path.read_bytes() if attempt_path.exists() else b""
        second_hash = hashlib.sha256(second_bytes).hexdigest() if second_bytes else None
        acquisition_after = read_json(primary.store_path / "helper-acquisition.json")
        start_lock_after = lock_owners(primary.store_path / "helper-start.lock")
        gate_env_post_cancel = self.control_environment_check(self.recorded_identities, "post-cancel")
        r_after = process_info(r_pid)
        proxy_state_after = read_json(self.proxy_capture / "proxy-state.json")
        ready_after = read_json(primary.store_path / "helper-ready.json")
        self.save("post-cancel-window.json", {
            "r_process": r_after,
            "attempt_hash_before_window": immediate_hash,
            "attempt_hash_after_window": second_hash,
            "attempt_unchanged": bool(immediate_hash and immediate_hash == second_hash),
            "immediate_helper_state": immediate_helper_state,
            "immediate_helpers": immediate_helpers,
            "immediate_processes": immediate_processes,
            "immediate_state": immediate_state,
            "second_helper_state": second_helper_state,
            "second_helpers": second_helpers,
            "second_processes": second_processes,
            "second_state": second_state,
            "acquisition_after": acquisition_after,
            "acquisition_after_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "helper_start_lock_after": start_lock_after,
            "after_roundtrip": after_roundtrip,
            "gate_env_post_cancel": gate_env_post_cancel,
            "proxy_state_after": proxy_state_after,
            "ready_after": ready_after,
            "counter_after": read_json(primary.store_path / "counter.json"),
            "signal_send": read_json(self.capture / "signal-send.json"),
        })

        proxy_state_before_release = read_json(self.proxy_capture / "proxy-state.json")
        ready_before_release = read_json(primary.store_path / "helper-ready.json")
        if ready_before_release and ready_before_release.get("process") == j_identity:
            raise SetupError("replacement ready before release despite held pane.list")
        attempt_before_release = read_json(attempt_path) if attempt_path.exists() else None
        failure_before_release = {
            "time_ns": time.time_ns(), "j_identity": j_identity,
            "j_process": process_info(int(j_identity["pid"])), "j_live": proc_alive(j_identity),
            "h_live": proc_alive(h_identity),
            "attempt_path": str(attempt_path) if attempt_path else None, "attempt": attempt_before_release,
            "held_responses": (proxy_state_before_release or {}).get("held_responses", []),
            "proxy_state": proxy_state_before_release,
            "ready": ready_before_release,
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "helper": self.inspect_helper_state(primary, primary.store_path, "failure-before-release-helper"),
            "shell_status": status_value,
        }
        self.save("failure-before-release.json", failure_before_release)

        attempt_hash_before_release = None
        if attempt_path.exists():
            attempt_hash_before_release = hashlib.sha256(attempt_path.read_bytes()).hexdigest()
        release = {"time_ns": time.time_ns(), "reason": "interrupted readiness captured; release real held responses unchanged"}
        atomic_json(self.proxy_capture / "proxy-release.json", release)
        self.save("release.json", release)

        def release_observed():
            state = read_json(self.proxy_capture / "proxy-state.json") or {}
            held_list = state.get("held_responses") or []
            if state.get("release_observed_ns") and held_list and all(x.get("status") != "holding" for x in held_list):
                return {"state": state, "held_responses": held_list}
            return None
        released = self.wait_until("proxy released real responses", release_observed)
        expected_server = (f"{os.path.realpath(self.proxy_socket)}:"
                           f"{socket_identity(self.proxy_socket)['dev']}:{socket_identity(self.proxy_socket)['ino']}")

        def matching_ready():
            ready = read_json(primary.store_path / "helper-ready.json")
            attempt_now = read_json(attempt_path) if attempt_path else None
            if (ready and ready.get("process") == j_identity
                    and ready.get("attempt_id") == marker_attempt.get("attempt_id")
                    and ready.get("server") == expected_server
                    and ready.get("subscription_acknowledged") and ready.get("initial_pass_completed")
                    and proc_alive(j_identity)):
                return {"ready": ready, "attempt": attempt_now, "time_ns": time.time_ns()}
            return None
        late_ready = matching_ready()
        if late_ready is None:
            try:
                late_ready = self.wait_until("delayed same J late readiness after release", matching_ready, timeout=20.0)
            except SetupError:
                late_ready = None
        time.sleep(1.1)
        attempt_hash_after_release = None
        attempt_after = read_json(attempt_path) if attempt_path else None
        if attempt_path and attempt_path.exists():
            attempt_hash_after_release = hashlib.sha256(attempt_path.read_bytes()).hexdigest()
        all_attempt_paths = sorted((primary.store_path / "helper-commands").glob("*/attempt.json"))
        new_attempts = [str(p) for p in all_attempt_paths if p.resolve() != attempt_path.resolve()]
        late_window = {
            "time_ns": time.time_ns(), "release": release, "released_proxy_state": released,
            "late_ready_observed": late_ready is not None, "late_ready": late_ready,
            "j_identity": j_identity, "j_process": process_info(int(j_identity["pid"])),
            "j_live": proc_alive(j_identity),
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "attempt_hash_before_release": attempt_hash_before_release,
            "attempt_hash_after_release": attempt_hash_after_release,
            "attempt_after_release": attempt_after,
            "attempt_path": str(attempt_path),
            "all_attempt_paths": [str(p) for p in all_attempt_paths],
            "new_attempts_after_cancelled": new_attempts,
        }
        self.save("late-ready-window.json", late_window)
        self.save("late-ready-state.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J")}))
        late_helper = self.inspect_helper_state(primary, primary.store_path, "late-helper")
        late_post = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "late-post")
        self.save("late-post.json", late_post)
        self.save("traces.json", {
            "branch": "cancel-after-start", "attempt": attempt_before_release,
            "attempt_path": str(attempt_path), "attempt_stat": self.save_attempt_stat(attempt_path),
            "diag_paths": self.diag_paths(attempt_before_release),
            "helper_post": immediate_helper_state, "helper_late": late_helper,
            "selected_helper_processes": immediate_helpers,
            "selected_helper_processes_final": late_window["selected_helpers"],
            "acquisition_post_final": {"path": str(primary.store_path / "helper-acquisition.json"),
                                       "exists": (primary.store_path / "helper-acquisition.json").exists(),
                                       "value": read_json(primary.store_path / "helper-acquisition.json")},
            "proxy_state": read_json(self.proxy_capture / "proxy-state.json"),
            "late_ready_window": late_window,
        })
        self.stages.update({
            "branch": "cancel-after-start", "command_status": status_value,
            "update_start_wall": update_start_wall, "update_start_ns": update_start_ns,
            "update_end_ns": update_end_ns, "after_roundtrip": after_roundtrip,
            "late_ready_observed": late_ready is not None,
        })
        self.capture_secondary_post()
        self.save("scenario.json", {
            "ok": True, "branch": "cancel-after-start", "run_id": self.run_id,
            "deployments": self.deployments, "stages": self.stages,
            "identities": self.recorded_identities,
        })

    def save_attempt_stat(self, attempt_path: Path):
        if not attempt_path.exists():
            return None
        info = attempt_path.stat()
        dir_info = attempt_path.parent.stat()
        commands_info = attempt_path.parent.parent.stat()
        return {
            "path": str(attempt_path), "exists": True,
            "file_mode": oct(info.st_mode & 0o777), "uid": info.st_uid,
            "dir_mode": oct(dir_info.st_mode & 0o777), "dir_uid": dir_info.st_uid,
            "commands_mode": oct(commands_info.st_mode & 0o777),
            "commands_uid": commands_info.st_uid,
        }

    def diag_paths(self, attempt):
        result = {}
        for key, value in (attempt.get("paths") or {}).items() if attempt else []:
            path = Path(value)
            try:
                info = path.stat()
                result[key] = {"path": value, "exists": True, "is_file": path.is_file(),
                               "mode": oct(info.st_mode & 0o777), "size": info.st_size,
                               "uid": info.st_uid}
            except OSError:
                result[key] = {"path": value, "exists": False, "is_file": False,
                               "mode": None, "size": None, "uid": None}
        return result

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
        print(f"HELPER_RESTART_CANCEL_AFTER_START_ERROR: {driver.error}", file=sys.stderr)
        driver.save("scenario.json", {
            "ok": False, "branch": "cancel-after-start", "error": driver.error, "run_id": driver.run_id,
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
