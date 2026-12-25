"""ENV-UNSET: absent caller variable stays absent in new hp agent."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.env_unset_support import EnvUnsetRuntimeMixin
from tests.hp.place_a_support import PlaceARuntime


class EnvUnsetRuntime(EnvUnsetRuntimeMixin, PlaceARuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_env_unset()
        self._write_env_unset_identity()

    def _write_identity(self) -> None:
        super()._write_identity()


class TestEnvUnset(unittest.TestCase):
    def test_absent_caller_variable_is_not_resurrected(self):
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
            runtime = EnvUnsetRuntime(repo, capture)
            stale = runtime.save_server_stale_baseline()
            runtime.start_server()
            owned_server_env = runtime.observe_owned_server_environment()
            origin = runtime.create_origin_at_cwd(
                f"EnvUnsetWork{runtime.run_id}",
                f"EnvUnsetOrigin-{runtime.run_id}",
            )
            runtime.start_neovim(origin)
            caller_context = runtime.prepare_env_unset_shell(origin)
            runtime.assert_no_hp_state()

            runtime.submit_hp(origin)
            state = runtime.wait_for_hp_state()
            redacted = runtime.wait_env_fixture_record()
            invocation = runtime.observe_env_invocation(origin, redacted)

            P = state["run"]["pane_id"]
            C = origin.pane_id
            runtime._ready_marker = f"ENVUNSET_READY:{runtime.token}:PID={redacted['pid']}:START={redacted['start']}"
            ready_summary = runtime.wait_marker_everywhere(P, C, runtime._ready_marker, "ready")
            unique_input = f"input-{runtime.run_id}"
            runtime.submit_line(origin, unique_input, "fixture-input")
            runtime._echo_marker = f"ENVUNSET_ECHO:{runtime.token}:{unique_input}"
            echo_summary = runtime.wait_marker_everywhere(P, C, runtime._echo_marker, "echo")
            final = runtime.final_capture(origin)
            stage4 = runtime.evaluate_stage4(origin, ready_summary, echo_summary, final)

            summary = {
                "scenario": "ENV-UNSET",
                "stage1_server_stale_sha256": stale["server_stale_sha256"],
                "stage1_owned_server_process_count": len(owned_server_env.get("owned_herdr_processes", [])),
                "stage1_caller_absent": caller_context["k_genuinely_absent"],
                "stage1_empty_string_distinguished": caller_context["empty_string_distinguished"],
                "stage2_child_pid": redacted.get("pid"),
                "stage2_child_start": redacted.get("start"),
                "stage3_k_absent": not invocation["k_present"] and not invocation["k_empty_string"],
                "stage3_invocation_matched": invocation["matched"],
                "stage4_interactive_path_matched": stage4["matched"],
            }
            runtime.save("env-unset-outcome-observations.json", json.dumps(summary, indent=2) + "\n")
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
