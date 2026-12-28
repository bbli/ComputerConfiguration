"""ORIGIN-START-ABORT captured-evidence validator.

Consumes fresh public/API, owner-state, /proc, gate and transparent-proxy
artifacts from the real original-Herdr/Neovim/offline-fixture procedure.
Requires no live server and does not modify product behavior.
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
    return bool(isinstance(record, dict) and record.get("state") != "Z")


def _select_run(state: dict[str, Any], origin: str) -> tuple[str, dict[str, Any]]:
    matches = [(run_id, entry) for run_id, entry in (state.get("runs") or {}).items()
               if (entry.get("run") or {}).get("origin_tab_id") == origin]
    if len(matches) != 1:
        raise AssertionError(f"expected exactly one origin run, got {len(matches)}")
    return matches[0]


def _pane_keys(state: dict[str, Any]) -> set[tuple[Any, ...]]:
    return {
        (p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
        for p in (state.get("panes_global") or [])
    }


def _tab_keys(state: dict[str, Any]) -> set[tuple[Any, ...]]:
    return {
        (tab.get("tab_id"), wid, tab.get("label"))
        for wid, tabs in (state.get("tabs_by_workspace") or {}).items()
        for tab in (tabs or [])
    }


def _exact_record(pid: Any, start: Any) -> Any:
    if pid is None or start is None:
        return None
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8")
        fields = raw[raw.rfind(") ") + 2 :].split()
        if str(fields[19]) != str(start):
            return None
        return {"pid": int(pid), "start": fields[19], "state": fields[0]}
    except (OSError, ValueError, IndexError):
        return None


def _signal_term_ok(doc: Any, identity: Any, original_pid: Any,
                    close_start_ns: int) -> bool:
    if not isinstance(doc, dict):
        return False
    events = doc.get("events") or []
    found = False
    for event in events:
        if not isinstance(event, dict):
            return False
        if event.get("completion_emitted") is not False:
            return False
        if event.get("signal") != 15:
            continue
        if not _exact(event, identity):
            continue
        if event.get("group") != original_pid or event.get("session") != original_pid:
            continue
        if event.get("phase") != "busy" or event.get("busy_phase") != "busy":
            continue
        if event.get("time_ns", 0) < close_start_ns:
            continue
        found = True
    return found


class TestOriginStartAbort(unittest.TestCase):
    def test_origin_start_abort(self) -> None:
        capture_map = os.environ.get("HP_ORIGIN_LIFECYCLE_CAPTURE_MAP")
        selected = _load(Path(capture_map)).get("ORIGIN-START-ABORT") if capture_map else None
        capture_value = (
            selected or os.environ.get("HP_ORIGIN_CLOSE_CAPTURE_DIR")
            or os.environ.get("VERIFICATION_CAPTURE_DIR")
            or os.environ.get("CAPTURE_DIR")
        )
        if not capture_value:
            raise RuntimeError("capture directory environment binding is required")
        capture = Path(capture_value)
        self.assertTrue(capture.is_absolute())
        self.assertTrue(capture.is_dir())

        baseline = _load(capture / "observer-ready-blocked.json")
        stop = _load(capture / "observer-stop-held.json")
        late = _load(capture / "observer-late-ready.json")
        complete = _load(capture / "observer-complete.json")
        post = _load(capture / "observer-post-window.json")
        target = _load(capture / "proxy-target-pane.json")

        # ---------------- Stages 1–2: established, admitted, readiness held ----
        self.assertTrue(baseline.get("settled"),
                        baseline.get("observer_error") or baseline.get("assessment", {}).get("reasons"))
        base_assessment = baseline.get("assessment") or {}
        self.assertTrue(base_assessment.get("positive_complete", True))
        self.assertTrue(base_assessment.get("checks") and all(base_assessment["checks"].values()),
                        base_assessment.get("reasons"))
        self.assertEqual(base_assessment.get("checks", {}).get("workspace_panes_exact"), True)
        session = baseline.get("session_entry") or {}
        self.assertIs(session.get("running"), True)
        self.assertTrue(baseline.get("socket_path") and baseline.get("proxy_socket") and baseline.get("state_root"))
        self.assertTrue(baseline["snapshot"] and not baseline["snapshot"].get("error_status"))
        helper_identity = (baseline.get("helper") or {}).get("identity")
        helper_record = (baseline.get("helper") or {}).get("record")
        self.assertIsInstance(helper_identity, dict)
        self.assertTrue(_live(helper_record) and _exact(helper_record, helper_identity))
        self.assertTrue(_live((baseline.get("proxy") or {}).get("process_record")))

        origin_tab = baseline.get("requested_origin_tab_id")
        origin_pane = baseline.get("requested_origin_pane_id")
        base_panes = baseline.get("panes_global") or []
        w_id = next(p.get("workspace_id") for p in base_panes if p.get("pane_id") == origin_pane)
        origin_terminal = next(p.get("terminal_id") for p in base_panes if p.get("pane_id") == origin_pane)
        run_id, entry = _select_run(baseline, origin_tab)
        self.assertEqual(set(baseline.get("run_dirs") or []), {run_id})
        run = entry.get("run") or {}
        files = entry.get("files") or {}
        mtimes = entry.get("file_mtimes_ns") or {}
        B, PA, TA = run.get("tab_id"), run.get("pane_id"), run.get("terminal_id")
        self.assertEqual(run.get("workspace_id"), w_id)
        self.assertTrue(B and PA and TA)
        self.assertIn("config.json", files)
        self.assertIn("admission.json", files)
        for absent in ("ready.json", "withdrawn.json", "retirement.json", "result.json",
                       "failure.json", "stop.json", "stop-result.json", "retirement-status.json"):
            self.assertNotIn(absent, files, f"unexpected pre-close {absent}")
        admission = files.get("admission.json") or {}
        S = entry.get("supervisor_identity") or {}
        self.assertTrue(_live(entry.get("supervisor_record")))
        self.assertTrue(_exact(entry.get("supervisor_record"), S))
        self.assertEqual(admission.get("supervisor"), S)
        self.assertEqual((entry.get("process_info") or {}).get("shell_pid"), S.get("pid"))
        self.assertEqual(entry.get("leaf_command"), run.get("command"))

        fixture_base = baseline.get("fixture") or {}
        fixture_record = fixture_base.get("record") or {}
        fixture_child = fixture_base.get("child_record") or {}
        a_identity = fixture_base.get("identity_a")
        c_identity = fixture_base.get("identity_c")
        self.assertIsInstance(a_identity, dict)
        self.assertIsInstance(c_identity, dict)
        self.assertEqual(admission.get("child"), a_identity)
        self.assertEqual(fixture_record.get("pid"), a_identity.get("pid"))
        self.assertEqual(str(fixture_record.get("start")), str(a_identity.get("start")))
        self.assertEqual(fixture_child.get("pid"), c_identity.get("pid"))
        self.assertEqual(str(fixture_child.get("start")), str(c_identity.get("start")))
        self.assertEqual(fixture_record.get("phase"), "busy")
        self.assertIs(fixture_record.get("child_ready"), True)
        self.assertEqual(fixture_record.get("group"), a_identity.get("pid"))
        self.assertEqual(fixture_record.get("session"), a_identity.get("pid"))
        self.assertEqual(fixture_child.get("group"), a_identity.get("pid"))
        self.assertEqual(fixture_child.get("session"), a_identity.get("pid"))
        self.assertIs(fixture_child.get("ready"), True)
        self.assertIs(fixture_child.get("handlers_installed"), True)
        self.assertEqual(fixture_child.get("phase"), "busy")
        pre_a = fixture_base.get("process_a")
        pre_c = fixture_base.get("process_c")
        self.assertTrue(_live(pre_a) and _exact(pre_a, a_identity))
        self.assertTrue(_live(pre_c) and _exact(pre_c, c_identity))
        self.assertEqual(pre_c.get("ppid"), a_identity.get("pid"))
        self.assertIsNone(fixture_base.get("signals_a"))
        self.assertIsNone(fixture_base.get("signals_c"))
        self.assertIs(fixture_record.get("stdin_isatty"), True)
        self.assertIs(fixture_record.get("stdout_isatty"), True)
        self.assertIs(fixture_record.get("stderr_isatty"), True)

        tabs_w = (baseline.get("tabs_by_workspace") or {}).get(w_id) or []
        ordinary_tabs = [t.get("tab_id") for t in tabs_w
                         if t.get("tab_id") not in {origin_tab, B}]
        self.assertEqual(len(ordinary_tabs), 1)
        ordinary_tab = ordinary_tabs[0]
        self.assertEqual({t.get("tab_id") for t in tabs_w}, {origin_tab, B, ordinary_tab})
        baseline_callers = (baseline.get("processes") or {}).get("caller_candidates") or []
        self.assertTrue(baseline_callers and all(_live(record) for record in baseline_callers))
        self.assertTrue((baseline.get("processes") or {}).get("origin_nvim_candidates"))
        self.assertIn("-- TERMINAL --", baseline.get("origin_rendered_text") or "")

        blocked = (baseline.get("gate") or {}).get("blocked")
        self.assertIsInstance(blocked, dict)
        self.assertEqual(blocked.get("phase"), "blocked")
        self.assertEqual(blocked.get("pid"), S.get("pid"))
        self.assertEqual(str(blocked.get("start")), str(S.get("start")))
        self.assertEqual(str(Path(blocked.get("run_path") or "").resolve()),
                         str(Path(entry.get("dir") or "").resolve()))
        self.assertEqual(blocked.get("destination"), str(Path(entry.get("dir") or "") / "ready.json"))
        self.assertTrue(str(blocked.get("source") or "").startswith(
            str(Path(entry.get("dir") or "") / ".publish-")))
        self.assertGreaterEqual(blocked.get("time_ns", 0), mtimes.get("config.json", 1 << 62))
        self.assertIs(blocked.get("admission_present"), True)
        self.assertIs(blocked.get("ready_present"), False)
        self.assertIs(blocked.get("retirement_present"), False)
        self.assertIs(blocked.get("stop_present"), False)
        self.assertIsNone((baseline.get("gate") or {}).get("released"))
        self.assertIsNone((baseline.get("gate") or {}).get("published"))
        self.assertIs((baseline.get("gate") or {}).get("release_ready_exists"), False)

        self.assertEqual(target.get("run_id"), run_id)
        self.assertEqual(target.get("origin_tab_id"), origin_tab)
        self.assertEqual(target.get("workspace_id"), w_id)
        self.assertEqual(target.get("tab_id"), B)
        self.assertEqual(target.get("pane_id"), PA)
        self.assertEqual(target.get("terminal_id"), TA)
        self.assertEqual(target.get("helper"), helper_identity)
        self.assertEqual(target.get("child"), a_identity)
        self.assertEqual(str(Path(target.get("run_dir") or "").resolve()),
                         str(Path(entry.get("dir") or "").resolve()))

        # ---------------- Stage 3: explicit native close while admitted/held ---
        self.assertTrue(stop.get("settled"),
                        stop.get("observer_error") or stop.get("assessment", {}).get("reasons"))
        stop_assessment = stop.get("assessment") or {}
        self.assertTrue(stop_assessment.get("checks") and all(stop_assessment["checks"].values()),
                        stop_assessment.get("reasons"))
        close_status = (capture / "native-close.status").read_text(encoding="utf-8").strip()
        self.assertEqual(close_status, "0")
        close_stdout = json.loads((capture / "native-close.stdout").read_text(encoding="utf-8"))
        self.assertEqual((close_stdout.get("result") or {}).get("type"), "ok")
        self.assertTrue((capture / "native-close.stderr").exists())
        close_start_ns = int((capture / "native-close-start.ns").read_text(encoding="utf-8").strip())
        close_end_ns = int((capture / "native-close-end.ns").read_text(encoding="utf-8").strip())
        self.assertLessEqual(baseline.get("time_ns", 0), close_start_ns)
        self.assertLessEqual(blocked.get("time_ns", 0), close_start_ns)
        self.assertLessEqual(close_start_ns, close_end_ns)

        stop_run_id, stop_entry = _select_run(stop, origin_tab)
        self.assertEqual(stop_run_id, run_id)
        stop_files = stop_entry.get("files") or {}
        stop_mtimes = stop_entry.get("file_mtimes_ns") or {}
        stop_panes = stop.get("panes_global") or []
        stop_tabs = ((stop.get("tabs_by_workspace") or {}).get(w_id) or [])
        self.assertFalse(any(p.get("pane_id") == origin_pane or p.get("terminal_id") == origin_terminal
                             or p.get("tab_id") == origin_tab for p in stop_panes))
        self.assertFalse(any(t.get("tab_id") == origin_tab for t in stop_tabs))
        self.assertTrue(any(p.get("pane_id") == PA and p.get("terminal_id") == TA and p.get("tab_id") == B
                            for p in stop_panes))
        self.assertTrue(any(t.get("tab_id") == ordinary_tab for t in stop_tabs))
        self.assertIn("retirement.json", stop_files)
        self.assertNotIn("withdrawn.json", stop_files)
        self.assertIn("stop.json", stop_files)
        stop_result = stop_files.get("stop-result.json")
        self.assertIsInstance(stop_result, dict)
        self.assertEqual(stop_result.get("run_id"), run_id)
        self.assertEqual(stop_result.get("child"), a_identity)
        self.assertIs(stop_result.get("complete"), True)
        self.assertIs(stop_result.get("original_reaped"), True)
        self.assertGreaterEqual(stop_mtimes.get("retirement.json", 0), close_start_ns)
        self.assertGreaterEqual(stop_mtimes.get("stop.json", 0), close_start_ns)
        self.assertGreaterEqual(stop_mtimes.get("stop-result.json", 0), close_start_ns)
        stop_rs = stop_files.get("retirement-status.json")
        self.assertIsInstance(stop_rs, dict)
        self.assertIsNot(stop_rs.get("complete"), True)
        self.assertNotIn("ready.json", stop_files)
        self.assertNotIn("result.json", stop_files)
        self.assertNotIn("failure.json", stop_files)

        # ---------------- Stage 4: same A/C stopped/reaped while gate/proxy held -
        stop_fixture = stop.get("fixture") or {}
        self.assertIsNone(stop_fixture.get("process_a"))
        self.assertIsNone(stop_fixture.get("process_c"))
        self.assertIsNone(_exact_record(a_identity.get("pid"), a_identity.get("start")))
        self.assertIsNone(_exact_record(c_identity.get("pid"), c_identity.get("start")))
        self.assertTrue(_signal_term_ok(stop_fixture.get("signals_a"), a_identity,
                                        a_identity.get("pid"), close_start_ns))
        self.assertTrue(_signal_term_ok(stop_fixture.get("signals_c"), c_identity,
                                        a_identity.get("pid"), close_start_ns))
        self.assertTrue(_live(stop_entry.get("supervisor_record")))
        self.assertTrue(_exact(stop_entry.get("supervisor_record"), S))
        self.assertEqual(stop_assessment.get("checks", {}).get("proxy_holds_exact_helper_close"), True)
        stop_proxy_state = ((stop.get("proxy") or {}).get("state") or {})
        held = [r for r in (stop_proxy_state.get("requests") or [])
                if r.get("method") == "pane.close"
                and (r.get("params") or {}).get("pane_id") == PA
                and isinstance(r.get("hold"), dict)]
        self.assertEqual(len(held), 1)
        self.assertEqual(held[0]["hold"].get("state"), "held")
        self.assertIs(held[0]["hold"].get("timed_out"), False)
        self.assertIs(held[0]["hold"].get("release_marker_present"), False)
        self.assertNotIn("response", held[0])
        self.assertEqual(held[0]["hold"].get("target_terminal_id"), TA)
        self.assertEqual(held[0]["hold"].get("target_tab_id"), B)
        self.assertEqual(held[0]["hold"].get("target_run_id"), run_id)
        self.assertTrue(_exact(((held[0].get("peer") or {}).get("identity")), helper_identity))
        self.assertGreaterEqual(held[0]["hold"].get("time_ns", 0),
                                stop_mtimes.get("stop-result.json", 1 << 62))
        self.assertIsNone((stop.get("gate") or {}).get("released"))
        self.assertIsNone((stop.get("gate") or {}).get("published"))
        self.assertIs((stop.get("gate") or {}).get("release_ready_exists"), False)
        self.assertIsInstance(stop_assessment.get("release_marker_written_ns"), int)
        self.assertGreaterEqual(stop_assessment.get("release_marker_written_ns", 0),
                                stop_mtimes.get("stop-result.json", 1 << 62))
        self.assertEqual(_pane_keys(stop) <= _pane_keys(baseline), True)
        self.assertEqual(_tab_keys(stop) <= _tab_keys(baseline), True)
        self.assertEqual(set(stop.get("run_dirs") or []), {run_id})
        self.assertEqual(stop.get("counter"), baseline.get("counter"))

        # ---------------- Stage 5: delayed real ready publication cannot reopen --
        self.assertTrue(late.get("settled"),
                        late.get("observer_error") or late.get("assessment", {}).get("reasons"))
        late_assessment = late.get("assessment") or {}
        self.assertTrue(late_assessment.get("checks") and all(late_assessment["checks"].values()),
                        late_assessment.get("reasons"))
        gate_released = (late.get("gate") or {}).get("released")
        gate_published = (late.get("gate") or {}).get("published")
        self.assertIsInstance(gate_released, dict)
        self.assertIsInstance(gate_published, dict)
        self.assertEqual(gate_released.get("phase"), "released")
        self.assertEqual(gate_released.get("pid"), S.get("pid"))
        self.assertEqual(str(gate_released.get("start")), str(S.get("start")))
        self.assertIs(gate_released.get("release_marker_present"), True)
        self.assertEqual(gate_published.get("phase"), "published")
        self.assertEqual(gate_published.get("pid"), S.get("pid"))
        self.assertEqual(str(gate_published.get("start")), str(S.get("start")))
        self.assertGreaterEqual(gate_released.get("time_ns", 0),
                                stop_mtimes.get("stop-result.json", 1 << 62))
        self.assertGreaterEqual(gate_released.get("time_ns", 0), close_start_ns)
        self.assertGreaterEqual(gate_published.get("time_ns", 0), gate_released.get("time_ns", 1 << 62))
        marker_path = capture / "gate" / "release-ready"
        self.assertTrue(marker_path.exists())
        self.assertGreaterEqual(gate_released.get("time_ns", 0), marker_path.stat().st_mtime_ns)
        self.assertIsInstance(late_assessment.get("ready_mtime_ns"), int)
        self.assertIsInstance(late_assessment.get("gate_released_time_ns"), int)
        self.assertIsInstance(late_assessment.get("gate_published_time_ns"), int)
        self.assertIs(late_assessment.get("caller_host_closed"), True)
        self.assertIs(late_assessment.get("caller_error_text_applicable"), False)

        late_entry = (late.get("runs") or {}).get(run_id) or {}
        late_files = late_entry.get("files") or {}
        ready = late_files.get("ready.json")
        self.assertIsInstance(ready, dict)
        self.assertEqual(ready.get("run_id"), run_id)
        self.assertEqual(ready.get("supervisor"), S)
        self.assertEqual(ready.get("child"), a_identity)
        self.assertEqual(late_files.get("admission.json"), ready)
        self.assertIn("retirement.json", late_files)
        self.assertNotIn("withdrawn.json", late_files)
        self.assertIn("stop.json", late_files)
        self.assertIn("stop-result.json", late_files)
        self.assertNotIn("failure.json", late_files)
        late_rs = late_files.get("retirement-status.json")
        self.assertIsInstance(late_rs, dict)
        self.assertIsNot(late_rs.get("complete"), True)
        late_fixture = late.get("fixture") or {}
        self.assertIsNone(late_fixture.get("process_a"))
        self.assertIsNone(late_fixture.get("process_c"))
        self.assertIsNone(_exact_record(a_identity.get("pid"), a_identity.get("start")))
        self.assertIsNone(_exact_record(c_identity.get("pid"), c_identity.get("start")))
        self.assertTrue(_live(late_entry.get("supervisor_record")))
        self.assertTrue(_exact(late_entry.get("supervisor_record"), S))
        late_panes = late.get("panes_global") or []
        self.assertTrue(any(p.get("pane_id") == PA and p.get("terminal_id") == TA
                            and p.get("tab_id") == B for p in late_panes))
        self.assertFalse(any(p.get("pane_id") == origin_pane or p.get("terminal_id") == origin_terminal
                             or p.get("tab_id") == origin_tab for p in late_panes))
        self.assertEqual(_pane_keys(late) <= _pane_keys(baseline), True)
        self.assertEqual(_tab_keys(late) <= _tab_keys(baseline), True)
        self.assertEqual(set(late.get("run_dirs") or []), {run_id})
        self.assertEqual(late.get("counter"), baseline.get("counter"))
        late_proxy_state = ((late.get("proxy") or {}).get("state") or {})
        late_held = [r for r in (late_proxy_state.get("requests") or [])
                     if r.get("method") == "pane.close"
                     and (r.get("params") or {}).get("pane_id") == PA
                     and isinstance(r.get("hold"), dict)]
        self.assertEqual(len(late_held), 1)
        self.assertEqual(late_held[0]["hold"].get("state"), "held")
        self.assertIs(late_held[0]["hold"].get("release_marker_present"), False)
        self.assertNotIn("response", late_held[0])
        self.assertIs((late.get("proxy") or {}).get("release_marker_exists"), False)
        self.assertIsInstance(late_assessment.get("proxy_release_marker_written_ns"), int)
        self.assertTrue((capture / "proxy-release-pane-close").exists())
        self.assertGreaterEqual(late_assessment.get("proxy_release_marker_written_ns", 0),
                                gate_published.get("time_ns", 1 << 62))
        prior_callers = (baseline.get("processes") or {}).get("caller_candidates") or []
        prior_nvims = (baseline.get("processes") or {}).get("origin_nvim_candidates") or []
        for record in prior_callers + prior_nvims:
            self.assertIsNone(_exact_record(record.get("pid"), record.get("start")))
        self.assertFalse((late.get("processes") or {}).get("caller_candidates"))
        self.assertFalse(late.get("fixture_process_candidates"))

        # ---------------- Stage 6: cleanup/removal after late-ready and release --
        self.assertTrue(complete.get("settled"),
                        complete.get("observer_error") or complete.get("assessment", {}).get("reasons"))
        complete_assessment = complete.get("assessment") or {}
        self.assertTrue(complete_assessment.get("checks") and all(complete_assessment["checks"].values()),
                        complete_assessment.get("reasons"))
        self.assertIs(complete_assessment.get("caller_host_closed"), True)
        self.assertIs(complete_assessment.get("caller_error_text_applicable"), False)
        self.assertIs(complete_assessment.get("no_live_eligible_run"), True)

        complete_entry = (complete.get("runs") or {}).get(run_id) or {}
        complete_files = complete_entry.get("files") or {}
        complete_mtimes = complete_entry.get("file_mtimes_ns") or {}
        complete_fixture = complete.get("fixture") or {}
        self.assertIsNone(complete_fixture.get("process_a"))
        self.assertIsNone(complete_fixture.get("process_c"))
        self.assertIsNone(_exact_record(a_identity.get("pid"), a_identity.get("start")))
        self.assertIsNone(_exact_record(c_identity.get("pid"), c_identity.get("start")))
        self.assertIsNone(complete_entry.get("supervisor_record"))
        self.assertIsNone(_exact_record(S.get("pid"), S.get("start")))
        self.assertEqual(complete_files.get("admission.json"), ready)
        self.assertEqual(complete_files.get("ready.json"), ready)
        self.assertIn("retirement.json", complete_files)
        self.assertNotIn("withdrawn.json", complete_files)
        self.assertIn("stop-result.json", complete_files)
        self.assertNotIn("failure.json", complete_files)
        complete_rs = complete_files.get("retirement-status.json")
        self.assertIsInstance(complete_rs, dict)
        self.assertEqual(complete_rs.get("run_id"), run_id)
        self.assertIs(complete_rs.get("complete"), True)
        resources = complete_rs.get("resources") or {}
        self.assertEqual(resources.get("pane_id"), PA)
        self.assertEqual(resources.get("terminal_id"), TA)
        self.assertEqual(resources.get("tab_id"), B)
        self.assertEqual(resources.get("workspace_id"), w_id)
        self.assertGreaterEqual(complete_mtimes.get("retirement-status.json", 0),
                                complete_mtimes.get("stop-result.json", 1 << 62))
        complete_panes = complete.get("panes_global") or []
        complete_tabs = ((complete.get("tabs_by_workspace") or {}).get(w_id) or [])
        self.assertFalse(any(p.get("pane_id") in {origin_pane, PA}
                             or p.get("terminal_id") in {origin_terminal, TA}
                             or p.get("tab_id") in {origin_tab, B} for p in complete_panes))
        self.assertFalse(any(t.get("tab_id") in {origin_tab, B} for t in complete_tabs))
        self.assertEqual({t.get("tab_id") for t in complete_tabs}, {ordinary_tab})
        self.assertTrue(_pane_keys(complete) <= _pane_keys(baseline))
        self.assertTrue(_tab_keys(complete) <= _tab_keys(baseline))
        self.assertEqual(set(complete.get("run_dirs") or []), {run_id})
        self.assertEqual(complete.get("counter"), baseline.get("counter"))
        assoc = complete.get("associations")
        base_assoc = baseline.get("associations") or {}
        self.assertIsInstance(assoc, dict)
        for key, value in assoc.items():
            self.assertIn(key, base_assoc)
            self.assertEqual(value.get("tab_id"), (base_assoc.get(key) or {}).get("tab_id"))
            self.assertNotEqual(value.get("tab_id"), ordinary_tab)

        proxy = complete.get("proxy") or {}
        final_proxy = proxy.get("state") or {}
        final_held = [r for r in (final_proxy.get("requests") or [])
                      if r.get("method") == "pane.close"
                      and (r.get("params") or {}).get("pane_id") == PA
                      and isinstance(r.get("hold"), dict)]
        self.assertEqual(len(final_held), 1)
        final_req = final_held[0]
        hold = final_req.get("hold") or {}
        self.assertEqual(hold.get("state"), "release-forward")
        self.assertIs(hold.get("timed_out"), False)
        self.assertIs(hold.get("release_marker_present"), True)
        response = final_req.get("response")
        self.assertIsInstance(response, dict)
        self.assertIs(response.get("delivered_to_client"), True)
        response_json = response.get("json")
        self.assertIsInstance(response_json, dict)
        self.assertNotIn("error", response_json)
        self.assertIn("result", response_json)
        proxy_marker = capture / "proxy-release-pane-close"
        self.assertTrue(proxy_marker.exists())
        self.assertGreaterEqual(hold.get("released_time_ns", 0), proxy_marker.stat().st_mtime_ns)
        self.assertGreaterEqual(final_req.get("forward_time_ns", 0), hold.get("released_time_ns", 1 << 62))
        self.assertGreaterEqual(response.get("time_ns", 0), final_req.get("forward_time_ns", 1 << 62))

        self.assertTrue(_live((complete.get("helper") or {}).get("record")))
        self.assertEqual((complete.get("helper") or {}).get("identity"), helper_identity)
        self.assertFalse(complete.get("fixture_process_candidates"))
        for record in prior_callers + prior_nvims:
            self.assertIsNone(_exact_record(record.get("pid"), record.get("start")))
        self.assertFalse((complete.get("processes") or {}).get("caller_candidates"))
        self.assertIn("pane_not_found", (complete_entry.get("pane_error") or ""))

        # ---------------- Bounded post-cleanup no-resurrection window -----------
        self.assertTrue(post.get("settled"),
                        post.get("observer_error") or post.get("assessment", {}).get("reasons"))
        post_assessment = post.get("assessment") or {}
        self.assertTrue(post_assessment.get("checks") and all(post_assessment["checks"].values()),
                        post_assessment.get("reasons"))
        self.assertGreaterEqual(post.get("time_ns", 0), complete.get("time_ns", 0) + 1_000_000_000)
        self.assertEqual(_pane_keys(post), _pane_keys(complete))
        self.assertEqual(_tab_keys(post), _tab_keys(complete))
        self.assertEqual(set(post.get("run_dirs") or []), {run_id})
        self.assertEqual(post.get("counter"), baseline.get("counter"))
        self.assertFalse(post.get("fixture_process_candidates"))
        self.assertFalse((post.get("processes") or {}).get("caller_candidates"))
        post_entry = (post.get("runs") or {}).get(run_id) or {}
        post_files = post_entry.get("files") or {}
        self.assertEqual(post_files.get("ready.json"), ready)
        self.assertIs((post_files.get("retirement-status.json") or {}).get("complete"), True)
        self.assertIn("retirement.json", post_files)
        self.assertNotIn("withdrawn.json", post_files)
        self.assertEqual((post.get("helper") or {}).get("identity"), helper_identity)
        self.assertTrue(_live((post.get("helper") or {}).get("record")))
        self.assertIsNone(_exact_record(a_identity.get("pid"), a_identity.get("start")))
        self.assertIsNone(_exact_record(c_identity.get("pid"), c_identity.get("start")))
        self.assertIsNone(_exact_record(S.get("pid"), S.get("start")))


if __name__ == "__main__":
    unittest.main()
