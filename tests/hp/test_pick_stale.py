"""PICK-STALE: selected A exits in real picker; stale confirm rejects without fallback."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.pick_stale_support import PickStaleRuntimeBase
from tests.hp.place_a_support import SetupError, _live_process, _sgr_style


class PickStaleRuntime(PickStaleRuntimeBase):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_pick_stale()
        self._write_pick_stale_identity()

    def _write_identity(self) -> None:
        super()._write_identity()


class TestPickStale(unittest.TestCase):
    def test_stale_selected_run_unavailable_without_fallback(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = PickStaleRuntime(repo, capture)
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"PickStaleWork{runtime.run_id}", f"PickStaleOrigin-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            resolution = runtime.prepare_picker_shell(origin)
            runtime.assert_no_hp_state()

            runtime.submit_role_launch(origin, "a", runtime.alpha_arg)
            state_a = runtime.wait_for_hp_state()
            runtime.wait_fixture_records(1)
            rec_a = runtime.fixture_record_for("A")
            if rec_a.get("pid") != state_a["ready"]["child"]["pid"]:
                raise SetupError("A fixture PID differs from hp child identity")
            runtime.wait_pane_text("stage1-A-marker-backing", state_a["run"]["pane_id"], runtime.alpha_marker)
            runtime.wait_pane_text("stage1-A-marker-origin", origin.pane_id, runtime.alpha_marker)
            runtime.detach_client(origin, state_a, "a")

            runtime.submit_role_launch(origin, "b", runtime.beta_arg)
            state_b = runtime.wait_for_second_hp_state(state_a["run"]["id"])
            runtime.wait_fixture_records(2)
            rec_b = runtime.fixture_record_for("B")
            if rec_b.get("pid") != state_b["ready"]["child"]["pid"]:
                raise SetupError("B fixture PID differs from hp child identity")
            runtime.wait_pane_text("stage1-B-marker-backing", state_b["run"]["pane_id"], runtime.beta_marker)
            runtime.wait_pane_text("stage1-B-marker-origin", origin.pane_id, runtime.beta_marker)
            runtime.detach_client(origin, state_b, "b")

            baseline = runtime.baseline_observation(origin, state_a, state_b, rec_a, rec_b)
            sub = runtime.start_focus_subscription()
            browse_start = sub.snapshot_seq()

            runtime.submit_attach(origin)
            runtime.wait_origin_text_predicate(
                "stage2-picker-opened",
                lambda text: "hp: select an original live run" in text and "hp-1" in text and "hp-2" in text,
                "real terminal-native picker initial rows",
            )
            runtime.picker_type(origin, "hp-1", "stage2-query-A")
            runtime.wait_picker_rows(
                "stage2-filter-A",
                {"hp-1"},
                need_marker=runtime.alpha_marker,
                exclude_marker=runtime.beta_marker,
            )
            preview_a = runtime.capture_picker_preview(
                "stage2-preview-A", runtime.alpha_marker, runtime.beta_marker, state_a["run"]["pane_id"]
            )
            stage2 = {
                "rows_filtered_A": runtime._row_names(runtime.wait_picker_rows("stage2-rows-A", {"hp-1"})),
                "preview": preview_a,
                "B_live": _live_process(state_b["ready"]["child"]["pid"], state_b["ready"]["child"]["start"]),
                "matched": bool(
                    preview_a.get("matched")
                    and _live_process(state_b["ready"]["child"]["pid"], state_b["ready"]["child"]["start"])
                ),
            }
            pre_exit = runtime.pre_exit_browser_check("stage3-before-exit", origin, state_a, state_b, browse_start)

            exit_info = runtime.trigger_A_exit("stage3-A-exit", state_a)
            stale_result = runtime.confirm_stale_and_observe_error(origin)

            post1 = runtime.post_stale_observation(
                "stage5-post-stale-1", origin, state_a, state_b, baseline, browse_start
            )
            time.sleep(1.2)
            post2 = runtime.post_stale_observation(
                "stage5-post-stale-2", origin, state_a, state_b, baseline, browse_start
            )

            final_outer_ansi = runtime.tmux_capture(
                "stage5-final-outer", color=True, allow_failure=False
            ).stdout.decode("utf-8", "replace")
            baseline_styles = []
            for line in baseline["outer_ansi"].splitlines():
                baseline_styles.extend(_sgr_style(line, origin.label))
            final_styles = []
            for line in final_outer_ansi.splitlines():
                final_styles.extend(_sgr_style(line, origin.label))
            base_style = baseline_styles[0]["style"] if baseline_styles else None
            final_style = final_styles[0]["style"] if final_styles else None
            fence = runtime.fence_and_close_subscription(origin)
            entries = fence.get("entries", [])
            focus_violations = []
            for entry in entries:
                if entry["seq"] <= browse_start:
                    continue
                event = entry["payload"].get("event")
                if event not in {"workspace_focused", "tab_focused", "pane_focused"}:
                    continue
                data = entry["payload"].get("data", {})
                if event == "workspace_focused":
                    wrong = data.get("workspace_id") != origin.workspace_id
                elif event == "tab_focused":
                    wrong = data.get("tab_id") != origin.tab_id or data.get("workspace_id") != origin.workspace_id
                else:
                    wrong = data.get("pane_id") != origin.pane_id or data.get("workspace_id") != origin.workspace_id
                if wrong:
                    focus_violations.append({"seq": entry["seq"], "payload": entry["payload"]})
            final_snap = runtime.snapshot_public("stage5-final-snapshot")
            stage5 = {
                "post1": post1,
                "post2": post2,
                "both_post_matched": bool(post1.get("matched") and post2.get("matched")),
                "outer_origin_style_retained": base_style is not None and final_style == base_style,
                "final_public_focus_origin": [
                    final_snap.get("focused_workspace_id"),
                    final_snap.get("focused_tab_id"),
                    final_snap.get("focused_pane_id"),
                ]
                == [origin.workspace_id, origin.tab_id, origin.pane_id],
                "event_fences_valid": bool(
                    fence.get("valid") and fence.get("fence1_seq") and fence.get("fence2_seq")
                ),
                "focus_violations": focus_violations,
            }
            stage5["matched"] = bool(
                stage5["both_post_matched"]
                and stage5["outer_origin_style_retained"]
                and stage5["final_public_focus_origin"]
                and stage5["event_fences_valid"]
                and not focus_violations
            )
            summary = {
                "run_id": runtime.run_id,
                "resolution": resolution,
                "stage1": {
                    "matched": True,
                    "baseline": {k: v for k, v in baseline.items() if k not in {"outer_ansi", "outer_text"}},
                },
                "stage2": stage2,
                "stage3": {"pre_exit": pre_exit, "A_exit": {k: v for k, v in exit_info.items() if k != "fixture"}},
                "stage4": stale_result,
                "stage5": stage5,
                "all_stages_matched": bool(
                    stage2["matched"] and pre_exit.get("matched") and exit_info.get("fixture_exit_trigger_seen")
                    and stale_result.get("matched") and stage5["matched"]
                ),
            }
            runtime.save("pick-stale-outcome-observations.json", json.dumps(summary, indent=2, default=str) + "\n")
            if not summary["all_stages_matched"]:
                raise AssertionError("PICK-STALE outcome stages not all matched")
        except BaseException as error:
            primary = error
        finally:
            cleanup = runtime.cleanup()
        if primary is not None:
            raise primary
        if not cleanup or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
