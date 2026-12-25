"""RENAME-ERROR: observable sync warning and current-label recovery."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.rename_error_support import RenameErrorRuntime


class TestRenameError(unittest.TestCase):
    def test_failed_rename_sync_warning_and_current_name_recovery(self):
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
            runtime = RenameErrorRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(f"RenameErrorWork{runtime.run_id}", "Editor")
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

            # Stage 2: same-server public socket boundary unavailable; explicit
            # origin rename via moved same-inode path; helper warning observed.
            moved = runtime.install_socket_fault()
            warning, fault = runtime.wait_warning_then_rename_final(origin, state, baseline, record, u)

            # Stage 3: restore same inode and observe fresh current-label recovery.
            restored = runtime.restore_socket_fault()
            recovered = runtime.wait_recovery_current_label(origin, state, baseline, u, warning)
            stage3 = runtime.capture_recovery_outcome(origin, state, baseline, record, u, fault, recovered)

            # Stage 4: bounded settled window and clean evidence.
            window = runtime.settled_window(origin, state, baseline, u, stage3)
            outcome = {
                "stage1_matched": baseline["matched"],
                "fault_same_listening_inode": moved["same_listening_inode"],
                "restored_same_listening_inode": restored.get("same_listening_inode"),
                "stage2_fault_warning_observable": fault["matched"],
                "warning_status": warning,
                "stage3_recovery_matched": stage3["matched"],
                "final_backing_label": recovered["backing_tab"]["label"],
                "stale_review_not_used": recovered["backing_tab"]["label"] != "Review-Agents",
                "stage4_settled_matched": window["matched"],
                "settled_samples": window["sample_count"],
                "lost_successful_mutation_response_branch": "not exercised by token read/API-unavailable fault control",
                "no_editor": origin_shell["neovim_launched_by_scenario"] is False,
            }
            runtime.save("rename-error-outcome-observations.json", json.dumps(outcome, indent=2, default=str) + "\n")
        except BaseException as error:
            primary = error
        finally:
            if runtime is not None:
                try:
                    runtime.restore_socket_fault()
                except Exception as error:
                    runtime.log(f"rename-error socket restoration in finally warning: {error}")
                try:
                    cleanup = runtime.cleanup()
                except Exception as error:
                    cleanup = {"ok": False, "errors": [f"cleanup raised: {error}"]}
        if primary is not None:
            raise primary
        if cleanup is None or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
