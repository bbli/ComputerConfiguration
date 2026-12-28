#!/usr/bin/env python3
"""Passive public/API, owned-state, gate/proxy and /proc observer for
ORIGIN-START-WITHDRAW.

Reads only the owned named Herdr session, its public API, the proxy-routed hp
state root, test marker files and /proc. Writes evidence and the test's proxy
target coordination file; never mutates Herdr, hp, proxy or fixture behavior.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

from origin_close_observe import (
    HerdrReader, _leaf_command, all_processes, exact_record, proc_record,
    read_json, state_root_for, uses_socket, write_json,
)


RUN_FILES = (
    "run.json", "config.json", "ready.json", "admission.json", "supervisor.json",
    "controller.json", "withdrawn.json", "result.json", "failure.json", "stop.json",
    "stop-result.json", "retirement.json", "retirement-status.json", "origin-status.json",
    "move.json", "move-status.json", "replacement.json", "presentation-warning.json",
)


def live(record: Any) -> bool:
    return bool(isinstance(record, dict) and record.get("state") != "Z")


def exact(record: Any, identity: Any) -> bool:
    return bool(isinstance(record, dict) and isinstance(identity, dict)
                and record.get("pid") == identity.get("pid")
                and str(record.get("start")) == str(identity.get("start")))


def same_pane_keys(state: dict[str, Any]) -> set[tuple[Any, ...]]:
    return {
        (p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
        for p in (state.get("panes_global") or [])
    }


def tab_keys(state: dict[str, Any]) -> set[tuple[Any, ...]]:
    result = set()
    for wid, tabs in (state.get("tabs_by_workspace") or {}).items():
        for tab in tabs or []:
            result.add((tab.get("tab_id"), wid, tab.get("label")))
    return result


def select_run(state: dict[str, Any], origin_tab: str) -> tuple[str | None, dict[str, Any] | None]:
    matches = [
        (run_id, entry) for run_id, entry in (state.get("runs") or {}).items()
        if (entry.get("run") or {}).get("origin_tab_id") == origin_tab
    ]
    if len(matches) != 1:
        return None, None
    return matches[0]


def process_tree_for(root_pid: int | None, all_records: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    if not root_pid:
        return []
    children: dict[int, list[int]] = {}
    for pid, record in all_records.items():
        children.setdefault(record.get("ppid"), []).append(pid)
    pending = [root_pid]
    seen = set()
    tree = []
    while pending:
        pid = pending.pop(0)
        if pid in seen or pid not in all_records:
            continue
        seen.add(pid)
        tree.append(all_records[pid])
        pending.extend(children.get(pid, []))
    return tree


def classify_hp_process(record: dict[str, Any], helper_pid: int | None) -> str:
    argv = record.get("cmdline") or []
    if helper_pid and record.get("pid") == helper_pid:
        return "helper"
    if "_helper" in argv:
        return "helper"
    if "_supervise" in argv:
        return "supervisor"
    if any(part.endswith("/.local/bin/hp") or Path(part).name == "hp" for part in argv):
        return "hp_cli"
    return "other"


def gather_state(args: argparse.Namespace) -> dict[str, Any]:
    gather_started_ns = time.time_ns()
    reader = HerdrReader(args.session)
    reader.load_session()
    entry = reader.session_entry or {}
    socket_path = reader.socket_path
    proxy_socket = str(Path(args.proxy_socket).absolute())
    state_root = state_root_for(proxy_socket)
    panes_payload = reader.safe("pane.list", "pane.list", {})
    panes_global = panes_payload.get("panes", []) if isinstance(panes_payload, dict) else []
    workspace_ids = {args.workspace_id} if args.workspace_id else set()
    for pane in panes_global:
        if pane.get("workspace_id"):
            workspace_ids.add(pane["workspace_id"])
    tabs_by_workspace: dict[str, Any] = {}
    for workspace_id in sorted(workspace_ids):
        payload = reader.safe(f"tab.list:{workspace_id}", "tab.list", {"workspace_id": workspace_id})
        tabs_by_workspace[workspace_id] = payload.get("tabs", []) if isinstance(payload, dict) else None
    snapshot = reader.snapshot_cli()
    all_records = all_processes()

    helper_file = read_json(state_root / "helper.json") if state_root else None
    helper_identity = helper_file.get("process") if isinstance(helper_file, dict) else None
    helper_record = exact_record((helper_identity or {}).get("pid"), (helper_identity or {}).get("start"))
    counter = read_json(state_root / "counter.json") if state_root else None
    associations = read_json(state_root / "associations.json") if state_root else None
    reconcile_status = read_json(state_root / "reconcile-status.json") if state_root else None

    run_dirs: list[str] = []
    runs: dict[str, Any] = {}
    if state_root and (state_root / "runs").is_dir():
        run_dirs = sorted(item.name for item in (state_root / "runs").iterdir() if item.is_dir())
        for run_dir in sorted((state_root / "runs").iterdir()):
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
            supervisor_doc = files.get("supervisor.json") if isinstance(files.get("supervisor.json"), dict) else {}
            ready = files.get("ready.json") if isinstance(files.get("ready.json"), dict) else {}
            admission = files.get("admission.json") if isinstance(files.get("admission.json"), dict) else {}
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
            layout = (layout_get or {}).get("layout") if isinstance(layout_get, dict) else None
            runs[run_dir.name] = {
                "dir": str(run_dir),
                "run": run,
                "files": files,
                "file_mtimes_ns": file_mtimes_ns,
                "pane": ((pane_get or {}).get("pane") if isinstance(pane_get, dict) else None),
                "process_info": ((process_get or {}).get("process_info") if isinstance(process_get, dict) else None),
                "layout": layout,
                "leaf_command": _leaf_command(layout, pane_id) if layout and pane_id else None,
                "supervisor_identity": supervisor_identity,
                "supervisor_record": supervisor_record,
                "child_identity": ready.get("child") or admission.get("child"),
                "child_record": exact_record(
                    ((ready.get("child") or admission.get("child") or {}).get("pid")),
                    ((ready.get("child") or admission.get("child") or {}).get("start")),
                ),
            }

    capture = Path(args.capture).resolve()
    gate_blocked = read_json(capture / "gate" / "blocked.json")
    gate_released = read_json(capture / "gate" / "released.json")
    gate_acquired = read_json(capture / "gate" / "acquired.json")
    release_supervisor = capture / "gate" / "release-supervisor"
    release_pane_close = capture / "proxy-release-pane-close"
    proxy_state = read_json(capture / "proxy-state.json")
    proxy_process = read_json(capture / "proxy-process.json")
    fixture_path = Path(args.fixture_record).absolute() if args.fixture_record else None
    fixture_entry = read_json(fixture_path) if fixture_path and fixture_path.exists() else None
    fixture_record_identity = None
    if isinstance(fixture_entry, dict) and fixture_entry.get("pid") and fixture_entry.get("start") is not None:
        fixture_record_identity = {"pid": fixture_entry.get("pid"), "start": fixture_entry.get("start")}
    fixture_record_process = exact_record(
        (fixture_record_identity or {}).get("pid"), (fixture_record_identity or {}).get("start")
    ) if fixture_record_identity else None

    supervisor_pids = {
        (entry.get("supervisor_identity") or {}).get("pid"): (entry.get("supervisor_identity") or {}).get("start")
        for entry in runs.values() if isinstance(entry.get("supervisor_identity"), dict)
    }
    fixture_candidates = []
    if fixture_path:
        fixture_text = str(fixture_path)
        for record in all_records.values():
            argv = record.get("cmdline") or []
            direct_child = any(record.get("ppid") == pid and str(record.get("start")) == str(start)
                               for pid, start in supervisor_pids.items())
            fixture_argv = len(argv) >= 2 and str(argv[1]) == fixture_text
            if direct_child or fixture_argv:
                fixture_candidates.append(record)

    helper_pid = (helper_identity or {}).get("pid")
    proxy_socket_users = []
    for pid, record in sorted(all_records.items()):
        if uses_socket(pid, proxy_socket):
            proxy_socket_users.append({**record, "role": classify_hp_process(record, helper_pid)})
    caller_candidates = [
        record for record in proxy_socket_users
        if record.get("role") == "hp_cli"
    ]

    origin_process_info = None
    origin_process_tree: list[dict[str, Any]] = []
    if args.origin_pane_id:
        result = reader.safe("origin.process", "pane.process_info", {"pane_id": args.origin_pane_id})
        origin_process_info = (result or {}).get("process_info") if isinstance(result, dict) else None
        shell_pid = (origin_process_info or {}).get("shell_pid")
        origin_process_tree = process_tree_for(shell_pid, all_records)
    tree_pids = {record.get("pid") for record in origin_process_tree}
    for caller in caller_candidates:
        caller["in_origin_tree"] = caller.get("pid") in tree_pids
    origin_nvim_candidates = [
        record for record in origin_process_tree
        if "nvim" in str(record.get("comm", "")).lower()
        or any("nvim" in Path(part).name for part in (record.get("cmdline") or [])[:2])
    ]
    origin_rendered = None
    if args.origin_pane_id:
        result = reader.safe("origin.read", "pane.read", {
            "pane_id": args.origin_pane_id, "source": "visible", "format": "text", "strip_ansi": True,
        })
        if isinstance(result, dict):
            origin_rendered = (result.get("read") or {}).get("text")

    close_start_file = capture / "native-close-start.ns"
    close_start_ns = None
    if close_start_file.exists():
        try:
            close_start_ns = int(close_start_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            close_start_ns = None

    return {
        "time": time.time(),
        "time_ns": time.time_ns(),
        "gather_started_ns": gather_started_ns,
        "label": args.label,
        "session_name": args.session,
        "session_entry": entry,
        "socket_path": socket_path,
        "session_dir": reader.session_dir,
        "proxy_socket": proxy_socket,
        "state_root": str(state_root) if state_root else None,
        "snapshot": snapshot,
        "api_errors": reader.api_errors,
        "panes_global": panes_global,
        "tabs_by_workspace": tabs_by_workspace,
        "helper": {
            "file": helper_file,
            "identity": helper_identity,
            "record": helper_record,
            "live": live(helper_record),
        },
        "counter": counter,
        "associations": associations,
        "reconcile_status": reconcile_status,
        "runs": runs,
        "run_dirs": run_dirs,
        "fixture_record_path": str(fixture_path) if fixture_path else None,
        "fixture_entry": fixture_entry,
        "fixture_record_identity": fixture_record_identity,
        "fixture_record_process": fixture_record_process,
        "fixture_process_candidates": fixture_candidates,
        "gate": {
            "blocked": gate_blocked,
            "released": gate_released,
            "acquired": gate_acquired,
            "release_supervisor_path": str(release_supervisor),
            "release_supervisor_exists": release_supervisor.exists(),
            "release_supervisor_mtime_ns": release_supervisor.stat().st_mtime_ns if release_supervisor.exists() else None,
        },
        "proxy": {
            "process": proxy_process,
            "state": proxy_state,
            "release_pane_close_path": str(release_pane_close),
            "release_pane_close_exists": release_pane_close.exists(),
            "release_pane_close_mtime_ns": release_pane_close.stat().st_mtime_ns if release_pane_close.exists() else None,
        },
        "processes": {
            "proxy_socket_users": proxy_socket_users,
            "caller_candidates": caller_candidates,
            "origin_process_info": origin_process_info,
            "origin_process_tree": origin_process_tree,
            "origin_nvim_candidates": origin_nvim_candidates,
        },
        "origin_rendered_text": origin_rendered,
        "native_close_start_ns": close_start_ns,
        "requested_origin_tab_id": args.origin_tab_id,
        "requested_origin_pane_id": args.origin_pane_id,
    }


def checks_gate_ready(state: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []
    def check(name: str, value: Any) -> None:
        checks[name] = bool(value)
        if not value:
            reasons.append(name)

    session = state.get("session_entry") or {}
    check("session_running_socket", session.get("running") is True and bool(state.get("socket_path")))
    check("snapshot_valid", bool(state.get("snapshot") and not state["snapshot"].get("error_status")))
    check("proxy_state_root", bool(state.get("state_root")))
    helper = state.get("helper") or {}
    check("helper_live_exact", helper.get("live") is True and exact(helper.get("record"), helper.get("identity")))
    panes = state.get("panes_global") or []
    tabs_w = (state.get("tabs_by_workspace") or {}).get(args.workspace_id)
    check("workspace_tabs_readable", isinstance(tabs_w, list))
    tabs_w = tabs_w if isinstance(tabs_w, list) else []
    tab_ids = {tab.get("tab_id") for tab in tabs_w}
    run_id, entry = select_run(state, args.origin_tab_id)
    check("one_origin_run", bool(run_id and isinstance(entry, dict)))
    if not (run_id and isinstance(entry, dict)):
        return {"settled": False, "checks": checks, "reasons": reasons}
    run = entry.get("run") or {}
    files = entry.get("files") or {}
    supervisor_identity = entry.get("supervisor_identity") or {}
    S = entry.get("supervisor_record")
    check("supervisor_live_exact", live(S) and exact(S, supervisor_identity))
    check("run_origin_workspace", run.get("origin_tab_id") == args.origin_tab_id
          and run.get("workspace_id") == args.workspace_id)
    backing_b = run.get("tab_id")
    backing_pa = run.get("pane_id")
    backing_ta = run.get("terminal_id")
    check("backing_ids_present", bool(backing_b and backing_pa and backing_ta))
    check("origin_ordinary_preserved_setup", args.origin_tab_id in tab_ids
          and args.ordinary_tab_id in tab_ids and backing_b in tab_ids)
    check("workspace_tabs_exact_origin_ordinary_backing", tab_ids == {
        args.origin_tab_id, args.ordinary_tab_id, backing_b
    })
    w_panes = [p for p in panes if p.get("workspace_id") == args.workspace_id]
    check("workspace_panes_exact", {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"))
          for p in w_panes} == {
        (args.origin_pane_id, ((next((p for p in panes if p.get("pane_id") == args.origin_pane_id), {}) or {}).get("terminal_id")), args.origin_tab_id),
        (args.ordinary_pane_id, args.ordinary_terminal_id, args.ordinary_tab_id),
        (backing_pa, backing_ta, backing_b),
    })
    run_pane = entry.get("pane") or {}
    check("backing_public_identity", run_pane.get("pane_id") == backing_pa
          and run_pane.get("terminal_id") == backing_ta and run_pane.get("tab_id") == backing_b
          and run_pane.get("workspace_id") == args.workspace_id)
    process_info = entry.get("process_info") or {}
    check("backing_shell_pid_supervisor", process_info.get("shell_pid") == supervisor_identity.get("pid"))
    check("backing_leaf_command", entry.get("leaf_command") == run.get("command"))
    check("config_present", "config.json" in files)
    for absent in ("admission.json", "ready.json", "withdrawn.json", "retirement.json",
                   "result.json", "stop.json", "failure.json", "stop-result.json"):
        check(f"no_{absent}", absent not in files)
    check("no_ready_or_admission_child", not entry.get("child_identity"))
    check("fixture_not_entered", state.get("fixture_entry") is None)
    check("no_fixture_process", not (state.get("fixture_process_candidates") or []))
    check("no_recorded_fixture_process", state.get("fixture_record_process") is None)
    blocked = (state.get("gate") or {}).get("blocked")
    config_mtime = (entry.get("file_mtimes_ns") or {}).get("config.json")
    check("gate_blocked_present", isinstance(blocked, dict) and blocked.get("phase") == "blocked")
    if isinstance(blocked, dict):
        check("gate_blocked_identity", blocked.get("pid") == (supervisor_identity or {}).get("pid")
              and str(blocked.get("start")) == str((supervisor_identity or {}).get("start")))
        check("gate_blocked_run_path", blocked.get("run_path") == entry.get("dir"))
        check("gate_blocked_fd_path", blocked.get("fd_path") == str(Path(entry.get("dir") or "") / "admission.lock"))
        check("gate_blocked_after_config", isinstance(config_mtime, int)
              and isinstance(blocked.get("time_ns"), int) and blocked["time_ns"] >= config_mtime)
    gate = state.get("gate") or {}
    check("gate_not_released_yet", gate.get("released") is None
          and not gate.get("release_supervisor_exists")
          and gate.get("release_supervisor_mtime_ns") is None)
    check("gate_not_acquired_yet", gate.get("acquired") is None)
    processes = state.get("processes") or {}
    callers = processes.get("caller_candidates") or []
    check("caller_candidates_live", bool(callers) and all(live(c) for c in callers))
    check("caller_in_origin_tree", any(c.get("in_origin_tree") for c in callers))
    nvim = processes.get("origin_nvim_candidates") or []
    check("origin_nvim_live", bool(nvim))
    settled = all(checks.values())
    return {"settled": settled, "checks": checks, "reasons": reasons,
            "run_id": run_id, "backing_tab": backing_b, "backing_pane": backing_pa,
            "backing_terminal": backing_ta, "supervisor": supervisor_identity}


def checks_withdrawn(state: dict[str, Any], baseline: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []
    def check(name: str, value: Any) -> None:
        checks[name] = bool(value)
        if not value:
            reasons.append(name)

    run_id, entry = select_run(state, args.origin_tab_id)
    check("baseline_one_run", bool(run_id and entry))
    if not (run_id and isinstance(entry, dict)):
        return {"settled": False, "checks": checks, "reasons": reasons}
    base_run_id, base_entry = select_run(baseline, args.origin_tab_id)
    check("same_run_id", run_id == base_run_id and bool(base_run_id))
    base_run = (base_entry or {}).get("run") or {}
    base_files = (base_entry or {}).get("files") or {}
    run = entry.get("run") or {}
    files = entry.get("files") or {}
    mtimes = entry.get("file_mtimes_ns") or {}
    PA = base_run.get("pane_id")
    TA = base_run.get("terminal_id")
    B = base_run.get("tab_id")
    O = args.origin_tab_id
    HO = ((baseline.get("panes_global") or []))
    origin_terminal = next((p.get("terminal_id") for p in HO if p.get("pane_id") == args.origin_pane_id), None)
    panes = state.get("panes_global") or []
    check("origin_absent_global", not any(p.get("pane_id") == args.origin_pane_id
          or p.get("terminal_id") == origin_terminal or p.get("tab_id") == O for p in panes))
    tabs_w = (state.get("tabs_by_workspace") or {}).get(args.workspace_id)
    check("workspace_tabs_readable", isinstance(tabs_w, list))
    tabs_w = tabs_w if isinstance(tabs_w, list) else []
    check("origin_tab_absent", not any(t.get("tab_id") == O for t in tabs_w))
    check("ordinary_preserved", any(p.get("pane_id") == args.ordinary_pane_id
          and p.get("terminal_id") == args.ordinary_terminal_id and p.get("tab_id") == args.ordinary_tab_id
          for p in panes) and any(t.get("tab_id") == args.ordinary_tab_id for t in tabs_w))
    check("backing_still_present", any(p.get("pane_id") == PA and p.get("terminal_id") == TA
          and p.get("tab_id") == B for p in panes) and any(t.get("tab_id") == B for t in tabs_w))
    base_helper = baseline.get("helper") or {}
    helper = state.get("helper") or {}
    check("same_live_helper", helper.get("live") is True
          and helper.get("identity") == base_helper.get("identity"))
    S_base = (base_entry or {}).get("supervisor_identity") or {}
    S_now = entry.get("supervisor_record")
    check("supervisor_live_same_at_gate", live(S_now) and exact(S_now, S_base))
    gate = state.get("gate") or {}
    check("gate_still_blocked_not_released", gate.get("blocked") is not None
          and gate.get("released") is None and not gate.get("release_supervisor_exists")
          and gate.get("acquired") is None)
    check("has_retirement", "retirement.json" in files)
    check("has_withdrawn", "withdrawn.json" in files)
    withdrawn_reason = (files.get("withdrawn.json") or {}).get("reason") if isinstance(files.get("withdrawn.json"), dict) else None
    check("withdrawn_reason_nonempty", isinstance(withdrawn_reason, str) and bool(withdrawn_reason))
    retirement_status = files.get("retirement-status.json")
    check("retirement_status_present_not_complete", isinstance(retirement_status, dict)
          and retirement_status.get("run_id") == run_id and retirement_status.get("complete") is not True)
    close_start_ns = state.get("native_close_start_ns")
    check("retirement_after_close_start", isinstance(close_start_ns, int)
          and mtimes.get("retirement.json", 0) >= close_start_ns)
    check("withdrawn_after_close_start", isinstance(close_start_ns, int)
          and mtimes.get("withdrawn.json", 0) >= close_start_ns)
    for absent in ("admission.json", "ready.json", "result.json", "stop.json", "failure.json"):
        check(f"no_{absent}", absent not in files)
    check("no_admission_child", not entry.get("child_identity"))
    check("fixture_not_entered", state.get("fixture_entry") is None)
    check("no_fixture_process", not (state.get("fixture_process_candidates") or []))
    check("no_recorded_fixture_process", state.get("fixture_record_process") is None)
    proxy = state.get("proxy") or {}
    pstate = proxy.get("state") or {}
    held = []
    for req in (pstate.get("requests") or []):
        if (req.get("method") == "pane.close"
                and (req.get("params") or {}).get("pane_id") == PA
                and isinstance(req.get("hold"), dict)):
            held.append(req)
    check("proxy_hold_exact_pane_close", bool(held))
    if held:
        req = held[-1]
        def matches_peer(peer: Any) -> bool:
            identity = (peer or {}).get("identity") if isinstance(peer, dict) else None
            return bool(identity and identity.get("pid") == (base_helper.get("identity") or {}).get("pid")
                        and str(identity.get("start")) == str((base_helper.get("identity") or {}).get("start")))
        check("proxy_peer_is_helper", matches_peer(req.get("peer")))
        check("proxy_request_held", req["hold"].get("state") == "held"
              and req["hold"].get("release_marker_present") is False
              and "response" not in req)
        check("proxy_hold_after_close_start", isinstance(close_start_ns, int)
              and req["hold"].get("time_ns", 0) >= close_start_ns)
        check("proxy_selects_exact_terminal_tab", req["hold"].get("target_terminal_id") == TA
              and req["hold"].get("target_tab_id") == B)
    check("proxy_release_not_written", not proxy.get("release_pane_close_exists"))
    settled = all(checks.values())
    return {"settled": settled, "checks": checks, "reasons": reasons, "run_id": run_id,
            "held_request_count": len(held)}


def checks_failure(state: dict[str, Any], baseline: dict[str, Any], withdrawn: dict[str, Any],
                   args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []
    def check(name: str, value: Any) -> None:
        checks[name] = bool(value)
        if not value:
            reasons.append(name)

    run_id, entry = select_run(state, args.origin_tab_id)
    base_run_id, base_entry = select_run(baseline, args.origin_tab_id)
    w_run_id, w_entry = select_run(withdrawn, args.origin_tab_id)
    check("same_run", bool(run_id and run_id == base_run_id == w_run_id))
    if not (run_id and isinstance(entry, dict)):
        return {"settled": False, "checks": checks, "reasons": reasons}
    files = entry.get("files") or {}
    mtimes = entry.get("file_mtimes_ns") or {}
    base_run = (base_entry or {}).get("run") or {}
    PA, TA, B = base_run.get("pane_id"), base_run.get("terminal_id"), base_run.get("tab_id")
    S_base = (base_entry or {}).get("supervisor_identity") or {}
    S_now = entry.get("supervisor_record")
    check("supervisor_live_after_failure", live(S_now) and exact(S_now, S_base))
    gate = state.get("gate") or {}
    released = gate.get("released")
    acquired = gate.get("acquired")
    check("gate_released_record", isinstance(released, dict) and released.get("phase") == "released"
          and released.get("pid") == S_base.get("pid")
          and str(released.get("start")) == str(S_base.get("start")))
    check("gate_acquired_record", isinstance(acquired, dict) and acquired.get("phase") == "acquired"
          and acquired.get("pid") == S_base.get("pid")
          and str(acquired.get("start")) == str(S_base.get("start")))
    w_files = (w_entry or {}).get("files") or {}
    w_mtimes = (w_entry or {}).get("file_mtimes_ns") or {}
    if isinstance(released, dict):
        check("release_after_retirement", released.get("time_ns", 0) >= w_mtimes.get("retirement.json", 1 << 62))
        check("release_after_withdrawn", released.get("time_ns", 0) >= w_mtimes.get("withdrawn.json", 1 << 62))
        proxy_held = []
        w_pstate = ((withdrawn.get("proxy") or {}).get("state") or {})
        for req in w_pstate.get("requests") or []:
            if (req.get("method") == "pane.close" and (req.get("params") or {}).get("pane_id") == PA
                    and isinstance(req.get("hold"), dict)):
                proxy_held.append(req)
        check("release_after_proxy_hold", bool(proxy_held)
              and released.get("time_ns", 0) >= proxy_held[-1]["hold"].get("time_ns", 1 << 62))
    failure = files.get("failure.json")
    check("failure_present_child_not_admitted", isinstance(failure, dict)
          and failure.get("child_admitted") is False)
    check("failure_message_hp_error", isinstance(failure, dict)
          and failure.get("message") == "supervisor failed: HpError")
    check("failure_after_release", isinstance(released, dict)
          and mtimes.get("failure.json", 0) >= released.get("time_ns", 1 << 62))
    for absent in ("admission.json", "ready.json", "result.json", "stop.json"):
        check(f"no_{absent}", absent not in files)
    check("no_admission_child_identity", not entry.get("child_identity"))
    check("retirement_retained", "retirement.json" in files and "withdrawn.json" in files)
    retirement_status = files.get("retirement-status.json")
    check("not_complete_yet", isinstance(retirement_status, dict) and retirement_status.get("complete") is not True)
    check("fixture_not_entered", state.get("fixture_entry") is None)
    check("no_fixture_process", not (state.get("fixture_process_candidates") or []))
    panes = state.get("panes_global") or []
    check("backing_still_present_until_proxy_release", any(p.get("pane_id") == PA
          and p.get("terminal_id") == TA and p.get("tab_id") == B for p in panes))
    proxy = state.get("proxy") or {}
    pstate = proxy.get("state") or {}
    held = [req for req in pstate.get("requests") or []
            if req.get("method") == "pane.close"
            and (req.get("params") or {}).get("pane_id") == PA and isinstance(req.get("hold"), dict)]
    check("proxy_not_released_at_failure", bool(held) and held[-1]["hold"].get("state") == "held"
          and "response" not in held[-1] and not proxy.get("release_pane_close_exists"))
    base_helper = baseline.get("helper") or {}
    check("helper_live", (state.get("helper") or {}).get("live") is True
          and (state.get("helper") or {}).get("identity") == base_helper.get("identity"))
    settled = all(checks.values())
    return {"settled": settled, "checks": checks, "reasons": reasons, "run_id": run_id}


def checks_complete(state: dict[str, Any], baseline: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []
    def check(name: str, value: Any) -> None:
        checks[name] = bool(value)
        if not value:
            reasons.append(name)

    run_id, entry = select_run(state, args.origin_tab_id)
    base_run_id, base_entry = select_run(baseline, args.origin_tab_id)
    check("same_run", bool(run_id and run_id == base_run_id))
    if not (run_id and isinstance(entry, dict)):
        return {"settled": False, "checks": checks, "reasons": reasons}
    base_run = (base_entry or {}).get("run") or {}
    run = entry.get("run") or {}
    files = entry.get("files") or {}
    base_files = (base_entry or {}).get("files") or {}
    PA, TA, B = base_run.get("pane_id"), base_run.get("terminal_id"), base_run.get("tab_id")
    O = args.origin_tab_id
    panes = state.get("panes_global") or []
    tabs_w = (state.get("tabs_by_workspace") or {}).get(args.workspace_id)
    check("workspace_tabs_readable", isinstance(tabs_w, list))
    tabs_w = tabs_w if isinstance(tabs_w, list) else []
    check("origin_and_backing_absent", not any(
        p.get("pane_id") in {args.origin_pane_id, PA} or p.get("terminal_id") == TA
        or p.get("tab_id") in {O, B} for p in panes) and not any(
        t.get("tab_id") in {O, B} for t in tabs_w))
    check("ordinary_preserved", any(p.get("pane_id") == args.ordinary_pane_id
          and p.get("terminal_id") == args.ordinary_terminal_id and p.get("tab_id") == args.ordinary_tab_id
          for p in panes) and any(t.get("tab_id") == args.ordinary_tab_id for t in tabs_w))
    check("workspace_remaining_exact", tabs_w and {t.get("tab_id") for t in tabs_w} == {args.ordinary_tab_id})
    check("no_new_pane_or_tab_identity", same_pane_keys(state) <= same_pane_keys(baseline)
          and tab_keys(state) <= tab_keys(baseline))
    retirement_status = files.get("retirement-status.json")
    check("retirement_complete", isinstance(retirement_status, dict)
          and retirement_status.get("run_id") == run_id and retirement_status.get("complete") is True)
    resources = (retirement_status or {}).get("resources") if isinstance(retirement_status, dict) else None
    check("retirement_resource_ids", isinstance(resources, dict) and resources.get("pane_id") == PA
          and resources.get("terminal_id") == TA and resources.get("tab_id") == B
          and resources.get("workspace_id") == args.workspace_id)
    check("retirement_withdrawn_retained", "retirement.json" in files and "withdrawn.json" in files)
    for absent in ("admission.json", "ready.json", "result.json", "stop.json"):
        check(f"no_{absent}", absent not in files)
    check("no_child_identity", not entry.get("child_identity"))
    S_base = (base_entry or {}).get("supervisor_identity") or {}
    check("supervisor_absent_exact", exact_record(S_base.get("pid"), S_base.get("start")) is None)
    check("no_fixture_entry_or_process", state.get("fixture_entry") is None
          and not (state.get("fixture_process_candidates") or [])
          and state.get("fixture_record_process") is None)
    proxy = state.get("proxy") or {}
    pstate = proxy.get("state") or {}
    held = [req for req in pstate.get("requests") or []
            if req.get("method") == "pane.close"
            and (req.get("params") or {}).get("pane_id") == PA and isinstance(req.get("hold"), dict)]
    check("proxy_released_exact_request", bool(held)
          and held[-1]["hold"].get("state") == "release-forward"
          and held[-1]["hold"].get("timed_out") is False
          and held[-1]["hold"].get("release_marker_present") is True)
    if held:
        response = held[-1].get("response")
        check("proxy_real_response_delivered", isinstance(response, dict)
              and response.get("delivered_to_client") is True
              and isinstance(response.get("json"), dict)
              and "error" not in response["json"]
              and "result" in response["json"])
        check("proxy_release_after_marker", held[-1]["hold"].get("released_time_ns", 0)
              >= (proxy.get("release_pane_close_mtime_ns") or 1 << 62))
    check("proxy_release_marker_present", proxy.get("release_pane_close_exists") is True)
    base_helper = baseline.get("helper") or {}
    check("same_live_helper", (state.get("helper") or {}).get("live") is True
          and (state.get("helper") or {}).get("identity") == base_helper.get("identity"))
    check("same_run_directories", set(state.get("run_dirs") or []) == set(baseline.get("run_dirs") or []))
    check("counter_unchanged", state.get("counter") == baseline.get("counter"))
    base_tabs = {tab.get("tab_id") for tabs in (baseline.get("tabs_by_workspace") or {}).values()
                 for tab in (tabs or [])}
    base_panes = {p.get("pane_id") for p in (baseline.get("panes_global") or [])}
    assoc = state.get("associations")
    check("no_new_or_ordinary_association", isinstance(assoc, dict)
          and all(key in (baseline.get("associations") or {})
                  and isinstance(value, dict) and value.get("tab_id") in base_tabs
                  and value.get("tab_id") != args.ordinary_tab_id
                  for key, value in assoc.items()))
    backing_tab_still_present = any(p.get("tab_id") == B for p in panes)
    check("no_live_association_for_run", isinstance(assoc, dict)
          and not any(isinstance(value, dict) and value.get("tab_id") == B
                      for value in assoc.values()) or not backing_tab_still_present)
    check("run_not_reassigned", run.get("tab_id") == B and run.get("origin_tab_id") == O
          and run.get("pane_id") == PA)
    # Stage 5 caller/host closure.
    base_proc = baseline.get("processes") or {}
    prior_caller = base_proc.get("caller_candidates") or []
    prior_nvim = base_proc.get("origin_nvim_candidates") or []
    check("prior_caller_present_at_baseline", bool(prior_caller))
    check("prior_nvim_present_at_baseline", bool(prior_nvim))
    for record in prior_caller:
        check(f"prior_caller_absent:{record.get('pid')}:{record.get('start')}",
              exact_record(record.get("pid"), record.get("start")) is None)
    for record in prior_nvim:
        check(f"prior_nvim_absent:{record.get('pid')}:{record.get('start')}",
              exact_record(record.get("pid"), record.get("start")) is None)
    # Public pane.get PA must be pane_not_found.
    api_errors = state.get("api_errors") or {}
    pane_get_error = api_errors.get(f"pane.get:{run_id}") or ""
    check("pane_get_backing_pane_not_found", "pane_not_found" in pane_get_error)
    settled = all(checks.values())
    return {"settled": settled, "checks": checks, "reasons": reasons, "run_id": run_id,
            "caller_host_closed": True, "caller_error_text_applicable": False}


def checks_post_window(state: dict[str, Any], complete: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []
    def check(name: str, value: Any) -> None:
        checks[name] = bool(value)
        if not value:
            reasons.append(name)

    check("window_at_least_one_second", (state.get("time_ns") or 0) >= (complete.get("time_ns") or 0) + 1_000_000_000)
    check("same_run_dirs_counter", set(state.get("run_dirs") or []) == set(complete.get("run_dirs") or [])
          and state.get("counter") == complete.get("counter"))
    check("same_tabs_panes", {p.get("pane_id") for p in state.get("panes_global") or []}
          == {p.get("pane_id") for p in complete.get("panes_global") or []}
          and {t.get("tab_id") for tabs in (state.get("tabs_by_workspace") or {}).values()
               for t in tabs or []}
          == {t.get("tab_id") for tabs in (complete.get("tabs_by_workspace") or {}).values()
              for t in tabs or []})
    check("ordinary_preserved", any(p.get("pane_id") == args.ordinary_pane_id
          and p.get("terminal_id") == args.ordinary_terminal_id and p.get("tab_id") == args.ordinary_tab_id
          for p in state.get("panes_global") or []))
    check("no_fixture", state.get("fixture_entry") is None
          and not (state.get("fixture_process_candidates") or [])
          and state.get("fixture_record_process") is None)
    run_id, entry = select_run(state, args.origin_tab_id)
    if not run_id or not isinstance(entry, dict):
        check("run_dir_retained", False)
    else:
        files = entry.get("files") or {}
        check("run_dir_retained", True)
        for absent in ("admission.json", "ready.json", "result.json", "stop.json"):
            check(f"no_{absent}", absent not in files)
        check("retirement_still_complete", (files.get("retirement-status.json") or {}).get("complete") is True)
        check("retirement_retained", "retirement.json" in files and "withdrawn.json" in files)
    check("no_backing_or_new_identity", not any(
        p.get("pane_id") in {((select_run(complete, args.origin_tab_id)[1] or {}).get("run") or {}).get("pane_id"),
                             args.origin_pane_id}
        for p in state.get("panes_global") or []))
    base_helper = (complete.get("helper") or {}).get("identity")
    check("same_live_helper", (state.get("helper") or {}).get("live") is True
          and (state.get("helper") or {}).get("identity") == base_helper)
    return {"settled": all(checks.values()), "checks": checks, "reasons": reasons}


def emit_common(args: argparse.Namespace, state: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    state.update(extra)
    state["settled"] = bool(extra.get("settled", False))
    return state


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=(
        "wait-gate", "wait-withdrawn", "wait-failure", "wait-complete", "wait-post-window",
    ))
    parser.add_argument("--session", required=True)
    parser.add_argument("--proxy-socket", required=True)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--origin-tab-id", required=True)
    parser.add_argument("--origin-pane-id", required=True)
    parser.add_argument("--ordinary-tab-id", required=True)
    parser.add_argument("--ordinary-pane-id", required=True)
    parser.add_argument("--ordinary-terminal-id", required=True)
    parser.add_argument("--fixture-record", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--withdrawn", type=Path)
    parser.add_argument("--failure", type=Path)
    parser.add_argument("--complete", type=Path)
    parser.add_argument("--label", required=True)
    parser.add_argument("--release-marker", type=Path)
    args = parser.parse_args()
    args.capture = args.capture.resolve()
    if not args.capture.is_absolute() or not args.capture.is_dir():
        parser.error("capture must be an existing absolute directory")
    for name in ("fixture_record", "baseline", "withdrawn", "failure", "complete", "release_marker"):
        value = getattr(args, name)
        if value is not None:
            path = Path(value)
            if not path.is_absolute():
                parser.error(f"{name} must be absolute")
    baseline = read_json(args.baseline) if args.baseline else None
    withdrawn = read_json(args.withdrawn) if args.withdrawn else None
    failure = read_json(args.failure) if args.failure else None
    complete = read_json(args.complete) if args.complete else None
    if args.command == "wait-withdrawn" and not isinstance(baseline, dict):
        parser.error("wait-withdrawn requires readable --baseline observer gate JSON")
    if args.command == "wait-failure" and not (isinstance(baseline, dict) and isinstance(withdrawn, dict)):
        parser.error("wait-failure requires readable --baseline and --withdrawn")
    if args.command == "wait-complete" and not (isinstance(baseline, dict) and isinstance(withdrawn, dict) and isinstance(failure, dict)):
        parser.error("wait-complete requires readable baseline, withdrawn and failure JSON")
    if args.command == "wait-post-window" and not (isinstance(baseline, dict) and isinstance(complete, dict)):
        parser.error("wait-post-window requires readable baseline and complete JSON")

    deadline = time.monotonic() + 30.0
    index = 0
    last: dict[str, Any] | None = None
    first_stable_ns: int | None = None
    first_stable_mono: float | None = None
    while True:
        index += 1
        try:
            state = gather_state(args)
            if args.command == "wait-gate":
                assessment = checks_gate_ready(state, args)
                output = emit_common(args, state, {"assessment": assessment, **assessment})
                last = output
                if assessment.get("settled"):
                    target = {
                        "run_id": assessment.get("run_id"),
                        "origin_tab_id": args.origin_tab_id,
                        "workspace_id": args.workspace_id,
                        "tab_id": assessment.get("backing_tab"),
                        "pane_id": assessment.get("backing_pane"),
                        "terminal_id": assessment.get("backing_terminal"),
                        "supervisor": assessment.get("supervisor"),
                        "time_ns": time.time_ns(),
                    }
                    write_json(args.capture / "proxy-target-pane.json", target)
                    break
            elif args.command == "wait-withdrawn":
                assessment = checks_withdrawn(state, baseline, args)
                output = emit_common(args, state, {"assessment": assessment, **assessment})
                last = output
                if assessment.get("settled"):
                    if args.release_marker:
                        marker_time_ns = time.time_ns()
                        args.release_marker.write_text(f"{marker_time_ns}\n", encoding="utf-8")
                        assessment = {**assessment, "release_marker_written_ns": marker_time_ns}
                        last = emit_common(args, state, {"assessment": assessment, **assessment})
                    break
            elif args.command == "wait-failure":
                assessment = checks_failure(state, baseline, withdrawn, args)
                output = emit_common(args, state, {"assessment": assessment, **assessment})
                last = output
                write_json(args.capture / f"observer-failure-{index:03d}.json" if False else args.capture / f"observer-{args.label}-{index:03d}.json", output)
                if assessment.get("settled"):
                    now_mono = time.monotonic()
                    if first_stable_mono is None:
                        first_stable_mono = now_mono
                        first_stable_ns = state.get("time_ns")
                    elif now_mono - first_stable_mono >= 1.0 and state.get("time_ns", 0) >= (first_stable_ns or 0) + 1_000_000_000:
                        assessment = {**assessment, "stable_window_ns": state.get("time_ns", 0) - (first_stable_ns or 0), "stable_window_monotonic": now_mono - first_stable_mono}
                        if args.release_marker:
                            marker_time_ns = time.time_ns()
                            args.release_marker.write_text(f"{marker_time_ns}\n", encoding="utf-8")
                            assessment = {**assessment, "release_marker_written_ns": marker_time_ns}
                        last = emit_common(args, state, {"assessment": assessment, **assessment})
                        break
                else:
                    first_stable_mono = first_stable_ns = None
            elif args.command == "wait-complete":
                assessment = checks_complete(state, baseline, args)
                output = emit_common(args, state, {"assessment": assessment, **assessment})
                last = output
                if assessment.get("settled"):
                    break
            else:  # wait-post-window
                assessment = checks_post_window(state, complete, args)
                output = emit_common(args, state, {"assessment": assessment, **assessment})
                last = output
                write_json(args.capture / f"observer-{args.label}-{index:03d}.json", output)
                if assessment.get("settled"):
                    now_mono = time.monotonic()
                    if first_stable_mono is None:
                        first_stable_mono = now_mono
                        first_stable_ns = complete.get("time_ns")
                    elif state.get("time_ns", 0) >= (first_stable_ns or 0) + 1_000_000_000 and now_mono - first_stable_mono >= 1.0:
                        assessment = {**assessment, "stable_window_ns": state.get("time_ns", 0) - (first_stable_ns or 0)}
                        last = emit_common(args, state, {"assessment": assessment, **assessment})
                        break
                else:
                    first_stable_mono = first_stable_ns = None
        except (OSError, ValueError, KeyError) as error:
            last = {"command": args.command, "label": args.label, "time": time.time(),
                    "time_ns": time.time_ns(), "settled": False, "observer_error": str(error)}
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    if last is None:
        last = {"command": args.command, "label": args.label, "time": time.time(),
                "time_ns": time.time_ns(), "settled": False, "observer_error": "no observation gathered"}
    path = args.capture / f"observer-{args.label}.json"
    write_json(path, last)
    print(json.dumps({"output": str(path), "settled": bool(last.get("settled")), "polls": index}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
