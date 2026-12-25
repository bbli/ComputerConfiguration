"""ENV-ATTACH: later hp attach preserves original live run and E1 environment."""
from __future__ import annotations

import json
import os
import shlex
import unittest
from pathlib import Path

from tests.hp.env_attach_support import EnvAttachRuntimeBase, ENV_KEYS
from tests.hp.place_a_support import PlaceARuntime, SetupError, strip_ansi


class EnvAttachRuntime(EnvAttachRuntimeBase):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_env_attach()
        self._write_env_attach_identity()

    def _write_identity(self) -> None:
        super()._write_identity()


class TestEnvAttach(unittest.TestCase):
    def test_later_attach_does_not_rewrite_original_environment(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = EnvAttachRuntime(repo, capture)
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"EnvAttachWork{runtime.run_id}", f"EnvAttachOrigin-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            runtime.prepare_e1_shell(origin)
            runtime.assert_no_hp_state()
            runtime.submit_hp(origin)
            first_state = runtime.wait_for_hp_state()
            raw = runtime.wait_startup_record()
            startup = runtime.observe_startup(origin, raw)
            run = first_state["run"]
            P = run["pane_id"]
            C = origin.pane_id
            token = runtime.token
            pid = int(raw["pid"])
            start = str(raw["start"])
            nonce = str(raw["nonce"])
            ready_marker = f"ENVATTACH_READY:{token}:{nonce}:PID={pid}:START={start}"
            runtime.wait_marker_everywhere(P, C, ready_marker, "e1-ready")
            detach = runtime.detach_first_client(origin, first_state)
            runtime.verify_after_detach(first_state, raw)
            e2 = runtime.prepare_e2_shell(origin)
            if not e2.get("matches") or not e2.get("e1_e2_distinct"):
                raise SetupError("E2 later caller context not established")
            # A remains sole live origin-associated run before attach.
            if len(runtime._run_dirs()) != 1 or len(runtime.startup_files()) != 1:
                raise SetupError("pre-attach retained run identity changed")
            sub = runtime.start_focus_subscription()
            start_seq = sub.snapshot_seq()
            runtime._old_controller = first_state["controller"]
            runtime.submit_attach(origin)
            controller = runtime.wait_attach_controller(first_state, first_state["controller"])
            ready_summary = runtime.wait_marker_everywhere(P, C, ready_marker, "attach-ready")
            unique = f"attach-echo-{runtime.run_id}"
            runtime.submit_line(origin, unique, "attach-echo-input")
            echo_marker = f"ENVATTACH_ECHO:{token}:{nonce}:PID={pid}:START={start}:{unique}"
            echo_summary = runtime.wait_marker_everywhere(P, C, echo_marker, "attach-echo")
            runtime.submit_line(origin, "hp-env-report", "attach-env-report-input")
            report_marker = f"ENVATTACH_REPORT:{token}:{nonce}:PID={pid}:START={start}:"
            report_summary = runtime.wait_marker_everywhere(P, C, report_marker, "attach-env-report")
            report_info = runtime.wait_env_report(pid, start, nonce)
            final = runtime.final_capture(origin)
            fence = runtime.fence_and_close_subscription(origin)
            stage3 = runtime.evaluate_stage3(first_state, raw, report_info, final)
            stage4 = runtime.evaluate_stage4(origin, final, fence, start_seq)
            summary = {
                "startup": startup,
                "detach": detach,
                "e2": e2,
                "ready_summary": ready_summary,
                "echo_summary": echo_summary,
                "report_summary": report_summary,
                "report": report_info,
                "stage3": stage3,
                "stage4": stage4,
                "matched": bool(stage3.get("matched") and stage4.get("matched")),
            }
            runtime.save("env-attach-outcome-observations.json", json.dumps(summary, indent=2, default=str) + "\n")
            if not summary["matched"]:
                raise AssertionError("ENV-ATTACH outcomes not matched")
        except BaseException as error:
            primary = error
        finally:
            cleanup = runtime.cleanup()
        if primary is not None:
            raise primary
        if not cleanup or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
