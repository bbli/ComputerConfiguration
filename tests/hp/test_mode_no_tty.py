"""MODE-NO-TTY: launch/attach from streams reject before effects while A survives."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.mode_no_tty_support import ModeNoTtyRuntime
from tests.hp.place_a_support import SetupError


class TestModeNoTty(unittest.TestCase):
    def test_non_tty_launch_and_attach_rejected_before_effects(self):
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
            runtime = ModeNoTtyRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"ModeNoTtyWork{runtime.run_id}", f"ModeNoTtyOrigin-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            runtime.assert_no_hp_state()
            tty_context = runtime.establish_shell_tty_context(origin)

            # Stage 2: establish one real existing run A through controlled pi.
            runtime.submit_hp(origin)
            state = runtime.wait_for_hp_state()
            record = runtime.wait_fixture_record()
            P = state["run"]["pane_id"]
            C = origin.pane_id
            ready_marker = (
                f"CLIPI_READY:{runtime.token}:PID={record['pid']}:START={record['start']}"
            )
            runtime.wait_marker_everywhere(P, C, ready_marker, "a-ready")
            ready = state["ready"]
            if (
                record["pid"] != ready["child"]["pid"]
                or record["start"] != ready["child"]["start"]
            ):
                raise SetupError("controlled fixture startup identity does not match hp original child")

            # Locally detach only A's client; original run remains live.
            detach = runtime.detach_first_client(origin, state)
            baseline = runtime.capture_observation("baseline", origin, state)
            if (
                not baseline["a_child_live"]
                or not baseline["a_supervisor_live"]
                or baseline["a_controller_present"]
                or len(baseline["fixture_records"]) != 1
                or baseline["decoy_invoked"]
                or baseline["sentinel_exists"]
            ):
                raise SetupError(
                    "existing-run preservation baseline not established: "
                    + json.dumps(baseline, indent=2, default=str)
                )
            runtime.save(
                "stage2-baseline.json",
                json.dumps(
                    {
                        "origin": {
                            "workspace_id": origin.workspace_id,
                            "tab_id": origin.tab_id,
                            "pane_id": origin.pane_id,
                            "terminal_id": origin.terminal_id,
                            "label": origin.label,
                        },
                        "run": state["run"],
                        "ready_child": ready["child"],
                        "ready_supervisor": ready["supervisor"],
                        "detach": detach,
                        "fixture_record": record,
                        "shell_tty_context": tty_context,
                        "baseline_checks": {
                            "a_child_live": baseline["a_child_live"],
                            "a_supervisor_live": baseline["a_supervisor_live"],
                            "a_controller_present": baseline["a_controller_present"],
                            "fixture_record_count": len(baseline["fixture_records"]),
                            "decoy_invoked": baseline["decoy_invoked"],
                            "sentinel_exists": baseline["sentinel_exists"],
                        },
                    },
                    indent=2,
                    default=str,
                )
                + "\n",
            )

            # Stage 3: stdin pipe launch and stdout redirect launch independently reject.
            pipe_launch = runtime.invoke_non_tty(
                origin, state, baseline, "pipe_launch", "pipe-launch"
            )
            redirect_launch = runtime.invoke_non_tty(
                origin, state, baseline, "redirect_launch", "redirect-launch"
            )

            # Stage 4: piped hp attach separately rejects without attaching A.
            pipe_attach = runtime.invoke_non_tty(
                origin, state, baseline, "pipe_attach", "pipe-attach"
            )
            all_results = [pipe_launch, redirect_launch, pipe_attach]
            runtime.save(
                "mode-no-tty-outcome-observations.json",
                json.dumps(
                    {
                        "stage1": {
                            "origin_established": True,
                            "shell_tty_context": tty_context,
                        },
                        "stage2": {"baseline_established": True},
                        "stage3": [pipe_launch, redirect_launch],
                        "stage4": pipe_attach,
                        "all_preconditions_matched": True,
                        "all_outcomes_matched": all(item["matched"] for item in all_results),
                    },
                    indent=2,
                    default=str,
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
