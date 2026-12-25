"""ORDER-EDITOR-GONE: helper ordering survives owning Neovim exit."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.order_editor_gone_support import OrderEditorGoneRuntime


class TestOrderEditorGone(unittest.TestCase):
    def test_ordering_after_editor_exit(self):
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
            runtime = OrderEditorGoneRuntime(repo, capture)
            runtime.start_server()

            # Stage 1 setup: real clean Neovim Terminal-mode owning origin
            # Editor at prepared cwd; no ordinary shell substitute.
            E = runtime.create_origin_at_cwd(f"OegWork{runtime.run_id}", "Editor")
            runtime.origins["e"] = E
            runtime.start_neovim(E)
            runtime.prepare_order_shell(E, "e")
            runtime.assert_fresh_no_hp()

            # Launch one real candidate run A from the editor's terminal.
            runtime.submit_role_launch(E, "a-launch", runtime.alpha_arg)
            state_a = runtime.wait_new_run_state(E, "a-launch", set())
            rec_a = runtime.wait_fixture_role_record("A", state_a)
            runtime.wait_pane_text("order-editor-gone-a-backing-marker", state_a["run"]["pane_id"], runtime.alpha_marker)

            # Keep a positively identified live Neovim/job identity before exit.
            runtime.record_neovim_before_exit("order-editor-gone-before-exit")

            # Local detach is setup only: the run remains live/associated.
            detach_a = runtime.detach_order_client(E, state_a, "order-editor-gone-detach")
            marker_pre_exit = detach_a["shell_marker"]

            # Stage 2: the owning Neovim process really exits while the Herdr
            # server, backing agent A and independent helper remain live. The
            # origin pane returns to its ordinary usable shell.
            nvim_exit = runtime.exit_owning_neovim(E, "order-editor-gone-exit")
            marker_e = nvim_exit["shell_marker"]

            # Baseline after editor exit, before Logs: Editor then A.
            baseline_after = time.time()
            baseline = runtime.capture_baseline_single(
                E, state_a, rec_a, marker_e, baseline_after, nvim_exit
            )

            # Stage 3: real ordinary Logs creation through public Herdr, with
            # no new hp invocation and no test-side tab.move.
            logs = runtime.create_logs(E, "order-editor-gone-logs")

            # Stages 4/5: independent helper ordering, preservation, focus.
            runtime.settle_and_observe_single(E, state_a, rec_a, marker_e, logs, baseline)
            runtime.save(
                "order-editor-gone-test-summary.json",
                json.dumps(
                    {
                        "test": "tests.hp.test_order_editor_gone.TestOrderEditorGone.test_ordering_after_editor_exit",
                        "marker_pre_exit": marker_pre_exit,
                        "baseline_order": baseline["ordered_ids"],
                        "initial_logs_order": logs["immediate_order"],
                        "logs_tab": logs["tab_id"],
                        "nvim_pid": nvim_exit.get("nvim_pid"),
                        "nvim_absent": nvim_exit.get("nvim_absent"),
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
            raise AssertionError(f"owned owned named-session cleanup incomplete: {cleanup}")
