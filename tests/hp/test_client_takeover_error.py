"""CLIENT-TAKEOVER-ERROR: failed existing-run attach preserves the original agent.

A real old hp client controls existing run A.  A later ordinary `hp attach` from
a sibling pane in the same originating Herdr tab seeks the same A, forwards
real client-control bytes to the real server, and loses delivery of the first
real upstream response.  The requesting client must report failure, restore a
usable terminal, and preserve A without new-launch rollback or automatic retry.
"""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.client_takeover_error_support import ClientTakeoverErrorRuntime
from tests.hp.place_a_support import SetupError


class TestClientTakeoverError(unittest.TestCase):
    def test_failed_existing_takeover_preserves_original_run(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = ClientTakeoverErrorRuntime(repo, capture)
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"TakeoverErrorWork{runtime.run_id}",
                f"TakeoverErrorOrigin-{runtime.run_id}",
            )
            new_origin = runtime.split_sibling_client_pane(origin)
            callback = runtime.start_neovim(origin)
            old_shell_context = runtime.prepare_caller_shell(origin)
            runtime.shell_contexts["old"] = old_shell_context
            runtime.prepare_sibling_env(new_origin)
            runtime.capture_context_process_starts(callback)
            runtime.proxy_info = runtime.start_proxy()
            runtime.assert_no_hp_state()

            runtime.argsv = []
            old_command = runtime.build_hp_command()
            runtime.save("old-hp-submitted-command.txt", old_command + "\n")
            runtime.submit_line(origin, old_command, "old-hp-launch")
            state = runtime.wait_for_hp_state()
            raw = runtime.wait_takeover_startup_record()
            old_startup = runtime.observe_old_startup(origin, raw)
            runtime.old_raw = raw
            runtime.old_state = state
            runtime.old_controller = state["controller"]
            P = state["run"]["pane_id"]
            old_ready_marker = (
                f"CLIENT_TAKEOVER_READY:{runtime.token}:{raw['nonce']}:"
                f"PID={raw['pid']}:START={raw['start']}"
            )
            old_ready = runtime.wait_marker_everywhere(
                P, origin.pane_id, old_ready_marker, "old-ready"
            )
            old_line = f"old-client-input-{runtime.run_id}"
            runtime.submit_line(origin, old_line, "old-client-input")
            old_echo_marker = (
                f"CLIENT_TAKEOVER_ECHO:{runtime.token}:{raw['nonce']}:"
                f"PID={raw['pid']}:START={raw['start']}:{old_line}"
            )
            old_echo = runtime.wait_marker_everywhere(
                P, origin.pane_id, old_echo_marker, "old-echo"
            )
            old_input = runtime.wait_input_record(raw, 1, "old-client")
            runtime.capture_old_process_tree()

            sub = runtime.start_focus_subscription()
            baseline_proxy = runtime.proxy_snapshot()
            runtime.save(
                "pre-takeover-proxy.json",
                json.dumps(baseline_proxy, indent=2, default=str) + "\n",
            )
            proxy_inode = runtime.proxy_inode_check()
            baseline = runtime.capture_public("pre-takeover", origin, new_origin, state, raw)
            baseline_focus = runtime.focus_style(baseline, "pre-takeover")
            baseline_artifacts = runtime.state_artifacts(state, "pre-takeover")
            preconditions = runtime.evaluate_preconditions(
                origin,
                new_origin,
                callback,
                old_startup,
                old_ready,
                old_echo,
                old_input,
                state,
                baseline_proxy,
                proxy_inode,
            )

            # The requesting ordinary attach targets the same existing A through
            # the unchanged proxy.  Forward real request bytes and drop the first
            # real upstream response without synthesizing an error.
            runtime.argsv = ["attach"]
            attach_command = runtime.failed_command()
            runtime.save("existing-attach-submitted-command.txt", attach_command + "\n")
            assert runtime.client_proxy is not None
            runtime.client_proxy.arm()
            runtime.client_proxy.release_control()
            runtime.submit_line(new_origin, attach_command, "existing-attach")
            if not runtime.wait_control_dropped(30.0):
                raise SetupError("transparent client proxy did not record/drop the real new attach response")
            proxy_drop = runtime.client_proxy.snapshot()
            runtime.save(
                "stage3-existing-attach-proxy.json",
                json.dumps(proxy_drop, indent=2, default=str) + "\n",
            )
            returned = runtime.wait_failed_return(new_origin)
            request_events = runtime.client_request_byte_events()
            runtime.save(
                "stage3-request-byte-events.json",
                json.dumps(request_events, indent=2, default=str) + "\n",
            )
            shell_marker = f"HP_TAKEOVER_ERROR_SHELL_OK_{runtime.run_id.upper()}"
            shell_witness = runtime.wait_shell_usable_marker(
                new_origin, shell_marker, "failed-attach-shell"
            )

            post1 = runtime.capture_public("post-error-1", origin, new_origin, state, raw)
            post1_proxy = runtime.proxy_snapshot()
            runtime.save(
                "post-error-1-proxy.json",
                json.dumps(post1_proxy, indent=2, default=str) + "\n",
            )
            post1_focus = runtime.focus_style(post1, "post1")
            post1_artifacts = runtime.state_artifacts(state, "post-error-1")
            time.sleep(1.2)
            post2 = runtime.capture_public("post-error-2", origin, new_origin, state, raw)
            post2_proxy = runtime.proxy_snapshot()
            runtime.save(
                "post-error-2-proxy.json",
                json.dumps(post2_proxy, indent=2, default=str) + "\n",
            )
            post2_focus = runtime.focus_style(post2, "post2")
            post2_artifacts = runtime.state_artifacts(state, "post-error-2")
            old_outcome = runtime.capture_old_client_outcome(
                origin, new_origin, state, "post-error"
            )
            outcomes = runtime.evaluate_failure_and_preservation(
                origin,
                new_origin,
                callback,
                state,
                raw,
                returned,
                proxy_drop,
                request_events,
                shell_witness,
                baseline,
                baseline_focus,
                baseline_artifacts,
                baseline_proxy,
                post1,
                post2,
                post1_focus,
                post2_focus,
                post1_artifacts,
                post2_artifacts,
                post1_proxy,
                post2_proxy,
                old_outcome,
            )
            summary = {
                "preconditions": preconditions,
                "outcomes": outcomes,
                "neovim_callback": callback,
                "capture_dir": str(capture),
                "run_id": runtime.run_id,
            }
            runtime.save(
                "client-takeover-error-summary.json",
                json.dumps(summary, indent=2, default=str) + "\n",
            )
            if not (preconditions.get("matched") and outcomes.get("all_stages_matched")):
                raise AssertionError("CLIENT-TAKEOVER-ERROR preconditions/outcomes not matched")
        except BaseException as error:
            primary = error
        finally:
            if runtime.subscription is not None:
                runtime.subscription.close()
            cleanup = runtime.cleanup()
        if primary is not None:
            raise primary
        if not cleanup or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
