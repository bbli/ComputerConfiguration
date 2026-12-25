"""PICK-CANCEL: browsing and cancelling the real picker leaves A/B untouched."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.pick_cancel_support import PickCancelRuntimeBase
from tests.hp.place_a_support import SetupError, _sgr_style, strip_ansi


class PickCancelRuntime(PickCancelRuntimeBase):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_pick_cancel()
        self._write_pick_cancel_identity()

    def _write_identity(self) -> None:
        super()._write_identity()


class TestPickCancel(unittest.TestCase):
    def test_cancel_after_browsing_leaves_agents_untouched(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = PickCancelRuntime(repo, capture)
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"PickCancelWork{runtime.run_id}", f"PickCancelOrigin-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            resolution = runtime.prepare_picker_shell(origin)
            runtime.assert_no_hp_state()

            runtime.submit_role_launch(origin, "a", runtime.alpha_arg)
            state_a = runtime.wait_for_hp_state()
            record_a = runtime.wait_fixture_records(1)
            rec_a = runtime.fixture_record_for("A")
            if rec_a.get("pid") != state_a["ready"]["child"]["pid"]:
                raise SetupError("A fixture PID differs from hp child identity")
            runtime.wait_pane_text("stage1-A-marker-backing", state_a["run"]["pane_id"], runtime.alpha_marker)
            runtime.wait_pane_text("stage1-A-marker-origin", origin.pane_id, runtime.alpha_marker)
            runtime.detach_client(origin, state_a, "a")

            runtime.submit_role_launch(origin, "b", runtime.beta_arg)
            state_b = runtime.wait_for_second_hp_state(state_a["run"]["id"])
            records = runtime.wait_fixture_records(2)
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
            pane_a = runtime.pane_public("stage2-pane-A", state_a["run"]["pane_id"])
            pane_b = runtime.pane_public("stage2-pane-B", state_b["run"]["pane_id"])
            def expected_title(pane):
                raw = pane.get("title") or pane.get("terminal_title_stripped") or "pi"
                return " ".join(str(raw).split())
            title_a, title_b = expected_title(pane_a), expected_title(pane_b)
            status_a = str(pane_a.get("agent_status", "unknown"))
            status_b = str(pane_b.get("agent_status", "unknown"))
            initial_text, _ = runtime.wait_origin_text_predicate(
                "stage2-initial-identifying-rows",
                lambda text: (
                    set(runtime._row_names(text)) == {"hp-1", "hp-2"}
                ) and all(
                    any(name in line and (title[:8] in line if len(title) > 8 else title in line) and status in line
                        for line in runtime.picker_item_lines(text))
                    for name, title, status in (("hp-1", title_a, status_a), ("hp-2", title_b, status_b))
                ),
                "initial identifying rows",
            )
            runtime.save("stage2-initial-rows.json", json.dumps({
                "names": runtime._row_names(initial_text),
                "titles": {"hp-1": title_a, "hp-2": title_b},
                "statuses": {"hp-1": status_a, "hp-2": status_b},
            }, indent=2) + "\n")

            runtime.picker_type(origin, "hp-1", "stage2-query-A")
            text_a_filtered = runtime.wait_picker_rows(
                "stage2-filter-A", {"hp-1"}, need_marker=runtime.alpha_marker, exclude_marker=runtime.beta_marker
            )
            runtime.picker_key(origin, "ctrl+u", "stage2-clear-query")
            text_cleared = runtime.wait_picker_rows("stage2-filter-cleared", {"hp-1", "hp-2"})
            runtime.picker_type(origin, "hp-2", "stage2-query-B")
            text_b_filtered = runtime.wait_picker_rows("stage2-filter-B", {"hp-2"})
            stage2 = {
                "initial_names": runtime._row_names(initial_text),
                "filtered_A_names": runtime._row_names(text_a_filtered),
                "cleared_names": runtime._row_names(text_cleared),
                "filtered_B_names": runtime._row_names(text_b_filtered),
                "public_titles": {"hp-1": title_a, "hp-2": title_b},
                "public_statuses": {"hp-1": status_a, "hp-2": status_b},
            }
            stage2["matched"] = bool(
                set(stage2["initial_names"]) == {"hp-1", "hp-2"}
                and set(stage2["filtered_A_names"]) == {"hp-1"}
                and set(stage2["cleared_names"]) == {"hp-1", "hp-2"}
                and set(stage2["filtered_B_names"]) == {"hp-2"}
            )

            runtime.picker_key(origin, "ctrl+u", "stage3-clear-before-A")
            runtime.wait_picker_rows("stage3-cleared-before-A-rows", {"hp-1", "hp-2"})
            runtime.picker_type(origin, "hp-1", "stage3-query-A")
            runtime.wait_picker_rows("stage3-filter-A-rows", {"hp-1"})
            preview_a = runtime.capture_picker_preview(
                "stage3-preview-A", runtime.alpha_marker, runtime.beta_marker, state_a["run"]["pane_id"]
            )
            runtime.picker_key(origin, "ctrl+u", "stage3-clear-query")
            runtime.wait_picker_rows("stage3-cleared-rows", {"hp-1", "hp-2"})
            runtime.picker_type(origin, "hp-2", "stage3-query-B")
            runtime.wait_picker_rows("stage3-filter-B-rows", {"hp-2"})
            preview_b = runtime.capture_picker_preview(
                "stage3-preview-B", runtime.beta_marker, runtime.alpha_marker, state_b["run"]["pane_id"]
            )
            stage3 = {
                "A": preview_a,
                "B": preview_b,
                "matched": bool(preview_a.get("matched") and preview_b.get("matched")),
            }

            browse_open = runtime.browse_noninterference(
                "stage4-browse-before-cancel", origin, state_a, state_b, baseline, browse_start
            )
            cancel_result = runtime.cancel_picker_and_wait_for_shell(origin, "stage5-cancel")

            post1 = runtime.post_cancel_observation(
                "stage6-post-cancel-1", origin, state_a, state_b, baseline, browse_start
            )
            time.sleep(1.2)
            post2 = runtime.post_cancel_observation(
                "stage6-post-cancel-2", origin, state_a, state_b, baseline, browse_start
            )

            final_outer_ansi = runtime.tmux_capture("stage6-final-outer", color=True, allow_failure=False).stdout.decode("utf-8", "replace")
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
            final_snap = runtime.snapshot_public("stage6-final-snapshot")
            stage6 = {
                "post1": post1,
                "post2": post2,
                "both_post_matched": bool(post1.get("matched") and post2.get("matched")),
                "outer_origin_style_retained": base_style is not None and final_style == base_style,
                "final_public_focus_origin": [final_snap.get("focused_workspace_id"), final_snap.get("focused_tab_id"), final_snap.get("focused_pane_id")] == [origin.workspace_id, origin.tab_id, origin.pane_id],
                "event_fences_valid": bool(fence.get("valid") and fence.get("fence1_seq") and fence.get("fence2_seq")),
                "focus_violations": focus_violations,
            }
            stage6["matched"] = bool(
                stage6["both_post_matched"] and stage6["outer_origin_style_retained"]
                and stage6["final_public_focus_origin"] and stage6["event_fences_valid"]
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
                "stage3": stage3,
                "stage4": browse_open,
                "stage5": cancel_result,
                "stage6": stage6,
                "all_stages_matched": bool(
                    stage2["matched"] and stage3["matched"] and browse_open.get("matched")
                    and cancel_result.get("matched") and stage6["matched"]
                ),
            }
            runtime.save("pick-cancel-outcome-observations.json", json.dumps(summary, indent=2, default=str) + "\n")
            if not summary["all_stages_matched"]:
                raise AssertionError("PICK-CANCEL outcome stages not all matched")
        except BaseException as error:
            primary = error
        finally:
            cleanup = runtime.cleanup()
        if primary is not None:
            raise primary
        if not cleanup or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
