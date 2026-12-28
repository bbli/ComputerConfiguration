#!/usr/bin/env python3
"""Real owned HELPER-RESTART-BUSY scenario using actual public restart processes.

A single old-deployment runtime establishes an original agent/client. After the
deployment is updated, real public restart A stops old helper H and starts real
replacement J while a transparent target-only proxy holds J's real pane.list
response. A therefore owns the kernel helper-start lock and remains waiting at
readiness with J live-but-unready. A second independent public restart B starts
under a passive B-only gate. B must fail busy without process-control/spawn
actions or changes to A/J/runtime. After B returns, the proxy releases the real
response and the same J/A must finish normally; the original/client remains
interactive throughout.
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

from tests.hp.helper_restart_cancel_after_start_driver import (  # noqa: E402
    CONTROL_KEYS as CANCEL_CONTROL_KEYS,
    Driver as CancelDriver,
    env_keys,
    helper_source_hash,
    read_json_lines,
)
from tests.hp.helper_restart_dead_driver import (  # noqa: E402
    HelperRuntime,
    atomic_json,
    fd_contains,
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
from tests.hp.place_a_support import Deadline, SetupError, _live_process  # noqa: E402

BUSY_CONTROL_KEYS = tuple(dict.fromkeys(CANCEL_CONTROL_KEYS + (
    "HP_HELPER_RESTART_BUSY_GATE_LOG",
    "HP_HELPER_RESTART_BUSY_GATE_PIDFILE",
    "HP_HELPER_RESTART_BUSY_GATE_LAUNCHER",
    "HP_HELPER_RESTART_BUSY_GATE_SOCKET",
    "HP_HELPER_RESTART_BUSY_GATE_STATE_PARENT",
)))


class Driver(CancelDriver):
    def __init__(self, args: argparse.Namespace):
        super().__init__(args)
        self.branch = "busy"

    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HELPER_RESTART_BUSY: {time.time():.6f} {message}\n")

    def cleanup(self) -> None:
        super().cleanup()
        for role in ("RA", "RB"):
            if self.recorded_identities.get(role):
                self.extra_cleanup[role] = self.cleanup_exact_identity(
                    role, self.recorded_identities.get(role))
        self.save("cleanup.json", self.extra_cleanup)

    def control_environment_check(self, identities: dict[str, Any], tag: str) -> dict[str, Any]:
        records = []
        for role in ("H", "J", "S", "A", "C", "K", "RA", "RB"):
            value = identities.get(role)
            if not value or not value.get("pid"):
                records.append({"role": role, "pid": None, "present": [], "available": False})
                continue
            pid = int(value["pid"])
            keys = env_keys(pid)
            records.append({"role": role, "pid": pid, "available": bool(keys),
                            "present": [key for key in BUSY_CONTROL_KEYS if key in keys]})
        for pid in self.scan_session_herdr_processes():
            keys = env_keys(pid)
            records.append({"role": "herdr", "pid": pid, "available": bool(keys),
                            "present": [key for key in BUSY_CONTROL_KEYS if key in keys]})
        result = {"time_ns": time.time_ns(), "keys": list(BUSY_CONTROL_KEYS),
                  "records": records,
                  "all_absent": all(not item["present"] for item in records)}
        self.save(f"control-env-{tag}.json", result)
        return result

    def path_disclosure(self, attempt: dict[str, Any] | None) -> dict[str, Any]:
        result = {}
        for key, value in ((attempt or {}).get("paths") or {}).items():
            path = Path(value)
            try:
                info = path.stat()
                result[key] = {"path": value, "exists": True, "is_file": path.is_file(),
                               "mode": oct(info.st_mode & 0o777), "uid": info.st_uid,
                               "size": info.st_size}
            except OSError:
                result[key] = {"path": value, "exists": False, "is_file": False,
                               "mode": None, "uid": None, "size": None}
        return result

    def make_restart_shell(self, primary: HelperRuntime, origin, label: str, tag: str) -> dict[str, Any]:
        create = primary.session_command(f"{tag}-create", [
            "tab", "create", "--workspace", origin.workspace_id, "--cwd", str(self.repo),
            "--label", label, "--no-focus",
        ], allow_failure=False)
        created = json.loads(create.stdout).get("result", {})
        tab = created["tab"]
        root_pane = created["root_pane"]
        pane_id = root_pane["pane_id"] if isinstance(root_pane, dict) else root_pane
        info = json.loads(primary.session_command(f"{tag}-pane", ["pane", "get", pane_id], allow_failure=False).stdout)
        terminal_id = (info.get("result", {}).get("pane") or info.get("result") or info)["terminal_id"]
        counter = [0]

        def shell_ready():
            counter[0] += 1
            return primary._process_info(f"{tag}-shell-{counter[0]}", pane_id).get("shell_pid")
        self.wait_until(f"{tag} shell ready", shell_ready)
        marker = f"HELPER_BUSY_{tag.upper()}_READY"
        primary.session_command(f"{tag}-ready-text", ["pane", "send-text", pane_id, f"echo {marker}"], allow_failure=False)
        primary.session_command(f"{tag}-ready-enter", ["pane", "send-keys", pane_id, "enter"], allow_failure=False)
        read_counter = [0]

        def rendered():
            read_counter[0] += 1
            return marker in primary.pane_read(f"{tag}-ready-read-{read_counter[0]}", pane_id)[1]
        self.wait_until(f"{tag} rendered prompt", rendered)
        return {"tab_id": tab["tab_id"], "pane_id": pane_id, "terminal_id": terminal_id}

    def run(self) -> None:
        old_source = self.repo / "tests" / "hp" / "helper_restart_old_hp"
        old_primary = self.capture / "deployment-primary"
        install_tree(old_source, old_primary)
        self.deployments = {"primary_old": manifest(old_primary),
                            "old_source_snapshot": str(old_source)}
        atomic_json(self.capture / "deployment-old.json", self.deployments)
        self.log("old deployment prepared")

        primary = HelperRuntime(self.repo, self.primary_capture)
        primary.hp_bin = str(old_primary / ".local" / "bin" / "hp")
        self.primary = primary
        primary.start_server()
        origin = primary.create_origin(f"HelperRestartBusy{self.run_id}", "Editor")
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
            raise SetupError(f"primary established run has unexpected record: {pending_files}")

        before_nonce = f"before-busy-{self.run_id}"
        before_roundtrip = self.roundtrip(primary, origin, primary_fixture, before_nonce, "roundtrip-before")
        a_shell = self.make_restart_shell(primary, origin, "RestartShellA", "a-shell")
        b_shell = self.make_restart_shell(primary, origin, "RestartShellB", "b-shell")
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
            "restart_shell": {"tab_id": a_shell["tab_id"], "pane_id": a_shell["pane_id"],
                              "terminal_id": a_shell["terminal_id"]},
            "busy_restart_shell": {"tab_id": b_shell["tab_id"], "pane_id": b_shell["pane_id"],
                                   "terminal_id": b_shell["terminal_id"]},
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

        install_candidate(self.repo, old_primary)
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
        self.start_watcher(primary, primary.store_path, h_identity)

        launcher = old_primary / ".local" / "bin" / "hp"
        deployed_share = old_primary / ".local" / "share" / "hp"
        runtime_dir = str(primary.private / "runtime")
        a_wrapper = self.capture / "restart-a-wrapper.sh"
        a_pidfile = self.capture / "restart-a.pid"
        a_stdout = self.primary_capture / "restart-a.stdout"
        a_stderr = self.primary_capture / "restart-a.stderr"
        a_status = self.primary_capture / "restart-a.status"
        b_wrapper = self.capture / "restart-b-wrapper.sh"
        b_pidfile = self.capture / "restart-b.pid"
        b_stdout = self.primary_capture / "restart-b.stdout"
        b_stderr = self.primary_capture / "restart-b.stderr"
        b_status = self.primary_capture / "restart-b.status"
        gate_dir = self.capture / "busy-gate"
        gate_dir.mkdir(mode=0o700, exist_ok=True)
        shutil.copy2(self.repo / "tests" / "hp" / "helper_restart_busy_gate" / "sitecustomize.py",
                     gate_dir / "sitecustomize.py")
        gate_log = gate_dir / "signal-log.ndjson"
        for path in (a_pidfile, a_stdout, a_stderr, a_status, b_pidfile, b_stdout,
                     b_stderr, b_status, gate_log):
            path.unlink(missing_ok=True)

        a_wrapper.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$$\" > {shlex.quote(str(a_pidfile))}\n"
            "exec env "
            f"XDG_RUNTIME_DIR={shlex.quote(runtime_dir)} "
            f"HERDR_SOCKET_PATH={shlex.quote(self.proxy_socket)} "
            f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
            f"{shlex.quote(str(launcher))} helper restart\n", encoding="utf-8")
        a_wrapper.chmod(0o700)
        b_pythonpath = f"{gate_dir}:{deployed_share}"
        b_wrapper.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$$\" > {shlex.quote(str(b_pidfile))}\n"
            "exec env "
            f"PYTHONPATH={shlex.quote(b_pythonpath)} "
            f"XDG_RUNTIME_DIR={shlex.quote(runtime_dir)} "
            f"HERDR_SOCKET_PATH={shlex.quote(self.proxy_socket)} "
            f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
            f"HP_HELPER_RESTART_BUSY_GATE_LOG={shlex.quote(str(gate_log))} "
            f"HP_HELPER_RESTART_BUSY_GATE_PIDFILE={shlex.quote(str(b_pidfile))} "
            f"HP_HELPER_RESTART_BUSY_GATE_LAUNCHER={shlex.quote(str(launcher))} "
            f"HP_HELPER_RESTART_BUSY_GATE_SOCKET={shlex.quote(self.proxy_socket)} "
            f"HP_HELPER_RESTART_BUSY_GATE_STATE_PARENT={shlex.quote(str(primary.store_path.parent))} "
            f"{shlex.quote(str(launcher))} helper restart\n", encoding="utf-8")
        b_wrapper.chmod(0o700)

        a_command = (
            f"cd {shlex.quote(str(self.repo))} && /bin/sh {shlex.quote(str(a_wrapper))} "
            f"> {shlex.quote(str(a_stdout))} 2> {shlex.quote(str(a_stderr))} < /dev/null; "
            f"printf '%s\\n' $? > {shlex.quote(str(a_status))}")
        b_command = (
            f"cd {shlex.quote(str(self.repo))} && /bin/sh {shlex.quote(str(b_wrapper))} "
            f"> {shlex.quote(str(b_stdout))} 2> {shlex.quote(str(b_stderr))} < /dev/null; "
            f"printf '%s\\n' $? > {shlex.quote(str(b_status))}")
        self.save("restart-a-command.txt", a_command + "\n")
        self.save("restart-b-command.txt", b_command + "\n")
        a_start_ns = time.time_ns()
        primary.session_command("restart-a-text", ["pane", "send-text", a_shell["pane_id"], a_command], allow_failure=False)
        primary.session_command("restart-a-enter", ["pane", "send-keys", a_shell["pane_id"], "enter"], allow_failure=False)

        def a_pid_ready():
            try:
                return int(a_pidfile.read_text().strip())
            except (OSError, ValueError):
                return None
        a_pid = self.wait_until("restart A pid publication", a_pid_ready)
        ra_identity = identity(a_pid)
        self.recorded_identities["RA"] = ra_identity

        def overlap_ready():
            acq = read_json(primary.store_path / "helper-acquisition.json")
            if not acq or acq.get("kind") != "restart" or acq.get("process") != ra_identity:
                return None
            lock = lock_owners(primary.store_path / "helper-start.lock")
            if [x.get("pid") for x in lock.get("held", [])] != [a_pid] or lock.get("waiting"):
                return None
            attempt_path = Path(acq.get("attempt_path") or "")
            attempt = read_json(attempt_path)
            j_identity = ((attempt or {}).get("new") or {}).get("process")
            if (not attempt or attempt.get("process") != ra_identity
                    or attempt.get("status") != "running" or attempt.get("stage") != "readiness"
                    or ((attempt.get("new") or {}).get("disposition")) != "live"
                    or not j_identity or not proc_alive(j_identity)):
                return None
            state = read_json(self.proxy_capture / "proxy-state.json") or {}
            held = [x for x in (state.get("held_responses") or []) if x.get("status") == "holding"]
            ack = state.get("subscription_acknowledged") or {}
            target = state.get("target_helper") or {}
            if (target.get("identity") != j_identity or ack.get("peer", {}).get("identity") != j_identity
                    or not held or any(x.get("peer", {}).get("identity") != j_identity
                                       or x.get("forwarded_to_client") is not False for x in held)):
                return None
            helper_state = self.inspect_helper_state(primary, primary.store_path, "overlap-helper-check", save=False)
            if (not helper_state["helper_live"] or helper_state["helper"]["process"] != j_identity
                    or [x.get("pid") for x in helper_state["lifetime_lock"].get("held", [])] != [j_identity["pid"]]
                    or helper_state["lifetime_lock"].get("waiting")
                    or not helper_state["fd_has_lock"] or proc_alive(h_identity)):
                return None
            ready = read_json(primary.store_path / "helper-ready.json")
            if ready and ready.get("process") == j_identity:
                return None
            return {"acquisition": acq, "attempt_path": str(attempt_path), "attempt": attempt,
                    "j_identity": j_identity, "state": state, "held": held,
                    "helper_state": helper_state, "lock": lock}
        overlap = self.wait_until("A active overlap with live unready J", overlap_ready)
        hold_observed_ns = time.time_ns()
        j_identity = overlap["j_identity"]
        self.recorded_identities["J"] = j_identity
        attempt_path = Path(overlap["attempt_path"])

        pre_b_roundtrip = self.roundtrip(primary, origin, primary_fixture,
                                          f"pre-b-{self.run_id}", "roundtrip-pre-b")
        pre_b_attempt = read_json(attempt_path)
        pre_b_hash = hashlib.sha256(attempt_path.read_bytes()).hexdigest()
        pre_b_acq = read_json(primary.store_path / "helper-acquisition.json")
        pre_b_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "busy-pre")
        pre_b_state = fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J", "RA")})
        pre_b_helper_state = self.inspect_helper_state(primary, primary.store_path, "busy-pre-helper")
        pre_b_ready = read_json(primary.store_path / "helper-ready.json")
        pre_b = {
            "time_ns": time.time_ns(), "hold_observed_ns": hold_observed_ns,
            "a_start_ns": a_start_ns, "a_identity": ra_identity,
            "a_process": process_info(a_pid), "a_environ_keys": env_keys(a_pid),
            "a_attempt_path": str(attempt_path), "a_attempt_hash": pre_b_hash,
            "a_attempt": pre_b_attempt, "acquisition": pre_b_acq,
            "helper_start_lock": lock_owners(primary.store_path / "helper-start.lock"),
            "j_identity": j_identity, "j_process": process_info(int(j_identity["pid"])),
            "h_live": proc_alive(h_identity), "helper_state": pre_b_helper_state,
            "helper_record": read_json(primary.store_path / "helper.json"),
            "ready": pre_b_ready,
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "proxy_state": overlap["state"], "held_responses": overlap["held"],
            "processes": pre_b_processes, "state": pre_b_state,
            "roundtrip": pre_b_roundtrip,
            "attempt_paths": [str(p) for p in sorted((primary.store_path / "helper-commands").glob("*/attempt.json"))],
            "command_a_status_absent": not a_status.exists(),
        }
        if (not pre_b_acq or pre_b_acq.get("process") != ra_identity
                or not pre_b_attempt or pre_b_attempt.get("status") != "running"
                or pre_b_attempt.get("stage") != "readiness"
                or not pre_b_helper_state["helper_live"]
                or pre_b_helper_state["helper"]["process"] != j_identity
                or proc_alive(h_identity) or [p for p in pre_b["attempt_paths"]] != [str(attempt_path)]):
            raise SetupError(f"pre-B overlap boundary not established: {pre_b}")
        self.save("busy-pre.json", pre_b)
        self.save("primary-state-pre-b.json", pre_b_state)

        # Launch independent public restart B while A owns the gate and real J
        # remains held before readiness. Do not release the held response first.
        b_launch_ns = time.time_ns()
        primary.session_command("restart-b-text", ["pane", "send-text", b_shell["pane_id"], b_command], allow_failure=False)
        primary.session_command("restart-b-enter", ["pane", "send-keys", b_shell["pane_id"], "enter"], allow_failure=False)
        def b_status_ready():
            text = b_status.read_text().strip() if b_status.exists() else ""
            return text if text else None
        try:
            b_status_value = self.wait_until("busy B command status", b_status_ready, timeout=30.0)
        except SetupError:
            b_status_value = None
        b_end_ns = time.time_ns()
        b_stdout_text = b_stdout.read_text(encoding="utf-8", errors="replace") if b_stdout.exists() else ""
        b_stderr_text = b_stderr.read_text(encoding="utf-8", errors="replace") if b_stderr.exists() else ""
        gate_events = read_json_lines(gate_log)
        gate_loaded = next((x for x in gate_events if x.get("event") == "gate-loaded"), None)
        if not gate_loaded:
            raise SetupError("B-only passive gate did not load for exact second command")
        rb_identity = gate_loaded["process"]
        self.recorded_identities["RB"] = rb_identity
        attempt_files = sorted((primary.store_path / "helper-commands").glob("*/attempt.json"))
        b_path = None
        b_attempt = None
        for path in attempt_files:
            if path.resolve() == attempt_path.resolve():
                continue
            value = read_json(path)
            if value and value.get("process") == rb_identity:
                b_path = path
                b_attempt = value
                break
        if not b_path:
            raise SetupError(f"B attempt record not found for exact process {rb_identity}")
        b_bytes = b_path.read_bytes()
        b_hash = hashlib.sha256(b_bytes).hexdigest()
        post_b_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "busy-post-b")
        post_b_state = fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J", "RA", "RB")})
        post_b_helper_state = self.inspect_helper_state(primary, primary.store_path, "busy-post-b-helper")
        post_b_ready = read_json(primary.store_path / "helper-ready.json")
        post_b_acq = read_json(primary.store_path / "helper-acquisition.json")
        post_b_lock = lock_owners(primary.store_path / "helper-start.lock")
        post_b_a_bytes = attempt_path.read_bytes()
        post_b_a_hash = hashlib.sha256(post_b_a_bytes).hexdigest()
        post_b_proxy = read_json(self.proxy_capture / "proxy-state.json") or {}
        post_b_held = [x for x in (post_b_proxy.get("held_responses") or [])
                       if x.get("status") == "holding"]
        post_b = {
            "time_ns": time.time_ns(), "b_start_ns": b_launch_ns, "b_end_ns": b_end_ns,
            "b_status_raw": b_status_value, "b_stdout": b_stdout_text, "b_stderr": b_stderr_text,
            "b_identity": rb_identity, "b_process": process_info(int(rb_identity["pid"])),
            "b_attempt_path": str(b_path), "b_attempt_hash": b_hash, "b_attempt": b_attempt,
            "b_path_disclosure": self.path_disclosure(b_attempt),
            "b_attempt_stat": {
                "file_mode": oct(b_path.stat().st_mode & 0o777), "uid": b_path.stat().st_uid,
                "dir_mode": oct(b_path.parent.stat().st_mode & 0o777), "dir_uid": b_path.parent.stat().st_uid,
                "commands_mode": oct(b_path.parent.parent.stat().st_mode & 0o777),
                "commands_uid": b_path.parent.parent.stat().st_uid,
            },
            "gate_events": gate_events,
            "gate_loaded": gate_loaded,
            "a_identity": ra_identity, "a_attempt_hash": post_b_a_hash,
            "a_attempt_unchanged": post_b_a_hash == pre_b_hash,
            "a_attempt": read_json(attempt_path), "a_process": process_info(a_pid),
            "acquisition": post_b_acq, "acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "helper_start_lock": post_b_lock,
            "j_identity": j_identity, "j_process": process_info(int(j_identity["pid"])),
            "h_live": proc_alive(h_identity), "helper_state": post_b_helper_state,
            "helper_record": read_json(primary.store_path / "helper.json"),
            "ready": post_b_ready,
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "proxy_state": post_b_proxy, "held_responses": post_b_held,
            "release_exists": (self.proxy_capture / "proxy-release.json").exists(),
            "attempt_paths": [str(p) for p in attempt_files],
            "command_a_status_absent": not a_status.exists(),
            "processes": post_b_processes, "state": post_b_state,
        }
        self.save("busy-post-b.json", post_b)
        self.save("primary-state-post-b.json", post_b_state)

        # Real interaction must still work while A is held and after B returned.
        after_b_roundtrip = self.roundtrip(primary, origin, primary_fixture,
                                            f"after-b-{self.run_id}", "roundtrip-after-b")
        self.save("post-b-roundtrip.json", after_b_roundtrip)

        # Release the real held response only now; A must complete on same J.
        release_ns = time.time_ns()
        release = {"time_ns": release_ns,
                   "reason": "B busy evidence and interaction captured; release held real responses unchanged"}
        atomic_json(self.proxy_capture / "proxy-release.json", release)
        self.save("release.json", release)
        def released_ready():
            state = read_json(self.proxy_capture / "proxy-state.json") or {}
            held = state.get("held_responses") or []
            if state.get("release_observed_ns") and held and all(x.get("status") != "holding" for x in held):
                return {"state": state, "held_responses": held}
            return None
        released = self.wait_until("real response release observed", released_ready)

        def a_status_ready():
            text = a_status.read_text().strip() if a_status.exists() else ""
            return text if text else None
        try:
            a_status_value = self.wait_until("A completion status", a_status_ready, timeout=30.0)
        except SetupError:
            a_status_value = None
        a_end_ns = time.time_ns()
        a_stdout_text = a_stdout.read_text(encoding="utf-8", errors="replace") if a_stdout.exists() else ""
        a_stderr_text = a_stderr.read_text(encoding="utf-8", errors="replace") if a_stderr.exists() else ""
        final_attempt = read_json(attempt_path)
        final_attempt_hash = hashlib.sha256(attempt_path.read_bytes()).hexdigest() if attempt_path.exists() else None
        # B record must remain immutable and distinct after A succeeds.
        b_hash_after = hashlib.sha256(b_path.read_bytes()).hexdigest() if b_path.exists() else None
        b_after = read_json(b_path) if b_path.exists() else None

        def matching_ready():
            ready = read_json(primary.store_path / "helper-ready.json")
            if (ready and ready.get("process") == j_identity
                    and ready.get("attempt_id") == pre_b_attempt.get("attempt_id")
                    and ready.get("subscription_acknowledged") and ready.get("initial_pass_completed")
                    and proc_alive(j_identity)):
                return ready
            return None
        try:
            final_ready = self.wait_until("same J readiness after release", matching_ready, timeout=20.0)
        except SetupError:
            final_ready = read_json(primary.store_path / "helper-ready.json")
        after_a_roundtrip = self.roundtrip(primary, origin, primary_fixture,
                                            f"after-a-{self.run_id}", "roundtrip-after-a")
        final_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "busy-final")
        final_state = fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J", "RA", "RB")})
        final_helper_state = self.inspect_helper_state(primary, primary.store_path, "busy-final-helper")
        final_acq = read_json(primary.store_path / "helper-acquisition.json")
        final_lock = lock_owners(primary.store_path / "helper-start.lock")
        final = {
            "time_ns": time.time_ns(), "release": release,
            "released_proxy_state": released,
            "a_status_raw": a_status_value, "a_stdout": a_stdout_text, "a_stderr": a_stderr_text,
            "a_end_ns": a_end_ns, "a_identity": ra_identity,
            "a_process": process_info(a_pid), "a_attempt_path": str(attempt_path),
            "a_attempt": final_attempt, "a_attempt_hash": final_attempt_hash,
            "a_pre_attempt_hash": pre_b_hash,
            "b_identity": rb_identity, "b_process": process_info(int(rb_identity["pid"])),
            "b_attempt_path": str(b_path), "b_attempt_hash": b_hash_after,
            "b_attempt_unchanged": b_hash_after == b_hash, "b_attempt": b_after,
            "j_identity": j_identity, "j_process": process_info(int(j_identity["pid"])),
            "helper_state": final_helper_state,
            "helper_record": read_json(primary.store_path / "helper.json"),
            "ready": final_ready,
            "acquisition": final_acq, "acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "helper_start_lock": final_lock,
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "attempt_paths": [str(p) for p in sorted((primary.store_path / "helper-commands").glob("*/attempt.json"))],
            "roundtrip_after_b": after_b_roundtrip, "roundtrip_after_a": after_a_roundtrip,
            "processes": final_processes, "state": final_state,
            "counter": read_json(primary.store_path / "counter.json"),
            "control_env_final": self.control_environment_check(self.recorded_identities, "final"),
        }
        self.save("busy-final.json", final)
        self.save("primary-state-final.json", final_state)
        self.capture_secondary_post()
        self.save("traces.json", {
            "branch": "busy", "pre_b": pre_b, "post_b": post_b, "final": final,
            "attempt_stat": self.save_attempt_stat(attempt_path),
            "diag_paths": self.diag_paths(final_attempt),
            "proxy_state": read_json(self.proxy_capture / "proxy-state.json"),
        })
        self.stages.update({
            "branch": "busy", "a_status": a_status_value, "b_status": b_status_value,
            "b_returned_before_release": bool(b_status_value is not None and not post_b["release_exists"]),
            "gate_loaded": gate_loaded,
        })
        self.save("scenario.json", {
            "ok": True, "branch": "busy", "run_id": self.run_id,
            "deployments": self.deployments, "stages": self.stages,
            "identities": self.recorded_identities,
        })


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
        print(f"HELPER_RESTART_BUSY_ERROR: {driver.error}", file=sys.stderr)
        driver.save("scenario.json", {
            "ok": False, "branch": "busy", "error": driver.error, "run_id": driver.run_id,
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
