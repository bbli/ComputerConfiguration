"""CLIENT-OUTER-LEAVE: native outer UI detach retains the local hp attachment."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.client_outer_leave_support import ClientOuterLeaveRuntime
from tests.hp.place_a_support import SetupError


class TestClientOuterLeave(unittest.TestCase):
    def test_outer_departure_preserves_existing_local_attachment(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = ClientOuterLeaveRuntime(repo, capture)
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime.start_server()
            binding = runtime.read_effective_detach_binding()
            origin = runtime.create_origin_at_cwd(
                f"OuterLeaveWork{runtime.run_id}",
                f"OuterOrigin-{runtime.run_id}",
            )
            callback = runtime.start_neovim(origin)
            runtime.record_original_outer()
            runtime.prepare_e1_shell(origin)
            runtime.capture_context_process_starts(callback)
            runtime.assert_no_hp_state()

            old_command = runtime.build_hp_command()
            runtime.save("old-hp-submitted-command.txt", old_command + "\n")
            runtime.submit_line(origin, old_command, "old-hp-launch")
            state = runtime.wait_for_hp_state()
            raw = runtime.wait_startup_record()
            startup = runtime.observe_old_startup(origin, raw)
            runtime.old_raw = raw
            runtime.old_state = state
            runtime.old_controller = state["controller"]
            P = state["run"]["pane_id"]
            old_ready_marker = (
                f"CLIENT_TAKEOVER_READY:{runtime.token}:{raw['nonce']}:"
                f"PID={raw['pid']}:START={raw['start']}"
            )
            old_ready = runtime.wait_marker_everywhere(
                P, origin.pane_id, old_ready_marker, "stage1-ready"
            )
            old_line = f"outer-leave-old-{runtime.run_id}"
            runtime.submit_line(origin, old_line, "stage1-old-input")
            old_echo_marker = (
                f"CLIENT_TAKEOVER_ECHO:{runtime.token}:{raw['nonce']}:"
                f"PID={raw['pid']}:START={raw['start']}:{old_line}"
            )
            old_echo = runtime.wait_marker_everywhere(
                P, origin.pane_id, old_echo_marker, "stage1-old-echo"
            )
            old_input = runtime.wait_input_record(raw, 1, "stage1-old-input")
            server_baseline = runtime.capture_server_identity("stage1-baseline")
            runtime.capture_local_process_tree()
            baseline = runtime.capture_retained(
                "stage1-baseline",
                origin,
                state,
                raw,
                outer_pane_id=runtime.outer_pane_id,
                outer_socket=runtime.tmux_socket,
            )
            stage1 = runtime.evaluate_stage1(
                origin,
                callback,
                raw,
                state,
                startup,
                old_ready,
                old_echo,
                old_input,
                baseline,
                server_baseline,
                binding,
            )

            delivery = runtime.deliver_native_outer_departure(binding)
            gone = runtime.wait_original_outer_gone()
            server_after = runtime.capture_server_identity("stage2-after-departure")
            post_departure1 = runtime.capture_retained(
                "stage2-post1", origin, state, raw
            )
            time.sleep(1.2)
            post_departure2 = runtime.capture_retained(
                "stage2-post2", origin, state, raw
            )
            stage2 = runtime.evaluate_stage2(
                origin,
                server_baseline,
                server_after,
                {**delivery, **gone},
                baseline,
                post_departure1,
                post_departure2,
            )

            viewer = runtime.start_later_outer_viewer()
            later_view_screen = runtime.wait_later_view_retained(
                [old_ready_marker, old_echo_marker],
                "stage3-later-view",
            )
            server_view = runtime.capture_server_identity("stage3-view-server")
            view_cap = runtime.capture_retained(
                "stage3-view",
                origin,
                state,
                raw,
                outer_pane_id=runtime.viewer_pane_id,
                outer_socket=runtime.viewer_tmux_socket,
            )
            new_line = f"outer-leave-new-{runtime.run_id}"
            runtime.submit_line(origin, new_line, "stage3-new-input")
            new_echo_marker = (
                f"CLIENT_TAKEOVER_ECHO:{runtime.token}:{raw['nonce']}:"
                f"PID={raw['pid']}:START={raw['start']}:{new_line}"
            )
            new_echo = runtime.wait_marker_all_views(
                P, origin.pane_id, new_echo_marker, "stage3-new-echo"
            )
            new_input = runtime.wait_input_record(raw, 2, "stage3-new-input")
            post_view1 = runtime.capture_retained(
                "stage3-post1",
                origin,
                state,
                raw,
                outer_pane_id=runtime.viewer_pane_id,
                outer_socket=runtime.viewer_tmux_socket,
            )
            time.sleep(1.2)
            post_view2 = runtime.capture_retained(
                "stage3-post2",
                origin,
                state,
                raw,
                outer_pane_id=runtime.viewer_pane_id,
                outer_socket=runtime.viewer_tmux_socket,
            )
            stage3 = runtime.evaluate_stage3(
                origin,
                viewer,
                server_baseline,
                server_view,
                baseline,
                view_cap,
                later_view_screen,
                post_view1,
                post_view2,
                new_input,
                new_echo,
                old_ready_marker,
                old_echo_marker,
                new_echo_marker,
            )
            summary = {
                "stage1_preconditions": stage1,
                "stage2_outcome": stage2,
                "stage3_outcome": stage3,
                "binding": binding,
                "neovim_callback": callback,
                "viewer": viewer,
                "capture_dir": str(capture),
                "run_id": runtime.run_id,
            }
            runtime.save("client-outer-leave-summary.json", json.dumps(summary, indent=2, default=str) + "\n")
            if not (
                stage1.get("matched")
                and stage2.get("matched")
                and stage3.get("matched")
            ):
                raise AssertionError("CLIENT-OUTER-LEAVE stages not matched")
        except BaseException as error:
            primary = error
        finally:
            cleanup = runtime.cleanup()
        if primary is not None:
            raise primary
        if not cleanup or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
