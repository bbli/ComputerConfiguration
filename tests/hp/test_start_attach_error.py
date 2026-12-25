"""START-ATTACH-ERROR: failed first attachment rolls back only dedicated new run."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.label_support import expected_backing_label
from tests.hp.place_a_support import _live_process
from tests.hp.start_attach_error_support import StartAttachErrorRuntime


class TestStartAttachError(unittest.TestCase):
    def test_failed_first_attachment_rolls_back_dedicated_new_run(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = None
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime = StartAttachErrorRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(f"StartAttachErrorWork{runtime.run_id}", "Review")
            runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            runtime.start_proxy()
            baseline = runtime.prepare_b_baseline(origin)
            base_public = baseline["public"]
            b_state = runtime.b_state
            b_run = b_state["run"]
            b_tab = b_run["tab_id"]
            b_pane_id = b_run["pane_id"]
            u = baseline["u"]
            base_tabs = {t["tab_id"]: t for t in base_public["tabs"]}
            base_panes = {p["pane_id"]: p for p in base_public["panes"]}
            base_agents = sorted((a.get("agent_id"), a.get("pane_id"), a.get("name")) for a in base_public["agents"])
            stage1_checks = {
                "neovim_input_active": bool((runtime.callback or {}).get("mode", "").find("t") >= 0),
                "origin_focused": base_public["snapshot"].get("focused_pane_id") == origin.pane_id,
                "proxy_transparent_unarmed": runtime.client_proxy is not None and runtime.client_proxy.armed is False,
                "B_child_live": _live_process(b_state["ready"]["child"]["pid"], b_state["ready"]["child"]["start"]),
                "B_supervisor_live": _live_process(b_state["ready"]["supervisor"]["pid"], b_state["ready"]["supervisor"]["start"]),
                "B_controller_absent": runtime._read_json(b_state["path"] / "controller.json") is None,
                "U_shell_live": _live_process(u["shell_pid"], u["shell_start"]),
                "U_in_same_backing_tab": u["tab_id"] == b_tab,
                "U_pane_in_tab": base_panes.get(u["pane_id"], {}).get("tab_id") == b_tab,
                "B_pane_in_tab": base_panes.get(b_pane_id, {}).get("tab_id") == b_tab,
                "U_marker_live_pane": u["marker"] in runtime.normalized(u["pane_text"]),
                "backing_label_suffix": base_tabs.get(b_tab, {}).get("label") == expected_backing_label(origin.label),
                "one_fixture_record": len(runtime._record_files()) == 1,
                "no_a_before_launch": len(runtime._runs()) == 1,
            }
            runtime.save("stage1-checks.json", json.dumps(stage1_checks, indent=2) + "\n")
            if not all(stage1_checks.values()):
                raise AssertionError(f"Stage 1 interactive origin/sibling/U baseline not established: {stage1_checks}")
            assert runtime.proxy is not None

            sub = runtime.start_focus_subscription()
            start_seq = sub.snapshot_seq()
            runtime.submit_a_launch(origin)
            if not runtime.wait_control_seen(30.0):
                raise AssertionError("transparent proxy did not observe first attachment control request")
            a_state = runtime.wait_a_ready_before_control(b_run["id"])
            a_run = a_state["run"]
            a_ready = a_state["ready"]
            a_pane_id = a_run["pane_id"]
            a_terminal_id = a_run["terminal_id"]
            a_obs = runtime.capture_a_pre_fault(origin)
            proxy_pre = runtime.client_proxy.snapshot()
            a_pane_info = a_obs["pane"]
            a_process = a_obs["process"]
            a_tab_info = a_obs["tab"]
            stage2_checks = {
                "A_distinct_run": a_run["id"] != b_run["id"],
                "A_name_next": a_run["name"] == "hp-2" and b_run["name"] == "hp-1",
                "A_child_live": _live_process(a_ready["child"]["pid"], a_ready["child"]["start"]),
                "A_supervisor_live": _live_process(a_ready["supervisor"]["pid"], a_ready["supervisor"]["start"]),
                "A_no_controller_before_attach": a_state["controller"] is None and a_obs["controller_present"] is False,
                "A_pane_in_shared_backing": a_pane_info.get("tab_id") == b_tab and a_pane_info.get("workspace_id") == origin.workspace_id,
                "A_tab_same_backing": a_tab_info.get("tab_id") == b_tab,
                "A_terminal_distinct": a_terminal_id not in (b_run["terminal_id"], u["terminal_id"]),
                "A_pane_distinct": a_pane_id not in (b_pane_id, u["pane_id"]),
                "A_dedicated_supervisor_process": a_process.get("shell_pid") == a_ready["supervisor"]["pid"],
                "A_fixture_count_two": len(a_obs["fixture_records"]) == 2,
                "A_fixture_child_matches": a_obs["fixture_records"][-1].get("pid") == a_ready["child"]["pid"],
                "B_live_during_A": a_obs["b_live"] is True,
                "U_live_during_A": a_obs["u_live"] is True,
                "proxy_fault_not_yet_dropped": proxy_pre["control_fired"] is True and proxy_pre["control_dropped"] is False,
                "proxy_control_request_recognized": bool(proxy_pre["control_requests"])
                and isinstance(proxy_pre["control_requests"][-1].get("connection"), int)
                and "attachment control stream" in str(proxy_pre["control_requests"][-1].get("note", "")),
                "origin_focused_before_fault": a_obs["snapshot"].get("focused_pane_id") == origin.pane_id
                and a_obs["snapshot"].get("focused_tab_id") == origin.tab_id,
            }
            runtime.save("stage2-checks.json", json.dumps(stage2_checks, indent=2, default=str) + "\n")
            if not all(stage2_checks.values()):
                raise AssertionError(f"Stage 2 live dedicated A before attachment not established: {stage2_checks}")

            runtime.release_control()
            if not runtime.wait_control_dropped(30.0):
                raise AssertionError("proxy did not drop the real first attachment response before delivery")
            proxy_drop = runtime.client_proxy.snapshot()
            dropped = proxy_drop.get("dropped_response") or {}
            returned = runtime.wait_failed_return(origin)
            diag = (returned.get("stderr_text") or "").lower()
            combined = runtime.normalized((returned.get("pane_text") or "") + "\n" + (returned.get("outer") or "")).lower()
            shell_marker = f"__HP_STARTATTACH_SHELL_OK_{runtime.run_id}__"
            runtime._submit_to_pane(origin.pane_id, f"printf '%s\\n' {shell_marker}", "failed-shell-ok")
            runtime._wait_pane_marker(origin.pane_id, shell_marker, "failed-shell-ok")
            outer_ok = strip_ansi_text(runtime.tmux_capture("failed-shell-ok-outer", allow_failure=True).stdout)
            stage3_checks = {
                "control_request_forwarded_to_real_server": bool(proxy_drop["control_requests"])
                and proxy_drop["control_requests"][-1].get("forwarded_to_real_server") is True,
                "control_response_dropped": proxy_drop.get("control_dropped") is True,
                "control_response_not_delivered": dropped.get("delivered_to_client") is False,
                "no_synthetic_error": dropped.get("synthetic_error_written") is False,
                "proxy_released_after_one_shot": proxy_drop.get("armed") is False,
                "failed_invocation_returned": returned.get("marker_rc_pane") is not None and returned.get("marker_rc_outer") is not None,
                "failed_invocation_nonzero": returned.get("status") not in (None, 0),
                "attachment_failure_diagnostic": any(token in diag for token in ("attach", "stream", "terminal")),
                "no_false_success": "launched" not in diag and "ready" not in diag,
                "no_startup_cleanup_incomplete": "startup cleanup incomplete" not in diag,
                "diagnostic_rendered": any(token in combined for token in ("attach", "stream", "terminal")),
                "shell_usable_after_failed_return": shell_marker in runtime.normalized(combined) or shell_marker in runtime.normalized(outer_ok),
            }
            runtime.save("stage3-fault-return-checks.json", json.dumps({"checks": stage3_checks, "return": returned, "proxy": proxy_drop}, indent=2, default=str) + "\n")
            if not all(stage3_checks.values()):
                raise AssertionError(f"Stage 3 first-attachment fault/failure not established: {stage3_checks}")

            post1 = runtime.capture_post_rollback("rollback-post1", origin)
            time.sleep(1.2)
            post2 = runtime.capture_post_rollback("rollback-post2", origin)
            # Stage 4/5 checks from both fresh post-rollback observations.
            a_result = post2.get("a_result") or {}
            a_withdrawn = post2.get("a_withdrawn") or {}
            panes_after = {p["pane_id"]: p for p in post2["public"]["panes"]}
            tabs_after = {t["tab_id"]: t for t in post2["public"]["tabs"]}
            agents_after = post2["public"]["agents"]
            a_agent_names = [a.get("name") for a in agents_after if a.get("name") == a_run["name"]]
            b_pane_after = panes_after.get(b_pane_id, {})
            u_pane_after = panes_after.get(u["pane_id"], {})
            post2_bt_panes = [p for p in post2["public"]["panes"] if p.get("tab_id") == b_tab]
            stage4_checks = {
                "A_result_matches_run": a_result.get("run_id") == a_run["id"],
                "A_result_matches_child": a_result.get("child", {}).get("pid") == a_ready["child"]["pid"]
                and str(a_result.get("child", {}).get("start")) == str(a_ready["child"]["start"]),
                "A_result_drained": a_result.get("drained") is True,
                "A_withdrawn_present": bool(a_withdrawn) and a_withdrawn.get("run_id") == a_run["id"],
                "A_stop_present": bool(post2.get("a_stop")),
                "A_child_absent": post2["a_child_live"] is False,
                "A_supervisor_absent": post2["a_supervisor_live"] is False,
                "A_pane_publicly_absent": post2["a_pane_get_status"] != 0 and a_pane_id not in panes_after,
                "A_terminal_publicly_absent": all(p.get("terminal_id") != a_terminal_id for p in post2["public"]["panes"]),
                "A_no_controller": runtime._read_json(runtime.a_state["path"] / "controller.json") is None,
                "A_public_agent_absent": not a_agent_names,
                "A_public_agent_absent_post1": all(
                    a.get("name") != a_run["name"] for a in post1["public"]["agents"]
                ),
                "no_new_replacement_run_post1": len(runtime._runs()) == 2,
                "no_new_replacement_run_post2": len(runtime._runs()) == 2,
                "decoys_sentinels_absent": not runtime.decoy_invoked.exists() and not runtime.sentinel.exists(),
            }
            stage5_checks = {
                "B_child_live_post1": post1["b_child_live"] is True,
                "B_child_live_post2": post2["b_child_live"] is True,
                "B_supervisor_live_post2": post2["b_supervisor_live"] is True,
                "U_shell_live_post2": post2["u_shell_live"] is True,
                "B_tab_identity_preserved": b_tab in tabs_after and tabs_after[b_tab].get("label") == expected_backing_label(origin.label),
                "U_pane_identity_preserved": u_pane_after.get("terminal_id") == u["terminal_id"],
                "B_pane_identity_preserved": b_pane_after.get("terminal_id") == b_run["terminal_id"],
                "U_still_in_same_tab": u_pane_after.get("tab_id") == b_tab,
                "B_U_only_in_backing": sorted(p["pane_id"] for p in post2_bt_panes) == sorted([b_pane_id, u["pane_id"]]),
                "U_marker_preserved": u["marker"] in runtime.normalized(post2["u_pane_detail"]["text"]),
                "B_marker_preserved": baseline["b"]["marker"] in runtime.normalized(post2["b_pane_detail"]["text"]),
                "origin_focus_retained_post2": post2["public"]["snapshot"].get("focused_pane_id") == origin.pane_id
                and post2["public"]["snapshot"].get("focused_tab_id") == origin.tab_id,
                "workspace_identity_preserved": post2["public"]["snapshot"].get("focused_workspace_id") == origin.workspace_id,
                "base_agents_subset_after": all(
                    tuple(item) in sorted((a.get("agent_id"), a.get("pane_id"), a.get("name")) for a in agents_after)
                    for item in base_agents
                ),
                "unrelated_tabs_identity_preserved": origin.tab_id in tabs_after,
            }
            runtime.save("stage4-rollback-checks.json", json.dumps({"checks": stage4_checks}, indent=2, default=str) + "\n")
            runtime.save("stage5-preservation-checks.json", json.dumps({"checks": stage5_checks}, indent=2, default=str) + "\n")
            if not all(stage4_checks.values()):
                raise AssertionError(f"Stage 4 rollback completed-reap/pane removal/withdrawal contradicted: {stage4_checks}")
            if not all(stage5_checks.values()):
                raise AssertionError(f"Stage 5 sibling/U/workspace/focus preservation contradicted: {stage5_checks}")

            attach_probe = runtime.probe_attach_excludes_a(origin)
            probe_checks = {
                "attach_selected_B_not_A": attach_probe["attached_run"] == "B",
                "A_controller_still_absent": attach_probe["a_controller_absent"] is True,
                "no_run_added_by_attach": len(runtime._runs()) == 2,
            }
            runtime.save("stage4-attach-exclusion-checks.json", json.dumps({"checks": probe_checks, "probe": attach_probe}, indent=2, default=str) + "\n")
            if not all(probe_checks.values()):
                raise AssertionError(f"withdrawn A was returned by actual hp attach: {probe_checks}")

            runtime.submit_c_launch(origin)
            c_state = runtime.wait_c_state(b_run["id"], a_run["id"])
            c_record = runtime.wait_record_count(3, "c")
            c_run, c_ready = c_state["run"], c_state["ready"]
            ready_marker = f"CLIPI_READY:{runtime.token}:PID={c_record['pid']}:START={c_record['start']}"
            unique_input = f"input-{runtime.run_id}"
            echo_marker = f"CLIPI_ECHO:{runtime.token}:{unique_input}"
            c_obs = runtime.capture_c(origin, c_record, ready_marker, echo_marker)
            final = runtime.capture_post_rollback("final-preservation", origin)
            fence = runtime.fence_and_close_subscription(origin)
            focus = runtime.evaluate_focus(origin, start_seq, fence)
            c_agents = c_obs["agents"]
            stage6_checks = {
                "C_distinct_run": c_run["id"] not in (b_run["id"], a_run["id"]),
                "C_name_next_nonreused": c_run["name"] == "hp-3" and c_run["name"] not in (b_run["name"], a_run["name"]),
                "C_counter_advanced": c_obs.get("counter") == 3,
                "C_child_live": c_obs["c_child_live"] is True,
                "C_supervisor_live": _live_process(c_ready["supervisor"]["pid"], c_ready["supervisor"]["start"]),
                "C_controller_live": _live_process(c_state["controller"]["process"]["pid"], c_state["controller"]["process"]["start"]),
                "C_pane_new": c_run["pane_id"] not in (b_pane_id, a_pane_id, u["pane_id"]),
                "C_terminal_new": c_run["terminal_id"] not in (b_run["terminal_id"], a_terminal_id, u["terminal_id"]),
                "C_in_surviving_backing": c_run["tab_id"] == b_tab and c_obs["bt_tab"] is not None,
                "C_backing_label": c_obs["bt_tab"].get("label") == expected_backing_label(origin.label),
                "C_pane_in_public_tab": c_obs["c_pane"] is not None and c_obs["c_pane"].get("tab_id") == b_tab,
                "C_three_panes_in_backing": len([p for p in c_obs["public"]["panes"] if p.get("tab_id") == b_tab]) == 3,
                "C_no_A_pane": c_obs["a_pane_present"] is False,
                "A_still_absent_and_withdrawn": c_obs["a_child_live"] is False and c_obs["a_still_withdrawn"] is True,
                "B_still_live": c_obs["b_child_live"] is True,
                "U_still_live": c_obs["u_shell_live"] is True,
                "C_ready_visible_everywhere": c_obs["ready_summary"]["settled"] is True,
                "C_echo_visible_everywhere": c_obs["echo_summary"]["settled"] is True,
                "C_origin_focus": c_obs["origin_focused"] is True,
                "C_agent_name_public": any(
                    a.get("name") == c_run["name"] and a.get("pane_id") == c_run["pane_id"] for a in c_agents
                ),
                "C_no_A_agent_public": all(a.get("name") != a_run["name"] for a in c_agents),
                "B_agent_still_public": any(
                    a.get("name") == b_run["name"] and a.get("pane_id") == b_pane_id for a in c_agents
                ),
                "B_marker_final_preserved": baseline["b"]["marker"] in runtime.normalized(c_obs["b_pane_detail"]["text"]),
                "U_marker_final_preserved": u["marker"] in runtime.normalized(c_obs["u_pane_detail"]["text"]),
                "proxy_transparent_for_C": c_obs["proxy"]["client"]["armed"] is False
                and c_obs["proxy"]["client"]["control_dropped"] is True,
            }
            stage6_checks["focus_valid"] = focus.get("valid") is True
            stage6_checks["no_non_origin_focus"] = focus.get("no_non_origin_focus") is True
            runtime.save("stage6-checks.json", json.dumps({"checks": stage6_checks, "c": c_obs, "focus": focus}, indent=2, default=str) + "\n")
            if not all(stage6_checks.values()):
                raise AssertionError(f"Stage 6 later fresh run/backing/name/discovery contradicted: {stage6_checks}")
        except BaseException as error:
            primary = error
        finally:
            if runtime is not None:
                try:
                    cleanup = runtime.cleanup()
                except Exception as error:
                    cleanup = {"ok": False, "errors": [f"cleanup raised: {error}"]}
        if primary is not None:
            raise primary
        if cleanup is None or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")


def strip_ansi_text(raw: bytes) -> str:
    from tests.hp.place_a_support import strip_ansi
    return strip_ansi(raw)
