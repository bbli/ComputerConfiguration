"""ORDER-DRAG: manual backing drag is corrected by the independent helper."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.order_drag_support import OrderDragRuntime


class TestOrderDrag(unittest.TestCase):
    def test_manual_backing_drag_corrected(self):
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
            runtime = OrderDragRuntime(repo, capture)
            runtime.start_server()

            # Stage 1 setup: ordinary interactive shell tabs Editor and Logs.
            # No Neovim is launched for the ordering interaction.
            E = runtime.create_origin_at_cwd(
                f"OrderDragWork{runtime.run_id}", "Editor"
            )
            runtime.origins["e"] = E
            U = runtime.create_second_origin_at_cwd(E.workspace_id, "Logs")
            runtime.origins["u"] = U
            runtime.prepare_order_shell(E, "e")
            runtime.prepare_order_shell(U, "u")
            runtime.assert_fresh_no_hp()

            # Establish two real, positively owned backing tabs A (Editor)
            # and B (Logs) through actual candidate launches and controlled
            # offline pi fixtures.
            runtime.submit_role_launch(U, "b-launch", runtime.beta_arg)
            state_b = runtime.wait_new_run_state(U, "b-launch", set())
            rec_b = runtime.wait_fixture_role_record("B", state_b)
            runtime.wait_pane_text(
                "order-drag-b-backing-marker", state_b["run"]["pane_id"], runtime.beta_marker
            )
            runtime.wait_pane_text(
                "order-drag-b-origin-marker", U.pane_id, runtime.beta_marker
            )

            runtime.session_command(
                "order-drag-prefocus-e-before-a",
                ["tab", "focus", E.tab_id],
                allow_failure=False,
            )
            runtime.submit_role_launch(E, "a-launch", runtime.alpha_arg)
            state_a = runtime.wait_new_run_state(E, "a-launch", {state_b["run"]["id"]})
            rec_a = runtime.wait_fixture_role_record("A", state_a)
            runtime.wait_pane_text(
                "order-drag-a-backing-marker", state_a["run"]["pane_id"], runtime.alpha_marker
            )
            runtime.wait_pane_text(
                "order-drag-a-origin-marker", E.pane_id, runtime.alpha_marker
            )

            detach_a = runtime.detach_order_client(E, state_a, "order-drag-detach-a")
            detach_b = runtime.detach_order_client(U, state_b, "order-drag-detach-b")
            marker_e = detach_a["shell_marker"]
            marker_u = detach_b["shell_marker"]

            baseline_setup = runtime.establish_baseline_order(
                E, U, state_a, state_b, "order-drag-baseline-setup"
            )
            baseline_after = time.time()
            baseline = runtime.capture_drag_baseline(
                E, U, state_a, state_b, rec_a, rec_b, marker_e, marker_u, baseline_after
            )

            # Stage 2: acknowledged public events, then one committed manual
            # drag of positively owned backing A ahead of ordinary Logs.
            subscription = runtime.start_drag_subscription()
            drag = runtime.perform_drag(
                E, U, state_a, state_b, baseline, subscription
            )

            # Stages 3/4: independent helper correction to Editor/Logs/A/B,
            # later healthy reconcile, stability and preservation.
            runtime.settle_drag_and_observe(
                E, U, state_a, state_b, rec_a, rec_b, marker_e, marker_u, baseline, drag
            )
            runtime.save(
                "order-drag-test-summary.json",
                json.dumps(
                    {
                        "test": "tests.hp.test_order_drag.TestOrderDrag.test_manual_backing_drag_corrected",
                        "baseline_setup_initial_order": baseline_setup["initial_ids"],
                        "baseline_order": baseline["ordered_ids"],
                        "drag_request": drag["request"],
                        "drag_response_ids": drag.get("response_ids"),
                        "drag_immediate_ids": drag["immediate_ids"],
                        "drag_event_present": drag.get("event") is not None,
                        "settled_target_order": baseline["ordered_ids"],
                    },
                    indent=2,
                )
                + "\n",
            )
        except BaseException as error:
            primary = error
        finally:
            if runtime is not None:
                if runtime.subscription is not None and not runtime.subscription_closed:
                    try:
                        runtime.subscription.close()
                        runtime.subscription_closed = True
                    except Exception:
                        pass
                try:
                    cleanup = runtime.cleanup()
                except Exception as error:
                    cleanup = {"ok": False, "errors": [f"cleanup raised: {error}"]}
        if primary is not None:
            raise primary
        if cleanup is None or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
