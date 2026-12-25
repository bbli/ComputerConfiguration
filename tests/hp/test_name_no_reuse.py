"""NAME-NO-REUSE: hp-1 exits while attached; next sequential allocation is hp-4."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.name_no_reuse_support import NameNoReuseRuntime
from tests.hp.place_a_support import SetupError


class TestNameNoReuse(unittest.TestCase):
    def test_next_name_after_exit_is_hp_4(self):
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
            runtime = NameNoReuseRuntime(repo, capture)
            runtime.start_server()
            origin_a = runtime.create_origin(
                f"NoReuseWork{runtime.run_id}", f"NoReuseA-{runtime.run_id}"
            )
            runtime.origins["a"] = origin_a
            origin_b = runtime.create_second_origin(
                origin_a.workspace_id, f"NoReuseB-{runtime.run_id}"
            )
            runtime.start_neovim_tagged(origin_a, "a")
            runtime.start_neovim_tagged(origin_b, "b")
            fresh = runtime.assert_fresh_no_hp()
            origins_summary = runtime.capture_origins_summary(origin_a, origin_b)

            states: dict[str, dict] = {}
            lineages: dict[str, dict] = {}
            maps: dict[str, dict] = {}
            expected = {"a1": "hp-1", "b2": "hp-2", "b3": "hp-3", "a4": "hp-4"}
            continuity: dict[str, dict] = {}

            # hp-1 from origin A; keep its client attached from here onward.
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
            continuity["a1_attached_after_launch"] = runtime.attached_client_witness(
                states["a1"], "a1-attached-after-launch"
            )

            # hp-2 from distinct origin B while hp-1 remains attached in A.
            runtime.submit_hp_to(origin_b, "b2")
            states["b2"] = runtime.wait_new_run_state(
                origin_b, "b2", {states["a1"]["run"]["id"]}
            )
            P2 = states["b2"]["run"]["pane_id"]
            runtime.wait_native_ui_phase(origin_b, P2, origin_b.pane_id, "b2")
            lineages["b2"] = runtime.collect_lineage_for(
                origin_b, states["b2"], "b2", runtime.callbacks["b"]
            )
            maps["b2"] = runtime.observe_public_map(
                origin_b, states["b2"], "b2", expected["b2"]
            )
            continuity["a1_attached_after_b2"] = runtime.attached_client_witness(
                states["a1"], "a1-attached-after-b2"
            )
            continuity["a1_after_b2"] = runtime.check_continuity(
                states["a1"], lineages["a1"], "a1-after-b2"
            )
            if not continuity["a1_after_b2"].get("all_live"):
                raise SetupError("hp-1 did not remain live while hp-2 launched")

            # Local detach only frees origin B for hp-3; hp-1 stays attached.
            detach_result = runtime.detach_first_client(origin_b, states["b2"])
            continuity["a1_attached_after_b2_detach"] = runtime.attached_client_witness(
                states["a1"], "a1-attached-after-b2-detach"
            )

            runtime.submit_hp_to(origin_b, "b3")
            states["b3"] = runtime.wait_new_run_state(
                origin_b,
                "b3",
                {states["a1"]["run"]["id"], states["b2"]["run"]["id"]},
            )
            P3 = states["b3"]["run"]["pane_id"]
            runtime.wait_native_ui_phase(origin_b, P3, origin_b.pane_id, "b3")
            lineages["b3"] = runtime.collect_lineage_for(
                origin_b, states["b3"], "b3", runtime.callbacks["b"]
            )
            maps["b3"] = runtime.observe_public_map(
                origin_b, states["b3"], "b3", expected["b3"]
            )
            continuity["a1_attached_before_exit"] = runtime.attached_client_witness(
                states["a1"], "a1-attached-before-exit"
            )
            continuity["a1_before_exit"] = runtime.check_continuity(
                states["a1"], lineages["a1"], "a1-before-exit"
            )
            continuity["b2_before_exit"] = runtime.check_continuity(
                states["b2"], lineages["b2"], "b2-before-exit"
            )
            continuity["b3_before_exit"] = runtime.check_continuity(
                states["b3"], lineages["b3"], "b3-before-exit"
            )
            continuity["map_a4"] = {}
            if not all(
                continuity[key].get("all_live")
                for key in ("a1_before_exit", "b2_before_exit", "b3_before_exit")
            ):
                raise SetupError("initial three live runs were not all present before hp-1 exit")

            # Real exit through hp-1's still-attached terminal; never detach hp-1.
            release = runtime.trigger_attached_exit_and_release(
                origin_a,
                origin_b,
                states["a1"],
                lineages["a1"],
                states["b2"],
                lineages["b2"],
                states["b3"],
                lineages["b3"],
            )
            if not release.get("settled"):
                raise SetupError(
                    "hp-1 actual exit/public release did not establish: "
                    + json.dumps(release.get("last"), default=str)
                )

            # Exactly the next successful launch from freed origin A; expect hp-4.
            runtime.submit_hp_to(origin_a, "a4")
            states["a4"] = runtime.wait_new_run_state(
                origin_a,
                "a4",
                {
                    states["a1"]["run"]["id"],
                    states["b2"]["run"]["id"],
                    states["b3"]["run"]["id"],
                },
            )
            P4 = states["a4"]["run"]["pane_id"]
            runtime.wait_native_ui_phase(origin_a, P4, origin_a.pane_id, "a4")
            lineages["a4"] = runtime.collect_lineage_for(
                origin_a, states["a4"], "a4", runtime.callbacks["a"]
            )
            maps["a4"] = runtime.observe_public_map(
                origin_a, states["a4"], "a4", expected["a4"]
            )
            final = runtime.capture_no_reuse_final(
                origin_a, origin_b, states, lineages, expected, release
            )
            observations = runtime.evaluate_no_reuse(
                origin_a,
                origin_b,
                fresh,
                origins_summary,
                states,
                lineages,
                maps,
                detach_result,
                release,
                final,
                expected,
                continuity,
            )
            if not observations.get("all_preconditions_matched"):
                failed = {
                    name: value
                    for name, value in observations["stages"].items()
                    if name in ("Stage 1", "Stage 2", "Stage 3", "Stage 4")
                    and not value.get("matched")
                }
                raise SetupError(
                    "NAME-NO-REUSE preconditions not established: "
                    + json.dumps(failed, indent=2, default=str)
                )
            if not observations.get("all_outcomes_matched"):
                raise AssertionError(
                    "NAME-NO-REUSE outcome not matched: "
                    + json.dumps(observations["stages"]["Stage 5"], indent=2, default=str)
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
