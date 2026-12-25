"""DEFAULT-NATIVE: explicit hp run pi invokes native pi with empty argv."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.default_native_support import DefaultNativeRuntimeMixin
from tests.hp.place_a_support import PlaceARuntime


class DefaultNativeRuntime(DefaultNativeRuntimeMixin, PlaceARuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_cli_pi()
        self._write_cli_identity()

    def _write_identity(self) -> None:
        super()._write_identity()


class TestDefaultNative(unittest.TestCase):
    def test_explicit_native_pi_with_empty_argv(self):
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
            runtime = DefaultNativeRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"DefaultNativeWork{runtime.run_id}",
                f"DefaultNativeOrigin-{runtime.run_id}",
            )
            runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            runtime.assert_no_hp_state()

            source_before = runtime.repo_source_snapshot()
            runtime.save("default-native-repo-source-before.json", json.dumps(source_before, indent=2) + "\n")
            config_before = runtime.native_config_snapshot()
            runtime.save("native-config-before.json", json.dumps(config_before, indent=2) + "\n")

            sub = runtime.start_focus_subscription()
            start_seq = sub.snapshot_seq()
            command = runtime.submit_hp(origin)
            intended = json.loads((runtime.out / "intended-argv.json").read_text(encoding="utf-8"))
            if intended != []:
                raise AssertionError(f"intended agent argv was not empty: {intended!r}")

            state = runtime.wait_for_hp_state()
            record = runtime.wait_fixture_record()
            runtime.observe_actual_invocation(origin, record)
            runtime.verify_child_process_binding(origin, record)
            self.assertFalse(list(runtime.records.glob("lite-*.json")), "native pi must bypass Lite")

            config_after = runtime.native_config_snapshot()
            runtime.save("native-config-after.json", json.dumps(config_after, indent=2) + "\n")
            config_comparison = runtime.compare_native_config(config_before, config_after)
            source_after = runtime.repo_source_snapshot()
            runtime.save("default-native-repo-source-after.json", json.dumps(source_after, indent=2) + "\n")
            source_comparison = runtime.compare_repo_source(source_before, source_after)

            P = state["run"]["pane_id"]
            C = origin.pane_id
            ready_marker = f"DEFAULTNATIVE_READY:{runtime.token}:PID={record['pid']}:START={record['start']}"
            ready_summary = runtime.wait_marker_everywhere(P, C, ready_marker, "ready")
            unique_input = f"input-{runtime.run_id}"
            runtime.submit_line(origin, unique_input, "fixture-input")
            echo_marker = f"DEFAULTNATIVE_ECHO:{runtime.token}:{unique_input}"
            echo_summary = runtime.wait_marker_everywhere(P, C, echo_marker, "echo")
            final = runtime.final_capture(origin)
            fence = runtime.fence_and_close_subscription(origin)
            stage3 = runtime.evaluate_stage3(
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
                "default-native-outcome-observations.json",
                json.dumps(
                    {
                        "scenario": "DEFAULT-NATIVE",
                        "submitted_command": command,
                        "intended_agent_argv": intended,
                        "fixture_record": record,
                        "config_comparison_matched": config_comparison["matched"],
                        "repo_source_comparison_matched": source_comparison["matched"],
                        "stage3_matched": stage3["matched"],
                    },
                    indent=2,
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
