"""ENV-CALLER: caller application environment reaches new agent without exposure."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.env_caller_support import EnvCallerRuntimeMixin
from tests.hp.place_a_support import PlaceARuntime, SetupError


class EnvCallerRuntime(EnvCallerRuntimeMixin, PlaceARuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_env_caller()
        self._write_env_identity()

    def _write_identity(self) -> None:
        super()._write_identity()


class TestEnvCaller(unittest.TestCase):
    def test_caller_environment_reaches_new_agent_without_secret_exposure(self):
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
            runtime = EnvCallerRuntime(repo, capture)
            stale = runtime.save_server_stale_baseline()
            runtime.start_server()
            owned_server_env = runtime.observe_owned_server_environment()
            origin = runtime.create_origin_at_cwd(
                f"EnvCallerWork{runtime.run_id}",
                f"EnvCallerOrigin-{runtime.run_id}",
            )
            runtime.start_neovim(origin)
            caller_env = runtime.prepare_env_caller_shell(origin)
            runtime.assert_no_hp_state()

            runtime.submit_hp(origin)
            state = runtime.wait_for_hp_state()
            redacted = runtime.wait_env_fixture_record()
            env_invocation = runtime.observe_env_invocation(origin, redacted)

            P = state["run"]["pane_id"]
            C = origin.pane_id
            runtime._ready_marker = f"ENVCALLER_READY:{runtime.token}:PID={redacted['pid']}:START={redacted['start']}"
            ready_summary = runtime.wait_marker_everywhere(P, C, runtime._ready_marker, "ready")
            unique_input = f"input-{runtime.run_id}"
            runtime.submit_line(origin, unique_input, "fixture-input")
            runtime._echo_marker = f"ENVCALLER_ECHO:{runtime.token}:{unique_input}"
            echo_summary = runtime.wait_marker_everywhere(P, C, runtime._echo_marker, "echo")
            final = runtime.final_capture(origin)
            nonexposure = runtime.check_nonexposure(final)
            stage5 = runtime.evaluate_stage5(origin, ready_summary, echo_summary, final)

            summary = {
                "scenario": "ENV-CALLER",
                "stage1_caller_env_matched": all([
                    caller_env["caller_values_match"],
                    caller_env["caller_path_matches"],
                    caller_env["distinct_from_server"],
                ]),
                "server_stale_distinct": all(stale["caller_distinct"].values()),
                "owned_server_environ_process_count": len(owned_server_env.get("owned_herdr_processes", [])),
                "stage3_env_invocation_matched": env_invocation["matched"],
                "stage4_non_exposure_matched": nonexposure["matched"],
                "stage5_interactive_path_matched": stage5["matched"],
            }
            runtime.save("env-caller-outcome-observations.json", json.dumps(summary, indent=2) + "\n")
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
