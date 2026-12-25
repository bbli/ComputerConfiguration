"""NAME-SESSION: sequential session-wide agent names across two origin tabs."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.name_session_support import NameSessionRuntime
from tests.hp.place_a_support import SetupError


class TestNameSession(unittest.TestCase):
    def test_sequential_session_wide_names(self):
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
            runtime = NameSessionRuntime(repo, capture)
            runtime.start_server()
            origin_a = runtime.create_origin(
                f"NameWork{runtime.run_id}", f"NameA-{runtime.run_id}"
            )
            runtime.origins["a"] = origin_a
            origin_b = runtime.create_second_origin(
                origin_a.workspace_id, f"NameB-{runtime.run_id}"
            )
            runtime.start_neovim_tagged(origin_a, "a")
            runtime.start_neovim_tagged(origin_b, "b")

            fresh = runtime.assert_fresh_no_hp()
            origins_summary = runtime.capture_origins_summary(origin_a, origin_b)

            states: dict[str, dict] = {}
            lineages: dict[str, dict] = {}
            maps: dict[str, dict] = {}
            expected = {"a1": "hp-1", "a2": "hp-2", "b1": "hp-3"}
            continuity: dict[str, dict] = {}

            # A1: first real sequential launch from origin A.
            runtime.submit_hp_to(origin_a, "a1")
            states["a1"] = runtime.wait_new_run_state(origin_a, "a1", set())
            P1 = states["a1"]["run"]["pane_id"]
            runtime.wait_native_ui_phase(origin_a, P1, origin_a.pane_id, "a1")
            lineages["a1"] = runtime.collect_lineage_for(
                origin_a, states["a1"], "a1", runtime.callbacks["a"]
            )
            maps["a1"] = runtime.observe_public_map(
                origin_a, states["a1"], "a1", expected["a1"]
            )

            # A2: local detach only prepares the same origin terminal again.
            detach_result = runtime.detach_first_client(origin_a, states["a1"])
            continuity["a1_before_a2"] = runtime.check_continuity(
                states["a1"], lineages["a1"], "a1-before-a2"
            )
            if not continuity["a1_before_a2"].get("all_live"):
                raise SetupError(
                    "original A1 was not live before A2: "
                    + json.dumps(continuity["a1_before_a2"], default=str)
                )
            runtime.submit_hp_to(origin_a, "a2")
            states["a2"] = runtime.wait_new_run_state(
                origin_a, "a2", {states["a1"]["run"]["id"]}
            )
            P2 = states["a2"]["run"]["pane_id"]
            runtime.wait_native_ui_phase(origin_a, P2, origin_a.pane_id, "a2")
            lineages["a2"] = runtime.collect_lineage_for(
                origin_a, states["a2"], "a2", runtime.callbacks["a"]
            )
            maps["a2"] = runtime.observe_public_map(
                origin_a, states["a2"], "a2", expected["a2"]
            )
            continuity["a1_after_a2"] = runtime.check_continuity(
                states["a1"], lineages["a1"], "a1-after-a2"
            )

            # B1: next sequential allocation comes from the distinct origin B.
            runtime.submit_hp_to(origin_b, "b1")
            states["b1"] = runtime.wait_new_run_state(
                origin_b,
                "b1",
                {states["a1"]["run"]["id"], states["a2"]["run"]["id"]},
            )
            P3 = states["b1"]["run"]["pane_id"]
            runtime.wait_native_ui_phase(origin_b, P3, origin_b.pane_id, "b1")
            lineages["b1"] = runtime.collect_lineage_for(
                origin_b, states["b1"], "b1", runtime.callbacks["b"]
            )
            maps["b1"] = runtime.observe_public_map(
                origin_b, states["b1"], "b1", expected["b1"]
            )
            continuity["a1_final"] = runtime.check_continuity(
                states["a1"], lineages["a1"], "a1-final"
            )
            continuity["a2_final"] = runtime.check_continuity(
                states["a2"], lineages["a2"], "a2-final"
            )
            continuity["b1_final"] = runtime.check_continuity(
                states["b1"], lineages["b1"], "b1-final"
            )
            final = runtime.capture_final_aggregate(
                origin_a, origin_b, states, lineages, expected
            )
            observations = runtime.evaluate_name_session(
                origin_a,
                origin_b,
                fresh,
                origins_summary,
                states,
                lineages,
                maps,
                final,
                expected,
                continuity,
                detach_result,
            )
            if not observations.get("all_preconditions_matched"):
                failed = {
                    name: value
                    for name, value in observations["stages"].items()
                    if name in ("Stage 1", "Stage 2", "Stage 3")
                    and not value.get("matched")
                }
                raise SetupError(
                    "NAME-SESSION preconditions not established: "
                    + json.dumps(failed, indent=2, default=str)
                )
            if not observations.get("all_outcomes_matched"):
                failed = observations["stages"]["Stage 4"]
                raise AssertionError(
                    "NAME-SESSION outcomes not all matched: "
                    + json.dumps(failed, indent=2, default=str)
                )
        except BaseException as error:  # preserve primary evidence/cleanup disposition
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
