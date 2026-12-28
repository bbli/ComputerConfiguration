"""CLEAN-STOP-INCOMPLETE captured-evidence validator.

Consumes fresh public/API, owner-state, /proc, fault-gate and event artifacts
from the real original-Herdr/Neovim/offline-fixture procedure. It requires no
live Herdr access and does not modify product behavior.
"""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from typing import Any


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise AssertionError(f"artifact is not an object: {path}")
    return value


def _exact(record: Any, identity: Any) -> bool:
    return bool(isinstance(record, dict) and isinstance(identity, dict)
                and record.get("pid") == identity.get("pid")
                and str(record.get("start")) == str(identity.get("start")))


def _live(record: Any) -> bool:
    return bool(isinstance(record, dict) and record.get("state") not in (None, "Z"))


def _pane_keys(state: dict[str, Any]) -> set[tuple[Any, ...]]:
    return {
        (p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
        for p in (state.get("panes_global") or [])
    }


def _tab_ids(state: dict[str, Any], workspace: Any) -> set[Any]:
    return {tab.get("tab_id") for tab in ((state.get("tabs_by_workspace") or {}).get(workspace) or [])}


def _event_name(entry: Any) -> Any:
    if not isinstance(entry, dict):
        return None
    parsed = entry.get("parsed") or {}
    if not isinstance(parsed, dict):
        return None
    data = parsed.get("data")
    return parsed.get("event") or (data.get("type") if isinstance(data, dict) else None)


def _event_data(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        return {}
    parsed = entry.get("parsed") or {}
    data = parsed.get("data") if isinstance(parsed, dict) else None
    return data if isinstance(data, dict) else {}


def _select_run(state: dict[str, Any], origin: Any) -> tuple[str, dict[str, Any]]:
    matches = [
        (run_id, entry) for run_id, entry in (state.get("runs") or {}).items()
        if (entry.get("run") or {}).get("origin_tab_id") == origin
    ]
    if len(matches) != 1:
        raise AssertionError(f"expected exactly one origin run, got {len(matches)}")
    return matches[0]


class TestOriginStopIncomplete(unittest.TestCase):
    def test_origin_stop_incomplete(self) -> None:
        capture_map = os.environ.get("HP_ORIGIN_LIFECYCLE_CAPTURE_MAP")
        selected = _load(Path(capture_map)).get("CLEAN-STOP-INCOMPLETE") if capture_map else None
        capture_value = (
            selected or os.environ.get("HP_ORIGIN_CLOSE_CAPTURE_DIR")
            or os.environ.get("VERIFICATION_CAPTURE_DIR")
            or os.environ.get("CAPTURE_DIR")
        )
        if not capture_value:
            raise RuntimeError("capture directory environment binding is required")
        capture = Path(capture_value)
        self.assertTrue(capture.is_absolute(), "capture directory must be absolute")
        self.assertTrue(capture.is_dir(), "capture directory must exist")

        pre = _load(capture / "observer-pre-close.json")
        stop = _load(capture / "observer-stop-incomplete.json")
        focus = _load(capture / "observer-focus-selection.json")
        events_doc = _load(capture / "observer-events.json")
        fixture = _load(capture / "fixture.json")

        # ---------------- Stage 1: precondition identity and control ---------
        self.assertTrue(pre.get("settled"), pre.get("assessment", {}).get("reasons"))
        self.assertTrue(pre.get("assessment", {}).get("checks")
                        and all(pre["assessment"]["checks"].values()),
                        pre.get("assessment", {}).get("reasons"))
        session = pre.get("session_entry") or {}
        self.assertIs(session.get("running"), True)
        self.assertTrue(pre.get("socket_path") and pre.get("session_dir") and pre.get("state_root"))
        snapshot = pre.get("snapshot_state") or {}
        self.assertTrue(snapshot, "valid normalized snapshot required")
        self.assertIsNone((pre.get("snapshot") or {}).get("error_status"))
        helper_identity = (pre.get("helper") or {}).get("identity")
        helper_record = (pre.get("helper") or {}).get("record")
        self.assertIsInstance(helper_identity, dict)
        self.assertTrue(_live(helper_record) and _exact(helper_record, helper_identity),
                        "helper exact identity must be live before close")

        origin = pre.get("origin") or {}
        origin_pane = origin.get("pane") or {}
        origin_tab = pre.get("requested_origin_tab_id")
        origin_pane_id = pre.get("requested_origin_pane_id")
        origin_terminal = origin_pane.get("terminal_id")
        workspace = origin_pane.get("workspace_id")
        self.assertTrue(origin_tab and origin_pane_id and origin_terminal and workspace)
        self.assertEqual(origin_pane.get("pane_id"), origin_pane_id)
        self.assertEqual(origin_pane.get("tab_id"), origin_tab)
        self.assertIn("-- TERMINAL --", origin.get("rendered_text") or "")
        for role in ("nvim_candidates", "client_candidates", "control_candidates"):
            self.assertTrue(any(_live(record) for record in origin.get(role) or []),
                            f"live {role} witness missing")
        self.assertIn(snapshot.get("focused_pane_id"), {origin_pane_id})

        ordinary = pre.get("ordinary") or {}
        ordinary_tab = ordinary.get("tab") or {}
        ordinary_panes = ordinary.get("panes") or []
        ordinary_tab_id = ordinary_tab.get("tab_id")
        ordinary_pane_id = ordinary_panes[0].get("pane_id") if ordinary_panes else None
        ordinary_terminal = ordinary_panes[0].get("terminal_id") if ordinary_panes else None
        self.assertTrue(ordinary_tab_id and ordinary_pane_id and ordinary_terminal)
        self.assertEqual(ordinary_tab.get("workspace_id"), workspace)
        self.assertNotIn(ordinary_tab_id, {origin_tab})
        self.assertNotIn(ordinary_terminal, {origin_terminal})
        self.assertTrue(_live(ordinary.get("shell_record")), "ordinary shell process witness missing")

        run_id, entry = _select_run(pre, origin_tab)
        run = entry.get("run") or {}
        files = entry.get("files") or {}
        backing_b, backing_p, backing_t = run.get("tab_id"), run.get("pane_id"), run.get("terminal_id")
        self.assertTrue(backing_b and backing_p and backing_t)
        self.assertEqual(run.get("id"), run_id)
        self.assertEqual(run.get("origin_tab_id"), origin_tab)
        self.assertEqual(run.get("workspace_id"), workspace)
        self.assertEqual(run.get("pane_id"), backing_p)
        self.assertNotIn(backing_b, {origin_tab, ordinary_tab_id})
        self.assertNotEqual(backing_t, origin_terminal)
        self.assertNotEqual(backing_t, ordinary_terminal)
        self.assertIn(origin_terminal, run.get("origin_hosts") or [])
        self.assertEqual(set(pre.get("run_dirs") or []), {run_id})
        self.assertEqual(((pre.get("associations") or {}).get(origin_tab) or {}).get("tab_id"), backing_b)

        tabs_w = (pre.get("tabs_by_workspace") or {}).get(workspace) or []
        self.assertEqual({tab.get("tab_id") for tab in tabs_w}, {origin_tab, backing_b, ordinary_tab_id})
        self.assertEqual({p.get("pane_id") for p in (pre.get("panes_global") or []) if p.get("tab_id") == backing_b}, {backing_p})
        self.assertTrue(all(entry.get("dedicated_checks", {}).values()), entry.get("dedicated_checks"))
        self.assertIs(entry.get("dedicated_ok"), True)
        self.assertEqual((entry.get("pane") or {}).get("pane_id"), backing_p)
        self.assertEqual((entry.get("pane") or {}).get("terminal_id"), backing_t)
        self.assertEqual((entry.get("pane") or {}).get("tab_id"), backing_b)
        self.assertEqual((entry.get("process_info") or {}).get("shell_pid"),
                         (entry.get("supervisor_identity") or {}).get("pid"))
        self.assertEqual(entry.get("leaf_command"), run.get("command"))
        ready = files.get("ready.json") or {}
        admission = files.get("admission.json") or {}
        supervisor_identity = entry.get("supervisor_identity") or {}
        child_identity = entry.get("child_identity") or {}
        self.assertEqual(ready.get("run_id"), run_id)
        self.assertEqual(admission.get("run_id"), run_id)
        self.assertEqual(ready.get("child"), admission.get("child"))
        self.assertEqual(ready.get("supervisor"), admission.get("supervisor"))
        self.assertEqual(ready.get("child"), child_identity)
        self.assertEqual(ready.get("supervisor"), supervisor_identity)
        self.assertTrue(_live(entry.get("supervisor_record"))
                        and _exact(entry.get("supervisor_record"), supervisor_identity))
        self.assertTrue(_live(entry.get("child_record"))
                        and _exact(entry.get("child_record"), child_identity))
        controller_doc = entry.get("controller_doc") or {}
        controller_identity = entry.get("controller_identity") or {}
        self.assertEqual(controller_doc.get("pane_id"), origin_pane_id)
        self.assertEqual(controller_doc.get("terminal_id"), origin_terminal)
        self.assertTrue(_live(entry.get("controller_record"))
                        and _exact(entry.get("controller_record"), controller_identity))
        for absent in ("result.json", "failure.json", "withdrawn.json", "retirement.json",
                       "stop.json", "stop-result.json", "retirement-status.json", "replacement.json"):
            self.assertNotIn(absent, files, f"unexpected pre-close {absent}")

        self.assertEqual(fixture.get("pid"), child_identity.get("pid"))
        self.assertEqual(str(fixture.get("start")), str(child_identity.get("start")))
        self.assertEqual((pre.get("fixture") or {}).get("identity"), child_identity)
        self.assertTrue(_live((pre.get("fixture") or {}).get("process"))
                        and _exact((pre.get("fixture") or {}).get("process"), child_identity))
        self.assertIs(fixture.get("stdin_isatty"), True)
        self.assertIs(fixture.get("stdout_isatty"), True)
        self.assertIs(fixture.get("stderr_isatty"), True)

        activation = ((pre.get("fault") or {}).get("activation") or {})
        self.assertEqual(activation.get("phase"), "active")
        self.assertIs(activation.get("signal_pidfd_send_signal_replaced"), True)
        self.assertEqual(activation.get("pid"), supervisor_identity.get("pid"))
        self.assertEqual(str(activation.get("start")), str(supervisor_identity.get("start")))
        self.assertEqual(str(Path(activation.get("run_path") or "").resolve()),
                         str(Path(entry.get("dir") or "").resolve()))
        self.assertFalse((((pre.get("fault") or {}).get("signal_attempts") or {}).get("attempts")))

        # ---------------- Stage 2: explicit destructive close, L preserved ----
        self.assertEqual((capture / "native-close.status").read_text(encoding="utf-8").strip(), "0")
        close_stdout = json.loads((capture / "native-close.stdout").read_text(encoding="utf-8"))
        self.assertEqual((close_stdout.get("result") or {}).get("type"), "ok")
        self.assertTrue((capture / "native-close.stderr").exists())
        close_start_ns = int((capture / "native-close-start.ns").read_text(encoding="utf-8").strip())
        close_end_ns = int((capture / "native-close-end.ns").read_text(encoding="utf-8").strip())
        self.assertLessEqual(pre.get("time_ns", 0), close_start_ns)
        self.assertLessEqual(close_start_ns, close_end_ns)

        stop_files = (((stop.get("runs") or {}).get(run_id) or {}).get("files") or {})
        stop_mtimes = (((stop.get("runs") or {}).get(run_id) or {}).get("file_mtimes_ns") or {})
        retirement = stop_files.get("retirement.json") or {}
        self.assertEqual(retirement.get("run_id"), run_id)
        self.assertEqual((retirement.get("evidence") or {}).get("classification"), "closed")
        self.assertEqual((retirement.get("evidence") or {}).get("origin_tab_id"), origin_tab)
        self.assertIn(origin_terminal, (retirement.get("evidence") or {}).get("host_terminals") or [])
        self.assertGreaterEqual(stop_mtimes.get("retirement.json", 0), close_start_ns)
        stop_panes = stop.get("panes_global") or []
        self.assertFalse(any(p.get("tab_id") == origin_tab or p.get("pane_id") == origin_pane_id
                             or p.get("terminal_id") == origin_terminal for p in stop_panes))
        self.assertFalse(any(tab.get("tab_id") == origin_tab
                             for tab in ((stop.get("tabs_by_workspace") or {}).get(workspace) or [])))
        self.assertTrue(any(p.get("pane_id") == backing_p and p.get("terminal_id") == backing_t
                            and p.get("tab_id") == backing_b for p in stop_panes))
        stop_tabs_w = (stop.get("tabs_by_workspace") or {}).get(workspace) or []
        self.assertTrue(any(tab.get("tab_id") == ordinary_tab_id for tab in stop_tabs_w))
        self.assertTrue(any(p.get("pane_id") == ordinary_pane_id and p.get("terminal_id") == ordinary_terminal
                            for p in stop_panes))

        # ---------------- Stage 3: bounded stop incomplete, truthful state ----
        stop_assessment = stop.get("assessment") or {}
        self.assertIs(stop.get("settled"), True)
        self.assertIs(stop_assessment.get("positive_complete"), True)
        self.assertIs(stop_assessment.get("contradiction_observed"), False)
        self.assertTrue(stop_assessment.get("checks") and all(stop_assessment["checks"].values()),
                        stop_assessment.get("reasons"))
        stop_request = stop_files.get("stop.json") or {}
        self.assertEqual(stop_request.get("run_id"), run_id)
        stop_result = stop_files.get("stop-result.json") or {}
        self.assertEqual(stop_result.get("run_id"), run_id)
        self.assertEqual(stop_result.get("child"), child_identity)
        self.assertIs(stop_result.get("complete"), False)
        self.assertIs(stop_result.get("original_reaped"), False)
        self.assertIsInstance(stop_result.get("reason"), str)
        self.assertTrue(stop_result.get("reason", "").strip())
        status = stop_files.get("retirement-status.json") or {}
        self.assertEqual(status.get("run_id"), run_id)
        self.assertEqual(status.get("origin_tab_id"), origin_tab)
        self.assertEqual(status.get("stage"), "stop")
        self.assertIs(status.get("complete"), False)
        self.assertIsInstance(status.get("reason"), str)
        self.assertTrue(status.get("reason", "").strip())
        self.assertEqual(status.get("resources"), {
            "workspace_id": workspace, "tab_id": backing_b,
            "pane_id": backing_p, "terminal_id": backing_t,
        })
        for absent in ("result.json", "withdrawn.json", "failure.json", "replacement.json"):
            self.assertNotIn(absent, stop_files, f"unexpected post-close {absent}")

        stop_helper = stop.get("helper") or {}
        self.assertEqual(stop_helper.get("identity"), helper_identity)
        self.assertTrue(_live(stop_helper.get("record"))
                        and _exact(stop_helper.get("record"), helper_identity))
        reconcile = stop.get("reconcile_status") or {}
        self.assertIs((reconcile.get("content") or {}).get("ok"), True)
        self.assertIsNotNone(reconcile.get("time_ns"))
        self.assertGreaterEqual(reconcile.get("time_ns"), close_start_ns)
        self.assertEqual((stop.get("fixture") or {}).get("identity"), child_identity)
        self.assertTrue(_live((stop.get("fixture") or {}).get("process"))
                        and _exact((stop.get("fixture") or {}).get("process"), child_identity))
        stop_entry = (stop.get("runs") or {}).get(run_id) or {}
        self.assertTrue(_live(stop_entry.get("supervisor_record"))
                        and _exact(stop_entry.get("supervisor_record"), supervisor_identity))
        self.assertIs(stop_entry.get("dedicated_ok"), True)
        stop_pane = stop_entry.get("pane") or {}
        self.assertEqual(stop_pane.get("pane_id"), backing_p)
        self.assertEqual(stop_pane.get("tab_id"), backing_b)
        self.assertEqual(stop_pane.get("workspace_id"), workspace)
        self.assertEqual(stop_pane.get("terminal_id"), backing_t)
        self.assertEqual((stop_entry.get("process_info") or {}).get("shell_pid"), supervisor_identity.get("pid"))
        self.assertEqual(stop_entry.get("leaf_command"), run.get("command"))
        self.assertTrue(any(p.get("pane_id") == backing_p and p.get("terminal_id") == backing_t
                            and p.get("tab_id") == backing_b for p in stop.get("panes_global") or []))
        self.assertTrue(any(tab.get("tab_id") == backing_b for tab in stop_tabs_w))
        self.assertTrue(any(tab.get("tab_id") == ordinary_tab_id for tab in stop_tabs_w))

        stop_activation = ((stop.get("fault") or {}).get("activation") or {})
        self.assertEqual(stop_activation.get("phase"), "active")
        self.assertEqual(stop_activation.get("pid"), supervisor_identity.get("pid"))
        self.assertEqual(str(stop_activation.get("start")), str(supervisor_identity.get("start")))
        attempts_doc = (stop.get("fault") or {}).get("signal_attempts") or {}
        attempts = attempts_doc.get("attempts") if isinstance(attempts_doc, dict) else []
        self.assertTrue(any(
            isinstance(attempt, dict)
            and attempt.get("pid") == supervisor_identity.get("pid")
            and str(attempt.get("start")) == str(supervisor_identity.get("start"))
            and attempt.get("signal") == 15
            and attempt.get("delivered") is False
            and attempt.get("completion_emitted") is False
            and attempt.get("time_ns", 0) >= close_start_ns
            for attempt in (attempts or [])
        ), "controlled SIGTERM attempt by exact supervisor missing")

        # ---------------- Stage 4: residual backing selection stays on P -----
        focus_assessment = focus.get("assessment") or {}
        self.assertIs(focus.get("settled"), True)
        self.assertIs(focus_assessment.get("positive_complete"), True)
        self.assertIs(focus_assessment.get("contradiction_observed"), False)
        self.assertTrue(focus_assessment.get("checks")
                        and all(focus_assessment["checks"].values()),
                        focus_assessment.get("reasons"))
        subscription = events_doc.get("subscription") or {}
        self.assertIs(subscription.get("started"), True)
        self.assertEqual((subscription.get("ack") or {}).get("result", {}).get("type"), "subscription_started")
        events = events_doc.get("events") or []
        self.assertTrue(events, "event subscription retained no raw events")

        baseline_focus = focus.get("baseline_focus") or {}
        baseline_request = baseline_focus.get("request") or {}
        self.assertEqual(baseline_request.get("method"), "pane.focus")
        self.assertEqual((baseline_request.get("params") or {}).get("pane_id"), ordinary_pane_id)
        self.assertIsNone(baseline_request.get("error"))
        self.assertIsNotNone(baseline_request.get("response"))
        baseline_event = baseline_focus.get("event")
        if baseline_event is not None:
            self.assertEqual(_event_name(baseline_event), "pane_focused")
            self.assertEqual(_event_data(baseline_event).get("pane_id"), ordinary_pane_id)
            self.assertGreaterEqual(baseline_event.get("receive_time_ns", 0), baseline_request.get("time_ns", 0))
        self.assertEqual((baseline_focus.get("snapshot_state") or {}).get("focused_pane_id"), ordinary_pane_id)
        baseline_quiescence = baseline_focus.get("quiescence") or {}
        self.assertIs(baseline_quiescence.get("topology_stable"), True)
        self.assertIs(baseline_quiescence.get("two_fresh_reconciles_after_baseline"), True)
        self.assertIs(baseline_quiescence.get("focus_status_unchanged"), True)
        self.assertGreaterEqual(len(set(baseline_quiescence.get("two_reconcile_times_ns") or [])), 2)

        selection = focus.get("selection") or {}
        selection_requests = selection.get("requests") or []
        self.assertEqual(len(selection_requests), 1, "exactly one selection focus request expected")
        selection_request = selection_requests[0]
        self.assertEqual(selection_request.get("method"), "pane.focus")
        self.assertEqual((selection_request.get("params") or {}).get("pane_id"), backing_p)
        self.assertIsNone(selection_request.get("error"))
        self.assertIsNotNone(selection_request.get("response"))
        selection_start_ns = selection_request.get("time_ns")
        selection_event = selection.get("event")
        self.assertEqual(_event_name(selection_event), "pane_focused")
        self.assertEqual(_event_data(selection_event).get("pane_id"), backing_p)
        if "workspace_id" in _event_data(selection_event):
            self.assertEqual(_event_data(selection_event).get("workspace_id"), workspace)
        self.assertGreaterEqual(selection_event.get("receive_time_ns", 0), selection_start_ns)
        post_selection = [e for e in events if e.get("receive_time_ns", 0) >= selection_start_ns]
        focused_events = [e for e in post_selection if _event_name(e) == "pane_focused"]
        self.assertTrue(focused_events)
        self.assertTrue(all(_event_data(e).get("pane_id") == backing_p for e in focused_events),
                        "transfer to another pane occurred during selection")
        self.assertFalse(any(_event_name(e) in {"pane.created", "pane.closed", "tab.created", "tab.closed"}
                             for e in post_selection),
                         "pane/tab creation or closure occurred during selection")

        final = focus.get("final") or {}
        final_snapshot = final.get("snapshot_state") or {}
        self.assertEqual(final_snapshot.get("focused_pane_id"), backing_p)
        self.assertEqual(final_snapshot.get("focused_tab_id"), backing_b)
        final_panes = final.get("panes_global") or []
        self.assertTrue(any(p.get("pane_id") == backing_p and p.get("terminal_id") == backing_t
                            and p.get("tab_id") == backing_b and p.get("workspace_id") == workspace
                            for p in final_panes))
        self.assertEqual(_pane_keys(final), _pane_keys(stop),
                         "workspace pane topology changed during focus selection")
        self.assertEqual(_tab_ids(final, workspace), _tab_ids(stop, workspace),
                         "workspace tab topology changed during focus selection")
        self.assertTrue(any(tab.get("tab_id") == ordinary_tab_id
                            for tab in ((final.get("tabs_by_workspace") or {}).get(workspace) or [])))
        self.assertTrue(any(p.get("pane_id") == ordinary_pane_id and p.get("terminal_id") == ordinary_terminal
                            for p in final_panes))
        self.assertEqual(set(final.get("run_dirs") or []), set(stop.get("run_dirs") or []))
        self.assertEqual(final.get("counter"), stop.get("counter"))
        final_files = (((final.get("runs") or {}).get(run_id) or {}).get("files") or {})
        self.assertNotIn("replacement.json", final_files)
        for absent in ("result.json", "withdrawn.json", "failure.json"):
            self.assertNotIn(absent, final_files)
        final_status = final_files.get("retirement-status.json") or {}
        self.assertEqual(final_status.get("run_id"), run_id)
        self.assertEqual(final_status.get("origin_tab_id"), origin_tab)
        self.assertEqual(final_status.get("stage"), "stop")
        self.assertIs(final_status.get("complete"), False)
        self.assertIsInstance(final_status.get("reason"), str)
        self.assertTrue(final_status.get("reason", "").strip())
        self.assertEqual(final_status.get("resources"), {
            "workspace_id": workspace, "tab_id": backing_b,
            "pane_id": backing_p, "terminal_id": backing_t,
        })

        final_helper = final.get("helper") or {}
        self.assertEqual(final_helper.get("identity"), helper_identity)
        self.assertTrue(_live(final_helper.get("record"))
                        and _exact(final_helper.get("record"), helper_identity))
        final_reconcile = final.get("reconcile_status") or {}
        self.assertIs((final_reconcile.get("content") or {}).get("ok"), True)
        updates = focus.get("reconcile_updates_after_selection") or []
        fresh_times = sorted({int(update["time_ns"]) for update in updates
                              if update.get("ok") is True
                              and isinstance(update.get("time_ns"), int)
                              and update.get("time_ns") >= selection_start_ns})
        self.assertGreaterEqual(len(fresh_times), 2,
                                "need two distinct fresh healthy reconcile updates after selection")
        self.assertIsNotNone(final_reconcile.get("time_ns"))
        self.assertGreaterEqual(final_reconcile.get("time_ns"), selection_start_ns)

        before_focus_status = focus.get("focus_status_before_selection") or {}
        after_focus_status = final.get("focus_status") or {}
        self.assertEqual(before_focus_status.get("exists"), after_focus_status.get("exists"))
        if before_focus_status.get("exists") is False:
            self.assertFalse(after_focus_status.get("exists"))
        else:
            self.assertEqual(before_focus_status.get("mtime_ns"), after_focus_status.get("mtime_ns"))
            self.assertEqual(before_focus_status.get("content"), after_focus_status.get("content"))
        self.assertFalse(after_focus_status.get("exists") is True
                         and isinstance(after_focus_status.get("content"), dict)
                         and after_focus_status["content"].get("ok") is False)

        # The elapsed bounded window is a recorded observation, not a fixed sleep.
        self.assertGreaterEqual(stop.get("time_ns", 0), close_start_ns)
        self.assertGreaterEqual(focus.get("time_ns", 0), selection_start_ns)


if __name__ == "__main__":
    unittest.main()
