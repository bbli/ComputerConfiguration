"""CLIENT-DETACH: local attachment ending restores shell and preserves agent."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.client_detach_support import ClientDetachRuntime


class TestClientDetach(unittest.TestCase):
    def test_local_detach_returns_shell_and_preserves_agent(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = ClientDetachRuntime(repo, capture)
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"DetachWork{runtime.run_id}", f"DetachOrigin-{runtime.run_id}"
            )
            callback = runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            baseline_tty = runtime.capture_tty_mode(
                origin, runtime.baseline_tty_file, "stage1-tty-baseline"
            )
            context = runtime.capture_original_context(origin)
            prelaunch = runtime.capture_prelaunch_public(origin, "stage1-prelaunch")
            runtime.assert_no_hp_state()

            hp_command = runtime.build_hp_command()
            runtime.save("stage2-submitted-hp-command.txt", hp_command + "\n")
            runtime.log(f"CLIENT-DETACH submit candidate hp command={hp_command}")
            runtime.submit_line(origin, hp_command, "stage2-hp-launch")
            state = runtime.wait_for_hp_state()
            raw = runtime.wait_startup_record()
            startup = runtime.observe_fixture_startup(origin, raw, state)
            runtime.old_controller = state["controller"]
            runtime.old_state = state
            runtime.old_raw = raw

            P = state["run"]["pane_id"]
            ready_marker = (
                f"CLIENT_TAKEOVER_READY:{runtime.token}:{raw['nonce']}:"
                f"PID={raw['pid']}:START={raw['start']}"
            )
            ready = runtime.wait_marker_everywhere(P, origin.pane_id, ready_marker, "stage2-ready")
            old_line = f"old-client-input-{runtime.run_id}"
            runtime.submit_line(origin, old_line, "stage2-old-input")
            old_echo_marker = (
                f"CLIENT_TAKEOVER_ECHO:{runtime.token}:{raw['nonce']}:"
                f"PID={raw['pid']}:START={raw['start']}:{old_line}"
            )
            old_echo = runtime.wait_marker_everywhere(
                P, origin.pane_id, old_echo_marker, "stage2-old-echo"
            )
            old_input = runtime.wait_input_record(raw, 1, "stage2-old-input")
            if old_input.get("line") != old_line:
                raise AssertionError("old fixture input record did not match submitted line")
            local_tree = runtime.validate_local_tree(state, raw)

            baseline = runtime.capture_state(
                "stage2-baseline", origin, state, raw, baseline_tty=baseline_tty
            )
            baseline_focus = runtime.focus_style(baseline, "stage2-baseline")
            preconditions = runtime.evaluate_preconditions(
                origin, callback, state, raw, startup, local_tree, baseline_tty,
                context, prelaunch, baseline, baseline_focus, ready, old_echo, old_input, old_line,
            )

            runtime.submit_local_detach(origin)
            release = runtime.wait_local_release(state)

            marker = f"DETACH_SHELL_OK_{runtime.run_id.upper()}"
            shell_command = runtime.submit_shell_restoration_command(origin, marker)
            shell_restored = runtime.wait_shell_restored(origin, marker, state, raw)

            post1 = runtime.capture_state(
                "stage4-post1", origin, state, raw, baseline_tty=baseline_tty
            )
            post1_focus = runtime.focus_style(post1, "stage4-post1")
            time.sleep(1.2)
            post2 = runtime.capture_state(
                "stage4-post2", origin, state, raw, baseline_tty=baseline_tty
            )
            post2_focus = runtime.focus_style(post2, "stage4-post2")
            outcomes = runtime.evaluate_outcomes(
                origin, state, raw, context, baseline_tty, baseline, baseline_focus,
                release, shell_command, shell_restored, post1, post2,
                post1_focus, post2_focus, old_input, old_line,
            )
            summary = {
                "preconditions": preconditions,
                "outcomes": {
                    "matched": outcomes.get("matched"),
                    "stage_matched": outcomes.get("stage_matched"),
                    "all_stages_matched": outcomes.get("all_stages_matched"),
                },
                "neovim_callback": callback,
                "capture_dir": str(capture),
                "run_id": runtime.run_id,
                "old_line": old_line,
                "shell_marker": marker,
            }
            runtime.save("client-detach-summary.json", json.dumps(summary, indent=2, default=str) + "\n")
            if not (
                preconditions.get("matched")
                and outcomes.get("all_stages_matched")
                and outcomes.get("matched")
            ):
                raise AssertionError("CLIENT-DETACH preconditions/outcomes not matched")
        except BaseException as error:
            primary = error
        finally:
            cleanup = runtime.cleanup()
        if primary is not None:
            raise primary
        if not cleanup or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
