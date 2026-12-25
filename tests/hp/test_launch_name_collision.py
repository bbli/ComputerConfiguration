"""LAUNCH-NAME-COLLISION: equal-label ordinary user tab is not hijacked."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.collision_support import CollisionRuntime
from tests.hp.place_a_support import SetupError


class TestLaunchNameCollision(unittest.TestCase):
    def test_equal_label_user_tab_is_not_hijacked(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get(
            "CAPTURE_DIR"
        )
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
            runtime = CollisionRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin(
                f"Work{runtime.run_id}", f"Collision-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            runtime.capture_origin_baseline(origin)

            # Stage 1: unrelated ordinary same-label U exists before hp launch.
            u = runtime.create_unrelated_user_tab(origin)
            runtime.assert_no_hp_state()
            runtime.hp_state_absent_before_launch = True

            # Stage 2/4: public lifecycle/focus subscription acknowledged before launch.
            subscription = runtime.start_collision_subscription()
            window_start_seq = subscription.snapshot_seq()
            marker_b = f"HpCollisionAgent{runtime.run_id.upper()}Z"
            runtime.submit_hp(origin)
            state = runtime.wait_for_hp_state()
            PB = state["run"]["pane_id"]
            runtime.wait_native_ui_phase(origin, PB, origin.pane_id, "collision-b")
            lineage_b = runtime.collect_lineage(
                state, "collision-b", require_controller=True
            )
            runtime.send_marker_phase(origin, marker_b, "collision-b")
            marker_summary_b = runtime.wait_marker_ui_phase(
                origin, PB, origin.pane_id, marker_b, "collision-b"
            )

            # Let async helper fallback reconciliation settle, then freeze public state.
            runtime.wait_settled(origin, "final")
            final = runtime.capture_collision_final(
                origin, u, state, marker_b, lineage_b
            )

            # Post-observation fence certifies the preserved event stream tail.
            fence = runtime.fence_collision_subscription(subscription, origin)
            events_summary = runtime.collision_events_summary(
                subscription, window_start_seq, fence
            )
            observations = runtime.evaluate_collision(
                origin,
                u,
                state,
                final,
                lineage_b,
                marker_summary_b,
                events_summary,
                marker_b,
            )
            if not observations.get("all_preconditions_matched"):
                failed = {
                    name: value
                    for name, value in observations["stages"].items()
                    if name in ("Stage 1", "Stage 2") and not value.get("matched")
                }
                raise SetupError(
                    "LAUNCH-NAME-COLLISION preconditions not established: "
                    + json.dumps(failed, indent=2, default=str)
                )
            if not observations.get("all_outcomes_matched"):
                failed = {
                    name: value
                    for name, value in observations["stages"].items()
                    if name in ("Stage 3", "Stage 4", "Stage 5")
                    and not value.get("matched")
                }
                raise AssertionError(
                    "LAUNCH-NAME-COLLISION outcomes not all matched: "
                    + json.dumps(failed, indent=2, default=str)
                )
        except BaseException as error:
            primary = error
        finally:
            if subscription is not None:
                try:
                    subscription.close()
                except Exception as error:
                    if runtime is not None:
                        runtime.log(f"collision subscription close warning: {error}")
            if runtime is not None:
                try:
                    cleanup = runtime.cleanup()
                except Exception as error:
                    cleanup = {"ok": False, "errors": [f"cleanup raised: {error}"]}
        if primary is not None:
            raise primary
        if cleanup is None or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
