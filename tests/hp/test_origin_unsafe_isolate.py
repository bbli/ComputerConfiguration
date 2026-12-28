"""CLEAN-UNSAFE-ISOLATE captured-evidence validator.

Consumes fresh raw public-API, owner-state, /proc, event, proxy, fixture and
driver artifacts from the real original-Herdr/private-tmux/clean-Neovim
procedure. It requires no live Herdr access and does not modify product
behavior.
"""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from typing import Any


FORBIDDEN_MUTATIONS = {
    "pane.close", "pane.release_agent", "pane.focus", "pane.move",
    "pane.split", "pane.send_text", "pane.send_keys", "pane.run", "pane.resize",
    "pane.rename", "tab.create", "tab.close", "tab.move", "tab.rename",
}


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


def _pane_keys(state: dict[str, Any], workspace: str) -> set[tuple[Any, ...]]:
    return {
        (p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
        for p in (state.get("panes_global") or [])
        if p.get("workspace_id") == workspace
    }


def _tab_ids(state: dict[str, Any], workspace: str) -> set[Any]:
    return {
        tab.get("tab_id")
        for tab in ((state.get("tabs_by_workspace") or {}).get(workspace) or [])
    }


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


def _find_fixture(state: dict[str, Any], child_identity: dict[str, Any]) -> dict[str, Any] | None:
    for fixture in (state.get("fixtures") or {}).values():
        if fixture.get("identity") == child_identity:
            return fixture
    return None


def _proxy_requests(path: Path) -> list[dict[str, Any]]:
    doc = _load(path)
    value = doc.get("requests") or []
    return [entry for entry in value if isinstance(entry, dict)]


def _response_shell_pid(entry: dict[str, Any]) -> Any:
    response = entry.get("response") or {}
    payload = response.get("json")
    if not isinstance(payload, dict) and isinstance(response.get("raw"), str):
        try:
            payload = json.loads(response["raw"])
        except ValueError:
            payload = None
    if not isinstance(payload, dict):
        return None
    result = payload.get("result")
    info = result.get("process_info") if isinstance(result, dict) else None
    return info.get("shell_pid") if isinstance(info, dict) else None


class TestOriginUnsafeIsolate(unittest.TestCase):
    def test_origin_unsafe_isolate(self) -> None:
        capture_map = os.environ.get("HP_ORIGIN_LIFECYCLE_CAPTURE_MAP")
        selected = _load(Path(capture_map)).get("CLEAN-UNSAFE-ISOLATE") if capture_map else None
        capture_value = (
            selected or os.environ.get("VERIFIER_UNSAFE_ISOLATE_CAPTURE_DIR")
            or os.environ.get("VERIFICATION_CAPTURE_DIR")
            or os.environ.get("CAPTURE_DIR")
        )
        if not capture_value:
            raise RuntimeError("capture directory environment binding is required")
        capture = Path(capture_value)
        self.assertTrue(capture.is_absolute(), "capture directory must be absolute")
        self.assertTrue(capture.is_dir(), "capture directory must exist")

        driver = _load(capture / "driver-status.json")
        self.assertIs(driver.get("ok"), True, driver.get("error"))

        pre = _load(capture / "observer-pre-close.json")
        stop = _load(capture / "observer-stop.json")
        focus = _load(capture / "observer-focus-selection.json")
        events_doc = _load(capture / "observer-events.json")
        proxy_pre = _proxy_requests(capture / "proxy-state-pre-close.json")
        proxy_stop = _proxy_requests(capture / "proxy-state-stop.json")
        proxy_final = _proxy_requests(capture / "proxy-state-final.json")

        # ---------------- Stage 1: precondition / exact A-only unsafe -------
        self.assertTrue(pre.get("session_entry", {}).get("running"))
        self.assertTrue(pre.get("real_socket") and pre.get("proxy_socket")
                        and pre.get("session_dir") and pre.get("state_root"))
        snapshot = pre.get("snapshot_state") or {}
        self.assertTrue(snapshot, "valid normalized snapshot required")
        self.assertIsNone((pre.get("snapshot") or {}).get("error_status"))
        helper_identity = (pre.get("helper") or {}).get("identity")
        helper_record = (pre.get("helper") or {}).get("record")
        self.assertIsInstance(helper_identity, dict)
        self.assertTrue(_live(helper_record) and _exact(helper_record, helper_identity))

        origin = pre.get("origin") or {}
        origin_pane = origin.get("pane") or {}
        workspace = pre.get("requested_workspace_id")
        origin_tab = pre.get("requested_origin_tab_id")
        origin_pane_id = pre.get("requested_origin_pane_id")
        origin_terminal = origin_pane.get("terminal_id")
        self.assertTrue(workspace and origin_tab and origin_pane_id and origin_terminal)
        self.assertEqual(origin_pane.get("pane_id"), origin_pane_id)
        self.assertEqual(origin_pane.get("tab_id"), origin_tab)
        self.assertEqual(origin_pane.get("workspace_id"), workspace)
        self.assertIn("-- TERMINAL --", origin.get("rendered_text") or "")
        self.assertTrue(any(_live(r) for r in origin.get("nvim_candidates") or []))
        self.assertGreaterEqual(len([r for r in origin.get("client_candidates") or [] if _live(r)]), 2)

        ordinary = pre.get("ordinary") or {}
        ordinary_tab = ordinary.get("tab") or {}
        ordinary_panes = ordinary.get("panes") or []
        ordinary_tab_id = pre.get("requested_ordinary_tab_id")
        ordinary_pane_id = pre.get("requested_ordinary_pane_id")
        ordinary_terminal = pre.get("requested_ordinary_terminal_id")
        self.assertTrue(ordinary_tab_id and ordinary_pane_id and ordinary_terminal)
        self.assertEqual(ordinary_tab.get("tab_id"), ordinary_tab_id)
        self.assertEqual(ordinary_tab.get("workspace_id"), workspace)
        self.assertNotIn(ordinary_tab_id, {origin_tab})
        self.assertNotIn(ordinary_terminal, {origin_terminal})
        self.assertTrue(any(p.get("pane_id") == ordinary_pane_id
                            and p.get("terminal_id") == ordinary_terminal
                            and p.get("tab_id") == ordinary_tab_id for p in ordinary_panes))
        self.assertTrue(_live(ordinary.get("shell_record")))
        self.assertIsNotNone(ordinary.get("process_info"))

        runs = pre.get("runs") or {}
        self.assertEqual(len(runs), 2)
        self.assertEqual(len(pre.get("run_dirs") or []), 2)
        target = (pre.get("proxy") or {}).get("target") or {}
        a_id = target.get("run_id")
        self.assertIn(a_id, runs)
        b_id = next(rid for rid in runs if rid != a_id)
        a_entry, b_entry = runs[a_id], runs[b_id]
        a_run, b_run = a_entry.get("run") or {}, b_entry.get("run") or {}
        self.assertNotEqual(a_run.get("id"), b_run.get("id"))
        self.assertNotEqual(a_run.get("name"), b_run.get("name"))
        self.assertEqual({a_run.get("name"), b_run.get("name")}, {"hp-1", "hp-2"})
        backing_tab = a_run.get("tab_id")
        self.assertTrue(backing_tab and backing_tab == b_run.get("tab_id"))
        self.assertNotIn(backing_tab, {origin_tab, ordinary_tab_id})

        tabs_w = _tab_ids(pre, workspace)
        self.assertEqual(tabs_w, {origin_tab, backing_tab, ordinary_tab_id})
        a_pane_id = a_run.get("pane_id")
        a_terminal = a_run.get("terminal_id")
        b_pane_id = b_run.get("pane_id")
        b_terminal = b_run.get("terminal_id")
        self.assertTrue(a_pane_id and a_terminal and b_pane_id and b_terminal)
        self.assertEqual(len({a_pane_id, b_pane_id}), 2)
        self.assertEqual(len({a_terminal, b_terminal}), 2)
        expected_panes = {
            (origin_pane_id, origin_terminal, origin_tab, workspace),
            (ordinary_pane_id, ordinary_terminal, ordinary_tab_id, workspace),
            (a_pane_id, a_terminal, backing_tab, workspace),
            (b_pane_id, b_terminal, backing_tab, workspace),
        }
        self.assertEqual(_pane_keys(pre, workspace), expected_panes)

        for rid, entry in ((a_id, a_entry), (b_id, b_entry)):
            run = entry.get("run") or {}
            self.assertEqual(run.get("id"), rid)
            self.assertEqual(run.get("origin_tab_id"), origin_tab)
            self.assertEqual(run.get("workspace_id"), workspace)
            self.assertIn(origin_terminal, run.get("origin_hosts") or [])
            self.assertTrue(entry.get("dedicated_ok"), entry.get("dedicated_checks"))
            self.assertTrue(all((entry.get("dedicated_checks") or {}).values()))
            ready = (entry.get("files") or {}).get("ready.json") or {}
            admission = (entry.get("files") or {}).get("admission.json") or {}
            supervisor = entry.get("supervisor_identity") or {}
            child = entry.get("child_identity") or {}
            self.assertEqual(ready.get("run_id"), rid)
            self.assertEqual(admission.get("run_id"), rid)
            self.assertEqual(ready.get("child"), admission.get("child"))
            self.assertEqual(ready.get("supervisor"), admission.get("supervisor"))
            self.assertEqual(ready.get("child"), child)
            self.assertEqual(ready.get("supervisor"), supervisor)
            self.assertTrue(_live(entry.get("supervisor_record"))
                            and _exact(entry.get("supervisor_record"), supervisor))
            self.assertTrue(_live(entry.get("child_record"))
                            and _exact(entry.get("child_record"), child))
            self.assertEqual((entry.get("process_info") or {}).get("shell_pid"), supervisor.get("pid"))
            self.assertEqual(entry.get("leaf_command"), run.get("command"))
            cdoc = entry.get("controller_doc") or {}
            cid = entry.get("controller_identity") or {}
            self.assertEqual(cdoc.get("pane_id"), origin_pane_id)
            self.assertEqual(cdoc.get("terminal_id"), origin_terminal)
            self.assertTrue(_live(entry.get("controller_record"))
                            and _exact(entry.get("controller_record"), cid))
            fixture = _find_fixture(pre, child)
            self.assertIsNotNone(fixture, f"{rid}: fixture child identity absent")
            fixture = fixture or {}
            rec = fixture.get("record") or {}
            self.assertEqual(rec.get("pid"), child.get("pid"))
            self.assertEqual(str(rec.get("start")), str(child.get("start")))
            self.assertTrue(_live(fixture.get("process"))
                            and _exact(fixture.get("process"), fixture.get("identity")))
            self.assertIs(rec.get("stdin_isatty"), True)
            self.assertIs(rec.get("stdout_isatty"), True)
            self.assertIs(rec.get("stderr_isatty"), True)
            files = entry.get("files") or {}
            for absent in ("result.json", "failure.json", "withdrawn.json", "retirement.json",
                           "stop.json", "stop-result.json", "retirement-status.json", "replacement.json"):
                self.assertNotIn(absent, files, f"{rid}: unexpected pre-close {absent}")

        proxy_process = (pre.get("proxy") or {}).get("process") or {}
        proxy_record = (pre.get("proxy") or {}).get("process_record")
        self.assertTrue(_live(proxy_record) and _exact(proxy_record, proxy_process))
        a_supervisor = a_entry.get("supervisor_identity") or {}
        b_supervisor = b_entry.get("supervisor_identity") or {}
        self.assertEqual(target.get("phase"), "active")
        self.assertEqual(target.get("run_id"), a_id)
        self.assertEqual(target.get("pane_id"), a_pane_id)
        self.assertEqual(target.get("terminal_id"), a_terminal)
        self.assertEqual(target.get("tab_id"), backing_tab)
        self.assertEqual(target.get("workspace_id"), workspace)
        self.assertTrue(_exact(target.get("helper"), helper_identity))
        self.assertEqual(target.get("expected_shell_pid"), a_supervisor.get("pid"))
        self.assertNotEqual(target.get("synthetic_shell_pid"), target.get("expected_shell_pid"))
        self.assertGreaterEqual(target.get("time_ns", 0), proxy_process.get("time_ns", 0))
        first_launch = driver.get("first_hp_launch_ns")
        self.assertIsInstance(first_launch, int)
        self.assertLessEqual(proxy_process.get("time_ns", 0), first_launch)
        close_start_ns = int((capture / "native-close-start.ns").read_text(encoding="utf-8").strip())
        self.assertLessEqual(target.get("time_ns", 0), close_start_ns)
        self.assertLessEqual(pre.get("time_ns", 0), close_start_ns)

        transformed_a = [
            entry for entry in proxy_pre
            if _exact((entry.get("peer") or {}).get("identity"), helper_identity)
            and entry.get("method") == "pane.process_info"
            and (entry.get("params") or {}).get("pane_id") == a_pane_id
            and entry.get("action") == "intercept-transform"
            and (entry.get("response") or {}).get("synthetic") is True
            and _response_shell_pid(entry) == target.get("synthetic_shell_pid")
        ]
        self.assertTrue(transformed_a, "helper did not receive targeted unsafe A identity before close")
        self.assertTrue(any(
            ((entry.get("response") or {}).get("original_json") or {}).get("result", {}).get("process_info", {}).get("shell_pid")
            == a_supervisor.get("pid")
            for entry in transformed_a
        ), "original A response did not carry the real supervisor shell_pid")
        forwarded_b = [
            entry for entry in proxy_pre
            if _exact((entry.get("peer") or {}).get("identity"), helper_identity)
            and entry.get("method") == "pane.process_info"
            and (entry.get("params") or {}).get("pane_id") == b_pane_id
            and entry.get("action") == "forward"
            and not (entry.get("response") or {}).get("synthetic")
            and _response_shell_pid(entry) == b_supervisor.get("pid")
        ]
        self.assertTrue(forwarded_b, "valid B identity was not forwarded unchanged to helper")
        self.assertFalse(any(
            _exact((entry.get("peer") or {}).get("identity"), helper_identity)
            and entry.get("method") == "pane.process_info"
            and (entry.get("params") or {}).get("pane_id") == b_pane_id
            and entry.get("action") == "intercept-transform"
            for entry in proxy_pre
        ), "B observation was altered")

        # ---------------- Stage 2: explicit close, B complete, A incomplete --
        self.assertEqual((capture / "native-close.status").read_text(encoding="utf-8").strip(), "0")
        close_stdout = json.loads((capture / "native-close.stdout").read_text(encoding="utf-8"))
        self.assertEqual((close_stdout.get("result") or {}).get("type"), "ok")
        self.assertTrue((capture / "native-close.stderr").exists())
        close_end_ns = int((capture / "native-close-end.ns").read_text(encoding="utf-8").strip())
        self.assertLessEqual(close_start_ns, close_end_ns)
        outcomes_visible_ns = stop.get("outcomes_visible_ns")
        self.assertIsInstance(outcomes_visible_ns, int)
        self.assertGreaterEqual(outcomes_visible_ns, close_start_ns)
        self.assertIs(stop.get("stop_settled"), True)

        stop_panes = stop.get("panes_global") or []
        self.assertFalse(any(p.get("tab_id") == origin_tab or p.get("pane_id") == origin_pane_id
                             or p.get("terminal_id") == origin_terminal for p in stop_panes),
                         "origin pane/terminal still present after explicit close")
        self.assertNotIn(origin_tab, _tab_ids(stop, workspace))
        self.assertEqual(_tab_ids(stop, workspace), {backing_tab, ordinary_tab_id})
        self.assertEqual(_pane_keys(stop, workspace), {
            (a_pane_id, a_terminal, backing_tab, workspace),
            (ordinary_pane_id, ordinary_terminal, ordinary_tab_id, workspace),
        })
        self.assertFalse(any(p.get("pane_id") == b_pane_id or p.get("terminal_id") == b_terminal
                             for p in stop_panes))

        a_stop_entry = (stop.get("runs") or {}).get(a_id) or {}
        a_stop_files = a_stop_entry.get("files") or {}
        a_retirement = a_stop_files.get("retirement.json") or {}
        self.assertEqual(a_retirement.get("run_id"), a_id)
        self.assertEqual((a_retirement.get("evidence") or {}).get("classification"), "closed")
        self.assertEqual((a_retirement.get("evidence") or {}).get("origin_tab_id"), origin_tab)
        self.assertIn(origin_terminal, (a_retirement.get("evidence") or {}).get("host_terminals") or [])
        a_status = a_stop_files.get("retirement-status.json") or {}
        a_resources = {"workspace_id": workspace, "tab_id": backing_tab,
                       "pane_id": a_pane_id, "terminal_id": a_terminal}
        self.assertEqual(a_status.get("run_id"), a_id)
        self.assertEqual(a_status.get("origin_tab_id"), origin_tab)
        self.assertEqual(a_status.get("stage"), "ownership")
        self.assertIs(a_status.get("complete"), False)
        self.assertIsInstance(a_status.get("reason"), str)
        self.assertTrue(a_status.get("reason", "").strip())
        self.assertEqual(a_status.get("resources"), a_resources)
        for absent in ("stop.json", "stop-result.json", "result.json", "withdrawn.json",
                       "failure.json", "replacement.json"):
            self.assertNotIn(absent, a_stop_files, f"A: unexpected post-close {absent}")
        a_pane = a_stop_entry.get("pane") or {}
        self.assertEqual(a_pane.get("pane_id"), a_pane_id)
        self.assertEqual(a_pane.get("terminal_id"), a_terminal)
        self.assertEqual(a_pane.get("tab_id"), backing_tab)
        self.assertEqual(a_pane.get("workspace_id"), workspace)
        self.assertTrue(a_stop_entry.get("dedicated_ok"), a_stop_entry.get("dedicated_checks"))
        self.assertEqual((a_stop_entry.get("process_info") or {}).get("shell_pid"),
                         a_supervisor.get("pid"))
        self.assertEqual(a_stop_entry.get("leaf_command"), a_run.get("command"))
        self.assertTrue(_live(a_stop_entry.get("child_record"))
                        and _exact(a_stop_entry.get("child_record"), a_entry.get("child_identity")))
        self.assertTrue(_live(a_stop_entry.get("supervisor_record"))
                        and _exact(a_stop_entry.get("supervisor_record"), a_supervisor))

        b_stop_entry = (stop.get("runs") or {}).get(b_id) or {}
        b_stop_files = b_stop_entry.get("files") or {}
        stop_request = b_stop_files.get("stop.json") or {}
        self.assertEqual(stop_request.get("run_id"), b_id)
        stop_result = b_stop_files.get("stop-result.json") or {}
        self.assertEqual(stop_result.get("run_id"), b_id)
        self.assertEqual(stop_result.get("child"), b_entry.get("child_identity"))
        self.assertIs(stop_result.get("complete"), True)
        self.assertIs(stop_result.get("original_reaped"), True)
        b_status = b_stop_files.get("retirement-status.json") or {}
        self.assertEqual(b_status.get("run_id"), b_id)
        self.assertEqual(b_status.get("origin_tab_id"), origin_tab)
        self.assertEqual(b_status.get("stage"), "complete")
        self.assertIs(b_status.get("complete"), True)
        self.assertEqual(b_status.get("resources"), {
            "workspace_id": workspace, "tab_id": backing_tab,
            "pane_id": b_pane_id, "terminal_id": b_terminal,
        })
        for absent in ("failure.json", "withdrawn.json", "replacement.json"):
            self.assertNotIn(absent, b_stop_files, f"B: unexpected {absent}")

        pre_watchers = pre.get("watchers") or {}
        stop_watchers = stop.get("watchers") or {}
        self.assertTrue(any(key.startswith("A_") for key in pre_watchers))
        self.assertTrue(any(key.startswith("B_") for key in pre_watchers))
        for key in pre_watchers:
            item = stop_watchers.get(key) or {}
            if key == "helper" or key.startswith("A_"):
                self.assertIs(item.get("present_exact"), True, f"{key} disappeared")
                self.assertIs(item.get("live"), True, f"{key} not live")
            elif key.startswith("B_"):
                self.assertIs(item.get("present_exact"), False, f"{key} still present/zombie")
                self.assertIs(item.get("live"), False, f"{key} still live")
        self.assertTrue(_live((stop.get("helper") or {}).get("record"))
                        and _exact((stop.get("helper") or {}).get("record"), helper_identity))

        reconcile_updates = stop.get("reconcile_updates_after_close") or []
        fresh_after_outcome = sorted({
            int(value) for value in reconcile_updates
            if isinstance(value, (int, float)) and int(value) >= outcomes_visible_ns
            and int(value) >= close_start_ns
        })
        self.assertGreaterEqual(len(fresh_after_outcome), 2,
                                "need two fresh healthy reconciles after close outcomes visible")
        stop_rc = stop.get("reconcile_status") or {}
        self.assertIs((stop_rc.get("content") or {}).get("ok"), True)
        self.assertIsNotNone(stop_rc.get("time_ns"))
        self.assertGreaterEqual(stop_rc.get("time_ns"), outcomes_visible_ns)
        self.assertEqual(set(stop.get("run_dirs") or []), {a_id, b_id})
        self.assertEqual(stop.get("counter"), pre.get("counter"))

        helper_mutations_after_close = []
        for entry in proxy_stop:
            if not _exact((entry.get("peer") or {}).get("identity"), helper_identity):
                continue
            if entry.get("time_ns", 0) < close_start_ns:
                continue
            method = entry.get("method")
            params = entry.get("params") or {}
            if method in FORBIDDEN_MUTATIONS and (
                    params.get("pane_id") == a_pane_id or method == "pane.focus"):
                helper_mutations_after_close.append(entry)
        self.assertFalse(helper_mutations_after_close,
                         "helper issued a guessed A-targeted mutation or redirect after close")
        self.assertTrue(any(
            _exact((entry.get("peer") or {}).get("identity"), helper_identity)
            and entry.get("time_ns", 0) >= close_start_ns
            and entry.get("method") == "pane.process_info"
            and (entry.get("params") or {}).get("pane_id") == a_pane_id
            and entry.get("action") == "intercept-transform"
            for entry in proxy_stop
        ), "helper did not make the targeted unsafe A observation during retirement")

        # ---------------- Stage 3: residual unsafe selection stays selected --
        subscription = events_doc.get("subscription") or {}
        self.assertIs(subscription.get("started"), True)
        self.assertEqual((subscription.get("ack") or {}).get("result", {}).get("type"), "subscription_started")
        events = events_doc.get("events") or []
        self.assertTrue(events, "event subscription retained no raw events")

        baseline = focus.get("baseline_focus") or {}
        baseline_request = baseline.get("request") or {}
        self.assertEqual(baseline_request.get("method"), "pane.focus")
        self.assertEqual((baseline_request.get("params") or {}).get("pane_id"), ordinary_pane_id)
        self.assertIsNone(baseline_request.get("error"))
        self.assertIsNotNone(baseline_request.get("response"))
        baseline_event = baseline.get("event")
        if baseline_event is not None:
            self.assertEqual(_event_name(baseline_event), "pane_focused")
            self.assertEqual(_event_data(baseline_event).get("pane_id"), ordinary_pane_id)
            self.assertGreaterEqual(baseline_event.get("receive_time_ns", 0),
                                    baseline_request.get("time_ns", 0))
        self.assertEqual((baseline.get("snapshot_state") or {}).get("focused_pane_id"), ordinary_pane_id)
        baseline_quiescence = baseline.get("quiescence") or {}
        self.assertIs(baseline_quiescence.get("topology_stable"), True)
        self.assertIs(baseline_quiescence.get("two_fresh_reconciles_after_baseline"), True)
        self.assertIs(baseline_quiescence.get("focus_status_unchanged"), True)
        self.assertGreaterEqual(len(set(baseline_quiescence.get("two_reconcile_times_ns") or [])), 2)

        selection = focus.get("selection") or {}
        selection_requests = selection.get("requests") or []
        self.assertEqual(len(selection_requests), 1, "exactly one selection focus request expected")
        selection_request = selection_requests[0]
        self.assertEqual(selection_request.get("method"), "pane.focus")
        self.assertEqual((selection_request.get("params") or {}).get("pane_id"), a_pane_id)
        self.assertIsNone(selection_request.get("error"))
        self.assertIsNotNone(selection_request.get("response"))
        selection_start_ns = selection_request.get("time_ns")
        selection_event = selection.get("event")
        self.assertEqual(_event_name(selection_event), "pane_focused")
        self.assertEqual(_event_data(selection_event).get("pane_id"), a_pane_id)
        if "workspace_id" in _event_data(selection_event):
            self.assertEqual(_event_data(selection_event).get("workspace_id"), workspace)
        self.assertGreaterEqual(selection_event.get("receive_time_ns", 0), selection_start_ns)
        post_selection = [e for e in events if e.get("receive_time_ns", 0) >= selection_start_ns]
        focused_events = [e for e in post_selection if _event_name(e) == "pane_focused"]
        self.assertTrue(focused_events)
        self.assertTrue(all(_event_data(e).get("pane_id") == a_pane_id for e in focused_events),
                        "focus transferred to another pane during residual selection")
        self.assertFalse(any(_event_name(e) in {"pane.created", "pane.closed", "tab.created", "tab.closed"}
                             for e in post_selection),
                         "pane/tab creation or closure occurred during residual selection")

        final = focus.get("final") or {}
        final_snapshot = final.get("snapshot_state") or {}
        self.assertEqual(final_snapshot.get("focused_pane_id"), a_pane_id)
        self.assertEqual(final_snapshot.get("focused_tab_id"), backing_tab)
        self.assertEqual(_pane_keys(final, workspace), _pane_keys(stop, workspace),
                         "workspace pane topology changed during selection")
        self.assertEqual(_tab_ids(final, workspace), _tab_ids(stop, workspace),
                         "workspace tab topology changed during selection")
        self.assertTrue(any(p.get("pane_id") == a_pane_id and p.get("terminal_id") == a_terminal
                            and p.get("tab_id") == backing_tab and p.get("workspace_id") == workspace
                            for p in final.get("panes_global") or []))
        self.assertTrue(any(p.get("pane_id") == ordinary_pane_id
                            and p.get("terminal_id") == ordinary_terminal
                            and p.get("tab_id") == ordinary_tab_id
                            for p in final.get("panes_global") or []))
        self.assertEqual(set(final.get("run_dirs") or []), set(stop.get("run_dirs") or []))
        self.assertEqual(final.get("counter"), stop.get("counter"))
        final_a_entry = (final.get("runs") or {}).get(a_id) or {}
        final_a_files = final_a_entry.get("files") or {}
        for absent in ("result.json", "withdrawn.json", "failure.json", "replacement.json",
                       "stop.json", "stop-result.json"):
            self.assertNotIn(absent, final_a_files, f"A: unexpected post-selection {absent}")
        final_a_status = final_a_files.get("retirement-status.json") or {}
        self.assertEqual(final_a_status.get("run_id"), a_id)
        self.assertEqual(final_a_status.get("origin_tab_id"), origin_tab)
        self.assertEqual(final_a_status.get("stage"), "ownership")
        self.assertIs(final_a_status.get("complete"), False)
        self.assertIsInstance(final_a_status.get("reason"), str)
        self.assertTrue(final_a_status.get("reason", "").strip())
        self.assertEqual(final_a_status.get("resources"), a_resources)
        self.assertEqual((final_a_files.get("retirement.json") or {}).get("evidence"),
                         (a_stop_files.get("retirement.json") or {}).get("evidence"))
        self.assertTrue(final_a_entry.get("dedicated_ok"), final_a_entry.get("dedicated_checks"))
        self.assertEqual((final_a_entry.get("process_info") or {}).get("shell_pid"),
                         a_supervisor.get("pid"))
        self.assertEqual(final_a_entry.get("leaf_command"), a_run.get("command"))
        final_watchers = final.get("watchers") or {}
        self.assertTrue(any(key.startswith("A_") for key in final_watchers))
        for key, item in final_watchers.items():
            if key == "helper" or key.startswith("A_"):
                self.assertIs(item.get("present_exact"), True, f"{key} absent after selection")
                self.assertIs(item.get("live"), True, f"{key} not live after selection")
            elif key.startswith("B_"):
                self.assertIs(item.get("present_exact"), False, f"{key} reappeared after selection")

        final_helper = final.get("helper") or {}
        self.assertEqual(final_helper.get("identity"), helper_identity)
        self.assertTrue(_live(final_helper.get("record"))
                        and _exact(final_helper.get("record"), helper_identity))
        helper_procs = (final.get("owned_processes") or {}).get("helper") or []
        self.assertTrue(helper_procs)
        self.assertTrue(all(_exact(record, helper_identity) for record in helper_procs),
                        "replacement helper process appeared")
        selection_updates = focus.get("reconcile_updates_after_selection") or []
        fresh_times = sorted({
            int(value) for value in selection_updates
            if isinstance(value, (int, float)) and int(value) >= selection_start_ns
        })
        self.assertGreaterEqual(len(fresh_times), 2,
                                "need two distinct fresh healthy reconcile updates after selection")
        final_rc = final.get("reconcile_status") or {}
        self.assertIs((final_rc.get("content") or {}).get("ok"), True)
        self.assertIsNotNone(final_rc.get("time_ns"))
        self.assertGreaterEqual(final_rc.get("time_ns"), selection_start_ns)

        before_fs = focus.get("focus_status_before_selection") or {}
        after_fs = final.get("focus_status") or {}
        self.assertEqual(before_fs.get("exists"), after_fs.get("exists"))
        if before_fs.get("exists") is False:
            self.assertFalse(after_fs.get("exists"))
        else:
            self.assertEqual(before_fs.get("mtime_ns"), after_fs.get("mtime_ns"))
            self.assertEqual(before_fs.get("content"), after_fs.get("content"))
        self.assertFalse(before_fs.get("exists") is False and after_fs.get("exists") is True)

        helper_mutations_during_selection = []
        for entry in proxy_final:
            if not _exact((entry.get("peer") or {}).get("identity"), helper_identity):
                continue
            if entry.get("time_ns", 0) < selection_start_ns:
                continue
            if entry.get("method") in FORBIDDEN_MUTATIONS:
                helper_mutations_during_selection.append(entry)
        self.assertFalse(helper_mutations_during_selection,
                         "helper issued a mutating call during residual selection")
        self.assertEqual(focus.get("stop_final_summary", {}).get("panes"),
                         sorted(map(str, _pane_keys(stop, workspace))))
        self.assertEqual(focus.get("stop_final_summary", {}).get("tabs"),
                         sorted(map(str, _tab_ids(stop, workspace))))


if __name__ == "__main__":
    unittest.main()
