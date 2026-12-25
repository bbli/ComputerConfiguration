"""CLI-HELP: hp help prints wrapper usage without launching or mutating anything."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.cli_help_support import HelpRuntime
from tests.hp.place_a_support import SetupError


class TestCliHelp(unittest.TestCase):
    def test_help_prints_usage_without_effects(self):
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
            runtime = HelpRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"HelpWork{runtime.run_id}", f"HelpOrigin-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            baseline = runtime.prepare_baseline(origin)
            submission = runtime.submit_help(origin)
            help_result = runtime.wait_help_result(origin)
            post1 = runtime.observe_post("post-1", origin, baseline)
            time.sleep(1.1)
            post2 = runtime.observe_post("post-2", origin, baseline)
            observations = runtime.evaluate(
                origin, baseline, submission, help_result, post1, post2
            )
            if not observations.get("all_preconditions_matched"):
                raise SetupError(
                    "CLI-HELP preconditions not established: "
                    + json.dumps(observations["stages"]["Stage 1"], indent=2, default=str)
                )
            if not observations.get("all_outcomes_matched"):
                raise AssertionError(
                    "CLI-HELP outcomes not all matched: "
                    + json.dumps(
                        {k: v for k, v in observations["stages"].items() if k != "Stage 1"},
                        indent=2,
                        default=str,
                    )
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
