"""ORIGIN-START-WITHDRAW captured-evidence validator.

Consumes passive public/API, owner-state, exact /proc, native-close, gate and
transparent-proxy evidence from a fresh original-Herdr/Neovim/offline-fixture
procedure. It requires no live server and does not modify product behavior.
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
    return {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
            for p in (state.get("panes_global") or [])}


def _tab_keys(state: dict[str, Any]) -> set[tuple[Any, ...]]:
    return {(tab.get("tab_id"), wid, tab.get("label"))
            for wid, tabs in (state.get("tabs_by_workspace") or {}).items()
            for tab in (tabs or [])}


class TestOriginStartWithdraw(unittest.TestCase):
    def test_origin_start_withdraw(self) -> None:
        capture_map = os.environ.get("HP_ORIGIN_LIFECYCLE_CAPTURE_MAP")
        selected = _load(Path(capture_map)).get("ORIGIN-START-WITHDRAW") if capture_map else None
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

        gate = _load(capture / "observer-gate-ready.json")
        withdrawn = _load(capture / "observer-withdrawn.json")
        failure = _load(capture / "observer-failure.json")
        complete = _load(capture / "observer-complete.json")
        post = _load(capture / "observer-post-window.json")
        target = _load(capture / "proxy-target-pane.json")

        # ---------------- Stage 1: paused before admission ----------------
        self.assertTrue(gate.get("settled"), gate.get("observer_error") or gate.get("assessment", {}).get("reasons"))
        gate_assessment = gate.get("assessment") or {}
        self.assertTrue(gate_assessment.get("positive_complete", True))
        self.assertTrue(all((gate_assessment.get("checks") or {}).values()),
                        gate_assessment.get("reasons"))
        session = gate.get("session_entry") or {}
        self.assertIs(session.get("running"), True)
        self.assertTrue(gate.get("socket_path") and gate.get("proxy_socket") and gate.get("state_root"))
        self.assertTrue(gate["snapshot"] and not gate["snapshot"].get("error_status"))
        helper_identity = (gate.get("helper") or {}).get("identity")
        helper_record = (gate.get("helper") or {}).get("record")
        self.assertIsInstance(helper_identity, dict)
        self.assertTrue(_live(helper_record) and _exact(helper_record, helper_identity))

        origin_tab = gate.get("requested_origin_tab_id")
        origin_pane = gate.get("requested_origin_pane_id")
        workspace = (gate.get("panes_global") or [])
        w_id = next(p.get("workspace_id") for p in workspace if p.get("pane_id") == origin_pane)
        self.assertNotEqual(origin_tab, None)
        run_id, entry = _select_run(gate, origin_tab)
        self.assertEqual(set(gate.get("run_dirs") or []), {run_id})
        run = entry.get("run") or {}
        files = entry.get("files") or {}
        mtimes = entry.get("file_mtimes_ns") or {}
        B, PA, TA = run.get("tab_id"), run.get("pane_id"), run.get("terminal_id")
        self.assertEqual(run.get("workspace_id"), w_id)
        self.assertTrue(B and PA and TA)
        self.assertIn("config.json", files)
        for absent in ("admission.json", "ready.json", "withdrawn.json", "retirement.json",
                       "result.json", "stop.json", "failure.json", "stop-result.json"):
            self.assertNotIn(absent, files, f"unexpected pre-withdrawal {absent}")
        self.assertIsNone(entry.get("child_identity"))
        S = entry.get("supervisor_identity") or {}
        self.assertTrue(_live(entry.get("supervisor_record")))
        self.assertTrue(_exact(entry.get("supervisor_record"), S))
        self.assertEqual((entry.get("process_info") or {}).get("shell_pid"), S.get("pid"))
        self.assertEqual(entry.get("leaf_command"), run.get("command"))

        # Workspace topology before close: O/L ordinary and B dedicated.
        tabs_w = (gate.get("tabs_by_workspace") or {}).get(w_id) or []
        tab_ids = {t.get("tab_id") for t in tabs_w}
        self.assertIn(origin_tab, tab_ids)
        self.assertIn(B, tab_ids)
        ordinary_tab, ordinary_pane, ordinary_terminal = None, None, None
        for pane in gate.get("panes_global") or []:
            if pane.get("workspace_id") == w_id and pane.get("pane_id") not in {origin_pane, PA}:
                ordinary_tab, ordinary_pane, ordinary_terminal = pane.get("tab_id"), pane.get("pane_id"), pane.get("terminal_id")
        self.assertTrue(ordinary_tab and ordinary_pane and ordinary_terminal)
        self.assertIn(ordinary_tab, tab_ids)

        blocked = (gate.get("gate") or {}).get("blocked")
        self.assertIsInstance(blocked, dict)
        self.assertEqual(blocked.get("phase"), "blocked")
        self.assertEqual(blocked.get("pid"), S.get("pid"))
        self.assertEqual(str(blocked.get("start")), str(S.get("start")))
        self.assertEqual(blocked.get("run_path"), entry.get("dir"))
        self.assertEqual(blocked.get("fd_path"), str(Path(entry.get("dir") or "") / "admission.lock"))
        self.assertGreaterEqual(blocked.get("time_ns", 0), mtimes.get("config.json", 1 << 62))
        self.assertIsNone((gate.get("gate") or {}).get("released"))
        self.assertIsNone((gate.get("gate") or {}).get("acquired"))
        self.assertFalse((gate.get("gate") or {}).get("release_supervisor_exists"))
        self.assertIsNone((gate.get("gate") or {}).get("release_supervisor_mtime_ns"))
        self.assertIsNone(gate.get("fixture_entry"))
        self.assertFalse((gate.get("fixture_process_candidates") or []))
        self.assertIsNone(gate.get("fixture_record_process"))
        processes = gate.get("processes") or {}
        callers = processes.get("caller_candidates") or []
        nvim = processes.get("origin_nvim_candidates") or []
        self.assertTrue(callers and all(_live(c) for c in callers))
        self.assertTrue(any(c.get("in_origin_tree") for c in callers))
        self.assertTrue(nvim and all(_live(c) for c in nvim))
        self.assertIsInstance(processes.get("origin_process_info"), dict)
        self.assertIsInstance(gate.get("origin_rendered_text"), str)
        self.assertEqual(target.get("run_id"), run_id)
        self.assertEqual(target.get("origin_tab_id"), origin_tab)
        self.assertEqual(target.get("workspace_id"), w_id)
        self.assertEqual(target.get("tab_id"), B)
        self.assertEqual(target.get("pane_id"), PA)
        self.assertEqual(target.get("terminal_id"), TA)
        self.assertEqual(target.get("supervisor"), S)

        # ---------------- Stage 2: native close + retirement while held ----------------
        self.assertTrue(withdrawn.get("settled"), withdrawn.get("observer_error") or withdrawn.get("assessment", {}).get("reasons"))
        self.assertTrue(all((withdrawn.get("assessment") or {}).get("checks", {}).values()),
                        (withdrawn.get("assessment") or {}).get("reasons"))
        close_status = (capture / "native-close.status").read_text(encoding="utf-8").strip()
        self.assertEqual(close_status, "0")
        close_json = json.loads((capture / "native-close.stdout").read_text(encoding="utf-8"))
        self.assertEqual((close_json.get("result") or {}).get("type"), "ok")
        self.assertTrue((capture / "native-close.stderr").exists())
        close_start_ns = int((capture / "native-close-start.ns").read_text(encoding="utf-8").strip())
        close_end_ns = int((capture / "native-close-end.ns").read_text(encoding="utf-8").strip())
        self.assertLessEqual(gate.get("time_ns", 0), close_start_ns)
        self.assertLessEqual(close_start_ns, close_end_ns)
        self.assertEqual(withdrawn.get("native_close_start_ns"), close_start_ns)

        base_panes = gate.get("panes_global") or []
        origin_terminal = next(p.get("terminal_id") for p in base_panes if p.get("pane_id") == origin_pane)
        w_panes_now = withdrawn.get("panes_global") or []
        self.assertFalse(any(p.get("pane_id") == origin_pane or p.get("terminal_id") == origin_terminal
                             or p.get("tab_id") == origin_tab for p in w_panes_now))
        w_tabs_now = (withdrawn.get("tabs_by_workspace") or {}).get(w_id) or []
        self.assertFalse(any(t.get("tab_id") == origin_tab for t in w_tabs_now))
        self.assertTrue(any(p.get("pane_id") == ordinary_pane and p.get("terminal_id") == ordinary_terminal
                            and p.get("tab_id") == ordinary_tab for p in w_panes_now))
        self.assertTrue(any(p.get("pane_id") == PA and p.get("terminal_id") == TA
                            and p.get("tab_id") == B for p in w_panes_now))
        w_entry = (withdrawn.get("runs") or {}).get(run_id) or {}
        w_files = w_entry.get("files") or {}
        w_mtimes = w_entry.get("file_mtimes_ns") or {}
        self.assertIn("retirement.json", w_files)
        self.assertIn("withdrawn.json", w_files)
        self.assertTrue((w_files.get("withdrawn.json") or {}).get("reason"))
        rs = w_files.get("retirement-status.json")
        self.assertIsInstance(rs, dict)
        self.assertIsNot(rs.get("complete"), True)
        self.assertGreaterEqual(w_mtimes.get("retirement.json", 0), close_start_ns)
        self.assertGreaterEqual(w_mtimes.get("withdrawn.json", 0), close_start_ns)
        for absent in ("admission.json", "ready.json", "result.json", "stop.json", "failure.json"):
            self.assertNotIn(absent, w_files)
        self.assertIsNone(w_entry.get("child_identity"))
        self.assertEqual((withdrawn.get("helper") or {}).get("identity"), helper_identity)
        self.assertTrue(_live((withdrawn.get("helper") or {}).get("record")))
        self.assertTrue(_live(w_entry.get("supervisor_record")))
        self.assertTrue(_exact(w_entry.get("supervisor_record"), S))
        self.assertFalse((withdrawn.get("gate") or {}).get("release_supervisor_exists"))
        self.assertIsNone((withdrawn.get("gate") or {}).get("released"))
        self.assertIsNone((withdrawn.get("gate") or {}).get("acquired"))
        self.assertIsNone(withdrawn.get("fixture_entry"))
        self.assertFalse(withdrawn.get("fixture_process_candidates") or [])
        w_proxy = (withdrawn.get("proxy") or {}).get("state") or {}
        held = [req for req in w_proxy.get("requests") or []
                if req.get("method") == "pane.close"
                and (req.get("params") or {}).get("pane_id") == PA
                and isinstance(req.get("hold"), dict)]
        self.assertEqual(len(held), 1)
        held_req = held[0]
        self.assertEqual(held_req["hold"].get("state"), "held")
        self.assertIs(held_req["hold"].get("release_marker_present"), False)
        self.assertNotIn("response", held_req)
        self.assertGreaterEqual(held_req["hold"].get("time_ns", 0), close_start_ns)
        self.assertEqual(held_req["hold"].get("target_terminal_id"), TA)
        self.assertEqual(held_req["hold"].get("target_tab_id"), B)
        peer_identity = ((held_req.get("peer") or {}).get("identity") if isinstance(held_req.get("peer"), dict) else None)
        self.assertTrue(_exact(peer_identity, helper_identity))
        self.assertFalse((withdrawn.get("proxy") or {}).get("release_pane_close_exists"))

        # ---------------- Stage 3: delayed supervisor rejects withdrawal ----------------
        self.assertTrue(failure.get("settled"), failure.get("observer_error") or failure.get("assessment", {}).get("reasons"))
        fail_assessment = failure.get("assessment") or {}
        self.assertTrue(all((fail_assessment.get("checks") or {}).values()), fail_assessment.get("reasons"))
        self.assertGreaterEqual(fail_assessment.get("stable_window_ns", 0), 1_000_000_000)
        released = (failure.get("gate") or {}).get("released")
        acquired = (failure.get("gate") or {}).get("acquired")
        self.assertIsInstance(released, dict)
        self.assertEqual(released.get("phase"), "released")
        self.assertEqual(released.get("pid"), S.get("pid"))
        self.assertEqual(str(released.get("start")), str(S.get("start")))
        self.assertGreaterEqual(released.get("time_ns", 0), w_mtimes.get("retirement.json", 1 << 62))
        self.assertGreaterEqual(released.get("time_ns", 0), w_mtimes.get("withdrawn.json", 1 << 62))
        self.assertGreaterEqual(released.get("time_ns", 0), held_req["hold"].get("time_ns", 1 << 62))
        self.assertIsInstance(acquired, dict)
        self.assertEqual(acquired.get("phase"), "acquired")
        self.assertEqual(acquired.get("pid"), S.get("pid"))
        self.assertEqual(str(acquired.get("start")), str(S.get("start")))
        f_entry = (failure.get("runs") or {}).get(run_id) or {}
        f_files = f_entry.get("files") or {}
        f_mtimes = f_entry.get("file_mtimes_ns") or {}
        failure_doc = f_files.get("failure.json")
        self.assertIsInstance(failure_doc, dict)
        self.assertIs(failure_doc.get("child_admitted"), False)
        self.assertEqual(failure_doc.get("message"), "supervisor failed: HpError")
        self.assertGreaterEqual(f_mtimes.get("failure.json", 0), released.get("time_ns", 1 << 62))
        self.assertTrue(_live(f_entry.get("supervisor_record")))
        self.assertTrue(_exact(f_entry.get("supervisor_record"), S))
        for absent in ("admission.json", "ready.json", "result.json", "stop.json"):
            self.assertNotIn(absent, f_files)
        self.assertIsNone(f_entry.get("child_identity"))
        self.assertIsNot((f_files.get("retirement-status.json") or {}).get("complete"), True)
        self.assertIn("retirement.json", f_files)
        self.assertIn("withdrawn.json", f_files)
        self.assertIsNone(failure.get("fixture_entry"))
        self.assertFalse(failure.get("fixture_process_candidates") or [])
        self.assertTrue(any(p.get("pane_id") == PA and p.get("terminal_id") == TA
                            and p.get("tab_id") == B for p in failure.get("panes_global") or []))
        f_proxy = (failure.get("proxy") or {}).get("state") or {}
        f_held = [req for req in f_proxy.get("requests") or []
                  if req.get("method") == "pane.close"
                  and (req.get("params") or {}).get("pane_id") == PA
                  and isinstance(req.get("hold"), dict)]
        self.assertTrue(f_held and f_held[-1]["hold"].get("state") == "held"
                        and "response" not in f_held[-1]
                        and f_held[-1]["hold"].get("release_marker_present") is False)
        self.assertFalse((failure.get("proxy") or {}).get("release_pane_close_exists"))

        # ---------------- Stage 4: real forwarded close completes cleanup ----------------
        self.assertTrue(complete.get("settled"), complete.get("observer_error") or complete.get("assessment", {}).get("reasons"))
        self.assertTrue(all((complete.get("assessment") or {}).get("checks", {}).values()),
                        (complete.get("assessment") or {}).get("reasons"))
        final_proxy = _load(capture / "proxy-state.json")
        final_held = [req for req in final_proxy.get("requests") or []
                      if req.get("method") == "pane.close"
                      and (req.get("params") or {}).get("pane_id") == PA
                      and isinstance(req.get("hold"), dict)]
        self.assertEqual(len(final_held), 1)
        final_req = final_held[0]
        self.assertEqual(final_req["hold"].get("state"), "release-forward")
        self.assertIs(final_req["hold"].get("timed_out"), False)
        self.assertIs(final_req["hold"].get("release_marker_present"), True)
        response = final_req.get("response")
        self.assertIsInstance(response, dict)
        self.assertIs(response.get("delivered_to_client"), True)
        response_json = response.get("json")
        self.assertIsInstance(response_json, dict)
        self.assertNotIn("error", response_json)
        self.assertIn("result", response_json)
        release_marker_mtime = (capture / "proxy-release-pane-close").stat().st_mtime_ns
        self.assertTrue((capture / "proxy-release-pane-close").exists())
        self.assertGreaterEqual(final_req["hold"].get("released_time_ns", 0), release_marker_mtime)
        self.assertGreaterEqual(final_req.get("forward_time_ns", 0), final_req["hold"].get("released_time_ns", 1 << 62))
        self.assertGreaterEqual(response.get("time_ns", 0), final_req.get("forward_time_ns", 1 << 62))

        c_entry = (complete.get("runs") or {}).get(run_id) or {}
        c_run = c_entry.get("run") or {}
        c_files = c_entry.get("files") or {}
        c_retire = c_files.get("retirement-status.json")
        self.assertIsInstance(c_retire, dict)
        self.assertIs(c_retire.get("complete"), True)
        self.assertEqual(c_retire.get("run_id"), run_id)
        self.assertEqual((c_retire.get("resources") or {}).get("pane_id"), PA)
        self.assertEqual((c_retire.get("resources") or {}).get("terminal_id"), TA)
        self.assertEqual((c_retire.get("resources") or {}).get("tab_id"), B)
        self.assertEqual((c_retire.get("resources") or {}).get("workspace_id"), w_id)
        self.assertIn("retirement.json", c_files)
        self.assertIn("withdrawn.json", c_files)
        self.assertIsNone(_EXACT_RECORD(S.get("pid"), S.get("start")))
        c_panes = complete.get("panes_global") or []
        c_tabs = (complete.get("tabs_by_workspace") or {}).get(w_id) or []
        self.assertFalse(any(p.get("pane_id") in {origin_pane, PA} or p.get("terminal_id") == TA
                             or p.get("tab_id") in {origin_tab, B} for p in c_panes))
        self.assertFalse(any(t.get("tab_id") in {origin_tab, B} for t in c_tabs))
        self.assertEqual({t.get("tab_id") for t in c_tabs}, {ordinary_tab})
        self.assertTrue(any(p.get("pane_id") == ordinary_pane and p.get("terminal_id") == ordinary_terminal
                            and p.get("tab_id") == ordinary_tab for p in c_panes))
        self.assertTrue(_pane_keys(complete) <= _pane_keys(gate))
        self.assertTrue(_tab_keys(complete) <= _tab_keys(gate))
        self.assertEqual(set(complete.get("run_dirs") or []), {run_id})
        self.assertEqual(complete.get("counter"), gate.get("counter"))
        self.assertEqual(c_run.get("tab_id"), B)
        self.assertEqual(c_run.get("origin_tab_id"), origin_tab)
        assoc = complete.get("associations")
        self.assertIsInstance(assoc, dict)
        base_tabs = {tab.get("tab_id") for tabs in (gate.get("tabs_by_workspace") or {}).values()
                     for tab in (tabs or [])}
        for key, value in assoc.items():
            self.assertIn(key, gate.get("associations") or {})
            self.assertIsInstance(value, dict)
            self.assertIn(value.get("tab_id"), base_tabs)
            self.assertNotEqual(value.get("tab_id"), ordinary_tab)
        self.assertFalse(any(isinstance(v, dict) and v.get("tab_id") == B and
                             any(p.get("tab_id") == B for p in c_panes)
                             for v in assoc.values()))
        self.assertEqual((complete.get("helper") or {}).get("identity"), helper_identity)
        self.assertTrue(_live((complete.get("helper") or {}).get("record")))
        self.assertIsNone(complete.get("fixture_entry"))
        self.assertFalse(complete.get("fixture_process_candidates") or [])
        self.assertIn("pane_not_found", (complete.get("api_errors") or {}).get(f"pane.get:{run_id}", ""))
        for absent in ("admission.json", "ready.json", "result.json", "stop.json"):
            self.assertNotIn(absent, c_files)
        self.assertIsNone(c_entry.get("child_identity"))
        prior_callers = processes.get("caller_candidates") or []
        prior_nvim = processes.get("origin_nvim_candidates") or []
        for record in prior_callers + prior_nvim:
            self.assertIsNone(_EXACT_RECORD(record.get("pid"), record.get("start")),
                              f"prior local identity still present: {record}")

        # ---------------- Stage 5: bounded no-resurrection window ----------------
        self.assertTrue(post.get("settled"), post.get("observer_error") or post.get("assessment", {}).get("reasons"))
        post_assessment = post.get("assessment") or {}
        self.assertTrue(all((post_assessment.get("checks") or {}).values()), post_assessment.get("reasons"))
        self.assertGreaterEqual(post.get("time_ns", 0), complete.get("time_ns", 0) + 1_000_000_000)
        self.assertEqual(set(post.get("run_dirs") or []), {run_id})
        self.assertEqual(post.get("counter"), gate.get("counter"))
        self.assertTrue(_pane_keys(post) == _pane_keys(complete))
        self.assertTrue(_tab_keys(post) == _tab_keys(complete))
        self.assertTrue(any(p.get("pane_id") == ordinary_pane and p.get("terminal_id") == ordinary_terminal
                            for p in post.get("panes_global") or []))
        self.assertIsNone(post.get("fixture_entry"))
        self.assertFalse(post.get("fixture_process_candidates") or [])
        p_entry = (post.get("runs") or {}).get(run_id) or {}
        p_files = p_entry.get("files") or {}
        for absent in ("admission.json", "ready.json", "result.json", "stop.json"):
            self.assertNotIn(absent, p_files)
        self.assertIs((p_files.get("retirement-status.json") or {}).get("complete"), True)
        for record in prior_callers + prior_nvim:
            self.assertIsNone(_EXACT_RECORD(record.get("pid"), record.get("start")))
        self.assertEqual((post.get("helper") or {}).get("identity"), helper_identity)
        self.assertTrue(_live((post.get("helper") or {}).get("record")))
        self.assertTrue((complete.get("assessment") or {}).get("caller_host_closed"))
        self.assertIs((complete.get("assessment") or {}).get("caller_error_text_applicable"), False)


def _EXACT_RECORD(pid: Any, start: Any) -> Any:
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


if __name__ == "__main__":
    unittest.main()
