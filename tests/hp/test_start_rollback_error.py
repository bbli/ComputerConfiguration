"""START-ROLLBACK-ERROR: failed rollback warns truthfully and preserves work."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.label_support import expected_backing_label
from tests.hp.place_a_support import _live_process
from tests.hp.start_rollback_error_support import StartRollbackErrorRuntime


class TestStartRollbackError(unittest.TestCase):
    def test_failed_rollback_warns_truthfully_and_preserves_work(self):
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
            runtime = StartRollbackErrorRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(f"StartRollbackErrorWork{runtime.run_id}", "Review")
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
            base_agents = sorted(
                (a.get("agent_id"), a.get("pane_id"), a.get("name")) for a in base_public["agents"]
            )
            stage1_checks = {
                "neovim_input_active": bool((runtime.callback or {}).get("mode", "").find("t") >= 0),
                "origin_focused": base_public["snapshot"].get("focused_pane_id") == origin.pane_id,
                "client_proxy_transparent_unarmed": runtime.client_proxy is not None
                and runtime.client_proxy.armed is False,
                "api_proxy_close_fault_unarmed": runtime.proxy is not None and runtime.proxy.armed is False,
                "B_child_live": _live_process(
                    b_state["ready"]["child"]["pid"], b_state["ready"]["child"]["start"]
                ),
                "B_supervisor_live": _live_process(
                    b_state["ready"]["supervisor"]["pid"], b_state["ready"]["supervisor"]["start"]
                ),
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
                raise AssertionError(
                    f"Stage 1 interactive origin/sibling/U baseline not established: {stage1_checks}"
                )
            assert runtime.proxy is not None
            assert runtime.client_proxy is not None

            sub = runtime.start_focus_subscription()
            start_seq = sub.snapshot_seq()
            runtime.submit_a_launch(origin)
            if not runtime.wait_control_seen(30.0):
                raise AssertionError("transparent client proxy did not observe first attachment control")
            a_state = runtime.wait_a_ready_before_control(b_run["id"])
            a_run = a_state["run"]
            a_ready = a_state["ready"]
            a_pane_id = a_run["pane_id"]
            a_terminal_id = a_run["terminal_id"]
            a_obs = runtime.capture_a_pre_fault(origin)
            proxy_pre = runtime.client_proxy.snapshot()
            api_pre = runtime.proxy.snapshot()
            a_pane_info = a_obs["pane"]
            a_process = a_obs["process"]
            a_tab_info = a_obs["tab"]
            stage2_checks = {
                "A_distinct_run": a_run["id"] != b_run["id"],
                "A_name_next": a_run["name"] == "hp-2" and b_run["name"] == "hp-1",
                "A_child_live": _live_process(a_ready["child"]["pid"], a_ready["child"]["start"]),
                "A_supervisor_live": _live_process(
                    a_ready["supervisor"]["pid"], a_ready["supervisor"]["start"]
                ),
                "A_no_controller_before_attach": a_state["controller"] is None
                and a_obs["controller_present"] is False,
                "A_pane_in_shared_backing": a_pane_info.get("tab_id") == b_tab
                and a_pane_info.get("workspace_id") == origin.workspace_id,
                "A_tab_same_backing": a_tab_info.get("tab_id") == b_tab,
                "A_terminal_distinct": a_terminal_id not in (b_run["terminal_id"], u["terminal_id"]),
                "A_pane_distinct": a_pane_id not in (b_pane_id, u["pane_id"]),
                "A_dedicated_supervisor_process": a_process.get("shell_pid")
                == a_ready["supervisor"]["pid"],
                "A_fixture_count_two": len(a_obs["fixture_records"]) == 2,
                "A_fixture_child_matches": a_obs["fixture_records"][-1].get("pid")
                == a_ready["child"]["pid"],
                "B_live_during_A": a_obs["b_live"] is True,
                "U_live_during_A": a_obs["u_live"] is True,
                "client_proxy_fault_not_yet_dropped": proxy_pre["control_fired"] is True
                and proxy_pre["control_dropped"] is False,
                "client_proxy_control_request_recognized": bool(proxy_pre["control_requests"])
                and isinstance(proxy_pre["control_requests"][-1].get("connection"), int),
                "api_proxy_no_close_before_rollback": api_pre["armed"] is False
                and "pane.close" not in api_pre["method_names"],
                "origin_focused_before_fault": a_obs["snapshot"].get("focused_pane_id")
                == origin.pane_id
                and a_obs["snapshot"].get("focused_tab_id") == origin.tab_id,
            }
            runtime.save(
                "stage2-checks.json", json.dumps(stage2_checks, indent=2, default=str) + "\n"
            )
            if not all(stage2_checks.values()):
                raise AssertionError(
                    f"Stage 2 live dedicated A before attachment not established: {stage2_checks}"
                )

            armed = runtime.arm_close_fault(a_pane_id)
            runtime.save(
                "stage2-close-fault-armed.json",
                json.dumps(
                    {"checks": {"armed_for_A": armed["armed"] is True and armed["target_pane_id"] == a_pane_id}}, indent=2
                )
                + "\n",
            )
            if not (armed["armed"] is True and armed["target_pane_id"] == a_pane_id):
                raise AssertionError("rollback close fault was not armed for exact A pane")

            runtime.release_control()
            if not runtime.wait_control_dropped(30.0):
                raise AssertionError("client proxy did not drop real first attachment response")
            if not runtime.wait_close_dropped(30.0):
                raise AssertionError("API proxy did not observe/drop A rollback pane.close response")
            proxy_drop = runtime.client_proxy.snapshot()
            dropped = proxy_drop.get("dropped_response") or {}
            api_drop = runtime.proxy.snapshot()
            close_requests = api_drop.get("close_requests") or []
            close_dropped = api_drop.get("dropped_response") or {}
            returned = runtime.wait_failed_return(origin)
            diag = returned.get("stderr_text") or ""
            diag_lower = diag.lower()
            combined = runtime.normalized(
                (returned.get("pane_text") or "") + "\n" + (returned.get("outer") or "")
            ).lower()
            shell_marker = f"__HP_STARTROLLBACK_SHELL_OK_{runtime.run_id}__"
            runtime._submit_to_pane(
                origin.pane_id, f"printf '%s\\n' {shell_marker}", "failed-shell-ok"
            )
            runtime._wait_pane_marker(origin.pane_id, shell_marker, "failed-shell-ok")
            outer_ok = strip_ansi_text(
                runtime.tmux_capture("failed-shell-ok-outer", allow_failure=True).stdout
            )
            close_response = close_dropped.get("response")
            close_response_success = isinstance(close_response, dict) and "result" in close_response and "error" not in close_response
            stage3_checks = {
                "control_request_forwarded_to_real_server": bool(proxy_drop["control_requests"])
                and proxy_drop["control_requests"][-1].get("forwarded_to_real_server") is True,
                "control_response_dropped": proxy_drop.get("control_dropped") is True,
                "control_response_not_delivered": dropped.get("delivered_to_client") is False,
                "control_no_synthetic_error": dropped.get("synthetic_error_written") is False,
                "client_proxy_released_after_one_shot": proxy_drop.get("armed") is False,
                "close_request_matched_A": len(close_requests) == 1
                and (close_requests[0].get("params") or {}).get("pane_id") == a_pane_id,
                "close_request_forwarded_to_real_server": len(close_requests) == 1
                and close_requests[0].get("forwarded_to_real_server") is True,
                "close_real_response_recorded_success": close_response is not None
                and close_response_success,
                "close_response_dropped": api_drop.get("close_dropped") is True,
                "close_response_not_delivered": close_dropped.get("delivered_to_client") is False,
                "close_no_synthetic_error": close_dropped.get("synthetic_error_written") is False,
                "close_proxy_released_after_one_shot": api_drop.get("armed") is False,
                "failed_invocation_returned": returned.get("marker_rc_pane") is not None
                and returned.get("marker_rc_outer") is not None,
                "failed_invocation_nonzero": returned.get("status") not in (None, 0),
                "attachment_failure_diagnostic": any(
                    token in diag_lower
                    for token in ("attachment stream ended", "attachment failed", "attach", "stream")
                ),
                "startup_cleanup_incomplete_warning": "startup cleanup incomplete" in diag_lower,
                "cleanup_uncertainty_explicit": any(
                    token in diag_lower for token in ("response lost", "completion unknown", "incomplete")
                ),
                "known_A_pane_reported": a_pane_id.lower() in diag_lower,
                "no_false_cleanup_success": not any(
                    token in diag_lower
                    for token in ("cleanup complete", "cleanup succeeded", "pane removed", "successfully removed")
                ),
                "no_false_launch_success": "launch succeeded" not in diag_lower
                and "hp: launched" not in diag_lower,
                "diagnostic_rendered": any(
                    token in combined
                    for token in ("attach", "stream", "terminal", "startup cleanup incomplete")
                ),
                "shell_usable_after_failed_return": shell_marker
                in runtime.normalized(combined)
                or shell_marker in runtime.normalized(outer_ok),
            }
            runtime.save(
                "stage3-fault-return-checks.json",
                json.dumps(
                    {
                        "checks": stage3_checks,
                        "return": returned,
                        "client_proxy": proxy_drop,
                        "api_proxy": api_drop,
                    },
                    indent=2,
                    default=str,
                )
                + "\n",
            )
            if not all(stage3_checks.values()):
                raise AssertionError(
                    f"Stage 3 attachment/cleanup truthfulness not established: {stage3_checks}"
                )

            post1 = runtime.capture_post_rollback("rollback-post1", origin)
            time.sleep(1.2)
            post2 = runtime.capture_post_rollback("rollback-post2", origin)
            fence = runtime.fence_and_close_subscription(origin)
            focus = runtime.evaluate_focus(origin, start_seq, fence)
            a_result = post2.get("a_result") or {}
            a_withdrawn = post2.get("a_withdrawn") or {}
            panes_after = {p["pane_id"]: p for p in post2["public"]["panes"]}
            tabs_after = {t["tab_id"]: t for t in post2["public"]["tabs"]}
            agents_after = post2["public"]["agents"]
            a_agent_names = [a.get("name") for a in agents_after if a.get("name") == a_run["name"]]
            b_pane_after = panes_after.get(b_pane_id, {})
            u_pane_after = panes_after.get(u["pane_id"], {})
            post_panes_bu = [p for p in post2["public"]["panes"] if p.get("tab_id") == b_tab]
            pane_present_post1 = any(
                p.get("pane_id") == a_pane_id for p in post1["public"]["panes"]
            )
            pane_present_post2 = a_pane_id in panes_after
            agent_present_post1 = any(
                a.get("name") == a_run["name"] for a in post1["public"]["agents"]
            )
            agent_present_post2 = bool(a_agent_names)
            api_post = (post2.get("proxy") or {}).get("api") or {}
            client_post = (post2.get("proxy") or {}).get("client") or {}
            client_post1 = (post1.get("proxy") or {}).get("client") or {}
            post_fault_connections = proxy_drop.get("connections")
            post_method_names = api_post.get("method_names") or []
            pre_method_names = api_pre.get("method_names") or []
            stage4_checks = {
                "A_result_matches_run": a_result.get("run_id") == a_run["id"],
                "A_result_matches_child": a_result.get("child", {}).get("pid")
                == a_ready["child"]["pid"]
                and str(a_result.get("child", {}).get("start"))
                == str(a_ready["child"]["start"]),
                "A_result_drained": a_result.get("drained") is True,
                "A_withdrawn_present": bool(a_withdrawn)
                and a_withdrawn.get("run_id") == a_run["id"],
                "A_stop_present": bool(post2.get("a_stop")),
                "A_child_absent": post2["a_child_live"] is False,
                "A_supervisor_absent": post2["a_supervisor_live"] is False,
                "A_no_controller": runtime._read_json(runtime.a_state["path"] / "controller.json")
                is None,
                "A_public_state_recorded_consistently": pane_present_post1 == pane_present_post2
                and agent_present_post1 == agent_present_post2,
                "A_public_agent_absent": not a_agent_names,
                "no_new_replacement_run_post1": len(runtime._runs()) == 2,
                "no_new_replacement_run_post2": len(runtime._runs()) == 2,
                "fixture_count_two_post1": len(post1.get("fixture_records") or []) == 2,
                "fixture_count_two_post2": len(post2.get("fixture_records") or []) == 2,
                "single_close_attempt": post_method_names.count("pane.close") == 1,
                "no_new_layout_apply_after_fault": post_method_names.count("layout.apply")
                == pre_method_names.count("layout.apply"),
                "no_additional_client_control_connection": client_post1.get("connections") == post_fault_connections
                and client_post.get("connections") == post_fault_connections,
                "no_second_client_control_request": len(client_post.get("control_requests") or []) == 1,
                "decoys_sentinels_absent": not runtime.decoy_invoked.exists()
                and not runtime.sentinel.exists(),
            }
            stage5_checks = {
                "B_child_live_post1": post1["b_child_live"] is True,
                "B_child_live_post2": post2["b_child_live"] is True,
                "B_supervisor_live_post2": post2["b_supervisor_live"] is True,
                "U_shell_live_post2": post2["u_shell_live"] is True,
                "B_tab_identity_preserved": b_tab in tabs_after
                and tabs_after[b_tab].get("label") == expected_backing_label(origin.label),
                "U_pane_identity_preserved": u_pane_after.get("terminal_id") == u["terminal_id"],
                "B_pane_identity_preserved": b_pane_after.get("terminal_id")
                == b_run["terminal_id"],
                "U_still_in_same_tab": u_pane_after.get("tab_id") == b_tab,
                "B_and_U_preserved_in_backing": {b_pane_id, u["pane_id"]}.issubset(
                    {p["pane_id"] for p in post_panes_bu}
                ),
                "U_marker_preserved": u["marker"]
                in runtime.normalized(post2["u_pane_detail"]["text"]),
                "B_marker_preserved": baseline["b"]["marker"]
                in runtime.normalized(post2["b_pane_detail"]["text"]),
                "origin_focus_retained_post2": post2["public"]["snapshot"].get("focused_pane_id")
                == origin.pane_id
                and post2["public"]["snapshot"].get("focused_tab_id") == origin.tab_id,
                "workspace_identity_preserved": post2["public"]["snapshot"].get(
                    "focused_workspace_id"
                )
                == origin.workspace_id,
                "base_agents_subset_after": all(
                    tuple(item)
                    in sorted(
                        (a.get("agent_id"), a.get("pane_id"), a.get("name"))
                        for a in agents_after
                    )
                    for item in base_agents
                ),
                "unrelated_tabs_identity_preserved": origin.tab_id in tabs_after,
                "focus_valid": focus.get("valid") is True,
                "no_non_origin_focus": focus.get("no_non_origin_focus") is True,
            }
            runtime.save("stage4-rollback-checks.json", json.dumps({"checks": stage4_checks}, indent=2, default=str) + "\n")
            runtime.save("stage5-preservation-checks.json", json.dumps({"checks": stage5_checks}, indent=2, default=str) + "\n")
            runtime.save(
                "rollback-actual-state.json",
                json.dumps(
                    {
                        "close_response_success": close_response_success,
                        "A_pane_present_post1": pane_present_post1,
                        "A_pane_present_post2": pane_present_post2,
                        "A_agent_present_post1": agent_present_post1,
                        "A_agent_present_post2": agent_present_post2,
                        "A_child_live_post2": post2["a_child_live"],
                        "A_supervisor_live_post2": post2["a_supervisor_live"],
                    },
                    indent=2,
                )
                + "\n",
            )
            if not all(stage4_checks.values()):
                raise AssertionError(
                    f"Stage 4 state-preserving bounded completion contradicted: {stage4_checks}"
                )
            if not all(stage5_checks.values()):
                raise AssertionError(
                    f"Stage 5 sibling/U/workspace/focus preservation contradicted: {stage5_checks}"
                )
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
