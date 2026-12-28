"""CLOSE-REPLY-APPLIED captured-evidence validator.

Consumes fresh public-API, process, owner-state, proxy, fixture and driver
artifacts from the real original-Herdr/private-tmux/clean-Neovim procedure.
It requires no live Herdr access and does not modify product behavior.
"""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from typing import Any

ORDINARY_TAB_LABEL = "[EditorCloseReply]"
FORBIDDEN_MUTATIONS = {
    "pane.close", "pane.release_agent", "pane.focus", "pane.move",
    "pane.split", "pane.send_text", "pane.send_keys", "pane.run", "pane.resize",
    "pane.rename", "tab.create", "tab.close", "tab.rename", "layout.apply",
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


def _tabs(state: dict[str, Any], workspace: str) -> list[dict[str, Any]]:
    return list((state.get("tabs_by_workspace") or {}).get(workspace) or [])


def _response_json(entry: dict[str, Any]) -> dict[str, Any] | None:
    response = entry.get("response") or {}
    payload = response.get("json")
    if not isinstance(payload, dict) and isinstance(response.get("raw"), str):
        try:
            payload = json.loads(response["raw"])
        except ValueError:
            payload = None
    return payload if isinstance(payload, dict) else None


def _unexpected_helper_mutations(requests: list[dict[str, Any]], helper_identity: dict[str, Any],
                                 pane_a: Any, backing_tab: Any,
                                 allowed_close: dict[str, Any] | None) -> list[dict[str, Any]]:
    unexpected: list[dict[str, Any]] = []
    for entry in requests:
        if not isinstance(entry, dict):
            continue
        if not _exact((entry.get("peer") or {}).get("identity"), helper_identity):
            continue
        method = entry.get("method")
        params = entry.get("params") or {}
        if method == "pane.close":
            if allowed_close is not None and entry is allowed_close:
                continue
            unexpected.append(entry)
        elif method == "pane.release_agent":
            if params.get("pane_id") != pane_a:
                unexpected.append(entry)
        elif method == "tab.move":
            if params.get("tab_id") != backing_tab:
                unexpected.append(entry)
        elif method in FORBIDDEN_MUTATIONS:
            unexpected.append(entry)
    return unexpected


class TestOriginCloseReplyApplied(unittest.TestCase):
    def test_origin_close_reply_applied(self) -> None:
        capture_map = os.environ.get("HP_ORIGIN_LIFECYCLE_CAPTURE_MAP")
        selected = _load(Path(capture_map)).get("CLOSE-REPLY-APPLIED") if capture_map else None
        capture_value = (
            selected or os.environ.get("VERIFICATION_CAPTURE_DIR")
            or os.environ.get("CAPTURE_DIR")
        )
        if not capture_value:
            raise RuntimeError("capture directory environment binding is required")
        capture = Path(capture_value)
        self.assertTrue(capture.is_absolute(), "capture directory must be absolute")
        self.assertTrue(capture.is_dir(), "capture directory must exist")

        driver = _load(capture / "driver-status.json")
        self.assertIs(driver.get("ok"), True, driver.get("error"))

        baseline = _load(capture / "observer-baseline.json")
        held = _load(capture / "observer-held.json")
        post_drop = _load(capture / "observer-post-drop.json")
        final = _load(capture / "observer-final.json")
        fixture = _load(capture / "fixture.json")
        proxy_baseline = _load(capture / "proxy-state-baseline.json")
        proxy_held = _load(capture / "proxy-state-held.json")
        proxy_drop = _load(capture / "proxy-state-drop.json")
        proxy_final = _load(capture / "proxy-state-final.json")
        proxy_release = _load(capture / "proxy-release.json")

        # ---------------- Stage 1: same instance / retirement established ----
        run_id = driver.get("run_id")
        self.assertIsInstance(run_id, str)
        self.assertIn(run_id, baseline.get("runs") or {})
        run_entry_baseline = baseline["runs"][run_id]
        run = run_entry_baseline.get("run") or {}
        self.assertEqual(run.get("id"), run_id)
        workspace = baseline.get("requested_workspace_id")
        origin_tab = baseline.get("requested_origin_tab_id")
        origin_pane = baseline.get("requested_origin_pane_id")
        origin_terminal = (baseline.get("origin") or {}).get("pane", {}).get("terminal_id")
        self.assertTrue(workspace and origin_tab and origin_pane and origin_terminal)
        self.assertEqual(run.get("origin_tab_id"), origin_tab)
        self.assertEqual(run.get("workspace_id"), workspace)
        backing_tab = run.get("tab_id")
        pane_a = run.get("pane_id")
        terminal_a = run.get("terminal_id")
        self.assertTrue(backing_tab and pane_a and terminal_a)
        self.assertNotIn(backing_tab, {origin_tab, None})
        self.assertIn(origin_terminal, run.get("origin_hosts") or [])

        ordinary_tab = baseline.get("requested_ordinary_tab_id")
        ordinary_pane = baseline.get("requested_ordinary_pane_id")
        ordinary_terminal = baseline.get("requested_ordinary_terminal_id")
        self.assertTrue(ordinary_tab and ordinary_pane and ordinary_terminal)
        self.assertNotIn(ordinary_tab, {origin_tab, backing_tab})

        ready = (run_entry_baseline.get("files") or {}).get("ready.json") or {}
        admission = (run_entry_baseline.get("files") or {}).get("admission.json") or {}
        a_identity = run_entry_baseline.get("child_identity") or ready.get("child") or admission.get("child")
        s_identity = run_entry_baseline.get("supervisor_identity") or ready.get("supervisor") or admission.get("supervisor")
        self.assertTrue(_exact(a_identity, ready.get("child")) and _exact(a_identity, admission.get("child")))
        self.assertTrue(_exact(s_identity, ready.get("supervisor")) and _exact(s_identity, admission.get("supervisor")))
        c_fields = fixture.get("child") or {}
        self.assertIs(fixture.get("child_ready"), True)
        self.assertTrue(c_fields.get("pid") and c_fields.get("start") is not None)
        self.assertEqual(c_fields.get("group"), a_identity.get("pid"))
        self.assertEqual(c_fields.get("session"), a_identity.get("pid"))
        c_identity = {"pid": c_fields.get("pid"), "start": c_fields.get("start")}

        baseline_session = baseline.get("session_entry") or {}
        for state in (baseline, held, post_drop, final):
            entry = state.get("session_entry") or {}
            self.assertIs(entry.get("running"), True)
            self.assertEqual(entry.get("name"), baseline_session.get("name"))
            self.assertEqual(entry.get("session_dir"), baseline_session.get("session_dir"))
            self.assertEqual(entry.get("socket_path"), baseline_session.get("socket_path"))
            self.assertEqual(state.get("real_socket"), baseline.get("real_socket"))
            self.assertEqual(state.get("real_socket_identity"), baseline.get("real_socket_identity"))
            self.assertEqual(state.get("proxy_socket_identity"), baseline.get("proxy_socket_identity"))
            self.assertEqual(state.get("state_root"), baseline.get("state_root"))
            self.assertTrue(state.get("state_root"))
            self.assertEqual(Path(state.get("proxy_socket") or "").name, "herdr.sock")
            self.assertIsNotNone(state.get("real_socket_identity"))
            self.assertIsNotNone(state.get("proxy_socket_identity"))

        helper_identity = (baseline.get("helper") or {}).get("identity")
        self.assertIsInstance(helper_identity, dict)
        for state in (baseline, held, post_drop, final):
            self.assertEqual((state.get("helper") or {}).get("identity"), helper_identity)
            self.assertTrue(_live((state.get("helper") or {}).get("record")))
            self.assertTrue(_exact((state.get("helper") or {}).get("record"), helper_identity))
        self.assertIsNone((baseline.get("snapshot") or {}).get("error_status"))
        self.assertTrue(baseline.get("snapshot_state"))

        baseline_tabs_w = _tabs(baseline, workspace)
        self.assertEqual({t.get("tab_id") for t in baseline_tabs_w}, {origin_tab, backing_tab, ordinary_tab})
        held_tabs_w = _tabs(held, workspace)
        self.assertEqual({t.get("tab_id") for t in held_tabs_w}, {backing_tab, ordinary_tab})
        self.assertNotIn(origin_tab, {t.get("tab_id") for t in held_tabs_w})
        self.assertTrue(any(p.get("pane_id") == pane_a and p.get("terminal_id") == terminal_a
                            and p.get("tab_id") == backing_tab for p in held.get("panes_global") or []))
        self.assertTrue(any(p.get("pane_id") == ordinary_pane and p.get("terminal_id") == ordinary_terminal
                            and p.get("tab_id") == ordinary_tab for p in held.get("panes_global") or []))

        held_entry = (held.get("runs") or {}).get(run_id) or {}
        held_run = held_entry.get("run") or {}
        self.assertEqual(held_run.get("origin_tab_id"), origin_tab)
        self.assertEqual(held_run.get("workspace_id"), workspace)
        self.assertEqual(held_run.get("tab_id"), backing_tab)
        self.assertEqual(held_run.get("pane_id"), pane_a)
        self.assertEqual(held_run.get("terminal_id"), terminal_a)
        held_files = held_entry.get("files") or {}
        retirement_held = held_files.get("retirement.json") or {}
        self.assertEqual(retirement_held.get("run_id"), run_id)
        retirement_evidence_held = retirement_held.get("evidence") or {}
        self.assertEqual(retirement_evidence_held.get("classification"), "closed")
        self.assertEqual(retirement_evidence_held.get("origin_tab_id"), origin_tab)
        self.assertIn(origin_terminal, retirement_evidence_held.get("host_terminals") or [])
        observed_ids_held = set(retirement_evidence_held.get("observed_tab_ids") or [])
        self.assertIn(backing_tab, observed_ids_held)
        self.assertIn(ordinary_tab, observed_ids_held)
        self.assertNotIn(origin_tab, observed_ids_held)

        status_held = held_files.get("retirement-status.json") or {}
        self.assertEqual(status_held.get("run_id"), run_id)
        self.assertEqual(status_held.get("origin_tab_id"), origin_tab)
        self.assertEqual(status_held.get("stage"), "remove")
        self.assertIsNot(status_held.get("complete"), True)
        expected_resources = {
            "workspace_id": workspace, "tab_id": backing_tab,
            "pane_id": pane_a, "terminal_id": terminal_a,
        }
        self.assertEqual(status_held.get("resources"), expected_resources)

        stop_result_held = held_files.get("stop-result.json") or {}
        self.assertEqual(stop_result_held.get("run_id"), run_id)
        self.assertTrue(_exact(stop_result_held.get("child"), a_identity))
        self.assertIs(stop_result_held.get("complete"), True)
        self.assertIs(stop_result_held.get("original_reaped"), True)
        members_held = stop_result_held.get("members") or []
        c_member_held = next((m for m in members_held
                              if isinstance(m, dict) and _exact(m, c_identity)), None)
        self.assertIsNotNone(c_member_held, "covered child C missing from stop-result members")
        self.assertEqual(c_member_held.get("group"), a_identity.get("pid"))
        self.assertEqual(c_member_held.get("session"), a_identity.get("pid"))

        for name in ("child_a", "child_c"):
            watcher = (held.get("watchers") or {}).get(name) or {}
            self.assertIs(watcher.get("present_exact"), False, f"{name} still present/zombie before close")
            self.assertIs(watcher.get("live"), False, f"{name} still live before close")
        self.assertIs((held.get("watchers") or {}).get("supervisor_s", {}).get("present_exact"), True)
        self.assertIs((held.get("watchers") or {}).get("supervisor_s", {}).get("live"), True)
        held_checks = held_entry.get("dedicated_checks") or {}
        for check_name in ("pane_present", "pane_terminal_matches", "pane_tab_matches",
                           "pane_workspace_matches", "supervisor_identity_present",
                           "supervisor_live_non_zombie", "shell_pid_matches_supervisor",
                           "command_matches"):
            self.assertIs(held_checks.get(check_name), True,
                          f"{check_name} failed in held dedicated checks: {held_checks}")
        self.assertEqual((held_entry.get("process_info") or {}).get("shell_pid"), s_identity.get("pid"))
        self.assertEqual(held_entry.get("leaf_command"), held_run.get("command"))

        signals_a = _load(capture / "fixture-signals-a.json")
        signals_c = _load(capture / "fixture-signals-c.json")
        events_a = signals_a.get("events") or []
        events_c = signals_c.get("events") or []
        self.assertTrue(any(e.get("pid") == a_identity.get("pid")
                            and str(e.get("start")) == str(a_identity.get("start"))
                            and e.get("signal") == 15 for e in events_a),
                        "original A did not record actual SIGTERM")
        self.assertTrue(any(e.get("pid") == c_identity.get("pid")
                            and str(e.get("start")) == str(c_identity.get("start"))
                            and e.get("signal") == 15 for e in events_c),
                        "covered child C did not record actual SIGTERM")

        # Held request, clientless ordering and no unrelated pre-release mutation.
        held_requests = [e for e in (proxy_held.get("requests") or []) if isinstance(e, dict)]
        self.assertFalse(proxy_held.get("errors"))
        held_closes = [e for e in held_requests
                       if e.get("method") == "pane.close"
                       and (e.get("params") or {}).get("pane_id") == pane_a
                       and e.get("hold_state") == "holding"
                       and e.get("forwarded_to_real_server") is False
                       and not e.get("response")]
        self.assertEqual(len(held_closes), 1)
        held_close = held_closes[0]
        self.assertEqual(held_close.get("action"), "intercept-hold")
        self.assertTrue(_exact((held_close.get("peer") or {}).get("identity"), helper_identity))
        intercept = held_close.get("intercept") or {}
        self.assertEqual(intercept.get("run_id"), run_id)
        self.assertEqual(intercept.get("pane_id"), pane_a)
        self.assertEqual(intercept.get("terminal_id"), terminal_a)
        self.assertEqual(intercept.get("tab_id"), backing_tab)
        self.assertEqual(intercept.get("workspace_id"), workspace)
        self.assertTrue(_exact(intercept.get("helper"), helper_identity))
        hold_start_ns = held_close.get("hold_start_ns")
        connection_accepted_ns = held_close.get("connection_accepted_ns")
        self.assertIsInstance(hold_start_ns, int)
        self.assertIsInstance(connection_accepted_ns, int)
        self.assertLessEqual(connection_accepted_ns, hold_start_ns)
        self.assertLessEqual(hold_start_ns, held.get("time_ns", 0))
        self.assertLessEqual(held.get("time_ns", 0), proxy_release.get("time_ns", 0))
        self.assertLessEqual(driver.get("release_written_ns", 0), driver.get("drop_time_ns", 0))
        self.assertEqual(driver.get("hold_start_ns"), hold_start_ns)
        self.assertEqual(_unexpected_helper_mutations(held_requests, helper_identity, pane_a, backing_tab,
                                                      allowed_close=held_close), [])

        self.assertIsNone((held.get("origin") or {}).get("pane"))
        for state in (held, final):
            groups = state.get("owned_processes") or {}
            self.assertTrue(all(not _live(r) for r in groups.get("client") or []),
                            "surviving hp client process present")
            self.assertTrue(all(not _live(r) for r in groups.get("control") or []),
                            "surviving hp control process present")

        ordinary_baseline = baseline.get("ordinary") or {}
        ordinary_tab_doc = ordinary_baseline.get("tab") or {}
        ordinary_panes = ordinary_baseline.get("panes") or []
        self.assertEqual(ordinary_tab_doc.get("tab_id"), ordinary_tab)
        self.assertEqual(ordinary_tab_doc.get("workspace_id"), workspace)
        self.assertEqual(ordinary_tab_doc.get("label"), ORDINARY_TAB_LABEL)
        backing_tab_doc = next(t for t in baseline_tabs_w if t.get("tab_id") == backing_tab)
        self.assertEqual(backing_tab_doc.get("label"), ORDINARY_TAB_LABEL,
                         "ordinary tab label must collide with backing-derived label")
        self.assertTrue(any(p.get("pane_id") == ordinary_pane and p.get("terminal_id") == ordinary_terminal
                            and p.get("tab_id") == ordinary_tab for p in ordinary_panes))
        self.assertTrue(_live(ordinary_baseline.get("shell_record")))
        held_ordinary = held.get("ordinary") or {}
        self.assertEqual((held_ordinary.get("tab") or {}).get("tab_id"), ordinary_tab)
        self.assertEqual((held_ordinary.get("tab") or {}).get("label"), ORDINARY_TAB_LABEL)
        self.assertTrue(any(p.get("pane_id") == ordinary_pane and p.get("terminal_id") == ordinary_terminal
                            and p.get("tab_id") == ordinary_tab
                            for p in held.get("panes_global") or []))

        # ---------------- Stage 2: real close applied, response lost ----------
        final_requests = [e for e in (proxy_final.get("requests") or []) if isinstance(e, dict)]
        self.assertFalse(proxy_final.get("errors"))
        self.assertFalse(proxy_baseline.get("errors"))
        dropped_entries = [e for e in final_requests
                           if e.get("method") == "pane.close"
                           and (e.get("params") or {}).get("pane_id") == pane_a
                           and e.get("intercept")
                           and e.get("dropped") is True
                           and e.get("response")
                           and e.get("delivered_to_client") is False]
        self.assertEqual(len(dropped_entries), 1)
        dropped = dropped_entries[0]
        self.assertEqual(dropped.get("action"), "intercept-drop-response")
        self.assertIs(dropped.get("forwarded_to_real_server"), True)
        response = dropped.get("response") or {}
        self.assertIs(response.get("synthetic"), False)
        self.assertIs(response.get("success"), True)
        response_payload = _response_json(dropped) or {}
        self.assertEqual(response_payload.get("id"), dropped.get("id"))
        self.assertIn("result", response_payload)
        self.assertNotIn("error", response_payload)
        self.assertIsNone(response.get("error"))
        release_ns = dropped.get("release_observed_ns")
        forward_ns = dropped.get("forward_time_ns")
        response_ns = dropped.get("response_time_ns")
        drop_ns = dropped.get("drop_time_ns")
        for value in (release_ns, forward_ns, response_ns, drop_ns):
            self.assertIsInstance(value, int)
        self.assertLessEqual(held.get("time_ns", 0), release_ns)
        self.assertLessEqual(release_ns, forward_ns)
        self.assertLessEqual(forward_ns, response_ns)
        self.assertLessEqual(response_ns, drop_ns)
        self.assertLess(forward_ns - connection_accepted_ns, 8_000_000_000,
                        "harness hold exceeded hp 8s socket timeout")
        self.assertLess(response_ns - connection_accepted_ns, 8_000_000_000,
                        "harness hold+close response exceeded hp 8s socket timeout")
        self.assertEqual(_unexpected_helper_mutations(final_requests, helper_identity, pane_a, backing_tab,
                                                      allowed_close=dropped), [])

        for state in (post_drop, final):
            self.assertFalse(any(p.get("pane_id") == pane_a or p.get("terminal_id") == terminal_a
                                 for p in state.get("panes_global") or []),
                             "closed P_A/T_A still present in direct server read")
            self.assertNotIn(backing_tab, _tab_ids(state, workspace))
            entry = (state.get("runs") or {}).get(run_id) or {}
            self.assertIsNone(entry.get("pane"), "pane.get(P_A) unexpectedly resolved after close")
            self.assertTrue("not_found" in str(entry.get("pane_error") or "").lower()
                            or "not found" in str(entry.get("pane_error") or "").lower(),
                            f"pane.get(P_A) did not report not found: {entry.get('pane_error')!r}")
            files = entry.get("files") or {}
            self.assertIn("retirement.json", files)
            self.assertIn("stop-result.json", files)
            self.assertEqual((files.get("stop-result.json") or {}).get("original_reaped"), True)
            for name in ("child_a", "child_c"):
                watcher = (state.get("watchers") or {}).get(name) or {}
                self.assertIs(watcher.get("live"), False)

        final_watchers = final.get("watchers") or {}
        for name, label in (("supervisor_s", "dedicated supervisor S"),
                            ("child_a", "original A"), ("child_c", "covered child C")):
            self.assertIs(final_watchers.get(name, {}).get("present_exact"), False,
                          f"{label} still present/zombie at settled observation")
            self.assertIs(final_watchers.get(name, {}).get("live"), False)

        for state in (post_drop, final):
            ordinary = state.get("ordinary") or {}
            tab_doc = ordinary.get("tab") or {}
            self.assertEqual(tab_doc.get("tab_id"), ordinary_tab)
            self.assertEqual(tab_doc.get("workspace_id"), workspace)
            self.assertEqual(tab_doc.get("label"), ORDINARY_TAB_LABEL)
            self.assertTrue(any(p.get("pane_id") == ordinary_pane and p.get("terminal_id") == ordinary_terminal
                                and p.get("tab_id") == ordinary_tab
                                and p.get("workspace_id") == workspace
                                for p in state.get("panes_global") or []))
            self.assertTrue(_live(ordinary.get("shell_record")))
        self.assertEqual(_tab_ids(post_drop, workspace), {ordinary_tab})
        self.assertEqual(_tab_ids(final, workspace), {ordinary_tab})
        self.assertEqual(_pane_keys(final, workspace),
                         {(ordinary_pane, ordinary_terminal, ordinary_tab, workspace)})
        final_files = (((final.get("runs") or {}).get(run_id) or {}).get("files") or {})
        self.assertNotIn("replacement.json", final_files)

        self.assertEqual((final.get("proxy") or {}).get("process"), (baseline.get("proxy") or {}).get("process"))
        self.assertTrue(_exact((final.get("proxy") or {}).get("process_record"),
                               (baseline.get("proxy") or {}).get("process")))
        self.assertTrue(_live((final.get("proxy") or {}).get("process_record")))

        # ---------------- Stage 3: complete from fresh same-server state -----
        complete_status = final_files.get("retirement-status.json") or {}
        self.assertEqual(complete_status.get("run_id"), run_id)
        self.assertEqual(complete_status.get("origin_tab_id"), origin_tab)
        self.assertEqual(complete_status.get("stage"), "complete")
        self.assertIs(complete_status.get("complete"), True)
        self.assertEqual(complete_status.get("resources"), expected_resources)

        close_requests = [e for e in final_requests if e.get("method") == "pane.close"]
        self.assertEqual(len(close_requests), 1, "repeated/other pane.close request observed")
        self.assertIs(close_requests[0], dropped)

        fresh_helper_lists: list[dict[str, Any]] = []
        for entry in final_requests:
            if not _exact((entry.get("peer") or {}).get("identity"), helper_identity):
                continue
            if entry.get("method") != "pane.list":
                continue
            if entry.get("time_ns", 0) < drop_ns:
                continue
            if entry.get("connection_id") == dropped.get("connection_id"):
                continue
            if entry.get("connection_accepted_ns", 0) < drop_ns:
                continue
            if entry.get("forwarded_to_real_server") is not True:
                continue
            if (entry.get("response") or {}).get("success") is not True:
                continue
            payload = _response_json(entry) or {}
            result = payload.get("result")
            panes = result.get("panes") if isinstance(result, dict) else None
            if not isinstance(panes, list):
                continue
            if any(p.get("pane_id") == pane_a or p.get("terminal_id") == terminal_a for p in panes):
                continue
            fresh_helper_lists.append(entry)
        self.assertTrue(fresh_helper_lists,
                        "no fresh post-drop helper-issued pane.list omitting T_A/P_A through proxy")
        fresh_list = min(fresh_helper_lists, key=lambda e: e.get("time_ns", 0))
        self.assertGreaterEqual(fresh_list.get("time_ns", 0), drop_ns)
        self.assertGreaterEqual(fresh_list.get("response_time_ns", 0), drop_ns)
        self.assertGreaterEqual(driver.get("complete_first_observed_ns", -1),
                                fresh_list.get("response_time_ns", 0))
        complete_time_ns = int(float(complete_status.get("time")) * 1_000_000_000)
        self.assertGreaterEqual(complete_time_ns, fresh_list.get("response_time_ns", 0))
        self.assertLessEqual(driver.get("complete_first_observed_ns", 0) - fresh_list.get("response_time_ns", 0),
                             30_000_000_000,
                             "complete was not established within bounded observation after fresh read")

        final_run_entry = (final.get("runs") or {}).get(run_id) or {}
        self.assertEqual(final_run_entry.get("child_identity"), a_identity)
        self.assertEqual(final_run_entry.get("supervisor_identity"), s_identity)
        self.assertEqual(_pane_keys(final, workspace),
                         {(ordinary_pane, ordinary_terminal, ordinary_tab, workspace)})
        self.assertEqual(_tab_ids(final, workspace), {ordinary_tab})

        retirement_final = final_files.get("retirement.json") or {}
        self.assertEqual(retirement_final.get("run_id"), run_id)
        self.assertEqual(retirement_final.get("evidence"), retirement_held.get("evidence"))
        stop_result_final = final_files.get("stop-result.json") or {}
        self.assertEqual(stop_result_final.get("run_id"), run_id)
        self.assertTrue(_exact(stop_result_final.get("child"), a_identity))
        self.assertIs(stop_result_final.get("complete"), True)
        self.assertIs(stop_result_final.get("original_reaped"), True)
        members_final = stop_result_final.get("members") or []
        c_member_final = next((m for m in members_final
                               if isinstance(m, dict) and _exact(m, c_identity)), None)
        self.assertIsNotNone(c_member_final)
        self.assertEqual(c_member_final.get("group"), a_identity.get("pid"))
        self.assertEqual(c_member_final.get("session"), a_identity.get("pid"))
        self.assertEqual(members_final, members_held)

        complete_first = final.get("complete_first_observed_ns")
        self.assertIsInstance(complete_first, int)
        reconcile_times = final.get("reconcile_times_after_complete") or []
        self.assertGreaterEqual(len(set(int(t) for t in reconcile_times)), 2,
                                "need at least two fresh periodic helper passes after completion")
        self.assertTrue(all(int(t) >= complete_first for t in reconcile_times))
        self.assertIs(final.get("settled"), True)
        self.assertGreaterEqual(final.get("time_ns", 0) - complete_first, 1_000_000_000)

        for poll in final.get("polls") or []:
            if poll.get("time_ns", 0) < complete_first:
                continue
            self.assertIs(poll.get("complete"), True)
            poll_status = poll.get("status") or {}
            self.assertEqual(poll_status.get("stage"), "complete")
            self.assertIs(poll_status.get("complete"), True)
            self.assertEqual(poll.get("run_dirs"), [run_id])
            self.assertEqual(poll.get("counter"), baseline.get("counter"))
            self.assertEqual(poll.get("close_count"), 1)
            self.assertEqual(poll.get("proxy_mutation_count"), 0)
            self.assertIs(poll.get("helper_live"), True)
            self.assertEqual([tuple(item) for item in poll.get("panes") or []],
                             [(ordinary_pane, ordinary_terminal, ordinary_tab, workspace)])
            self.assertEqual([tuple(item) for item in poll.get("tabs") or []],
                             [(ordinary_tab, ORDINARY_TAB_LABEL)])
            poll_watchers = poll.get("watchers") or {}
            self.assertIs(poll_watchers.get("supervisor_s", {}).get("live"), False)
            self.assertIs(poll_watchers.get("child_a", {}).get("live"), False)
            self.assertIs(poll_watchers.get("child_c", {}).get("live"), False)

        self.assertEqual(sorted(final.get("run_dirs") or []), [run_id])
        self.assertEqual(final.get("counter"), baseline.get("counter"))
        self.assertIs(final.get("helper", {}).get("exact_live"), True)
        self.assertEqual(final.get("helper", {}).get("identity"), helper_identity)
        self.assertEqual((final.get("runs") or {}).keys(), {run_id})
        self.assertEqual((proxy_final or {}).get("pid"), (baseline.get("proxy") or {}).get("process", {}).get("pid"))
        self.assertEqual(final.get("real_socket_identity"), baseline.get("real_socket_identity"))


if __name__ == "__main__":
    unittest.main()
