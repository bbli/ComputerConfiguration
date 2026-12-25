"""META-DATA: maintenance-looking option data remains interactive argv."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.meta_data_support import MetaDataRuntime
from tests.hp.place_a_support import SetupError, _live_process


class TestMetaData(unittest.TestCase):
    def test_maintenance_looking_option_data_preserved(self):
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
            runtime = MetaDataRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"MetaDataWork{runtime.run_id}", f"MetaDataOrigin-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            runtime.assert_no_hp_state()
            sub = runtime.start_focus_subscription()
            start_seq = sub.snapshot_seq()
            runtime.submit_hp(origin)
            record = runtime.wait_launch_outcome(origin)
            state = runtime.wait_for_hp_state()
            invocation = runtime.observe_actual_invocation(origin, record)
            P = state["run"]["pane_id"]
            C = origin.pane_id
            ready_marker = (
                f"CLIPI_READY:{runtime.token}:PID={record['pid']}:START={record['start']}"
            )
            ready_summary = runtime.wait_marker_everywhere(
                P, C, ready_marker, "ready"
            )
            unique_input = f"input-{runtime.run_id}"
            runtime.submit_line(origin, unique_input, "fixture-input")
            echo_marker = f"CLIPI_ECHO:{runtime.token}:{unique_input}"
            echo_summary = runtime.wait_marker_everywhere(
                P, C, echo_marker, "echo"
            )
            final = runtime.final_capture(origin)
            fence = runtime.fence_and_close_subscription(origin)
            placement = runtime.evaluate_stage3(
                origin,
                record,
                ready_marker,
                echo_marker,
                ready_summary,
                echo_summary,
                final,
                fence,
                start_seq,
            )
            runtime.save(
                "meta-data-outcome-observations.json",
                json.dumps(
                    {
                        "intended_argv": runtime.argsv,
                        "actual_argv": invocation.get("record_argv"),
                        "actual_cmdline": invocation.get("proc_cmdline"),
                        "fixture_started_without_rejection": True,
                        "exact_forwarding": invocation.get("matched") is True,
                        "placement_attachment": placement,
                        "child_live": _live_process(record["pid"], str(record["start"])),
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
