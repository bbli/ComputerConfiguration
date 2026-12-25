"""START-LAYOUT-ERROR: lost real layout response reports uncertainty and preserves work."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.start_layout_error_support import StartLayoutErrorRuntime


class TestStartLayoutError(unittest.TestCase):
    def test_lost_layout_setup_response_reports_uncertainty_and_preserves_work(self):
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
            runtime = StartLayoutErrorRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(f"StartLayoutErrorWork{runtime.run_id}", "Review")
            origin_shell = runtime.capture_origin_shell(origin)
            runtime.prepare_caller_shell(origin)
            state, _pre = runtime.prepare_baseline(origin)
            u = runtime.create_unrelated_u(origin)
            runtime.start_proxy()
            if runtime.proxy_store is not None and runtime.proxy_store.exists():
                raise AssertionError("fresh proxy hp store unexpectedly exists before failed launch")
            baseline = runtime.capture_stage1_baseline(origin, state)
            base_obs = baseline["observation"]
            stage1_checks = {
                "ordinary_shell_origin": origin_shell["neovim_launched_by_scenario"] is False,
                "a_child_live": base_obs["a_child_live"] is True,
                "a_supervisor_live": base_obs["a_supervisor_live"] is True,
                "a_controller_absent": base_obs["a_controller_present"] is False,
                "one_fixture_record": len(base_obs["fixture_records"]) == 1,
                "u_shell_live": bool(u.get("shell_pid") and u.get("shell_start")),
                "origin_public_focus": base_obs["public"]["snapshot"].get("focused_tab_id") == origin.tab_id,
                "proxy_armed": runtime.proxy is not None and runtime.proxy.armed is True,
            }
            runtime.save("stage1-checks.json", json.dumps(stage1_checks, indent=2) + "\n")
            if not all(stage1_checks.values()):
                raise AssertionError(f"Stage 1 baseline not established: {stage1_checks}")
            if runtime.proxy is None:
                raise AssertionError("proxy not initialized")

            result = runtime.submit_failed_launch(origin, baseline)
            returned = result["returned"]
            post1 = result["post1"]
            post2 = result["post2"]
            proxy = result["proxy"]

            dropped = proxy.get("dropped_response") or {}
            response_obj = dropped.get("response") or {}
            layout_result = response_obj.get("result") or {}
            layout_ok = isinstance(layout_result.get("layout"), dict)
            stage2_checks = {
                "proxy_armed_before_launch": True,
                "layout_request_count_exactly_one": proxy.get("layout_request_count") == 1,
                "layout_method_forwarded": "layout.apply" in (proxy.get("method_names") or []),
                "real_server_response_read": bool(dropped.get("response")),
                "real_response_success": (not response_obj.get("error")) and layout_ok,
                "response_dropped": proxy.get("dropped") is True and dropped.get("delivered_to_client") is False,
                "no_synthetic_error_written": dropped.get("synthetic_error_written") is False,
                "proxy_released_after_one_shot": proxy.get("armed") is False,
                "forwarded_params_retained": bool(
                    (proxy.get("layout_requests") or [{}])[0].get("params", {}).get("root", {}).get("command")
                ),
            }
            runtime.save(
                "stage2-fault-checks.json",
                json.dumps(
                    {
                        "checks": stage2_checks,
                        "proxy_layout_requests": proxy.get("layout_requests"),
                        "proxy_dropped_response": dropped,
                    },
                    indent=2,
                    default=str,
                )
                + "\n",
            )
            if not all(stage2_checks.values()):
                raise AssertionError(f"Stage 2 response-loss control not established: {stage2_checks}")

            diag = (returned.get("stderr_text") or "").lower()
            combined = runtime.normalized((returned.get("pane_text") or "") + "\n" + (returned.get("outer") or "")).lower()
            stage3_checks = {
                "completed_marker": returned.get("marker_rc_pane") is not None
                and returned.get("marker_rc_outer") is not None,
                "status_present": returned.get("status") is not None,
                "nonzero_status": returned.get("status") not in (None, 0),
                "marker_rc_nonzero": returned.get("marker_rc_pane") != 0 and returned.get("marker_rc_outer") != 0,
                "setup_failure_diagnostic": "setup failed" in diag or "backing setup" in diag,
                "not_admitted_diagnostic": "original agent not admitted" in diag,
                "uncertainty_or_unknown_diagnostic": ("uncertain" in diag) or ("unknown" in diag),
                "response_lost_or_completion_unknown": ("response lost" in diag) or ("completion unknown" in diag),
                "rendered_diagnostic_visible": ("not admitted" in combined) and (("uncertain" in combined) or ("unknown" in combined)),
                "no_false_success_language": "launched" not in diag and "ready" not in diag,
                "shell_usable_after_return": bool(result.get("shell_ok")),
            }
            runtime.save(
                "stage3-error-checks.json",
                json.dumps({"checks": stage3_checks, "diagnostic": returned.get("stderr_text")}, indent=2) + "\n",
            )
            if not all(stage3_checks.values()):
                raise AssertionError(f"Stage 3 truthful error outcome contradicted: {stage3_checks}")

            proxy_store = post2["proxy_store"]
            runs = proxy_store.get("runs") or []
            run = runs[0] if len(runs) == 1 else {}
            post_processes = post2.get("proxy") or {}
            stage4_checks = {
                "fixture_records_still_one_post1": len(post1["fixture_records"]) == 1,
                "fixture_records_still_one_post2": len(post2["fixture_records"]) == 1,
                "one_failed_run_record": len(runs) == 1,
                "withdrawn_record_present": bool(run.get("withdrawn")),
                "no_config_publication": run.get("config_present") is False,
                "no_ready_publication": run.get("ready_present") is False,
                "no_result_publication": run.get("result_present") is False,
                "no_controller_publication": run.get("controller_present") is False,
                "pending_request_withdrawn": run.get("request_present") is False,
                "no_new_agent_publications": (
                    sorted((a.get("agent_id"), a.get("pane_id"), a.get("name")) for a in post1["public"]["agents"])
                    == sorted((a.get("agent_id"), a.get("pane_id"), a.get("name")) for a in base_obs["public"]["agents"])
                ),
                "no_new_agent_publications_post2": (
                    sorted((a.get("agent_id"), a.get("pane_id"), a.get("name")) for a in post2["public"]["agents"])
                    == sorted((a.get("agent_id"), a.get("pane_id"), a.get("name")) for a in base_obs["public"]["agents"])
                ),
                "no_retry_layout_post1": (post1.get("proxy") or {}).get("layout_request_count") == 1,
                "no_retry_layout_post2": proxy.get("layout_request_count") == 1,
                "at_most_one_setup_tab_post2": len(post2["new_tabs"]) <= 1,
                "at_most_one_setup_pane_post2": len(post2["new_panes"]) <= 1,
                "same_leftover_count_post1_post2": len(post1["new_tabs"]) == len(post2["new_tabs"])
                and len(post1["new_panes"]) == len(post2["new_panes"]),
                "decoy_not_invoked": post1["decoy_invoked"] is False and post2["decoy_invoked"] is False,
                "sentinel_absent": post1["sentinel_exists"] is False and post2["sentinel_exists"] is False,
                "baseline_admitted_one_fixture": len(base_obs["fixture_records"]) == 1,
            }
            runtime.save(
                "stage4-nonadmission-checks.json",
                json.dumps(
                    {
                        "checks": stage4_checks,
                        "proxy_store": proxy_store,
                        "new_tabs": post2["new_tabs"],
                        "new_panes": post2["new_panes"],
                    },
                    indent=2,
                    default=str,
                )
                + "\n",
            )
            if not all(stage4_checks.values()):
                raise AssertionError(f"Stage 4 non-admission/honest leftover outcome contradicted: {stage4_checks}")

            pres1 = runtime.evaluate_preservation(post1, baseline)
            pres2 = runtime.evaluate_preservation(post2, baseline)
            stage5_checks = {
                **{f"post1_{k}": v for k, v in pres1.items() if isinstance(v, bool)},
                **{f"post2_{k}": v for k, v in pres2.items() if isinstance(v, bool)},
                "post1_real_private_unchanged": post1["stable_private"] == base_obs["stable_private"],
                "post2_real_private_unchanged": post2["stable_private"] == base_obs["stable_private"],
                "post1_real_processes_unchanged": post1["owned_hp_processes"] == base_obs["owned_hp_processes"],
                "post2_real_processes_unchanged": post2["owned_hp_processes"] == base_obs["owned_hp_processes"],
            }
            runtime.save(
                "stage5-preservation-checks.json",
                json.dumps(
                    {"checks": stage5_checks, "post1": pres1, "post2": pres2},
                    indent=2,
                    default=str,
                )
                + "\n",
            )
            if not all(stage5_checks.values()):
                raise AssertionError(f"Stage 5 preservation outcome contradicted: {stage5_checks}")

            outcome = {
                "stage1_matched": all(stage1_checks.values()),
                "stage2_matched": all(stage2_checks.values()),
                "stage3_matched": all(stage3_checks.values()),
                "stage4_matched": all(stage4_checks.values()),
                "stage5_matched": all(stage5_checks.values()),
                "diagnostic": returned.get("stderr_text"),
                "status": returned.get("status"),
                "layout_requests": proxy.get("layout_request_count"),
                "setup_leftover_tabs": len(post2["new_tabs"]),
                "setup_leftover_panes": len(post2["new_panes"]),
                "withdrawn": run.get("withdrawn"),
                "preservation_post1": pres1,
                "preservation_post2": pres2,
            }
            runtime.save("start-layout-error-outcome-observations.json", json.dumps(outcome, indent=2, default=str) + "\n")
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
