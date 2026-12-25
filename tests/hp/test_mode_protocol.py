"""MODE-PROTOCOL: json/rpc modes are rejected before effects while A survives."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.mode_protocol_support import ModeProtocolRuntime
from tests.hp.place_a_support import SetupError


class TestModeProtocol(unittest.TestCase):
    def test_protocol_modes_rejected_before_effects(self):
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
            runtime = ModeProtocolRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"ModeProtocolWork{runtime.run_id}",
                f"ModeProtocolOrigin-{runtime.run_id}",
            )
            runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            runtime.assert_no_hp_state()

            # Stage 2: establish one real existing run A through default pi.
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
                raise SetupError(
                    "controlled fixture startup identity does not match hp original child"
                )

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

            # Stage 3: exact --mode json request rejected; A/topology survive.
            json_result = runtime.invoke_protocol_rejection(
                origin,
                state,
                baseline,
                ["--mode", "json", f"mode-protocol json prompt {runtime.run_id}"],
                "json",
            )

            # Stage 4: exact --mode rpc request rejected; A/topology survive.
            rpc_result = runtime.invoke_protocol_rejection(
                origin,
                state,
                baseline,
                ["--mode", "rpc", f"mode-protocol rpc prompt {runtime.run_id}"],
                "rpc",
            )

            # Stage 5: explicit pi executable selected through hp run --mode rpc.
            explicit_result = runtime.invoke_protocol_rejection(
                origin,
                state,
                baseline,
                [
                    "run",
                    str(runtime.fixture_pi),
                    "--mode",
                    "rpc",
                    f"mode-protocol explicit rpc prompt {runtime.run_id}",
                ],
                "explicit",
            )
            runtime.save(
                "mode-protocol-outcome-observations.json",
                json.dumps(
                    {
                        "stage1": {"origin_established": True},
                        "stage2": {"baseline_established": True},
                        "stage3_json": json_result,
                        "stage4_rpc": rpc_result,
                        "stage5_explicit_pi_rpc": explicit_result,
                        "all_preconditions_matched": True,
                        "all_outcomes_matched": bool(
                            json_result["matched"]
                            and rpc_result["matched"]
                            and explicit_result["matched"]
                        ),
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
