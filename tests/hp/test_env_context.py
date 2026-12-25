"""ENV-CONTEXT: child gets actual backing runtime identity and removes caller reserved context."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.env_context_support import EnvContextRuntimeMixin
from tests.hp.place_a_support import PlaceARuntime, SetupError


class EnvContextRuntime(EnvContextRuntimeMixin, PlaceARuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_env_context()
        self._write_env_context_identity()

    def _write_identity(self) -> None:
        super()._write_identity()


class TestEnvContext(unittest.TestCase):
    def test_child_gets_backing_runtime_context(self):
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
            runtime = EnvContextRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"EnvContextWork{runtime.run_id}",
                f"EnvContextOrigin-{runtime.run_id}",
            )
            runtime.start_neovim(origin)
            caller = runtime.prepare_env_context_shell(origin)
            runtime.assert_no_hp_state()

            runtime.submit_hp(origin)
            state = runtime.wait_for_hp_state()
            redacted = runtime.wait_env_context_record()
            raw = runtime.raw_fixture_record
            invocation = runtime.evaluate_proc_witness(origin, state, raw, redacted)
            identity = runtime.evaluate_runtime_identity(origin, state, raw)
            terminal = runtime.evaluate_terminal_context(origin, state, raw)
            reserved = runtime.evaluate_reserved_absence(raw)

            P = state["run"]["pane_id"]
            C = origin.pane_id
            runtime._ready_marker = f"ENVCONTEXT_READY:{runtime.token}:PID={redacted['pid']}:START={redacted['start']}"
            ready_summary = runtime.wait_marker_everywhere(P, C, runtime._ready_marker, "ready")
            unique_input = f"input-{runtime.run_id}"
            runtime.submit_line(origin, unique_input, "fixture-input")
            runtime._echo_marker = f"ENVCONTEXT_ECHO:{runtime.token}:{unique_input}"
            echo_summary = runtime.wait_marker_everywhere(P, C, runtime._echo_marker, "echo")
            receipt = runtime.wait_echo_receipt(int(redacted["pid"]), str(redacted["start"]), unique_input)
            final = runtime.final_capture(origin)
            interactive = runtime.evaluate_interactive_path(
                origin, state, ready_summary, echo_summary, final, receipt
            )

            summary = {
                "scenario": "ENV-CONTEXT",
                "stage1_caller_context_matched": True,
                "stage2_actual_invocation_matched": bool(invocation),
                "stage3_runtime_identity_matched": identity["matched"],
                "stage4_terminal_context_matched": terminal["matched"],
                "stage5_reserved_absence_matched": reserved["matched"],
                "stage6_interactive_path_matched": interactive["matched"],
                "caller_origin_ids": caller["origin_public_ids"],
                "backing_expected_ids": identity["expected_backing_ids"],
            }
            runtime.save("env-context-outcome-observations.json", json.dumps(summary, indent=2) + "\n")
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
