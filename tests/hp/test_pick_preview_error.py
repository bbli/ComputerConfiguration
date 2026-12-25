"""PICK-PREVIEW-ERROR: failed live preview remains explicitly unavailable and selectable."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from tests.hp.pick_preview_error_support import PickPreviewErrorRuntime
from tests.hp.place_a_support import SetupError, _live_process, _sgr_style, strip_ansi


class TestPickPreviewError(unittest.TestCase):
    def test_preview_failure_remains_selectable_and_attaches_same_run(self):
        capture_value = os.environ.get("VERIFICATION_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR")
        if not capture_value:
            raise RuntimeError("harness did not supply VERIFICATION_CAPTURE_DIR/CAPTURE_DIR")
        capture = Path(capture_value)
        if not capture.is_absolute() or not capture.is_dir():
            raise RuntimeError("harness capture directory must be an existing absolute directory")
        repo = Path(__file__).resolve().parents[2]
        runtime = PickPreviewErrorRuntime(repo, capture)
        primary: BaseException | None = None
        cleanup: dict | None = None
        try:
            runtime.start_server()
            runtime.start_proxies()
            origin = runtime.create_origin_at_cwd(
                f"PickPreviewWork{runtime.run_id}", f"PickPreviewOrigin-{runtime.run_id}"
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
                "stage1-picker-opened",
                lambda text: "hp: select an original live run" in text and "hp-1" in text and "hp-2" in text,
                "real internal picker initial rows",
            )
            runtime.picker_type(origin, "hp-1", "stage1-query-A")
            runtime.wait_picker_rows("stage1-filter-A", {"hp-1"})
            preview_ok = runtime.capture_picker_preview(
                "stage1-preview-A-ok", runtime.alpha_marker, runtime.beta_marker, state_a["run"]["pane_id"]
            )
            if not preview_ok.get("matched"):
                raise SetupError("A displayable styled preview was not established before fault")

            pre_a = runtime.pane_public("stage1-pre-fault-pane-A", state_a["run"]["pane_id"])
            pre_b = runtime.pane_public("stage1-pre-fault-pane-B", state_b["run"]["pane_id"])
            pre_checks = {
                "A_child_live_same": _live_process(state_a["ready"]["child"]["pid"], state_a["ready"]["child"]["start"]),
                "A_supervisor_live_same": _live_process(state_a["ready"]["supervisor"]["pid"], state_a["ready"]["supervisor"]["start"]),
                "B_child_live_same": _live_process(state_b["ready"]["child"]["pid"], state_b["ready"]["child"]["start"]),
                "B_supervisor_live_same": _live_process(state_b["ready"]["supervisor"]["pid"], state_b["ready"]["supervisor"]["start"]),
                "A_controller_absent": runtime._read_json(state_a["path"] / "controller.json") is None,
                "B_controller_absent": runtime._read_json(state_b["path"] / "controller.json") is None,
                "run_dirs_two": len(runtime._run_dirs()) == 2,
                "startup_records_two": len(runtime.startup_files()) == 2,
                "A_identity_unchanged": pre_a.get("pane_id") == state_a["run"]["pane_id"] and pre_a.get("terminal_id") == state_a["run"]["terminal_id"],
                "B_identity_unchanged": pre_b.get("pane_id") == state_b["run"]["pane_id"] and pre_b.get("terminal_id") == state_b["run"]["terminal_id"],
                "input_counts_zero": rec_a.get("input_count") == 0 and rec_b.get("input_count") == 0,
            }
            runtime.save("stage1-pre-fault-checks.json", json.dumps(pre_checks, indent=2) + "\n")
            if not all(pre_checks.values()):
                raise SetupError("pre-fault live A/B baseline not established: " + json.dumps(pre_checks, indent=2))

            runtime.arm_preview_fault(state_a["run"]["pane_id"])
            if not runtime.wait_preview_dropped():
                raise SetupError("armed preview read failure did not reach a real dropped response within 30s")
            unavailable_text, unavailable_capture = runtime.wait_origin_text_predicate(
                "stage2-preview-unavailable",
                lambda text: (
                    "preview unavailable" in text.casefold()
                    and runtime.alpha_marker not in text
                    and runtime.beta_marker not in text
                    and "hp: select an original live run" in text
                    and runtime._row_names(text) == ["hp-1"]
                ),
                "explicit preview-unavailable frame without stale content and retained selected A row",
            )
            outer_unavailable_ansi = runtime.tmux_capture("stage2-preview-unavailable-outer", color=True, allow_failure=False).stdout.decode("utf-8", "replace")
            runtime.save("stage2-preview-unavailable-outer.txt", strip_ansi(outer_unavailable_ansi))
            proxy_now = runtime.proxy_snapshot()
            runtime.save("stage2-proxy-snapshot.json", json.dumps(proxy_now, indent=2, default=str) + "\n")
            api_snapshot = proxy_now.get("api") or {}
            dropped = api_snapshot.get("dropped") or []
            drop = dropped[0] if dropped else {}
            post_fault_checks = {
                "real_drop_recorded": bool(drop),
                "drop_method_pane_read": drop.get("method") == "pane.read",
                "drop_target_pane_A": (drop.get("params") or {}).get("pane_id") == state_a["run"]["pane_id"],
                "drop_delivered_false": drop.get("delivered_to_client") is False,
                "no_synthetic_error_written": drop.get("synthetic_error_written") is False,
                "real_response_present": isinstance(drop.get("real_response"), dict),
                "preview_unavailable_visible": "preview unavailable" in unavailable_text.casefold(),
                "old_A_marker_absent": runtime.alpha_marker not in unavailable_text,
                "B_marker_absent": runtime.beta_marker not in unavailable_text,
                "A_row_still_selected_present": runtime._row_names(unavailable_text) == ["hp-1"],
                "A_child_live_same": _live_process(state_a["ready"]["child"]["pid"], state_a["ready"]["child"]["start"]),
                "A_supervisor_live_same": _live_process(state_a["ready"]["supervisor"]["pid"], state_a["ready"]["supervisor"]["start"]),
                "B_child_live_same": _live_process(state_b["ready"]["child"]["pid"], state_b["ready"]["child"]["start"]),
                "B_supervisor_live_same": _live_process(state_b["ready"]["supervisor"]["pid"], state_b["ready"]["supervisor"]["start"]),
                "A_controller_absent": runtime._read_json(state_a["path"] / "controller.json") is None,
                "B_controller_absent": runtime._read_json(state_b["path"] / "controller.json") is None,
                "no_A_result": not (state_a["path"] / "result.json").exists(),
                "no_A_withdrawn": not (state_a["path"] / "withdrawn.json").exists(),
                "run_dirs_still_two": len(runtime._run_dirs()) == 2,
                "startup_records_still_two": len(runtime.startup_files()) == 2,
                "counter_same": runtime._read_json(runtime.store_path / "counter.json") == baseline["counter"],
                "input_counts_zero": runtime.fixture_record_for("A").get("input_count") == 0 and runtime.fixture_record_for("B").get("input_count") == 0,
                "backing_A_screen_preserved": runtime.alpha_marker in runtime.pane_read("stage2-backing-A-preserved", state_a["run"]["pane_id"])[1],
            }
            runtime.save("stage2-fault-and-selectable-checks.json", json.dumps(post_fault_checks, indent=2) + "\n")
            if not all(post_fault_checks.values()):
                raise SetupError("preview failure outcome/precondition not established: " + json.dumps(post_fault_checks, indent=2))

            browse_fault = runtime.browse_noninterference("stage2-browse-during-fault", origin, state_a, state_b, baseline, browse_start)

            runtime.release_preview_fault()
            restored_text = runtime.wait_picker_rows(
                "stage3-preview-restored", {"hp-1"}, need_marker=runtime.alpha_marker, exclude_marker=runtime.beta_marker
            )

            runtime.picker_key(origin, "enter", "stage4-confirm-A")
            new_controller = runtime.wait_new_controller(state_a, state_a.get("controller") or {})
            deadline = time.monotonic() + runtime.MAX_WAIT
            attached_text = ""
            poll_index = 0
            while time.monotonic() < deadline:
                poll_index += 1
                _, attached_text = runtime.pane_read(
                    f"stage4-attached-origin-check-{poll_index:02d}", origin.pane_id
                )
                if runtime.alpha_marker in attached_text and "hp: select an original live run" not in attached_text:
                    break
                time.sleep(0.25)
            else:
                runtime.save("stage4-attach-origin-timeout.txt", attached_text)
                raise SetupError("confirming A did not restore/display same A attachment within 30s")

            echo_line = f"pick-preview-echo-{runtime.run_id}"
            runtime.submit_line(origin, echo_line, "stage4-input-echo")
            echo_marker = f"PICKMULTI_ECHO:{runtime.token}:A:{echo_line}"
            echo_summary = runtime.wait_marker_everywhere(state_a["run"]["pane_id"], origin.pane_id, echo_marker, "stage4-echo")
            rec_a_after = runtime.wait_records_input("A", 1)

            rec_b_after = runtime.fixture_record_for("B")
            run_doc = runtime._read_json(state_a["path"] / "run.json") or {}
            ready_doc = runtime._read_json(state_a["path"] / "ready.json") or {}
            final_controller = runtime._read_json(state_a["path"] / "controller.json") or new_controller
            final_outer_ansi = runtime.tmux_capture("stage4-final-outer", color=True, allow_failure=False).stdout.decode("utf-8", "replace")
            final_outer_text = runtime.tmux_capture("stage4-final-outer-text", color=False, allow_failure=False).stdout.decode("utf-8", "replace")
            final_snap = runtime.snapshot_public("stage4-final-snapshot")
            final_a = runtime.pane_public("stage4-final-pane-A", state_a["run"]["pane_id"])
            final_b = runtime.pane_public("stage4-final-pane-B", state_b["run"]["pane_id"])
            agents_payload = runtime.socket_call("stage4-agent-list", "agent.list", {})
            agents = (agents_payload.get("result") or {}).get("agents", [])
            base_styles, final_styles = [], []
            for line in baseline["outer_ansi"].splitlines():
                base_styles.extend(_sgr_style(line, origin.label))
            for line in final_outer_ansi.splitlines():
                final_styles.extend(_sgr_style(line, origin.label))
            base_style = base_styles[0]["style"] if base_styles else None
            final_style = final_styles[0]["style"] if final_styles else None
            fence = runtime.fence_and_close_subscription(origin)
            violations = []
            for entry in fence.get("entries", []):
                seq = entry["seq"]
                if seq <= browse_start:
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
                    violations.append({"seq": seq, "payload": entry["payload"]})
            old_proc = (state_a.get("controller") or {}).get("process") or {}
            stage4 = {
                "controller_new_live": bool(new_controller and _live_process(new_controller["process"]["pid"], new_controller["process"]["start"])),
                "controller_host_origin": final_controller.get("pane_id") == origin.pane_id and final_controller.get("terminal_id") == origin.terminal_id,
                "old_A_controller_dead": not _live_process(old_proc.get("pid", -1), old_proc.get("start")),
                "same_A_run_id": run_doc.get("id") == state_a["run"]["id"],
                "same_A_name": run_doc.get("name") == state_a["run"]["name"],
                "same_A_pane": final_a.get("pane_id") == state_a["run"]["pane_id"],
                "same_A_tab": final_a.get("tab_id") == state_a["run"]["tab_id"],
                "same_A_terminal": final_a.get("terminal_id") == state_a["run"]["terminal_id"],
                "same_A_child": ready_doc.get("child") == state_a["ready"]["child"] and _live_process(state_a["ready"]["child"]["pid"], state_a["ready"]["child"]["start"]),
                "same_A_supervisor": ready_doc.get("supervisor") == state_a["ready"]["supervisor"] and _live_process(state_a["ready"]["supervisor"]["pid"], state_a["ready"]["supervisor"]["start"]),
                "A_fixture_live_same": _live_process(rec_a_after.get("pid"), rec_a_after.get("start")),
                "B_child_live_same": _live_process(state_b["ready"]["child"]["pid"], state_b["ready"]["child"]["start"]),
                "B_supervisor_live_same": _live_process(state_b["ready"]["supervisor"]["pid"], state_b["ready"]["supervisor"]["start"]),
                "B_fixture_live_same": _live_process(rec_b_after.get("pid"), rec_b_after.get("start")),
                "B_controller_absent": runtime._read_json(state_b["path"] / "controller.json") is None,
                "B_input_preserved_zero": rec_b_after.get("input_count") == 0,
                "A_input_count_one": rec_a_after.get("input_count") == 1,
                "two_run_dirs": len(runtime._run_dirs()) == 2,
                "two_startup_records": len(runtime.startup_files()) == 2,
                "counter_same": runtime._read_json(runtime.store_path / "counter.json") == baseline["counter"],
                "echo_visible": bool(echo_summary.get("settled")),
                "final_outer_text_has_echo": echo_marker in strip_ansi(final_outer_text.encode("utf-8")),
                "agents_two_on_A_B": len(agents) == 2 and sorted(a.get("pane_id") for a in agents) == sorted([state_a["run"]["pane_id"], state_b["run"]["pane_id"]]),
                "backing_B_preserved": runtime.beta_marker in runtime.pane_read("stage4-backing-B-preserved", state_b["run"]["pane_id"])[1] and runtime.beta_update not in runtime.pane_read("stage4-backing-B-update-check", state_b["run"]["pane_id"])[1],
                "final_public_focus_origin": [final_snap.get("focused_workspace_id"), final_snap.get("focused_tab_id"), final_snap.get("focused_pane_id")] == [origin.workspace_id, origin.tab_id, origin.pane_id],
                "outer_origin_style_retained": base_style is not None and final_style == base_style,
                "event_fences_valid": bool(fence.get("valid") and fence.get("fence1_seq") and fence.get("fence2_seq")),
                "focus_violations": violations,
                "proxy_fault_released": (runtime.proxy_snapshot().get("api") or {}).get("armed") is False,
                "proxy_dropped_only_target_reads": all(
                    d.get("method") == "pane.read" and (d.get("params") or {}).get("pane_id") == state_a["run"]["pane_id"]
                    for d in ((runtime.proxy_snapshot().get("api") or {}).get("dropped") or [])
                ),
            }
            stage4["matched"] = bool(
                stage4["controller_new_live"] and stage4["controller_host_origin"] and stage4["old_A_controller_dead"]
                and stage4["same_A_run_id"] and stage4["same_A_name"] and stage4["same_A_pane"]
                and stage4["same_A_tab"] and stage4["same_A_terminal"] and stage4["same_A_child"]
                and stage4["same_A_supervisor"] and stage4["A_fixture_live_same"] and stage4["B_child_live_same"]
                and stage4["B_supervisor_live_same"] and stage4["B_fixture_live_same"] and stage4["B_controller_absent"]
                and stage4["B_input_preserved_zero"] and stage4["A_input_count_one"] and stage4["two_run_dirs"]
                and stage4["two_startup_records"] and stage4["counter_same"] and stage4["echo_visible"]
                and stage4["final_outer_text_has_echo"] and stage4["agents_two_on_A_B"] and stage4["backing_B_preserved"]
                and stage4["final_public_focus_origin"] and stage4["outer_origin_style_retained"]
                and stage4["event_fences_valid"] and not stage4["focus_violations"]
                and stage4["proxy_fault_released"] and stage4["proxy_dropped_only_target_reads"]
            )
            stage3_restored = bool(runtime.alpha_marker in restored_text and runtime.beta_marker not in restored_text)
            summary = {
                "run_id": runtime.run_id,
                "resolution": resolution,
                "stage1": {
                    "preview_displayed": bool(preview_ok.get("matched")),
                    "pre_checks": pre_checks,
                    "baseline": {k: v for k, v in baseline.items() if k not in {"outer_ansi", "outer_text"}},
                },
                "stage2": {
                    "fault_checks": post_fault_checks,
                    "browse_noninterference": browse_fault,
                },
                "stage3": {
                    "explicit_unavailable_and_no_stale": True,
                    "preview_restored_after_release": stage3_restored,
                },
                "stage4": stage4,
                "all_stages_matched": bool(
                    preview_ok.get("matched") and all(pre_checks.values()) and all(post_fault_checks.values())
                    and browse_fault.get("matched") and stage3_restored and stage4["matched"]
                ),
            }
            summary["all_stages_matched"] = bool(
                preview_ok.get("matched") and all(pre_checks.values()) and all(post_fault_checks.values())
                and browse_fault.get("matched") and stage3_restored and stage4["matched"]
            )
            runtime.save("pick-preview-error-outcome-observations.json", json.dumps(summary, indent=2, default=str) + "\n")
            if not summary["all_stages_matched"]:
                raise AssertionError("PICK-PREVIEW-ERROR outcome stages not all matched")
        except BaseException as error:
            primary = error
        finally:
            cleanup = runtime.cleanup()
        if primary is not None:
            raise primary
        if not cleanup or not cleanup.get("ok"):
            raise AssertionError(f"owned named-session cleanup incomplete: {cleanup}")
