"""RENAME-BACKING: helper restores an explicitly renamed backing label without an editor."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.rename_backing_support import BackingEventsSubscription, RenameBackingRuntime


class TestRenameBacking(unittest.TestCase):
    def test_backing_rename_corrected_without_editor(self):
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
            runtime = RenameBackingRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(f"RenameBackingWork{runtime.run_id}", "Editor")
            runtime.rename_origin_to_review(origin)
            origin_shell = runtime.capture_origin_shell_baseline(origin)
            runtime.prepare_caller_shell(origin)
            u = runtime.create_unrelated_suffix_tab(origin)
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
            baseline = runtime.capture_baseline(origin, state, record, u, origin_shell)

            # Stage 2: install public subscription, explicitly rename same B to Scratch.
            subscription = BackingEventsSubscription(runtime)
            runtime.subscription = subscription
            start_seq = subscription.snapshot_seq()
            scratch = runtime.rename_backing_to_scratch(origin, state, u)

            # Stage 3: wait for independent helper correction and capture preservation.
            corrected = runtime.wait_backing_corrected(origin, state, baseline, u)
            stage3 = runtime.capture_corrected_outcome(origin, state, baseline, record, u, corrected)

            # Stage 4/5: bounded settled window (> helper periodic 2s reconcile), no loop/editor.
            window = runtime.settled_no_loop_window(origin, state, baseline, u, corrected, stage3)
            fence = runtime.fence_and_close(origin)
            events = runtime.evaluate_events(state, origin, baseline, u, fence, start_seq, corrected)

            outcome = {
                "stage1_matched": baseline["matched"],
                "scratch_committed": scratch["scratch_committed"],
                "scratch_read": scratch["scratch_fresh_read"],
                "stage3_matched": stage3["matched"],
                "stage5_window_matched": window["matched"],
                "events_matched": events["matched"],
                "correction_reconcile_time": corrected["reconcile_time"],
                "first_correction": corrected["backing"],
                "no_editor": origin_shell["neovim_launched_by_scenario"] is False,
                "subscription_valid": fence.get("valid"),
                "fence1_seq": fence.get("fence1_seq"),
                "fence2_seq": fence.get("fence2_seq"),
                "b_renames": events["b_renames"],
                "u_events": events["u_events"],
                "mutation_events": events["mutation_events"],
            }
            runtime.save("rename-backing-outcome-observations.json", json.dumps(outcome, indent=2, default=str) + "\n")
        except BaseException as error:
            primary = error
        finally:
            if subscription is not None:
                try:
                    subscription.close()
                except Exception as error:
                    if runtime is not None:
                        runtime.log(f"rename-backing subscription close warning: {error}")
            if runtime is not None:
                try:
                    cleanup = runtime.cleanup()
                except Exception as error:
                    cleanup = {"ok": False, "errors": [f"cleanup raised: {error}"]}
        if primary is not None:
            raise primary
        if cleanup is None or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
