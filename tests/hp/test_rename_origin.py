"""RENAME-ORIGIN: explicit origin rename updates the owned backing label and keeps association."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.place_a_support import SetupError
from tests.hp.rename_origin_support import RenameOriginRuntime


class TestRenameOrigin(unittest.TestCase):
    def test_explicit_origin_rename_retains_association(self):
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
            runtime = RenameOriginRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(f"RenameWork{runtime.run_id}", "Editor")
            runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            u = runtime.create_review_user_tab(origin)
            runtime.assert_no_hp_state()
            runtime.submit_hp(origin)
            state = runtime.wait_for_hp_state()
            record = runtime.wait_fixture_record()
            runtime.observe_actual_invocation(origin, record)
            P = state["run"]["pane_id"]
            C = origin.pane_id
            ready_marker = f"CLIPI_READY:{runtime.token}:PID={record['pid']}:START={record['start']}"
            runtime.wait_marker_everywhere(P, C, ready_marker, "stage1-ready")
            runtime.wait_live_helper()
            baseline = runtime.capture_stage1_baseline(origin, state, record, u)

            # Stage 2: explicit origin rename; helper must rename the same B.
            rename_info = runtime.rename_origin_to_review(origin)
            relabel = runtime.wait_backing_relabel(origin, state, u)
            stage2 = runtime.capture_stage2_outcome(
                origin, state, baseline, record, u, relabel
            )

            # Stage 3: local detach setup, then explicit attach from renamed O.
            detach = runtime.detach_first_client(origin, state)
            runtime.verify_after_detach(state, record)
            subscription = runtime.start_focus_subscription()
            start_seq = subscription.snapshot_seq()
            runtime.submit_attach(origin)
            attachment = runtime.wait_attach_controller(state, state["controller"])
            runtime.wait_marker_everywhere(P, C, ready_marker, "stage3-ready")
            unique_input = f"rename-origin-input-{runtime.run_id}"
            runtime.submit_line(origin, unique_input, "stage3-input")
            echo_marker = f"CLIPI_ECHO:{runtime.token}:{unique_input}"
            echo_summary = runtime.wait_marker_everywhere(P, C, echo_marker, "stage3-echo")
            final = runtime.final_capture(origin)
            fence = runtime.fence_and_close_subscription(origin)
            stage3 = runtime.evaluate_stage3_final(
                origin, state, baseline, stage2, record, u, attachment,
                ready_marker, echo_marker, echo_summary, final, fence, start_seq,
            )
            runtime.save(
                "rename-origin-outcome-observations.json",
                json.dumps(
                    {
                        "stage1_matched": baseline["matched"],
                        "stage2_matched": stage2["matched"],
                        "stage3_matched": stage3["matched"],
                        "rename": rename_info,
                        "detach": detach,
                        "subscription_start_seq": start_seq,
                        "fence": {
                            "valid": fence.get("valid"),
                            "fence1_seq": fence.get("fence1_seq"),
                            "fence2_seq": fence.get("fence2_seq"),
                        },
                    },
                    indent=2,
                    default=str,
                ) + "\n",
            )
        except BaseException as error:
            primary = error
        finally:
            if subscription is not None:
                try:
                    subscription.close()
                except Exception as error:
                    if runtime is not None:
                        runtime.log(f"rename-origin subscription close warning: {error}")
            if runtime is not None:
                try:
                    cleanup = runtime.cleanup()
                except Exception as error:
                    cleanup = {"ok": False, "errors": [f"cleanup raised: {error}"]}
        if primary is not None:
            raise primary
        if cleanup is None or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
