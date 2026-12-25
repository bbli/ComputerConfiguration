"""CLI-PI: default hp forwards ordered pi argv/cwd and keeps interactive client."""
from __future__ import annotations

import json
import os
import shlex
import unittest
from pathlib import Path

from tests.hp.cli_pi_support import CliPiRuntimeMixin
from tests.hp.place_a_support import PlaceARuntime, SetupError


class CliPiRuntime(CliPiRuntimeMixin, PlaceARuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_cli_pi()
        self._write_cli_identity()

    def _write_identity(self) -> None:
        super()._write_identity()


class BareLiteRuntime(CliPiRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.argsv = []


class ExplicitLiteRuntime(CliPiRuntime):
    def build_hp_command(self) -> str:
        self.save("intended-argv.json", json.dumps(self.argsv, indent=2) + "\n")
        return shlex.join([self.hp_bin, "run", str(self.fixture_lite), "pi", *self.argsv])


class TestCliPi(unittest.TestCase):
    runtime_type = CliPiRuntime

    def test_pi_through_lite_forwards_exact_ordered_argv_and_cwd(self):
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
            runtime = self.runtime_type(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"CliPiWork{runtime.run_id}", f"CliPiOrigin-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            runtime.assert_no_hp_state()
            sub = runtime.start_focus_subscription()
            start_seq = sub.snapshot_seq()
            runtime.submit_hp(origin)
            state = runtime.wait_for_hp_state()
            record = runtime.wait_fixture_record()
            runtime.observe_actual_invocation(origin, record)
            lite = json.loads((runtime.records / f"lite-{record['pid']}.json").read_text(encoding="utf-8"))
            self.assertEqual(lite["argv"], [str(runtime.fixture_lite), "pi", *runtime.argsv])
            self.assertEqual(lite["cwd"], str(runtime.cwd))
            self.assertEqual(lite["pid"], state["ready"]["child"]["pid"])
            self.assertEqual(state["run"]["kind"], "pi")
            runtime.save("lite-handoff-observations.json", json.dumps(lite, indent=2) + "\n")
            P = state["run"]["pane_id"]
            C = origin.pane_id
            ready_marker = f"CLIPI_READY:{runtime.token}:PID={record['pid']}:START={record['start']}"
            ready_summary = runtime.wait_marker_everywhere(P, C, ready_marker, "ready")
            unique_input = f"input-{runtime.run_id}"
            runtime.submit_line(origin, unique_input, "fixture-input")
            echo_marker = f"CLIPI_ECHO:{runtime.token}:{unique_input}"
            echo_summary = runtime.wait_marker_everywhere(P, C, echo_marker, "echo")
            final = runtime.final_capture(origin)
            agents = runtime.socket_call("lite-agent-list", "agent.list", {})["result"]["agents"]
            agent = next(item for item in agents if item["pane_id"] == P)
            self.assertEqual(agent["agent"], "pi")
            self.assertEqual(agent["name"], state["run"]["name"])
            fence = runtime.fence_and_close_subscription(origin)
            runtime.evaluate_stage3(
                origin, record, ready_marker, echo_marker, ready_summary, echo_summary, final, fence, start_seq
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


class TestBareLite(TestCliPi):
    runtime_type = BareLiteRuntime


class TestExplicitLite(TestCliPi):
    runtime_type = ExplicitLiteRuntime
