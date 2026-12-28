"""ORIGIN-CLIENT-LOSS: local Neovim/client quit preserves origin, original and backing.

Captured-evidence validator for the original-Herdr/Neovim/offline-TTY procedure.
It requires no live server; it reads fresh public API, process, state and
helper-status evidence retained by the passive observer.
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


def _exact(record: Any, identity: Any) -> bool:
    return bool(isinstance(record, dict) and isinstance(identity, dict)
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


def _helper_identity(state: dict[str, Any]) -> Any:
    return ((state.get("helper") or {}).get("record") or {}).get("process")


def _process_ids(records: Any) -> set[tuple[Any, str]]:
    return {(record.get("pid"), str(record.get("start")))
            for record in (records or []) if isinstance(record, dict)}


class TestOriginClientLoss(unittest.TestCase):
    def test_origin_client_loss(self) -> None:
        capture_map = os.environ.get("HP_ORIGIN_LIFECYCLE_CAPTURE_MAP")
        selected = _load(Path(capture_map)).get("ORIGIN-CLIENT-LOSS") if capture_map else None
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

        established = _load(capture / "observer-cycle-established.json")
        preloss = _load(capture / "observer-pre-loss.json")
        after_quit = _load(capture / "observer-cycle-after-quit.json")
        post1 = _load(capture / "observer-post-loss-1.json")
        post2 = _load(capture / "observer-post-loss-2.json")

        # Stage 1 — owned named server and independent helper.
        session = preloss.get("session_entry") or {}
        self.assertIs(session.get("running"), True)
        self.assertTrue(preloss.get("socket_path"))
        self.assertTrue(preloss.get("session_dir"))
        self.assertTrue(preloss.get("state_root"))
        self.assertTrue(preloss.get("snapshot") and not preloss.get("snapshot", {}).get("error_status"))
        helper = preloss.get("helper") or {}
        helper_identity = _helper_identity(preloss)
        self.assertIsInstance(helper_identity, dict)
        self.assertIs(helper.get("live_non_zombie"), True)
        self.assertTrue(_exact(helper.get("process"), helper_identity))

        # Stage 2 — established dedicated original A and exact binding.
        workspace = (preloss.get("origin") or {}).get("pane", {}).get("workspace_id")
        origin_tab = preloss.get("requested_origin_tab_id")
        origin_pane = preloss.get("requested_origin_pane_id")
        origin_info = (preloss.get("origin") or {}).get("pane") or {}
        origin_terminal = origin_info.get("terminal_id")
        self.assertTrue(workspace and origin_tab and origin_pane and origin_terminal)
        self.assertEqual(origin_info.get("pane_id"), origin_pane)
        self.assertEqual(origin_info.get("tab_id"), origin_tab)
        tabs_w = (preloss.get("tabs_by_workspace") or {}).get(workspace)
        self.assertIsInstance(tabs_w, list)
        self.assertTrue(any(tab.get("tab_id") == origin_tab for tab in tabs_w))

        ordinary = preloss.get("ordinary") or {}
        ordinary_tab = ordinary.get("tab") or {}
        ordinary_panes = ordinary.get("panes") or []
        self.assertTrue(ordinary_tab.get("tab_id"))
        self.assertEqual(ordinary_tab.get("workspace_id"), workspace)
        self.assertTrue(ordinary_panes)
        ordinary_pane_id = ordinary_panes[0].get("pane_id")
        ordinary_terminal_id = ordinary_panes[0].get("terminal_id")
        self.assertTrue(ordinary_pane_id and ordinary_terminal_id)

        run_dirs = preloss.get("run_dirs") or []
        runs = preloss.get("runs") or {}
        self.assertEqual(len(run_dirs), 1, "exactly one retained hp run expected")
        self.assertEqual(set(runs), set(run_dirs))
        run_id = run_dirs[0]
        entry = runs[run_id]
        run = entry.get("run") or {}
        self.assertEqual(run.get("id"), run_id)
        self.assertEqual(run.get("origin_tab_id"), origin_tab)
        self.assertEqual(run.get("workspace_id"), workspace)
        backing_tab = run.get("tab_id")
        backing_pane = run.get("pane_id")
        backing_terminal = run.get("terminal_id")
        self.assertTrue(backing_tab and backing_pane and backing_terminal)
        self.assertNotEqual(backing_tab, origin_tab)
        self.assertNotEqual(backing_tab, ordinary_tab.get("tab_id"))
        files = entry.get("files") or {}
        for absent in ("stop.json", "stop-result.json", "retirement.json", "retirement-status.json",
                       "withdrawn.json", "failure.json", "result.json"):
            self.assertNotIn(absent, files, f"unexpected pre-loss {absent}")
        ready = files.get("ready.json") or {}
        admission = files.get("admission.json") or {}
        a_identity = ready.get("child")
        supervisor_identity = ready.get("supervisor") or files.get("supervisor.json")
        self.assertIsInstance(a_identity, dict)
        self.assertIsInstance(supervisor_identity, dict)
        self.assertEqual(a_identity, admission.get("child"))
        self.assertTrue(_live(entry.get("child_record")))
        self.assertTrue(_live(entry.get("supervisor_record")))
        self.assertTrue(_exact(entry.get("child_record"), a_identity))
        self.assertTrue(_exact(entry.get("supervisor_record"), supervisor_identity))
        pane_info = entry.get("pane") or {}
        self.assertEqual(pane_info.get("pane_id"), backing_pane)
        self.assertEqual(pane_info.get("tab_id"), backing_tab)
        self.assertEqual(pane_info.get("terminal_id"), backing_terminal)
        self.assertEqual(pane_info.get("workspace_id"), workspace)
        process_info = entry.get("process_info") or {}
        self.assertEqual(process_info.get("shell_pid"), supervisor_identity.get("pid"))
        self.assertEqual(_leaf_command(entry.get("layout"), backing_pane), run.get("command"))
        backing_panes = {p.get("pane_id") for p in (preloss.get("panes_global") or [])
                         if p.get("tab_id") == backing_tab}
        self.assertEqual(backing_panes, {backing_pane})
        self.assertTrue(any(p.get("pane_id") == ordinary_pane_id
                            and p.get("terminal_id") == ordinary_terminal_id
                            for p in ordinary_panes))

        fixture_record = ((preloss.get("fixture") or {}).get("record") or {})
        self.assertEqual(fixture_record.get("pid"), a_identity.get("pid"))
        self.assertEqual(str(fixture_record.get("start")), str(a_identity.get("start")))
        self.assertTrue(fixture_record.get("marker"))
        self.assertIs(fixture_record.get("stdin_isatty"), True)
        self.assertIs(fixture_record.get("stdout_isatty"), True)
        self.assertIs(fixture_record.get("stderr_isatty"), True)
        backing_read = (preloss.get("backing_read") or {}).get("text") or ""
        self.assertIn(f"{fixture_record['marker']}_READY", backing_read,
                      "real TTY fixture marker missing from backing render")

        # Stage 3 — real clean Neovim and established hp client/control link.
        self.assertTrue(established.get("settled"), established.get("cycle", {}).get("reasons"))
        cycle = established.get("cycle") or {}
        cycle_checks = cycle.get("checks") or {}
        self.assertTrue(cycle_checks and all(cycle_checks.values()), cycle_checks)
        for role in ("nvim_candidates", "client_candidates", "transport_candidates"):
            self.assertTrue(cycle.get(role), f"missing established {role}")
        self.assertEqual(cycle.get("origin_terminal_id"), origin_terminal)
        self.assertEqual(cycle.get("current_run_id"), run_id)
        self.assertTrue(_live(_helper_identity(preloss) and preloss.get("helper", {}).get("process")))
        controller_present = entry.get("controller_present")
        controller = files.get("controller.json") or {}
        controller_process = controller.get("process")
        self.assertIs(controller_present, True, "controller publication required for established attachment")
        self.assertIsInstance(controller_process, dict)
        self.assertTrue(_live(entry.get("controller_record")))
        self.assertTrue(_exact(entry.get("controller_record"), controller_process))
        self.assertEqual(controller.get("pane_id"), origin_pane)
        self.assertEqual(controller.get("terminal_id"), origin_terminal)
        client_candidates = cycle.get("client_candidates") or []
        self.assertTrue(any(_exact(rec, controller_process) for rec in client_candidates),
                        "controller process must be the live established hp client")
        transport_candidates = cycle.get("transport_candidates") or []
        self.assertTrue(any(_live(rec) for rec in transport_candidates))
        preloss_owned = preloss.get("owned_processes") or {}
        self.assertTrue(preloss_owned.get("client"), "pre-loss owned hp client missing")
        self.assertTrue(preloss_owned.get("control"), "pre-loss terminal control missing")
        origin_pre = preloss.get("origin") or {}
        self.assertTrue(origin_pre.get("nvim_candidates"))
        self.assertTrue(origin_pre.get("client_candidates"))
        self.assertTrue(origin_pre.get("control_candidates"))

        # Stage 4 — actual local editor/client/control loss, origin not closed.
        self.assertTrue(after_quit.get("settled"), after_quit.get("after_quit", {}).get("reasons"))
        after_checks = (after_quit.get("after_quit") or {}).get("checks") or {}
        self.assertTrue(after_checks and all(after_checks.values()), after_checks)
        watched = after_quit.get("watched_processes") or {}
        for role in ("nvim_candidates", "client_candidates", "transport_candidates"):
            for record in cycle.get(role) or []:
                key = f"{role}:{record.get('pid')}:{record.get('start')}"
                entry_w = watched.get(key)
                self.assertIsInstance(entry_w, dict, f"missing exact watched identity {key}")
                self.assertIs(entry_w.get("present"), False, f"{key} still present")
                self.assertIsNone(entry_w.get("current"))
        self.assertEqual((after_quit.get("origin") or {}).get("pane", {}).get("terminal_id"), origin_terminal)
        after_tabs_w = (after_quit.get("tabs_by_workspace") or {}).get(workspace)
        self.assertIsInstance(after_tabs_w, list)
        self.assertTrue(any(t.get("tab_id") == origin_tab for t in after_tabs_w))
        self.assertTrue(any(t.get("tab_id") == ordinary_tab.get("tab_id") for t in after_tabs_w))
        after_owned = after_quit.get("owned_processes") or {}
        self.assertFalse(after_owned.get("client"))
        self.assertFalse(after_owned.get("control"))
        self.assertIs(after_quit.get("helper", {}).get("live_non_zombie"), True)
        for absent in ("stop.json", "stop-result.json", "retirement.json", "withdrawn.json",
                       "failure.json", "result.json"):
            self.assertNotIn(absent, ((after_quit.get("runs") or {}).get(run_id) or {}).get("files") or {})
        self.assertTrue((capture / "origin-after-quit.txt").exists())
        self.assertTrue((capture / "outer-after-quit.txt").exists())
        self.assertTrue((capture / "procedure.log").exists())
        boundary_path = capture / "post-loss-boundary.ns"
        self.assertTrue(boundary_path.exists())
        boundary_ns = int(boundary_path.read_text(encoding="utf-8").strip())
        self.assertGreater(boundary_ns, 0)
        self.assertGreaterEqual(boundary_ns, after_quit.get("time_ns", 0))

        # Stage 5 — first post-loss observation preserves exact live identities.
        self.assertTrue(post1.get("settled"), post1.get("observer_error") or post1.get("post_loss", {}).get("reasons"))
        assessment1 = post1.get("post_loss") or {}
        self.assertTrue(assessment1.get("positive_complete"), assessment1.get("reasons"))
        self.assertFalse(assessment1.get("contradiction_observed"))
        checks1 = assessment1.get("checks") or {}
        self.assertTrue(checks1 and all(checks1.values()), checks1)
        self.assertEqual(_helper_identity(post1), helper_identity)
        self.assertTrue(_live((post1.get("helper") or {}).get("process")))
        self.assertEqual(post1.get("post_loss", {}).get("reconcile_status_value", {}).get("ok"), True)
        self.assertGreater(post1.get("post_loss", {}).get("reconcile_status_mtime_ns", 0), boundary_ns)
        self.assertGreater(post1.get("time_ns", 0), boundary_ns)
        self.assertTrue(_live(assessment1.get("original_a")))
        self.assertTrue(_live(assessment1.get("supervisor_s")))
        self.assertTrue(_exact(assessment1.get("original_a"), a_identity))
        self.assertTrue(_exact(assessment1.get("supervisor_s"), supervisor_identity))
        for absent in ("stop.json", "stop-result.json", "retirement.json", "withdrawn.json",
                       "failure.json", "result.json"):
            self.assertNotIn(absent, ((post1.get("runs") or {}).get(run_id) or {}).get("files") or {})

        # Stage 6 — a completed second fresh helper window remains nondestructive.
        self.assertTrue(post2.get("settled"), post2.get("observer_error") or post2.get("post_loss", {}).get("reasons"))
        assessment2 = post2.get("post_loss") or {}
        self.assertTrue(assessment2.get("positive_complete"), assessment2.get("reasons"))
        self.assertFalse(assessment2.get("contradiction_observed"))
        checks2 = assessment2.get("checks") or {}
        self.assertTrue(checks2 and all(checks2.values()), checks2)
        self.assertEqual(_helper_identity(post2), helper_identity)
        self.assertTrue(_live((post2.get("helper") or {}).get("process")))
        self.assertGreaterEqual(post2.get("time_ns", 0), post1.get("time_ns", 0) + 1_000_000_000)
        self.assertGreater(post2.get("post_loss", {}).get("reconcile_status_mtime_ns", 0), post1.get("time_ns", 0))
        self.assertEqual(post2.get("post_loss", {}).get("reconcile_status_value", {}).get("ok"), True)
        self.assertEqual(set(post2.get("run_dirs") or []), set(run_dirs))
        self.assertEqual(post2.get("counter"), preloss.get("counter"))
        self.assertEqual((post2.get("owned_processes") or {}).get("client"), [])
        self.assertEqual((post2.get("owned_processes") or {}).get("control"), [])
        self.assertEqual(_process_ids((post2.get("owned_processes") or {}).get("supervisor")),
                         _process_ids((preloss.get("owned_processes") or {}).get("supervisor")))
        self.assertEqual(_process_ids((post2.get("owned_processes") or {}).get("helper")),
                         _process_ids((preloss.get("owned_processes") or {}).get("helper")))
        self.assertEqual(_process_ids((post2.get("owned_processes") or {}).get("helper")),
                         {(helper_identity.get("pid"), str(helper_identity.get("start")))})
        for absent in ("stop.json", "stop-result.json", "retirement.json", "withdrawn.json",
                       "failure.json", "result.json"):
            self.assertNotIn(absent, ((post2.get("runs") or {}).get(run_id) or {}).get("files") or {})


if __name__ == "__main__":
    unittest.main()
