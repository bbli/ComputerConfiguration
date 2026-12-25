"""CLIENT-TAKEOVER-ERROR support: failed existing-run acquisition preserves A.

Reuses the retained real original-Herdr-TUI/clean-Neovim/public-socket/procfs/
rendered-screen harness and controlled offline `pi` fixture.  One stable
proxy-session directory (herdr.sock and herdr-client.sock) is selected for both
the initial old-controller launch and the later ordinary attach from a sibling
pane in the exact same originating Herdr tab.  The first real client-control
connection after arming forwards unchanged nonempty request bytes to the real
server, records and drops the first real upstream response, and closes without
writing a synthetic response/error.  No controller, rollback, result or
server-side rejection is fabricated.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from tests.hp.client_default_takeover_support import (
    TAKEOVER_FIXTURE_SCRIPT,
    ClientDefaultTakeoverRuntimeMixin,
)
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _live_process,
    _process_stat,
    strip_ansi,
)
from tests.hp.start_attach_error_support import StartAttachErrorRuntime


class ClientTakeoverErrorRuntime(ClientDefaultTakeoverRuntimeMixin, StartAttachErrorRuntime):
    """Real existing-run failed-attach scenario over one unchanged proxy inode."""

    def __init__(self, repo_root: Path, capture_dir: Path):
        StartAttachErrorRuntime.__init__(self, repo_root, capture_dir)
        # Replace the simpler CLI-PI fixture with the retained controlled
        # fixture that records PID/kernel-start/nonce/input and TTY context.
        self.fixture_pi.write_text(TAKEOVER_FIXTURE_SCRIPT, encoding="utf-8")
        self.fixture_pi.chmod(0o755)
        self.fixture_source = TAKEOVER_FIXTURE_SCRIPT
        self.argsv = []
        self.failed_stderr = self.private / "existing-attach.stderr"
        self.failed_status = self.private / "existing-attach.status"
        self.failed_marker = f"__HP_TAKEOVERERROR_FAILED_{self.run_id.upper()}_RC="
        self.old_tree: list[dict[str, Any]] = []
        self.old_raw: dict[str, Any] | None = None
        self.old_state: dict[str, Any] | None = None
        self.old_controller: dict[str, Any] | None = None
        self.base_focus: dict[str, Any] | None = None
        self.base_public: dict[str, Any] | None = None
        self.shell_contexts: dict[str, Any] = {}
        self.proxy_info: dict[str, Any] | None = None
        self.client_context_processes: dict[str, dict[str, Any]] = {}
        self._write_takeover_error_identity()

    def _write_takeover_error_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "client_takeover_error_support.py",
            self.repo / "tests" / "hp" / "test_client_takeover_error.py",
        ):
            if path.is_file():
                extra[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True
            ).strip()
        except Exception:
            head = None
        self.save(
            "client-takeover-error-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "client_takeover_error_files_sha256": extra,
                    "scenario": "CLIENT-TAKEOVER-ERROR",
                },
                indent=2,
            )
            + "\n",
        )

    def build_hp_command(self) -> str:
        assert self.proxy_path is not None
        command = shlex.join([self.hp_bin, *self.argsv])
        bound = f"HERDR_SOCKET_PATH={shlex.quote(str(self.proxy_path))} {command}"
        index = 1
        while True:
            name = "intended-argv.json" if index == 1 else f"intended-argv-{index}.json"
            if not (self.out / name).exists():
                self.save(name, json.dumps(self.argsv, indent=2) + "\n")
                break
            index += 1
        return bound

    def prepare_sibling_env(self, new_origin: Origin) -> dict[str, Any]:
        """Export the controlled fixture token/records/PATH in sibling shell."""
        probe = self.private / "new-client-environment-probe.txt"
        if probe.exists():
            probe.unlink()
        command = (
            f"export PATH={shlex.quote(str(self.caller_bin))}:$PATH "
            f"CLIPI_FIXTURE_TOKEN_FILE={shlex.quote(str(self.token_file))} "
            f"CLIPI_FIXTURE_RECORD_DIR={shlex.quote(str(self.records))} && "
            f"{{ command -v pi; pwd; }} > {shlex.quote(str(probe))}"
        )
        self.submit_line(new_origin, command, "new-client-environment")
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            if probe.is_file():
                lines = probe.read_text(encoding="utf-8", errors="replace").splitlines()
                if len(lines) >= 2 and lines[0].strip() and lines[1].strip():
                    info = {
                        "resolved_pi": lines[0].strip(),
                        "expected_pi": str(self.fixture_pi),
                        "cwd": lines[1].strip(),
                        "expected_cwd": str(self.cwd),
                        "decoy_invoked": self.decoy_invoked.exists(),
                        "sentinel_exists": self.sentinel.exists(),
                        "matched": (
                            lines[0].strip() == str(self.fixture_pi)
                            and Path(lines[1].strip()).resolve() == self.cwd.resolve()
                            and not self.decoy_invoked.exists()
                            and not self.sentinel.exists()
                        ),
                    }
                    self.save("stage1-new-client-shell-probe.json", json.dumps(info, indent=2) + "\n")
                    if not info["matched"]:
                        raise SetupError("new client shell context not established: " + json.dumps(info))
                    self.shell_contexts["new"] = info
                    return info
            deadline.sleep(0.25)
        raise SetupError("new client shell environment probe did not settle within 30s")

    def wait_takeover_startup_record(self) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            files = sorted(self.records.glob("startup-*.json"))
            if len(files) == 1:
                try:
                    record = json.loads(files[0].read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    record = None
                if isinstance(record, dict) and all(
                    key in record for key in ("pid", "start", "nonce", "argv", "cwd")
                ):
                    self.save("old-fixture-startup-record.json", json.dumps(record, indent=2) + "\n")
                    return record
            self.log(f"startup-record wait index={index} count={len(files)}")
            deadline.sleep(0.25)
        raise SetupError("controlled fixture startup record did not appear within 30s")

    def client_request_byte_events(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for path in sorted(self.out.glob("client-proxy-event-*-client-control-request-bytes.json")):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(value, dict):
                events.append({"file": path.name, **value})
        return events

    def capture_context_process_starts(self, callback: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key in ("nvim_pid", "job_pid"):
            pid = int(callback.get(key) or 0)
            stat_result = _process_stat(pid) if pid else None
            if not stat_result:
                raise SetupError(f"{key} process identity unavailable: {pid}")
            result[key] = {"pid": pid, "start": str(stat_result["start"])}
        self.client_context_processes = result
        self.save("stage1-client-context-processes.json", json.dumps(result, indent=2) + "\n")
        return result

    def proxy_inode_check(self) -> dict[str, Any]:
        assert self.proxy_path is not None and self.proxy_info is not None
        stat_result = os.stat(self.proxy_path)
        same = (
            stat_result.st_dev == self.proxy_info.get("proxy_dev")
            and stat_result.st_ino == self.proxy_info.get("proxy_ino")
        )
        info = {
            "proxy_path": str(self.proxy_path),
            "baseline_dev": self.proxy_info.get("proxy_dev"),
            "baseline_ino": self.proxy_info.get("proxy_ino"),
            "current_dev": stat_result.st_dev,
            "current_ino": stat_result.st_ino,
            "unchanged_inode": same,
        }
        self.save("stage2-proxy-inode-check.json", json.dumps(info, indent=2) + "\n")
        return info

    def state_artifacts(self, state: dict[str, Any], label: str) -> dict[str, Any]:
        path = state["path"]
        info = {
            "label": label,
            "time": time.time(),
            "controller": self._read_json(path / "controller.json"),
            "result": self._read_json(path / "result.json"),
            "withdrawn": self._read_json(path / "withdrawn.json"),
            "stop": self._read_json(path / "stop.json"),
            "failure": self._read_json(path / "failure.json"),
            "ready": self._read_json(path / "ready.json"),
            "run": self._read_json(path / "run.json"),
        }
        self.save(f"{label}-state-artifacts.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def wait_shell_usable_marker(self, view: Origin, marker: str, label: str) -> dict[str, Any]:
        prefix = "HP_TAKEOVER_ERROR_SHELL_"
        suffix = marker[len(prefix):]
        # Split output arguments keep echoed command text from containing the
        # contiguous marker; the marker proves actual shell execution.
        command = f"printf '%s%s\\n' {prefix} {suffix}"
        self.submit_line(view, command, f"{label}-command")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = {"pane": "", "outer": ""}
        while deadline.remaining() > 0:
            index += 1
            _, pane = self.pane_read(f"{label}-{index:02}-pane", view.pane_id, fmt="text")
            outer = strip_ansi(self.tmux_capture(f"{label}-{index:02}-outer", allow_failure=True).stdout)
            last = {"pane": pane, "outer": outer}
            if marker in self.normalized(pane) and marker in self.normalized(outer):
                info = {
                    "marker": marker,
                    "shell_command": command,
                    "pane_text": pane,
                    "outer_contains_marker": True,
                    "marker_contiguous_only_after_execution": True,
                    "usable": True,
                    "index": index,
                }
                self.save(f"{label}-usable.json", json.dumps(info, indent=2, default=str) + "\n")
                return info
            deadline.sleep(0.5)
        self.save(f"{label}-timeout.json", json.dumps(last, indent=2, default=str) + "\n")
        raise SetupError(f"{label}: usable shell-output marker did not render in pane and outer")

    def capture_old_client_outcome(self, origin: Origin, new_origin: Origin, state: dict[str, Any], label: str) -> dict[str, Any]:
        assert self.old_controller is not None
        old_proc = self.old_controller["process"]
        current = self._read_json(state["path"] / "controller.json")
        old_live = _live_process(old_proc["pid"], old_proc["start"])
        old_token_match = bool(current and current.get("token") == self.old_controller.get("token"))
        current_live = bool(
            current
            and isinstance(current.get("process"), dict)
            and _live_process(current["process"].get("pid"), current["process"].get("start"))
        )
        current_at_new = bool(current and current.get("pane_id") == new_origin.pane_id)
        current_at_old = bool(current and current.get("pane_id") == origin.pane_id)
        new_controller_live_at_new_pane = current_live and current_at_new
        if current is None and not old_live:
            category = "old_controller_gone_controller_absent"
        elif old_token_match and old_live:
            category = "old_controller_token_and_process_live"
        elif old_token_match and not old_live:
            category = "old_token_record_remains_process_gone"
        elif current is None and old_live:
            category = "old_process_live_controller_record_absent"
        elif current_live:
            category = "some_controller_record_live_host_recorded"
        else:
            category = "controller_state_uncertain"
        _, old_text = self.pane_read(f"{label}-old-pane-text", origin.pane_id, fmt="text")
        _, new_text = self.pane_read(f"{label}-new-pane-text", new_origin.pane_id, fmt="text")
        info = {
            "time": time.time(),
            "label": label,
            "old_controller_baseline": self.old_controller,
            "old_controller_process_live": old_live,
            "current_controller_record": current,
            "current_controller_process_live": current_live,
            "current_controller_old_token_matches": old_token_match,
            "current_controller_at_old_pane": current_at_old,
            "current_controller_at_new_pane": current_at_new,
            "new_controller_live_at_new_pane": new_controller_live_at_new_pane,
            "category": category,
            "server_control_owner_asserted": False,
            "uncertainty": (
                "The new attach forwarded real client bytes and its real upstream response was dropped. "
                "Local process/controller records are recorded; response loss does not establish which "
                "control owner the server currently serves."
            ),
            "old_pane_text": old_text,
            "new_pane_text": new_text,
        }
        self.save(f"{label}-old-client-outcome.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def evaluate_preconditions(
        self,
        origin: Origin,
        new_origin: Origin,
        callback: dict[str, Any],
        old_startup: dict[str, Any],
        old_ready: dict[str, Any],
        old_echo: dict[str, Any],
        old_input: dict[str, Any],
        state: dict[str, Any],
        pre_proxy: dict[str, Any],
        proxy_inode: dict[str, Any],
    ) -> dict[str, Any]:
        run, ready, controller = state["run"], state["ready"], state["controller"]
        old_proc = controller.get("process") or {}
        old_line = f"old-client-input-{self.run_id}"
        old_ctx = self.shell_contexts.get("old", {})
        old_shell_match = (
            old_ctx.get("resolved_pi") == old_ctx.get("expected_pi")
            and old_ctx.get("shell_resolved_cwd") == old_ctx.get("expected_cwd")
            and old_ctx.get("operand_exists") is True
            and old_ctx.get("server_has_caller_bin") is False
            and not old_ctx.get("decoy_invoked_before")
            and not old_ctx.get("sentinel_exists_before")
        )
        checks = {
            "same_origin_tab": origin.tab_id == new_origin.tab_id and origin.workspace_id == new_origin.workspace_id,
            "distinct_pane": origin.pane_id != new_origin.pane_id,
            "distinct_terminal": origin.terminal_id != new_origin.terminal_id,
            "old_clean_nvim_input_active": "t" in str(callback.get("mode", ""))
            and "TERMINAL" in self.out.joinpath("origin-nvim-mode-before.txt").read_text(encoding="utf-8"),
            "old_nvim_process_live": _live_process(
                self.client_context_processes.get("nvim_pid", {}).get("pid"),
                self.client_context_processes.get("nvim_pid", {}).get("start"),
            ),
            "old_shell_context_matched": bool(old_shell_match),
            "new_shell_context_matched": bool(self.shell_contexts.get("new", {}).get("matched")),
            "one_stable_proxy_inode": bool(proxy_inode.get("unchanged_inode")),
            "state_bound_to_proxy_path": run.get("socket") == str(self.proxy_path),
            "proxy_companion_unarmed_before_fault": (
                pre_proxy.get("client", {}).get("armed") is False
                and pre_proxy.get("client", {}).get("control_dropped") is False
                and len(pre_proxy.get("client", {}).get("control_requests") or []) == 0
            ),
            "proxy_api_unarmed_no_close": (
                "pane.close" not in (pre_proxy.get("api", {}).get("method_names") or [])
            ),
            "old_startup_matches": bool(old_startup.get("matched")),
            "old_client_controller_live": _live_process(old_proc.get("pid"), old_proc.get("start")),
            "old_controller_at_old_pane": controller.get("pane_id") == origin.pane_id
            and controller.get("terminal_id") == origin.terminal_id,
            "old_ready_displayed": bool(old_ready.get("settled")),
            "old_echo_displayed": bool(old_echo.get("settled")),
            "old_input_exact_line": old_input.get("line") == old_line,
            "old_input_pid_start_nonce": old_input.get("pid") == int(self.old_raw["pid"])
            and str(old_input.get("start")) == str(self.old_raw["start"])
            and old_input.get("nonce") == self.old_raw.get("nonce"),
            "one_run_dir": len(self._run_dirs()) == 1,
            "one_startup_record": len(self.startup_files()) == 1,
            "one_input_record": len(self._input_files()) == 1,
            "no_result": not (state["path"] / "result.json").exists(),
            "no_failure": not (state["path"] / "failure.json").exists(),
            "no_withdrawn": not (state["path"] / "withdrawn.json").exists(),
            "no_stop": not (state["path"] / "stop.json").exists(),
            "old_process_tree_recorded": bool(self.old_tree),
            "decoy_sentinel_absent": not self.decoy_invoked.exists() and not self.sentinel.exists(),
            "old_fixture_identity_live": _live_process(self.old_raw["pid"], self.old_raw["start"]),
            "hp_child_matches_fixture": ready.get("child", {}).get("pid") == self.old_raw["pid"]
            and str(ready.get("child", {}).get("start")) == str(self.old_raw["start"]),
        }
        info = {
            "checks": checks,
            "matched": all(checks.values()),
            "old_controller": controller,
            "old_run": run,
            "old_ready_delta": ready,
            "old_input": old_input,
            "proxy_inode": proxy_inode,
        }
        self.save("stage2-precondition-checks.json", json.dumps(info, indent=2, default=str) + "\n")
        if not all(checks.values()):
            raise SetupError("CLIENT-TAKEOVER-ERROR preconditions not established: " + json.dumps(info, indent=2, default=str))
        return info

    def evaluate_failure_and_preservation(
        self,
        origin: Origin,
        new_origin: Origin,
        callback: dict[str, Any],
        state: dict[str, Any],
        raw: dict[str, Any],
        returned: dict[str, Any],
        proxy_drop: dict[str, Any],
        request_events: list[dict[str, Any]],
        shell_witness: dict[str, Any],
        baseline: dict[str, Any],
        baseline_focus: dict[str, Any],
        baseline_artifacts: dict[str, Any],
        baseline_proxy: dict[str, Any],
        post1: dict[str, Any],
        post2: dict[str, Any],
        post1_focus: dict[str, Any],
        post2_focus: dict[str, Any],
        post1_artifacts: dict[str, Any],
        post2_artifacts: dict[str, Any],
        post1_proxy: dict[str, Any],
        post2_proxy: dict[str, Any],
        old_outcome: dict[str, Any],
    ) -> dict[str, Any]:
        run, ready = state["run"], state["ready"]
        Hs, child = ready["supervisor"], ready["child"]
        P, B = run["pane_id"], run["tab_id"]
        W, O, C, N = origin.workspace_id, origin.tab_id, origin.pane_id, new_origin.pane_id
        old_proc = self.old_controller["process"]
        diag = returned.get("stderr_text") or ""
        diag_lower = diag.lower()
        combined = self.normalized((returned.get("pane_text") or "") + "\n" + (returned.get("outer") or ""))
        transport_error_tokens = (
            "attachment stream ended",
            "attachment failed",
            "broken pipe",
            "connection reset",
            "connection aborted",
            "connection refused",
            "errno 32",
            "errno 104",
            "errno 111",
        )
        unrelated_preflight_tokens = (
            "usage:",
            "requires terminal stdin",
            "must run inside",
            "agent executable unavailable",
            "no live hp agents associated",
            "pi print mode is not supported",
            "pi json/rpc mode is not supported",
        )
        clear_transport_error = any(token in diag_lower for token in transport_error_tokens) and not any(
            token in diag_lower for token in unrelated_preflight_tokens
        )
        nonempty_request_events = [
            item
            for item in request_events
            if item.get("length", 0) > 0 and item.get("forwarded") is True and item.get("bytes_hex")
        ]
        dropped = proxy_drop.get("dropped_response") or {}
        close_requests = (proxy_drop.get("control_requests") or [])
        client_control_requests = proxy_drop.get("control_requests") or []
        post1_client = post1_proxy.get("client") or {}
        post2_client = post2_proxy.get("client") or {}
        post1_api = post1_proxy.get("api") or {}
        post2_api = post2_proxy.get("api") or {}
        baseline_api_methods = baseline_proxy.get("api", {}).get("method_names") or []
        post1_methods = post1_api.get("method_names") or []
        post2_methods = post2_api.get("method_names") or []
        baseline_client_connections = (baseline_proxy.get("client") or {}).get("connections")
        baseline_client_requests = len((baseline_proxy.get("client") or {}).get("control_requests") or [])
        post1_client_connections = post1_client.get("connections")
        post2_client_connections = post2_client.get("connections")
        post1_client_requests = len(post1_client.get("control_requests") or [])
        post2_client_requests = len(post2_client.get("control_requests") or [])
        old_outcome_live = old_outcome.get("old_controller_process_live")
        new_controller_live_at_new = bool(
            (post1_artifacts.get("controller") or {}).get("pane_id") == new_origin.pane_id
            or (post2_artifacts.get("controller") or {}).get("pane_id") == new_origin.pane_id
        ) and any(
            _live_process(
                ((item.get("controller") or {}).get("process") or {}).get("pid"),
                ((item.get("controller") or {}).get("process") or {}).get("start"),
            )
            for item in (post1_artifacts, post2_artifacts)
            if (item.get("controller") or {}).get("pane_id") == new_origin.pane_id
        )
        def same_public_identity(cap):
            base_tabs = {t.get("tab_id"): t for t in baseline.get("tabs") or []}
            cap_tabs = {t.get("tab_id"): t for t in cap.get("tabs") or []}
            base_panes = {p.get("pane_id"): p for p in baseline.get("panes") or []}
            cap_panes = {p.get("pane_id"): p for p in cap.get("panes") or []}
            return {
                "same_tab_ids": set(base_tabs) == set(cap_tabs),
                "same_pane_ids": set(base_panes) == set(cap_panes),
                "same_agents": (cap.get("agents") or []) == (baseline.get("agents") or []),
                "origin_and_new_panes_present": (
                    origin.pane_id in cap_panes
                    and new_origin.pane_id in cap_panes
                    and cap_panes.get(origin.pane_id, {}).get("terminal_id") == origin.terminal_id
                    and cap_panes.get(new_origin.pane_id, {}).get("terminal_id") == new_origin.terminal_id
                ),
                "a_pane_present": P in cap_panes,
                "a_backing_tab_present": B in cap_tabs,
                "a_backing_pane_identity": (
                    (cap_panes.get(P) or {}).get("tab_id") == B
                    and (cap_panes.get(P) or {}).get("terminal_id") == state["config"].get("terminal_id")
                ),
            }
        def artifacts_clean(art):
            return (
                art.get("result") is None
                and art.get("withdrawn") is None
                and art.get("stop") is None
                and art.get("failure") is None
            )
        def same_run_identity(cap):
            run_now = self._read_json(state["path"] / "run.json") or {}
            return (
                run_now.get("id") == run["id"]
                and run_now.get("name") == run["name"]
                and run_now.get("origin_tab_id") == origin.tab_id
                and run_now.get("pane_id") == P
                and run_now.get("tab_id") == B
                and run_now.get("terminal_id") == state["config"].get("terminal_id")
            )
        p1_ident = same_public_identity(post1)
        p2_ident = same_public_identity(post2)
        stage3_checks = {
            "new_control_connection_observed": len(client_control_requests) >= 1,
            "last_control_request_forwarded_to_real_server": bool(
                client_control_requests
                and client_control_requests[-1].get("forwarded_to_real_server") is True
            ),
            "nonempty_real_request_bytes_forwarded": bool(nonempty_request_events),
            "real_upstream_response_recorded": bool(dropped.get("raw_hex")) and dropped.get("length", 0) > 0,
            "response_delivery_dropped": dropped.get("delivered_to_client") is False,
            "no_synthetic_error_written": dropped.get("synthetic_error_written") is False,
            "proxy_one_shot_released": proxy_drop.get("armed") is False,
            "control_dropped_flag": proxy_drop.get("control_dropped") is True,
            "failed_invocation_completed_nonzero": returned.get("status") not in (None, 0),
            "failed_status_markers_consistent": returned.get("marker_rc_pane") == returned.get("status")
            and returned.get("marker_rc_outer") == returned.get("status"),
            "clear_attachment_or_stream_error": clear_transport_error,
            "no_false_control_success_claim": not any(
                token in diag_lower
                for token in (
                    "attached successfully",
                    "controller established",
                    "launch succeeded",
                    "cleanup complete",
                    "cleanup succeeded",
                    "startup cleanup incomplete",
                )
            ),
            "no_false_agent_exit_claim": not any(
                token in diag_lower
                for token in (
                    "original agent exited before first attachment",
                    "original agent terminated by signal",
                )
            ),
            "diagnostic_rendered": any(token in combined.lower() for token in transport_error_tokens),
            "usable_shell_witness": bool(shell_witness.get("usable"))
            and bool(shell_witness.get("outer_contains_marker")),
            "no_live_new_controller_at_new_pane": new_controller_live_at_new is False,
            "failed_process_not_left_as_new_shell_foreground": (
                (post1.get("new_process") or {}).get("shell_pid") == getattr(self, "new_shell_pid", None)
                and (post2.get("new_process") or {}).get("shell_pid") == getattr(self, "new_shell_pid", None)
            )
            if getattr(self, "new_shell_pid", None) is not None
            else False,
        }
        stage4_checks = {
            "two_bounded_post_observations": post2.get("time", 0) - post1.get("time", 0) >= 1.0,
            "same_run_identity_post1": same_run_identity(post1),
            "same_run_identity_post2": same_run_identity(post2),
            "same_a_pane_post1": (post1.get("backing_pane") or {}).get("pane_id") == P
            and (post1.get("backing_pane") or {}).get("terminal_id") == state["config"].get("terminal_id")
            and (post1.get("backing_pane") or {}).get("tab_id") == B,
            "same_a_pane_post2": (post2.get("backing_pane") or {}).get("pane_id") == P
            and (post2.get("backing_pane") or {}).get("terminal_id") == state["config"].get("terminal_id")
            and (post2.get("backing_pane") or {}).get("tab_id") == B,
            "same_supervisor_live_post1": _live_process(Hs["pid"], Hs["start"]),
            "same_supervisor_live_post2": _live_process(Hs["pid"], Hs["start"]),
            "same_child_live_post1": _live_process(child["pid"], child["start"]),
            "same_child_live_post2": _live_process(child["pid"], child["start"]),
            "same_fixture_live_post1": _live_process(raw["pid"], raw["start"]),
            "same_fixture_live_post2": _live_process(raw["pid"], raw["start"]),
            "same_fixture_startup_records": (post1.get("startup_records") or []) == [f"startup-{raw['pid']}-{raw['nonce']}.json"]
            and (post2.get("startup_records") or []) == [f"startup-{raw['pid']}-{raw['nonce']}.json"],
            "one_run_dir_post1": len(post1.get("run_dirs") or []) == 1,
            "one_run_dir_post2": len(post2.get("run_dirs") or []) == 1,
            "one_startup_record_post1": len(post1.get("startup_records") or []) == 1,
            "one_startup_record_post2": len(post2.get("startup_records") or []) == 1,
            "one_input_record_post1": len(post1.get("input_records") or []) == 1,
            "one_input_record_post2": len(post2.get("input_records") or []) == 1,
            "no_result_withdraw_stop_failure_post1": artifacts_clean(post1_artifacts),
            "no_result_withdraw_stop_failure_post2": artifacts_clean(post2_artifacts),
            "no_result_withdraw_stop_failure_baseline": artifacts_clean(baseline_artifacts),
            "counter_unchanged": post1.get("counter") == baseline.get("counter")
            and post2.get("counter") == baseline.get("counter"),
            "public_agents_unchanged": p1_ident["same_agents"] and p2_ident["same_agents"],
            "same_tab_ids_post1": p1_ident["same_tab_ids"],
            "same_tab_ids_post2": p2_ident["same_tab_ids"],
            "same_pane_ids_post1": p1_ident["same_pane_ids"],
            "same_pane_ids_post2": p2_ident["same_pane_ids"],
            "surrounding_panes_present_post1": p1_ident["origin_and_new_panes_present"],
            "surrounding_panes_present_post2": p2_ident["origin_and_new_panes_present"],
            "A_pane_present_post1": p1_ident["a_pane_present"],
            "A_pane_present_post2": p2_ident["a_pane_present"],
            "A_backing_tab_present_post1": p1_ident["a_backing_tab_present"],
            "A_backing_tab_present_post2": p2_ident["a_backing_tab_present"],
            "A_backing_pane_identity_post1": p1_ident["a_backing_pane_identity"],
            "A_backing_pane_identity_post2": p2_ident["a_backing_pane_identity"],
            "old_nvim_process_live_post2": _live_process(
                self.client_context_processes.get("nvim_pid", {}).get("pid"),
                self.client_context_processes.get("nvim_pid", {}).get("start"),
            ),
            "old_terminal_job_shell_live_post2": _live_process(
                self.client_context_processes.get("job_pid", {}).get("pid"),
                self.client_context_processes.get("job_pid", {}).get("start"),
            ),
            "new_shell_process_live_post2": (
                _live_process(getattr(self, "new_shell_pid", None), getattr(self, "new_shell_start", None))
                if getattr(self, "new_shell_pid", None)
                else False
            ),
            "no_destructive_pane_close": "pane.close" not in post1_methods and "pane.close" not in post2_methods,
            "no_destructive_pane_move": post1_methods.count("pane.move") == baseline_api_methods.count("pane.move")
            and post2_methods.count("pane.move") == baseline_api_methods.count("pane.move"),
            "no_destructive_release_agent": "pane.release_agent" not in post1_methods
            and "pane.release_agent" not in post2_methods,
            "no_new_layout_apply_after_failure": post1_methods.count("layout.apply") == baseline_api_methods.count("layout.apply")
            and post2_methods.count("layout.apply") == baseline_api_methods.count("layout.apply"),
            "no_auto_retry_control_connection_stable": post1_client_connections == post2_client_connections
            and post2_client_connections is not None
            and post2_client_connections >= (baseline_client_connections or 0) + 1,
            "no_auto_retry_control_request_stable": post1_client_requests == post2_client_requests
            and post2_client_requests >= baseline_client_requests + 1,
            "baseline_public_focus": baseline_focus.get("focused_workspace_id") == W
            and baseline_focus.get("focused_tab_id") == O
            and baseline_focus.get("focused_pane_id") == C,
            "post1_public_focus": post1_focus.get("focused_workspace_id") == W
            and post1_focus.get("focused_tab_id") == O
            and post1_focus.get("focused_pane_id") == C,
            "post2_public_focus": post2_focus.get("focused_workspace_id") == W
            and post2_focus.get("focused_tab_id") == O
            and post2_focus.get("focused_pane_id") == C,
            "post1_origin_style_retained": post1_focus.get("origin_style") == baseline_focus.get("origin_style")
            and post1_focus.get("origin_style") is not None,
            "post2_origin_style_retained": post2_focus.get("origin_style") == baseline_focus.get("origin_style")
            and post2_focus.get("origin_style") is not None,
            "actual_controller_outcome_recorded": bool(old_outcome.get("category"))
            and old_outcome.get("server_control_owner_asserted") is False,
        }
        stages = {
            "Stage 3": stage3_checks,
            "Stage 4": stage4_checks,
        }
        info = {
            "checks": {**stage3_checks, **stage4_checks},
            "stages": stages,
            "stage_matched": {name: all(values.values()) for name, values in stages.items()},
            "matched": all(stage3_checks.values()) and all(stage4_checks.values()),
            "all_stages_matched": all(all(values.values()) for values in stages.values()),
            "old_controller_outcome": old_outcome,
            "proxy_client_snapshots": {"baseline": baseline_proxy.get("client"), "post1": post1_client, "post2": post2_client},
            "failed_return": returned,
            "dropped_response": dropped,
            "request_byte_events": request_events,
        }
        self.save("client-takeover-error-outcome-observations.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["all_stages_matched"]:
            raise AssertionError("CLIENT-TAKEOVER-ERROR outcome contradicted: " + json.dumps(info, indent=2, default=str))
        return info
