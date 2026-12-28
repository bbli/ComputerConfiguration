"""ORIGIN-CLOSE-ALL: native origin close retires two established hp originals.

This is a captured-evidence validator for the original-Herdr/Neovim procedure.
It requires no live Herdr access; the prepared passive observer records public
API, owned hp state, process witnesses and bounded post-close polls in the
attempt capture directory.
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
        raise AssertionError(f"observer artifact is not an object: {path}")
    return value


def _exact_absent(entry: dict[str, Any] | None, pid: Any, start: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    current = entry.get("current")
    return current is None and entry.get("present") is False


class TestOriginCloseAll(unittest.TestCase):
    def test_origin_close_all(self) -> None:
        capture_map = os.environ.get("HP_ORIGIN_LIFECYCLE_CAPTURE_MAP")
        selected = _load(Path(capture_map)).get("ORIGIN-CLOSE-ALL") if capture_map else None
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

        established_a = _load(capture / "observer-cycle-a-established.json")
        after_quit_a = _load(capture / "observer-cycle-a-after-quit.json")
        established_b = _load(capture / "observer-cycle-b-established.json")
        after_quit_b = _load(capture / "observer-cycle-b-after-quit.json")
        preclose = _load(capture / "observer-pre-close.json")
        postclose = _load(capture / "observer-post-close.json")

        # Stage 1.1 — same live server and independently live helper.
        session = preclose.get("session_entry") or {}
        self.assertIs(session.get("running"), True)
        self.assertTrue(preclose.get("socket_path"))
        self.assertTrue(preclose.get("session_dir"))
        self.assertTrue(preclose.get("state_root"))
        self.assertTrue(preclose["snapshot"] and not preclose["snapshot"].get("error_status"))
        helper = preclose.get("helper") or {}
        self.assertIs(helper.get("live_non_zombie"), True, "helper exact process must be live")
        helper_identity = (helper.get("record") or {}).get("process")
        self.assertIsInstance(helper_identity, dict)
        self.assertEqual((helper.get("process") or {}).get("pid"), helper_identity.get("pid"))

        # Stage 1.2/1.4 — exactly A/B established, dedicated backing only,
        # unrelated ordinary sibling exists, and both were never clientless in
        # a torn origin (origin identity is stable across both cycles).
        self.assertTrue(established_a.get("settled"), established_a.get("cycle", {}).get("reasons"))
        self.assertTrue(established_b.get("settled"), established_b.get("cycle", {}).get("reasons"))
        cycle_a = established_a.get("cycle") or {}
        cycle_b = established_b.get("cycle") or {}
        self.assertNotEqual(cycle_a.get("current_run_id"), cycle_b.get("current_run_id"))
        self.assertIsNotNone(cycle_a.get("current_run_id"))
        self.assertIsNotNone(cycle_b.get("current_run_id"))
        for cycle in (cycle_a, cycle_b):
            self.assertTrue(cycle.get("nvim_candidates"), "live Neovim process witness missing")
            self.assertTrue(cycle.get("client_candidates"), "live hp client process witness missing")
            self.assertTrue(cycle.get("transport_candidates"), "live terminal-control transport witness missing")
            fixture = cycle.get("fixture_record") or {}
            self.assertTrue(fixture.get("pid"))
            self.assertIsNotNone(fixture.get("start"))

        runs = preclose.get("runs") or {}
        self.assertEqual(len(preclose.get("run_dirs") or []), 2)
        self.assertEqual(len(runs), 2, "pre-close state must contain exactly two run directories")
        origin_tab = preclose.get("requested_origin_tab_id")
        workspace = (preclose.get("origin", {}).get("pane") or {}).get("workspace_id")
        origin_pane_id = preclose.get("requested_origin_pane_id")
        origin_pane = (preclose.get("origin") or {}).get("pane") or {}
        origin_terminal = origin_pane.get("terminal_id")
        self.assertTrue(origin_tab and origin_pane_id and origin_terminal and workspace)
        self.assertEqual(origin_pane.get("pane_id"), origin_pane_id)
        self.assertEqual(origin_pane.get("tab_id"), origin_tab)
        self.assertEqual(origin_pane.get("terminal_id"), cycle_a.get("origin_terminal_id"))
        self.assertEqual(origin_pane.get("terminal_id"), cycle_b.get("origin_terminal_id"))
        tabs_w = (preclose.get("tabs_by_workspace") or {}).get(workspace)
        self.assertIsInstance(tabs_w, list)
        self.assertTrue(any(tab.get("tab_id") == origin_tab for tab in tabs_w))
        ordinary_tab = preclose.get("ordinary", {}).get("tab") or {}
        ordinary_panes = preclose.get("ordinary", {}).get("panes") or []
        self.assertTrue(ordinary_tab.get("tab_id"))
        self.assertEqual(ordinary_tab.get("workspace_id"), workspace)
        self.assertNotEqual(ordinary_tab.get("tab_id"), origin_tab)
        self.assertGreaterEqual(len(ordinary_panes), 1)
        ordinary_pane_id = ordinary_panes[0].get("pane_id")
        ordinary_terminal_id = ordinary_panes[0].get("terminal_id")
        self.assertTrue(ordinary_pane_id and ordinary_terminal_id)

        associated = []
        backing_tabs = set()
        run_panes = set()
        for run_id, entry in runs.items():
            run = entry.get("run") or {}
            if run.get("origin_tab_id") != origin_tab:
                continue
            associated.append(run_id)
            self.assertEqual(run.get("workspace_id"), workspace)
            self.assertTrue(entry.get("dedicated_ok"), entry.get("dedicated_checks"))
            files = entry.get("files") or {}
            for absent in ("result.json", "failure.json", "withdrawn.json", "retirement.json", "stop-result.json"):
                self.assertNotIn(absent, files, f"{run_id}: unexpected pre-close {absent}")
            ready = files.get("ready.json") or {}
            admission = files.get("admission.json") or {}
            self.assertEqual(ready.get("child"), admission.get("child"))
            self.assertIsInstance(ready.get("child"), dict)
            self.assertIsInstance(ready.get("supervisor"), dict)
            self.assertTrue((entry.get("child_record") or {}).get("state") not in (None, "Z"))
            self.assertTrue((entry.get("supervisor_record") or {}).get("state") not in (None, "Z"))
            backing_tabs.add(run.get("tab_id"))
            run_panes.add(run.get("pane_id"))
        self.assertEqual(len(associated), 2)
        self.assertEqual(set(associated), {cycle_a.get("current_run_id"), cycle_b.get("current_run_id")})
        self.assertEqual(len(backing_tabs), 1)
        backing_tab = next(iter(backing_tabs))
        self.assertNotIn(backing_tab, {origin_tab, ordinary_tab.get("tab_id")})
        backing_pane_ids = {
            pane.get("pane_id") for pane in (preclose.get("panes_global") or [])
            if pane.get("tab_id") == backing_tab
        }
        self.assertEqual(backing_pane_ids, run_panes)

        # Stage 1.3 — both clients ended through clean Neovim teardown while
        # origin and originals remained live.
        for label, after, established in (
            ("A", after_quit_a, established_a),
            ("B", after_quit_b, established_b),
        ):
            self.assertTrue(after.get("settled"), f"cycle {label} post-quit checks: {after.get('after_quit', {}).get('reasons')}")
            after_checks = after.get("after_quit", {}).get("checks") or {}
            self.assertTrue(after_checks and all(after_checks.values()))
            watched = after.get("watched_processes") or {}
            for role in ("nvim_candidates", "client_candidates", "transport_candidates"):
                self.assertTrue((established.get("cycle") or {}).get(role), f"{label} missing {role} witness")
                for record in (established.get("cycle") or {}).get(role) or []:
                    key = f"{role}:{record.get('pid')}:{record.get('start')}"
                    self.assertTrue(_exact_absent(watched.get(key), record.get("pid"), record.get("start")),
                                    f"cycle {label}: exact prior {role} identity still present/zombie")
            self.assertEqual((after.get("origin", {}).get("pane") or {}).get("terminal_id"), origin_terminal)
        self.assertFalse(preclose.get("owned_processes", {}).get("client"))
        self.assertFalse(preclose.get("owned_processes", {}).get("control"))
        origin_tree = (preclose.get("origin") or {}).get("process_tree") or []
        self.assertFalse(any("nvim" in str(row.get("comm", "")).lower() for row in origin_tree))

        # Stage 2 — explicit native close was applied, with no relocation of
        # the origin pane/terminal and no unrelated mutation required.
        close_status_text = (capture / "native-close.status").read_text(encoding="utf-8").strip()
        self.assertEqual(close_status_text, "0", "native origin close did not return success")
        self.assertTrue((capture / "native-close.stdout").exists())
        self.assertTrue((capture / "native-close.stderr").exists())
        post_panes = postclose.get("panes_global") or []
        self.assertFalse(any(p.get("terminal_id") == origin_terminal for p in post_panes),
                         "origin terminal HO still exists/relocated after native close")
        self.assertFalse(any(p.get("pane_id") == origin_pane_id for p in post_panes))
        post_tabs_w = (postclose.get("tabs_by_workspace") or {}).get(workspace)
        self.assertIsInstance(post_tabs_w, list)
        self.assertFalse(any(tab.get("tab_id") == origin_tab for tab in post_tabs_w))
        self.assertTrue(any(tab.get("tab_id") == ordinary_tab.get("tab_id") for tab in post_tabs_w))
        for suffix in ("pa", "pb"):
            status_path = capture / f"final-pane-get-{suffix}.status"
            stderr_path = capture / f"final-pane-get-{suffix}.stderr"
            self.assertTrue(status_path.exists(), f"post-close pane.get {suffix} status missing")
            self.assertTrue(stderr_path.exists(), f"post-close pane.get {suffix} stderr missing")
            self.assertNotEqual(status_path.read_text(encoding="utf-8").strip(), "0")
            self.assertIn("pane_not_found", stderr_path.read_text(encoding="utf-8"))

        # Stage 3 — direct reaping/removal, completion gating, no replacement,
        # and unrelated preservation, judged from owner files + /proc witnesses
        # + fresh public topology rather than status fields alone.
        assessment = postclose.get("close_assessment") or {}
        self.assertTrue(assessment.get("settled"), assessment.get("reasons"))
        self.assertTrue(assessment.get("positive_complete"), assessment.get("reasons"))
        self.assertFalse(assessment.get("contradiction_observed"))
        self.assertFalse(assessment.get("premature_removal_observed"))
        checks = assessment.get("checks") or {}
        self.assertTrue(checks and all(checks.values()), checks)
        watched = postclose.get("watched_processes") or {}
        for run_id, entry in runs.items():
            run = entry.get("run") or {}
            if run.get("origin_tab_id") != origin_tab:
                continue
            files = entry.get("files") or {}
            child = (files.get("ready.json") or {}).get("child")
            supervisor = (files.get("ready.json") or {}).get("supervisor") or files.get("supervisor.json")
            post_entry = (postclose.get("runs") or {}).get(run_id) or {}
            post_files = post_entry.get("files") or {}
            stop = post_files.get("stop-result.json")
            self.assertIsInstance(stop, dict, f"{run_id}: stop-result missing")
            self.assertEqual(stop.get("run_id"), run_id)
            self.assertIs(stop.get("complete"), True)
            self.assertIs(stop.get("original_reaped"), True)
            self.assertEqual(stop.get("child"), child)
            self.assertTrue(_exact_absent(watched.get(f"child:{run_id}"), child.get("pid"), child.get("start")),
                            f"{run_id}: exact original pid/start still present, including zombie")
            self.assertTrue(_exact_absent(watched.get(f"supervisor:{run_id}"), supervisor.get("pid"), supervisor.get("start")),
                            f"{run_id}: exact supervisor pid/start still present, including zombie")
            self.assertFalse(any(p.get("terminal_id") == run.get("terminal_id") for p in post_panes))
            self.assertFalse(any(p.get("pane_id") == run.get("pane_id") for p in post_panes))
            self.assertFalse(any(p.get("tab_id") == run.get("tab_id") for p in post_panes))
            self.assertFalse(any(tab.get("tab_id") == run.get("tab_id") for tab in post_tabs_w))
        self.assertEqual(set(postclose.get("run_dirs") or []), set(preclose.get("run_dirs") or []))
        self.assertEqual(postclose.get("counter"), preclose.get("counter"))
        self.assertFalse(postclose.get("owned_processes", {}).get("client"))
        self.assertFalse(postclose.get("owned_processes", {}).get("control"))
        self.assertTrue(any(p.get("pane_id") == ordinary_pane_id and p.get("terminal_id") == ordinary_terminal_id
                            for p in post_panes))
        self.assertTrue(any(tab.get("tab_id") == ordinary_tab.get("tab_id") for tab in post_tabs_w))
        # Completion ordering across every captured post-close poll.
        for path in sorted(capture.glob("observer-post-close-[0-9][0-9][0-9].json")):
            poll = _load(path)
            poll_assessment = poll.get("close_assessment") or {}
            self.assertFalse(poll_assessment.get("premature_removal_observed"),
                             f"premature backing/terminal removal observed in {path.name}")
            self.assertTrue((poll_assessment.get("checks") or {}).get(
                "no_premature_removal_before_original_stop", True), path.name)


if __name__ == "__main__":
    unittest.main()
