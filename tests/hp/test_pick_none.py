"""PICK-NONE: empty origin association never borrows another tab's same-cwd agent."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.pick_none_support import PickNoneRuntime
from tests.hp.place_a_support import Deadline, SetupError, _live_process


class TestPickNone(unittest.TestCase):
    def test_no_origin_association_does_not_borrow_other_tab_same_cwd(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = PickNoneRuntime(repo, capture)
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime.start_server()
            origin_o = runtime.create_origin_at_cwd(
                f"PickNoneWork{runtime.run_id}", f"PickNoneO-{runtime.run_id}"
            )
            runtime.start_neovim_tagged(origin_o, "o")
            runtime.prepare_pick_none_shell(origin_o, "o")

            origin_o2 = runtime.create_second_origin_at_cwd(
                origin_o.workspace_id, f"PickNoneO2-{runtime.run_id}"
            )
            runtime.start_neovim_tagged(origin_o2, "o2")
            runtime.prepare_pick_none_shell(origin_o2, "o2")

            fresh = runtime.assert_fresh_no_hp()
            origins_summary = runtime.capture_origins_summary(origin_o, origin_o2)
            if origin_o.tab_id == origin_o2.tab_id:
                raise SetupError("origin O and O2 must have distinct tab identities")
            if origin_o.workspace_id != origin_o2.workspace_id:
                raise SetupError("origin O and O2 must share the owned workspace")

            # Launch one real live A from O2 through the actual candidate and
            # controlled offline pi fixture; O has no associated run.
            runtime.submit_role_launch(origin_o2, "a", runtime.alpha_arg)
            state_a = runtime.wait_new_run_state(origin_o2, "a", set())
            records = runtime.wait_fixture_records(1)
            rec_a = runtime.fixture_record_for("A")
            ready = state_a["ready"]
            if (
                rec_a.get("pid") != ready["child"]["pid"]
                or rec_a.get("start") != ready["child"]["start"]
            ):
                raise SetupError("controlled fixture PID/start does not match hp original child")
            if (
                rec_a.get("cwd") != str(runtime.cwd)
                or rec_a.get("stdin_isatty") is not True
                or rec_a.get("stdout_isatty") is not True
                or rec_a.get("stderr_isatty") is not True
                or rec_a.get("input_count") != 0
                or rec_a.get("echoes") != []
                or runtime.alpha_arg not in (rec_a.get("argv") or [])
            ):
                raise SetupError(f"controlled fixture startup facts unexpected: {rec_a}")
            runtime.wait_marker_everywhere(
                state_a["run"]["pane_id"], origin_o2.pane_id, runtime.alpha_marker, "a-ready"
            )

            # Locally detach only A's client while original A remains live.
            detach = runtime.detach_first_client(origin_o2, state_a)
            if _live_process(rec_a["pid"], rec_a["start"]) is not True:
                raise SetupError("A fixture child did not remain live after local detach")
            if (state_a["path"] / "controller.json").exists():
                raise SetupError("A controller file remained after local detach")

            # Focus O for baseline/outer observation and submit attach there.
            runtime.session_command(
                "focus-origin-o", ["tab", "focus", origin_o.tab_id], allow_failure=False
            )
            deadline = Deadline(runtime.MAX_WAIT)
            while deadline.remaining() > 0:
                snap = runtime.snapshot_public("focus-origin-o-check")
                if [
                    snap.get("focused_workspace_id"),
                    snap.get("focused_tab_id"),
                    snap.get("focused_pane_id"),
                ] == [origin_o.workspace_id, origin_o.tab_id, origin_o.pane_id]:
                    break
                deadline.sleep(0.2)
            else:
                raise SetupError("origin O did not become publicly focused for baseline")

            baseline_associations = runtime.run_associations("baseline", origin_o, origin_o2)
            o_count = sum(1 for e in baseline_associations if e.get("origin_tab_id") == origin_o.tab_id)
            o2_matches = [e for e in baseline_associations if e.get("origin_tab_id") == origin_o2.tab_id]
            if o_count != 0 or len(o2_matches) != 1 or len(baseline_associations) != 1:
                raise SetupError(
                    "baseline origin association condition not established: "
                    + json.dumps(baseline_associations, indent=2)
                )
            if o2_matches[0].get("run_id") != state_a["run"]["id"]:
                raise SetupError("O2 association does not name the live A run")

            baseline = runtime.capture_observation("baseline", origin_o, state_a)
            baseline["o_association_count"] = o_count
            baseline["o2_association_count"] = len(o2_matches)
            runtime.save(
                "pick-none-baseline-observation-with-associations.json",
                json.dumps(baseline, indent=2, default=str) + "\n",
            )
            if (
                not baseline["a_child_live"]
                or not baseline["a_supervisor_live"]
                or baseline["a_controller_present"]
                or len(baseline["fixture_records"]) != 1
                or baseline["fixture_record_A"].get("input_count") != 0
                or baseline["fixture_record_A"].get("echoes") != []
                or baseline["decoy_invoked"]
                or baseline["sentinel_exists"]
                or not baseline["helper_live"]
                or not baseline["a_backing_marker_present"]
            ):
                raise SetupError(
                    "existing-run preservation baseline not established: "
                    + json.dumps(baseline, indent=2, default=str)
                )
            runtime.save(
                "stage1-stage2-baseline.json",
                json.dumps(
                    {
                        "origin_O": {
                            "workspace_id": origin_o.workspace_id,
                            "tab_id": origin_o.tab_id,
                            "pane_id": origin_o.pane_id,
                            "terminal_id": origin_o.terminal_id,
                            "label": origin_o.label,
                            "cwd": str(runtime.cwd),
                        },
                        "origin_O2": {
                            "workspace_id": origin_o2.workspace_id,
                            "tab_id": origin_o2.tab_id,
                            "pane_id": origin_o2.pane_id,
                            "terminal_id": origin_o2.terminal_id,
                            "label": origin_o2.label,
                            "cwd": str(runtime.cwd),
                        },
                        "fresh": fresh,
                        "origins_summary": origins_summary,
                        "run_A": state_a["run"],
                        "ready_child_A": ready["child"],
                        "ready_supervisor_A": ready["supervisor"],
                        "fixture_record_A": rec_a,
                        "detach": detach,
                        "associations": baseline_associations,
                        "helper_identity": baseline["helper_identity"],
                    },
                    indent=2,
                    default=str,
                )
                + "\n",
            )

            outcome = runtime.invoke_attach_none(
                origin_o, origin_o2, state_a, baseline, "attach"
            )
            runtime.save(
                "pick-none-outcome-observations.json",
                json.dumps(
                    {
                        "all_preconditions_matched": True,
                        "all_outcomes_matched": bool(outcome.get("matched")),
                        "outcome": outcome,
                    },
                    indent=2,
                    default=str,
                )
                + "\n",
            )
            if not outcome.get("matched"):
                raise AssertionError("PICK-NONE outcomes not matched")
        except BaseException as error:
            primary = error
        finally:
            cleanup = runtime.cleanup()
        if primary is not None:
            raise primary
        if not cleanup or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
