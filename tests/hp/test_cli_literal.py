"""CLI-LITERAL: wrapper escape `hp -- attach` launches a new default-pi run."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.cli_literal_support import CliLiteralRuntimeMixin
from tests.hp.launch_repeat_support import LaunchRepeatRuntime
from tests.hp.place_a_support import SetupError


class CliLiteralRuntime(CliLiteralRuntimeMixin, LaunchRepeatRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_cli_pi()
        self._write_cli_identity()

    def _write_identity(self) -> None:
        super()._write_identity()


class TestCliLiteral(unittest.TestCase):
    def test_escape_attach_word_launches_new_pi(self):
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
            runtime = CliLiteralRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"CliLiteralWork{runtime.run_id}", f"CliLiteralOrigin-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            runtime.assert_no_hp_state()
            sub = runtime.start_focus_subscription()
            start_seq = sub.snapshot_seq()

            # Existing live control run A through the same controlled default pi.
            runtime.submit_hp(origin)
            state_a = runtime.wait_for_hp_state()
            child_a = int(state_a["ready"]["child"]["pid"])
            record_a = runtime.wait_record_for_pid(child_a, "a")
            facts_a = runtime.observe_fixture_invocation(
                origin, state_a, record_a, runtime.argsv, "a"
            )
            pane_a = state_a["run"]["pane_id"]
            ready_a_marker = (
                f"CLIPI_READY:{runtime.token}:PID={record_a['pid']}:START={record_a['start']}"
            )
            runtime.wait_marker_everywhere(
                pane_a, origin.pane_id, ready_a_marker, "a-ready"
            )
            runtime.capture_run_public(state_a, "a-before-detach")

            # Local detach frees the terminal while A remains live and discoverable.
            detach_result = runtime.detach_first_client(origin, state_a)
            a_after_detach = runtime.assert_control_a(
                origin, state_a, record_a, "a-after-detach"
            )
            runtime.log(
                f"control A ready run={state_a['run']['id']} pane={pane_a} "
                f"child={record_a['pid']}/{record_a['start']} detached_shell=yes"
            )

            # Exact escape invocation; must launch NEW B rather than attach to A.
            runtime.submit_literal(origin)
            state_b = runtime.wait_for_second_hp_state(state_a["run"]["id"])
            runtime.hp_state = state_b
            child_b = int(state_b["ready"]["child"]["pid"])
            record_b = runtime.wait_record_for_pid(child_b, "b")
            facts_b = runtime.observe_fixture_invocation(
                origin, state_b, record_b, runtime.literal_args, "b"
            )
            pane_b = state_b["run"]["pane_id"]
            ready_b_marker = (
                f"CLIPI_READY:{runtime.token}:PID={record_b['pid']}:START={record_b['start']}"
            )
            ready_b_summary = runtime.wait_marker_everywhere(
                pane_b, origin.pane_id, ready_b_marker, "b-ready"
            )
            unique_input = f"input-{runtime.run_id}"
            runtime.submit_line(origin, unique_input, "b-fixture-input")
            echo_marker = f"CLIPI_ECHO:{runtime.token}:{unique_input}"
            echo_summary = runtime.wait_marker_everywhere(
                pane_b, origin.pane_id, echo_marker, "b-echo"
            )
            final = runtime.final_capture(origin)
            a_after_b = runtime.assert_control_a(
                origin, state_a, record_a, "a-after-b"
            )
            fence = runtime.fence_and_close_subscription(origin)
            stage3 = runtime.evaluate_stage3(
                origin,
                record_b,
                ready_b_marker,
                echo_marker,
                ready_b_summary,
                echo_summary,
                final,
                fence,
                start_seq,
            )
            observations = runtime.evaluate_literal(
                origin,
                state_a,
                record_a,
                facts_a,
                detach_result,
                a_after_detach,
                state_b,
                record_b,
                facts_b,
                a_after_b,
                stage3,
            )
            if not observations.get("all_checks_matched"):
                raise AssertionError("CLI-LITERAL checks did not match")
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
