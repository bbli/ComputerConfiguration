#!/usr/bin/env python3
"""Real owned HELPER-RESTART-LATER scenario: two sequential explicit restarts.

The same stable deployed candidate D owns one original Herdr server, original
fixture, supervisor, active hp client/controller and backing. A real A restart
stops initial helper H and establishes ready J. After A returns and releases
coordination, a separate real B restart stops J and establishes distinct K.
No source update occurs between A and B; both must preserve the original work.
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

from tests.hp.helper_restart_busy_driver import Driver as BusyDriver  # noqa: E402
from tests.hp.helper_restart_cancel_after_start_driver import helper_source_hash  # noqa: E402
from tests.hp.helper_restart_dead_driver import (  # noqa: E402
    HelperRuntime,
    atomic_json,
    fd_contains,
    identity,
    install_candidate,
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
from tests.hp.place_a_support import Deadline, SetupError  # noqa: E402


class Driver(BusyDriver):
    def __init__(self, args: argparse.Namespace):
        super().__init__(args)
        self.branch = "later"

    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HELPER_RESTART_LATER: {time.time():.6f} {message}\n")

    def cleanup(self) -> None:
        super().cleanup()
        for role in ("O", "X", "M", "U"):
            if self.recorded_identities.get(role):
                self.extra_cleanup[role] = self.cleanup_exact_identity(
                    role, self.recorded_identities.get(role))
        self.save("cleanup.json", self.extra_cleanup)

    def capture_rendered(self, primary: HelperRuntime, origin, run: dict[str, Any], tag: str) -> dict[str, Any]:
        outer = primary.tmux_capture(f"{tag}-outer")
        origin_payload, origin_text = primary.pane_read(f"{tag}-origin", origin.pane_id, source="visible", fmt="ansi")
        backing_payload, backing_text = primary.pane_read(f"{tag}-backing", run["pane_id"], source="visible", fmt="ansi")
        (self.capture / f"{tag}-outer.txt").write_bytes(outer.stdout or b"")
        self.save(f"{tag}-origin.json", {"payload": origin_payload, "text": origin_text})
        self.save(f"{tag}-backing.json", {"payload": backing_payload, "text": backing_text})
        return {"outer_path": str(self.capture / f"{tag}-outer.txt"),
                "origin_path": str(self.capture / f"{tag}-origin.json"),
                "backing_path": str(self.capture / f"{tag}-backing.json"),
                "outer_status": outer.returncode}

    def capture_light_state(self, primary: HelperRuntime, origin, run: dict[str, Any], store: Path,
                            tag: str, roles: dict[str, Any]) -> dict[str, Any]:
        helper_state = self.inspect_helper_state(primary, store, f"{tag}-helper")
        state = fresh_state_capture(store, run["id"], {k: roles.get(k) for k in
                                                        ("O", "S", "C", "X", "H", "J", "K", "RA", "RB")})
        return {
            "time_ns": time.time_ns(),
            "tag": tag,
            "helper_state": helper_state,
            "helper_record": read_json(store / "helper.json"),
            "helper_ready": read_json(store / "helper-ready.json"),
            "reconcile_status": read_json(store / "reconcile-status.json"),
            "helper_start_lock": lock_owners(store / "helper-start.lock") if (store / "helper-start.lock").exists()
                                  else {"exists": False, "held": [], "waiting": []},
            "acquisition_exists": (store / "helper-acquisition.json").exists(),
            "acquisition": read_json(store / "helper-acquisition.json"),
            "selected_helpers": self.scan_selected_helpers(primary.helper_socket_path or primary.socket_path,
                                                             store.parent),
            "attempt_paths": [str(p) for p in sorted((store / "helper-commands").glob("*/attempt.json"))],
            "state": state,
        }

    def launch_restart(self, primary: HelperRuntime, m_shell: dict[str, Any], deployed: Path,
                       primary_fixture: Path, tag: str) -> dict[str, Any]:
        launcher = deployed / ".local" / "bin" / "hp"
        runtime_dir = str(primary.private / "runtime")
        wrapper = self.capture / f"{tag}-wrapper.sh"
        pidfile = self.capture / f"{tag}.pid"
        stdout = self.primary_capture / f"{tag}.stdout"
        stderr = self.primary_capture / f"{tag}.stderr"
        status = self.primary_capture / f"{tag}.status"
        for path in (pidfile, stdout, stderr, status):
            path.unlink(missing_ok=True)
        wrapper.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$$\" > {shlex.quote(str(pidfile))}\n"
            "exec env "
            f"XDG_RUNTIME_DIR={shlex.quote(runtime_dir)} "
            f"HERDR_SOCKET_PATH={shlex.quote(primary.socket_path)} "
            f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
            f"{shlex.quote(str(launcher))} helper restart\n", encoding="utf-8")
        wrapper.chmod(0o700)
        command = (
            f"cd {shlex.quote(str(self.repo))} && /bin/sh {shlex.quote(str(wrapper))} "
            f"> {shlex.quote(str(stdout))} 2> {shlex.quote(str(stderr))} < /dev/null; "
            f"printf '%s\\n' $? > {shlex.quote(str(status))}")
        self.save(f"{tag}-command.txt", command + "\n")
        start_ns = time.time_ns()
        primary.session_command(f"{tag}-text", ["pane", "send-text", m_shell["pane_id"], command], allow_failure=False)
        primary.session_command(f"{tag}-enter", ["pane", "send-keys", m_shell["pane_id"], "enter"], allow_failure=False)

        def status_ready():
            text = status.read_text().strip() if status.exists() else ""
            return text if text else None
        try:
            status_value = self.wait_until(f"{tag} command status", status_ready, timeout=30.0)
        except SetupError:
            status_value = None
        end_ns = time.time_ns()
        pid_text = pidfile.read_text().strip() if pidfile.exists() else ""
        pid = int(pid_text) if pid_text.isdigit() else None
        return {
            "tag": tag,
            "start_ns": start_ns,
            "end_ns": end_ns,
            "status_raw": status_value,
            "stdout": stdout.read_text(encoding="utf-8", errors="replace") if stdout.exists() else "",
            "stderr": stderr.read_text(encoding="utf-8", errors="replace") if stderr.exists() else "",
            "pidfile": str(pidfile),
            "pid": pid,
            "pid_process_after": process_info(pid) if pid else None,
            "command_path": str(self.capture / f"{tag}-command.txt"),
        }

    def find_attempt(self, store: Path, pid: int | None, exclude: set[str]) -> tuple[Path, dict[str, Any]]:
        files = sorted((store / "helper-commands").glob("*/attempt.json"))
        for path in files:
            if str(path) in exclude:
                continue
            value = read_json(path)
            if not value:
                continue
            if pid is not None and (value.get("process") or {}).get("pid") == pid:
                return path, value
        raise SetupError(f"attempt record not found for command pid {pid} (files={[str(x) for x in files]})")

    def wait_j_or_k_ready(self, primary: HelperRuntime, store: Path, identity_value: dict[str, Any],
                          attempt_id: str, source: dict[str, Any], label: str) -> dict[str, Any]:
        def ready():
            ready_value = read_json(store / "helper-ready.json")
            helper = read_json(store / "helper.json")
            helper_state = self.inspect_helper_state(primary, store, f"{label}-helper-check", save=False)
            if (ready_value and ready_value.get("process") == identity_value
                    and ready_value.get("attempt_id") == attempt_id
                    and ready_value.get("server") == f"{os.path.realpath(primary.socket_path)}:"
                                                      f"{socket_identity(primary.socket_path)['dev']}:"
                                                      f"{socket_identity(primary.socket_path)['ino']}"
                    and ready_value.get("source") == source
                    and ready_value.get("subscription_acknowledged")
                    and ready_value.get("initial_pass_completed")
                    and proc_alive(identity_value)
                    and helper_state["helper_live"]
                    and (helper_state["helper"] or {}).get("process") == identity_value
                    and [x["pid"] for x in (helper_state["lifetime_lock"].get("held") or [])] == [int(identity_value["pid"])]
                    and not helper_state["lifetime_lock"].get("waiting")
                    and helper_state["fd_has_lock"]):
                return {"ready": ready_value, "helper": helper, "helper_state": helper_state}
            return None
        return self.wait_until(label, ready, timeout=20.0)

    def run(self) -> None:
        deployed = self.capture / "deployment-primary"
        (deployed / ".local" / "bin").mkdir(parents=True, exist_ok=True)
        install_candidate(self.repo, deployed)
        deployment_before = manifest(deployed)
        source_before = helper_source_hash(deployed)
        repo_source_before = helper_source_hash(self.repo)
        self.save("deployment-before.json", deployment_before)
        self.save("source-before.json", {"deployment": source_before, "repo": repo_source_before})

        primary = HelperRuntime(self.repo, self.primary_capture)
        primary.hp_bin = str(deployed / ".local" / "bin" / "hp")
        self.primary = primary
        primary.start_server()
        origin = primary.create_origin(f"HelperRestartLater{self.run_id}", "Editor")
        primary.start_neovim(origin)
        primary.store_path = socket_store(primary.socket_path, primary.private / "runtime")
        primary.helper_socket_path = primary.socket_path
        primary_fixture = self.primary_capture / "fixture"
        primary_fixture.mkdir(exist_ok=True)
        self.export_shell(primary, origin, {
            "HERDR_SOCKET_PATH": primary.socket_path,
            "XDG_RUNTIME_DIR": str(primary.private / "runtime"),
            "FIXTURE_RECORD_DIR": str(primary_fixture),
        }, "primary-export")
        self.launch_old(primary, origin, deployed, primary_fixture, "primary", self.primary_capture)
        fixture_start = self.wait_fixture(primary_fixture, "primary-startup")
        self.recorded_identities["O"] = {"pid": fixture_start["startup"]["pid"],
                                         "start": fixture_start["startup"]["start"]}
        self.recorded_identities["S"] = primary.hp_state["ready"]["supervisor"]
        self.recorded_identities["C"] = primary.hp_state["controller"]["process"]
        control_child = self.find_control_child(int(self.recorded_identities["C"]["pid"]))
        self.recorded_identities["X"] = (
            {"pid": control_child["pid"], "start": control_child["start"]} if control_child else None)

        def expected_initial_helper():
            value = self.inspect_helper_state(primary, primary.store_path, f"h-wait-{time.time_ns()}", save=False)
            helper_process = (value["helper"] or {}).get("process") or {}
            argv = (value["process"] or {}).get("argv") or []
            owned = (
                value["helper_live"] and len(value["lifetime_lock"].get("held", [])) == 1
                and not value["lifetime_lock"].get("waiting") and value["fd_has_lock"]
                and value["lifetime_lock"]["held"][0]["pid"] == helper_process.get("pid")
                and len(argv) == 5 and argv[2:5] == [
                    "_helper", primary.socket_path, str(primary.store_path.parent)])
            return value if owned else None
        h_info = self.wait_until("initial helper H kernel ownership", expected_initial_helper)
        h_identity = {"pid": h_info["helper"]["process"]["pid"], "start": h_info["helper"]["process"]["start"]}
        self.recorded_identities["H"] = h_identity
        h_argv = h_info["process"]["argv"]
        if not Path(h_argv[1]).resolve().is_relative_to(deployed.resolve()):
            raise SetupError(f"initial helper H is not from stable deployment D: {h_argv}")
        if (primary.store_path / "helper-acquisition.json").exists():
            raise SetupError("unexpected active helper acquisition at baseline")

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

        # Ordinary unrelated managed pane U and restart invocation shell M.
        m_shell = self.make_restart_shell(primary, origin, "RestartShellLater", "m-shell")
        u_shell = self.make_restart_shell(primary, origin, "OrdinaryWorkLater", "u-shell")
        m_pid = primary._process_info("m-shell-pid", m_shell["pane_id"]).get("shell_pid")
        u_pid = primary._process_info("u-shell-pid", u_shell["pane_id"]).get("shell_pid")
        if not m_pid or not u_pid:
            raise SetupError("restart or ordinary shell pid unavailable")
        self.recorded_identities["M"] = identity(int(m_pid))
        self.recorded_identities["U"] = identity(int(u_pid))

        before_nonce = f"before-later-{self.run_id}"
        before_roundtrip = self.roundtrip(primary, origin, primary_fixture, before_nonce, "roundtrip-before")
        primary_pre = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "primary-pre")
        if not all(primary_pre[role]["live"] for role in ("helper", "supervisor", "original", "client")):
            raise SetupError("primary pre-restart preserved process set not all live")
        if not primary_pre.get("control_child"):
            raise SetupError("primary established control child missing")
        rendered_pre = self.capture_rendered(primary, origin, primary.hp_state["run"], "pre")
        pre_state = fresh_state_capture(primary.store_path, primary.hp_state["run"]["id"], {
            role: self.recorded_identities.get(role) for role in ("O", "S", "C", "X", "H")
        })
        pre = {
            "time_ns": time.time_ns(),
            "primary_session": {"name": primary.session_name, "socket_path": primary.socket_path,
                                "session_dir": str(primary.session_dir), "tmux_socket": primary.tmux_socket,
                                "tmux_session": primary.tmux_session, "tmux_session_id": primary.tmux_session_id,
                                "tui_pane_id": primary.tui_pane_id},
            "socket_identity": socket_identity(primary.socket_path),
            "state_root": str(primary.store_path),
            "deployment": str(deployed),
            "deployment_manifest": deployment_before,
            "helper_source": source_before,
            "repo_source": repo_source_before,
            "helper": h_info,
            "helper_argv": h_argv,
            "helper_start_wall": start_wall(h_identity),
            "helper_start_lock": lock_owners(primary.store_path / "helper-start.lock")
                                  if (primary.store_path / "helper-start.lock").exists()
                                  else {"exists": False, "held": [], "waiting": []},
            "acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "pending_terminal_or_retirement": pending_files,
            "run_files": {p.name: sorted(x.name for x in p.iterdir())
                          for p in sorted((primary.store_path / "runs").iterdir()) if p.is_dir()},
            "origin": {"workspace_id": origin.workspace_id, "tab_id": origin.tab_id,
                       "pane_id": origin.pane_id, "terminal_id": origin.terminal_id, "label": origin.label},
            "restart_shell": m_shell,
            "unrelated_shell": u_shell,
            "run_id": primary.hp_state["run"]["id"],
            "run": primary.hp_state["run"],
            "run_record": primary.hp_state,
            "fixture_startup": fixture_start["startup"],
            "before_roundtrip": before_roundtrip,
            "processes": primary_pre,
            "rendered": rendered_pre,
            "counter": read_json(primary.store_path / "counter.json"),
        }
        self.save("primary-pre.json", pre)
        self.save("primary-state-pre.json", pre_state)
        self.start_watcher(primary, primary.store_path, h_identity)

        # A: first explicit restart after initial helper H.
        a_cmd = self.launch_restart(primary, m_shell, deployed, primary_fixture, "restart-a")
        self.save("restart-a.json", a_cmd)
        if a_cmd["status_raw"] != "0":
            raise SetupError(f"A restart did not return success: {a_cmd}")
        a_path, a_attempt = self.find_attempt(primary.store_path, a_cmd["pid"], set())
        self.recorded_identities["RA"] = a_attempt.get("process")
        a_bytes = a_path.read_bytes()
        a_hash = hashlib.sha256(a_bytes).hexdigest()
        j_identity = (a_attempt.get("new") or {}).get("process")
        if not j_identity or j_identity == h_identity or not proc_alive(j_identity):
            raise SetupError(f"A did not establish distinct live J: {a_attempt}")
        self.recorded_identities["J"] = j_identity
        j_ready = self.wait_j_or_k_ready(primary, primary.store_path, j_identity,
                                         a_attempt["attempt_id"], source_before, "A replacement J ready")

        def a_released():
            acq = primary.store_path / "helper-acquisition.json"
            lock = lock_owners(primary.store_path / "helper-start.lock") if (primary.store_path / "helper-start.lock").exists() else {"held": [], "waiting": []}
            if not acq.exists() and not lock.get("held") and not lock.get("waiting"):
                return {"lock": lock, "acquisition_exists": False}
            return None
        a_release = self.wait_until("A coordination release", a_released, timeout=10.0)
        a_roundtrip = self.roundtrip(primary, origin, primary_fixture, f"after-a-{self.run_id}", "roundtrip-after-a")
        a_state = fresh_state_capture(primary.store_path, primary.hp_state["run"]["id"], {
            role: self.recorded_identities.get(role) for role in ("O", "S", "C", "X", "H", "J", "RA")
        })
        a_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "after-a")
        a_helper = self.inspect_helper_state(primary, primary.store_path, "after-a-helper")
        after_a = {
            "time_ns": time.time_ns(),
            "command": a_cmd,
            "attempt_path": str(a_path),
            "attempt_hash": a_hash,
            "attempt": a_attempt,
            "attempt_stat": self.save_attempt_stat(a_path),
            "path_disclosure": self.path_disclosure(a_attempt),
            "release": a_release,
            "helper_start_lock": lock_owners(primary.store_path / "helper-start.lock")
                                  if (primary.store_path / "helper-start.lock").exists()
                                  else {"held": [], "waiting": []},
            "acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "helper_state": a_helper,
            "helper_record": read_json(primary.store_path / "helper.json"),
            "ready": j_ready["ready"],
            "selected_helpers": self.scan_selected_helpers(primary.socket_path, primary.store_path.parent),
            "roundtrip": a_roundtrip,
            "state": a_state,
            "processes": a_processes,
            "counter": read_json(primary.store_path / "counter.json"),
            "attempt_paths": [str(p) for p in sorted((primary.store_path / "helper-commands").glob("*/attempt.json"))],
        }
        self.save("after-a.json", after_a)
        self.save("primary-state-after-a.json", a_state)

        # B: separate intentional later restart after A has returned and released.
        pre_b_time = time.time_ns()
        pre_b = {
            "time_ns": pre_b_time,
            "a_end_ns": a_cmd["end_ns"],
            "a_attempt_path": str(a_path),
            "a_attempt_hash": a_hash,
            "j_identity": j_identity,
            "j_process": process_info(int(j_identity["pid"])),
            "helper_state": self.inspect_helper_state(primary, primary.store_path, "pre-b-helper"),
            "helper_start_lock": lock_owners(primary.store_path / "helper-start.lock")
                                  if (primary.store_path / "helper-start.lock").exists()
                                  else {"held": [], "waiting": []},
            "acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "attempt_paths": [str(p) for p in sorted((primary.store_path / "helper-commands").glob("*/attempt.json"))],
            "pending_terminal_or_retirement": pending_files,
            "counter": read_json(primary.store_path / "counter.json"),
            "processes": self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "pre-b"),
        }
        if pre_b["acquisition_exists"] or pre_b["helper_start_lock"].get("held") or pre_b["helper_start_lock"].get("waiting"):
            raise SetupError(f"coordination not released before B: {pre_b}")
        self.save("later-pre-b.json", pre_b)

        b_cmd = self.launch_restart(primary, m_shell, deployed, primary_fixture, "restart-b")
        self.save("restart-b.json", b_cmd)
        if b_cmd["status_raw"] != "0":
            raise SetupError(f"B restart did not return success: {b_cmd}")
        b_path, b_attempt = self.find_attempt(primary.store_path, b_cmd["pid"], {str(a_path)})
        self.recorded_identities["RB"] = b_attempt.get("process")
        b_bytes = b_path.read_bytes()
        b_hash = hashlib.sha256(b_bytes).hexdigest()
        k_identity = (b_attempt.get("new") or {}).get("process")
        if not k_identity or k_identity in (h_identity, j_identity) or not proc_alive(k_identity):
            raise SetupError(f"B did not establish distinct live K: {b_attempt}")
        self.recorded_identities["K"] = k_identity
        k_ready = self.wait_j_or_k_ready(primary, primary.store_path, k_identity,
                                         b_attempt["attempt_id"], source_before, "B replacement K ready")
        b_release = self.wait_until("B coordination release", a_released, timeout=10.0)

        b_roundtrip = self.roundtrip(primary, origin, primary_fixture, f"after-b-{self.run_id}", "roundtrip-after-b")
        b_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "after-b")
        b_state = fresh_state_capture(primary.store_path, primary.hp_state["run"]["id"], {
            role: self.recorded_identities.get(role) for role in ("O", "S", "C", "X", "H", "J", "K", "RA", "RB")
        })
        b_helper = self.inspect_helper_state(primary, primary.store_path, "after-b-helper")
        after_b = {
            "time_ns": time.time_ns(),
            "command": b_cmd,
            "attempt_path": str(b_path),
            "attempt_hash": b_hash,
            "attempt": b_attempt,
            "attempt_stat": self.save_attempt_stat(b_path),
            "path_disclosure": self.path_disclosure(b_attempt),
            "release": b_release,
            "helper_start_lock": lock_owners(primary.store_path / "helper-start.lock")
                                  if (primary.store_path / "helper-start.lock").exists()
                                  else {"held": [], "waiting": []},
            "acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "helper_state": b_helper,
            "helper_record": read_json(primary.store_path / "helper.json"),
            "ready": k_ready["ready"],
            "selected_helpers": self.scan_selected_helpers(primary.socket_path, primary.store_path.parent),
            "roundtrip": b_roundtrip,
            "state": b_state,
            "processes": b_processes,
            "counter": read_json(primary.store_path / "counter.json"),
            "attempt_paths": [str(p) for p in sorted((primary.store_path / "helper-commands").glob("*/attempt.json"))],
            "a_attempt_unchanged": hashlib.sha256(a_path.read_bytes()).hexdigest() == a_hash,
            "a_attempt": read_json(a_path),
        }
        self.save("after-b.json", after_b)
        self.save("primary-state-after-b.json", b_state)

        # Bounded post-return window: two fresh samples >= 0.5 s apart.
        window1 = self.capture_light_state(primary, origin, primary.hp_state["run"], primary.store_path, "post-b-1",
                                           self.recorded_identities)
        time.sleep(0.65)
        window2 = self.capture_light_state(primary, origin, primary.hp_state["run"], primary.store_path, "post-b-2",
                                           self.recorded_identities)
        self.save("post-return-window.json", {"samples": [window1, window2],
                                               "elapsed_ns": window2["time_ns"] - window1["time_ns"]})

        rendered_final = self.capture_rendered(primary, origin, primary.hp_state["run"], "final")
        final_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "later-final")
        final_processes["M_process"] = process_info(int(self.recorded_identities["M"]["pid"]))
        final_processes["U_process"] = process_info(int(self.recorded_identities["U"]["pid"]))
        final_state = fresh_state_capture(primary.store_path, primary.hp_state["run"]["id"], {
            role: self.recorded_identities.get(role) for role in ("O", "S", "C", "X", "H", "J", "K", "RA", "RB")
        })
        final_helper = self.inspect_helper_state(primary, primary.store_path, "later-final-helper")
        deployment_after = manifest(deployed)
        source_after = helper_source_hash(deployed)
        repo_source_after = helper_source_hash(self.repo)
        self.save("deployment-after.json", deployment_after)
        self.save("source-hashes.json", {
            "deployment_before": source_before, "deployment_after": source_after,
            "repo_before": repo_source_before, "repo_after": repo_source_after,
            "deployment_matches_repo": source_after.get("sha256") == repo_source_after.get("sha256"),
            "deployment_unchanged": deployment_before == deployment_after,
        })
        final = {
            "time_ns": time.time_ns(),
            "helper_state": final_helper,
            "helper_record": read_json(primary.store_path / "helper.json"),
            "ready": k_ready["ready"],
            "helper_start_lock": lock_owners(primary.store_path / "helper-start.lock")
                                  if (primary.store_path / "helper-start.lock").exists()
                                  else {"held": [], "waiting": []},
            "acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "attempt_paths": [str(p) for p in sorted((primary.store_path / "helper-commands").glob("*/attempt.json"))],
            "selected_helpers": self.scan_selected_helpers(primary.socket_path, primary.store_path.parent),
            "processes": final_processes,
            "state": final_state,
            "roundtrip": b_roundtrip,
            "rendered": rendered_final,
            "counter": read_json(primary.store_path / "counter.json"),
            "helper_source": source_after,
            "deployment_manifest": deployment_after,
        }
        self.save("later-final.json", final)
        self.save("primary-state-final.json", final_state)
        self.save("watcher-final.json", self.watcher_records)
        self.save("traces.json", {
            "branch": "later", "pre": pre, "after_a": after_a, "pre_b": pre_b,
            "after_b": after_b, "final": final,
            "attempt_paths": [str(a_path), str(b_path)],
            "deployment": str(deployed),
            "helper_source": source_before,
        })
        self.stages.update({
            "branch": "later",
            "a_status": a_cmd["status_raw"],
            "b_status": b_cmd["status_raw"],
            "h_identity": h_identity, "j_identity": j_identity, "k_identity": k_identity,
        })
        self.save("scenario.json", {
            "ok": True, "branch": "later", "run_id": self.run_id,
            "deployments": {"primary_updated": deployment_before},
            "stages": self.stages, "identities": self.recorded_identities,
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
        print(f"HELPER_RESTART_LATER_ERROR: {driver.error}", file=sys.stderr)
        driver.save("scenario.json", {
            "ok": False, "branch": "later", "error": driver.error, "run_id": driver.run_id,
            "deployments": {"primary_updated": driver.deployments.get("primary_updated")},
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
