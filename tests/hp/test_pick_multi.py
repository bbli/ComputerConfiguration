"""PICK-MULTI: real fzf filtering, selective refreshed previews, same-run attach."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from tests.hp.pick_multi_support import PickMultiRuntimeBase
from tests.hp.place_a_support import SetupError, _live_process, _sgr_style, strip_ansi


class PickMultiRuntime(PickMultiRuntimeBase):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_pick_multi()
        self._write_pick_multi_identity()

    def _write_identity(self) -> None:
        super()._write_identity()


class TestPickMulti(unittest.TestCase):
    def test_picker_filters_previews_refreshes_and_attaches_same_run(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = PickMultiRuntime(repo, capture)
        primary: BaseException | None = None
        cleanup: dict | None = None
        summary: dict = {}
        try:
            runtime.start_server()
            origin = runtime.create_origin_at_cwd(
                f"PickMultiWork{runtime.run_id}", f"PickMultiOrigin-{runtime.run_id}"
            )
            runtime.start_neovim(origin)
            resolution = runtime.prepare_picker_shell(origin)
            runtime.assert_no_hp_state()

            runtime.submit_role_launch(origin, "a", runtime.alpha_arg)
            state_a = runtime.wait_for_hp_state()
            records = runtime.wait_fixture_records(1)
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
                "real fzf picker initial rows",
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
                    runtime._row_names(text) == ["hp-1", "hp-2"] or set(runtime._row_names(text)) == {"hp-1", "hp-2"}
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
            text_a_filtered = runtime.wait_picker_rows("stage2-filter-A", {"hp-1"}, need_marker=runtime.alpha_marker, exclude_marker=runtime.beta_marker)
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
            stage2["matched"] = bool(set(stage2["initial_names"]) == {"hp-1", "hp-2"} and set(stage2["filtered_A_names"]) == {"hp-1"} and set(stage2["cleared_names"]) == {"hp-1", "hp-2"} and set(stage2["filtered_B_names"]) == {"hp-2"})
            runtime.save("stage2-picker-filter.json", json.dumps(stage2, indent=2) + "\n")

            runtime.picker_key(origin, "ctrl+u", "stage3-clear-before-A")
            runtime.wait_picker_rows("stage3-cleared-before-A-rows", {"hp-1", "hp-2"})
            runtime.picker_type(origin, "hp-1", "stage3-query-A")
            runtime.wait_picker_rows("stage3-filter-A-rows", {"hp-1"})
            preview_a = runtime.capture_picker_preview("stage3-preview-A", runtime.alpha_marker, runtime.beta_marker, state_a["run"]["pane_id"])
            runtime.picker_key(origin, "ctrl+u", "stage3-clear-query")
            runtime.wait_picker_rows("stage3-cleared-rows", {"hp-1", "hp-2"})
            runtime.picker_type(origin, "hp-2", "stage3-query-B")
            runtime.wait_picker_rows("stage3-filter-B-rows", {"hp-2"})
            preview_b = runtime.capture_picker_preview("stage3-preview-B", runtime.beta_marker, runtime.alpha_marker, state_b["run"]["pane_id"])
            stage3 = {"A": preview_a, "B": preview_b, "matched": bool(preview_a.get("matched") and preview_b.get("matched"))}

            browse_1 = runtime.browse_noninterference("stage3-browse", origin, state_a, state_b, baseline, browse_start)

            pre_origin_text, _ = runtime.wait_origin_text_predicate(
                "stage4-pre-update-preview",
                lambda text: runtime.beta_marker in text and runtime.beta_update not in text,
                "pre-update B preview",
            )
            pre_b_text = runtime.wait_pane_text("stage4-pre-update-B-backing", state_b["run"]["pane_id"], runtime.beta_marker)
            if runtime.beta_update in pre_b_text:
                raise SetupError("B updated marker unexpectedly present before trigger")
            rec_b_pre = runtime.fixture_record_for("B")
            if rec_b_pre.get("trigger_seen") or rec_b_pre.get("update_emitted") or rec_b_pre.get("input_count") != 0:
                raise SetupError("B fixture trigger/input baseline was not clean before trigger")
            fd = os.open(runtime.pick_trigger, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(fd, b"one-shot external fixture trigger\n")
            finally:
                os.close(fd)
            runtime.save("stage4-trigger-fired.json", json.dumps({"trigger": str(runtime.pick_trigger), "time": __import__("time").time()}, indent=2) + "\n")
            deadline = __import__("time").monotonic() + runtime.MAX_WAIT
            while __import__("time").monotonic() < deadline:
                rec_b_now = runtime.fixture_record_for("B")
                if rec_b_now.get("trigger_seen") and rec_b_now.get("update_emitted") and rec_b_now.get("update_time"):
                    break
                __import__("time").sleep(0.1)
            else:
                raise SetupError("B external fixture did not observe trigger and emit update within 30s")
            runtime.wait_pane_text("stage4-updated-B-backing", state_b["run"]["pane_id"], runtime.beta_update)
            upd_text, _ = runtime.wait_origin_text_predicate(
                "stage4-updated-B-preview",
                lambda text: runtime.beta_update in text,
                "refreshed B preview containing updated output",
            )
            rec_b_upd = runtime.fixture_record_for("B")
            stage4 = {
                "preview_lacked_update": runtime.beta_update not in pre_origin_text,
                "updated_B_screen": runtime.beta_update in runtime.pane_read("stage4-update-backing-check", state_b["run"]["pane_id"])[1],
                "refreshed_preview_contains_update": runtime.beta_update in upd_text,
                "trigger_seen": rec_b_upd.get("trigger_seen"),
                "update_emitted": rec_b_upd.get("update_emitted"),
                "input_count_during_update": rec_b_upd.get("input_count"),
                "remaining_browsing_update_absent_before": True,
            }
            stage4["matched"] = bool(stage4["preview_lacked_update"] and stage4["updated_B_screen"] and stage4["refreshed_preview_contains_update"] and stage4["trigger_seen"] and stage4["update_emitted"] and stage4["input_count_during_update"] == 0)

            browse_2 = runtime.browse_noninterference("stage4-post-refresh-browse", origin, state_a, state_b, baseline, browse_start)
            browse_end_seq = sub.snapshot_seq()
            browse_control = runtime.scan_control_procs()
            stage5 = {
                "browse_1": browse_1,
                "browse_2": browse_2,
                "control_procs_at_browse_end": browse_control,
                "matched": bool(browse_1.get("matched") and browse_2.get("matched") and len(browse_control) == 0),
            }

            runtime.picker_key(origin, "enter", "stage6-confirm-B")
            new_controller = runtime.wait_new_controller(state_b, state_b.get("controller") or {})
            deadline = __import__("time").monotonic() + runtime.MAX_WAIT
            while __import__("time").monotonic() < deadline:
                _, ot = runtime.pane_read("stage6-attach-origin-check", origin.pane_id)
                if runtime.beta_update in ot and "hp: select an original live run" not in ot:
                    break
                __import__("time").sleep(0.25)
            else:
                runtime.save("stage6-attach-origin-timeout.txt", ot)
                raise SetupError("confirmed B attachment did not display B's updated screen within 30s")
            post_echo_unique = f"pick-multi-echo-{runtime.run_id}"
            runtime.submit_line(origin, post_echo_unique, "stage6-post-confirm-input")
            echo_marker = f"PICKMULTI_ECHO:{runtime.token}:B:{post_echo_unique}"
            echo_summary = runtime.wait_marker_everywhere(state_b["run"]["pane_id"], origin.pane_id, echo_marker, "stage6-echo")
            rec_b_after = runtime.wait_records_input("B", 1)
            ctx_ansi = runtime.tmux_capture("stage6-final-outer", color=True, allow_failure=False)
            ctx_text = runtime.tmux_capture("stage6-final-outer-text", color=False, allow_failure=False)
            final_snap = runtime.snapshot_public("stage6-final-snapshot")
            final_a = runtime.pane_public("stage6-final-pane-A", state_a["run"]["pane_id"])
            final_b = runtime.pane_public("stage6-final-pane-B", state_b["run"]["pane_id"])
            final_records = runtime.wait_fixture_records(2)
            final_a_rec = runtime.fixture_record_for("A")
            final_b_rec = runtime.fixture_record_for("B")
            baseline_ansi = baseline["outer_ansi"]
            base_styles, final_styles = [], []
            for line in baseline_ansi.splitlines():
                base_styles.extend(_sgr_style(line, origin.label))
            final_outer_ansi = ctx_ansi.stdout.decode("utf-8", "replace")
            for line in final_outer_ansi.splitlines():
                final_styles.extend(_sgr_style(line, origin.label))
            base_style = base_styles[0]["style"] if base_styles else None
            final_style = final_styles[0]["style"] if final_styles else None
            fence = runtime.fence_and_close_subscription(origin)
            entries = fence.get("entries", [])
            browse_violations = []
            post_violations = []
            for entry in entries:
                if entry["payload"].get("event") not in {"workspace_focused", "tab_focused", "pane_focused"}:
                    continue
                event = entry["payload"].get("event")
                data = entry["payload"].get("data", {})
                if event == "workspace_focused":
                    wrong = data.get("workspace_id") != origin.workspace_id
                elif event == "tab_focused":
                    wrong = data.get("tab_id") != origin.tab_id or data.get("workspace_id") != origin.workspace_id
                else:
                    wrong = data.get("pane_id") != origin.pane_id or data.get("workspace_id") != origin.workspace_id
                if wrong:
                    record = {"seq": entry["seq"], "payload": entry["payload"]}
                    if browse_start < entry["seq"] <= browse_end_seq:
                        browse_violations.append(record)
                    elif entry["seq"] > browse_end_seq:
                        post_violations.append(record)
            stage6 = {
                "controller_new_live": bool(new_controller and _live_process(new_controller["process"]["pid"], new_controller["process"]["start"])),
                "old_B_controller_dead": not _live_process((state_b.get("controller") or {}).get("process", {}).get("pid", -1), (state_b.get("controller") or {}).get("process", {}).get("start")),
                "same_B_run_id": (runtime._read_json(state_b["path"] / "run.json") or {}).get("id") == state_b["run"]["id"],
                "same_B_name": (runtime._read_json(state_b["path"] / "run.json") or {}).get("name") == state_b["run"]["name"],
                "same_B_pane": final_b.get("pane_id") == state_b["run"]["pane_id"],
                "same_B_tab": final_b.get("tab_id") == state_b["run"]["tab_id"],
                "same_B_terminal": final_b.get("terminal_id") == state_b["run"]["terminal_id"],
                "B_child_live_same": _live_process(state_b["ready"]["child"]["pid"], state_b["ready"]["child"]["start"]),
                "B_fixture_live_same": _live_process(final_b_rec["pid"], final_b_rec["start"]),
                "A_preserved_live": _live_process(state_a["ready"]["child"]["pid"], state_a["ready"]["child"]["start"]) and _live_process(state_a["ready"]["supervisor"]["pid"], state_a["ready"]["supervisor"]["start"]),
                "A_controller_absent": runtime._read_json(state_a["path"] / "controller.json") is None,
                "two_run_dirs": len(runtime._run_dirs()) == 2,
                "two_startup_records": len(final_records) == 2,
                "counter_same": runtime._read_json(runtime.store_path / "counter.json") == baseline["counter"],
                "echo_visible": bool(echo_summary.get("settled")),
                "B_input_count_after_echo": final_b_rec.get("input_count"),
                "A_input_count_preserved": final_a_rec.get("input_count"),
                "final_public_focus_origin": [final_snap.get("focused_workspace_id"), final_snap.get("focused_tab_id"), final_snap.get("focused_pane_id")] == [origin.workspace_id, origin.tab_id, origin.pane_id],
                "outer_origin_style_retained": base_style is not None and final_style == base_style,
                "event_fences_valid": bool(fence.get("valid") and fence.get("fence1_seq") and fence.get("fence2_seq")),
                "browse_focus_violations": browse_violations,
                "post_confirm_focus_violations": post_violations,
                "final_outer_text_has_echo": echo_marker in strip_ansi(ctx_text.stdout),
            }
            stage6["matched"] = bool(
                stage6["controller_new_live"] and stage6["old_B_controller_dead"] and stage6["same_B_run_id"]
                and stage6["same_B_pane"] and stage6["same_B_tab"] and stage6["same_B_terminal"]
                and stage6["B_child_live_same"] and stage6["B_fixture_live_same"]
                and stage6["A_preserved_live"] and stage6["A_controller_absent"]
                and stage6["two_run_dirs"] and stage6["two_startup_records"] and stage6["counter_same"]
                and stage6["echo_visible"] and stage6["B_input_count_after_echo"] == 1
                and stage6["A_input_count_preserved"] == 0
                and stage6["final_public_focus_origin"] and stage6["outer_origin_style_retained"]
                and stage6["event_fences_valid"] and not browse_violations and not post_violations
                and stage6["final_outer_text_has_echo"]
            )

            summary = {
                "run_id": runtime.run_id,
                "resolution": resolution,
                "stage1": {"matched": True, "baseline": {k: v for k, v in baseline.items() if k not in {"outer_ansi", "outer_text"}}},
                "stage2": stage2,
                "stage3": stage3,
                "stage4": stage4,
                "stage5": stage5,
                "stage6": stage6,
                "all_stages_matched": bool(stage2["matched"] and stage3["matched"] and stage4["matched"] and stage5["matched"] and stage6["matched"]),
            }
            runtime.save("pick-multi-outcome-observations.json", json.dumps(summary, indent=2, default=str) + "\n")
            if not summary["all_stages_matched"]:
                raise AssertionError("PICK-MULTI outcome stages not all matched")
        except BaseException as error:
            primary = error
        finally:
            cleanup = runtime.cleanup()
        if primary is not None:
            raise primary
        if not cleanup or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
