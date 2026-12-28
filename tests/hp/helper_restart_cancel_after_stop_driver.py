#!/usr/bin/env python3
"""Real owned CANCEL-AFTER-STOP helper-restart scenario.

Establishes a genuine old helper H and live original/client/supervisor, updates
the deployed candidate in place, invokes the explicit foreground restart in a
managed shell pane, pauses at the real post-stop boundary with a test-only gate,
delivers a real SIGINT only to the exact verified restart PID, and observes the
interrupted result, preservation, durable record, and a later independent
successful restart. No product source is modified or repaired.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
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
    env_keys,
    fd_contains,
    find_children,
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
from tests.hp.place_a_support import Deadline, SetupError, _live_process, _proc_cmdline  # noqa: E402

CANCEL_GATE_KEYS = (
    "PYTHONPATH",
    "HP_HELPER_RESTART_CANCEL_GATE",
    "HP_HELPER_RESTART_CANCEL_SOCKET",
    "HP_HELPER_RESTART_CANCEL_STATE_PARENT",
    "HP_HELPER_RESTART_CANCEL_PIDFILE",
    "HP_HELPER_RESTART_CANCEL_LAUNCHER",
    "HP_HELPER_RESTART_CANCEL_SIGNAL_LOG",
)


def helper_source_hash(root: Path) -> dict[str, Any]:
    launcher = (root / ".local" / "bin" / "hp").resolve()
    library = root / ".local" / "share" / "hp" / "hp_lib"
    digest = hashlib.sha256()
    for path in [launcher, *sorted(library.glob("*.py"))]:
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return {"launcher": str(launcher), "sha256": digest.hexdigest()}


def process_identity(pid: int) -> dict[str, Any] | None:
    info = process_info(pid)
    if not info or not info.get("live"):
        return None
    return {"pid": pid, "start": str(info["start"])}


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


class Driver(BaseDriver):
    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HELPER_RESTART_CANCEL_AFTER_STOP: {time.time():.6f} {message}\n")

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
                            "present": [key for key in CANCEL_GATE_KEYS if key in keys]})
        for pid in self.scan_session_herdr_processes():
            keys = env_keys(pid)
            records.append({"role": "herdr", "pid": pid, "available": bool(keys),
                            "present": [key for key in CANCEL_GATE_KEYS if key in keys]})
        result = {"time_ns": time.time_ns(), "keys": list(CANCEL_GATE_KEYS), "records": records,
                  "all_absent": all(not item["present"] for item in records)}
        self.save(f"gate-env-{tag}.json", result)
        return result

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
        if not current or str(current["start"]) != str(value["start"]):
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
        super().cleanup()
        # Base cleanup archives state and stops all recorded roles. Ensure the
        # exact cancellation command itself is also cleaned if a failure left it.
        if self.recorded_identities.get("R"):
            self.extra_cleanup["R"] = self.cleanup_exact_identity("R", self.recorded_identities.get("R"))
            self.save("cleanup.json", self.extra_cleanup)

    def wait_for_marker(self, path: Path) -> dict[str, Any]:
        def ready():
            value = read_json(path)
            return value if isinstance(value, dict) and value.get("attempt_path") else None
        return self.wait_until("post-stop cancellation marker", ready)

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
        primary.session_command("m-ready-text", ["pane", "send-text", m_pane_id, "echo HELPER_M_READY"], allow_failure=False)
        primary.session_command("m-ready-enter", ["pane", "send-keys", m_pane_id, "enter"], allow_failure=False)
        read_counter = [0]

        def rendered():
            read_counter[0] += 1
            return "HELPER_M_READY" in primary.pane_read(f"m-ready-read-{read_counter[0]}", m_pane_id)[1]

        self.wait_until("restart-shell rendered prompt", rendered)
        return {"tab_id": m_tab["tab_id"], "pane_id": m_pane_id, "terminal_id": m_terminal}

    def run(self) -> None:
        old_source = self.repo / "tests" / "hp" / "helper_restart_old_hp"
        old_primary = self.capture / "deployment-primary"
        install_tree(old_source, old_primary)
        self.deployments = {
            "primary_old": manifest(old_primary),
            "old_source_snapshot": str(old_source),
        }
        atomic_json(self.capture / "deployment-old.json", self.deployments)
        self.log("old deployment prepared from retained genuine old snapshot")

        primary = HelperRuntime(self.repo, self.primary_capture)
        primary.hp_bin = str(old_primary / ".local" / "bin" / "hp")
        self.primary = primary
        primary.start_server()
        origin = primary.create_origin(f"HelperRestartCancel{self.run_id}", "Editor")
        primary.start_neovim(origin)
        primary.store_path = primary._store_for_socket()
        primary.helper_socket_path = primary.socket_path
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
                    "_helper", primary.socket_path, str(primary.store_path.parent)]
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

        secondary = self.establish_secondary(old_source)
        m_shell = self.make_m_shell(primary, origin)
        primary_pre = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "primary-pre")
        if not all(primary_pre[role]["live"] for role in ("helper", "supervisor", "original", "client")):
            raise SetupError("primary pre-cancellation process set not all live")
        if not primary_pre.get("control_child"):
            raise SetupError("primary established control child missing")
        acquisition_path = primary.store_path / "helper-acquisition.json"
        if acquisition_path.exists():
            raise SetupError(f"unexpected helper acquisition before restart: {read_json(acquisition_path)}")
        gate_env_pre = self.gate_environment_check(self.recorded_identities, "pre")
        start_lock_path = primary.store_path / "helper-start.lock"
        helper_start_lock_pre = (lock_owners(start_lock_path) if start_lock_path.exists()
                                 else {"exists": False, "held": [], "waiting": []})
        socket_id = socket_identity(primary.socket_path)
        expected_store_identity = f"{os.path.realpath(primary.socket_path)}:{socket_id['dev']}:{socket_id['ino']}"
        self.save("primary-pre.json", {
            "primary_session": {"name": primary.session_name, "socket_path": primary.socket_path,
                                "session_dir": str(primary.session_dir), "tmux_socket": primary.tmux_socket,
                                "tmux_session": primary.tmux_session,
                                "tmux_session_id": primary.tmux_session_id,
                                "tui_pane_id": primary.tui_pane_id},
            "real_socket_identity": socket_identity(primary.socket_path),
            "state_root": str(primary.store_path),
            "state_identity": expected_store_identity,
            "deployment": str(old_primary),
            "helper": h_info,
            "helper_argv": h_argv,
            "helper_start_wall": start_wall(h_identity),
            "acquisition_path": str(acquisition_path),
            "acquisition_exists": acquisition_path.exists(),
            "helper_start_lock_pre": helper_start_lock_pre,
            "pending_terminal_or_retirement": pending_files,
            "gate_env_pre": gate_env_pre,
            "origin": {"workspace_id": origin.workspace_id, "tab_id": origin.tab_id,
                       "pane_id": origin.pane_id, "terminal_id": origin.terminal_id, "label": origin.label},
            "restart_shell": m_shell,
            "run_id": primary.hp_state["run"]["id"],
            "run": primary.hp_state["run"],
            "run_record": primary.hp_state,
            "fixture_startup": fixture_start["startup"],
            "before_roundtrip": before_roundtrip,
            "processes": primary_pre,
            "counter": read_json(primary.store_path / "counter.json"),
        })
        self.save("primary-state-pre.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H")}))

        # Deploy the current candidate in place while old H/client/supervisor
        # retain already-loaded code.
        update_start_wall = time.time()
        update_start_ns = time.time_ns()
        install_candidate(self.repo, old_primary)
        update_end_ns = time.time_ns()
        self.deployments["primary_updated"] = manifest(old_primary)
        source_updated = helper_source_hash(old_primary)
        source_repo = helper_source_hash(self.repo)
        atomic_json(self.capture / "deployment-updated.json", self.deployments["primary_updated"])
        if not (old_primary / ".local" / "share" / "hp" / "hp_lib" / "helper.py").is_file():
            raise SetupError("updated deployment lacks helper.py")
        if self.deployments["primary_updated"]["files"] == self.deployments["primary_old"]["files"]:
            raise SetupError("deployment update did not change package source")
        self.save("source-hashes.json", {
            "repo": source_repo, "deployment_updated": source_updated,
            "deployment_matches_repo": source_repo.get("sha256") == source_updated.get("sha256"),
        })
        self.log(f"updated deployment {old_primary} start={update_start_wall} end_ns={update_end_ns}")
        self.start_watcher(primary, primary.store_path, h_identity)

        # Prepare the test-only gate/wrapper. Gate is loaded only into R via
        # inline environment; no persistent shell or helper process sees it.
        gate_dir = self.capture / "cancel-after-stop-gate"
        gate_dir.mkdir(mode=0o700, exist_ok=True)
        shutil.copy2(self.repo / "tests" / "hp" / "helper_restart_cancel_after_stop_gate" / "sitecustomize.py",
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
            f"HERDR_SOCKET_PATH={shlex.quote(primary.socket_path)} "
            f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
            f"HP_HELPER_RESTART_CANCEL_GATE={shlex.quote(str(marker_path))} "
            f"HP_HELPER_RESTART_CANCEL_SOCKET={shlex.quote(primary.socket_path)} "
            f"HP_HELPER_RESTART_CANCEL_STATE_PARENT={shlex.quote(str(primary.store_path.parent))} "
            f"HP_HELPER_RESTART_CANCEL_PIDFILE={shlex.quote(str(pidfile))} "
            f"HP_HELPER_RESTART_CANCEL_LAUNCHER={shlex.quote(str(launcher))} "
            f"HP_HELPER_RESTART_CANCEL_SIGNAL_LOG={shlex.quote(str(signal_log))} "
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
        marker_attempt = read_json(Path(marker["attempt_path"]))
        marker_acq = read_json(primary.store_path / "helper-acquisition.json")
        marker_start_lock = lock_owners(primary.store_path / "helper-start.lock")
        marker_signals = read_json_lines(signal_log)
        marker_environ_keys = env_keys(r_pid)
        marker_process = process_info(r_pid)
        marker_helper_state = self.inspect_helper_state(primary, primary.store_path, "marker-helper")
        marker_helpers = self.scan_selected_helpers(primary.socket_path, primary.store_path.parent)
        marker_observation = {
            "observed_ns": marker_time_ns,
            "marker": marker,
            "r_process": marker_process,
            "r_environ_keys": marker_environ_keys,
            "attempt_at_marker": marker_attempt,
            "acquisition": marker_acq,
            "acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "helper_start_lock": marker_start_lock,
            "signal_events": marker_signals,
            "signal_calls": [item for item in marker_signals if item.get("event") == "pidfd-send-signal"],
            "spawn_events": [item for item in marker_signals if item.get("event") == "spawn-helper"],
            "helpers": marker_helpers,
            "helper_state": marker_helper_state,
            "h_live": proc_alive(h_identity),
        }
        self.save("marker-observation.json", marker_observation)
        allowed_stages = {"created", "cleanup-check", "verify", "verified", "stop-requested",
                          "stop-escalation", "old-absent"}
        marker_stage = marker.get("attempt_stage")
        marker_transitions = [item.get("stage") for item in (marker.get("attempt_transitions") or [])]
        marker_signal_calls = marker_observation["signal_calls"]
        signal_targets = [(item.get("target") or {}).get("pid") for item in marker_signal_calls]
        signal_values = [item.get("signal") for item in marker_signal_calls]
        if (not marker_process or str(marker_process.get("start")) != str(r_identity.get("start"))
                or marker.get("socket") != primary.socket_path
                or marker.get("state_parent") != str(primary.store_path.parent)
                or marker.get("store_identity") != expected_store_identity
                or marker.get("old_identity") != h_identity
                or marker.get("post_stop") is not True
                or marker_stage != "old-absent" or marker.get("attempt_status") != "running"
                or marker.get("old_disposition") != "absent" or marker.get("new") is not None
                or marker_transitions.count("stop-requested") != 1
                or marker_transitions.count("old-absent") != 1
                or "stop-requested" not in marker_transitions
                or "old-absent" not in marker_transitions
                or marker_transitions.index("stop-requested") >= marker_transitions.index("old-absent")
                or marker_transitions[-1] != "old-absent"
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
                or marker_observation["spawn_events"]
                or marker.get("spawns")
                or marker_helpers
                or marker_helper_state["helper_live"]
                or marker_helper_state["lifetime_lock"].get("held")
                or marker_helper_state["lifetime_lock"].get("waiting")
                or marker_helper_state["fd_has_lock"]
                or proc_alive(h_identity)):
            raise SetupError(f"post-stop cancellation boundary not established: {marker_observation}")
        # Deliver a real SIGINT only to the exact verified foreground PID.
        current = process_info(r_pid)
        if not current or str(current.get("start")) != str(r_identity.get("start")):
            raise SetupError("verified restart process identity changed before SIGINT")
        send_ns = time.time_ns()
        os.kill(r_pid, signal.SIGINT)
        sender = process_identity(os.getpid())
        self.save("signal-send.json", {
            "time_ns": send_ns, "sender": sender, "target": r_identity,
            "signal": int(signal.SIGINT), "method": "os.kill(pid, SIGINT)",
            "return": "sent",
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
            "signal_send_ns": send_ns, "status_time_ns": command_end_ns,
            "shell_status": status_value, "stdout": stdout, "stderr": stderr,
        })

        attempt_path = Path(marker["attempt_path"])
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

        # Immediate + bounded post-cancellation preservation observations.
        immediate_helper_state = self.inspect_helper_state(primary, primary.store_path, "post-cancel-helper-1")
        immediate_helpers = self.scan_selected_helpers(primary.socket_path, primary.store_path.parent)
        immediate_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "post-cancel-1")
        immediate_state = fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H")})
        after_nonce = f"after-cancel-{self.run_id}"
        after_roundtrip = self.roundtrip(primary, origin, primary_fixture, after_nonce, "roundtrip-after-cancel")
        time.sleep(1.1)
        second_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "post-cancel-2")
        second_helper_state = self.inspect_helper_state(primary, primary.store_path, "post-cancel-helper-2")
        second_helpers = self.scan_selected_helpers(primary.socket_path, primary.store_path.parent)
        second_state = fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H")})
        second_bytes = attempt_path.read_bytes() if attempt_path.exists() else b""
        second_hash = hashlib.sha256(second_bytes).hexdigest() if second_bytes else None
        acquisition_after = read_json(primary.store_path / "helper-acquisition.json")
        start_lock_after = lock_owners(primary.store_path / "helper-start.lock")
        gate_env_post_cancel = self.gate_environment_check(self.recorded_identities, "post-cancel")
        r_after = process_info(r_pid)
        gate_post_cancel = {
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
            "counter_after": read_json(primary.store_path / "counter.json"),
            "signal_send": read_json(self.capture / "signal-send.json"),
        }
        self.save("post-cancel-window.json", gate_post_cancel)

        # Later independent explicit restart (no gate, no cancellation).
        later_dir = self.capture / "later"
        later_dir.mkdir(exist_ok=True)
        later_pidfile = later_dir / "later.pid"
        later_env = later_dir / "later-env-keys.json"
        later_wrapper = later_dir / "later-wrapper.sh"
        later_stdout = later_dir / "later.stdout"
        later_stderr = later_dir / "later.stderr"
        later_status = later_dir / "later.status"
        for path in (later_pidfile, later_env, later_stdout, later_stderr, later_status):
            path.unlink(missing_ok=True)
        later_wrapper.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$$\" > {shlex.quote(str(later_pidfile))}\n"
            f"PYTHONDONTWRITEBYTECODE=1 {shlex.quote(sys.executable)} -B -c "
            "'import json,os,sys; open(sys.argv[1],\"w\").write(json.dumps(sorted(os.environ)))' "
            f"{shlex.quote(str(later_env))}\n"
            "exec env "
            f"XDG_RUNTIME_DIR={shlex.quote(str(primary.private / 'runtime'))} "
            f"HERDR_SOCKET_PATH={shlex.quote(primary.socket_path)} "
            f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
            f"{shlex.quote(str(launcher))} helper restart\n",
            encoding="utf-8")
        later_wrapper.chmod(0o700)
        later_command = (
            f"cd {shlex.quote(str(self.repo))} && /bin/sh {shlex.quote(str(later_wrapper))} "
            f"> {shlex.quote(str(later_stdout))} 2> {shlex.quote(str(later_stderr))} < /dev/null; "
            f"printf '%s\\n' $? > {shlex.quote(str(later_status))}"
        )
        later_start_ns = time.time_ns()
        primary.session_command("later-restart-text", ["pane", "send-text", m_shell["pane_id"], later_command], allow_failure=False)
        primary.session_command("later-restart-enter", ["pane", "send-keys", m_shell["pane_id"], "enter"], allow_failure=False)

        def later_done():
            text = later_status.read_text().strip() if later_status.exists() else ""
            return text if text else None
        later_status_value = self.wait_until("later independent restart status", later_done)
        later_end_ns = time.time_ns()
        later_stdout_text = later_stdout.read_text(encoding="utf-8", errors="replace") if later_stdout.exists() else ""
        later_stderr_text = later_stderr.read_text(encoding="utf-8", errors="replace") if later_stderr.exists() else ""
        later_attempts = []
        for path in sorted((primary.store_path / "helper-commands").glob("*/attempt.json")):
            if path.resolve() != attempt_path.resolve():
                later_attempts.append(path)
        later_attempt_path = later_attempts[-1] if later_attempts else None
        later_attempt = read_json(later_attempt_path) if later_attempt_path else None

        def later_ready():
            ready = read_json(primary.store_path / "helper-ready.json")
            helper = read_json(primary.store_path / "helper.json")
            if not ready or not helper:
                return None
            proc = helper.get("process") or {}
            if not proc_alive(proc):
                return None
            if (ready.get("process") == proc and later_attempt
                    and ready.get("attempt_id") == later_attempt.get("attempt_id")
                    and ready.get("subscription_acknowledged") and ready.get("initial_pass_completed")):
                return {"ready": ready, "helper": helper}
            return None
        later_ready_value = self.wait_until("later replacement readiness", later_ready)
        j_identity = later_ready_value["helper"].get("process")
        self.recorded_identities["J"] = j_identity
        old_attempt_after = read_json(attempt_path) if attempt_path.exists() else None
        old_attempt_bytes_after = attempt_path.read_bytes() if attempt_path.exists() else b""
        old_attempt_hash_after = hashlib.sha256(old_attempt_bytes_after).hexdigest() if old_attempt_bytes_after else None
        later_helper_state = self.inspect_helper_state(primary, primary.store_path, "post-later-helper")
        later_processes = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "post-later")
        later_state = fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J")})
        deployment_post = manifest(old_primary)
        source_post = helper_source_hash(old_primary)
        gate_env_post_later = self.gate_environment_check(self.recorded_identities, "post-later")
        later_env_keys = read_json(later_env, [])
        later_pid = None
        try:
            later_pid = int(later_pidfile.read_text().strip())
        except (OSError, ValueError):
            pass
        self.save("later-restart.json", {
            "command": later_command, "start_ns": later_start_ns, "status_time_ns": later_end_ns,
            "shell_status": later_status_value, "stdout": later_stdout_text, "stderr": later_stderr_text,
            "later_pidfile": later_pid,
            "later_environ_keys": later_env_keys,
            "later_gate_keys_present": [key for key in CANCEL_GATE_KEYS if key in (later_env_keys or [])],
            "attempt_path": str(later_attempt_path) if later_attempt_path else None,
            "attempt": later_attempt,
            "ready": later_ready_value["ready"],
            "helper": later_ready_value["helper"],
            "helper_state": later_helper_state,
            "j_identity": j_identity,
            "h_live_after": proc_alive(h_identity),
            "old_attempt_path": str(attempt_path),
            "old_attempt_hash_before": immediate_hash,
            "old_attempt_hash_after": old_attempt_hash_after,
            "old_attempt_unchanged": bool(immediate_hash and immediate_hash == old_attempt_hash_after),
            "old_attempt_after_content_equal": old_attempt_after == immediate,
            "processes": later_processes,
            "state": later_state,
            "deployment_post": deployment_post,
            "source_post": source_post,
            "deployment_matches_updated": deployment_post["files"] == self.deployments["primary_updated"]["files"],
            "source_matches_updated": source_post == source_updated,
            "gate_env_post_later": gate_env_post_later,
            "counter_after": read_json(primary.store_path / "counter.json"),
        })
        self.capture_secondary_post()
        self.save("scenario.json", {
            "ok": True,
            "run_id": self.run_id,
            "deployments": self.deployments,
            "source": {"updated": source_updated, "repo": source_repo, "post": source_post},
            "stages": {
                "marker_boundary": True,
                "cancelled_status": status_value,
                "preserved": bool(proc_alive(self.recorded_identities["A"])
                                  and proc_alive(self.recorded_identities["S"])
                                  and proc_alive(self.recorded_identities["C"])),
                "later_success": later_status_value == "0" and bool(j_identity),
            },
            "watcher": self.watcher_records,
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
        print(f"HELPER_RESTART_CANCEL_AFTER_STOP_ERROR: {driver.error}", file=sys.stderr)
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
