#!/usr/bin/env python3
"""Passive observer for ORIGIN-CLOSE-CHILD's A/C identity and ordering.

It reuses the existing read-only Herdr/proc helpers, records fresh raw process,
public topology, owner-state and fixture signal records, and never signals or
mutates the product, fixture, Herdr, tmux or Neovim.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from origin_close_observe import (
    HerdrReader, _ordinary_ok, exact_record, proc_record, read_json,
    state_root_for, write_json,
)


RUN_FILES = (
    "run.json", "ready.json", "admission.json", "supervisor.json", "controller.json",
    "withdrawn.json", "result.json", "failure.json", "stop.json", "stop-result.json",
    "retirement.json", "retirement-status.json", "origin-status.json", "move.json",
    "move-status.json", "replacement.json", "presentation-warning.json",
)


def fixture_paths(record: Path) -> tuple[Path, Path, Path]:
    stem = record.with_suffix("")
    return (
        Path(f"{stem}-child.json"),
        Path(f"{stem}-signals-a.json"),
        Path(f"{stem}-signals-c.json"),
    )


def fixture_bundle(record_path: Path) -> dict[str, Any]:
    child_path, signals_a_path, signals_c_path = fixture_paths(record_path)
    record = read_json(record_path)
    child = read_json(child_path)
    signals_a = read_json(signals_a_path)
    signals_c = read_json(signals_c_path)
    a_id = {"pid": record.get("pid"), "start": record.get("start")} if isinstance(record, dict) else None
    c_id = {"pid": child.get("pid"), "start": child.get("start")} if isinstance(child, dict) else None
    return {
        "record_path": str(record_path),
        "record": record,
        "child_record": {"path": str(child_path), "value": child},
        "signals_a": {"path": str(signals_a_path), "value": signals_a},
        "signals_c": {"path": str(signals_c_path), "value": signals_c},
        "process_a": exact_record((a_id or {}).get("pid"), (a_id or {}).get("start")),
        "process_c": exact_record((c_id or {}).get("pid"), (c_id or {}).get("start")),
    }


def gather_state(args: argparse.Namespace) -> dict[str, Any]:
    reader = HerdrReader(args.session)
    reader.load_session()
    entry = reader.session_entry or {}
    socket_path = reader.socket_path
    root = state_root_for(socket_path)
    panes_payload = reader.safe("pane.list", "pane.list", {})
    panes_global = panes_payload.get("panes", []) if isinstance(panes_payload, dict) else []
    workspace_ids = set()
    if args.workspace_id:
        workspace_ids.add(args.workspace_id)
    for pane in panes_global:
        if pane.get("workspace_id"):
            workspace_ids.add(pane["workspace_id"])
    tabs_by_workspace: dict[str, Any] = {}
    for workspace_id in sorted(workspace_ids):
        payload = reader.safe(f"tab.list:{workspace_id}", "tab.list", {"workspace_id": workspace_id})
        tabs_by_workspace[workspace_id] = payload.get("tabs", []) if isinstance(payload, dict) else None
    snapshot = reader.snapshot_cli()

    helper_file = read_json(root / "helper.json") if root else None
    helper_identity = helper_file.get("process") if isinstance(helper_file, dict) else None
    helper_record = exact_record((helper_identity or {}).get("pid"), (helper_identity or {}).get("start"))

    run_dirs: list[str] = []
    counter = None
    runs: dict[str, Any] = {}
    if root and (root / "runs").is_dir():
        run_dirs = sorted(item.name for item in (root / "runs").iterdir() if item.is_dir())
        counter = read_json(root / "counter.json")
        for run_dir in sorted((root / "runs").iterdir()):
            if not run_dir.is_dir():
                continue
            files: dict[str, Any] = {}
            file_mtimes_ns: dict[str, int] = {}
            for name in RUN_FILES:
                path = run_dir / name
                if path.exists():
                    try:
                        file_mtimes_ns[name] = path.stat().st_mtime_ns
                    except OSError:
                        pass
                    files[name] = read_json(path, {"unreadable": True})
            run = files.get("run.json") if isinstance(files.get("run.json"), dict) else {}
            ready = files.get("ready.json") if isinstance(files.get("ready.json"), dict) else {}
            admission = files.get("admission.json") if isinstance(files.get("admission.json"), dict) else {}
            supervisor_doc = files.get("supervisor.json") if isinstance(files.get("supervisor.json"), dict) else {}
            supervisor_identity = ready.get("supervisor") or admission.get("supervisor") or supervisor_doc
            supervisor_record = exact_record(
                (supervisor_identity or {}).get("pid"), (supervisor_identity or {}).get("start"))
            pane_id = run.get("pane_id")
            pane_get = reader.safe(f"pane.get:{run_dir.name}", "pane.get", {"pane_id": pane_id}) if pane_id else None
            process_get = reader.safe(
                f"pane.process_info:{run_dir.name}", "pane.process_info", {"pane_id": pane_id}
            ) if pane_id else None
            layout_get = reader.safe(
                f"layout.export:{run_dir.name}", "layout.export", {"pane_id": pane_id}
            ) if pane_id else None
            runs[run_dir.name] = {
                "dir": str(run_dir),
                "run": run,
                "files": files,
                "file_mtimes_ns": file_mtimes_ns,
                "pane": (pane_get or {}).get("pane") if isinstance(pane_get, dict) else None,
                "process_info": (process_get or {}).get("process_info") if isinstance(process_get, dict) else None,
                "layout": (layout_get or {}).get("layout") if isinstance(layout_get, dict) else None,
                "supervisor_record": supervisor_record,
                "supervisor_identity": supervisor_identity,
                "child_record": exact_record(
                    ((ready.get("child") or admission.get("child") or {}).get("pid")),
                    ((ready.get("child") or admission.get("child") or {}).get("start")),
                ),
            }

    fixture = fixture_bundle(args.fixture_record) if getattr(args, "fixture_record", None) else None
    backing_read = None
    if fixture:
        # Public backing pane read provides the actual TTY busy marker.
        target_run = next((entry for entry in runs.values()
                           if (entry.get("run") or {}).get("origin_tab_id") == args.origin_tab_id), None)
        if target_run:
            target_pane_id = (target_run.get("run") or {}).get("pane_id")
            if target_pane_id:
                result = reader.safe("backing.pane.read", "pane.read", {
                    "pane_id": target_pane_id, "source": "visible", "format": "text", "strip_ansi": True,
                })
                if isinstance(result, dict):
                    backing_read = result.get("read")

    origin = {"pane": None, "process_info": None, "rendered_text": None}
    if args.origin_pane_id:
        result = reader.safe("origin.pane.get", "pane.get", {"pane_id": args.origin_pane_id})
        origin["pane"] = (result or {}).get("pane") if isinstance(result, dict) else None
        result = reader.safe("origin.pane.process_info", "pane.process_info", {"pane_id": args.origin_pane_id})
        origin["process_info"] = (result or {}).get("process_info") if isinstance(result, dict) else None
        result = reader.safe("origin.pane.read", "pane.read", {
            "pane_id": args.origin_pane_id, "source": "visible", "format": "text", "strip_ansi": True,
        })
        if isinstance(result, dict):
            origin["rendered_text"] = (result.get("read") or {}).get("text")

    ordinary = {}
    if args.ordinary_tab_id:
        tab = None
        for tabs in tabs_by_workspace.values():
            if isinstance(tabs, list):
                tab = next((item for item in tabs
                            if isinstance(item, dict) and item.get("tab_id") == args.ordinary_tab_id), None)
                if tab:
                    break
        ordinary_panes = [pane for pane in panes_global if pane.get("tab_id") == args.ordinary_tab_id]
        ordinary = {"tab": tab, "panes": ordinary_panes, "process_info": None, "shell_record": None}
        if ordinary_panes:
            ordinary_pane_id = ordinary_panes[0].get("pane_id")
            result = reader.safe("ordinary.pane.process_info", "pane.process_info", {"pane_id": ordinary_pane_id})
            ordinary["process_info"] = (result or {}).get("process_info") if isinstance(result, dict) else None
            shell_pid = (ordinary["process_info"] or {}).get("shell_pid")
            if shell_pid:
                ordinary["shell_record"] = proc_record(shell_pid)

    return {
        "time": time.time(),
        "time_ns": time.time_ns(),
        "label": args.label,
        "session_name": args.session,
        "session_entry": entry,
        "socket_path": socket_path,
        "session_dir": reader.session_dir,
        "state_root": str(root) if root else None,
        "snapshot": snapshot,
        "api_errors": reader.api_errors,
        "panes_global": panes_global,
        "tabs_by_workspace": tabs_by_workspace,
        "origin": origin,
        "ordinary": ordinary,
        "helper": {
            "file": helper_file,
            "record": helper_record,
            "live_non_zombie": bool(helper_record and helper_record.get("state") != "Z"),
        },
        "runs": runs,
        "run_dirs": run_dirs,
        "counter": counter,
        "fixture": fixture,
        "backing_read": backing_read,
    }


def evaluate_child_close(state: dict[str, Any], baseline: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    reasons: list[str] = []
    checks: dict[str, Any] = {}
    baseline_runs: dict[str, Any] = {}
    for run_id, entry in (baseline.get("runs") or {}).items():
        run = entry.get("run") or {}
        if run.get("origin_tab_id") == baseline.get("requested_origin_tab_id"):
            files = entry.get("files") or {}
            ready = files.get("ready.json") or {}
            admission = files.get("admission.json") or {}
            baseline_runs[run_id] = {
                "run": run,
                "child": ready.get("child") or admission.get("child"),
                "supervisor": ready.get("supervisor") or (files.get("supervisor.json") or {}),
            }
    if len(baseline_runs) != 1:
        return {"settled": True, "positive_complete": False, "contradiction_observed": True,
                "checks": {"one_baseline_run": False}, "reasons": ["baseline must identify exactly one run"]}
    run_id, target = next(iter(baseline_runs.items()))
    fixture_base = baseline.get("fixture") or {}
    record = fixture_base.get("record") or {}
    child_doc = fixture_base.get("child_record") or {}
    child_value = child_doc.get("value") if isinstance(child_doc, dict) else None
    a_identity = {"pid": record.get("pid"), "start": record.get("start")}
    c_identity = {"pid": (child_value or {}).get("pid"), "start": (child_value or {}).get("start")}
    if not a_identity["pid"] or a_identity["start"] is None or not c_identity["pid"] or c_identity["start"] is None:
        return {"settled": True, "positive_complete": False, "contradiction_observed": True,
                "checks": {"baseline_fixture_identities": False}, "reasons": ["baseline A/C fixture identities absent"]}

    state_fixture = state.get("fixture") or {}
    current_a = state_fixture.get("process_a")
    current_c = state_fixture.get("process_c")
    if not (isinstance(current_a, dict) and current_a.get("pid") == a_identity["pid"]
            and str(current_a.get("start")) == str(a_identity["start"])):
        current_a = exact_record(a_identity["pid"], a_identity["start"])
    if not (isinstance(current_c, dict) and current_c.get("pid") == c_identity["pid"]
            and str(current_c.get("start")) == str(c_identity["start"])):
        current_c = exact_record(c_identity["pid"], c_identity["start"])
    if not current_a:
        current_a = exact_record(a_identity["pid"], a_identity["start"])
    if not current_c:
        current_c = exact_record(c_identity["pid"], c_identity["start"])
    a_absent = current_a is None
    c_absent = current_c is None
    checks["a_absent_including_zombie"] = a_absent
    checks["c_absent_including_zombie"] = c_absent
    if not a_absent:
        reasons.append(f"original A still present state {current_a.get('state')}")
    if not c_absent:
        reasons.append(f"covered child C still present state {current_c.get('state')}")

    run_entry = (state.get("runs") or {}).get(run_id) or {}
    files = run_entry.get("files") or {}
    stop = files.get("stop-result.json")
    stop_ok = bool(isinstance(stop, dict) and stop.get("run_id") == run_id
                   and stop.get("complete") is True and stop.get("original_reaped") is True
                   and stop.get("child") == target["child"])
    checks["stop_complete_reaped_matches_run_child"] = stop_ok
    if not stop_ok:
        reasons.append("matching complete/reaped stop-result absent")
    retirement = files.get("retirement-status.json")
    retirement_complete = bool(isinstance(retirement, dict)
                               and retirement.get("run_id") == run_id
                               and retirement.get("complete") is True)
    checks["retirement_status_complete_matches_run"] = retirement_complete
    if not retirement_complete:
        reasons.append("matching retirement-status complete absent")

    supervisor = target.get("supervisor") or {}
    supervisor_current = exact_record(supervisor.get("pid"), supervisor.get("start"))
    supervisor_absent = supervisor_current is None
    checks["supervisor_absent_including_zombie"] = supervisor_absent
    if not supervisor_absent:
        reasons.append(f"supervisor still present state {supervisor_current.get('state')}")

    run = target["run"]
    current_panes = state.get("panes_global") or []
    target_panes = {run.get("pane_id")}
    target_tabs = {run.get("tab_id")}
    target_terminals = {run.get("terminal_id")}
    origin_tab = baseline.get("requested_origin_tab_id")
    target_pane_present = any(
        p.get("pane_id") in target_panes or p.get("terminal_id") in target_terminals
        or p.get("tab_id") in target_tabs
        for p in current_panes
    )
    checks["target_pane_terminal_tab_absent_from_global_panes"] = not target_pane_present
    if target_pane_present:
        reasons.append("target pane/terminal/backing still in global panes")
    tabs_w = (state.get("tabs_by_workspace") or {}).get(args.workspace_id)
    checks["workspace_tabs_readable"] = isinstance(tabs_w, list)
    if not isinstance(tabs_w, list):
        reasons.append("workspace W tab list unreadable")
    origin_and_target_tabs_absent = isinstance(tabs_w, list) and not any(
        t.get("tab_id") == origin_tab or t.get("tab_id") in target_tabs for t in tabs_w
    )
    checks["origin_and_target_backing_tabs_absent"] = origin_and_target_tabs_absent
    if not origin_and_target_tabs_absent:
        reasons.append("origin or target backing tab remains in W")
    origin_terminal = ((baseline.get("origin") or {}).get("pane") or {}).get("terminal_id")
    origin_pane = ((state.get("origin") or {}).get("pane") or {})
    origin_absent = bool(origin_terminal and not any(
        p.get("terminal_id") == origin_terminal for p in current_panes))
    checks["origin_terminal_absent_no_relocation"] = origin_absent
    if not origin_absent:
        reasons.append("origin terminal still present/relocated")

    checks["ordinary_sibling_preserved"] = _ordinary_ok(state, args)
    if not checks["ordinary_sibling_preserved"]:
        reasons.append("ordinary sibling workspace/tab/pane/terminal not preserved")

    baseline_panes = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
                      for p in (baseline.get("panes_global") or [])}
    current_panes_keys = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
                          for p in current_panes}
    baseline_tabs = set()
    for wid, tabs in (baseline.get("tabs_by_workspace") or {}).items():
        for tab in tabs or []:
            baseline_tabs.add((tab.get("tab_id"), wid, tab.get("label")))
    current_tabs = set()
    for wid, tabs in (state.get("tabs_by_workspace") or {}).items():
        for tab in tabs or []:
            current_tabs.add((tab.get("tab_id"), wid, tab.get("label")))
    checks["same_run_directories"] = set(state.get("run_dirs") or []) == set(baseline.get("run_dirs") or [])
    if not checks["same_run_directories"]:
        reasons.append("run directory set changed/new run UUID present")
    checks["counter_unchanged"] = state.get("counter") == baseline.get("counter")
    if not checks["counter_unchanged"]:
        reasons.append("counter changed")
    checks["no_new_pane_identity"] = not (current_panes_keys - baseline_panes)
    checks["no_new_tab_identity"] = not (current_tabs - baseline_tabs)
    if not checks["no_new_pane_identity"]:
        reasons.append("new pane/terminal identity present")
    if not checks["no_new_tab_identity"]:
        reasons.append("new tab identity present")

    removal_or_complete_claimed = target_pane_present is False or retirement_complete
    premature_removal = bool(removal_or_complete_claimed and (
        not a_absent or not c_absent or not stop_ok
    ))
    checks["no_premature_target_removal_before_a_c_settled_and_stop_evidence"] = not premature_removal
    if premature_removal:
        reasons.append("target removal/complete claimed before exact A/C absence and matching stop evidence")
    premature_success = bool((stop_ok and (not a_absent or not c_absent))
                             or (retirement_complete and (not a_absent or not c_absent or not stop_ok)))
    checks["no_complete_claim_while_a_or_c_present"] = not premature_success
    if premature_success:
        reasons.append("complete/reaped claim observed while A/C still present")

    contradiction = (
        not checks["same_run_directories"] or not checks["counter_unchanged"]
        or not checks["no_new_pane_identity"] or not checks["no_new_tab_identity"]
        or not checks["ordinary_sibling_preserved"] or not checks["workspace_tabs_readable"]
        or premature_removal or premature_success
    )
    positive_complete = all(checks.values())
    return {
        "settled": positive_complete or bool(contradiction),
        "positive_complete": positive_complete,
        "contradiction_observed": bool(contradiction),
        "premature_removal_observed": premature_removal,
        "premature_complete_observed": premature_success,
        "checks": checks,
        "reasons": reasons,
        "process_a": current_a,
        "process_c": current_c,
        "supervisor_process": supervisor_current,
    }


def emit(args: argparse.Namespace, state: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    if extra:
        state.update(extra)
    if args.origin_tab_id:
        state["requested_origin_tab_id"] = args.origin_tab_id
    if args.origin_pane_id:
        state["requested_origin_pane_id"] = args.origin_pane_id
    return state


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("snapshot", "wait-child-close"))
    parser.add_argument("--session", required=True)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--workspace-id")
    parser.add_argument("--origin-tab-id")
    parser.add_argument("--origin-pane-id")
    parser.add_argument("--ordinary-tab-id")
    parser.add_argument("--ordinary-pane-id")
    parser.add_argument("--ordinary-terminal-id")
    parser.add_argument("--fixture-record", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    if not args.capture.is_absolute() or not args.capture.is_dir():
        parser.error("capture must be an existing absolute directory")
    if args.fixture_record is not None and not args.fixture_record.is_absolute():
        parser.error("fixture record must be absolute")
    if args.baseline is not None and not args.baseline.is_absolute():
        parser.error("baseline must be absolute")
    if args.command == "snapshot":
        state = gather_state(args)
        output = emit(args, state, {"settled": True})
        path = args.capture / f"observer-{args.label}.json"
        write_json(path, output)
        print(json.dumps({"output": str(path), "settled": True}))
        return 0

    baseline = read_json(args.baseline) if args.baseline else None
    if not isinstance(baseline, dict):
        parser.error("wait-child-close requires readable --baseline pre-close observer JSON")
    deadline = time.monotonic() + 30.0
    index = 0
    last = None
    while True:
        index += 1
        try:
            state = gather_state(args)
            assessment = evaluate_child_close(state, baseline, args)
            state = emit(args, state, {"close_assessment": assessment,
                                       "settled": bool(assessment.get("settled"))})
            last = state
            write_json(args.capture / f"observer-post-close-{index:03d}.json", state)
            if assessment.get("settled"):
                break
        except (OSError, ValueError) as error:
            last = {"command": "wait-child-close", "label": args.label, "time": time.time(),
                    "settled": False, "observer_error": str(error)}
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    if last is None:
        last = {"command": "wait-child-close", "label": args.label, "time": time.time(),
                "settled": False, "observer_error": "no observation gathered"}
    path = args.capture / f"observer-{args.label}.json"
    write_json(path, last)
    print(json.dumps({"output": str(path), "settled": bool(last.get("settled")), "polls": index}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
