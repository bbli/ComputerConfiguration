"""ORIGIN-CLOSE-CHILD: prompt abort, reap A and terminate covered child C.

Captured-evidence validator. It evaluates raw passive observer, fixture signal,
exact /proc identity, public topology and owner-state artifacts; it does not
run Herdr or require a live session.
"""
from __future__ import annotations

import json
import os
import signal
import unittest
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


def _leaf_command(layout: Any, pane_id: str) -> Any:
    root = layout.get("root") if isinstance(layout, dict) else None

    def find(node: Any) -> Any:
        if not isinstance(node, dict):
            return None
        if node.get("type") == "pane":
            return node if node.get("pane_id") == pane_id else None
        return find(node.get("first")) or find(node.get("second"))

    leaf = find(root)
    return leaf.get("command") if isinstance(leaf, dict) else None


def _ordinary_ok(state: dict[str, Any], workspace: str, tab_id: str,
                 pane_id: str, terminal_id: str) -> bool:
    ordinary = state.get("ordinary") or {}
    tab = ordinary.get("tab") or {}
    panes = ordinary.get("panes") or []
    tabs_w = (state.get("tabs_by_workspace") or {}).get(workspace)
    return bool(isinstance(tabs_w, list)
                and any(t.get("tab_id") == tab_id for t in tabs_w)
                and tab.get("tab_id") == tab_id
                and any(p.get("pane_id") == pane_id and p.get("terminal_id") == terminal_id
                        for p in panes))


def _stop_claim(files: dict[str, Any], run_id: str, child_identity: Any) -> bool:
    stop = files.get("stop-result.json")
    return bool(isinstance(stop, dict)
                and stop.get("run_id") == run_id
                and stop.get("complete") is True
                and stop.get("original_reaped") is True
                and stop.get("child") == child_identity)


def _retire_claim(files: dict[str, Any], run_id: str) -> bool:
    status = files.get("retirement-status.json")
    return bool(isinstance(status, dict)
                and status.get("run_id") == run_id
                and status.get("complete") is True)


