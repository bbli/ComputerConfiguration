#!/usr/bin/env python3
"""Real owned HELPER-RESTART-START-FAIL scenario: two independent branches.

Spawn-failure branch: old live H is stopped through the public updated restart;
an exact test-only gate raises PermissionError at candidate Popen so no J exists.
Death-before-readiness branch: old live H is stopped through the public restart;
real candidate J spawns, acknowledges subscription, has its first pane.list
response held by the transparent proxy, and is killed by exact PID/start/pidfd
before readiness. No product source is modified.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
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
from tests.hp.place_a_support import Deadline, SetupError, _proc_cmdline  # noqa: E402

GATE_KEYS = (
    "PYTHONPATH",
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


class BranchDriver(BaseDriver):
    def __init__(self, args: argparse.Namespace, branch: str):
        super().__init__(args)
        self.branch = branch

    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HELPER_RESTART_START_FAIL[{self.branch}]: {time.time():.6f} {message}\n")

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
        for role in ("H", "S", "A", "C", "K"):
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

    def inspect_helper_state(self, runtime: HelperRuntime, store: Path, label: str) -> dict[str, Any]:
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
        runtime.save(f"{label}-helper-inspection.json", json.dumps(record, indent=2, default=str) + "\n")
        return record

    def latest_attempt(self, store: Path) -> tuple[Path | None, dict[str, Any] | None]:
        files = sorted((store / "helper-commands").glob("*/attempt.json"))
        if not files:
            return None, None
        path = files[-1]
        return path, read_json(path)

    def exact_kill(self, identity_value: dict[str, Any], label: str) -> dict[str, Any]:
        """Kill only the exact observed replacement J via PID/start/pidfd."""
        pid = int(identity_value["pid"])
        start = str(identity_value["start"])
        record = {"identity": identity_value, "method": "pidfd_send_signal", "signal": int(signal.SIGKILL),
                  "start_ns": time.time_ns()}
        current = process_info(pid)
        if not current or not current["live"] or current["start"] != start:
            record.update({"killed": False, "reason": "target absent or identity changed before pin"})
            self.save(label, record)
            raise SetupError(f"{label}: exact J not live with matching start: {current}")
        handle = os.pidfd_open(pid)
        try:
            current = process_info(pid)
            if not current or current["start"] != start:
                raise SetupError(f"{label}: J identity changed while pinning")
            signal.pidfd_send_signal(handle, signal.SIGKILL)
            deadline = Deadline(3)
            while deadline.remaining() > 0 and proc_alive(identity_value):
                deadline.sleep(0.02)
        finally:
            os.close(handle)
        record.update({"killed": not proc_alive(identity_value), "end_ns": time.time_ns(),
                       "process_after": process_info(pid)})
        self.save(label, record)
        if not record["killed"]:
            raise SetupError(f"{label}: exact J still live after pidfd SIGKILL")
        return record

    def run_branch(self) -> None:
        branch = self.branch
        old_source = self.repo / "tests" / "hp" / "helper_restart_old_hp"
        old_primary = self.capture / "deployment-primary"
        install_tree(old_source, old_primary)
        self.deployments = {"primary_old": manifest(old_primary), "old_source_snapshot": str(old_source)}
        atomic_json(self.capture / "deployment-old.json", self.deployments)
        self.log("old deployment prepared from retained genuine old snapshot")

        primary = HelperRuntime(self.repo, self.primary_capture)
        primary.hp_bin = str(old_primary / ".local" / "bin" / "hp")
        self.primary = primary
        primary.start_server()
        origin = primary.create_origin(f"HelperRestartStartFail{branch.title()}{self.run_id}", "Editor")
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

        before_nonce = f"before-{branch}-{self.run_id}"
        before_roundtrip = self.roundtrip(primary, origin, primary_fixture, before_nonce, "roundtrip-before")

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
            raise SetupError("primary pre-restart preserved process set not all live")
        if not primary_pre.get("control_child"):
            raise SetupError("primary established control child missing")
        gate_env_pre = self.gate_environment_check(self.recorded_identities, "pre")
        preamble = {
            "time_ns": time.time_ns(),
            "branch": branch,
            "h_identity": h_identity,
            "h_live": proc_alive(h_identity),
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
            "gate_env_pre": gate_env_pre,
        }
        if (not preamble["h_live"] or not h_info["helper_live"]
                or not h_info["lifetime_lock"].get("held") or preamble["acquisition"]):
            raise SetupError(f"live-helper precondition not established: {preamble}")
        self.save("start-fail-precondition.json", preamble)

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
            "precondition": preamble,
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
            "gate_env_pre": gate_env_pre,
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
        self.log(f"updated deployment {old_primary} start={update_start_wall} end_ns={update_end_ns}")

        self.start_watcher(primary, primary.store_path, h_identity)

        gate_dir = self.repo / "tests" / "hp" / "helper_restart_start_gate"
        gate_activation = self.capture / "gate-activation.json"
        gate_activation.unlink(missing_ok=True)
        restart_stdout = self.primary_capture / "restart.stdout"
        restart_stderr = self.primary_capture / "restart.stderr"
        restart_status = self.primary_capture / "restart.status"
        for path in (restart_stdout, restart_stderr, restart_status, gate_activation):
            path.unlink(missing_ok=True)
        gate_env = ""
        if branch == "spawn-fail":
            if not (gate_dir / "sitecustomize.py").is_file():
                raise SetupError("start gate sitecustomize missing")
            gate_env = (
                f"PYTHONPATH={shlex.quote(str(gate_dir))} "
                f"HP_HELPER_RESTART_START_GATE={shlex.quote(str(gate_activation))} "
                f"HP_HELPER_RESTART_START_SOCKET={shlex.quote(self.proxy_socket)} "
                f"HP_HELPER_RESTART_START_STATE_PARENT={shlex.quote(str(primary.store_path.parent))} "
            )
        command = (f"cd {shlex.quote(str(self.repo))} && env "
                   f"XDG_RUNTIME_DIR={shlex.quote(str(primary.private / 'runtime'))} "
                   f"HERDR_SOCKET_PATH={shlex.quote(self.proxy_socket)} "
                   f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
                   f"{gate_env}"
                   f"{shlex.quote(str(old_primary / '.local' / 'bin' / 'hp'))} helper restart "
                   f"> {shlex.quote(str(restart_stdout))} 2> {shlex.quote(str(restart_stderr))} < /dev/null; "
                   f"printf '%s\\n' $? > {shlex.quote(str(restart_status))}")
        self.save("restart-command.txt", command + "\n")
        command_start_ns = time.time_ns()
        primary.session_command("restart-command-text", ["pane", "send-text", m_pane_id, command], allow_failure=False)
        primary.session_command("restart-command-enter", ["pane", "send-keys", m_pane_id, "enter"], allow_failure=False)

        death_record = None
        if branch == "death":
            def proxy_held():
                state = read_json(self.proxy_capture / "proxy-state.json")
                held = (state or {}).get("held") or {}
                target = (state or {}).get("target_helper") or {}
                if held.get("status") == "holding" and target.get("identity") and len(target.get("argv", [])) >= 6:
                    return state
                return None
            held_state = self.wait_until("real J subscription then held initial pane.list response", proxy_held)
            target = held_state["target_helper"]
            j_identity = target["identity"]
            if not proc_alive(j_identity) or j_identity == h_identity:
                raise SetupError("replacement J identity not live/distinct during hold")
            self.recorded_identities["J"] = j_identity
            # Confirm product attempt recorded actual J identity/live readiness before kill.
            def attempt_ready():
                path, attempt = self.latest_attempt(primary.store_path)
                if not attempt:
                    return None
                value = attempt.get("new") or {}
                if value.get("process") == j_identity and value.get("disposition") == "live":
                    return {"path": path, "attempt": attempt}
                return None
            attempt_at_hold = self.wait_until("product attempt records actual J live readiness identity", attempt_ready)
            held_snapshot = {
                "time_ns": time.time_ns(), "proxy_state": held_state, "j_identity": j_identity,
                "j_process": process_info(int(j_identity["pid"])), "h_live": proc_alive(h_identity),
                "attempt_path": str(attempt_at_hold["path"]), "attempt": attempt_at_hold["attempt"],
                "helper": self.inspect_helper_state(primary, primary.store_path, "held-helper"),
                "command_status_absent": not restart_status.exists(),
                "command_stdout": restart_stdout.read_text(errors="replace") if restart_stdout.exists() else "",
                "command_stderr": restart_stderr.read_text(errors="replace") if restart_stderr.exists() else "",
            }
            ready_now = read_json(primary.store_path / "helper-ready.json")
            held_snapshot["ready_matches_j_attempt"] = bool(
                ready_now and ready_now.get("process") == j_identity
                and ready_now.get("attempt_id") == attempt_at_hold["attempt"].get("attempt_id")
                and ready_now.get("initial_pass_completed"))
            if held_snapshot["ready_matches_j_attempt"]:
                raise SetupError("matching replacement readiness observed while real pane.list response held")
            self.save("death-held-window.json", held_snapshot)
            # Kill only exact observed J. Keep the real held response unforwarded until after death evidence.
            death_record = self.exact_kill(j_identity, "death-kill.json")
            after_kill_proxy = read_json(self.proxy_capture / "proxy-state.json")
            self.save("death-before-readiness.json", {
                "held_window": held_snapshot, "kill": death_record,
                "proxy_state_after_kill": after_kill_proxy,
                "j_process_after": process_info(int(j_identity["pid"])),
                "j_live_after": proc_alive(j_identity),
                "h_live_after": proc_alive(h_identity),
                "time_ns": time.time_ns(),
            })
            # Release the proxy thread after J has died; this is prompt hold cleanup.
            release = {"time_ns": time.time_ns(), "reason": "J exact pidfd SIGKILL completed before readiness",
                       "request_id": (held_state.get("held") or {}).get("request", {}).get("id")}
            atomic_json(self.proxy_capture / "proxy-release.json", release)
            self.save("release.json", release)

        def command_done():
            return restart_status.read_text().strip() if restart_status.exists() else None
        status_value = self.wait_until("restart command completion", lambda: command_done() if command_done() is not None else None)
        command_end_ns = time.time_ns()
        stdout = restart_stdout.read_text(encoding="utf-8", errors="replace") if restart_stdout.exists() else ""
        stderr = restart_stderr.read_text(encoding="utf-8", errors="replace") if restart_stderr.exists() else ""
        attempt_files = sorted((primary.store_path / "helper-commands").glob("*/attempt.json"))
        attempt_path = attempt_files[-1] if attempt_files else None
        attempt = read_json(attempt_path) if attempt_path else None
        disposition = {
            "branch": branch, "command": command, "start_ns": command_start_ns, "status_time_ns": command_end_ns,
            "shell_status": status_value, "stdout": stdout, "stderr": stderr,
            "attempt_paths": [str(p) for p in attempt_files],
            "attempt": attempt,
            "gate_activation_path": str(gate_activation),
            "gate_activation_exists": gate_activation.exists(),
        }
        self.save("restart-disposition.json", disposition)
        gate_activation_value = read_json(gate_activation) if gate_activation.exists() else None
        if branch == "spawn-fail":
            self.save("gate-activation.json", gate_activation_value)

        post_immediate = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "post-immediate")
        helper_post = self.inspect_helper_state(primary, primary.store_path, f"{branch}-post-helper")
        selected_post = self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent)
        gate_env_post = self.gate_environment_check(self.recorded_identities, "post")

        after_nonce = f"after-{branch}-{self.run_id}"
        after_roundtrip = self.roundtrip(primary, origin, primary_fixture, after_nonce, "roundtrip-after")
        time.sleep(1.1)
        selected_post_final = self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent)
        acquisition_path = primary.store_path / "helper-acquisition.json"
        acquisition_post_final = {"path": str(acquisition_path), "exists": acquisition_path.exists(),
                                  "value": read_json(acquisition_path)}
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
        primary_post = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "primary-post")
        primary_post["helper_state"] = helper_post
        primary_post["selected_helper_processes"] = selected_post
        primary_post["selected_helper_processes_final"] = selected_post_final
        primary_post["acquisition_post_final"] = acquisition_post_final
        primary_post["counter"] = read_json(primary.store_path / "counter.json")
        primary_post["attempt"] = attempt
        primary_post["gate_env_post"] = gate_env_post
        self.save("primary-post.json", primary_post)
        self.save("primary-state-post.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J")}))
        self.save("traces.json", {
            "branch": branch,
            "attempt": attempt, "attempt_path": str(attempt_path) if attempt_path else None,
            "attempt_stat": attempt_stat, "diag_paths": diag_paths,
            "gate_activation": gate_activation_value, "helper_post": helper_post,
            "selected_helper_processes": selected_post,
            "selected_helper_processes_final": selected_post_final,
            "acquisition_post_final": acquisition_post_final,
            "death_record": death_record,
            "proxy_state": read_json(self.proxy_capture / "proxy-state.json"),
        })
        self.stages.update({
            "branch": branch, "command_status": status_value,
            "update_start_wall": update_start_wall, "update_start_ns": update_start_ns,
            "update_end_ns": update_end_ns, "after_roundtrip": after_roundtrip,
            "gate_activation": gate_activation_value is not None,
            "death_record": death_record,
        })
        self.capture_secondary_post()
        self.save("scenario.json", {
            "ok": True, "branch": branch, "run_id": self.run_id,
            "deployments": self.deployments, "stages": self.stages,
            "identities": self.recorded_identities,
        })

    def run(self) -> None:
        self.run_branch()


def run_one(case: Path, repo: Path, branch: str) -> dict[str, Any]:
    branch_capture = case / branch
    branch_capture.mkdir(parents=True, exist_ok=True)
    args = argparse.Namespace(capture=branch_capture, repository=repo)
    driver = BranchDriver(args, branch)
    status: dict[str, Any] = {"branch": branch, "ok": False, "error": None, "cleanup_exception": None}
    try:
        driver.run_branch()
        status = {"branch": branch, "ok": True, "error": None, "cleanup_exception": None, **driver.stages}
    except BaseException as error:
        driver.error = f"{type(error).__name__}: {error}"
        status["error"] = driver.error
        status.update(driver.stages)
        print(f"HELPER_RESTART_START_FAIL_ERROR[{branch}]: {driver.error}", file=sys.stderr)
        driver.save("scenario.json", {
            "ok": False, "branch": branch, "error": driver.error, "run_id": driver.run_id,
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
        atomic_json(branch_capture / "driver-status.json", status)
    return status


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--repository", type=Path, required=True)
    args = parser.parse_args()
    if not args.capture.is_absolute() or not args.capture.is_dir():
        parser.error("capture must be an existing absolute directory")
    if not args.repository.is_absolute() or not args.repository.is_dir():
        parser.error("repository must be an existing absolute directory")
    status: dict[str, Any] = {"ok": False, "error": None, "branches": {}}
    try:
        for branch in ("spawn-fail", "death"):
            branch_status = run_one(args.capture, args.repository, branch)
            status["branches"][branch] = branch_status
        status["ok"] = all(item.get("ok") and item.get("cleanup_ok") and item.get("cleanup_exception") is None
                           for item in status["branches"].values())
        if not status["ok"]:
            status["error"] = "one or more branches failed or cleanup incomplete"
    except BaseException as error:
        status["error"] = f"{type(error).__name__}: {error}"
    atomic_json(args.capture / "driver-status.json", status)
    return 0 if status.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
