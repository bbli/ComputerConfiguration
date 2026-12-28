"""ORIGIN-CLOSE-SOLE: sole-workspace origin close creates ordinary N before backing removal.

Captured-evidence validator for the real original-Herdr/Neovim/offline-fixture
procedure.  It does not require a live server; it checks the passive public
API/event/log, owner-state and exact /proc artifacts in the fresh capture.
"""
from __future__ import annotations

import json
import os
import re
import unittest
from collections import Counter
from pathlib import Path
from typing import Any


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise AssertionError(f"artifact is not an object: {path}")
    return value


def _exact(record: Any, identity: dict[str, Any]) -> bool:
    return bool(isinstance(record, dict)
                and record.get("pid") == identity.get("pid")
                and str(record.get("start")) == str(identity.get("start")))


def _live(record: Any) -> bool:
    return bool(isinstance(record, dict) and record.get("state") != "Z")


def _leaf_command(layout: Any, pane_id: Any) -> Any:
    root = layout.get("root") if isinstance(layout, dict) else None

    def find(node: Any) -> Any:
        if not isinstance(node, dict):
            return None
        if node.get("type") == "pane":
            return node if node.get("pane_id") == pane_id else None
        return find(node.get("first")) or find(node.get("second"))

    leaf = find(root)
    return leaf.get("command") if isinstance(leaf, dict) else None


