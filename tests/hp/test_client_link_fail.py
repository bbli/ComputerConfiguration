"""CLIENT-LINK-FAIL: established link loss, restoration, and manual reattach."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from typing import Any

from tests.hp.client_link_fail_support import ClientLinkFailRuntime
from tests.hp.place_a_support import _all_stat_rows, _live_process, _process_record, _process_stat


class TestClientLinkFail(unittest.TestCase):
    @staticmethod
    def _same_server(cap: dict[str, Any], context: dict[str, Any]) -> dict[str, bool]:
        server = cap.get("server") or {}
        baseline = context.get("server") or {}
        return {
            "dev": server.get("socket_dev") == baseline.get("socket_dev"),
            "ino": server.get("socket_ino") == baseline.get("socket_ino"),
            "path": server.get("socket_path") == baseline.get("socket_path"),
            "session_dir": server.get("session_dir") == baseline.get("session_dir"),
            "version": server.get("version") == baseline.get("version"),
            "protocol": server.get("protocol") == baseline.get("protocol"),
            "running": server.get("running") is True,
        }

    @staticmethod
    def _same_context(cap: dict[str, Any], context: dict[str, Any]) -> dict[str, bool]:
        outer, nvim, shell = cap.get("outer") or {}, cap.get("nvim") or {}, cap.get("embedded_shell") or {}
        return {
            "outer_same_live": bool(outer.get("live"))
            and outer.get("pid") == context["outer"].get("pid")
            and outer.get("start") == context["outer"].get("start"),
            "nvim_same_live": bool(nvim.get("live"))
            and nvim.get("pid") == context["nvim"].get("pid")
            and nvim.get("start") == context["nvim"].get("start"),
            "shell_same_live": bool(shell.get("live"))
            and shell.get("pid") == context["embedded_shell"].get("pid")
            and shell.get("start") == context["embedded_shell"].get("start"),
        }

    @staticmethod
    def _same_agent(cap: dict[str, Any], state: dict[str, Any], raw: dict[str, Any]) -> dict[str, bool]:
        ready = state["ready"]
        supervisor, child = ready["supervisor"], ready["child"]
        fixture = cap.get("fixture") or {}
        return {
            "supervisor_live_original": bool((cap.get("supervisor") or {}).get("live"))
            and (cap.get("supervisor") or {}).get("pid") == supervisor["pid"]
            and str((cap.get("supervisor") or {}).get("start")) == str(supervisor["start"]),
            "child_live_original": bool((cap.get("child") or {}).get("live"))
            and (cap.get("child") or {}).get("pid") == child["pid"]
            and str((cap.get("child") or {}).get("start")) == str(child["start"]),
            "fixture_live_original": bool(fixture.get("live"))
            and fixture.get("pid") == raw["pid"]
            and str(fixture.get("start")) == str(raw["start"]),
        }

    @staticmethod
    def _same_topology(cap: dict[str, Any], baseline: dict[str, Any]) -> bool:
        def tabs(c):
            return sorted(
                (str(t.get("tab_id")), str(t.get("workspace_id")), str(t.get("label")))
                for t in c.get("tabs", [])
            )
        def panes(c):
            return sorted(
                (str(p.get("pane_id")), str(p.get("tab_id")), str(p.get("workspace_id")), str(p.get("terminal_id")))
                for p in c.get("panes", [])
            )
        return tabs(cap) == tabs(baseline) and panes(cap) == panes(baseline)

    @staticmethod
    def _controller_live(cap: dict[str, Any]) -> bool:
        controller = cap.get("controller")
        if not isinstance(controller, dict):
            return False
        proc = controller.get("process") or {}
        return bool(proc.get("pid") and proc.get("start") and _live_process(proc["pid"], proc["start"]))

    def _evaluate_post_failure(
        self,
        runtime: ClientLinkFailRuntime,
        origin: Any,
        state: dict[str, Any],
        raw: dict[str, Any],
        context: dict[str, Any],
        baseline: dict[str, Any],
        baseline_focus: dict[str, Any],
        baseline_tty: str,
        failed: dict[str, Any],
        release: dict[str, Any],
        shell_command: dict[str, Any],
        shell_restored: dict[str, Any],
        post1: dict[str, Any],
        post2: dict[str, Any],
        post1_focus: dict[str, Any],
        post2_focus: dict[str, Any],
        old_line: str,
        after_failure_snapshot: dict[str, Any],
        post2_snapshot: dict[str, Any],
        pre_fault_methods: list[str],
        post2_methods: list[str],
        stage3_forward: dict[str, Any],
        stage3_inode: dict[str, Any],
    ) -> dict[str, Any]:
        run, ready = state["run"], state["ready"]
        P, B, W, O, C = run["pane_id"], run["tab_id"], origin.workspace_id, origin.tab_id, origin.pane_id
        marker = shell_command["marker"]
        stdin_lower = str(failed.get("stderr_text") or "").lower()
        clear_transport = any(
            token in stdin_lower
            for token in ("attachment", "stream", "broken pipe", "connection", "socket", "eof")
        )
        forbidden_diag = [
            token for token in (
                "to resume this session:",
                "cleanup warning",
                "original agent exited",
                "original agent terminated",
                "displaced by a new attachment",
            )
            if token in stdin_lower
        ]
        input_records = runtime.read_input_records()
        old_input_exact = (
            len(input_records) == 1
            and input_records[0].get("line") == old_line
            and input_records[0].get("pid") == raw["pid"]
            and str(input_records[0].get("start")) == str(raw["start"])
            and input_records[0].get("nonce") == raw["nonce"]
        )
        base_style = baseline_focus.get("origin_style")

        def post_checks(cap: dict[str, Any], focus: dict[str, Any]) -> dict[str, Any]:
            server = self._same_server(cap, context)
            ctx = self._same_context(cap, context)
            agent = self._same_agent(cap, state, raw)
            public_focus = (
                cap["snapshot"].get("focused_workspace_id") == W
                and cap["snapshot"].get("focused_tab_id") == O
                and cap["snapshot"].get("focused_pane_id") == C
            )
            style = base_style is not None and focus.get("origin_style") == base_style
            return {
                **server,
                **ctx,
                **agent,
                "public_focus_origin": public_focus,
                "outer_style_retained": style,
                "same_topology": self._same_topology(cap, baseline),
                "same_public_agents": cap.get("agents") == baseline.get("agents"),
                "same_counter": cap.get("counter") == baseline.get("counter"),
                "origin_backing_same_ids": cap["origin_pane"].get("pane_id") == C
                and cap["origin_pane"].get("terminal_id") == origin.terminal_id
                and cap["backing_pane"].get("pane_id") == P
                and cap["backing_pane"].get("terminal_id") == state["config"].get("terminal_id")
                and cap["backing_pane"].get("tab_id") == B,
                "same_run_id": (cap.get("run") or {}).get("id") == run["id"],
                "same_run_name": (cap.get("run") or {}).get("name") == run["name"],
                "same_config_terminal": (cap.get("config") or {}).get("terminal_id") == state["config"].get("terminal_id"),
                "controller_not_live": not self._controller_live(cap),
                "one_run_dir": len(cap.get("run_dirs") or []) == 1,
                "one_startup_record": len(cap.get("startup_records") or []) == 1,
                "one_input_record": len(cap.get("input_records") or []) == 1 and old_input_exact,
                "no_result": cap.get("result_present") is False,
                "no_failure": cap.get("failure_present") is False,
                "no_stop": cap.get("stop_present") is False,
                "no_withdrawn": cap.get("withdrawn_present") is False,
                "no_unexpected_hp_processes": not cap.get("unexpected_hp_processes"),
            }

        p1 = post_checks(post1, post1_focus)
        p2 = post_checks(post2, post2_focus)
        no_retry_connections = (
            after_failure_snapshot["client"]["connections"]
            == post2_snapshot["client"]["connections"]
            and after_failure_snapshot["client"]["connections"] >= 1
        )
        no_auto_live_connections = all(
            entry.get("closed") is True
            for entry in post2_snapshot["client"]["entries"]
        )
        destructive_methods = ("pane.close", "pane.release_agent", "layout.apply")
        no_destructive_api = all(
            post2_methods.count(method) == pre_fault_methods.count(method)
            for method in destructive_methods
        )
        checks = {
            "failed_nonzero_status": failed.get("status") is not None and failed.get("status") != 0,
            "failed_marker_status_consistent": failed.get("marker_rc_pane") == failed.get("status")
            and failed.get("marker_rc_outer") == failed.get("status"),
            "clear_attachment_transport_diagnostic": clear_transport and bool(stdin_lower.strip()),
            "no_false_exit_cleanup_or_displaced_diagnostic": not forbidden_diag,
            "old_process_tree_gone": release.get("old_tree_absent") is True,
            "no_live_controller_after_failure": release.get("controller_live") is False,
            "controller_actual_record_recorded": "controller_record_present" in release,
            "no_unexpected_processes_at_release": not runtime.unexpected_hp_processes(state, raw),
            "proxy_forwarded_after_fault": stage3_forward.get("workspace_list_ok") is True,
            "proxy_inode_and_dir_unchanged": stage3_inode.get("unchanged_inode") is True
            and stage3_inode.get("dir_unchanged") is True,
            "shell_marker_output_only": marker not in shell_command["command"] and shell_command.get("matched") is True,
            "shell_marker_visible_origin_outer": shell_restored.get("marker_in_origin") is True
            and shell_restored.get("marker_in_outer") is True,
            "post_tty_equal_baseline": shell_restored.get("post_tty_mode") == baseline_tty,
            "no_shell_input_forwarded": old_input_exact,
            "post1_all": all(p1.values()),
            "post2_all": all(p2.values()),
            "post1_focus_style": p1.get("public_focus_origin") is True and p1.get("outer_style_retained") is True,
            "post2_focus_style": p2.get("public_focus_origin") is True and p2.get("outer_style_retained") is True,
            "no_automatic_retry_connection": no_retry_connections,
            "no_live_automatic_connection": no_auto_live_connections,
            "no_automatic_layout_close_release": no_destructive_api,
            "post_observations_separated": float(post2.get("time", 0)) - float(post1.get("time", 0)) >= 0.8,
        }
        stages = {
            "Stage 4": {
                "failure_visible_nonzero": checks["failed_nonzero_status"]
                and checks["failed_marker_status_consistent"]
                and checks["clear_attachment_transport_diagnostic"]
                and checks["no_false_exit_cleanup_or_displaced_diagnostic"],
                "restored_terminal_shell": checks["shell_marker_output_only"]
                and checks["shell_marker_visible_origin_outer"]
                and checks["post_tty_equal_baseline"]
                and checks["no_shell_input_forwarded"],
                "local_client_end_and_no_live_controller": checks["old_process_tree_gone"]
                and checks["no_live_controller_after_failure"]
                and checks["controller_actual_record_recorded"]
                and checks["no_unexpected_processes_at_release"],
                "proxy_still_available_after_fault": checks["proxy_forwarded_after_fault"]
                and checks["proxy_inode_and_dir_unchanged"],
                "preserved_post1": all(p1.values()),
                "preserved_post2": all(p2.values()),
                "no_auto_retry": checks["no_automatic_retry_connection"]
                and checks["no_live_automatic_connection"]
                and checks["no_automatic_layout_close_release"],
            }
        }
        result = {
            "checks": checks,
            "stages": stages,
            "stage_matched": {name: all(values.values()) for name, values in stages.items()},
            "matched": all(checks.values()),
            "post1": p1,
            "post2": p2,
            "post2_client_snapshot": post2_snapshot["client"],
            "failed_status": failed.get("status"),
            "failed_stderr": failed.get("stderr_text"),
        }
        runtime.save("stage4-outcome-observations.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise AssertionError("CLIENT-LINK-FAIL stage 4 outcome contradicted: " + json.dumps(result, default=str))
        return result

    def _evaluate_stage5(
        self,
        runtime: ClientLinkFailRuntime,
        state: dict[str, Any],
        raw: dict[str, Any],
        baseline: dict[str, Any],
        trigger: dict[str, Any],
        update_record: dict[str, Any],
        update_backing: dict[str, Any],
        update_marker: str,
        before_attach_snapshot: dict[str, Any],
        post2_snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        inputs = runtime.read_input_records()
        update_time = float(update_record.get("time") or 0)
        checks = {
            "update_marker_distinct_and_new": update_marker != runtime.ready_marker(raw)
            and update_marker not in (baseline.get("backing_text") or ""),
            "update_record_same_process": update_record.get("pid") == raw["pid"]
            and str(update_record.get("start")) == str(raw["start"])
            and update_record.get("nonce") == raw["nonce"],
            "update_after_trigger": update_time >= float(trigger.get("time") or 0),
            "update_input_count_one": update_record.get("input_count") == 1,
            "update_rendered_on_backing": update_marker in runtime.normalized(update_backing.get("backing_text") or ""),
            "same_fixture_still_live": _live_process(raw["pid"], str(raw["start"])),
            "only_old_input_record": len(inputs) == 1 and inputs[0].get("line") == f"old-client-input-{runtime.run_id}",
            "no_new_companion_connection_during_update": before_attach_snapshot["client"]["connections"]
            == post2_snapshot["client"]["connections"],
            "no_live_controller_during_update": not self._controller_live(
                {"controller": runtime._read_json(state["path"] / "controller.json")}
            ),
            "no_new_hp_processes_during_update": not runtime.unexpected_hp_processes(state, raw),
        }
        result = {"checks": checks, "matched": all(checks.values())}
        runtime.save("stage5-outcome-observations.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise AssertionError("CLIENT-LINK-FAIL stage 5 outcome contradicted: " + json.dumps(result, default=str))
        return result

    def _evaluate_stage6(
        self,
        runtime: ClientLinkFailRuntime,
        origin: Any,
        state: dict[str, Any],
        raw: dict[str, Any],
        context: dict[str, Any],
        baseline: dict[str, Any],
        baseline_focus: dict[str, Any],
        update_marker: str,
        old_controller: dict[str, Any],
        attach_controller: dict[str, Any],
        new_tree: dict[str, Any],
        attach1: dict[str, Any],
        attach2: dict[str, Any],
        attach1_focus: dict[str, Any],
        attach2_focus: dict[str, Any],
        before_attach_snapshot: dict[str, Any],
        after_attach_snapshot: dict[str, Any],
        post1_snapshot: dict[str, Any],
        post2_snapshot: dict[str, Any],
        new_echo_marker: str,
        new_input: dict[str, Any],
        new_line: str,
    ) -> dict[str, Any]:
        run, ready = state["run"], state["ready"]
        P, B, W, O, C = run["pane_id"], run["tab_id"], origin.workspace_id, origin.tab_id, origin.pane_id
        new_controller = attach_controller["controller"]
        old_proc = old_controller["process"]
        new_proc = new_controller["process"]
        inputs = runtime.read_input_records()
        base_style = baseline_focus.get("origin_style")

        def post_checks(cap: dict[str, Any], focus: dict[str, Any]) -> dict[str, Any]:
            server = self._same_server(cap, context)
            ctx = self._same_context(cap, context)
            agent = self._same_agent(cap, state, raw)
            controller = cap.get("controller") or {}
            proc = controller.get("process") or {}
            public_focus = (
                cap["snapshot"].get("focused_workspace_id") == W
                and cap["snapshot"].get("focused_tab_id") == O
                and cap["snapshot"].get("focused_pane_id") == C
            )
            style = base_style is not None and focus.get("origin_style") == base_style
            return {
                **server,
                **ctx,
                **agent,
                "public_focus_origin": public_focus,
                "outer_style_retained": style,
                "same_topology": self._same_topology(cap, baseline),
                "same_public_agents": cap.get("agents") == baseline.get("agents"),
                "same_counter": cap.get("counter") == baseline.get("counter"),
                "origin_backing_same_ids": cap["origin_pane"].get("pane_id") == C
                and cap["origin_pane"].get("terminal_id") == origin.terminal_id
                and cap["backing_pane"].get("pane_id") == P
                and cap["backing_pane"].get("terminal_id") == state["config"].get("terminal_id")
                and cap["backing_pane"].get("tab_id") == B,
                "same_run_id": (cap.get("run") or {}).get("id") == run["id"],
                "same_run_name": (cap.get("run") or {}).get("name") == run["name"],
                "same_config_terminal": (cap.get("config") or {}).get("terminal_id") == state["config"].get("terminal_id"),
                "new_controller_live_at_origin": bool(proc.get("pid") and proc.get("start"))
                and _live_process(proc.get("pid"), proc.get("start"))
                and controller.get("pane_id") == C
                and controller.get("terminal_id") == origin.terminal_id,
                "new_controller_distinct_token": controller.get("token") == new_controller.get("token")
                and controller.get("token") != old_controller.get("token"),
                "new_controller_distinct_identity": proc.get("pid") != old_proc.get("pid")
                or str(proc.get("start")) != str(old_proc.get("start")),
                "one_run_dir": len(cap.get("run_dirs") or []) == 1,
                "one_startup_record": len(cap.get("startup_records") or []) == 1,
                "two_input_records": len(cap.get("input_records") or []) == 2 and len(inputs) == 2,
                "no_result": cap.get("result_present") is False,
                "no_failure": cap.get("failure_present") is False,
                "no_stop": cap.get("stop_present") is False,
                "no_withdrawn": cap.get("withdrawn_present") is False,
                "no_unexpected_hp_processes": not cap.get("unexpected_hp_processes"),
                "no_resume_hint_visible": "to resume this session:" not in (
                    (cap.get("origin_text") or "") + (cap.get("outer_text") or "") + (cap.get("backing_text") or "")
                ).lower(),
            }

        a1 = post_checks(attach1, attach1_focus)
        a2 = post_checks(attach2, attach2_focus)
        before_count = before_attach_snapshot["client"]["connections"]
        after_count = after_attach_snapshot["client"]["connections"]
        post1_count = post1_snapshot["client"]["connections"]
        post2_count = post2_snapshot["client"]["connections"]
        checks = {
            "manual_attach_new_connection": after_count > before_count,
            "controller_new_live_origin": all(
                value is True
                for value in (
                    a1.get("new_controller_live_at_origin"),
                    a1.get("new_controller_distinct_token"),
                    a1.get("new_controller_distinct_identity"),
                )
            ) and all(
                value is True
                for value in (
                    a2.get("new_controller_live_at_origin"),
                    a2.get("new_controller_distinct_token"),
                    a2.get("new_controller_distinct_identity"),
                )
            ),
            "new_client_tree_matched": new_tree.get("matched") is True,
            "same_original_run_and_processes": all(
                value is True
                for value in (
                    a1.get("same_run_id"), a1.get("same_run_name"),
                    a1.get("supervisor_live_original"), a1.get("child_live_original"), a1.get("fixture_live_original"),
                    a2.get("same_run_id"), a2.get("same_run_name"),
                    a2.get("supervisor_live_original"), a2.get("child_live_original"), a2.get("fixture_live_original"),
                )
            ),
            "current_update_displayed_after_attach": update_marker in (attach1.get("origin_text") or "")
            and update_marker in (attach1.get("outer_text") or "")
            and update_marker in (attach1.get("backing_text") or ""),
            "new_echo_visible": bool(new_echo_marker) and new_echo_marker in (attach1.get("backing_text") or "")
            and new_echo_marker in (attach1.get("origin_text") or "")
            and new_echo_marker in (attach1.get("outer_text") or ""),
            "exact_new_input_record": new_input.get("pid") == raw["pid"]
            and str(new_input.get("start")) == str(raw["start"])
            and new_input.get("nonce") == raw["nonce"]
            and new_input.get("index") == 2
            and new_input.get("line") == new_line
            and len(inputs) == 2,
            "no_extra_automatic_connections_after_attach": post1_count == after_count and post2_count == after_count,
            "post1_all": all(a1.values()),
            "post2_all": all(a2.values()),
            "post1_focus_style": a1.get("public_focus_origin") is True and a1.get("outer_style_retained") is True,
            "post2_focus_style": a2.get("public_focus_origin") is True and a2.get("outer_style_retained") is True,
            "post_attach_observations_separated": float(attach2.get("time", 0)) - float(attach1.get("time", 0)) >= 0.8,
        }
        stages = {
            "Stage 6": {
                "manual_attach_same_original": checks["manual_attach_new_connection"]
                and checks["controller_new_live_origin"]
                and checks["new_client_tree_matched"]
                and checks["same_original_run_and_processes"],
                "current_display_update": checks["current_update_displayed_after_attach"],
                "current_input_same_process": checks["exact_new_input_record"] and checks["new_echo_visible"],
                "preserved_no_replacement_or_hint": checks["post1_all"]
                and checks["post2_all"]
                and checks["post1_focus_style"]
                and checks["post2_focus_style"]
                and checks["post_attach_observations_separated"]
                and checks["no_extra_automatic_connections_after_attach"],
            }
        }
        result = {
            "checks": checks,
            "stages": stages,
            "stage_matched": {name: all(values.values()) for name, values in stages.items()},
            "matched": all(checks.values()),
            "attach1": a1,
            "attach2": a2,
            "controller": new_controller,
            "client_connection_counts": {"before": before_count, "after": after_count, "post1": post1_count, "post2": post2_count},
        }
        runtime.save("stage6-outcome-observations.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise AssertionError("CLIENT-LINK-FAIL stage 6 outcome contradicted: " + json.dumps(result, default=str))
        return result

    def test_established_link_failure_preserves_agent_and_manual_reconnect(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = ClientLinkFailRuntime(repo, capture)
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"LinkFailWork{runtime.run_id}", f"LinkFailOrigin-{runtime.run_id}"
            )
            callback = runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            baseline_tty = runtime.capture_tty_mode(
                origin, runtime.baseline_tty_file, "stage1-tty-baseline"
            )
            context = runtime.capture_original_context(origin)
            prelaunch = runtime.capture_prelaunch_public(origin, "stage1-prelaunch")
            proxy_info = runtime.start_proxy()
            runtime.assert_no_hp_state()
            stage1_checks = {
                "real_clean_nvim_terminal_mode": "t" in str(callback.get("mode", "")),
                "prelaunch_public_focus": prelaunch["snapshot"].get("focused_workspace_id") == origin.workspace_id
                and prelaunch["snapshot"].get("focused_tab_id") == origin.tab_id
                and prelaunch["snapshot"].get("focused_pane_id") == origin.pane_id,
                "prelaunch_origin_style_present": prelaunch.get("origin_style") is not None,
                "baseline_tty_mode_present": bool(baseline_tty),
                "server_running_baseline": context["server"].get("running") is True,
                "outer_live_baseline": bool(context["outer"].get("live")),
                "nvim_live_baseline": bool(context["nvim"].get("live")),
                "embedded_shell_live_baseline": bool(context["embedded_shell"].get("live")),
                "proxy_baseline_workspace_list_ok": proxy_info.get("baseline_workspace_list_ok") is True,
                "proxy_path_present": str(proxy_info.get("proxy_path")) == str(runtime.proxy_path),
                "update_trigger_absent_before": not runtime.update_trigger.exists(),
                "decoy_absent_before": not runtime.decoy_invoked.exists(),
                "sentinel_absent_before": not runtime.sentinel.exists(),
            }
            runtime.save("stage1-preconditions.json", json.dumps({"checks": stage1_checks, "matched": all(stage1_checks.values())}, indent=2) + "\n")
            if not all(stage1_checks.values()):
                raise AssertionError("CLIENT-LINK-FAIL stage 1 precondition not established: " + json.dumps(stage1_checks))

            runtime.submit_wrapped_launch(origin)
            state = runtime.wait_for_hp_state()
            raw = runtime.wait_startup_record()
            startup = runtime.observe_fixture_startup(origin, raw, state)
            runtime.old_state = state
            runtime.old_raw = raw
            runtime.old_controller = state["controller"]
            old_controller = state["controller"]
            P = state["run"]["pane_id"]
            ready_marker = runtime.ready_marker(raw)
            ready = runtime.wait_marker_everywhere(P, origin.pane_id, ready_marker, "stage2-ready")
            old_line = f"old-client-input-{runtime.run_id}"
            runtime.submit_line(origin, old_line, "stage2-old-input")
            old_echo_marker = runtime.echo_marker(raw, old_line)
            old_echo = runtime.wait_marker_everywhere(P, origin.pane_id, old_echo_marker, "stage2-old-echo")
            old_input = runtime.wait_input_record_exact(raw, 1, old_line, "stage2-old-input")
            local_tree = runtime.validate_local_tree(state, raw)
            progressed = runtime.wait_progressed_connection()
            baseline = runtime.capture_state(
                "stage2-baseline", origin, state, raw, baseline_tty=baseline_tty
            )
            baseline_focus = runtime.focus_style(baseline, "stage2-baseline")
            pre_proxy_snapshot = runtime.proxy_snapshot("stage2-before-fault")
            pre_inode = runtime.proxy_inode_check("stage2")
            stage2_checks = {
                "real_clean_nvim_terminal_mode": "t" in str(callback.get("mode", "")),
                "origin_tab_matches_run": state["run"].get("origin_tab_id") == origin.tab_id,
                "fixture_startup_matched": startup.get("matched") is True,
                "ready_displayed": ready.get("settled") is True,
                "old_echo_displayed": old_echo.get("settled") is True,
                "old_input_exact_line": old_input.get("line") == old_line,
                "one_run_dir": len(baseline.get("run_dirs") or []) == 1,
                "one_startup_record": len(baseline.get("startup_records") or []) == 1,
                "one_input_record": len(baseline.get("input_records") or []) == 1,
                "controller_live_at_origin": _live_process(
                    old_controller["process"]["pid"], old_controller["process"]["start"]
                )
                and old_controller.get("pane_id") == origin.pane_id
                and old_controller.get("terminal_id") == origin.terminal_id,
                "local_client_control_tree_matched": local_tree.get("matched") is True,
                "baseline_focus_origin": baseline_focus.get("focused_workspace_id") == origin.workspace_id
                and baseline_focus.get("focused_tab_id") == origin.tab_id
                and baseline_focus.get("focused_pane_id") == origin.pane_id,
                "baseline_origin_style_present": baseline_focus.get("origin_style") is not None,
                "baseline_controller_present": isinstance(baseline.get("controller"), dict),
                "no_result_before": baseline.get("result_present") is False,
                "no_failure_before": baseline.get("failure_present") is False,
                "no_stop_before": baseline.get("stop_present") is False,
                "no_withdrawn_before": baseline.get("withdrawn_present") is False,
                "active_companion_connection_progressed": progressed.get("c2s_bytes", 0) > 0
                and progressed.get("s2c_bytes", 0) > 0
                and progressed.get("closed") is False,
                "proxy_inode_unchanged_before_fault": pre_inode.get("unchanged_inode") is True
                and pre_inode.get("dir_unchanged") is True,
            }
            runtime.save("stage2-preconditions.json", json.dumps({
                "checks": stage2_checks,
                "matched": all(stage2_checks.values()),
                "progressed_connection": progressed,
                "baseline_stage": baseline,
                "baseline_focus": baseline_focus,
            }, indent=2, default=str) + "\n")
            if not all(stage2_checks.values()):
                raise AssertionError("CLIENT-LINK-FAIL stage 2 precondition not established: " + json.dumps(stage2_checks, default=str))

            connection_number = int(progressed["connection"])
            pre_fault_client_connections = pre_proxy_snapshot["client"]["connections"]
            fault = runtime.induce_link_close(connection_number)
            stage3_forward = runtime.verify_proxy_forward("stage3-proxy-forward-after-fault")
            stage3_inode = runtime.proxy_inode_check("stage3-after-fault")
            stage3_server = runtime.server_identity("stage3-server-after-fault")
            stage3_checks = {
                "fault_closed_exact_progressed_connection": fault.get("closed_by_owned_proxy_after_progress") is True
                and fault.get("connection") == connection_number,
                "fault_real_bytes_both_directions": fault.get("c2s_bytes", 0) > 0 and fault.get("s2c_bytes", 0) > 0,
                "fault_no_synthetic_bytes": fault.get("synthetic_bytes_written") == 0,
                "proxy_forwarded_after_fault": stage3_forward.get("workspace_list_ok") is True,
                "proxy_inode_and_dir_unchanged": stage3_inode.get("unchanged_inode") is True
                and stage3_inode.get("dir_unchanged") is True,
                "server_original_running": stage3_server.get("running") is True
                and stage3_server.get("socket_dev") == context["server"].get("socket_dev")
                and stage3_server.get("socket_ino") == context["server"].get("socket_ino"),
                "fixture_and_agent_still_live": _live_process(raw["pid"], str(raw["start"]))
                and _live_process(state["ready"]["supervisor"]["pid"], str(state["ready"]["supervisor"]["start"]))
                and _live_process(state["ready"]["child"]["pid"], str(state["ready"]["child"]["start"])),
                "nvim_and_shell_still_live": _live_process(context["nvim"]["pid"], context["nvim"]["start"])
                and _live_process(context["embedded_shell"]["pid"], context["embedded_shell"]["start"]),
                "no_result_failure_stop_withdraw_after_fault": not any(
                    (state["path"] / name).exists()
                    for name in ("result.json", "failure.json", "stop.json", "withdrawn.json")
                ),
            }
            runtime.save("stage3-preconditions.json", json.dumps({
                "checks": stage3_checks,
                "matched": all(stage3_checks.values()),
                "connection": connection_number,
                "pre_fault_client_connections": pre_fault_client_connections,
            }, indent=2, default=str) + "\n")
            if not all(stage3_checks.values()):
                raise AssertionError("CLIENT-LINK-FAIL stage 3 precondition not established: " + json.dumps(stage3_checks, default=str))

            failed = runtime.wait_failed_return(origin)
            release = runtime.wait_local_tree_gone()
            after_failure_snapshot = runtime.proxy_snapshot("stage4-after-failure")
            pre_fault_methods = list((pre_proxy_snapshot.get("api") or {}).get("method_names") or [])
            shell_marker = f"LINKFAIL_SHELL_OK_{runtime.run_id.upper()}"
            shell_command = runtime.submit_shell_restoration_command(origin, shell_marker)
            shell_restored = runtime.wait_shell_restored(origin, shell_marker, state, raw)

            post1 = runtime.capture_state(
                "stage4-post1", origin, state, raw, baseline_tty=baseline_tty
            )
            post1_focus = runtime.focus_style(post1, "stage4-post1")
            time.sleep(1.2)
            post2 = runtime.capture_state(
                "stage4-post2", origin, state, raw, baseline_tty=baseline_tty
            )
            post2_focus = runtime.focus_style(post2, "stage4-post2")
            post2_snapshot = runtime.proxy_snapshot("stage4-post2")
            post2_methods = list((
                runtime.proxy.snapshot().get("method_names") if runtime.proxy else []
            ))
            stage4_result = self._evaluate_post_failure(
                runtime, origin, state, raw, context, baseline, baseline_focus, baseline_tty,
                failed, release, shell_command, shell_restored, post1, post2,
                post1_focus, post2_focus, old_line, after_failure_snapshot,
                post2_snapshot, pre_fault_methods, post2_methods,
                stage3_forward, stage3_inode,
            )

            trigger = runtime.trigger_agent_update()
            update_record = runtime.wait_fixture_update_exact(raw)
            update_marker = runtime.expected_update_marker(raw)
            update_backing = runtime.wait_backing_marker(P, update_marker, "stage5-update")
            before_attach_snapshot = runtime.proxy_snapshot("stage6-before-manual-attach")
            stage5_result = self._evaluate_stage5(
                runtime, state, raw, baseline, trigger, update_record,
                update_backing, update_marker, before_attach_snapshot, post2_snapshot,
            )

            manual_command = runtime.submit_manual_attach(origin)
            attach_controller = runtime.wait_attach_controller(state, old_controller)
            new_controller = attach_controller["controller"]
            new_tree = runtime.capture_controller_tree(new_controller, "stage6-new-client")
            new_update_settled = runtime.wait_marker_everywhere(
                P, origin.pane_id, update_marker, "stage6-current-update"
            )
            new_line = f"new-client-input-{runtime.run_id}"
            runtime.submit_line(origin, new_line, "stage6-new-input")
            new_echo_marker = runtime.echo_marker(raw, new_line)
            new_echo = runtime.wait_marker_everywhere(
                P, origin.pane_id, new_echo_marker, "stage6-new-echo"
            )
            new_input = runtime.wait_input_record_exact(raw, 2, new_line, "stage6-new-input")
            after_attach_snapshot = runtime.proxy_snapshot("stage6-after-manual-attach")
            runtime.allow_current_controller = True
            attach1 = runtime.capture_state(
                "stage6-post1", origin, state, raw, baseline_tty=baseline_tty
            )
            attach1_focus = runtime.focus_style(attach1, "stage6-post1")
            time.sleep(1.2)
            attach2 = runtime.capture_state(
                "stage6-post2", origin, state, raw, baseline_tty=baseline_tty
            )
            attach2_focus = runtime.focus_style(attach2, "stage6-post2")
            post1_snapshot = runtime.proxy_snapshot("stage6-post1")
            post2_snapshot_after_attach = runtime.proxy_snapshot("stage6-post2")
            stage6_result = self._evaluate_stage6(
                runtime, origin, state, raw, context, baseline, baseline_focus, update_marker,
                old_controller, attach_controller, new_tree, attach1, attach2,
                attach1_focus, attach2_focus, before_attach_snapshot, after_attach_snapshot,
                post1_snapshot, post2_snapshot_after_attach, new_echo_marker, new_input, new_line,
            )

            summary = {
                "stage1_matched": all(stage1_checks.values()),
                "stage2_matched": all(stage2_checks.values()),
                "stage3_matched": all(stage3_checks.values()),
                "stage4_matched": stage4_result.get("matched"),
                "stage5_matched": stage5_result.get("matched"),
                "stage6_matched": stage6_result.get("matched"),
                "all_stages_matched": (
                    all(stage1_checks.values())
                    and all(stage2_checks.values())
                    and all(stage3_checks.values())
                    and stage4_result.get("matched")
                    and stage5_result.get("matched")
                    and stage6_result.get("matched")
                ),
                "neovim_callback": callback,
                "capture_dir": str(capture),
                "run_id": runtime.run_id,
                "old_line": old_line,
                "new_line": new_line,
                "shell_marker": shell_marker,
                "update_marker": update_marker,
                "manual_attach_command": manual_command,
                "new_update_settled": new_update_settled,
                "new_echo_settled": new_echo,
            }
            runtime.save("client-link-fail-summary.json", json.dumps(summary, indent=2, default=str) + "\n")
            if not summary["all_stages_matched"]:
                raise AssertionError("CLIENT-LINK-FAIL stages not all matched: " + json.dumps(summary, default=str))
        except BaseException as error:
            primary = error
        finally:
            cleanup = runtime.cleanup()
        if primary is not None:
            raise primary
        if not cleanup or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
