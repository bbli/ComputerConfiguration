#!/usr/bin/env python3
"""Real owned HELPER-RESTART-CLEANUP-CLEARED scenario.

A first explicit helper restart is refused while genuine prior origin cleanup
is pending for A (stop) and B (held real pane.close/remove), with active F and
result-only G present.  Existing H then independently completes A/B cleanup
while retaining completed records; a later distinct explicit retry must pass
and replace only the helper.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tests.hp.helper_restart_cleanup_pending_driver import (  # noqa: E402
    CleanupRuntime,
    Driver as PendingDriver,
    atomic_json,
    file_snapshot,
    install_effective_candidate,
    process_info,
    read_json,
    source_hash,
)
from tests.hp.place_a_support import Deadline, SetupError  # noqa: E402


class Driver(PendingDriver):
    def __init__(self, args: argparse.Namespace):
        super().__init__(args)
        self.branch = "cleanup-cleared"
        self.proxy_script = self.repo / "tests" / "hp" / "helper_restart_cleanup_cleared_proxy.py"

    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HELPER_RESTART_CLEANUP_CLEARED: {time.time():.6f} {message}\n")

    def raw_socket_call(self, runtime: CleanupRuntime, method: str,
                        params: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
        request = {"id": f"cleared-raw-{time.time_ns()}", "method": method,
                   "params": params}
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(runtime.socket_path)
            sock.sendall(json.dumps(request, separators=(",", ":")).encode() + b"\n")
            data = bytearray()
            while b"\n" not in data:
                chunk = sock.recv(262144)
                if not chunk:
                    break
                data.extend(chunk)
        finally:
            sock.close()
        if b"\n" not in data:
            raise SetupError(f"raw {method}: incomplete response")
        line, _, _ = bytes(data).partition(b"\n")
        payload = json.loads(line.decode("utf-8"))
        if payload.get("id") != request["id"] or "error" in payload:
            raise SetupError(f"raw {method}: API error {payload}")
        return payload.get("result") or {}

    def raw_snapshot(self, runtime: CleanupRuntime) -> dict[str, Any]:
        result = self.raw_socket_call(runtime, "session.snapshot", {})
        return result.get("snapshot") or result

    def result_payload(self, raw: Any) -> Any:
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", "replace")
        if isinstance(raw, str):
            return json.loads(raw)
        return raw

    def result_of(self, raw: Any) -> dict[str, Any]:
        value = self.result_payload(raw)
        return value.get("result", value) if isinstance(value, dict) else {}

    def public_topology(self, runtime: CleanupRuntime, tag: str) -> dict[str, Any]:
        raw = runtime.session_command(f"{tag}-snapshot", ["api", "snapshot"],
                                      allow_failure=False).stdout.decode()
        payload = json.loads(raw)
        snapshot = (payload.get("result") or {}).get("snapshot") or {}
        return {"time_ns": time.time_ns(), "snapshot": snapshot}

    def present_resources(self, topology: dict[str, Any], role_meta: dict[str, Any]) -> list[str]:
        found = []
        run = role_meta.get("run") or {}
        snap = topology.get("snapshot") or {}
        panes = snap.get("panes") or []
        tabs = snap.get("tabs") or []
        for key in ("pane_id", "tab_id", "terminal_id"):
            value = run.get(key)
            if not value:
                continue
            if any(p.get(key) == value for p in panes):
                found.append(f"pane-or-tab:{key}:{value}")
            if any(t.get(key) == value for t in tabs):
                found.append(f"tab:{key}:{value}")
        return found

    def actual_completion_ready(self, roles=("A", "B")) -> dict[str, Any] | None:
        records = {}
        for role in roles:
            path = self.run_path(role)
            intent = read_json(path / "retirement.json")
            status = read_json(path / "retirement-status.json")
            stop = read_json(path / "stop-result.json")
            ready = self.roles[role]["ready"]
            if not (intent and status and stop):
                return None
            if (intent.get("run_id") != self.roles[role]["run_id"]
                    or status.get("run_id") != self.roles[role]["run_id"]
                    or status.get("stage") != "complete" or status.get("complete") is not True
                    or stop.get("run_id") != self.roles[role]["run_id"]
                    or stop.get("complete") is not True or stop.get("original_reaped") is not True):
                return None
            original = ready.get("child")
            supervisor = ready.get("supervisor")
            oi = process_info(int(original["pid"])) if original and original.get("pid") else None
            si = process_info(int(supervisor["pid"])) if supervisor and supervisor.get("pid") else None
            if oi and oi.get("live") and str(oi.get("start")) == str(original.get("start")):
                return None
            if si and si.get("live") and str(si.get("start")) == str(supervisor.get("start")):
                return None
            records[role] = {
                "intent": intent, "status": status, "stop_result": stop,
                "original_process": oi, "supervisor_process": si,
                "files": sorted(p.name for p in path.iterdir()),
            }
        snapshot = self.raw_snapshot(self.primary)
        panes = snapshot.get("panes") or []
        tabs = snapshot.get("tabs") or []
        present = {}
        for role in roles:
            run = self.roles[role]["run"]
            found = []
            for key in ("pane_id", "tab_id", "terminal_id"):
                value = run.get(key)
                if not value:
                    continue
                if any(p.get(key) == value for p in panes):
                    found.append(f"pane-or-tab:{key}:{value}")
                if any(t.get(key) == value for t in tabs):
                    found.append(f"tab:{key}:{value}")
            if found:
                present[role] = found
        if present:
            return None
        return {"records": records, "topology": {"snapshot": snapshot}}

    def wait_actual_completion(self, roles=("A", "B"), timeout: float = 120.0) -> dict[str, Any]:
        return self.wait_until("A/B actual retirement completion", self.actual_completion_ready,
                               timeout=timeout)

    def run(self) -> None:
        install_effective_candidate(self.repo, self.primary_deploy)
        primary_source = source_hash(self.primary_deploy)
        repo_source = source_hash(self.repo)
        self.deployments = {
            "primary_candidate": self.manifest(self.primary_deploy),
            "deployment_matches_repo": primary_source["sha256"] == repo_source["sha256"],
            "primary_source": primary_source,
            "repo_source": repo_source,
        }
        atomic_json(self.capture / "deployment-primary.json", self.deployments)
        if not self.deployments["deployment_matches_repo"]:
            raise SetupError("primary deployment does not match effective candidate source")
        self.log("candidate deployment prepared")

        primary = CleanupRuntime(self.repo, self.primary_capture)
        primary.hp_bin = str(self.primary_deploy / ".local" / "bin" / "hp")
        self.primary = primary
        primary.start_server()
        self.start_cleanup_proxy(primary)
        primary.helper_socket_path = self.proxy_socket
        primary.store_path = self.socket_store_for(primary)

        # Keep only the roles required by this interaction: A/B pending setup,
        # F active clean-Neovim client, and G natural result-only.
        order = [
            ("A", "W_A", "A_Stop", False),
            ("B", "W_B", "B_Remove", False),
            ("G", "W_G", "G_Result", False),
            ("F", "W_F", "F_Active", True),
        ]
        for role, workspace_label, origin_label, use_neovim in order:
            self.launch_role(primary, role, f"{workspace_label}_{self.run_id}",
                             origin_label, Path(primary.hp_bin), use_neovim=use_neovim)
        self.wait_helper_quiescent(primary, "post-roles", timeout=120.0)

        h_info = self.expected_primary_helper(primary, "h-initial")
        h_identity = {"pid": h_info["helper"]["process"]["pid"],
                      "start": h_info["helper"]["process"]["start"]}
        self.recorded_identities["H"] = h_identity
        self.h_identity = h_identity
        self.h_argv = h_info["process"]["argv"]
        self.start_watcher(primary, primary.store_path, h_identity)

        # Active F clean-Neovim interaction baseline before any pending cleanup.
        f_before = self.roundtrip(primary, type("OriginView", (), self.roles["F"]["origin"]),
                                  Path(self.roles["F"]["fixture_dir"]),
                                  f"before-pending-{self.run_id}", "F-roundtrip-before")
        f_before_snapshot = self.role_snapshot("F", "pre")

        # G natural exit retains result.json only, with no retirement/stop files.
        g_origin = self.roles["G"]["origin"]
        primary.session_command("g-natural-exit-eof", [
            "pane", "send-keys", g_origin["pane_id"], "ctrl+d"], allow_failure=False)
        g_run_path = self.run_path("G")

        def g_exit_established():
            result = read_json(g_run_path / "result.json")
            if not result:
                return None
            controller = read_json(g_run_path / "controller.json")
            if controller is not None:
                return None
            return {"result": result}
        g_exit = self.wait_until("G natural exit result-only", g_exit_established, timeout=60.0)
        time.sleep(0.5)
        g_exit_record = {
            "result": g_exit["result"],
            "files": sorted(p.name for p in g_run_path.iterdir()),
            "hashes": {p.name: file_snapshot(p) for p in sorted(g_run_path.iterdir()) if p.is_file()},
            "retirement_exists": (g_run_path / "retirement.json").exists(),
            "stop_exists": (g_run_path / "stop.json").exists(),
            "controller": read_json(g_run_path / "controller.json"),
            "snapshot": self.role_snapshot("G", "after-natural-exit"),
            "topology": self.public_topology(primary, "g-after-natural-exit"),
        }
        self.save("g-natural-exit.json", g_exit_record)

        # A: pause the exact supervisor at the real stop boundary, then close origin.
        a_pause = self.pause_supervisor("A", "hold stop processing before native origin close")
        a_close = self.native_close_origin(primary, "A")
        a_stage = self.wait_stage("A", "stop", False, "A pending stop",
                                  timeout=120.0, require_stop_result=False)
        a_pending = {
            "native_close": a_close, "stage": a_stage, "pause": a_pause,
            "snapshot": self.role_snapshot("A", "A-pending-stop"),
            "status_backup": file_snapshot(self.run_path("A") / "retirement-status.json"),
        }
        self.save("a-stop-pending.json", a_pending)

        # M is a managed shell used to invoke the explicit restart command.
        self.m_shell = self.create_restart_shell(primary)

        # B: stop completes, real pane.close is held by proxy -> remove pending.
        b_pane = self.roles["B"]["run"]["pane_id"]
        b_release = self.primary_capture / "release-B-close.json"
        self.configure_proxy_hold(b_pane, b_release, "B")
        b_close = self.native_close_origin(primary, "B")

        def b_remove_held():
            status = read_json(self.run_path("B") / "retirement-status.json")
            hold = self.proxy_hold_for(b_pane)
            if not (status and status.get("stage") == "remove"
                    and status.get("complete") is False and hold):
                return None
            return {"status": status, "hold": hold}
        b_pending_obs = self.wait_until("B pending remove with held real close", b_remove_held,
                                        timeout=120.0)
        b_pending = {
            "native_close": b_close, "observation": b_pending_obs,
            "retirement": read_json(self.run_path("B") / "retirement.json"),
            "stop_result": read_json(self.run_path("B") / "stop-result.json"),
            "files": sorted(p.name for p in self.run_path("B").iterdir()),
            "snapshot": self.role_snapshot("B", "B-pending-remove"),
        }
        self.save("b-remove-pending.json", b_pending)

        primary_pre = {
            "session": {"name": primary.session_name, "socket_path": primary.socket_path,
                        "session_dir": str(primary.session_dir),
                        "tmux_socket": primary.tmux_socket,
                        "tmux_session": primary.tmux_session,
                        "tmux_session_id": primary.tmux_session_id,
                        "tui_pane_id": primary.tui_pane_id},
            "real_socket_identity": self.socket_identity_for(primary.socket_path),
            "proxy": {"socket": self.proxy_socket,
                      "socket_identity": self.socket_identity_for(self.proxy_socket),
                      "process": self.proxy_identity,
                      "live_process": process_info(int(self.proxy_identity["pid"]))},
            "state_root": str(primary.store_path),
            "state_root_stat": {"mode": oct(primary.store_path.stat().st_mode & 0o777),
                                "uid": primary.store_path.stat().st_uid},
            "deployment": str(self.primary_deploy),
            "deployments": self.deployments,
            "helper": h_info, "helper_argv": self.h_argv,
            "helper_ready": read_json(primary.store_path / "helper-ready.json"),
            "helper_record": read_json(primary.store_path / "helper.json"),
            "m_shell": self.m_shell,
            "roles": {role: {k: v for k, v in meta.items() if k != "nvim_callback"}
                      for role, meta in self.roles.items()},
            "f_before_roundtrip": f_before,
            "f_before_snapshot": f_before_snapshot,
            "g_natural_exit": g_exit_record,
            "snapshots": self.snapshot_roles(list(self.roles), "pre-refusal"),
            "topology": self.topology(primary, "pre-refusal"),
            "counter": read_json(primary.store_path / "counter.json"),
        }
        self.save("primary-pre.json", primary_pre)

        # Prior explicit restart refusal while A/B cleanup is genuinely pending.
        a0 = self.run_restart_command(primary, "prior-refusal", self.m_shell,
                                      Path(primary.hp_bin),
                                      f"SECRET-SENTINEL-{self.run_id}-A0")
        a0["helper_immediate"] = self.inspect_helper_state(primary, primary.store_path,
                                                           "prior-refusal-immediate-helper")
        a0["helper_record_immediate"] = read_json(primary.store_path / "helper.json")
        a0["helper_ready_immediate"] = read_json(primary.store_path / "helper-ready.json")
        a0["helper_acquisition_immediate"] = read_json(primary.store_path / "helper-acquisition.json")
        a0["helper_acquisition_exists_immediate"] = (primary.store_path / "helper-acquisition.json").exists()
        a0["helper_start_lock_immediate"] = self._lock_owners(primary.store_path / "helper-start.lock")
        a0["selected_helpers_immediate"] = self.scan_selected_helpers(
            self.proxy_socket, primary.store_path.parent)
        a0["attempt_paths_immediate"] = [str(p) for p in sorted(
            (primary.store_path / "helper-commands").glob("*/attempt.json"))]
        a0["a_paused_immediate"] = process_info(int(self.roles["A"]["ready"]["supervisor"]["pid"]))
        a0["b_proxy_hold_immediate"] = self.proxy_hold_for(b_pane)
        a0["b_release_exists_immediate"] = b_release.exists()
        a0["snapshots_immediate"] = self.snapshot_roles(list(self.roles), "prior-refusal-immediate")
        a0["topology_immediate"] = self.topology(primary, "prior-refusal-immediate")
        a0["g_natural_file_exists_immediate"] = (g_run_path / "result.json").exists()
        a0["g_natural_file_sha_immediate"] = file_snapshot(g_run_path / "result.json").get("sha256")
        a0["counter_immediate"] = read_json(primary.store_path / "counter.json")
        a0["a0_snapshot"] = file_snapshot(Path(a0["attempt_path"])) if a0.get("attempt_path") else None
        self.save("prior-refusal.json", a0)

        # Release only the independent holds after the refusal is fully captured.
        release_meta = {"time_ns": time.time_ns(), "B_close": str(b_release)}
        release_meta["A"] = self.release_supervisor("A", "prior refusal captured")
        atomic_json(b_release, {"time_ns": time.time_ns(), "reason": "prior refusal captured"})
        self.save("pre-retry-release.json", release_meta)

        completed = self.wait_actual_completion(("A", "B"), timeout=120.0)
        reconciled = self.wait_reconcile_after(primary.store_path, release_meta["time_ns"],
                                               "fresh reconcile after A/B completion")
        completed_pre = {
            "time_ns": time.time_ns(),
            "release": release_meta,
            "completion": completed,
            "a_files": {name: file_snapshot(self.run_path("A") / name)
                        for name in ("retirement.json", "retirement-status.json", "stop-result.json")},
            "b_files": {name: file_snapshot(self.run_path("B") / name)
                        for name in ("retirement.json", "retirement-status.json", "stop-result.json")},
            "roles_snapshot": self.snapshot_roles(list(self.roles), "pre-retry"),
            "topology": self.public_topology(primary, "pre-retry"),
            "helper": self.inspect_helper_state(primary, primary.store_path, "pre-retry-helper"),
            "helper_record": read_json(primary.store_path / "helper.json"),
            "helper_ready": read_json(primary.store_path / "helper-ready.json"),
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "attempt_paths": [str(p) for p in sorted(
                (primary.store_path / "helper-commands").glob("*/attempt.json"))],
            "counter": read_json(primary.store_path / "counter.json"),
            "reconcile_status": read_json(primary.store_path / "reconcile-status.json"),
            "fresh_reconcile_observed": reconciled,
            "g_result": file_snapshot(g_run_path / "result.json"),
            "f_before_snapshot": f_before_snapshot,
        }
        self.save("completed-pre-retry.json", completed_pre)

        # Later distinct explicit retry: must succeed and replace H only.
        a1 = self.run_restart_command(primary, "retry", self.m_shell, Path(primary.hp_bin),
                                      f"SECRET-SENTINEL-{self.run_id}-A1")
        retry_end_ns = a1["end_ns"]
        # Capture the exact J/ACK/initial-read evidence immediately after return.
        retry_proxy_state = read_json(self.proxy_capture / "proxy-state.json") or {}
        self.save("retry-proxy-state.json", retry_proxy_state)
        trace_src = self.proxy_capture / "proxy-trace.jsonl"
        if trace_src.exists():
            shutil.copy2(trace_src, self.capture / "retry-proxy-trace.jsonl")
        helper_ready_path = primary.store_path / "helper-ready.json"
        try:
            ready_stat = helper_ready_path.stat()
            ready_stat_record = {"exists": True, "mtime_ns": ready_stat.st_mtime_ns,
                                 "size": ready_stat.st_size,
                                 "mode": oct(ready_stat.st_mode & 0o777), "uid": ready_stat.st_uid}
        except OSError:
            ready_stat_record = {"exists": False}
        retry = {
            "command": a1,
            "helper": self.inspect_helper_state(primary, primary.store_path, "retry-helper"),
            "helper_record": read_json(primary.store_path / "helper.json"),
            "helper_ready": read_json(primary.store_path / "helper-ready.json"),
            "helper_ready_stat": ready_stat_record,
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "attempt_paths": [str(p) for p in sorted(
                (primary.store_path / "helper-commands").glob("*/attempt.json"))],
            "helper_acquisition": read_json(primary.store_path / "helper-acquisition.json"),
            "helper_acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "proxy_state": retry_proxy_state,
            "proxy_state_path": str(self.capture / "retry-proxy-state.json"),
            "proxy_trace_path": str(self.capture / "retry-proxy-trace.jsonl"),
            "roles_snapshot": self.snapshot_roles(list(self.roles), "post-retry"),
            "topology": self.public_topology(primary, "post-retry"),
            "counter": read_json(primary.store_path / "counter.json"),
            "g_result": file_snapshot(g_run_path / "result.json"),
            "a0_after": file_snapshot(Path(a0["attempt_path"])) if a0.get("attempt_path") else None,
            "a_files": {name: file_snapshot(self.run_path("A") / name)
                        for name in ("retirement.json", "retirement-status.json", "stop-result.json")},
            "b_files": {name: file_snapshot(self.run_path("B") / name)
                        for name in ("retirement.json", "retirement-status.json", "stop-result.json")},
        }
        # Same established F client/original interaction after retry.
        f_after = self.roundtrip(primary, type("OriginView", (), self.roles["F"]["origin"]),
                                 Path(self.roles["F"]["fixture_dir"]),
                                 f"after-retry-{self.run_id}", "F-roundtrip-after")
        retry["f_after_roundtrip"] = f_after
        self.save("retry.json", retry)

        # Bounded settled observation window after retry return.
        time.sleep(1.1)
        settled_reconcile = self.wait_reconcile_after(primary.store_path, retry_end_ns,
                                                       "fresh reconcile after retry")
        post_window = {
            "time_ns": time.time_ns(),
            "helper": self.inspect_helper_state(primary, primary.store_path, "post-window-helper"),
            "helper_record": read_json(primary.store_path / "helper.json"),
            "helper_ready": read_json(primary.store_path / "helper-ready.json"),
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "attempt_paths": [str(p) for p in sorted(
                (primary.store_path / "helper-commands").glob("*/attempt.json"))],
            "helper_acquisition": read_json(primary.store_path / "helper-acquisition.json"),
            "helper_acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "roles_snapshot": self.snapshot_roles(list(self.roles), "post-window"),
            "topology": self.public_topology(primary, "post-window"),
            "counter": read_json(primary.store_path / "counter.json"),
            "reconcile_status": read_json(primary.store_path / "reconcile-status.json"),
            "fresh_reconcile_observed": settled_reconcile,
            "g_result": file_snapshot(g_run_path / "result.json"),
            "a0": file_snapshot(Path(a0["attempt_path"])) if a0.get("attempt_path") else None,
            "a_files": {name: file_snapshot(self.run_path("A") / name)
                        for name in ("retirement.json", "retirement-status.json", "stop-result.json")},
            "b_files": {name: file_snapshot(self.run_path("B") / name)
                        for name in ("retirement.json", "retirement-status.json", "stop-result.json")},
            "proxy_state": read_json(self.proxy_capture / "proxy-state.json") or {},
        }
        self.save("post-window.json", post_window)

        self.save("scenario.json", {
            "ok": True, "run_id": self.run_id, "deployments": self.deployments,
            "identities": self.recorded_identities, "roles": self.roles,
            "h_identity": h_identity, "a0_attempt_path": a0.get("attempt_path"),
            "a1_attempt_path": a1.get("attempt_path"),
            "g_result_sha256": g_exit_record["hashes"]["result.json"]["sha256"],
        })
        self.stages.update({"a0_status": a0["status_raw"], "a1_status": a1["status_raw"]})

    def socket_store_for(self, runtime: CleanupRuntime) -> Path:
        from tests.hp.helper_restart_dead_driver import socket_store
        return socket_store(self.proxy_socket, runtime.private / "runtime")

    def socket_identity_for(self, path: str) -> dict[str, Any]:
        from tests.hp.helper_restart_dead_driver import socket_identity
        return socket_identity(path)

    def manifest(self, root: Path) -> dict[str, Any]:
        from tests.hp.helper_restart_dead_driver import manifest
        return manifest(root)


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
        status.update(getattr(driver, "stages", {}))
        print(f"HELPER_RESTART_CLEANUP_CLEARED_ERROR: {driver.error}", file=sys.stderr)
        try:
            driver.save("scenario.json", {
                "ok": False, "error": driver.error, "run_id": driver.run_id,
                "deployments": driver.deployments,
                "stages": driver.stages, "identities": driver.recorded_identities,
                "roles": driver.roles,
            })
        except Exception:
            pass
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
