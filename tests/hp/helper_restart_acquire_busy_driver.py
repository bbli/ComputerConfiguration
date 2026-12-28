#!/usr/bin/env python3
"""Real owned HELPER-RESTART-ACQUIRE-BUSY scenario.

An old-deployment runtime establishes a live original/client/supervisor/backing.
The old helper H is positively stopped and its lifetime lock is free. The deployed
copy is then updated. An ordinary hp launch R0 acquires helper startup; a
test-only gate holds it after the real replacement J is spawned. While R0 holds
the kernel acquisition lock, a separate public helper restart RB must fail busy
with its own diagnostic and no process actions. Releasing the gate lets R0 and J
complete ordinary launch/admission/interaction. A distinct later explicit restart
RB2 then verifies/stops J, pauses before spawning K to witness absence/free lock,
and starts a ready K while the original and newly launched agents stay active.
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
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tests.hp.helper_restart_busy_driver import (  # noqa: E402
    BUSY_CONTROL_KEYS,
    Driver as BusyDriver,
)
from tests.hp.helper_restart_cancel_after_start_driver import (  # noqa: E402
    env_keys,
    helper_source_hash,
    read_json_lines,
)
from tests.hp.helper_restart_dead_driver import (  # noqa: E402
    HelperRuntime,
    atomic_json,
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
)
from tests.hp.helper_restart_state import fresh_state_capture  # noqa: E402
from tests.hp.place_a_support import SetupError  # noqa: E402

ACQUIRE_CONTROL_KEYS = tuple(key for key in dict.fromkeys(BUSY_CONTROL_KEYS + (
    "HP_HELPER_RESTART_ACQUIRE_GATE_DIR",
    "HP_HELPER_RESTART_ACQUIRE_GATE_PIDFILE",
    "HP_HELPER_RESTART_ACQUIRE_GATE_LAUNCHER",
    "HP_HELPER_RESTART_ACQUIRE_GATE_SOCKET",
    "HP_HELPER_RESTART_ACQUIRE_GATE_STATE_PARENT",
    "HP_HELPER_RESTART_ACQUIRE_GATE_FIXTURE",
    "HP_HELPER_RESTART_RETRY_SPAWN_GATE_DIR",
    "HP_HELPER_RESTART_RETRY_SPAWN_GATE_LIBRARY",
)) if key != "PYTHONPATH")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Driver(BusyDriver):
    def __init__(self, args: argparse.Namespace):
        super().__init__(args)
        self.branch = "acquire-busy"

    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HELPER_RESTART_ACQUIRE_BUSY: {time.time():.6f} {message}\n")

    def cleanup(self) -> None:
        super().cleanup()
        for role in ("R0", "RB", "RB2", "C2_ORIG", "S_C", "C_CLIENT", "C2_X", "X"):
            if self.recorded_identities.get(role):
                self.extra_cleanup[role] = self.cleanup_exact_identity(
                    role, self.recorded_identities.get(role))
        self.save("cleanup.json", self.extra_cleanup)

    def control_environment_check(self, identities: dict[str, Any], tag: str) -> dict[str, Any]:
        records = []
        for role in ("H", "J", "K", "S", "A", "C", "X", "C2_ORIG", "S_C", "C2_X"):
            value = identities.get(role)
            if not value or not value.get("pid"):
                records.append({"role": role, "pid": None, "present": [], "available": False})
                continue
            pid = int(value["pid"])
            keys = env_keys(pid)
            records.append({"role": role, "pid": pid, "available": bool(keys),
                            "present": [key for key in ACQUIRE_CONTROL_KEYS if key in keys]})
        for pid in self.scan_session_herdr_processes():
            keys = env_keys(pid)
            records.append({"role": "herdr", "pid": pid, "available": bool(keys),
                            "present": [key for key in ACQUIRE_CONTROL_KEYS if key in keys]})
        result = {"time_ns": time.time_ns(), "keys": list(ACQUIRE_CONTROL_KEYS),
                  "records": records,
                  "all_absent": all(not item["present"] for item in records)}
        self.save(f"control-env-{tag}.json", result)
        return result

    def attempt_stat(self, path: Path) -> dict[str, Any]:
        info = path.stat()
        dir_info = path.parent.stat()
        commands_info = path.parent.parent.stat()
        return {
            "path": str(path), "exists": True,
            "file_mode": oct(info.st_mode & 0o777), "uid": info.st_uid,
            "dir_mode": oct(dir_info.st_mode & 0o777), "dir_uid": dir_info.st_uid,
            "commands_mode": oct(commands_info.st_mode & 0o777),
            "commands_uid": commands_info.st_uid,
            "size": info.st_size,
        }

    def find_attempt(self, store: Path, process_identity: dict[str, Any] | None,
                     exclude: set[str] | None = None) -> tuple[Path, dict[str, Any]]:
        exclude = exclude or set()
        matches = []
        for path in sorted((store / "helper-commands").glob("*/attempt.json")):
            if str(path) in exclude:
                continue
            value = read_json(path)
            if value and value.get("process") == process_identity:
                matches.append((path, value))
        if len(matches) != 1:
            raise SetupError(f"expected exactly one attempt for {process_identity}, got {matches}")
        return matches[0]

    def shell_identity(self, primary: HelperRuntime, pane_id: str, tag: str) -> dict[str, Any] | None:
        info = primary._process_info(f"shell-pid-{tag}-{time.time_ns()}", pane_id)
        pid = info.get("shell_pid")
        if not pid:
            return None
        proc = process_info(int(pid))
        return {"pid": int(pid), "start": proc["start"]} if proc and proc.get("start") else None

    def topology_now(self, primary: HelperRuntime, origin, tag: str) -> dict[str, Any]:
        tabs = primary.socket_call(f"{tag}-tabs", "tab.list", {"workspace_id": origin.workspace_id}, timeout=5)
        panes = primary.socket_call(f"{tag}-panes", "pane.list", {"workspace_id": origin.workspace_id}, timeout=5)
        return {"tabs": tabs.get("result", {}), "panes": panes.get("result", {})}

    def run_set(self, store: Path) -> list[str]:
        return sorted(p.name for p in (store / "runs").iterdir() if p.is_dir())

    def run_files(self, store: Path, original_run_id: str) -> dict[str, list[str]]:
        return {p.name: sorted(x.name for x in p.iterdir())
                for p in sorted((store / "runs").iterdir()) if p.is_dir()}

    def state_now(self, primary: HelperRuntime, origin, original_run_id: str, tag: str) -> dict[str, Any]:
        store = primary.store_path
        return {
            "time_ns": time.time_ns(),
            "helper_state": self.inspect_helper_state(primary, store, f"{tag}-helper"),
            "helper_record": read_json(store / "helper.json"),
            "helper_ready": read_json(store / "helper-ready.json"),
            "acquisition": read_json(store / "helper-acquisition.json"),
            "acquisition_exists": (store / "helper-acquisition.json").exists(),
            "helper_start_lock": (lock_owners(store / "helper-start.lock")
                                  if (store / "helper-start.lock").exists()
                                  else {"exists": False, "held": [], "waiting": []}),
            "counter": read_json(store / "counter.json"),
            "runs": self.run_set(store),
            "run_files": self.run_files(store, original_run_id),
            "attempt_paths": [str(p) for p in sorted((store / "helper-commands").glob("*/attempt.json"))],
            "selected_helpers": self.scan_selected_helpers(primary.socket_path, store.parent),
            "topology": self.topology_now(primary, origin, tag),
        }

    def wait_ready_for(self, primary: HelperRuntime, store: Path,
                       identity_value: dict[str, Any], attempt_id: str | None,
                       source: dict[str, Any], label: str) -> dict[str, Any]:
        server = f"{os.path.realpath(primary.socket_path)}:"\
                 f"{socket_identity(primary.socket_path)['dev']}:"\
                 f"{socket_identity(primary.socket_path)['ino']}"

        def ready():
            ready_value = read_json(store / "helper-ready.json")
            helper_state = self.inspect_helper_state(primary, store, f"{label}-helper-check", save=False)
            if (ready_value and ready_value.get("process") == identity_value
                    and ready_value.get("attempt_id") == attempt_id
                    and ready_value.get("server") == server
                    and ready_value.get("source") == source
                    and ready_value.get("subscription_acknowledged")
                    and ready_value.get("initial_pass_completed")
                    and proc_alive(identity_value)
                    and helper_state["helper_live"]
                    and (helper_state["helper"] or {}).get("process") == identity_value
                    and [x["pid"] for x in (helper_state["lifetime_lock"].get("held") or [])]
                    == [int(identity_value["pid"])]
                    and not helper_state["lifetime_lock"].get("waiting")
                    and helper_state["fd_has_lock"]):
                return {"ready": ready_value, "helper": read_json(store / "helper.json"),
                        "helper_state": helper_state, "expected_server": server, "time_ns": time.time_ns()}
            return None
        return self.wait_until(label, ready, timeout=20.0)

    def wait_new_run(self, primary: HelperRuntime, original_run_id: str,
                     records: Path, label: str) -> dict[str, Any]:
        def established():
            startup = read_json(records / "startup.json")
            if not startup:
                return None
            runs = sorted(p for p in (primary.store_path / "runs").iterdir() if p.is_dir())
            new = [p for p in runs if p.name != original_run_id]
            if len(new) != 1:
                return None
            run_dir = new[0]
            run_value = read_json(run_dir / "run.json")
            ready_value = read_json(run_dir / "ready.json")
            controller = read_json(run_dir / "controller.json")
            if not (run_value and ready_value and controller):
                return None
            child = ready_value.get("child") or {}
            if (child.get("pid") == startup.get("pid")
                    and str(child.get("start")) == str(startup.get("start"))):
                return {"run_id": run_dir.name, "run_dir": str(run_dir), "run": run_value,
                        "ready": ready_value, "controller": controller, "startup": startup}
            return None
        return self.wait_until(label, established, timeout=30.0)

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
        primary.helper_socket_path = primary.socket_path
        primary.store_path = primary._store_for_socket()
        origin = primary.create_origin(f"HelperRestartAcquire{self.run_id}", "Editor")
        primary.start_neovim(origin)
        primary_fixture = self.primary_capture / "fixture"
        primary_fixture.mkdir(exist_ok=True)
        self.export_shell(primary, origin, {
            "HERDR_SOCKET_PATH": primary.socket_path,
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
        self.recorded_identities["X"] = (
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
                    "_helper", primary.socket_path, str(primary.store_path.parent)]
            )
            return value if owned else None
        h_info = self.wait_until("old primary helper kernel ownership", expected_old_helper)
        h_identity = {"pid": h_info["helper"]["process"]["pid"],
                      "start": h_info["helper"]["process"]["start"]}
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
            raise SetupError(f"primary established run has unexpected record: {pending_files}")

        # Stop only the verified experiment-owned old helper H. Originals survive.
        stop_record = primary.stop_owned_helper()
        if not stop_record.get("stopped") and not stop_record.get("already_gone"):
            raise SetupError(f"failed to establish absent old helper: {stop_record}")

        def dead_helper_ready():
            h_after = self.inspect_helper_state(primary, primary.store_path, "dead-helper-precondition", save=False)
            return bool(not proc_alive(h_identity) and not h_after["helper_live"]
                        and not h_after["lifetime_lock"].get("held")
                        and not h_after["lifetime_lock"].get("waiting"))
        try:
            self.wait_until("old helper absence and lifetime lock release", dead_helper_ready, timeout=5.0)
        except SetupError:
            pass
        h_after = self.inspect_helper_state(primary, primary.store_path, "dead-helper-precondition")
        h_proc = process_info(int(h_identity["pid"]))
        selected_helpers = self.scan_selected_helpers(primary.socket_path, primary.store_path.parent)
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
            "run_files": {p.name: sorted(x.name for x in p.iterdir())
                          for p in sorted((primary.store_path / "runs").iterdir()) if p.is_dir()},
        }
        if (dead_precondition["h_live_after"] or dead_precondition["helper_inspection"]["helper_live"]
                or dead_precondition["helper_inspection"]["lifetime_lock"].get("held")
                or dead_precondition["helper_inspection"]["lifetime_lock"].get("waiting")
                or selected_helpers or acquisition):
            raise SetupError(f"dead-helper precondition not established: {dead_precondition}")
        self.save("helper-dead-precondition.json", dead_precondition)
        self.log("old helper absent with lifetime lock free; originals retained")

        # Update the deployed copy in place to the candidate.
        install_candidate(self.repo, old_primary)
        self.deployments["primary_updated"] = manifest(old_primary)
        atomic_json(self.capture / "deployment-updated.json", self.deployments["primary_updated"])
        if not (old_primary / ".local" / "share" / "hp" / "hp_lib" / "helper.py").is_file():
            raise SetupError("updated deployment lacks helper.py")
        if self.deployments["primary_updated"]["files"] == self.deployments["primary_old"]["files"]:
            raise SetupError("deployment update did not change package source")
        source_before = helper_source_hash(old_primary)
        repo_source_before = helper_source_hash(self.repo)
        self.save("source-before.json", {"deployment": source_before, "repo": repo_source_before,
                                         "deployment_matches_repo":
                                         source_before.get("sha256") == repo_source_before.get("sha256")})
        if source_before.get("sha256") != repo_source_before.get("sha256"):
            raise SetupError("updated deployment does not match selected candidate")

        launch_shell = self.make_restart_shell(primary, origin, "LaunchShell", "launch-shell")
        restart_shell = self.make_restart_shell(primary, origin, "RestartShell", "restart-shell")
        launch_shell["process"] = self.shell_identity(primary, launch_shell["pane_id"], "pre")
        restart_shell["process"] = self.shell_identity(primary, restart_shell["pane_id"], "pre")

        before_nonce = f"before-acquire-{self.run_id}"
        before_roundtrip = self.roundtrip(primary, origin, primary_fixture, before_nonce, "roundtrip-before")
        self.start_watcher(primary, primary.store_path, h_identity)

        primary_pre = self.snapshot_processes(primary, origin, primary.hp_state,
                                              primary.store_path, "primary-pre-final")
        control_env_pre = self.control_environment_check(self.recorded_identities, "pre")
        pre_state = {
            "primary_session": {"name": primary.session_name, "socket_path": primary.socket_path,
                                "session_dir": str(primary.session_dir), "tmux_socket": primary.tmux_socket,
                                "tmux_session": primary.tmux_session,
                                "tmux_session_id": primary.tmux_session_id,
                                "tui_pane_id": primary.tui_pane_id},
            "real_socket_identity": socket_identity(primary.socket_path),
            "state_root": str(primary.store_path),
            "deployment": str(old_primary),
            "dead_precondition": dead_precondition,
            "helper": h_info, "helper_argv": h_argv,
            "origin": {"workspace_id": origin.workspace_id, "tab_id": origin.tab_id,
                       "pane_id": origin.pane_id, "terminal_id": origin.terminal_id,
                       "label": origin.label},
            "launch_shell": launch_shell,
            "restart_shell": restart_shell,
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
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "X", "H")}))

        launcher = old_primary / ".local" / "bin" / "hp"
        deployed_share = old_primary / ".local" / "share" / "hp"
        fixture_path = self.repo / "tests" / "hp" / "helper_restart_fixture.py"
        runtime_dir = str(primary.private / "runtime")

        # Ordinary launch R0 with test-only gate around real spawn_helper.
        acquire_gate = self.capture / "acquire-gate"
        if acquire_gate.exists():
            raise SetupError("acquire gate directory unexpectedly pre-exists")
        launch_fixture = self.capture / "fixture-launch"
        if launch_fixture.exists():
            raise SetupError("launch fixture directory unexpectedly pre-exists")
        launch_records = launch_fixture / "records"
        r0_pidfile = self.capture / "ordinary.pid"
        r0_stderr = self.primary_capture / "ordinary.stderr"
        r0_wrapper = self.capture / "ordinary-wrapper.sh"
        r0_pidfile.unlink(missing_ok=True)
        r0_stderr.unlink(missing_ok=True)
        r0_wrapper.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$$\" > {shlex.quote(str(r0_pidfile))}\n"
            "exec env "
            f"PYTHONPATH={shlex.quote(str(self.repo / 'tests' / 'hp' / 'helper_restart_acquire_gate') + ':' + str(deployed_share))} "
            f"XDG_RUNTIME_DIR={shlex.quote(runtime_dir)} "
            f"HERDR_SOCKET_PATH={shlex.quote(primary.socket_path)} "
            f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
            f"HP_HELPER_RESTART_ACQUIRE_GATE_DIR={shlex.quote(str(acquire_gate))} "
            f"HP_HELPER_RESTART_ACQUIRE_GATE_PIDFILE={shlex.quote(str(r0_pidfile))} "
            f"HP_HELPER_RESTART_ACQUIRE_GATE_LAUNCHER={shlex.quote(str(launcher))} "
            f"HP_HELPER_RESTART_ACQUIRE_GATE_SOCKET={shlex.quote(primary.socket_path)} "
            f"HP_HELPER_RESTART_ACQUIRE_GATE_STATE_PARENT={shlex.quote(str(primary.store_path.parent))} "
            f"HP_HELPER_RESTART_ACQUIRE_GATE_FIXTURE={shlex.quote(str(fixture_path))} "
            f"{shlex.quote(str(launcher))} run {shlex.quote(str(fixture_path))} "
            f"--record-dir {shlex.quote(str(launch_records))} --label acquirelaunch "
            f"2> {shlex.quote(str(r0_stderr))}\n", encoding="utf-8")
        r0_wrapper.chmod(0o700)
        r0_command = f"cd {shlex.quote(str(self.repo))} && /bin/sh {shlex.quote(str(r0_wrapper))}"
        self.save("ordinary-command.txt", r0_command + "\n")
        r0_start_ns = time.time_ns()
        primary.session_command("ordinary-text", ["pane", "send-text", launch_shell["pane_id"], r0_command],
                                allow_failure=False)
        primary.session_command("ordinary-enter", ["pane", "send-keys", launch_shell["pane_id"], "enter"],
                                allow_failure=False)

        def r0_pid_ready():
            text = r0_pidfile.read_text().strip() if r0_pidfile.exists() else ""
            return int(text) if text.isdigit() else None
        r0_pid = self.wait_until("ordinary launch pid publication", r0_pid_ready, timeout=10.0)
        r0_identity = identity(r0_pid)
        self.recorded_identities["R0"] = r0_identity

        def gate_entered():
            value = read_json(acquire_gate / "entered.json")
            if not value or (value.get("process") or {}) != r0_identity:
                return None
            child = value.get("child_process") or {}
            if not child.get("pid") or not proc_alive(child):
                return None
            return value
        gate = self.wait_until("ordinary acquisition spawn gate entry", gate_entered, timeout=30.0)
        j_identity = gate["child_process"]
        if j_identity == h_identity or not proc_alive(j_identity):
            raise SetupError(f"ordinary replacement J not live/distinct: {j_identity}")
        self.recorded_identities["J"] = j_identity
        j_process = process_info(int(j_identity["pid"]))
        held_acq = read_json(primary.store_path / "helper-acquisition.json")
        held_start_lock = lock_owners(primary.store_path / "helper-start.lock")
        held_helper = self.inspect_helper_state(primary, primary.store_path, "ordinary-held-inspect")
        held_selected = self.scan_selected_helpers(primary.socket_path, primary.store_path.parent)
        held_roundtrip = self.roundtrip(primary, origin, primary_fixture,
                                        f"held-{self.run_id}", "roundtrip-held")
        held_baseline = self.state_now(primary, origin, primary.hp_state["run"]["id"], "ordinary-held")
        held_processes = self.snapshot_processes(primary, origin, primary.hp_state,
                                                 primary.store_path, "ordinary-held-processes")
        held_state = fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "X", "H", "J", "R0")})
        ordinary_held = {
            "time_ns": time.time_ns(),
            "r0_start_ns": r0_start_ns,
            "r0_identity": r0_identity,
            "r0_process": process_info(r0_pid),
            "gate": gate,
            "gate_entry_ns": gate.get("time_ns"),
            "acquisition": held_acq,
            "helper_start_lock": held_start_lock,
            "helper_inspection": held_helper,
            "helper_record": read_json(primary.store_path / "helper.json"),
            "helper_ready": read_json(primary.store_path / "helper-ready.json"),
            "selected_helpers": held_selected,
            "j_identity": j_identity,
            "j_process": j_process,
            "h_live": proc_alive(h_identity),
            "baseline": held_baseline,
            "counter": held_baseline["counter"],
            "runs": held_baseline["runs"],
            "run_files": held_baseline["run_files"],
            "topology": held_baseline["topology"],
            "fixture_record_files": sorted(str(p.relative_to(launch_fixture))
                                           for p in launch_fixture.rglob("*") if p.is_file())
            if launch_fixture.exists() else [],
            "processes": held_processes,
            "state": held_state,
            "roundtrip": held_roundtrip,
            "attempt_paths": held_baseline["attempt_paths"],
        }
        if (not held_acq or held_acq.get("kind") != "ordinary"
                or held_acq.get("process") != r0_identity
                or [x.get("pid") for x in held_start_lock.get("held", [])] != [r0_pid]
                or held_start_lock.get("waiting")
                or any(x.get("pid") != j_identity.get("pid") for x in held_selected)):
            raise SetupError(f"ordinary-held precondition not established: {ordinary_held}")
        self.save("ordinary-held.json", ordinary_held)
        self.save("ordinary-held-processes.json", held_processes)
        self.save("primary-state-held.json", held_state)
        self.save("ordinary-held-roundtrip.json", held_roundtrip)

        # Public restart RB while R0 owns acquisition and J is live.
        busy_gate_dir = self.capture / "busy-gate"
        busy_gate_dir.mkdir(mode=0o700, exist_ok=True)
        busy_log = busy_gate_dir / "signal-log.ndjson"
        busy_log.unlink(missing_ok=True)
        rb_pidfile = self.capture / "restart-b.pid"
        rb_stdout = self.primary_capture / "restart-b.stdout"
        rb_stderr = self.primary_capture / "restart-b.stderr"
        rb_status = self.primary_capture / "restart-b.status"
        rb_wrapper = self.capture / "restart-b-wrapper.sh"
        for path in (rb_pidfile, rb_stdout, rb_stderr, rb_status):
            path.unlink(missing_ok=True)
        busy_gate_path = self.repo / "tests" / "hp" / "helper_restart_busy_gate"
        rb_wrapper.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$$\" > {shlex.quote(str(rb_pidfile))}\n"
            "exec env "
            f"PYTHONPATH={shlex.quote(str(busy_gate_path) + ':' + str(deployed_share))} "
            f"XDG_RUNTIME_DIR={shlex.quote(runtime_dir)} "
            f"HERDR_SOCKET_PATH={shlex.quote(primary.socket_path)} "
            f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
            f"HP_HELPER_RESTART_BUSY_GATE_LOG={shlex.quote(str(busy_log))} "
            f"HP_HELPER_RESTART_BUSY_GATE_PIDFILE={shlex.quote(str(rb_pidfile))} "
            f"HP_HELPER_RESTART_BUSY_GATE_LAUNCHER={shlex.quote(str(launcher))} "
            f"HP_HELPER_RESTART_BUSY_GATE_SOCKET={shlex.quote(primary.socket_path)} "
            f"HP_HELPER_RESTART_BUSY_GATE_STATE_PARENT={shlex.quote(str(primary.store_path.parent))} "
            f"{shlex.quote(str(launcher))} helper restart\n", encoding="utf-8")
        rb_wrapper.chmod(0o700)
        rb_command = (
            f"cd {shlex.quote(str(self.repo))} && /bin/sh {shlex.quote(str(rb_wrapper))} "
            f"> {shlex.quote(str(rb_stdout))} 2> {shlex.quote(str(rb_stderr))} < /dev/null; "
            f"printf '%s\\n' $? > {shlex.quote(str(rb_status))}")
        self.save("restart-b-command.txt", rb_command + "\n")
        rb_start_ns = time.time_ns()
        primary.session_command("restart-b-text", ["pane", "send-text", restart_shell["pane_id"], rb_command],
                                allow_failure=False)
        primary.session_command("restart-b-enter", ["pane", "send-keys", restart_shell["pane_id"], "enter"],
                                allow_failure=False)

        def rb_done():
            text = rb_status.read_text().strip() if rb_status.exists() else ""
            return text if text else None
        rb_status_value = self.wait_until("busy restart B command status", rb_done, timeout=30.0)
        rb_end_ns = time.time_ns()
        rb_stdout_text = rb_stdout.read_text(encoding="utf-8", errors="replace") if rb_stdout.exists() else ""
        rb_stderr_text = rb_stderr.read_text(encoding="utf-8", errors="replace") if rb_stderr.exists() else ""
        gate_events = read_json_lines(busy_log)
        rb_gate_loaded = next((x for x in gate_events if x.get("event") == "gate-loaded"), None)
        if not rb_gate_loaded:
            raise SetupError("busy restart passive gate did not load")
        rb_identity = rb_gate_loaded["process"]
        self.recorded_identities["RB"] = rb_identity
        rb_path, rb_attempt = self.find_attempt(primary.store_path, rb_identity)
        rb_bytes = rb_path.read_bytes()
        rb_hash = hashlib.sha256(rb_bytes).hexdigest()
        rb_after_processes = self.snapshot_processes(primary, origin, primary.hp_state,
                                                     primary.store_path, "busy-return-processes")
        rb_after_state = fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role)
             for role in ("A", "S", "C", "X", "H", "J", "R0", "RB")})
        rb_after_roundtrip = self.roundtrip(primary, origin, primary_fixture,
                                            f"after-busy-{self.run_id}", "roundtrip-after-busy")
        rb_after = self.state_now(primary, origin, primary.hp_state["run"]["id"], "busy-return")
        rb_after.update({
            "return_time_ns": rb_end_ns,
            "start_time_ns": rb_start_ns,
            "rb_identity": rb_identity,
            "rb_process": process_info(int(rb_identity["pid"])),
            "rb_attempt_path": str(rb_path),
            "rb_attempt_hash": rb_hash,
            "rb_attempt": rb_attempt,
            "rb_attempt_stat": self.attempt_stat(rb_path),
            "rb_path_disclosure": self.path_disclosure(rb_attempt),
            "j_identity": j_identity,
            "j_process": process_info(int(j_identity["pid"])),
            "h_live": proc_alive(h_identity),
            "release_exists": (acquire_gate / "release.json").exists(),
            "processes": rb_after_processes,
            "state": rb_after_state,
            "roundtrip": rb_after_roundtrip,
            "fixture_record_files": sorted(str(p.relative_to(launch_fixture))
                                           for p in launch_fixture.rglob("*") if p.is_file())
            if launch_fixture.exists() else [],
        })
        self.save("restart-b-command.json", {
            "command": rb_command, "start_ns": rb_start_ns, "end_ns": rb_end_ns,
            "status_raw": rb_status_value, "stdout": rb_stdout_text, "stderr": rb_stderr_text,
            "pidfile": str(rb_pidfile), "pid": rb_identity.get("pid"),
            "pid_process_after": process_info(int(rb_identity["pid"])),
            "gate_events": gate_events, "gate_loaded": rb_gate_loaded,
            "attempt_path": str(rb_path), "attempt_hash": rb_hash, "attempt": rb_attempt,
            "attempt_stat": self.attempt_stat(rb_path),
            "path_disclosure": self.path_disclosure(rb_attempt),
            "returned_before_release": not (acquire_gate / "release.json").exists(),
        })
        self.save("restart-b-busy.json", rb_after)
        self.save("primary-state-busy.json", rb_after_state)
        self.save("busy-return-roundtrip.json", rb_after_roundtrip)

        # Release the ordinary acquisition gate only after busy evidence capture.
        acquire_release_ns = time.time_ns()
        acquire_release = {"time_ns": acquire_release_ns,
                           "reason": "busy evidence and preserved interaction captured; release real R0 spawn_helper"}
        atomic_json(acquire_gate / "release.json", acquire_release)
        self.save("acquire-release.json", acquire_release)

        def gate_released():
            value = read_json(acquire_gate / "released.json")
            return value if value and (value.get("process") or {}) == r0_identity else None
        gate_released_value = self.wait_until("ordinary acquisition gate released", gate_released, timeout=10.0)
        self.save("ordinary-gate-released.json", gate_released_value)

        # Wait for J publication/ordinary acquisition release and the one new run C2.
        c_run = self.wait_new_run(primary, primary.hp_state["run"]["id"], launch_records, "ordinary new run C2")
        j_ready = self.wait_ready_for(primary, primary.store_path, j_identity, None, source_before, "ordinary J ready")
        c_startup = read_json(launch_records / "startup.json")
        c2_orig = {"pid": c_startup["pid"], "start": c_startup["start"]}
        s_c = c_run["ready"].get("supervisor")
        c_client = c_run["controller"]["process"]
        c2_control = self.find_control_child(int(c_client["pid"]))
        c2_x = ({"pid": c2_control["pid"], "start": c2_control["start"]} if c2_control else None)
        self.recorded_identities.update({
            "C2_ORIG": c2_orig, "S_C": s_c, "C_CLIENT": c_client, "C2_X": c2_x,
        })
        launch_roundtrip = self.roundtrip(
            primary, SimpleNamespace(pane_id=launch_shell["pane_id"]), launch_records,
            f"launch-{self.run_id}", "roundtrip-launch")
        after_ordinary_roundtrip = self.roundtrip(
            primary, origin, primary_fixture, f"after-ordinary-{self.run_id}", "roundtrip-after-ordinary")
        ordinary_post = self.state_now(primary, origin, primary.hp_state["run"]["id"], "ordinary-post")
        ordinary_post_processes = self.snapshot_processes(
            primary, origin, primary.hp_state, primary.store_path, "ordinary-post-processes")
        ordinary_post.update({
            "time_ns": time.time_ns(),
            "r0_identity": r0_identity,
            "r0_process": process_info(r0_pid),
            "j_identity": j_identity,
            "j_process": process_info(int(j_identity["pid"])),
            "j_ready": j_ready,
            "h_live": proc_alive(h_identity),
            "c_run": c_run,
            "c_startup": c_startup,
            "identities": {role: self.recorded_identities.get(role)
                           for role in ("A", "S", "C", "X", "C2_ORIG", "S_C", "C_CLIENT", "C2_X")},
            "processes": ordinary_post_processes,
            "state_original": fresh_state_capture(
                primary.store_path, primary.hp_state["run"]["id"],
                {role: self.recorded_identities.get(role)
                 for role in ("A", "S", "C", "X", "H", "J", "K", "R0")}),
            "state_new": fresh_state_capture(
                primary.store_path, c_run["run_id"],
                {role: self.recorded_identities.get(role)
                 for role in ("C2_ORIG", "S_C", "C_CLIENT", "C2_X", "J")}),
            "roundtrip_launch": launch_roundtrip,
            "roundtrip_original": after_ordinary_roundtrip,
            "fixture_launch_files": sorted(str(p.relative_to(launch_fixture))
                                           for p in launch_fixture.rglob("*") if p.is_file()),
        })
        self.save("ordinary-post.json", ordinary_post)
        self.save("primary-state-ordinary.json", ordinary_post["state_original"])
        self.save("primary-state-new-run.json", ordinary_post["state_new"])
        self.save("ordinary-launch-roundtrip.json", launch_roundtrip)

        # Later explicit restart RB2; pre-spawn gate proves J absent before K.
        rb2_gate = self.capture / "rb2-gate"
        if rb2_gate.exists():
            raise SetupError("rb2 spawn gate directory unexpectedly pre-exists")
        rb2_pidfile = self.capture / "restart-c.pid"
        rb2_stdout = self.primary_capture / "restart-c.stdout"
        rb2_stderr = self.primary_capture / "restart-c.stderr"
        rb2_status = self.primary_capture / "restart-c.status"
        rb2_wrapper = self.capture / "restart-c-wrapper.sh"
        for path in (rb2_pidfile, rb2_stdout, rb2_stderr, rb2_status):
            path.unlink(missing_ok=True)
        retry_gate_path = self.repo / "tests" / "hp" / "helper_restart_retry_spawn_gate"
        rb2_wrapper.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$$\" > {shlex.quote(str(rb2_pidfile))}\n"
            "exec env "
            f"PYTHONPATH={shlex.quote(str(retry_gate_path) + ':' + str(deployed_share))} "
            f"XDG_RUNTIME_DIR={shlex.quote(runtime_dir)} "
            f"HERDR_SOCKET_PATH={shlex.quote(primary.socket_path)} "
            f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
            f"HP_HELPER_RESTART_RETRY_SPAWN_GATE_DIR={shlex.quote(str(rb2_gate))} "
            f"HP_HELPER_RESTART_RETRY_SPAWN_GATE_LIBRARY={shlex.quote(str(deployed_share))} "
            f"{shlex.quote(str(launcher))} helper restart\n", encoding="utf-8")
        rb2_wrapper.chmod(0o700)
        rb2_command = (
            f"cd {shlex.quote(str(self.repo))} && /bin/sh {shlex.quote(str(rb2_wrapper))} "
            f"> {shlex.quote(str(rb2_stdout))} 2> {shlex.quote(str(rb2_stderr))} < /dev/null; "
            f"printf '%s\\n' $? > {shlex.quote(str(rb2_status))}")
        self.save("restart-c-command.txt", rb2_command + "\n")
        rb2_start_ns = time.time_ns()
        primary.session_command("restart-c-text", ["pane", "send-text", restart_shell["pane_id"], rb2_command],
                                allow_failure=False)
        primary.session_command("restart-c-enter", ["pane", "send-keys", restart_shell["pane_id"], "enter"],
                                allow_failure=False)

        def rb2_pid_ready():
            text = rb2_pidfile.read_text().strip() if rb2_pidfile.exists() else ""
            return int(text) if text.isdigit() else None
        rb2_pid = self.wait_until("later restart C pid publication", rb2_pid_ready, timeout=10.0)
        rb2_identity = identity(rb2_pid)
        self.recorded_identities["RB2"] = rb2_identity

        def rb2_gate_entered():
            value = read_json(rb2_gate / "entered.json")
            proc = (value or {}).get("process") or {}
            if (not value or proc.get("pid") != rb2_identity.get("pid")
                    or str(proc.get("start")) != str(rb2_identity.get("start"))):
                return None
            return value
        rb2_gate_entry = self.wait_until("later restart C pre-spawn gate entry", rb2_gate_entered, timeout=20.0)
        rb2_path, rb2_pre_attempt = self.find_attempt(primary.store_path, rb2_identity,
                                                     exclude={str(rb_path)})
        rb2_pre_hash = sha256(rb2_path)
        rb2_pre_state = self.state_now(primary, origin, primary.hp_state["run"]["id"], "restart-c-pre-spawn")
        rb2_pre_helper = self.inspect_helper_state(primary, primary.store_path, "restart-c-pre-spawn-inspect")
        rb2_pre_lifetime = lock_owners(primary.store_path / "helper.lock")
        rb2_pre_selected = self.scan_selected_helpers(primary.socket_path, primary.store_path.parent)
        rb2_pre_processes = self.snapshot_processes(primary, origin, primary.hp_state,
                                                    primary.store_path, "restart-c-pre-spawn-processes")
        rb2_pre_spawn = {
            "time_ns": time.time_ns(),
            "rb2_start_ns": rb2_start_ns,
            "rb2_identity": rb2_identity,
            "rb2_process": process_info(rb2_pid),
            "gate": rb2_gate_entry,
            "attempt_path": str(rb2_path),
            "attempt_hash": rb2_pre_hash,
            "attempt": rb2_pre_attempt,
            "attempt_stat": self.attempt_stat(rb2_path),
            "path_disclosure": self.path_disclosure(rb2_pre_attempt),
            "j_identity": j_identity,
            "j_process": process_info(int(j_identity["pid"])),
            "j_live": proc_alive(j_identity),
            "selected_helpers": rb2_pre_selected,
            "helper_inspection": rb2_pre_helper,
            "lifetime_lock": rb2_pre_lifetime,
            "helper_start_lock": rb2_pre_state["helper_start_lock"],
            "acquisition": rb2_pre_state["acquisition"],
            "acquisition_exists": rb2_pre_state["acquisition_exists"],
            "helper_record": rb2_pre_state["helper_record"],
            "helper_ready": rb2_pre_state["helper_ready"],
            "state": rb2_pre_state,
            "processes": rb2_pre_processes,
        }
        self.save("restart-c-pre-spawn.json", rb2_pre_spawn)
        self.save("restart-c-pre-spawn-processes.json", rb2_pre_processes)

        atomic_json(rb2_gate / "release.json", {
            "time_ns": time.time_ns(),
            "reason": "J absence and free lifetime lock captured at RB2 pre-spawn gate",
        })

        def rb2_done():
            text = rb2_status.read_text().strip() if rb2_status.exists() else ""
            return text if text else None
        rb2_status_value = self.wait_until("later restart C command status", rb2_done, timeout=30.0)
        rb2_end_ns = time.time_ns()
        rb2_stdout_text = rb2_stdout.read_text(encoding="utf-8", errors="replace") if rb2_stdout.exists() else ""
        rb2_stderr_text = rb2_stderr.read_text(encoding="utf-8", errors="replace") if rb2_stderr.exists() else ""
        rb2_path, rb2_attempt = self.find_attempt(primary.store_path, rb2_identity,
                                                  exclude={str(rb_path)})
        rb2_after_hash = sha256(rb2_path)
        k_identity = (rb2_attempt.get("new") or {}).get("process")
        if k_identity:
            self.recorded_identities["K"] = k_identity
        k_ready = None
        if k_identity:
            try:
                k_ready = self.wait_ready_for(primary, primary.store_path, k_identity,
                                              rb2_attempt.get("attempt_id"), source_before, "later K ready")
            except SetupError:
                k_ready = None
        rb2_released_gate = read_json(rb2_gate / "released.json")
        rb2_command = {
            "command": rb2_command, "start_ns": rb2_start_ns, "end_ns": rb2_end_ns,
            "status_raw": rb2_status_value, "stdout": rb2_stdout_text, "stderr": rb2_stderr_text,
            "pidfile": str(rb2_pidfile), "pid": rb2_pid,
            "pid_process_after": process_info(rb2_pid),
            "gate_entered": rb2_gate_entry, "gate_released": rb2_released_gate,
            "attempt_path": str(rb2_path), "attempt_hash": rb2_after_hash,
            "attempt_pre_hash": rb2_pre_hash, "attempt": rb2_attempt,
            "attempt_stat": self.attempt_stat(rb2_path),
            "path_disclosure": self.path_disclosure(rb2_attempt),
            "k_identity": k_identity,
            "k_process": process_info(int(k_identity["pid"])) if k_identity else None,
            "k_live": proc_alive(k_identity) if k_identity else False,
            "k_ready": k_ready,
        }
        self.save("restart-c-command.json", rb2_command)

        final_roundtrip_original = self.roundtrip(
            primary, origin, primary_fixture, f"final-original-{self.run_id}", "roundtrip-final-original")
        final_roundtrip_new = self.roundtrip(
            primary, SimpleNamespace(pane_id=launch_shell["pane_id"]), launch_records,
            f"final-new-{self.run_id}", "roundtrip-final-new")
        final_state = self.state_now(primary, origin, primary.hp_state["run"]["id"], "final")
        final_original_state = fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role)
             for role in ("A", "S", "C", "X", "H", "J", "K", "R0")})
        final_new_state = fresh_state_capture(
            primary.store_path, c_run["run_id"],
            {role: self.recorded_identities.get(role)
             for role in ("C2_ORIG", "S_C", "C_CLIENT", "C2_X", "J", "K")})
        final_processes = self.snapshot_processes(primary, origin, primary.hp_state,
                                                  primary.store_path, "final-processes")
        deployment_after = manifest(old_primary)
        source_after = helper_source_hash(old_primary)
        repo_source_after = helper_source_hash(self.repo)
        atomic_json(self.capture / "deployment-after.json", deployment_after)
        self.save("source-after.json", {"deployment": source_after, "repo": repo_source_after,
                                        "deployment_matches_repo":
                                        source_after.get("sha256") == repo_source_after.get("sha256")})
        final = {
            "time_ns": time.time_ns(),
            "state": final_state,
            "processes": final_processes,
            "state_original": final_original_state,
            "state_new": final_new_state,
            "identities": {role: self.recorded_identities.get(role)
                           for role in ("A", "S", "C", "X", "H", "J", "K", "R0", "RB", "RB2",
                                        "C2_ORIG", "S_C", "C_CLIENT", "C2_X")},
            "origin": {"workspace_id": origin.workspace_id, "tab_id": origin.tab_id,
                       "pane_id": origin.pane_id, "terminal_id": origin.terminal_id,
                       "label": origin.label},
            "launch_shell": launch_shell, "restart_shell": restart_shell,
            "c_run": c_run,
            "c_startup": c_startup,
            "j_identity": j_identity, "j_process": process_info(int(j_identity["pid"])),
            "k_identity": k_identity,
            "k_process": process_info(int(k_identity["pid"])) if k_identity else None,
            "k_live": proc_alive(k_identity) if k_identity else False,
            "k_ready": k_ready,
            "helper_state": final_state["helper_state"],
            "helper_record": final_state["helper_record"],
            "helper_ready": final_state["helper_ready"],
            "selected_helpers": final_state["selected_helpers"],
            "rb_busy_attempt_path": str(rb_path),
            "rb_busy_attempt_hash": rb_hash,
            "rb_busy_attempt_unchanged": sha256(rb_path) == rb_hash,
            "rb2_attempt_path": str(rb2_path),
            "rb2_attempt_hash": rb2_after_hash,
            "roundtrip_original": final_roundtrip_original,
            "roundtrip_new": final_roundtrip_new,
            "counter": final_state["counter"],
            "runs": final_state["runs"],
            "run_files": final_state["run_files"],
            "deployment_after": deployment_after,
            "source_after": source_after,
            "repo_source_after": repo_source_after,
            "control_env_final": self.control_environment_check(self.recorded_identities, "final"),
        }
        self.save("final.json", final)
        self.save("primary-state-final.json", final_original_state)
        self.save("primary-state-new-final.json", final_new_state)
        self.save("final-original-roundtrip.json", final_roundtrip_original)
        self.save("final-new-roundtrip.json", final_roundtrip_new)
        self.save("traces.json", {
            "branch": "acquire-busy",
            "ordinary_held": ordinary_held,
            "restart_b_busy": rb_after,
            "ordinary_post": ordinary_post,
            "restart_c_pre_spawn": rb2_pre_spawn,
            "restart_c": rb2_command,
            "final": final,
            "identities": self.recorded_identities,
        })
        self.stages.update({
            "branch": "acquire-busy",
            "rb_status": rb_status_value,
            "rb2_status": rb2_status_value,
            "rb_returned_before_release": bool(rb_status_value is not None and not rb_after["release_exists"]),
            "gate_entry_ns": gate.get("time_ns"),
            "release_ns": acquire_release_ns,
            "j_identity": j_identity,
            "k_identity": k_identity,
            "c_run_id": c_run["run_id"],
            "rb2_gate_entered": rb2_gate_entry,
        })
        self.branch = "acquire-busy"
        self.save("scenario.json", {
            "ok": True, "branch": "acquire-busy", "run_id": self.run_id,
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
        print(f"HELPER_RESTART_ACQUIRE_BUSY_ERROR: {driver.error}", file=sys.stderr)
        driver.save("scenario.json", {
            "ok": False, "branch": "acquire-busy", "error": driver.error,
            "run_id": driver.run_id, "deployments": driver.deployments,
            "stages": driver.stages, "identities": driver.recorded_identities,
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
