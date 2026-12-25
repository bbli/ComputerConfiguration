"""CLIENT-DEFAULT-TAKEOVER: ordinary second attach replaces old controller."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.client_default_takeover_support import ClientDefaultTakeoverRuntime
from tests.hp.place_a_support import SetupError


class TestClientDefaultTakeover(unittest.TestCase):
    def test_second_attach_takes_control_and_displaces_old(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = ClientDefaultTakeoverRuntime(repo, capture)
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"TakeoverWork{runtime.run_id}", f"TakeoverOrigin-{runtime.run_id}"
            )
            new_origin = runtime.split_sibling_client_pane(origin)
            callback = runtime.start_neovim(origin)
            runtime.prepare_e1_shell(origin)
            setup_tty = runtime.setup_old_and_new_tty_sizes(origin)
            if not setup_tty.get("distinct_sizes"):
                raise SetupError("old/new client setup TTY sizes not distinguishable")
            runtime.assert_no_hp_state()

            old_command = runtime.build_hp_command()
            runtime.save("old-hp-submitted-command.txt", old_command + "\n")
            runtime.submit_line(origin, old_command, "old-hp-launch")
            state = runtime.wait_for_hp_state()
            raw = runtime.wait_startup_record()
            old_startup = runtime.observe_old_startup(origin, raw)
            runtime.old_raw = raw
            runtime.old_state = state
            runtime.old_controller = state["controller"]
            P = state["run"]["pane_id"]
            old_ready_marker = (
                f"CLIENT_TAKEOVER_READY:{runtime.token}:{raw['nonce']}:"
                f"PID={raw['pid']}:START={raw['start']}"
            )
            old_ready = runtime.wait_marker_everywhere(P, origin.pane_id, old_ready_marker, "old-ready")
            old_live_geometry = runtime.wait_live_geometry_agreement(
                raw, state["controller"]["process"]["pid"], state["controller"]["process"]["start"],
                "old-client-authority",
            )
            old_tty = old_live_geometry["live_client_tty"]
            old_before = runtime.sample_live_client_tty(
                state["controller"]["process"]["pid"], state["controller"]["process"]["start"],
                "old-client-input-before",
            )
            old_line = f"old-client-input-{runtime.run_id}"
            runtime.submit_line(origin, old_line, "old-client-input")
            old_echo_marker = (
                f"CLIENT_TAKEOVER_ECHO:{runtime.token}:{raw['nonce']}:"
                f"PID={raw['pid']}:START={raw['start']}:{old_line}"
            )
            old_echo = runtime.wait_marker_everywhere(P, origin.pane_id, old_echo_marker, "old-echo")
            old_input = runtime.wait_input_record(raw, 1, "old-client")
            old_after = runtime.sample_live_client_tty(
                state["controller"]["process"]["pid"], state["controller"]["process"]["start"],
                "old-client-input-after",
            )
            old_input_geometry = runtime.verify_input_geometry(
                raw, old_input, state["controller"]["process"]["pid"],
                state["controller"]["process"]["start"], old_before, old_after, "old-client-input",
            )
            preconditions = runtime.evaluate_preconditions(
                origin, new_origin, raw, old_startup, old_tty, setup_tty,
                old_input, old_live_geometry, old_input_geometry, old_ready, old_echo, state,
            )
            runtime.capture_old_process_tree()
            pre = runtime.capture_public("pre-takeover", origin, new_origin, state, raw)
            pre_focus = runtime.focus_style(pre, "pre-takeover")

            runtime.submit_attach(new_origin)
            new_controller = runtime.wait_takeover_controller(state)
            old_tree_gone = runtime.wait_old_tree_gone()
            updated_state = runtime.hp_state
            new_ready = runtime.wait_marker_everywhere(P, new_origin.pane_id, old_ready_marker, "new-current-screen")
            new_live_geometry = runtime.wait_live_geometry_agreement(
                raw, new_controller["process"]["pid"], new_controller["process"]["start"],
                "new-client-authority-before-input",
            )
            new_before = runtime.sample_live_client_tty(
                new_controller["process"]["pid"], new_controller["process"]["start"],
                "new-client-input-before",
            )
            new_line = f"new-client-input-{runtime.run_id}"
            runtime.submit_line(new_origin, new_line, "new-client-input")
            new_echo_marker = (
                f"CLIENT_TAKEOVER_ECHO:{runtime.token}:{raw['nonce']}:"
                f"PID={raw['pid']}:START={raw['start']}:{new_line}"
            )
            new_echo = runtime.wait_marker_everywhere(P, new_origin.pane_id, new_echo_marker, "new-echo")
            new_input = runtime.wait_input_record(raw, 2, "new-client")
            new_after = runtime.sample_live_client_tty(
                new_controller["process"]["pid"], new_controller["process"]["start"],
                "new-client-input-after",
            )
            new_input_geometry = runtime.verify_input_geometry(
                raw, new_input, new_controller["process"]["pid"],
                new_controller["process"]["start"], new_before, new_after, "new-client-input",
            )
            new_tty = new_after
            old_shell = runtime.wait_old_notice_and_shell(origin)
            post1 = runtime.capture_public("post1", origin, new_origin, updated_state, raw)
            time.sleep(1.2)
            post2 = runtime.capture_public("post2", origin, new_origin, updated_state, raw)
            outcomes = runtime.evaluate_outcomes(
                origin, new_origin, updated_state, raw, runtime.old_controller,
                new_controller, old_tty, new_tty, old_input, new_input,
                new_live_geometry, new_input_geometry, setup_tty,
                pre, pre_focus, post1, post2, old_shell, old_tree_gone,
                new_ready, new_echo,
            )
            summary = {
                "preconditions": preconditions,
                "outcomes": outcomes,
                "neovim_callback": callback,
                "capture_dir": str(capture),
                "run_id": runtime.run_id,
            }
            runtime.save("client-default-takeover-summary.json", json.dumps(summary, indent=2, default=str) + "\n")
            if not (preconditions.get("matched") and outcomes.get("all_stages_matched")):
                raise AssertionError("CLIENT-DEFAULT-TAKEOVER preconditions/outcomes not matched")
        except BaseException as error:
            primary = error
        finally:
            cleanup = runtime.cleanup()
        if primary is not None:
            raise primary
        if not cleanup or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
