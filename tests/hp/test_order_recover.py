"""ORDER-RECOVER: real same-server socket unavailability warning and fresh recovery."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.order_recover_support import OrderRecoverRuntime


class TestOrderRecover(unittest.TestCase):
    def test_unavailable_ordering_warning_and_fresh_recovery(self):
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
            runtime = OrderRecoverRuntime(repo, capture)
            runtime.start_server()

            # Stage 1: real ordinary shell origin Editor and one actual
            # candidate launch A from it through controlled offline pi.
            E = runtime.create_origin_at_cwd(f"RecoverWork{runtime.run_id}", "Editor")
            runtime.origins["e"] = E
            runtime.prepare_order_shell(E, "editor")
            runtime.assert_fresh_no_hp()

            runtime.submit_role_launch(E, "recover-a-launch", runtime.alpha_arg)
            state_a = runtime.wait_new_run_state(E, "recover-a-launch", set())
            rec_a = runtime.wait_fixture_role_record("A", state_a)
            runtime.wait_pane_text("recover-a-backing-marker", state_a["run"]["pane_id"], runtime.alpha_marker)
            runtime.wait_pane_text("recover-a-origin-marker", E.pane_id, runtime.alpha_marker)

            detach_a = runtime.detach_order_client(E, state_a, "recover-detach-a")
            marker_e = detach_a["shell_marker"]
            baseline_after = time.time()
            baseline = runtime.capture_recover_baseline(E, state_a, rec_a, marker_e, baseline_after)

            # Stage 2: same-inode socket pathname fault; same server stays alive.
            moved = runtime.install_socket_fault()
            moved_path = str(runtime.moved_socket)
            # Direct public read through moved path proves same server reachable.
            runtime._tab_list_at("fault-reachability-tabs", moved_path, E.workspace_id)
            logs = runtime.create_tab_during_fault("recover-fault-logs", E, "Logs")
            tests = runtime.create_tab_during_fault("recover-fault-tests", E, "Tests")

            # Stage 3: observable incomplete status, no false success/no agent change.
            failure = runtime.observe_fault_incomplete_status(E, state_a, rec_a, baseline, logs, tests)

            # Restore same inode to original path; make no further tab changes.
            restored = runtime.restore_socket_fault()
            restored_at = time.time()

            # Stage 4: fresh authoritative current-tab recovery.
            recovery = runtime.wait_recovery_order(E, state_a, logs, tests, baseline, failure, restored_at)
            recovery["failure_warning_time"] = failure["warning"]["time"]
            recovery["restored_at"] = restored_at
            recovery["restored"] = restored

            post1 = runtime.capture_recover_post("recover-post1", E, state_a, rec_a, baseline, logs, tests, marker_e)
            time.sleep(1.2)
            post2 = runtime.capture_recover_post("recover-post2", E, state_a, rec_a, baseline, logs, tests, marker_e)
            checks, outcome = runtime.evaluate_recover_outcome(E, state_a, rec_a, baseline, logs, tests, recovery, post1, post2)
            runtime.save(
                "order-recover-test-summary.json",
                json.dumps(
                    {
                        "test": "tests.hp.test_order_recover.TestOrderRecover.test_unavailable_ordering_warning_and_fresh_recovery",
                        "baseline_order": baseline["ordered_ids"],
                        "occupied_order": failure["occupied_ids"],
                        "final_order": recovery["target_ids"],
                        "warning": failure["warning"],
                        "restored": restored,
                    },
                    indent=2,
                    default=str,
                )
                + "\n",
            )
            if not outcome["matched"]:
                raise AssertionError("ORDER-RECOVER outcome mismatch: " + json.dumps({k: v for k, v in checks.items() if not v}, default=str))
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
