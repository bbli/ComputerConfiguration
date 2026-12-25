"""PLACE-A: visible same-workspace backing, origin client, no focus switch."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

from tests.hp.place_a_support import PlaceARuntime, SetupError


class TestPlaceA(unittest.TestCase):
    def test_visible_backing_client_stays_in_origin(self):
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
            runtime = PlaceARuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin(f"Work{runtime.run_id}", f"PlaceA-{runtime.run_id}")
            runtime.start_neovim(origin)
            subscription = runtime.start_focus_subscription()
            runtime.assert_no_hp_state()
            runtime.submit_hp(origin)
            state = runtime.wait_for_hp_state()
            lineage = runtime.verify_lineage()
            backing = state["run"]["pane_id"]
            origin_pane = origin.pane_id
            runtime.wait_native_ui(backing, origin_pane)
            marker = runtime.send_marker(origin)
            marker_summary = runtime.wait_marker_ui(backing, origin_pane, marker)
            final = runtime.final_capture(origin)
            fence = runtime.fence_and_close_subscription(origin)
            observations = runtime.evaluate_observations(
                origin, marker, marker_summary, final, fence, lineage
            )
            if not observations["all_outcomes_matched"]:
                failed = {
                    stage: value
                    for stage, value in observations["stages"].items()
                    if not value.get("matched")
                }
                raise AssertionError(
                    "PLACE-A operationalized outcomes not all matched: "
                    + json.dumps(failed, indent=2, default=str)
                )
        except BaseException as error:  # preserve primary evidence/cleanup disposition
            primary = error
        finally:
            if subscription is not None:
                try:
                    subscription.close()
                except Exception as error:
                    runtime.log(f"subscription close warning: {error}")
            if runtime is not None:
                try:
                    cleanup = runtime.cleanup()
                except Exception as error:
                    cleanup = {"ok": False, "errors": [f"cleanup raised: {error}"]}
        if primary is not None:
            raise primary
        if cleanup is None or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
