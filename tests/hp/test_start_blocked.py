"""START-BLOCKED: startup prompt displayed and explicit input forwarded without auto-answer."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.start_blocked_support import StartBlockedRuntime


class TestStartBlocked(unittest.TestCase):
    def test_startup_prompt_displayed_and_input_forwarded_without_autoanswer(self):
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
            runtime = StartBlockedRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"StartBlockedWork{runtime.run_id}", f"BlockedOrigin-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            shell_ctx = runtime.prepare_caller_shell(origin)
            runtime.assert_no_hp_state()
            stage1_checks = {
                "origin_workspace_identity": bool(origin.workspace_id and origin.tab_id and origin.pane_id and origin.terminal_id),
                "input_active_neovim": "t" in str((runtime.callback or {}).get("mode", "")),
                "resolved_controlled_pi": shell_ctx.get("resolved_pi") == str(runtime.fixture_pi),
                "shell_cwd_fixture": shell_ctx.get("shell_resolved_cwd") == str(runtime.cwd),
                "decoy_not_invoked_before": shell_ctx.get("decoy_invoked_before") is False,
                "sentinel_absent_before": shell_ctx.get("sentinel_exists_before") is False,
                "fresh_hp_state_absent": runtime.store_path is not None and not runtime.store_path.exists(),
            }
            runtime.save("stage1-checks.json", json.dumps(stage1_checks, indent=2) + "\n")
            if not all(stage1_checks.values()):
                raise AssertionError(f"Stage 1 prerequisites not established: {stage1_checks}")

            sub = runtime.start_focus_subscription()
            start_seq = sub.snapshot_seq()
            runtime.submit_hp(origin)
            record = runtime.wait_fixture_record()
            state = runtime.wait_for_hp_state()
            runtime.observe_actual_invocation(origin, record)
            P = state["run"]["pane_id"]
            C = origin.pane_id
            prompt = runtime.prompt_marker(record)
            approved = runtime.approved_marker(record)
            runtime.wait_wait_record(int(record["pid"]))
            prompt_summary = runtime.wait_marker_everywhere(P, C, prompt, "startup-prompt")
            baseline = runtime.capture_live_identity(origin, record, "stage2-prompt-baseline")

            prompt_checks = {
                "fixture_started": record.get("state") == "waiting_for_approval",
                "run_entered": state.get("run", {}).get("id") is not None,
                "backing_pane": state.get("run", {}).get("pane_id") == P,
                "controller_hosts_origin": state.get("controller", {}).get("pane_id") == origin.pane_id
                and state.get("controller", {}).get("terminal_id") == origin.terminal_id,
                "prompt_backing": prompt_summary.get("seen", {}).get("backing") is True,
                "prompt_origin": prompt_summary.get("seen", {}).get("origin") is True,
                "prompt_outer": prompt_summary.get("seen", {}).get("outer") is True,
                "baseline_one_run": baseline.get("run_count") == 1,
                "baseline_one_fixture_record": len(baseline.get("record_files") or []) == 1,
                "baseline_wait_waiting": isinstance(baseline.get("wait"), dict)
                and baseline["wait"].get("state") == "waiting",
                "baseline_no_received_bytes": isinstance(baseline.get("wait"), dict)
                and baseline["wait"].get("received_bytes") == 0,
                "baseline_no_auto_approval": baseline.get("post_present") is False
                and baseline.get("unexpected_present") is False,
                "baseline_child_live": baseline.get("child_live") is True,
            }
            runtime.save("stage2-prompt-checks.json", json.dumps(prompt_checks, indent=2) + "\n")
            if not all(prompt_checks.values()):
                raise AssertionError(f"Stage 2 prompt/attachment preconditions not established: {prompt_checks}")

            pre1 = runtime.sample_during_prompt(origin, record, "pre-response-1", prompt)
            time.sleep(0.8)
            pre2 = runtime.sample_during_prompt(origin, record, "pre-response-2", prompt)
            pre_window_checks = {
                "separated_over_half_second": (pre2["time"] - pre1["time"]) > 0.5,
                "both_no_received_bytes": pre1["checks"]["no_received_bytes"] and pre2["checks"]["no_received_bytes"],
                "both_waiting": pre1["checks"]["wait_state_waiting"] and pre2["checks"]["wait_state_waiting"],
                "both_no_post": pre1["checks"]["no_post_record"] and pre2["checks"]["no_post_record"],
                "both_prompt_rendered": pre1["checks"]["prompt_in_origin"] and pre2["checks"]["prompt_in_origin"],
                "both_child_live": pre1["checks"]["child_live"] and pre2["checks"]["child_live"],
            }
            runtime.save("stage3-pre-response-window.json", json.dumps(pre_window_checks, indent=2) + "\n")
            if not all(pre_window_checks.values()):
                raise AssertionError(f"Stage 3 no-auto-answer window contradicted: {pre_window_checks}")

            runtime.submit_line(origin, runtime.approval, "approval-response")
            post = runtime.wait_post_record(int(record["pid"]), record)
            approved_summary = runtime.wait_marker_everywhere(P, C, approved, "approved-prompt")
            post1 = runtime.sample_after_approval(origin, record, post, "post-response-1", approved)
            time.sleep(0.8)
            post2 = runtime.sample_after_approval(origin, record, post, "post-response-2", approved)
            approval_checks = {
                "post_exact": post.get("received_line") == runtime.approval and post.get("exact_expected") is True,
                "post_after_prompt": post.get("received_after_prompt") is True,
                "approved_backing": approved_summary.get("seen", {}).get("backing") is True,
                "approved_origin": approved_summary.get("seen", {}).get("origin") is True,
                "approved_outer": approved_summary.get("seen", {}).get("outer") is True,
                "both_post_child_live": post1["checks"]["child_live"] and post2["checks"]["child_live"],
                "both_no_result": post1["checks"]["no_result"] and post2["checks"]["no_result"],
                "both_one_fixture_record": post1["checks"]["one_startup_record"] and post2["checks"]["one_startup_record"],
                "received_bytes_after_user": int(post.get("received_bytes_total", 0)) > 0,
            }
            runtime.save("stage3-approval-checks.json", json.dumps(approval_checks, indent=2) + "\n")
            if not all(approval_checks.values()):
                raise AssertionError(f"Stage 3 explicit approval/input outcome contradicted: {approval_checks}")

            final = runtime.final_capture(origin)
            placement = runtime.evaluate_stage3(
                origin, record, prompt, approved, prompt_summary, approved_summary, final, runtime.fence_and_close_subscription(origin), start_seq
            )
            post_state = runtime.capture_live_identity(origin, record, "stage4-post-response")
            preservation = runtime.evaluate_preservation(origin, record, baseline, post_state, final)

            outcome = {
                "stage1_matched": all(stage1_checks.values()),
                "stage2_matched": all(prompt_checks.values()),
                "stage3_pre_window_matched": all(pre_window_checks.values()),
                "stage3_approval_matched": all(approval_checks.values()),
                "stage4_placement_focus_matched": placement.get("matched") is True,
                "stage4_preservation_matched": preservation.get("matched") is True,
                "prompt_marker": prompt,
                "approved_marker": approved,
                "approval_line_sha256": __import__("hashlib").sha256(runtime.approval.encode()).hexdigest(),
                "prompt_summary": prompt_summary,
                "approved_summary": approved_summary,
                "pre_response_times": [pre1["time"], pre2["time"]],
                "post_response_times": [post1["time"], post2["time"]],
            }
            runtime.save("start-blocked-outcome-observations.json", json.dumps(outcome, indent=2, default=str) + "\n")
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
