"""ORDER-CREATE: ordinary Logs tab is ordered before positively owned backings."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.order_create_support import OrderCreateRuntime


class TestOrderCreate(unittest.TestCase):
    def test_create_ordinary_tab_precedes_owned_backings(self):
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
            runtime = OrderCreateRuntime(repo, capture)
            runtime.start_server()

            # Stage 1 setup: ordinary workspace with E (Editor) and U
            # (User-Agents) as real interactive shell origins; no Neovim.
            E = runtime.create_origin_at_cwd(
                f"OrderCreateWork{runtime.run_id}", "Editor"
            )
            runtime.origins["e"] = E
            U = runtime.create_second_origin_at_cwd(E.workspace_id, "User-Agents")
            runtime.origins["u"] = U
            runtime.prepare_order_shell(E, "e")
            runtime.prepare_order_shell(U, "u")
            runtime.assert_fresh_no_hp()

            # Establish backing relative order A,B naturally: launch B from U
            # first, then select ordinary E and launch A from E. Both are real
            # candidate launches through the controlled offline pi fixture.
            runtime.submit_role_launch(U, "b-launch", runtime.beta_arg)
            state_b = runtime.wait_new_run_state(U, "b-launch", set())
            rec_b = runtime.wait_fixture_role_record("B", state_b)
            runtime.wait_pane_text(
                "order-b-backing-marker", state_b["run"]["pane_id"], runtime.beta_marker
            )
            runtime.wait_pane_text("order-b-origin-marker", U.pane_id, runtime.beta_marker)

            runtime.session_command(
                "order-prefocus-e-before-a",
                ["tab", "focus", E.tab_id],
                allow_failure=False,
            )
            runtime.submit_role_launch(E, "a-launch", runtime.alpha_arg)
            state_a = runtime.wait_new_run_state(E, "a-launch", {state_b["run"]["id"]})
            rec_a = runtime.wait_fixture_role_record("A", state_a)
            runtime.wait_pane_text(
                "order-a-backing-marker", state_a["run"]["pane_id"], runtime.alpha_marker
            )
            runtime.wait_pane_text("order-a-origin-marker", E.pane_id, runtime.alpha_marker)

            # Local detach is setup only: origin shells return and runs remain
            # live and associated with ordinary E / U.
            detach_a = runtime.detach_order_client(E, state_a, "order-detach-a")
            detach_b = runtime.detach_order_client(U, state_b, "order-detach-b")
            marker_e = detach_a["shell_marker"]
            marker_u = detach_b["shell_marker"]

            # Baseline placement setup: establish ordinary E,U then owned
            # A,B before the Logs stimulus, using the real public tab.move API
            # as setup so baseline invariant is exact for either creation order.
            baseline_setup = runtime.establish_baseline_order(
                E, U, state_a, state_b, "order-baseline-setup"
            )

            baseline_after = time.time()
            baseline = runtime.capture_baseline(
                E, U, state_a, state_b, rec_a, rec_b, marker_e, marker_u, baseline_after
            )

            # Stage 2: a real ordinary Logs tab created through public Herdr,
            # with no hp launch and no focus change.
            logs = runtime.create_logs(E, "order-create-logs")

            # Stages 3/4: settled helper ordering, preservation and focus.
            runtime.settle_and_observe(
                E, U, state_a, state_b, rec_a, rec_b, marker_e, marker_u, logs, baseline
            )
            runtime.save(
                "order-create-test-summary.json",
                json.dumps(
                    {
                        "test": "tests.hp.test_order_create.TestOrderCreate.test_create_ordinary_tab_precedes_owned_backings",
                        "baseline_setup_initial_order": baseline_setup["initial_ids"],
                        "baseline_order": baseline["ordered_ids"],
                        "initial_logs_order": logs["immediate_order"],
                        "logs_tab": logs["tab_id"],
                    },
                    indent=2,
                )
                + "\n",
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
