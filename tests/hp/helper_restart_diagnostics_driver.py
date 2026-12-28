#!/usr/bin/env python3
"""Real owned failed-restart, then independent successful retry scenario.

Attempt A receives an exact old-helper /proc/cmdline observation denial.
Attempt B is a fresh explicit command with the gate removed. The driver records
raw command dispositions, actual process/lock/API state and immutable A bytes
for later retention validation. It does not modify product source.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import sys
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tests.hp.helper_restart_live_driver import (  # noqa: E402
    Driver as LiveDriver,
    HelperRuntime,
    atomic_json,
    fd_contains,
    install_candidate,
    install_tree,
    lock_owners,
    manifest,
    process_info,
    proc_alive,
    read_json,
    sha256,
    socket_identity,
    socket_store,
    start_wall,
)
from tests.hp.helper_restart_state import fresh_state_capture  # noqa: E402
from tests.hp.place_a_support import SetupError  # noqa: E402

GATE_KEYS = (
    "PYTHONPATH",
    "HP_HELPER_RESTART_UNSAFE_GATE",
    "HP_HELPER_RESTART_UNSAFE_PID",
    "HP_HELPER_RESTART_UNSAFE_START",
)


def raw_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def private_stat(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    info = path.stat()
    parent = path.parent.stat()
    grand = path.parent.parent.stat()
    return {
        "path": str(path),
        "exists": True,
        "file_mode": oct(info.st_mode & 0o777),
        "uid": info.st_uid,
        "dir_mode": oct(parent.st_mode & 0o777),
        "dir_uid": parent.st_uid,
        "commands_mode": oct(grand.st_mode & 0o777),
        "commands_uid": grand.st_uid,
    }


def path_states(paths: dict[str, str]) -> dict[str, Any]:
    result = {}
    for key, value in paths.items():
        path = Path(value)
        try:
            info = path.stat()
            result[key] = {
                "path": value, "exists": True, "is_file": path.is_file(),
                "mode": oct(info.st_mode & 0o777), "size": info.st_size,
                "uid": info.st_uid,
            }
        except OSError:
            result[key] = {
                "path": value, "exists": False, "is_file": False,
                "mode": None, "size": None, "uid": None,
            }
    return result


class Driver(LiveDriver):
    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HELPER_RESTART_DIAGNOSTICS: {time.time():.6f} {message}\n")

    def inspect_helper(self, runtime: HelperRuntime, store: Path, label: str) -> dict[str, Any]:
        value = self.inspect_helper_state(runtime, store, label)
        helper_process = (value.get("helper") or {}).get("process") or {}
        argv = (value.get("process") or {}).get("argv") or []
        value["owned_helper"] = bool(
            value.get("helper_live")
            and len((value.get("lifetime_lock") or {}).get("held", [])) == 1
            and not (value.get("lifetime_lock") or {}).get("waiting")
            and value.get("fd_has_lock")
            and value["lifetime_lock"]["held"][0]["pid"] == helper_process.get("pid")
        )
        value["argv"] = argv
        return value

    def attempt_files(self, store: Path) -> list[Path]:
        return sorted((store / "helper-commands").glob("*/attempt.json"))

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
                matches.append({"pid": info["pid"], "start": info["start"],
                                "argv": argv, "new_style": len(argv) >= 6})
        return matches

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
        self.log("old deployments prepared from retained snapshot")

        # Primary server/origin/clean Neovim.
        primary = HelperRuntime(self.repo, self.primary_capture)
        primary.hp_bin = str(old_primary / ".local" / "bin" / "hp")
        self.primary = primary
        primary.start_server()
        origin = primary.create_origin(f"HelperRestartDiagnostics{self.run_id}", "Editor")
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

        def expected_old_helper():
            value = self.inspect_helper(primary, primary.store_path, f"h-wait-{time.time_ns()}")
            argv = value.get("argv") or []
            owned = (
                value["owned_helper"]
                and len(argv) == 5 and argv[2:5] == [
                    "_helper", self.proxy_socket, str(primary.store_path.parent)]
            )
            return value if owned else None
        h_info = self.wait_until("old primary helper kernel ownership", expected_old_helper)
        h_identity = {"pid": h_info["helper"]["process"]["pid"], "start": h_info["helper"]["process"]["start"]}
        self.recorded_identities["H"] = h_identity
        h_argv = h_info["process"]["argv"]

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

        before_nonce = f"before-{self.run_id}"
        before_roundtrip = self.roundtrip(primary, origin, primary_fixture, before_nonce, "roundtrip-before")

        # Independent secondary server Q with old deployment/helper/run.
        secondary = HelperRuntime(self.repo, self.secondary_capture)
        secondary.hp_bin = str(old_secondary / ".local" / "bin" / "hp")
        self.secondary = secondary
        secondary.start_server()
        q_origin = secondary.create_origin(f"HelperRestartDiagnosticsQ{self.run_id}", "Review")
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
            value = self.inspect_helper(secondary, secondary.store_path, f"h2-wait-{time.time_ns()}")
            return value if value["owned_helper"] else None
        q_h = self.wait_until("secondary old helper kernel ownership", expected_secondary_helper)
        self.recorded_identities["H2"] = q_h["helper"]["process"]
        secondary_pre = self.inspect_helper(secondary, secondary.store_path, "secondary-pre")
        q_public = secondary.session_command("secondary-pre-snapshot", ["api", "snapshot"], allow_failure=False).stdout.decode()
        q_runs = secondary.hp_state
        q_processes = self.snapshot_processes(secondary, q_origin, q_runs, secondary.store_path, "secondary-pre")

        # Ordinary managed shell M for both explicit restart commands.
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
        if not all(primary_pre[role]["live"] for role in ("helper", "supervisor", "original", "client")):
            raise SetupError("primary pre-restart process set not all live")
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
            "pending_terminal_or_retirement": pending_files,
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

        # Deploy updated candidate over primary only while old H/runtime stay live.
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
        self.log(f"updated deployment {old_primary} start={update_start_wall} end_ns={update_end_ns}")
        self.start_watcher(primary, primary.store_path, h_identity)

        gate_dir = self.repo / "tests" / "hp" / "unsafe_gate"
        gate_activation = self.capture / "gate-activation.json"
        gate_activation.unlink(missing_ok=True)
        env_sentinel = f"hp-diag-sentinel-{self.run_id}-NONCREDENTIAL"
        reconcile_status_path = primary.store_path / "reconcile-status.json"

        # Attempt A: real exact procfs observation denial.
        a_stdout = self.primary_capture / "restart-a.stdout"
        a_stderr = self.primary_capture / "restart-a.stderr"
        a_status = self.primary_capture / "restart-a.status"
        for path in (a_stdout, a_stderr, a_status):
            path.unlink(missing_ok=True)
        a_command = (f"cd {shlex.quote(str(self.repo))} && env "
                     f"XDG_RUNTIME_DIR={shlex.quote(str(primary.private / 'runtime'))} "
                     f"HERDR_SOCKET_PATH={shlex.quote(self.proxy_socket)} "
                     f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
                     f"HP_DIAGNOSTICS_PROBE={shlex.quote(env_sentinel)} "
                     f"PYTHONPATH={shlex.quote(str(gate_dir))} "
                     f"HP_HELPER_RESTART_UNSAFE_GATE={shlex.quote(str(gate_activation))} "
                     f"HP_HELPER_RESTART_UNSAFE_PID={shlex.quote(str(h_identity['pid']))} "
                     f"HP_HELPER_RESTART_UNSAFE_START={shlex.quote(str(h_identity['start']))} "
                     f"{shlex.quote(str(old_primary / '.local' / 'bin' / 'hp'))} helper restart "
                     f"> {shlex.quote(str(a_stdout))} 2> {shlex.quote(str(a_stderr))} < /dev/null; "
                     f"printf '%s\\n' $? > {shlex.quote(str(a_status))}")
        self.save("restart-a-command.txt", a_command + "\n")
        a_start_ns = time.time_ns()
        primary.session_command("restart-a-text", ["pane", "send-text", m_pane_id, a_command], allow_failure=False)
        primary.session_command("restart-a-enter", ["pane", "send-keys", m_pane_id, "enter"], allow_failure=False)
        def a_done():
            return a_status.read_text().strip() if a_status.exists() else None
        a_status_value = self.wait_until("restart A completion", lambda: a_done() if a_done() is not None else None)
        a_end_ns = time.time_ns()
        a_stdout_text = a_stdout.read_text(encoding="utf-8", errors="replace") if a_stdout.exists() else ""
        a_stderr_text = a_stderr.read_text(encoding="utf-8", errors="replace") if a_stderr.exists() else ""
        a_files_at_return = self.attempt_files(primary.store_path)
        a_path = a_files_at_return[0] if a_files_at_return else None
        a_record_at_return = read_json(a_path) if a_path else None
        a_bytes_at_return = a_path.read_bytes() if a_path and a_path.exists() else None
        a_snapshot = {
            "path": str(a_path) if a_path else None,
            "sha256": raw_sha(a_path) if a_path and a_path.exists() else None,
            "raw_text": a_bytes_at_return.decode("utf-8", errors="replace") if a_bytes_at_return is not None else None,
            "record": a_record_at_return,
            "stat": private_stat(a_path) if a_path else None,
            "diag_paths_at_return": path_states((a_record_at_return or {}).get("paths") or {}),
        }
        self.save("restart-a-disposition.json", {
            "command": a_command, "start_ns": a_start_ns, "status_time_ns": a_end_ns,
            "shell_status": a_status_value, "stdout": a_stdout_text, "stderr": a_stderr_text,
            "attempt_paths_at_return": [str(p) for p in a_files_at_return],
        })
        self.save("a-attempt-snapshot.json", a_snapshot)
        gate_activation_value = read_json(gate_activation)
        self.save("gate-activation.json", gate_activation_value)
        a_immediate_helper = self.inspect_helper(primary, primary.store_path, "a-immediate-helper")
        a_selected = self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent)
        self.save("a-immediate-state.json", {
            "helper": a_immediate_helper, "selected_helpers": a_selected,
            "h_live": proc_alive(h_identity),
        })

        # Completed bounded pre-B window: H remains live/reconciling, only A exists,
        # and no automatic retry or replacement occurs.
        def fresh_reconcile_after_a():
            return (reconcile_status_path.exists()
                    and reconcile_status_path.stat().st_mtime_ns > a_end_ns)
        self.wait_until("fresh reconciliation after A", fresh_reconcile_after_a)
        a_after_nonce = f"after-a-{self.run_id}"
        a_after_roundtrip = self.roundtrip(primary, origin, primary_fixture, a_after_nonce, "roundtrip-after-a")
        time.sleep(0.45)
        pre_b_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "pre-b")
        pre_b_helper = self.inspect_helper(primary, primary.store_path, "pre-b-helper")
        pre_b_files = self.attempt_files(primary.store_path)
        pre_b_selected = self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent)
        self.save("pre-b-window.json", {
            "time_ns": time.time_ns(), "processes": pre_b_processes, "helper": pre_b_helper,
            "attempt_paths": [str(p) for p in pre_b_files], "selected_helpers": pre_b_selected,
            "h_live": proc_alive(h_identity), "a_after_roundtrip": a_after_roundtrip,
            "reconcile_status": read_json(reconcile_status_path),
            "reconcile_status_mtime_ns": reconcile_status_path.stat().st_mtime_ns if reconcile_status_path.exists() else None,
        })
        self.save("primary-state-pre-b.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H")}))

        # Attempt B: fresh explicit invocation with gate removed.
        b_stdout = self.primary_capture / "restart-b.stdout"
        b_stderr = self.primary_capture / "restart-b.stderr"
        b_status = self.primary_capture / "restart-b.status"
        for path in (b_stdout, b_stderr, b_status):
            path.unlink(missing_ok=True)
        b_command = (f"cd {shlex.quote(str(self.repo))} && env "
                     f"-u PYTHONPATH -u HP_HELPER_RESTART_UNSAFE_GATE "
                     f"-u HP_HELPER_RESTART_UNSAFE_PID -u HP_HELPER_RESTART_UNSAFE_START "
                     f"XDG_RUNTIME_DIR={shlex.quote(str(primary.private / 'runtime'))} "
                     f"HERDR_SOCKET_PATH={shlex.quote(self.proxy_socket)} "
                     f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
                     f"HP_DIAGNOSTICS_PROBE={shlex.quote(env_sentinel)} "
                     f"{shlex.quote(str(old_primary / '.local' / 'bin' / 'hp'))} helper restart "
                     f"> {shlex.quote(str(b_stdout))} 2> {shlex.quote(str(b_stderr))} < /dev/null; "
                     f"printf '%s\\n' $? > {shlex.quote(str(b_status))}")
        self.save("restart-b-command.txt", b_command + "\n")
        b_start_ns = time.time_ns()
        primary.session_command("restart-b-text", ["pane", "send-text", m_pane_id, b_command], allow_failure=False)
        primary.session_command("restart-b-enter", ["pane", "send-keys", m_pane_id, "enter"], allow_failure=False)
        def b_done():
            return b_status.read_text().strip() if b_status.exists() else None
        b_status_value = self.wait_until("restart B completion", lambda: b_done() if b_done() is not None else None)
        b_end_ns = time.time_ns()
        b_stdout_text = b_stdout.read_text(encoding="utf-8", errors="replace") if b_stdout.exists() else ""
        b_stderr_text = b_stderr.read_text(encoding="utf-8", errors="replace") if b_stderr.exists() else ""
        b_files = self.attempt_files(primary.store_path)
        b_new_paths = [p for p in b_files if not a_path or p != a_path]
        b_path = b_new_paths[0] if b_new_paths else None
        b_record = read_json(b_path) if b_path else None
        b_helper = self.inspect_helper(primary, primary.store_path, "b-immediate-helper")
        b_ready = read_json(primary.store_path / "helper-ready.json")
        j_identity = None
        if b_record and (b_record.get("new") or {}).get("process"):
            j_identity = b_record["new"]["process"]
        elif (b_helper.get("helper") or {}).get("process"):
            j_identity = b_helper["helper"]["process"]
        if j_identity:
            self.recorded_identities["J"] = j_identity
        b_snapshot = {
            "path": str(b_path) if b_path else None,
            "sha256": raw_sha(b_path) if b_path and b_path.exists() else None,
            "raw_text": b_path.read_text(encoding="utf-8", errors="replace") if b_path and b_path.exists() else None,
            "record": b_record,
            "stat": private_stat(b_path) if b_path else None,
            "diag_paths_at_return": path_states((b_record or {}).get("paths") or {}),
        }
        self.save("restart-b-disposition.json", {
            "command": b_command, "start_ns": b_start_ns, "status_time_ns": b_end_ns,
            "shell_status": b_status_value, "stdout": b_stdout_text, "stderr": b_stderr_text,
            "attempt_paths_at_return": [str(p) for p in b_files],
            "ready": b_ready,
        })
        self.save("b-attempt-snapshot.json", b_snapshot)

        # Completed bounded post-B window with fresh J reconciliation and A retention.
        def fresh_reconcile_after_b():
            return (reconcile_status_path.exists()
                    and reconcile_status_path.stat().st_mtime_ns > b_end_ns)
        self.wait_until("fresh reconciliation after B", fresh_reconcile_after_b)
        b_after_nonce = f"after-b-{self.run_id}"
        b_after_roundtrip = self.roundtrip(primary, origin, primary_fixture, b_after_nonce, "roundtrip-after-b")
        time.sleep(0.75)
        final_attempt_files = self.attempt_files(primary.store_path)
        a_after_b_path = Path(str(a_path)) if a_path else None
        a_after_b = {
            "path": str(a_after_b_path) if a_after_b_path else None,
            "exists": bool(a_after_b_path and a_after_b_path.exists()),
            "sha256": raw_sha(a_after_b_path) if a_after_b_path and a_after_b_path.exists() else None,
            "raw_text": a_after_b_path.read_text(encoding="utf-8", errors="replace") if a_after_b_path and a_after_b_path.exists() else None,
            "record": read_json(a_after_b_path) if a_after_b_path else None,
            "stat": private_stat(a_after_b_path) if a_after_b_path else None,
        }
        self.save("a-after-b.json", a_after_b)
        post_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "primary-post")
        post_helper = self.inspect_helper(primary, primary.store_path, "post-b-helper")
        post_selected = self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent)
        gate_env_post = self.gate_environment_check(self.recorded_identities, "post")
        post = dict(post_processes)
        post.update({
            "helper_state": post_helper, "selected_helper_processes": post_selected,
            "counter": read_json(primary.store_path / "counter.json"),
            "gate_env_post": gate_env_post, "attempt_paths_final": [str(p) for p in final_attempt_files],
            "ready": b_ready, "a_after_b": a_after_b,
            "reconcile_status": read_json(reconcile_status_path),
            "reconcile_status_mtime_ns": reconcile_status_path.stat().st_mtime_ns if reconcile_status_path.exists() else None,
        })
        self.save("primary-post.json", post)
        self.save("primary-state-post.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J")}))
        self.save("b-after-b.json", {
            "path": str(b_path) if b_path else None,
            "exists": bool(b_path and b_path.exists()),
            "sha256": raw_sha(b_path) if b_path and b_path.exists() else None,
            "raw_text": b_path.read_text(encoding="utf-8", errors="replace") if b_path and b_path.exists() else None,
            "record": read_json(b_path) if b_path else None,
            "stat": private_stat(b_path) if b_path else None,
        })
        self.save("privacy.json", {
            "env_sentinel": env_sentinel,
            "nonces": [before_nonce, a_after_nonce, b_after_nonce,
                       before_roundtrip["expected"], a_after_roundtrip["expected"], b_after_roundtrip["expected"]],
            "a_attempt_text": a_snapshot.get("raw_text"),
            "b_attempt_text": b_snapshot.get("raw_text"),
            "a_stdout": a_stdout_text, "a_stderr": a_stderr_text,
            "b_stdout": b_stdout_text, "b_stderr": b_stderr_text,
            "fixture_keys": ["FIXTURE_RECORD_DIR", "HP-DIAGNOSTICS-FIXTURE-MARKER"],
            "a_diag_paths_at_return": a_snapshot["diag_paths_at_return"],
            "b_diag_paths_at_return": b_snapshot["diag_paths_at_return"],
        })

        # Secondary Q remains untouched.
        secondary_post_helper = self.inspect_helper(secondary, secondary.store_path, "secondary-post")
        q_public_after = secondary.session_command("secondary-post-snapshot", ["api", "snapshot"], allow_failure=False).stdout.decode()
        q_processes_after = self.snapshot_processes(secondary, q_origin, secondary.hp_state, secondary.store_path, "secondary-post")
        self.save("secondary-post.json", {
            "session_entry": secondary.sessions("secondary-post-sessions", allow_failure=False)[0],
            "helper": secondary_post_helper, "processes": q_processes_after,
            "public_snapshot": q_public_after,
            "run_files": sorted(p.name for p in secondary.hp_state["path"].iterdir()),
        })
        self.save("secondary-state-post.json", fresh_state_capture(
            secondary.store_path, q_runs["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A2", "S2", "H2")}))

        self.stages.update({
            "a_shell_status": a_status_value, "b_shell_status": b_status_value,
            "a_status_success_false": str(a_status_value).strip() != "0",
            "b_status_success_false": str(b_status_value).strip() != "0",
            "a_after_roundtrip": a_after_roundtrip, "b_after_roundtrip": b_after_roundtrip,
            "update_start_wall": update_start_wall, "update_start_ns": update_start_ns,
            "update_end_ns": update_end_ns,
            "a_attempt_path": str(a_path) if a_path else None,
            "b_attempt_path": str(b_path) if b_path else None,
            "a_imm_owned_helper": bool(a_immediate_helper.get("owned_helper")),
            "a_selected": a_selected,
        })
        self.save("scenario.json", {
            "ok": True, "run_id": self.run_id, "deployments": self.deployments,
            "stages": self.stages, "watcher": self.watcher_records,
            "identities": self.recorded_identities,
            "attempt_paths_final": [str(p) for p in final_attempt_files],
            "a_attempt_path": str(a_path) if a_path else None,
            "b_attempt_path": str(b_path) if b_path else None,
            "gate_activation_path": str(gate_activation),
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
        print(f"HELPER_RESTART_DIAGNOSTICS_ERROR: {driver.error}", file=sys.stderr)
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
