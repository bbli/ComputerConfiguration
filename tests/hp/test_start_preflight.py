"""START-PREFLIGHT: unusable launch prerequisites reject before effects."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.start_preflight_support import StartPreflightRuntime


class TestStartPreflight(unittest.TestCase):
    def test_unusable_launch_prerequisites_rejected_before_effects(self):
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
            runtime = StartPreflightRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"StartPreflightWork{runtime.run_id}",
                f"StartPreflightOrigin-{runtime.run_id}",
            )
            runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            state, baseline = runtime.prepare_baseline(origin)

            results = [
                runtime.invoke_preflight_request(
                    origin, state, baseline, "missing-exe", "missing-exe"
                ),
                runtime.invoke_preflight_request(
                    origin, state, baseline, "unusable-cwd", "unusable-cwd"
                ),
                runtime.invoke_preflight_request(
                    origin, state, baseline, "missing-context", "missing-context"
                ),
                runtime.invoke_preflight_request(
                    origin, state, baseline, "absent-socket", "absent-socket"
                ),
            ]
            runtime.save(
                "start-preflight-outcome-observations.json",
                json.dumps(
                    {
                        "stage1_baseline_established": True,
                        "stage2_preconditions_independently_probed": all(
                            item["checks"]["precondition_probe"] for item in results
                        ),
                        "stage3_rejections_and_shell": all(
                            item["checks"]["hp_diagnostic_stderr"]
                            and item["checks"]["hp_diagnostic_pane"]
                            and item["checks"]["hp_diagnostic_outer"]
                            and item["checks"]["nonzero_status"]
                            and item["checks"]["shell_return_markers_pane_outer"]
                            for item in results
                        ),
                        "stage4_no_creation_or_fallback_or_server_effect": all(
                            item["checked_no_effects"]
                            if "checked_no_effects" in item
                            else all(
                                value
                                for key, value in item["checks"].items()
                                if key
                                in (
                                    "public_post1_preserved",
                                    "public_post2_preserved",
                                    "stable_private_post1_preserved",
                                    "stable_private_post2_preserved",
                                    "hp_processes_post1_preserved",
                                    "hp_processes_post2_preserved",
                                    "fixture_records_post1_preserved",
                                    "fixture_records_post2_preserved",
                                    "decoy_not_invoked",
                                    "sentinel_absent",
                                    "server_identity_post1_preserved",
                                    "server_identity_post2_preserved",
                                    "owned_session_post1_preserved",
                                    "owned_session_post2_preserved",
                                    "absent_socket_absent_post1",
                                    "absent_socket_absent_post2",
                                )
                            )
                            for item in results
                        ),
                        "stage5_existing_work_and_focus_preserved": all(
                            all(
                                item["checks"][key]
                                for key in (
                                    "public_post1_preserved",
                                    "public_post2_preserved",
                                    "a_child_live_post1",
                                    "a_child_live_post2",
                                    "a_supervisor_live_post1",
                                    "a_supervisor_live_post2",
                                    "a_controller_still_absent_post1",
                                    "a_controller_still_absent_post2",
                                )
                            )
                            for item in results
                        ),
                        "results": results,
                        "all_matched": all(item["matched"] for item in results),
                    },
                    indent=2,
                    default=str,
                )
                + "\n",
            )
            if not all(item["matched"] for item in results):
                failed = [
                    {"label": item["label"], "checks": {k: v for k, v in item["checks"].items() if not v}}
                    for item in results
                    if not item["matched"]
                ]
                raise AssertionError(
                    "START-PREFLIGHT outcome mismatch: " + json.dumps(failed, indent=2, default=str)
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
