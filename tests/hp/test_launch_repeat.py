"""LAUNCH-REPEAT: repeated launch uses same backing tab and creates new live B."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.launch_repeat_support import LaunchRepeatRuntime
from tests.hp.place_a_support import SetupError


class TestLaunchRepeat(unittest.TestCase):
    def test_second_launch_uses_same_backing_new_run(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = None
        subscription = None
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime = LaunchRepeatRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin(
                f"Work{runtime.run_id}", f"Repeat-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            runtime.assert_no_hp_state()

            # Stage 1: first real retained agent A in the owned backing.
            runtime.submit_hp_phase("first", origin)
            first_state = runtime.wait_for_hp_state()
            first_run = first_state["run"]
            PA = first_run["pane_id"]
            T = first_run["tab_id"]
            runtime.wait_native_ui_phase(origin, PA, origin.pane_id, "first")
            lineage_a = runtime.collect_lineage(
                first_state, "first", require_controller=True
            )
            marker_a = f"HpRepeatA{runtime.run_id.upper()}Z"
            runtime.send_marker_phase(origin, marker_a, "first")
            marker_a_summary = runtime.wait_marker_ui_phase(
                origin, PA, origin.pane_id, marker_a, "first"
            )
            if not marker_a_summary.get("settled"):
                raise SetupError("first agent marker was not observed in backing/origin/UI")
            runtime.capture_run_public(first_state, "pre-repeat-first")
            runtime.copy_hp_stderr("first")

            # Stage 2: local setup makes the same origin terminal ready again.
            detach_result = runtime.detach_first_client(origin, first_state)
            pre_second_live = runtime.check_continuity(
                first_state, lineage_a, "pre-second"
            )
            if not pre_second_live.get("all_live"):
                raise SetupError(
                    "original first agent A was not still live before the second invocation: "
                    + json.dumps(pre_second_live, default=str)
                )
            runtime.capture_run_public(first_state, "pre-second-first")
            runtime.session_command(
                "pre-second-snapshot",
                ["api", "snapshot"],
                allow_failure=False,
            )
            runtime.tmux_capture("pre-second-outer", allow_failure=False)
            runtime.tmux_capture(
                "pre-second-outer-baseline", color=True, allow_failure=False
            )

            # Stage 6 window start: acknowledged subscription + pre-window fence.
            subscription = runtime.start_focus_subscription()
            e0_entry = runtime.pre_window_fence(subscription, origin)

            # Stage 2 trigger and Stage 3/4/5 observations.
            runtime.submit_hp_phase("second", origin)
            second_state = runtime.wait_for_second_hp_state(first_run["id"])
            PB = second_state["run"]["pane_id"]
            runtime.wait_native_ui_phase(origin, PB, origin.pane_id, "second")
            lineage_b = runtime.collect_lineage(
                second_state, "second", require_controller=True
            )
            marker_b = f"HpRepeatB{runtime.run_id.upper()}Z"
            runtime.send_marker_phase(origin, marker_b, "second")
            marker_b_summary = runtime.wait_marker_ui_phase(
                origin, PB, origin.pane_id, marker_b, "second"
            )
            if not marker_b_summary.get("settled"):
                raise SetupError("second agent marker was not observed in backing/origin/UI")

            final = runtime.capture_two_run_final(
                origin, first_state, second_state, lineage_a, lineage_b
            )
            e1_entry = runtime.post_window_fence(
                subscription, origin, "post-window-1"
            )
            e2_entry = runtime.post_window_fence(
                subscription, origin, "post-window-2"
            )
            entries = subscription.entries()
            fence_summary = {
                "acked": bool(subscription.acked),
                "e0": e0_entry["seq"] if e0_entry else None,
                "e1": e1_entry["seq"] if e1_entry else None,
                "e2": e2_entry["seq"] if e2_entry else None,
                "entries": entries,
                "protocol_error": subscription.protocol_error,
                "eof": subscription.eof,
            }
            valid_stream = bool(
                fence_summary["acked"]
                and fence_summary["e0"] is not None
                and fence_summary["e1"] is not None
                and fence_summary["e2"] is not None
                and not fence_summary["protocol_error"]
                and not fence_summary["eof"]
            )
            safe_entries = [
                {"seq": entry["seq"], "raw": entry["raw"]}
                for entry in entries
            ]
            runtime.save(
                "repeat-events-summary.json",
                json.dumps(
                    {
                        "acked": fence_summary["acked"],
                        "e0": fence_summary["e0"],
                        "e1": fence_summary["e1"],
                        "e2": fence_summary["e2"],
                        "valid": valid_stream,
                        "protocol_error": fence_summary["protocol_error"],
                        "eof_before_close": fence_summary["eof"],
                        "entries": safe_entries,
                    },
                    indent=2,
                )
                + "\n",
            )
            subscription.close()
            subscription = None

            observations = runtime.evaluate_repeat(
                origin,
                marker_a,
                marker_b,
                marker_a_summary,
                marker_b_summary,
                final,
                fence_summary,
                lineage_a,
                lineage_b,
                first_state,
                second_state,
                pre_second_live,
                detach_result,
            )
            if not observations.get("all_preconditions_matched"):
                failed = {
                    name: value
                    for name, value in observations["stages"].items()
                    if name in ("Stage 1", "Stage 2") and not value.get("matched")
                }
                raise SetupError(
                    "LAUNCH-REPEAT preconditions not established: "
                    + json.dumps(failed, indent=2, default=str)
                )
            if not observations.get("all_outcomes_matched"):
                failed = {
                    name: value
                    for name, value in observations["stages"].items()
                    if name in ("Stage 3", "Stage 4", "Stage 5", "Stage 6")
                    and not value.get("matched")
                }
                raise AssertionError(
                    "LAUNCH-REPEAT outcomes not all matched: "
                    + json.dumps(failed, indent=2, default=str)
                )
        except BaseException as error:  # preserve primary evidence/cleanup disposition
            primary = error
        finally:
            if subscription is not None:
                try:
                    subscription.close()
                except Exception as error:
                    if runtime is not None:
                        runtime.log(f"subscription close warning: {error}")
            if runtime is not None:
                try:
                    cleanup = runtime.cleanup()
                except Exception as error:
                    cleanup = {"ok": False, "errors": [f"cleanup raised: {error}"]}
        if primary is not None:
            raise primary
        if cleanup is None or not cleanup.get("ok"):
            raise AssertionError(
                f"owned named-session cleanup incomplete: {cleanup}"
            )