def _run_target(pre: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    origin = pre.get("requested_origin_tab_id")
    matches = [(run_id, entry) for run_id, entry in (pre.get("runs") or {}).items()
               if (entry.get("run") or {}).get("origin_tab_id") == origin]
    if len(matches) != 1:
        raise AssertionError(f"expected exactly one origin run, got {len(matches)}")
    return matches[0]


def _stop_claim(files: dict[str, Any], run_id: str, child: Any) -> bool:
    stop = files.get("stop-result.json")
    return bool(isinstance(stop, dict)
                and stop.get("run_id") == run_id
                and stop.get("complete") is True
                and stop.get("original_reaped") is True
                and stop.get("child") == child)


def _retire_claim(files: dict[str, Any], run_id: str) -> bool:
    status = files.get("retirement-status.json")
    return bool(isinstance(status, dict)
                and status.get("run_id") == run_id
                and status.get("complete") is True)


def _event_kind(event: Any) -> Any:
    if not isinstance(event, dict):
        return None
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    return event.get("event") or data.get("type")


_FIELD_RE = re.compile(r'([A-Za-z0-9_.-]+)=(?:"((?:[^"\\]|\\.)*)"|([^\s]+))')


def _log_fields(line: str) -> dict[str, str]:
    result = {}
    for match in _FIELD_RE.finditer(line):
        result[match.group(1)] = match.group(2) if match.group(2) is not None else match.group(3)
    return result


def _new_log_line_indexes(before: list[str], after: list[str]) -> list[int]:
    if after[:len(before)] == before:
        return list(range(len(before), len(after)))
    remaining = Counter(before)
    indexes = []
    for index, line in enumerate(after):
        if remaining[line] > 0:
            remaining[line] -= 1
        else:
            indexes.append(index)
    return indexes


def _api_requests(lines: list[str], new_indexes: list[int]) -> list[dict[str, Any]]:
    requests = []
    for index in new_indexes:
        if index >= len(lines):
            continue
        fields = _log_fields(lines[index])
        if fields.get("event") not in ("api.request.start", "api.request.complete"):
            continue
        requests.append({
            "line_index": index,
            "line": lines[index],
            **fields,
        })
    return requests


def _pane_present_in_state(state: dict[str, Any], pane_id: Any, terminal_id: Any,
                           tab_id: Any, workspace_id: Any) -> bool:
    return any(
        p.get("pane_id") == pane_id or p.get("terminal_id") == terminal_id
        or p.get("tab_id") == tab_id
        for p in (state.get("panes_global") or [])
        if p.get("workspace_id") == workspace_id
    )


def _new_tabs_in_state(state: dict[str, Any], workspace_id: Any, origin_tab: Any,
                       backing_tab: Any) -> list[dict[str, Any]]:
    tabs = ((state.get("tabs_by_workspace") or {}).get(workspace_id) or [])
    return [tab for tab in tabs if tab.get("tab_id") not in {origin_tab, backing_tab}]


class TestOriginCloseSole(unittest.TestCase):
    def test_origin_close_sole(self) -> None:
        capture_map = os.environ.get("HP_ORIGIN_LIFECYCLE_CAPTURE_MAP")
        selected = _load(Path(capture_map)).get("ORIGIN-CLOSE-SOLE") if capture_map else None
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

        established = _load(capture / "observer-cycle-established.json")
        pre = _load(capture / "observer-pre-close.json")
        final = _load(capture / "observer-post-close.json")

        # ---------------- Stage 1: owned session/helper and sole W O+B ----------
        session = pre.get("session_entry") or {}
        self.assertIs(session.get("running"), True)
        self.assertTrue(pre.get("socket_path"))
        self.assertTrue(pre.get("session_dir"))
        self.assertTrue(pre.get("state_root"))
        self.assertTrue(pre.get("snapshot") and not pre["snapshot"].get("error_status"))
        helper = pre.get("helper") or {}
        self.assertIs(helper.get("live_non_zombie"), True, "helper exact process must be live")
        helper_identity = (helper.get("file") or {}).get("process")
        self.assertIsInstance(helper_identity, dict)
        self.assertTrue(_exact(helper.get("record"), helper_identity))

        origin_o = pre.get("requested_origin_tab_id")
        origin_po = pre.get("requested_origin_pane_id")
        origin_pane = (pre.get("origin") or {}).get("pane") or {}
        origin_ho = origin_pane.get("terminal_id")
        self.assertTrue(origin_o and origin_po and origin_ho)
        self.assertEqual(origin_pane.get("pane_id"), origin_po)
        self.assertEqual(origin_pane.get("tab_id"), origin_o)
        w_id = origin_pane.get("workspace_id")
        self.assertTrue(w_id)
        self.assertEqual(origin_pane.get("workspace_id"), w_id)

        tabs_w_pre = (pre.get("tabs_by_workspace") or {}).get(w_id)
        self.assertIsInstance(tabs_w_pre, list)
        pre_w_tabs = {tab.get("tab_id"): tab for tab in tabs_w_pre}
        self.assertEqual(len(tabs_w_pre), 2, "workspace W must contain exactly O and B before close")
        self.assertIn(origin_o, pre_w_tabs)
        panes_global_pre = pre.get("panes_global") or []
        w_panes_pre = [p for p in panes_global_pre if p.get("workspace_id") == w_id]
        self.assertEqual(len(w_panes_pre), 2, "sole W must have origin PO and backing PA only")
        self.assertEqual({p.get("workspace_id") for p in w_panes_pre}, {w_id})
        self.assertIn(origin_po, {p.get("pane_id") for p in w_panes_pre})
        backing_panes_pre = [p for p in w_panes_pre if p.get("pane_id") != origin_po]
        self.assertEqual(len(backing_panes_pre), 1)
        backing_pane_pre = backing_panes_pre[0]
        backing_b = backing_pane_pre.get("tab_id")
        backing_pa = backing_pane_pre.get("pane_id")
        backing_ta = backing_pane_pre.get("terminal_id")
        self.assertTrue(backing_b and backing_pa and backing_ta)
        self.assertNotIn(backing_b, {origin_o})
        self.assertIn(backing_b, pre_w_tabs)
        self.assertEqual(pre_w_tabs[backing_b].get("workspace_id"), w_id)
        self.assertEqual(pre_w_tabs[backing_b].get("pane_count"), 1)
        backing_panes_for_b = [p for p in panes_global_pre if p.get("tab_id") == backing_b]
        self.assertEqual({p.get("pane_id") for p in backing_panes_for_b}, {backing_pa})
        self.assertEqual(backing_panes_for_b[0].get("terminal_id"), backing_ta)
        # No replacement tab existed before close.
        self.assertFalse(any(t.get("tab_id") not in {origin_o, backing_b} for t in tabs_w_pre))

        run_id, run_entry = _run_target(pre)
        run = run_entry.get("run") or {}
        self.assertEqual(run.get("id"), run_id)
        self.assertEqual(run.get("origin_tab_id"), origin_o)
        self.assertEqual(run.get("workspace_id"), w_id)
        self.assertEqual(run.get("tab_id"), backing_b)
        self.assertEqual(run.get("pane_id"), backing_pa)
        self.assertEqual(run.get("terminal_id"), backing_ta)
        self.assertEqual(set(pre.get("run_dirs") or []), {run_id})
        self.assertEqual(set((pre.get("runs") or {}).keys()), {run_id})
        pre_files = run_entry.get("files") or {}
        for absent in ("stop.json", "stop-result.json", "retirement.json",
                       "retirement-status.json", "result.json", "failure.json",
                       "withdrawn.json", "withdrawal.json"):
            self.assertNotIn(absent, pre_files, f"unexpected pre-close {absent}")
        ready = pre_files.get("ready.json") or {}
        admission = pre_files.get("admission.json") or {}
        expected_a = ready.get("child") or admission.get("child")
        self.assertIsInstance(expected_a, dict)
        self.assertEqual(expected_a, admission.get("child"))
        supervisor_identity = ready.get("supervisor") or pre_files.get("supervisor.json") or {}
        self.assertIsInstance(supervisor_identity, dict)
        self.assertTrue(_live(run_entry.get("supervisor_record")))
        self.assertTrue(_exact(run_entry.get("supervisor_record"), supervisor_identity))
        self.assertTrue(_live(run_entry.get("child_record")))
        self.assertTrue(_exact(run_entry.get("child_record"), expected_a))
        pane_pre = run_entry.get("pane") or {}
        self.assertEqual(pane_pre.get("pane_id"), backing_pa)
        self.assertEqual(pane_pre.get("tab_id"), backing_b)
        self.assertEqual(pane_pre.get("terminal_id"), backing_ta)
        self.assertEqual(pane_pre.get("workspace_id"), w_id)
        process_info_pre = run_entry.get("process_info") or {}
        self.assertEqual(process_info_pre.get("shell_pid"), supervisor_identity.get("pid"))
        self.assertEqual(_leaf_command(run_entry.get("layout"), backing_pa), run.get("command"))
        # Pre-close cycle witness (real Neovim/embedded client path).
        self.assertTrue(established.get("cycle", {}).get("nvim_candidates"))
        self.assertTrue(established.get("cycle", {}).get("client_candidates"))
        self.assertTrue(established.get("cycle", {}).get("transport_candidates"))

        # ---------------- Stage 2: established A and covered C ---------------
        fixture_a = _load(capture / "fixture.json")
        fixture_c = _load(capture / "fixture-child.json")
        a_identity = {"pid": fixture_a.get("pid"), "start": fixture_a.get("start")}
        c_identity = {"pid": fixture_c.get("pid"), "start": fixture_c.get("start")}
        self.assertTrue(a_identity["pid"] and a_identity["start"] is not None)
        self.assertTrue(c_identity["pid"] and c_identity["start"] is not None)
        self.assertEqual(a_identity, expected_a)
        self.assertEqual(fixture_a.get("phase"), "busy")
        self.assertIs(fixture_a.get("child_ready"), True)
        self.assertEqual(fixture_a.get("group"), a_identity["pid"])
        self.assertEqual(fixture_a.get("session"), a_identity["pid"])
        self.assertEqual(fixture_c.get("pid"), c_identity["pid"])
        self.assertEqual(str(fixture_c.get("start")), str(c_identity["start"]))
        self.assertEqual(fixture_c.get("group"), a_identity["pid"])
        self.assertEqual(fixture_c.get("session"), a_identity["pid"])
        self.assertIs(fixture_c.get("ready"), True)
        self.assertIs(fixture_c.get("handlers_installed"), True)
        self.assertEqual(fixture_c.get("phase"), "busy")
        fixture_pre = pre.get("fixture") or {}
        pre_a = fixture_pre.get("process_a")
        pre_c = fixture_pre.get("process_c")
        self.assertTrue(_live(pre_a) and _exact(pre_a, a_identity))
        self.assertTrue(_live(pre_c) and _exact(pre_c, c_identity))
        self.assertEqual(pre_a.get("pgrp"), a_identity["pid"])
        self.assertEqual(pre_a.get("session"), a_identity["pid"])
        self.assertEqual(pre_c.get("pgrp"), a_identity["pid"])
        self.assertEqual(pre_c.get("session"), a_identity["pid"])
        self.assertEqual(pre_c.get("ppid"), a_identity["pid"])
        self.assertIsNone((fixture_pre.get("signals_a") or {}).get("value"))
        self.assertIsNone((fixture_pre.get("signals_c") or {}).get("value"))
        # No pre-close termination was requested by the procedure.
        self.assertNotIn("stop.json", pre_files)
        self.assertNotIn("stop-result.json", pre_files)

        close_status_text = (capture / "native-close.status").read_text(encoding="utf-8").strip()
        self.assertEqual(close_status_text, "0")
        close_stdout = (capture / "native-close.stdout").read_text(encoding="utf-8")
        close_json = json.loads(close_stdout)
        self.assertEqual((close_json.get("result") or {}).get("type"), "ok")
        self.assertTrue((capture / "native-close.stderr").exists())
        close_start_ns = int((capture / "native-close-start.ns").read_text(encoding="utf-8").strip())
        close_end_ns = int((capture / "native-close-end.ns").read_text(encoding="utf-8").strip())
        self.assertLessEqual(pre.get("time_ns", 0), close_start_ns)
        self.assertLessEqual(close_start_ns, close_end_ns)
        self.assertLessEqual(fixture_a.get("time_ns", 0), close_start_ns)
        self.assertLessEqual(fixture_c.get("time_ns", 0), close_start_ns)

        # ---------------- Stage 3: single destructive close removes O --------
        poll_paths = sorted(capture.glob("observer-post-close-[0-9][0-9][0-9].json"))
        self.assertTrue(poll_paths, "numbered post-close observer polls must be retained")
        polls = [_load(path) for path in poll_paths]
        if not polls or polls[-1].get("time_ns") != final.get("time_ns"):
            polls.append(final)
        post_polls = [poll for poll in polls
                      if poll.get("gather_started_ns", poll.get("time_ns", 0)) >= close_end_ns]
        self.assertTrue(post_polls, "no post-close observer poll retained")
        saw_b_only_after_close = False
        for poll in post_polls:
            poll_tabs_w = ((poll.get("tabs_by_workspace") or {}).get(w_id))
            self.assertIsInstance(poll_tabs_w, list)
            poll_panes = poll.get("panes_global") or []
            self.assertFalse(any(p.get("terminal_id") == origin_ho or p.get("pane_id") == origin_po
                                 or p.get("tab_id") == origin_o for p in poll_panes),
                             "origin O/PO/HO present after native close")
            self.assertFalse(any(t.get("tab_id") == origin_o for t in poll_tabs_w),
                             "origin O tab present after native close")
            new_poll_tabs = [t for t in poll_tabs_w
                             if t.get("tab_id") not in {origin_o, backing_b}]
            self.assertLessEqual(len(new_poll_tabs), 1, "extra W tab after close")
            b_present_poll = any(p.get("pane_id") == backing_pa
                                 or p.get("terminal_id") == backing_ta
                                 or p.get("tab_id") == backing_b for p in poll_panes)
            if b_present_poll and not new_poll_tabs:
                self.assertEqual({t.get("tab_id") for t in poll_tabs_w}, {backing_b},
                                 "B must be sole remaining W tab at the close boundary")
                saw_b_only_after_close = True
        self.assertTrue(saw_b_only_after_close,
                        "no completed poll witnessed B as sole remaining W backing after O close")

        # ---------------- Stage 4: termination before retirement/removal -----
        final_fixture = final.get("fixture") or {}
        self.assertIsNone(final_fixture.get("process_a"),
                          "A exact PID/start must be absent including zombie")
        self.assertIsNone(final_fixture.get("process_c"),
                          "C exact PID/start must be absent including zombie")
        final_run_entry = (final.get("runs") or {}).get(run_id) or {}
        final_files = final_run_entry.get("files") or {}
        final_mtimes = final_run_entry.get("file_mtimes_ns") or {}
        final_stop = final_files.get("stop-result.json")
        self.assertIsInstance(final_stop, dict)
        self.assertEqual(final_stop.get("run_id"), run_id)
        self.assertIs(final_stop.get("complete"), True)
        self.assertIs(final_stop.get("original_reaped"), True)
        self.assertEqual(final_stop.get("child"), expected_a)
        self.assertIsNone(final_run_entry.get("supervisor_record"),
                          "dedicated supervisor S_A exact PID/start must be absent including zombie")
        self.assertTrue(_retire_claim(final_files, run_id))
        self.assertNotIn("failure.json", final_files)
        self.assertNotIn("withdrawn.json", final_files)
        self.assertIsNotNone(final_mtimes.get("stop-result.json"))
        self.assertIsNotNone(final_mtimes.get("retirement-status.json"))
        self.assertGreaterEqual(final_mtimes["stop-result.json"], close_start_ns)
        self.assertLessEqual(final_mtimes["stop-result.json"] - close_start_ns, 30_000_000_000)
        self.assertGreaterEqual(final_mtimes["retirement-status.json"], final_mtimes["stop-result.json"])
        self.assertLessEqual(final_mtimes["retirement-status.json"] - close_start_ns, 30_000_000_000)
        self.assertLessEqual(final.get("time_ns", 0) - close_start_ns, 31_000_000_000)

        # Fixture termination receipts (corroboration): never before close.
        for role in ("signals_a", "signals_c"):
            signal_doc = (final_fixture.get(role) or {}).get("value")
            if isinstance(signal_doc, dict):
                for event in signal_doc.get("events") or []:
                    self.assertGreaterEqual(event.get("time_ns", 0), close_start_ns,
                                            f"{role} signal before native close")
                    self.assertIs(event.get("completion_emitted"), False)

        # Every post-close poll must keep target resources while A/C/stop are
        # unsettled, and must not claim completion before B gone and N exists.
        final_n_tabs = [t for t in ((final.get("tabs_by_workspace") or {}).get(w_id) or [])
                        if t.get("tab_id") not in {origin_o, backing_b}]
        self.assertEqual(len(final_n_tabs), 1)
        final_n_id = final_n_tabs[0].get("tab_id")
        for poll in post_polls:
            fx = poll.get("fixture") or {}
            a_now = fx.get("process_a")
            c_now = fx.get("process_c")
            a_absent_now = a_now is None
            c_absent_now = c_now is None
            files_now = (((poll.get("runs") or {}).get(run_id) or {}).get("files") or {})
            stop_now = _stop_claim(files_now, run_id, expected_a)
            retire_now = _retire_claim(files_now, run_id)
            panes_now = poll.get("panes_global") or []
            b_now = any(p.get("pane_id") == backing_pa or p.get("terminal_id") == backing_ta
                        or p.get("tab_id") == backing_b for p in panes_now)
            tabs_w_now = ((poll.get("tabs_by_workspace") or {}).get(w_id) or [])
            n_now = any(t.get("tab_id") == final_n_id for t in tabs_w_now)
            self.assertFalse(stop_now and (not a_absent_now or not c_absent_now),
                             "complete/reaped stop claim while A/C present")
            self.assertFalse(retire_now and (not a_absent_now or not c_absent_now or not stop_now),
                             "retirement complete while A/C present or stop evidence absent")
            self.assertFalse((not b_now) and (not a_absent_now or not c_absent_now or not stop_now),
                             "backing removed before A/C absence and stop evidence")
            self.assertFalse((not b_now) and not n_now,
                             "backing removed while no replacement N existed")
            self.assertFalse(retire_now and b_now,
                             "retirement complete while backing still present")
            if retire_now:
                self.assertTrue(n_now and not b_now and a_absent_now and c_absent_now and stop_now)

        # ---------------- Stage 5: ordinary replacement N before B close -----
        final_w_tabs = (final.get("tabs_by_workspace") or {}).get(w_id)
        self.assertIsInstance(final_w_tabs, list)
        self.assertEqual({t.get("tab_id") for t in final_w_tabs}, {final_n_id})
        n_tab = final_w_tabs[0]
        self.assertEqual(n_tab.get("workspace_id"), w_id)
        final_w_panes = [p for p in (final.get("panes_global") or []) if p.get("workspace_id") == w_id]
        self.assertEqual({p.get("tab_id") for p in final_w_panes}, {final_n_id})
        self.assertEqual(len(final_w_panes), 1)
        final_n_pane = final_w_panes[0]
        n_pane = final_n_pane.get("pane_id")
        n_terminal = final_n_pane.get("terminal_id")
        self.assertTrue(n_pane and n_terminal)
        self.assertNotIn(final_n_id, {origin_o, backing_b})
        self.assertNotIn(n_pane, {origin_po, backing_pa})
        self.assertNotIn(n_terminal, {origin_ho, backing_ta})
        ws_entries = final.get("workspace_panes") or []
        n_entry = next((entry for entry in ws_entries
                        if (entry.get("pane") or {}).get("pane_id") == n_pane), None)
        self.assertIsInstance(n_entry, dict)
        n_leaf = n_entry.get("leaf_command")
        if n_leaf is not None:
            self.assertNotEqual(n_leaf, run.get("command"))
            leaf_text = " ".join(n_leaf) if isinstance(n_leaf, list) else str(n_leaf)
            self.assertNotIn("_supervise", leaf_text)
        n_process_info = n_entry.get("process_info") or {}
        n_processes = n_process_info.get("foreground_processes") or []
        self.assertTrue(n_processes, "ordinary N foreground shell process evidence missing")
        for process in n_processes:
            argv = process.get("argv") or []
            text = (" ".join(str(part) for part in argv) + " "
                    + str(process.get("cmdline") or "") + " " + str(process.get("name") or ""))
            self.assertNotIn("_supervise", text)
            self.assertNotEqual(argv, run.get("command"))
        # Public event identities, no lost events/errors.
        events_doc = _load(capture / "observer-events.json")
        self.assertTrue((events_doc.get("subscription") or {}).get("started") is True)
        self.assertEqual(events_doc.get("errors") or [], [])
        events = events_doc.get("events") or []
        self.assertFalse(any(_event_kind(ev) == "events_lost" for ev in events), "events_lost observed")
        tab_created = [ev for ev in events if _event_kind(ev) == "tab_created"]
        matching_tab_created = []
        for event in tab_created:
            data = event.get("data") or {}
            tab = data.get("tab") or {}
            if (tab.get("tab_id") == final_n_id and tab.get("workspace_id") == w_id
                    and tab.get("tab_id") not in {origin_o, backing_b}):
                matching_tab_created.append(event)
        self.assertEqual(len(tab_created), 1, "exactly one new tab_created event expected")
        self.assertEqual(len(matching_tab_created), 1)
        pane_created = [ev for ev in events if _event_kind(ev) == "pane_created"]
        matching_pane_created = []
        for event in pane_created:
            pane = (event.get("data") or {}).get("pane") or {}
            if (pane.get("pane_id") == n_pane and pane.get("terminal_id") == n_terminal
                    and pane.get("workspace_id") == w_id and pane.get("tab_id") == final_n_id):
                matching_pane_created.append(event)
        self.assertGreaterEqual(len(matching_pane_created), 1,
                                "pane_created for N root PN/TN missing from public events")
        pane_closed = [ev for ev in events if _event_kind(ev) == "pane_closed"]
        matching_pane_closed = [
            ev for ev in pane_closed
            if (ev.get("data") or {}).get("pane_id") == backing_pa
            and (ev.get("data") or {}).get("workspace_id") == w_id
        ]
        self.assertGreaterEqual(len(matching_pane_closed), 1,
                                "pane_closed for B PA missing from public events")

        # Named server log before/after stop; request order and uniqueness.
        before_log = capture / "herdr-server-before-close.log"
        after_log = capture / "herdr-server-after-stop.log"
        if not after_log.exists():
            after_log = capture / "herdr-server-after-close.log"
        self.assertTrue(before_log.exists(), "pre-close named Herdr server log missing")
        self.assertTrue(after_log.exists(), "post-close named Herdr server log missing")
        before_lines = before_log.read_text(encoding="utf-8", errors="replace").splitlines()
        after_lines = after_log.read_text(encoding="utf-8", errors="replace").splitlines()
        new_indexes = _new_log_line_indexes(before_lines, after_lines)
        requests = _api_requests(after_lines, new_indexes)
        tab_reqs = [r for r in requests if r.get("method") == "tab.create"]
        pane_reqs = [r for r in requests if r.get("method") == "pane.close"]
        tab_ok = [r for r in tab_reqs if r.get("event") == "api.request.complete"
                  and r.get("outcome") == "ok"]
        pane_ok = [r for r in pane_reqs if r.get("event") == "api.request.complete"
                   and r.get("outcome") == "ok"]
        self.assertEqual(len({r.get("request_id") for r in tab_reqs}), 1,
                         "unique post-close tab.create request required")
        self.assertEqual(len({r.get("request_id") for r in tab_ok}), 1,
                         "successful post-close tab.create completion required")
        self.assertEqual({r.get("request_id") for r in tab_ok},
                         {r.get("request_id") for r in tab_reqs})
        self.assertEqual(len({r.get("request_id") for r in pane_reqs}), 1,
                         "unique post-close pane.close request required")
        self.assertEqual(len({r.get("request_id") for r in pane_ok}), 1,
                         "successful post-close pane.close completion required")
        self.assertEqual({r.get("request_id") for r in pane_ok},
                         {r.get("request_id") for r in pane_reqs})
        tab_complete_rows = [r for r in tab_ok if r.get("event") == "api.request.complete"]
        pane_start_rows = [r for r in pane_reqs if r.get("event") == "api.request.start"]
        log_order = bool(tab_complete_rows and pane_start_rows
                         and tab_complete_rows[0]["line_index"] < pane_start_rows[0]["line_index"])
        # Independent fallback chronology: public poll shows N coexisting with B.
        co_presence = False
        for poll in post_polls:
            poll_tabs_w = ((poll.get("tabs_by_workspace") or {}).get(w_id) or [])
            has_n = any(t.get("tab_id") == final_n_id for t in poll_tabs_w)
            has_b = any(p.get("pane_id") == backing_pa or p.get("terminal_id") == backing_ta
                        or p.get("tab_id") == backing_b for p in (poll.get("panes_global") or []))
            if has_n and has_b:
                co_presence = True
                break
        self.assertTrue(log_order or co_presence,
                        "N-before-B-close ordering neither logged nor observed by N+B co-presence")

        # ---------------- Stage 6: final cleanup, no replacement run --------
        assessment = final.get("close_assessment") or {}
        self.assertTrue(final.get("settled"), final.get("observer_error") or assessment.get("reasons"))
        self.assertTrue(assessment.get("positive_complete"), assessment.get("reasons"))
        self.assertFalse(assessment.get("contradiction_observed"))
        self.assertFalse(assessment.get("premature_removal_observed"))
        self.assertFalse(assessment.get("premature_complete_observed"))
        self.assertEqual(assessment.get("new_tab_id"), final_n_id)
        self.assertEqual(assessment.get("new_pane_id"), n_pane)
        self.assertEqual(assessment.get("new_terminal_id"), n_terminal)
        final_panes = final.get("panes_global") or []
        self.assertFalse(any(p.get("pane_id") in {origin_po, backing_pa, n_pane}
                             and p.get("pane_id") != n_pane
                             for p in final_panes))
        self.assertFalse(any(p.get("terminal_id") in {origin_ho, backing_ta}
                             for p in final_panes))
        self.assertFalse(any(p.get("tab_id") in {origin_o, backing_b}
                             for p in final_panes))
        # Same run directory set/counter; no new or reassigned hp run.
        self.assertEqual(set(final.get("run_dirs") or []), {run_id})
        self.assertEqual(final.get("counter"), pre.get("counter"))
        self.assertEqual(set((final.get("runs") or {}).keys()), {run_id})
        final_run_doc = final_run_entry.get("run") or {}
        self.assertEqual(final_run_doc.get("id"), run_id)
        self.assertEqual(final_run_doc.get("origin_tab_id"), origin_o)
        self.assertEqual(final_run_doc.get("tab_id"), backing_b)
        self.assertNotEqual(final_run_doc.get("origin_tab_id"), final_n_id)
        self.assertNotEqual(final_run_doc.get("tab_id"), final_n_id)
        assoc = final.get("associations") or {}
        if isinstance(assoc, dict):
            self.assertFalse(any(key == final_n_id or (isinstance(value, dict)
                                                       and value.get("tab_id") == final_n_id)
                                 for key, value in assoc.items()))
        self.assertEqual((final.get("owned_processes") or {}).get("supervisor"), [],
                         "no owned hp supervisor may remain")
        retire = final_files.get("retirement-status.json") or {}
        self.assertEqual(retire.get("run_id"), run_id)
        self.assertIs(retire.get("complete"), True)
        resources = retire.get("resources")
        if isinstance(resources, dict):
            self.assertEqual(resources.get("tab_id"), backing_b)
            self.assertEqual(resources.get("pane_id"), backing_pa)
            self.assertEqual(resources.get("terminal_id"), backing_ta)
            self.assertEqual(resources.get("workspace_id"), w_id)
        replacement = final_files.get("replacement.json")
        if isinstance(replacement, dict) and replacement.get("tab_id"):
            self.assertEqual(replacement.get("tab_id"), final_n_id)
            self.assertEqual(replacement.get("terminal_id"), n_terminal)

        # Direct final pane.get PA must fail pane_not_found.
        pa_status = capture / "final-pane-get-pa.status"
        pa_stderr = capture / "final-pane-get-pa.stderr"
        self.assertTrue(pa_status.exists(), "final pane.get PA disposition missing")
        self.assertTrue(pa_stderr.exists(), "final pane.get PA stderr missing")
        self.assertNotEqual(pa_status.read_text(encoding="utf-8").strip(), "0")
        self.assertIn("pane_not_found", pa_stderr.read_text(encoding="utf-8"))

        # No identities beyond N/PN/TN may be added; only O/B resources leave.
        baseline_panes = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
                          for p in panes_global_pre}
        final_pane_keys = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
                           for p in final_panes}
        origin_key = next(key for key in baseline_panes if key[0] == origin_po)
        backing_key = next(key for key in baseline_panes if key[0] == backing_pa)
        expected_final = (baseline_panes - {origin_key, backing_key}) | {
            (n_pane, n_terminal, final_n_id, w_id)
        }
        self.assertEqual(final_pane_keys, expected_final,
                         "unexpected final pane/terminal identity set")
        baseline_tabs_by_ws = {
            wid: {tab.get("tab_id") for tab in tabs}
            for wid, tabs in (pre.get("tabs_by_workspace") or {}).items()
        }
        final_tabs_by_ws = {
            wid: {tab.get("tab_id") for tab in tabs}
            for wid, tabs in (final.get("tabs_by_workspace") or {}).items()
        }
        expected_tabs = {wid: set(ids) for wid, ids in baseline_tabs_by_ws.items()}
        expected_tabs[w_id] = {final_n_id}
        self.assertEqual(final_tabs_by_ws, expected_tabs,
                         "unexpected tab identities or workspace replacement")


if __name__ == "__main__":
    unittest.main()