class TestOriginCloseChild(unittest.TestCase):
    def test_origin_close_child(self) -> None:
        capture_map = os.environ.get("HP_ORIGIN_LIFECYCLE_CAPTURE_MAP")
        selected = _load(Path(capture_map)).get("ORIGIN-CLOSE-CHILD") if capture_map else None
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
        after_quit = _load(capture / "observer-cycle-after-quit.json")
        pre = _load(capture / "observer-pre-close.json")
        final = _load(capture / "observer-post-close.json")

        # Stage 1.1 — live named original-Herdr server and independent helper.
        session = pre.get("session_entry") or {}
        self.assertIs(session.get("running"), True)
        self.assertTrue(pre.get("socket_path"))
        self.assertTrue(pre.get("session_dir"))
        self.assertTrue(pre.get("state_root"))
        self.assertTrue(pre["snapshot"] and not pre["snapshot"].get("error_status"))
        helper = pre.get("helper") or {}
        self.assertIs(helper.get("live_non_zombie"), True)
        helper_identity = (helper.get("file") or {}).get("process")
        self.assertIsInstance(helper_identity, dict)
        self.assertTrue(_exact(helper.get("record"), helper_identity))

        # Real clean Neovim and embedded hp client establish the original A,
        # then real local quit leaves A/C busy while origin survives.
        self.assertTrue(established.get("settled"), established.get("cycle", {}).get("reasons"))
        est_checks = (established.get("cycle") or {}).get("checks") or {}
        self.assertTrue(est_checks and all(est_checks.values()), est_checks)
        self.assertTrue((established.get("cycle") or {}).get("nvim_candidates"))
        self.assertTrue((established.get("cycle") or {}).get("client_candidates"))
        self.assertTrue((established.get("cycle") or {}).get("transport_candidates"))
        self.assertTrue(after_quit.get("settled"), after_quit.get("after_quit", {}).get("reasons"))
        after_checks = (after_quit.get("after_quit") or {}).get("checks") or {}
        self.assertTrue(after_checks and all(after_checks.values()), after_checks)

        # Stage 1.2/1.3 — baseline identities, supporting single dedicated run.
        workspace = (pre.get("origin", {}).get("pane") or {}).get("workspace_id")
        origin_tab = pre.get("requested_origin_tab_id")
        origin_pane_id = pre.get("requested_origin_pane_id")
        origin_pane = (pre.get("origin") or {}).get("pane") or {}
        origin_terminal = origin_pane.get("terminal_id")
        self.assertTrue(workspace and origin_tab and origin_pane_id and origin_terminal)
        self.assertEqual(origin_pane.get("pane_id"), origin_pane_id)
        self.assertEqual(origin_pane.get("tab_id"), origin_tab)
        tabs_w = (pre.get("tabs_by_workspace") or {}).get(workspace)
        self.assertIsInstance(tabs_w, list)
        self.assertTrue(any(tab.get("tab_id") == origin_tab for tab in tabs_w))

        ordinary = pre.get("ordinary") or {}
        ordinary_tab = ordinary.get("tab") or {}
        ordinary_panes = ordinary.get("panes") or []
        self.assertTrue(ordinary_tab.get("tab_id"))
        self.assertEqual(ordinary_tab.get("workspace_id"), workspace)
        self.assertNotEqual(ordinary_tab.get("tab_id"), origin_tab)
        self.assertTrue(ordinary_panes)
        ordinary_pane_id = ordinary_panes[0].get("pane_id")
        ordinary_terminal_id = ordinary_panes[0].get("terminal_id")
        self.assertTrue(ordinary_pane_id and ordinary_terminal_id)

        run_dirs = pre.get("run_dirs") or []
        runs = pre.get("runs") or {}
        self.assertEqual(len(run_dirs), 1, "expected exactly one hp run")
        self.assertEqual(set(runs), set(run_dirs))
        run_id = run_dirs[0]
        run_entry = runs[run_id]
        run = run_entry.get("run") or {}
        self.assertEqual(run.get("id"), run_id)
        self.assertEqual(run.get("origin_tab_id"), origin_tab)
        self.assertEqual(run.get("workspace_id"), workspace)
        files = run_entry.get("files") or {}
        for absent in ("result.json", "failure.json", "withdrawn.json", "retirement.json",
                       "stop.json", "stop-result.json", "retirement-status.json"):
            self.assertNotIn(absent, files, f"unexpected pre-close {absent}")
        admission = files.get("admission.json") or {}
        ready = files.get("ready.json") or {}
        expected_child = ready.get("child")
        self.assertIsInstance(expected_child, dict)
        self.assertEqual(expected_child, admission.get("child"))
        supervisor_identity = ready.get("supervisor") or files.get("supervisor.json") or {}
        self.assertIsInstance(supervisor_identity, dict)
        self.assertIsNotNone(supervisor_identity.get("pid"))
        self.assertIsNotNone(supervisor_identity.get("start"))
        self.assertTrue(_live(run_entry.get("supervisor_record")))
        self.assertTrue(_exact(run_entry.get("supervisor_record"), supervisor_identity))
        self.assertTrue(_live(run_entry.get("child_record")))
        pane = run_entry.get("pane") or {}
        self.assertEqual(pane.get("pane_id"), run.get("pane_id"))
        self.assertEqual(pane.get("tab_id"), run.get("tab_id"))
        self.assertEqual(pane.get("workspace_id"), workspace)
        self.assertEqual(pane.get("terminal_id"), run.get("terminal_id"))
        process_info = run_entry.get("process_info") or {}
        self.assertEqual(process_info.get("shell_pid"), supervisor_identity.get("pid"))
        self.assertEqual(_leaf_command(run_entry.get("layout"), run.get("pane_id")), run.get("command"))
        backing_tab = run.get("tab_id")
        backing_pane = run.get("pane_id")
        backing_terminal = run.get("terminal_id")
        self.assertNotIn(backing_tab, {origin_tab, ordinary_tab.get("tab_id")})
        backing_panes = {p.get("pane_id") for p in (pre.get("panes_global") or [])
                         if p.get("tab_id") == backing_tab}
        self.assertEqual(backing_panes, {backing_pane})
        self.assertTrue(_ordinary_ok(pre, workspace, ordinary_tab["tab_id"],
                                     ordinary_pane_id, ordinary_terminal_id))

        # Stage 1.4 — real A and covered C, inherited original group/session,
        # busy TTY marker, no completion/signal before close.
        fixture_record = _load(capture / "fixture-child.json")
        child_record = _load(capture / "fixture-child-child.json")
        signals_a = _load(capture / "fixture-child-signals-a.json")
        signals_c = _load(capture / "fixture-child-signals-c.json")
        a_identity = {"pid": fixture_record.get("pid"), "start": fixture_record.get("start")}
        c_identity = {"pid": (fixture_record.get("child") or {}).get("pid"),
                      "start": (fixture_record.get("child") or {}).get("start")}
        self.assertTrue(a_identity["pid"] and a_identity["start"] is not None)
        self.assertTrue(c_identity["pid"] and c_identity["start"] is not None)
        self.assertEqual(a_identity, ready.get("child"))
        self.assertEqual(fixture_record.get("phase"), "busy")
        self.assertIs(fixture_record.get("child_ready"), True)
        self.assertEqual(fixture_record.get("group"), a_identity["pid"])
        self.assertEqual(fixture_record.get("session"), a_identity["pid"])
        self.assertEqual(child_record.get("pid"), c_identity["pid"])
        self.assertEqual(str(child_record.get("start")), str(c_identity["start"]))
        self.assertEqual(child_record.get("group"), a_identity["pid"])
        self.assertEqual(child_record.get("session"), a_identity["pid"])
        self.assertIs(child_record.get("ready"), True)
        self.assertEqual(child_record.get("phase"), "busy")
        self.assertIs(child_record.get("handlers_installed"), True)
        pre_fixture = pre.get("fixture") or {}
        pre_a = pre_fixture.get("process_a")
        pre_c = pre_fixture.get("process_c")
        self.assertTrue(_live(pre_a) and _exact(pre_a, a_identity))
        self.assertTrue(_live(pre_c) and _exact(pre_c, c_identity))
        self.assertEqual(pre_a.get("pgrp"), a_identity["pid"])
        self.assertEqual(pre_a.get("session"), a_identity["pid"])
        self.assertEqual(pre_c.get("pgrp"), a_identity["pid"])
        self.assertEqual(pre_c.get("session"), a_identity["pid"])
        self.assertIsNone((pre_fixture.get("signals_a") or {}).get("value"))
        self.assertIsNone((pre_fixture.get("signals_c") or {}).get("value"))
        marker = fixture_record.get("marker")
        self.assertTrue(marker)
        backing_read = pre.get("backing_read") or {}
        self.assertIn(f"{marker}_BUSY", backing_read.get("text") or "",
                      "public backing pane must show A's actual busy TTY marker")
        # Ensure C existed well before close so the supervisor's periodic
        # original-group observation had repeatedly observed the same C.
        self.assertGreaterEqual(pre.get("time_ns", 0) - fixture_record.get("time_ns", 0), 1_000_000_000)

        # Stage 2 — exactly one native destructive origin close, no relocation.
        close_status = (capture / "native-close.status").read_text(encoding="utf-8").strip()
        self.assertEqual(close_status, "0")
        close_stdout = (capture / "native-close.stdout").read_text(encoding="utf-8")
        self.assertTrue(close_stdout.strip())
        self.assertNotIn("error", close_stdout.lower())
        self.assertIn("ok", close_stdout.lower())
        self.assertTrue((capture / "native-close.stderr").exists())
        close_start_ns = int((capture / "native-close-start.ns").read_text(encoding="utf-8").strip())
        close_end_ns = int((capture / "native-close-end.ns").read_text(encoding="utf-8").strip())
        self.assertLessEqual(pre.get("time_ns", 0), close_start_ns)
        self.assertLessEqual(close_start_ns, close_end_ns)

        poll_paths = sorted(capture.glob("observer-post-close-[0-9][0-9][0-9].json"))
        self.assertTrue(poll_paths, "numbered post-close poll timeline must be retained")
        polls = [_load(path) for path in poll_paths]
        # The final observer output is the last observation, possibly the same
        # observation as the last numbered poll; include it for final checks.
        if not polls or polls[-1].get("time_ns") != final.get("time_ns"):
            polls.append(final)
        first = polls[0]
        for state in (first, final):
            panes = state.get("panes_global") or []
            self.assertFalse(any(p.get("terminal_id") == origin_terminal for p in panes),
                             "origin terminal must be absent, not relocated")
            self.assertFalse(any(p.get("pane_id") == origin_pane_id for p in panes))
            state_tabs = (state.get("tabs_by_workspace") or {}).get(workspace)
            self.assertIsInstance(state_tabs, list)
            self.assertFalse(any(t.get("tab_id") == origin_tab for t in state_tabs))
            self.assertTrue(_ordinary_ok(state, workspace, ordinary_tab["tab_id"],
                                         ordinary_pane_id, ordinary_terminal_id))

        term_time_by_role: dict[str, int] = {}
        for signal_record, identity, label in ((signals_a, a_identity, "A"), (signals_c, c_identity, "C")):
            events = signal_record.get("events") or []
            terms = [event for event in events
                     if isinstance(event, dict) and event.get("signal") == signal.SIGTERM]
            self.assertTrue(terms, f"{label} must record actual SIGTERM receipt")
            for event in events:
                self.assertTrue(_exact(event, identity), f"{label} fixture signal identity mismatch")
                self.assertEqual(event.get("group"), a_identity["pid"])
                self.assertEqual(event.get("session"), a_identity["pid"])
                self.assertIs(event.get("completion_emitted"), False)
                self.assertGreaterEqual(event.get("time_ns", 0), close_start_ns,
                                        f"{label} termination receipt must follow native close")
                self.assertLessEqual(event.get("time_ns", 0) - close_start_ns, 30_000_000_000,
                                     f"{label} termination request must be bounded")
            self.assertEqual(terms[0].get("busy_phase"), "busy")
            self.assertEqual(terms[0].get("phase"), "busy")
            term_time_by_role[label] = terms[0]["time_ns"]
        self.assertEqual(signals_a.get("busy_phase"), "busy")
        self.assertEqual(signals_c.get("phase"), "busy")

        # Stage 3/4/5 — inspect every poll for independent exact A/C/supervisor
        # state, premature completion/removal, signals and A-before-C witness.
        saw_a_absent_c_live_after_signals = False
        saw_c_live_after_signal = False
        saw_c_stopped = False
        for index, state in enumerate(polls, start=1):
            fx = state.get("fixture") or {}
            a_now = fx.get("process_a")
            c_now = fx.get("process_c")
            if a_now is not None:
                self.assertTrue(_exact(a_now, a_identity), f"poll {index}: A identity changed")
            if c_now is not None:
                self.assertTrue(_exact(c_now, c_identity), f"poll {index}: C identity changed")
                self.assertEqual(c_now.get("pgrp"), a_identity["pid"], f"poll {index}: C escaped original group")
                self.assertEqual(c_now.get("session"), a_identity["pid"], f"poll {index}: C escaped original session")
                if _live(c_now) and (fx.get("signals_c") or {}).get("value") is not None:
                    saw_c_live_after_signal = True
                    if c_now.get("state") in ("T", "t"):
                        saw_c_stopped = True
                if a_now is None and _live(c_now):
                    sig_a_now = (fx.get("signals_a") or {}).get("value")
                    sig_c_now = (fx.get("signals_c") or {}).get("value")
                    if sig_a_now is not None and sig_c_now is not None:
                        saw_a_absent_c_live_after_signals = True
            entry = (state.get("runs") or {}).get(run_id) or {}
            state_files = entry.get("files") or {}
            stop_claim = _stop_claim(state_files, run_id, expected_child)
            retire_claim = _retire_claim(state_files, run_id)
            a_present = a_now is not None
            c_present = c_now is not None
            self.assertFalse(stop_claim and (a_present or c_present),
                             f"poll {index}: complete/reaped stop claim while A/C present")
            self.assertFalse(retire_claim and (a_present or c_present or not stop_claim),
                             f"poll {index}: retirement complete while A/C present or stop evidence absent")
            panes = state.get("panes_global") or []
            states_tabs = (state.get("tabs_by_workspace") or {}).get(workspace)
            target_present = any(
                p.get("pane_id") == backing_pane or p.get("terminal_id") == backing_terminal
                or p.get("tab_id") == backing_tab for p in panes
            )
            target_tab_present = isinstance(states_tabs, list) and any(
                t.get("tab_id") == backing_tab for t in states_tabs)
            target_gone = not target_present and not target_tab_present
            if (target_gone or retire_claim) and (a_present or c_present or not stop_claim):
                self.fail(f"poll {index}: premature removal/complete while A/C present or stop absent")
            self.assertTrue(_ordinary_ok(state, workspace, ordinary_tab["tab_id"],
                                         ordinary_pane_id, ordinary_terminal_id),
                            f"poll {index}: ordinary sibling changed")
            self.assertEqual(state.get("counter"), pre.get("counter"), f"poll {index}: counter changed")
            self.assertEqual(set(state.get("run_dirs") or []), set(run_dirs), f"poll {index}: run set changed")

        self.assertTrue(saw_c_live_after_signal,
                        "C must be observed live after its SIGTERM receipt")
        self.assertTrue(saw_a_absent_c_live_after_signals,
                        "A-before-C continuation witness not observed: A exact absent while C live after both signal receipts")

        # Stage 4 — final exact identities absent including zombies, stop owner
        # evidence matches and has no premature claim; A/C settled within 30 s.
        final_fx = final.get("fixture") or {}
        self.assertIsNone(final_fx.get("process_a"), "A exact PID/start must be absent including zombie")
        self.assertIsNone(final_fx.get("process_c"), "C exact PID/start must be absent including zombie")
        final_entry = (final.get("runs") or {}).get(run_id) or {}
        final_files = final_entry.get("files") or {}
        final_mtimes = final_entry.get("file_mtimes_ns") or {}
        final_stop = final_files.get("stop-result.json")
        self.assertIsInstance(final_stop, dict)
        self.assertEqual(final_stop.get("run_id"), run_id)
        self.assertIs(final_stop.get("complete"), True)
        self.assertIs(final_stop.get("original_reaped"), True)
        self.assertEqual(final_stop.get("child"), expected_child)
        self.assertIsNone(final_entry.get("supervisor_record"),
                          "dedicated supervisor exact PID/start must be absent including zombie")
        self.assertNotIn("failure.json", final_files)
        self.assertNotIn("withdrawn.json", final_files)
        self.assertIsNotNone(final_mtimes.get("stop-result.json"))
        self.assertIsNotNone(final_mtimes.get("retirement-status.json"))
        self.assertLessEqual(final_mtimes["stop-result.json"] - close_start_ns, 30_000_000_000)
        self.assertLessEqual(final_mtimes["retirement-status.json"] - close_start_ns, 30_000_000_000)
        self.assertLessEqual(final.get("time_ns", 0) - close_start_ns, 31_000_000_000)

        # If result.json exists, its actual capture completion cannot precede
        # the termination signal receipt / busy phase completion.
        if "result.json" in final_files:
            self.assertIsNotNone(final_mtimes.get("result.json"))
            self.assertGreaterEqual(final_mtimes["result.json"], term_time_by_role["A"],
                                    "capture result must not predate termination receipt")

        # Stage 5 — final public cleanup/removal, ordinary preservation, no
        # replacement/new invocation, final pane.get PA not found.
        assessment = final.get("close_assessment") or {}
        self.assertTrue(final.get("settled"), final.get("observer_error") or assessment.get("reasons"))
        self.assertTrue(assessment.get("positive_complete"), assessment.get("reasons"))
        self.assertFalse(assessment.get("contradiction_observed"))
        self.assertFalse(assessment.get("premature_removal_observed"))
        self.assertFalse(assessment.get("premature_complete_observed"))
        final_panes = final.get("panes_global") or []
        final_tabs_w = (final.get("tabs_by_workspace") or {}).get(workspace)
        self.assertIsInstance(final_tabs_w, list)
        self.assertFalse(any(p.get("pane_id") in {origin_pane_id, backing_pane}
                             or p.get("terminal_id") in {origin_terminal, backing_terminal}
                             or p.get("tab_id") in {origin_tab, backing_tab}
                             for p in final_panes))
        self.assertFalse(any(t.get("tab_id") in {origin_tab, backing_tab} for t in final_tabs_w))
        self.assertTrue(_ordinary_ok(final, workspace, ordinary_tab["tab_id"],
                                     ordinary_pane_id, ordinary_terminal_id))
        baseline_pane_keys = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
                              for p in (pre.get("panes_global") or [])}
        final_pane_keys = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
                           for p in final_panes}
        self.assertFalse(final_pane_keys - baseline_pane_keys, "new pane/terminal identity present")
        baseline_tab_keys = set()
        for wid, tabs in (pre.get("tabs_by_workspace") or {}).items():
            for tab in tabs or []:
                baseline_tab_keys.add((tab.get("tab_id"), wid, tab.get("label")))
        final_tab_keys = set()
        for wid, tabs in (final.get("tabs_by_workspace") or {}).items():
            for tab in tabs or []:
                final_tab_keys.add((tab.get("tab_id"), wid, tab.get("label")))
        self.assertFalse(final_tab_keys - baseline_tab_keys, "new tab identity present")
        self.assertEqual(set(final.get("run_dirs") or []), set(run_dirs))
        self.assertEqual(final.get("counter"), pre.get("counter"))
        self.assertEqual(_retire_claim(final_files, run_id), True)
        self.assertEqual((final_files.get("retirement-status.json") or {}).get("run_id"), run_id)
        final_pa_path = capture / "final-pane-get-pa.status"
        final_pa_stderr = capture / "final-pane-get-pa.stderr"
        self.assertTrue(final_pa_path.exists())
        self.assertTrue(final_pa_stderr.exists())
        self.assertNotEqual(final_pa_path.read_text(encoding="utf-8").strip(), "0")
        self.assertIn("pane_not_found", final_pa_stderr.read_text(encoding="utf-8"))
        # Optional ordinary shell PID+start preservation if pre-close exposed it.
        pre_shell = (pre.get("ordinary") or {}).get("shell_record")
        if isinstance(pre_shell, dict) and pre_shell.get("pid") and pre_shell.get("start") is not None:
            final_shell = (final.get("ordinary") or {}).get("shell_record")
            self.assertIsInstance(final_shell, dict)
            self.assertTrue(_live(final_shell))
            self.assertTrue(_exact(final_shell, pre_shell))
        # C was force-terminated rather than cooperative: if a stopped state
        # was sampled it is corroborative; its absence follows TERM+live+kill.
        _ = saw_c_stopped


if __name__ == "__main__":
    unittest.main()
