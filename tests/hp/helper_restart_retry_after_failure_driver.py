#!/usr/bin/env python3
"""Real owned HELPER-RESTART-RETRY-AFTER-FAILURE scenario.

A first real explicit restart misses readiness, leaves live helper J and
releases coordination. After the failed evidence is captured, held real J
responses are released so that J may complete its pass. A distinct later
explicit restart B is then started in the same managed shell. A test-only gate
at the existing spawn_helper boundary pauses B before it creates K, allowing
independent capture that J is absent and the lifetime lock is free. After
release, B must independently stop J, start distinct K, wait for K's real
readiness and preserve the original runtime and A's failed record.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import sys

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tests.hp.helper_restart_cancel_after_start_driver import helper_source_hash  # noqa: E402
from tests.hp.helper_restart_dead_driver import (  # noqa: E402
    atomic_json,
    fd_contains,
    lock_owners,
    manifest,
    process_info,
    proc_alive,
    read_json,
    socket_identity,
    start_wall,
)
from tests.hp.helper_restart_not_ready_driver import Driver as NotReadyDriver  # noqa: E402
from tests.hp.helper_restart_state import fresh_state_capture  # noqa: E402
from tests.hp.place_a_support import SetupError  # noqa: E402


class Driver(NotReadyDriver):
    def __init__(self, args: argparse.Namespace):
        super().__init__(args)
        self.branch = "retry-after-failure"

    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HELPER_RESTART_RETRY_AFTER_FAILURE: {time.time():.6f} {message}\n")

    def cleanup(self) -> None:
        super().cleanup()
        for role in ("RA", "RB", "M", "U", "X"):
            if self.recorded_identities.get(role):
                self.extra_cleanup[role] = self.cleanup_exact_identity(role, self.recorded_identities.get(role))
        self.save("cleanup.json", self.extra_cleanup)

    def save_attempt_stat(self, attempt_path: Path) -> dict[str, Any] | None:
        if not attempt_path.exists():
            return None
        info = attempt_path.stat()
        dir_info = attempt_path.parent.stat()
        commands_info = attempt_path.parent.parent.stat()
        return {
            "path": str(attempt_path), "exists": True,
            "inode": info.st_ino, "size": info.st_size,
            "file_mode": oct(info.st_mode & 0o777), "uid": info.st_uid,
            "dir_mode": oct(dir_info.st_mode & 0o777), "dir_uid": dir_info.st_uid,
            "commands_mode": oct(commands_info.st_mode & 0o777),
            "commands_uid": commands_info.st_uid,
        }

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

    def launch_retry_b(self, primary, m_shell: dict[str, Any], deployed: Path, fixture: Path,
                       proxy_socket: str, gate_dir: Path, tag: str) -> dict[str, Any]:
        launcher = deployed / ".local" / "bin" / "hp"
        library = deployed / ".local" / "share" / "hp"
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
            f"HERDR_SOCKET_PATH={shlex.quote(proxy_socket)} "
            f"FIXTURE_RECORD_DIR={shlex.quote(str(fixture))} "
            f"PYTHONPATH={shlex.quote(str(gate_dir))} "
            f"HP_HELPER_RESTART_RETRY_SPAWN_GATE_DIR={shlex.quote(str(gate_dir))} "
            f"HP_HELPER_RESTART_RETRY_SPAWN_GATE_LIBRARY={shlex.quote(str(library))} "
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

        def pid_ready():
            text = pidfile.read_text().strip() if pidfile.exists() else ""
            return int(text) if text.isdigit() else None
        pid = self.wait_until(f"{tag} foreground command pid", pid_ready, timeout=10.0)
        return {
            "tag": tag, "start_ns": start_ns, "end_ns": None,
            "status_raw": None,
            "stdout": stdout.read_text(encoding="utf-8", errors="replace") if stdout.exists() else "",
            "stderr": stderr.read_text(encoding="utf-8", errors="replace") if stderr.exists() else "",
            "pidfile": str(pidfile), "pid": pid,
            "pid_process_after": process_info(pid) if pid else None,
            "command_path": str(self.capture / f"{tag}-command.txt"),
            "gate_dir": str(gate_dir),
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

    def wait_ready(self, primary, store: Path, identity_value: dict[str, Any],
                   attempt_id: str, source: dict[str, Any], socket_path: str, label: str) -> dict[str, Any]:
        sock_identity = socket_identity(socket_path)
        expected_server = f"{os.path.realpath(socket_path)}:{sock_identity['dev']}:{sock_identity['ino']}"

        def ready():
            ready_value = read_json(store / "helper-ready.json")
            helper = read_json(store / "helper.json")
            helper_state = self.inspect_helper_state(primary, store, f"{label}-helper-check", save=False)
            if (ready_value and ready_value.get("process") == identity_value
                    and ready_value.get("attempt_id") == attempt_id
                    and ready_value.get("server") == expected_server
                    and ready_value.get("source") == source
                    and ready_value.get("subscription_acknowledged")
                    and ready_value.get("initial_pass_completed")
                    and proc_alive(identity_value)
                    and helper_state["helper_live"]
                    and (helper_state["helper"] or {}).get("process") == identity_value
                    and [x["pid"] for x in (helper_state["lifetime_lock"].get("held") or [])] == [int(identity_value["pid"])]
                    and not helper_state["lifetime_lock"].get("waiting")
                    and helper_state["fd_has_lock"]):
                return {"ready": ready_value, "helper": helper, "helper_state": helper_state,
                        "expected_server": expected_server}
            return None
        return self.wait_until(label, ready, timeout=20.0)

    def capture_light_state(self, primary, origin, run: dict[str, Any], store: Path,
                            tag: str, roles: dict[str, Any]) -> dict[str, Any]:
        helper_state = self.inspect_helper_state(primary, store, f"{tag}-helper")
        state = fresh_state_capture(store, run["id"], {k: roles.get(k) for k in
                                                        ("O", "S", "C", "X", "H", "J", "K", "RA", "RB")})
        return {
            "time_ns": time.time_ns(), "tag": tag,
            "helper_state": helper_state,
            "helper_record": read_json(store / "helper.json"),
            "helper_ready": read_json(store / "helper-ready.json"),
            "reconcile_status": read_json(store / "reconcile-status.json"),
            "helper_start_lock": lock_owners(store / "helper-start.lock") if (store / "helper-start.lock").exists()
                                  else {"exists": False, "held": [], "waiting": []},
            "acquisition_exists": (store / "helper-acquisition.json").exists(),
            "acquisition": read_json(store / "helper-acquisition.json"),
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, store.parent),
            "attempt_paths": [str(p) for p in sorted((store / "helper-commands").glob("*/attempt.json"))],
            "state": state,
        }

    def capture_rendered(self, primary, origin, run: dict[str, Any], tag: str) -> dict[str, Any]:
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

    def capture_secondary_post_after_b(self) -> None:
        secondary = self.secondary
        q_origin = getattr(self, "q_origin", None)
        q_runs = getattr(self, "q_runs", None)
        if not secondary or not q_origin or not q_runs:
            return
        post_state = self.inspect_helper_state(secondary, secondary.store_path, "secondary-post-b-helper")
        q_public = secondary.session_command("secondary-post-b-snapshot", ["api", "snapshot"], allow_failure=False).stdout.decode()
        q_processes = self.snapshot_processes(secondary, q_origin, q_runs, secondary.store_path, "secondary-post-b")
        self.save("secondary-post-b.json", {
            "session_entry": secondary.sessions("secondary-post-b-sessions", allow_failure=False)[0],
            "helper": post_state, "processes": q_processes,
            "public_snapshot": q_public,
            "run_files": sorted(p.name for p in q_runs["path"].iterdir()),
        })
        self.save("secondary-state-post-b.json", fresh_state_capture(
            secondary.store_path, q_runs["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A2", "S2", "H2")}))
        self.stages["secondary_unchanged_after_b"] = (
            proc_alive(self.recorded_identities.get("H2"))
            and proc_alive(self.recorded_identities.get("A2"))
            and proc_alive(self.recorded_identities.get("S2")))

    def shell_identity(self, primary, pane_id: str, tag: str) -> dict[str, Any] | None:
        info = primary._process_info(f"retry-shell-pid-{tag}-{time.time_ns()}", pane_id)
        pid = info.get("shell_pid")
        if not pid:
            return None
        proc = process_info(int(pid))
        return {"pid": int(pid), "start": proc["start"]} if proc and proc.get("start") else None

    def run(self) -> None:
        # The established NOT-READY driver performs the real A handoff, holds J's
        # real first-pass responses, records the bounded failure and releases
        # ownership. It also releases the held J responses after capturing A.
        NotReadyDriver.run(self)
        primary = self.primary
        assert primary is not None and self.proxy_socket is not None
        pre_a = read_json(self.capture / "primary-pre.json")
        origin_data = pre_a["origin"]
        origin = SimpleNamespace(**origin_data)
        m_shell = pre_a["restart_shell"]
        fixture = self.primary_capture / "fixture"
        deployed = self.capture / "deployment-primary"
        store = primary.store_path
        assert store is not None

        # Normalize role names after the NOT-READY A run. In NOT-READY, A is the
        # original and K was the control child; for this combined scenario use
        # O/X for those established roles and reserve K for B's new helper.
        if self.recorded_identities.get("K") and "X" not in self.recorded_identities:
            self.recorded_identities["X"] = self.recorded_identities["K"]
        self.recorded_identities["O"] = self.recorded_identities.get("A")
        self.recorded_identities["X"] = self.recorded_identities.get("X")
        self.recorded_identities["K"] = None

        a_disposition = read_json(self.capture / "restart-disposition.json")
        a_attempt_path = Path(a_disposition["attempt_paths"][-1])
        a_bytes = a_attempt_path.read_bytes()
        a_hash = hashlib.sha256(a_bytes).hexdigest()
        a_attempt = read_json(a_attempt_path)
        a_failure = read_json(self.capture / "failure-before-release.json")
        late_window = read_json(self.capture / "late-ready-window.json")
        h_identity = self.recorded_identities["H"]
        j_identity = self.recorded_identities["J"]
        self.save("retry-a-failure.json", {
            "disposition": a_disposition, "failure_before_release": a_failure,
            "late_window": late_window, "attempt_path": str(a_attempt_path),
            "attempt_hash": a_hash, "attempt": a_attempt,
            "attempt_stat": self.save_attempt_stat(a_attempt_path),
            "path_disclosure": self.path_disclosure(a_attempt),
        })

        deployment_before = manifest(deployed)
        source_before = helper_source_hash(deployed)
        repo_source_before = helper_source_hash(self.repo)
        self.save("deployment-before.json", deployment_before)
        self.save("source-before.json", {"deployment": source_before, "repo": repo_source_before})

        pre_b_time = time.time_ns()
        j_process = process_info(int(j_identity["pid"]))
        helper_state_pre = self.inspect_helper_state(primary, store, "retry-pre-b-helper")
        start_lock_pre = lock_owners(store / "helper-start.lock") if (store / "helper-start.lock").exists() else {
            "exists": False, "held": [], "waiting": []}
        acquisition_pre = (store / "helper-acquisition.json").exists()
        if (not proc_alive(j_identity) or not helper_state_pre["helper_live"]
                or (helper_state_pre["helper"] or {}).get("process") != j_identity
                or acquisition_pre or start_lock_pre.get("held") or start_lock_pre.get("waiting")):
            raise SetupError(f"B retry precondition not established: J_live={proc_alive(j_identity)}, "
                             f"helper={helper_state_pre.get('helper')}, acquisition={acquisition_pre}, "
                             f"start_lock={start_lock_pre}")
        pending_files = []
        for run_dir in sorted((store / "runs").iterdir()):
            if run_dir.is_dir():
                found = [name for name in ("retirement.json", "withdrawn.json", "result.json",
                                           "failure.json", "stop.json", "stop-result.json")
                         if (run_dir / name).exists()]
                if found:
                    pending_files.append({"run": run_dir.name, "files": found})
        if pending_files:
            raise SetupError(f"pending terminal/retirement records before B: {pending_files}")

        m_identity = self.shell_identity(primary, m_shell["pane_id"], "pre-b")
        if m_identity:
            self.recorded_identities["M"] = m_identity
        pre_b_processes = self.snapshot_processes(primary, origin, primary.hp_state, store, "retry-pre-b")
        pre_b_state = fresh_state_capture(store, primary.hp_state["run"]["id"], {
            role: self.recorded_identities.get(role) for role in ("O", "S", "C", "X", "H", "J")
        })
        pre_b = {
            "time_ns": pre_b_time,
            "a_end_ns": a_disposition["status_time_ns"],
            "a_attempt_path": str(a_attempt_path),
            "a_attempt_hash": a_hash,
            "a_attempt": a_attempt,
            "j_identity": j_identity,
            "j_process": j_process,
            "helper_state": helper_state_pre,
            "helper_record": read_json(store / "helper.json"),
            "helper_ready": read_json(store / "helper-ready.json"),
            "helper_start_lock": start_lock_pre,
            "acquisition_exists": acquisition_pre,
            "attempt_paths": [str(p) for p in sorted((store / "helper-commands").glob("*/attempt.json"))],
            "pending_terminal_or_retirement": pending_files,
            "counter": read_json(store / "counter.json"),
            "processes": pre_b_processes,
            "state": pre_b_state,
            "origin": origin_data,
            "restart_shell": m_shell,
            "restart_shell_identity": self.recorded_identities.get("M"),
            "deployment": str(deployed),
            "source": source_before,
            "repo_source": repo_source_before,
            "late_ready_observed": bool((late_window or {}).get("late_ready_observed")),
        }
        self.save("retry-pre-b.json", pre_b)
        self.save("primary-state-retry-pre-b.json", pre_b_state)

        gate_dir = self.capture / "retry-spawn-gate"
        if gate_dir.exists():
            raise SetupError("retry spawn gate directory unexpectedly pre-exists")
        gate_dir.mkdir(mode=0o700)
        gate_source = self.repo / "tests" / "hp" / "helper_restart_retry_spawn_gate" / "sitecustomize.py"
        if not gate_source.is_file():
            raise SetupError(f"prepared retry spawn gate source unavailable: {gate_source}")
        shutil.copy2(gate_source, gate_dir / "sitecustomize.py")
        self.save("retry-spawn-gate-prepared.json", {
            "source": str(gate_source), "copied": str(gate_dir / "sitecustomize.py"),
            "sha256": hashlib.sha256((gate_dir / "sitecustomize.py").read_bytes()).hexdigest(),
        })
        b_cmd = self.launch_retry_b(primary, m_shell, deployed, fixture, self.proxy_socket, gate_dir, "restart-b")
        self.save("retry-command-b.json", b_cmd)
        if b_cmd["pid"] is None:
            raise SetupError(f"B command process identity unavailable: {b_cmd}")

        def gate_entered():
            value = read_json(gate_dir / "entered.json")
            return value if value and (value.get("process") or {}).get("pid") == b_cmd["pid"] else None
        entered = self.wait_until("B spawn_helper pre-process gate entry", gate_entered, timeout=20.0)
        gate_time = time.time_ns()
        j_at_gate = process_info(int(j_identity["pid"]))
        selected_at_gate = self.scan_selected_helpers(self.proxy_socket, store.parent)
        lifetime_at_gate = lock_owners(store / "helper.lock") if (store / "helper.lock").exists() else {
            "exists": False, "held": [], "waiting": []}
        start_at_gate = lock_owners(store / "helper-start.lock") if (store / "helper-start.lock").exists() else {
            "exists": False, "held": [], "waiting": []}
        acquisition_at_gate = read_json(store / "helper-acquisition.json")
        acquisition_exists_at_gate = (store / "helper-acquisition.json").exists()
        gate_pre_attempts = sorted((store / "helper-commands").glob("*/attempt.json"))
        gate_attempt_value = None
        for path in gate_pre_attempts:
            value = read_json(path)
            if value and (value.get("process") or {}).get("pid") == b_cmd["pid"]:
                gate_attempt_value = {"path": str(path), "attempt": value}
        gate_record = {
            "time_ns": gate_time,
            "entered": entered,
            "b_command": b_cmd,
            "j_identity": j_identity,
            "j_at_gate": j_at_gate,
            "j_live_at_gate": proc_alive(j_identity),
            "selected_helpers_at_gate": selected_at_gate,
            "lifetime_lock_at_gate": lifetime_at_gate,
            "helper_start_lock_at_gate": start_at_gate,
            "acquisition_exists_at_gate": acquisition_exists_at_gate,
            "acquisition_at_gate": acquisition_at_gate,
            "helper_record_at_gate": read_json(store / "helper.json"),
            "helper_ready_at_gate": read_json(store / "helper-ready.json"),
            "attempt_candidate_at_gate": gate_attempt_value,
            "command_status_absent_at_gate": not (self.primary_capture / "restart-b.status").exists(),
        }
        # Verify K did not already exist before release by direct process scan.
        k_before = (gate_attempt_value or {}).get("attempt", {}).get("new") if gate_attempt_value else None
        if k_before and (k_before.get("process") or {}).get("pid"):
            gate_record["recorded_new_before_gate_release"] = k_before
        self.save("retry-pre-spawn-gate.json", gate_record)
        atomic_json(gate_dir / "release.json", {
            "time_ns": time.time_ns(),
            "reason": "J absence and free lifetime lock captured at pre-spawn gate",
        })
        self.save("retry-spawn-gate-release.json", {
            "time_ns": time.time_ns(), "gate_dir": str(gate_dir),
            "entered": entered,
            "release_path": str(gate_dir / "release.json"),
        })

        # Wait for B's command status; launch_retry_b may already have observed it
        # only if the command completed before the gate wait, which cannot happen
        # before release. Re-read the status file now.
        status_path = self.primary_capture / "restart-b.status"
        status_value = self.wait_until("B retry command status after gate release",
                                       lambda: (status_path.read_text().strip() if status_path.exists() and status_path.read_text().strip() else None),
                                       timeout=25.0)
        b_end_ns = time.time_ns()
        b_cmd["status_raw"] = status_value
        b_cmd["end_ns"] = b_end_ns
        b_cmd["stdout"] = (self.primary_capture / "restart-b.stdout").read_text(encoding="utf-8", errors="replace") \
            if (self.primary_capture / "restart-b.stdout").exists() else ""
        b_cmd["stderr"] = (self.primary_capture / "restart-b.stderr").read_text(encoding="utf-8", errors="replace") \
            if (self.primary_capture / "restart-b.stderr").exists() else ""
        b_cmd["pid_process_after"] = process_info(int(b_cmd["pid"])) if b_cmd["pid"] else None
        self.save("retry-command-b.json", b_cmd)
        if status_value != "0":
            raise SetupError(f"B retry did not return success: {b_cmd}")

        b_path, b_attempt = self.find_attempt(store, int(b_cmd["pid"]), {str(a_attempt_path)})
        self.recorded_identities["RB"] = b_attempt.get("process")
        b_hash = hashlib.sha256(b_path.read_bytes()).hexdigest()
        k_identity = (b_attempt.get("new") or {}).get("process")
        if not k_identity or k_identity in (h_identity, j_identity) or not proc_alive(k_identity):
            raise SetupError(f"B did not establish distinct live K: {b_attempt}")
        self.recorded_identities["K"] = k_identity
        k_ready = self.wait_ready(primary, store, k_identity, b_attempt["attempt_id"],
                                  source_before, self.proxy_socket, "B retry K ready")
        a_unchanged = hashlib.sha256(a_attempt_path.read_bytes()).hexdigest() == a_hash
        gate_released = read_json(gate_dir / "released.json")
        self.save("retry-gate-released.json", gate_released)
        self.save("retry-pre-spawn-gate.json", {
            **gate_record,
            "released": gate_released,
            "selected_helpers_after_gate_release": self.scan_selected_helpers(self.proxy_socket, store.parent),
            "j_alive_after_gate_release": proc_alive(j_identity),
            "k_identity_after_gate_release": k_identity,
            "k_alive_after_gate_release": proc_alive(k_identity),
        })

        # Settle for K's first healthy reconciliation pass and then capture final
        # preservation while all owned resources remain alive and untouched.
        b_nonce = f"after-retry-b-{self.run_id}"
        b_roundtrip = self.roundtrip(primary, origin, fixture, b_nonce, "roundtrip-after-b")
        b_processes = self.snapshot_processes(primary, origin, primary.hp_state, store, "retry-after-b")
        b_state = fresh_state_capture(store, primary.hp_state["run"]["id"], {
            role: self.recorded_identities.get(role) for role in ("O", "S", "C", "X", "H", "J", "K", "RA", "RB")
        })
        b_helper = self.inspect_helper_state(primary, store, "retry-after-b-helper")
        helper_record_after = read_json(store / "helper.json")
        proxy_state_after = read_json(self.proxy_capture / "proxy-state.json")
        after_b = {
            "time_ns": time.time_ns(),
            "command": b_cmd,
            "attempt_path": str(b_path),
            "attempt_hash": b_hash,
            "attempt": b_attempt,
            "attempt_stat": self.save_attempt_stat(b_path),
            "path_disclosure": self.path_disclosure(b_attempt),
            "helper_state": b_helper,
            "helper_record": helper_record_after,
            "ready": k_ready["ready"],
            "expected_server": k_ready["expected_server"],
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, store.parent),
            "helper_start_lock": lock_owners(store / "helper-start.lock") if (store / "helper-start.lock").exists()
                                  else {"exists": False, "held": [], "waiting": []},
            "acquisition_exists": (store / "helper-acquisition.json").exists(),
            "proxy_state": proxy_state_after,
            "gate": read_json(self.capture / "retry-pre-spawn-gate.json"),
            "roundtrip": b_roundtrip,
            "state": b_state,
            "processes": b_processes,
            "restart_shell_identity": self.shell_identity(primary, m_shell["pane_id"], "after-b"),
            "counter": read_json(store / "counter.json"),
            "attempt_paths": [str(p) for p in sorted((store / "helper-commands").glob("*/attempt.json"))],
            "a_attempt_unchanged": a_unchanged,
            "a_attempt_stat_after": self.save_attempt_stat(a_attempt_path),
            "a_attempt": read_json(a_attempt_path),
        }
        self.save("retry-after-b.json", after_b)
        self.save("primary-state-retry-after-b.json", b_state)

        window1 = self.capture_light_state(primary, origin, primary.hp_state["run"], store, "retry-post-b-1",
                                           self.recorded_identities)
        time.sleep(0.65)
        window2 = self.capture_light_state(primary, origin, primary.hp_state["run"], store, "retry-post-b-2",
                                           self.recorded_identities)
        self.save("retry-window.json", {
            "samples": [window1, window2],
            "elapsed_ns": window2["time_ns"] - window1["time_ns"],
        })

        rendered_final = self.capture_rendered(primary, origin, primary.hp_state["run"], "retry-final")
        final_processes = self.snapshot_processes(primary, origin, primary.hp_state, store, "retry-final")
        final_state = fresh_state_capture(store, primary.hp_state["run"]["id"], {
            role: self.recorded_identities.get(role) for role in ("O", "S", "C", "X", "H", "J", "K", "RA", "RB")
        })
        final_helper = self.inspect_helper_state(primary, store, "retry-final-helper")
        deployment_after = manifest(deployed)
        source_after = helper_source_hash(deployed)
        repo_source_after = helper_source_hash(self.repo)
        self.save("deployment-after.json", deployment_after)
        self.save("source-hashes.json", {
            "deployment_before": source_before,
            "deployment_after": source_after,
            "repo_before": repo_source_before,
            "repo_after": repo_source_after,
            "deployment_matches_repo": source_after.get("sha256") == repo_source_after.get("sha256"),
            "deployment_unchanged": deployment_before == deployment_after,
        })
        final = {
            "time_ns": time.time_ns(),
            "helper_state": final_helper,
            "helper_record": read_json(store / "helper.json"),
            "ready": k_ready["ready"],
            "expected_server": k_ready["expected_server"],
            "helper_start_lock": lock_owners(store / "helper-start.lock") if (store / "helper-start.lock").exists()
                                  else {"exists": False, "held": [], "waiting": []},
            "acquisition_exists": (store / "helper-acquisition.json").exists(),
            "attempt_paths": [str(p) for p in sorted((store / "helper-commands").glob("*/attempt.json"))],
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, store.parent),
            "processes": final_processes,
            "restart_shell_identity": self.shell_identity(primary, m_shell["pane_id"], "final"),
            "state": final_state,
            "roundtrip": b_roundtrip,
            "rendered": rendered_final,
            "counter": read_json(store / "counter.json"),
            "helper_source": source_after,
            "deployment_manifest": deployment_after,
            "a_attempt_path": str(a_attempt_path),
            "a_attempt_hash": a_hash,
            "a_attempt_unchanged": hashlib.sha256(a_attempt_path.read_bytes()).hexdigest() == a_hash,
            "watcher": self.watcher_records,
            "gate": read_json(self.capture / "retry-pre-spawn-gate.json"),
        }
        self.save("retry-final.json", final)
        self.save("primary-state-retry-final.json", final_state)
        self.save("watcher-final.json", self.watcher_records)
        self.capture_secondary_post_after_b()
        self.save("traces.json", {
            "branch": "retry-after-failure",
            "a_attempt_path": str(a_attempt_path),
            "b_attempt_path": str(b_path),
            "pre_b": pre_b,
            "after_b": after_b,
            "final": final,
            "gate": final["gate"],
            "deployment": str(deployed),
            "helper_source": source_before,
            "run_id": self.run_id,
            "identities": self.recorded_identities,
        })
        self.stages.update({
            "branch": "retry-after-failure",
            "a_status": a_disposition.get("shell_status"),
            "b_status": status_value,
            "h_identity": h_identity,
            "j_identity": j_identity,
            "k_identity": k_identity,
            "gate_pre_spawn_entered": bool(entered),
        })
        self.branch = "retry-after-failure"
        self.save("scenario.json", {
            "ok": True, "branch": "retry-after-failure", "run_id": self.run_id,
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
        print(f"HELPER_RESTART_RETRY_AFTER_FAILURE_ERROR: {driver.error}", file=sys.stderr)
        driver.save("scenario.json", {
            "ok": False, "branch": "retry-after-failure", "error": driver.error, "run_id": driver.run_id,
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
