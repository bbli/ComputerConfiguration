"""RENAME-KEEP-RUN: explicit origin rename preserves identity and live attachment."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.rename_keep_support import RenameKeepRuntime


class TestOriginRenameKeep(unittest.TestCase):
    def test_origin_rename_keep(self):
        capture_map = os.environ.get("HP_ORIGIN_LIFECYCLE_CAPTURE_MAP")
        selected = None
        if capture_map:
            payload = json.loads(Path(capture_map).read_text(encoding="utf-8"))
            selected = payload.get("RENAME-KEEP-RUN")
        capture_value = (
            selected
            or os.environ.get("HP_ORIGIN_RENAME_KEEP_CAPTURE_DIR")
            or os.environ.get("VERIFICATION_CAPTURE_DIR")
            or os.environ.get("CAPTURE_DIR")
        )
        if not capture_value:
            raise RuntimeError("harness capture directory binding is required")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = None
        subscription = None
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime = RenameKeepRuntime(repo, capture)
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(f"RenameKeepWork{runtime.run_id}", "Editor")
            runtime.start_neovim(origin)
            runtime.prepare_caller_shell(origin)
            u = runtime.create_review_user_tab(origin)
            runtime.assert_no_hp_state()
            runtime.submit_hp(origin)
            state = runtime.wait_for_hp_state()
            record = runtime.wait_fixture_record()
            runtime.observe_actual_invocation(origin, record)
            P = state["run"]["pane_id"]
            C = origin.pane_id
            ready_marker = f"CLIPI_READY:{runtime.token}:PID={record['pid']}:START={record['start']}"
            runtime.wait_marker_everywhere(P, C, ready_marker, "stage1-ready")
            runtime.wait_live_helper()
            stage1_session = runtime.capture_stage1_session()
            baseline = runtime.capture_stage1_baseline(origin, state, record, u)

            # Stage 2: subscribe before native rename, then observe helper relabel.
            subscription = runtime.start_focus_subscription()
            start_seq = subscription.snapshot_seq()
            rename_info = runtime.rename_origin_to_review(origin)
            relabel = runtime.wait_backing_relabel(origin, state, u)
            settled_seq = subscription.snapshot_seq()
            stage2_focus = runtime.capture_stage2_focus_window(
                subscription, origin, state, start_seq, settled_seq
            )

            # Stage 2 existing-client stream witness while C0/A remain live.
            stage2_input = f"rename-keep-existing-input-{runtime.run_id}"
            runtime.submit_line(origin, stage2_input, "stage2-existing-input")
            stage2_echo_marker = f"CLIPI_ECHO:{runtime.token}:{stage2_input}"
            stage2_echo = runtime.wait_marker_everywhere(
                P, C, stage2_echo_marker, "stage2-existing-echo"
            )
            active_stream = runtime.capture_stage2_active_stream(
                origin, state, baseline, record, stage2_input, stage2_echo_marker, stage2_echo
            )
            stage2 = runtime.capture_stage2_outcome(
                origin, state, baseline, record, u, relabel
            )

            # Stage 3: a fresh sibling shell pane in renamed O explicitly attaches.
            sibling, sibling_info = runtime.split_origin_sibling_pane(origin)
            runtime.prepare_sibling_shell(sibling)
            runtime.submit_sibling_attach(sibling)
            attachment = runtime.wait_sibling_takeover_controller(
                state, state["controller"], sibling
            )
            old_displaced = runtime.observe_old_client_displaced(origin, state["controller"])
            runtime.wait_marker_everywhere(
                P, sibling.pane_id, ready_marker, "stage3-ready"
            )
            attach_input = f"rename-keep-attach-input-{runtime.run_id}"
            runtime.submit_line(sibling, attach_input, "stage3-input")
            attach_echo_marker = f"CLIPI_ECHO:{runtime.token}:{attach_input}"
            attach_echo = runtime.wait_marker_everywhere(
                P, sibling.pane_id, attach_echo_marker, "stage3-echo"
            )
            final = runtime.final_capture(origin)
            sibling_final = runtime.capture_sibling_final(sibling)
            fence = runtime.fence_and_close_subscription(origin)
            stage3 = runtime.evaluate_stage3_final_sibling(
                origin,
                sibling,
                state,
                baseline,
                stage2,
                record,
                u,
                attachment,
                ready_marker,
                attach_echo_marker,
                attach_echo,
                final,
                sibling_final,
                fence,
                start_seq,
            )
            runtime.save(
                "rename-keep-outcome-observations.json",
                json.dumps(
                    {
                        "stage1_matched": baseline["matched"],
                        "stage1_session_matched": stage1_session["matched"],
                        "stage2_matched": stage2["matched"],
                        "stage2_focus_matched": stage2_focus["matched"],
                        "stage2_active_stream_matched": active_stream["matched"],
                        "stage3_matched": stage3["matched"],
                        "rename": rename_info,
                        "sibling": sibling_info,
                        "attachment": attachment,
                        "old_displaced": old_displaced,
                        "subscription_start_seq": start_seq,
                        "stage2_settled_seq": settled_seq,
                        "fence": {
                            "valid": fence.get("valid"),
                            "fence1_seq": fence.get("fence1_seq"),
                            "fence2_seq": fence.get("fence2_seq"),
                        },
                    },
                    indent=2,
                    default=str,
                )
                + "\n",
            )
        except BaseException as error:
            primary = error
        finally:
            if subscription is not None:
                try:
                    subscription.close()
                except Exception as error:
                    if runtime is not None:
                        runtime.log(f"rename-keep subscription close warning: {error}")
            if runtime is not None:
                try:
                    cleanup = runtime.cleanup()
                except Exception as error:
                    cleanup = {"ok": False, "errors": [f"cleanup raised: {error}"]}
        if primary is not None:
            raise primary
        if cleanup is None or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")


if __name__ == "__main__":
    unittest.main()
