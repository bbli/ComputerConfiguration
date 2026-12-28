#!/usr/bin/env python3
"""Passive public-API/private-state/procfs/event observer for CLEAN-STOP-INCOMPLETE.

It reads the owned named Herdr session, public API, owned hp state, fixture
records, fault-gate records and /proc. It records observations rather than
asserting product behavior. The only mutations it performs are the two
explicit public focus requests required by the case (ordinary L baseline and
backing P selection); it never signals or edits product state.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import threading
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


def snapshot_state_of(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    result = payload.get("result")
    if isinstance(result, dict) and isinstance(result.get("snapshot"), dict):
        return result["snapshot"]
    if isinstance(payload.get("snapshot"), dict):
        return payload["snapshot"]
    if "focused_pane_id" in payload or "panes" in payload:
        return payload
    return {}


def pane_keys(state: dict[str, Any]) -> set[tuple[Any, ...]]:
    return {
        (p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
        for p in (state.get("panes_global") or [])
    }


def tab_keys(state: dict[str, Any]) -> set[tuple[Any, ...]]:
    return {
        (tab.get("tab_id"), wid, tab.get("label"))
        for wid, tabs in (state.get("tabs_by_workspace") or {}).items()
        for tab in (tabs or [])
    }


def tab_ids(state: dict[str, Any], workspace_id: str) -> set[Any]:
    return {tab.get("tab_id") for tab in ((state.get("tabs_by_workspace") or {}).get(workspace_id) or [])}


def select_run(state: dict[str, Any], origin_tab: str) -> tuple[str | None, dict[str, Any] | None]:
    matches = [
        (run_id, entry) for run_id, entry in (state.get("runs") or {}).items()
        if (entry.get("run") or {}).get("origin_tab_id") == origin_tab
    ]
    if len(matches) != 1:
        return None, None
    return matches[0]


def process_tree_for(root_pid: int | None,
                     all_records: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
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


def run_files(run_dir: Path) -> tuple[dict[str, Any], dict[str, int]]:
    files: dict[str, Any] = {}
    mtimes: dict[str, int] = {}
    for name in RUN_FILES:
        path = run_dir / name
        if path.exists():
            try:
                mtimes[name] = path.stat().st_mtime_ns
            except OSError:
                pass
            files[name] = read_json(path, {"unreadable": True})
    return files, mtimes


def read_status(path: Path) -> dict[str, Any]:
    content = read_json(path) if path.exists() else None
    mtime_ns = None
    if path.exists():
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = None
    time_ns = None
    if isinstance(content, dict) and isinstance(content.get("time"), (int, float)):
        time_ns = int(float(content["time"]) * 1_000_000_000)
    return {
        "path": str(path),
        "exists": path.exists(),
        "content": content,
        "mtime_ns": mtime_ns,
        "time_ns": time_ns,
    }


def fault_bundle(fault_dir: Path | None) -> dict[str, Any]:
    if not fault_dir:
        return {"dir": None, "activation": None, "signal_attempts": None}
    activation = read_json(fault_dir / "activation.json")
    attempts = read_json(fault_dir / "signal-attempts.json")
    return {
        "dir": str(fault_dir),
        "activation": activation,
        "signal_attempts": attempts,
        "activation_exists": activation is not None,
        "attempts_exists": attempts is not None,
    }


def fixture_bundle(record_path: Path | None) -> dict[str, Any]:
    if not record_path:
        return {"record_path": None, "record": None, "identity": None, "process": None}
    record = read_json(record_path)
    identity = None
    if isinstance(record, dict) and record.get("pid") and record.get("start") is not None:
        identity = {"pid": record.get("pid"), "start": record.get("start")}
    process = exact_record((identity or {}).get("pid"), (identity or {}).get("start")) if identity else None
    return {
        "record_path": str(record_path),
        "record": record,
        "identity": identity,
        "process": process,
    }


def gather_state(args: argparse.Namespace) -> dict[str, Any]:
    reader = HerdrReader(args.session)
    reader.load_session()
    entry = reader.session_entry or {}
    socket_path = reader.socket_path
    root = state_root_for(socket_path)
    panes_payload = reader.safe("pane.list", "pane.list", {})
    panes_global = panes_payload.get("panes", []) if isinstance(panes_payload, dict) else []
    workspace_ids = {args.workspace_id} if getattr(args, "workspace_id", None) else set()
    for pane in panes_global:
        if pane.get("workspace_id"):
            workspace_ids.add(pane["workspace_id"])
    tabs_by_workspace: dict[str, Any] = {}
    for workspace_id in sorted(workspace_ids):
        payload = reader.safe(f"tab.list:{workspace_id}", "tab.list", {"workspace_id": workspace_id})
        tabs_by_workspace[workspace_id] = payload.get("tabs", []) if isinstance(payload, dict) else None
    snapshot_raw = reader.snapshot_cli()
    snapshot_state = snapshot_state_of(snapshot_raw)

    helper_file = read_json(root / "helper.json") if root else None
    helper_identity = helper_file.get("process") if isinstance(helper_file, dict) else None
    helper_record = exact_record((helper_identity or {}).get("pid"), (helper_identity or {}).get("start"))
    counter = read_json(root / "counter.json") if root else None
    associations = read_json(root / "associations.json") if root else None
    reconcile_status = read_status(root / "reconcile-status.json") if root else {"exists": False}
    focus_status = read_status(root / "focus-status.json") if root else {"exists": False}
    all_records = all_processes()

    run_dirs: list[str] = []
    runs: dict[str, Any] = {}
    if root and (root / "runs").is_dir():
        run_dirs = sorted(item.name for item in (root / "runs").iterdir() if item.is_dir())
        for run_dir in sorted((root / "runs").iterdir()):
            if not run_dir.is_dir():
                continue
            files, mtimes = run_files(run_dir)
            run = files.get("run.json") if isinstance(files.get("run.json"), dict) else {}
            ready = files.get("ready.json") if isinstance(files.get("ready.json"), dict) else {}
            admission = files.get("admission.json") if isinstance(files.get("admission.json"), dict) else {}
            supervisor_doc = files.get("supervisor.json") if isinstance(files.get("supervisor.json"), dict) else {}
            controller_doc = files.get("controller.json") if isinstance(files.get("controller.json"), dict) else None
            supervisor_identity = ready.get("supervisor") or admission.get("supervisor") or supervisor_doc
            child_identity = ready.get("child") or admission.get("child")
            controller_identity = controller_doc.get("process") if isinstance(controller_doc, dict) else None
            supervisor_record = exact_record((supervisor_identity or {}).get("pid"), (supervisor_identity or {}).get("start"))
            child_record = exact_record((child_identity or {}).get("pid"), (child_identity or {}).get("start"))
            controller_record = exact_record((controller_identity or {}).get("pid"), (controller_identity or {}).get("start"))
            pane_id = run.get("pane_id")
            pane_get = reader.safe(f"pane.get:{run_dir.name}", "pane.get", {"pane_id": pane_id}) if pane_id else None
            process_get = reader.safe(f"pane.process_info:{run_dir.name}", "pane.process_info", {"pane_id": pane_id}) if pane_id else None
            layout_get = reader.safe(f"layout.export:{run_dir.name}", "layout.export", {"pane_id": pane_id}) if pane_id else None
            pane = (pane_get or {}).get("pane") if isinstance(pane_get, dict) else None
            process_info = (process_get or {}).get("process_info") if isinstance(process_get, dict) else None
            layout = (layout_get or {}).get("layout") if isinstance(layout_get, dict) else None
            leaf_command = _leaf_command(layout, pane_id) if layout and pane_id else None
            dedicated_checks = {
                "pane_present": isinstance(pane, dict),
                "pane_terminal_matches": bool(pane and run.get("terminal_id") and pane.get("terminal_id") == run.get("terminal_id")),
                "pane_tab_matches": bool(pane and run.get("tab_id") and pane.get("tab_id") == run.get("tab_id")),
                "pane_workspace_matches": bool(pane and run.get("workspace_id") and pane.get("workspace_id") == run.get("workspace_id")),
                "supervisor_identity_present": bool(supervisor_identity),
                "supervisor_live_non_zombie": live(supervisor_record),
                "child_identity_present": bool(child_identity),
                "child_live_non_zombie": live(child_record),
                "shell_pid_matches_supervisor": bool(process_info and supervisor_identity and process_info.get("shell_pid") == supervisor_identity.get("pid")),
                "command_matches": bool(run.get("command") is not None and leaf_command == run.get("command")),
                "ready_child_matches_admission": bool(ready.get("child") is not None and ready.get("child") == admission.get("child")),
            }
            run_tabs = tabs_by_workspace.get(run.get("workspace_id")) or []
            run_tab = next((tab for tab in run_tabs if isinstance(tab, dict) and tab.get("tab_id") == run.get("tab_id")), None)
            runs[run_dir.name] = {
                "dir": str(run_dir),
                "run": run,
                "files": files,
                "file_mtimes_ns": mtimes,
                "pane": pane,
                "pane_error": reader.api_errors.get(f"pane.get:{run_dir.name}"),
                "process_info": process_info,
                "layout": layout,
                "leaf_command": leaf_command,
                "tab": run_tab,
                "controller_present": controller_doc is not None,
                "controller_doc": controller_doc,
                "controller_identity": controller_identity,
                "controller_record": controller_record,
                "child_identity": child_identity,
                "child_record": child_record,
                "supervisor_identity": supervisor_identity,
                "supervisor_record": supervisor_record,
                "dedicated_checks": dedicated_checks,
                "dedicated_ok": all(dedicated_checks.values()),
            }

    hp_bin = str(Path(__file__).resolve().parents[2] / ".local" / "bin" / "hp")
    owned = {"helper": [], "supervisor": [], "client": [], "control": [], "other": []}
    for pid, record in sorted(all_records.items()):
        cmdline = record.get("cmdline") or []
        cmdtext = " ".join(cmdline)
        socket_match = uses_socket(pid, socket_path)
        if "_helper" in cmdline and (socket_path in cmdtext or socket_match):
            owned["helper"].append(record)
        elif "_supervise" in cmdline and root is not None and str(root) in cmdtext:
            owned["supervisor"].append(record)
        elif socket_match and hp_bin in cmdtext and "_helper" not in cmdline and "_supervise" not in cmdline:
            owned["client"].append(record)
        elif socket_match and any(word in cmdline for word in ("terminal", "session", "control")):
            owned["control"].append(record)

    origin: dict[str, Any] = {
        "tab_id": getattr(args, "origin_tab_id", None),
        "pane_id": getattr(args, "origin_pane_id", None),
        "pane": None,
        "process_info": None,
        "layout": None,
        "rendered_text": None,
        "process_tree": [],
        "nvim_candidates": [],
        "client_candidates": [],
        "control_candidates": [],
    }
    if getattr(args, "origin_pane_id", None):
        result = reader.safe("origin.pane.get", "pane.get", {"pane_id": args.origin_pane_id})
        origin["pane"] = (result or {}).get("pane") if isinstance(result, dict) else None
        result = reader.safe("origin.pane.process_info", "pane.process_info", {"pane_id": args.origin_pane_id})
        origin["process_info"] = (result or {}).get("process_info") if isinstance(result, dict) else None
        result = reader.safe("origin.layout.export", "layout.export", {"pane_id": args.origin_pane_id})
        origin["layout"] = (result or {}).get("layout") if isinstance(result, dict) else None
        result = reader.safe("origin.pane.read", "pane.read", {
            "pane_id": args.origin_pane_id, "source": "visible", "format": "text", "strip_ansi": True,
        })
        if isinstance(result, dict):
            origin["rendered_text"] = (result.get("read") or {}).get("text")
        shell_pid = (origin["process_info"] or {}).get("shell_pid")
        origin["process_tree"] = process_tree_for(shell_pid, all_records)
        tree = origin["process_tree"]
        origin["nvim_candidates"] = [
            record for record in tree
            if "nvim" in str(record.get("comm", "")).lower()
            or any("nvim" in Path(part).name for part in (record.get("cmdline") or [])[:2])
        ]
        origin["client_candidates"] = [
            record for record in tree
            if hp_bin in " ".join(record.get("cmdline") or [])
            and "_helper" not in (record.get("cmdline") or [])
            and "_supervise" not in (record.get("cmdline") or [])
        ]
        origin["control_candidates"] = [
            record for record in tree
            if any(word in (record.get("cmdline") or []) for word in ("terminal", "session", "control"))
        ]

    ordinary: dict[str, Any] = {"tab": None, "panes": [], "process_info": None, "shell_record": None}
    ordinary_tab_id = getattr(args, "ordinary_tab_id", None)
    if ordinary_tab_id:
        for tabs in tabs_by_workspace.values():
            if isinstance(tabs, list):
                found = next((item for item in tabs if isinstance(item, dict) and item.get("tab_id") == ordinary_tab_id), None)
                if found:
                    ordinary["tab"] = found
                    break
        ordinary["panes"] = [pane for pane in panes_global if pane.get("tab_id") == ordinary_tab_id]
        if ordinary["panes"]:
            ordinary_pane_id = ordinary["panes"][0].get("pane_id")
            result = reader.safe("ordinary.pane.process_info", "pane.process_info", {"pane_id": ordinary_pane_id})
            ordinary["process_info"] = (result or {}).get("process_info") if isinstance(result, dict) else None
            shell_pid = (ordinary["process_info"] or {}).get("shell_pid")
            ordinary["shell_record"] = proc_record(shell_pid) if shell_pid else None

    fixture = fixture_bundle(Path(args.fixture_record).absolute() if getattr(args, "fixture_record", None) else None)
    fault_dir = Path(args.fault_dir).absolute() if getattr(args, "fault_dir", None) else None
    fault = fault_bundle(fault_dir)

    close_start_ns = None
    close_file = Path(args.capture).resolve() / "native-close-start.ns"
    if close_file.exists():
        try:
            close_start_ns = int(close_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            close_start_ns = None

    return {
        "time": time.time(),
        "time_ns": time.time_ns(),
        "label": args.label,
        "session_name": args.session,
        "session_entry": entry,
        "socket_path": socket_path,
        "session_dir": reader.session_dir,
        "state_root": str(root) if root else None,
        "snapshot": snapshot_raw,
        "snapshot_state": snapshot_state,
        "api_errors": reader.api_errors,
        "panes_global": panes_global,
        "tabs_by_workspace": tabs_by_workspace,
        "origin": origin,
        "ordinary": ordinary,
        "helper": {
            "file": helper_file,
            "identity": helper_identity,
            "record": helper_record,
            "live_non_zombie": live(helper_record),
        },
        "runs": runs,
        "run_dirs": run_dirs,
        "counter": counter,
        "associations": associations,
        "reconcile_status": reconcile_status,
        "focus_status": focus_status,
        "owned_processes": owned,
        "fixture": fixture,
        "fault": fault,
        "native_close_start_ns": close_start_ns,
        "requested_origin_tab_id": getattr(args, "origin_tab_id", None),
        "requested_origin_pane_id": getattr(args, "origin_pane_id", None),
        "requested_plane": getattr(args, "plane", None),
    }


def _origin_pane_ok(origin: dict[str, Any], args: argparse.Namespace) -> bool:
    pane = origin.get("pane")
    return bool(isinstance(pane, dict)
                and pane.get("pane_id") == args.origin_pane_id
                and pane.get("tab_id") == args.origin_tab_id
                and (not args.workspace_id or pane.get("workspace_id") == args.workspace_id)
                and pane.get("terminal_id"))


def _ordinary_ok(state: dict[str, Any], baseline: dict[str, Any]) -> bool:
    ordinary_tab = (baseline.get("ordinary") or {}).get("tab") or {}
    ordinary_panes = (baseline.get("ordinary") or {}).get("panes") or []
    if not isinstance(ordinary_tab, dict) or not ordinary_tab.get("tab_id") or not ordinary_panes:
        return False
    requested = baseline.get("ordinary_request_ids") or {}
    tab_id = requested.get("tab_id") or ordinary_tab.get("tab_id")
    pane_id = requested.get("pane_id") or ordinary_panes[0].get("pane_id")
    terminal_id = requested.get("terminal_id") or ordinary_panes[0].get("terminal_id")
    current_tab = None
    for tabs in (state.get("tabs_by_workspace") or {}).values():
        if isinstance(tabs, list):
            found = next((tab for tab in tabs if isinstance(tab, dict) and tab.get("tab_id") == tab_id), None)
            if found:
                current_tab = found
                break
    if not isinstance(current_tab, dict) or current_tab.get("tab_id") != tab_id:
        return False
    current_panes = [pane for pane in (state.get("panes_global") or []) if pane.get("tab_id") == tab_id]
    if not any(pane.get("pane_id") == pane_id and pane.get("terminal_id") == terminal_id for pane in current_panes):
        return False
    return True


def _evaluate_precondition(state: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []

    def check(name: str, value: Any, reason: str | None = None) -> None:
        checks[name] = bool(value)
        if not value:
            reasons.append(reason or name)

    session = state.get("session_entry") or {}
    check("session_running_socket", session.get("running") is True and bool(state.get("socket_path")))
    check("state_root_present", bool(state.get("state_root")))
    check("snapshot_valid", bool(state.get("snapshot_state"))
          and not (state.get("snapshot") or {}).get("error_status"))
    check("snapshot_focus_origin", (state.get("snapshot_state") or {}).get("focused_pane_id") == args.origin_pane_id)
    helper = state.get("helper") or {}
    check("helper_live_exact", live(helper.get("record")) and exact(helper.get("record"), helper.get("identity")))
    check("origin_pane_identity", _origin_pane_ok(state.get("origin") or {}, args))
    check("origin_rendered_terminal_mode", "-- TERMINAL --" in (state.get("origin") or {}).get("rendered_text", ""))
    origin_foreground = ((state.get("origin") or {}).get("process_info") or {}).get("foreground_processes") or []
    check("origin_foreground_nvim", any(
        "nvim" in str(item.get("name", "")).lower()
        or any("nvim" in Path(str(part)).name for part in (item.get("argv") or []))
        for item in origin_foreground
    ))
    for role in ("nvim_candidates", "client_candidates", "control_candidates"):
        candidates = [record for record in ((state.get("origin") or {}).get(role) or []) if live(record)]
        check(f"origin_{role}_live", bool(candidates))
    run_id, entry = select_run(state, args.origin_tab_id)
    check("exactly_one_origin_run", bool(run_id and isinstance(entry, dict)))
    if not (run_id and isinstance(entry, dict)):
        return {"settled": False, "checks": checks, "reasons": reasons}
    run = entry.get("run") or {}
    files = entry.get("files") or {}
    workspace = args.workspace_id
    origin_pane = (state.get("origin") or {}).get("pane") or {}
    origin_terminal = origin_pane.get("terminal_id")
    backing_b, backing_p, backing_t = run.get("tab_id"), run.get("pane_id"), run.get("terminal_id")
    check("run_identity_fields",
          run.get("id") == run_id and run.get("origin_tab_id") == args.origin_tab_id
          and run.get("workspace_id") == workspace and backing_b and backing_p and backing_t,
          "run identity fields incomplete")
    check("origin_hosts_contains_origin_terminal",
          isinstance(run.get("origin_hosts"), list) and origin_terminal in run["origin_hosts"],
          "run.origin_hosts missing origin terminal")
    check("run_dirs_exactly_one", set(state.get("run_dirs") or []) == {run_id})
    check("dedicated_ok", entry.get("dedicated_ok") is True)
    ready = files.get("ready.json") or {}
    admission = files.get("admission.json") or {}
    supervisor_identity = entry.get("supervisor_identity") or {}
    child_identity = entry.get("child_identity") or {}
    check("ready_admission_agree",
          ready.get("run_id") == run_id and admission.get("run_id") == run_id
          and ready.get("child") == admission.get("child") == child_identity
          and ready.get("supervisor") == admission.get("supervisor") == supervisor_identity,
          "ready.json/admission.json identity disagreement")
    check("supervisor_live_exact", live(entry.get("supervisor_record")) and exact(entry.get("supervisor_record"), supervisor_identity))
    check("child_live_exact", live(entry.get("child_record")) and exact(entry.get("child_record"), child_identity))
    check("pane_shell_supervisor", (entry.get("process_info") or {}).get("shell_pid") == supervisor_identity.get("pid"))
    check("leaf_command_matches", (entry.get("leaf_command") == run.get("command")))
    controller_doc = entry.get("controller_doc") or {}
    controller_identity = entry.get("controller_identity") or {}
    check("controller_live_exact",
          live(entry.get("controller_record")) and exact(entry.get("controller_record"), controller_identity)
          and controller_doc.get("pane_id") == args.origin_pane_id
          and controller_doc.get("terminal_id") == origin_terminal,
          "controller identity/host mismatch")
    for absent in ("result.json", "failure.json", "withdrawn.json", "retirement.json",
                   "stop.json", "stop-result.json", "retirement-status.json", "replacement.json"):
        check(f"preclose_{absent}_absent", absent not in files, f"unexpected pre-close {absent}")

    fixture = state.get("fixture") or {}
    fixture_record = fixture.get("record") or {}
    fixture_identity = fixture.get("identity") or {}
    check("fixture_matches_child",
          bool(fixture_identity) and fixture_identity == child_identity
          and fixture_record.get("pid") == child_identity.get("pid")
          and str(fixture_record.get("start")) == str(child_identity.get("start")),
          "fixture record does not match admitted child")
    check("fixture_process_live", live(fixture.get("process")) and exact(fixture.get("process"), fixture_identity))
    check("fixture_tty", fixture_record.get("stdin_isatty") is True
          and fixture_record.get("stdout_isatty") is True and fixture_record.get("stderr_isatty") is True)

    fault = state.get("fault") or {}
    activation = fault.get("activation") or {}
    activation_identity = {"pid": activation.get("pid"), "start": activation.get("start")} if isinstance(activation, dict) else {}
    check("fault_activation_matches_supervisor",
          activation.get("phase") == "active"
          and activation.get("signal_pidfd_send_signal_replaced") is True
          and exact({"pid": activation_identity.get("pid"), "start": activation_identity.get("start"), "state": "R"}, supervisor_identity)
          and str(Path(activation.get("run_path") or "").resolve()) == str(Path(entry.get("dir") or "").resolve()),
          "fault activation identity/run path mismatch")
    attempts = fault.get("signal_attempts")
    pre_attempts = (attempts or {}).get("attempts") if isinstance(attempts, dict) else None
    check("fault_no_preclose_attempts", not pre_attempts, "signal attempts existed before close")

    tabs_w = (state.get("tabs_by_workspace") or {}).get(workspace)
    check("tabs_readable", isinstance(tabs_w, list))
    tabs_w = tabs_w if isinstance(tabs_w, list) else []
    tab_ids = {tab.get("tab_id") for tab in tabs_w}
    check("workspace_tabs_origin_backing_ordinary",
          tab_ids == {args.origin_tab_id, backing_b, (state.get("ordinary") or {}).get("tab", {}).get("tab_id")},
          "workspace must contain exactly origin, backing, ordinary tabs")
    ordinary_tab = (state.get("ordinary") or {}).get("tab") or {}
    ordinary_panes = (state.get("ordinary") or {}).get("panes") or []
    universe = state.get("panes_global") or []
    requested_ordinary = getattr(args, "ordinary_pane_id", None)
    ordinary_pane = next((p for p in universe if p.get("pane_id") == requested_ordinary), None)
    if ordinary_pane is None and ordinary_panes:
        ordinary_pane = ordinary_panes[0]
    check("ordinary_tab_exists",
          ordinary_tab.get("tab_id") not in {None, args.origin_tab_id, backing_b}
          and ordinary_tab.get("workspace_id") == workspace
          and ordinary_pane is not None
          and ordinary_pane.get("tab_id") == ordinary_tab.get("tab_id")
          and ordinary_pane.get("terminal_id") not in {None, origin_terminal, backing_t},
          "ordinary sibling tab/pane/terminal incomplete")
    check("backing_contains_only_pane",
          {p.get("pane_id") for p in universe if p.get("tab_id") == backing_b} == {backing_p}
          and any(p.get("pane_id") == backing_p and p.get("terminal_id") == backing_t
                  and p.get("tab_id") == backing_b and p.get("workspace_id") == workspace for p in universe),
          "backing pane set/identity mismatch")
    check("workspace_pane_set",
          {(p.get("pane_id"), p.get("tab_id")) for p in universe if p.get("workspace_id") == workspace}
          == {(args.origin_pane_id, args.origin_tab_id), (backing_p, backing_b),
              (ordinary_pane.get("pane_id") if ordinary_pane else None, ordinary_tab.get("tab_id"))},
          "workspace pane set differs from origin/backing/ordinary")
    check("ordinary_live", (state.get("ordinary") or {}).get("tab") is not None
          and live((state.get("ordinary") or {}).get("shell_record"))
          and (state.get("ordinary") or {}).get("process_info") is not None)

    settled = all(checks.values())
    return {"settled": settled, "checks": checks, "reasons": reasons,
            "run_id": run_id, "workspace_id": workspace}


def _stop_evaluation(state: dict[str, Any], baseline: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []

    def check(name: str, value: Any, reason: str | None = None) -> None:
        checks[name] = bool(value)
        if not value:
            reasons.append(reason or name)

    run_id, base_entry = select_run(baseline, baseline.get("requested_origin_tab_id"))
    if not run_id or not isinstance(base_entry, dict):
        return {"settled": True, "positive_complete": False, "contradiction_observed": True,
                "checks": {"baseline_one_origin_run": False}, "reasons": ["baseline must identify exactly one origin run"]}
    base_run = base_entry.get("run") or {}
    base_files = base_entry.get("files") or {}
    ready = base_files.get("ready.json") or {}
    admission = base_files.get("admission.json") or {}
    child = ready.get("child") or admission.get("child")
    supervisor = ready.get("supervisor") or admission.get("supervisor") or base_files.get("supervisor.json") or {}
    workspace = base_run.get("workspace_id")
    origin_tab = base_run.get("origin_tab_id")
    origin_pane_id = baseline.get("requested_origin_pane_id")
    origin_terminal = ((baseline.get("origin") or {}).get("pane") or {}).get("terminal_id")
    backing_b, backing_p, backing_t = base_run.get("tab_id"), base_run.get("pane_id"), base_run.get("terminal_id")
    helper_identity = ((baseline.get("helper") or {}).get("identity"))
    close_start_ns = baseline.get("native_close_start_ns")
    close_file = Path(args.capture).resolve() / "native-close-start.ns"
    if close_file.exists():
        try:
            close_start_ns = int(close_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            pass

    api_errors = state.get("api_errors") or {}
    if "pane.list" in api_errors or f"tab.list:{workspace}" in api_errors:
        return {"settled": False, "positive_complete": False, "contradiction_observed": False,
                "checks": {"current_public_topology_readable": False},
                "reasons": ["current public pane.list/tab.list[W] unavailable"]}

    entry = (state.get("runs") or {}).get(run_id) or {}
    files = entry.get("files") or {}
    mtimes = entry.get("file_mtimes_ns") or {}
    stop = files.get("stop.json")
    stop_result = files.get("stop-result.json")
    retirement = files.get("retirement.json")
    status = files.get("retirement-status.json")
    panes = state.get("panes_global") or []
    tabs_w = (state.get("tabs_by_workspace") or {}).get(workspace)
    tabs_w = tabs_w if isinstance(tabs_w, list) else []
    tab_id_set = {tab.get("tab_id") for tab in tabs_w}

    check("origin_absent_no_relocation",
          not any(p.get("tab_id") == origin_tab or p.get("pane_id") == origin_pane_id
                  or p.get("terminal_id") == origin_terminal for p in panes)
          and origin_tab not in tab_id_set,
          "origin pane/tab still present or relocated")
    check("ordinary_sibling_preserved", _ordinary_ok(state, baseline),
          "ordinary sibling tab/pane/terminal not preserved")
    check("retirement_closed_classification",
          isinstance(retirement, dict) and retirement.get("run_id") == run_id
          and (retirement.get("evidence") or {}).get("classification") == "closed"
          and (retirement.get("evidence") or {}).get("origin_tab_id") == origin_tab
          and origin_terminal in ((retirement.get("evidence") or {}).get("host_terminals") or []),
          "retirement.json lacks closed classification for exact origin terminal")
    check("stop_request_for_run", isinstance(stop, dict) and stop.get("run_id") == run_id,
          "stop.json missing or wrong run")
    check("stop_result_incomplete_matches_child",
          isinstance(stop_result, dict) and stop_result.get("run_id") == run_id
          and stop_result.get("child") == child
          and stop_result.get("complete") is False
          and stop_result.get("original_reaped") is False
          and isinstance(stop_result.get("reason"), str) and bool(stop_result.get("reason").strip()),
          "stop-result.json is not an incomplete unreaped result for exact child")
    resources = status.get("resources") if isinstance(status, dict) else None
    expected_resources = {"workspace_id": workspace, "tab_id": backing_b,
                          "pane_id": backing_p, "terminal_id": backing_t}
    check("retirement_status_incomplete_stop",
          isinstance(status, dict) and status.get("run_id") == run_id
          and status.get("origin_tab_id") == origin_tab
          and status.get("stage") == "stop" and status.get("complete") is False
          and isinstance(status.get("reason"), str) and bool(status.get("reason").strip())
          and resources == expected_resources,
          "retirement-status.json is not incomplete stop with exact resources/reason")
    check("helper_live_exact",
          (state.get("helper") or {}).get("identity") == helper_identity
          and live((state.get("helper") or {}).get("record"))
          and exact((state.get("helper") or {}).get("record"), helper_identity),
          "helper exact identity not live")
    reconcile = state.get("reconcile_status") or {}
    reconcile_ok = isinstance(reconcile.get("content"), dict) and reconcile["content"].get("ok") is True
    reconcile_fresh = bool(reconcile_ok and (close_start_ns is None
                          or (reconcile.get("time_ns") is not None and reconcile["time_ns"] >= close_start_ns)))
    check("reconcile_healthy_fresh", reconcile_fresh,
          "helper reconcile-status not healthy/fresh after close")
    check("original_a_live_exact",
          live((state.get("fixture") or {}).get("process"))
          and exact((state.get("fixture") or {}).get("process"), child),
          "original fixture A exact identity not live")
    check("supervisor_s_live_exact",
          live(entry.get("supervisor_record")) and exact(entry.get("supervisor_record"), supervisor),
          "dedicated supervisor S exact identity not live")
    pane_current = entry.get("pane") or {}
    check("dedicated_pane_retained",
          isinstance(pane_current, dict) and pane_current.get("pane_id") == backing_p
          and pane_current.get("tab_id") == backing_b and pane_current.get("workspace_id") == workspace
          and pane_current.get("terminal_id") == backing_t,
          "dedicated backing pane identity/location not retained")
    check("dedicated_shell_supervisor", (entry.get("process_info") or {}).get("shell_pid") == supervisor.get("pid"),
          "backing shell process no longer matches supervisor")
    check("dedicated_command_matches", entry.get("leaf_command") == base_run.get("command"),
          "dedicated command changed")
    check("backing_tab_retained", backing_b in tab_id_set, "backing tab missing from W")
    check("no_completion_or_rollback_files",
          not any(name in files for name in ("result.json", "withdrawn.json", "failure.json", "replacement.json")),
          "unexpected result/withdrawn/failure/replacement file")
    check("stop_attempt_recorded_after_close",
          isinstance(stop_result, dict) and isinstance(mtimes.get("stop-result.json"), int)
          and (close_start_ns is None or mtimes["stop-result.json"] >= close_start_ns),
          "stop-result not written after close")

    fault = state.get("fault") or {}
    activation = fault.get("activation") or {}
    activation_identity = {"pid": activation.get("pid"), "start": activation.get("start"), "state": "R"} if isinstance(activation, dict) else {}
    check("fault_activation_still_exact",
          activation.get("phase") == "active"
          and exact(activation_identity, supervisor)
          and str(Path(activation.get("run_path") or "").resolve()) == str(Path(entry.get("dir") or "").resolve()),
          "fault activation no longer matches exact supervisor/run path")
    attempts_doc = fault.get("signal_attempts")
    attempts = attempts_doc.get("attempts") if isinstance(attempts_doc, dict) else []
    term_attempts = [
        attempt for attempt in (attempts or [])
        if isinstance(attempt, dict)
        and attempt.get("pid") == supervisor.get("pid")
        and str(attempt.get("start")) == str(supervisor.get("start"))
        and attempt.get("signal") == 15
        and attempt.get("delivered") is False
        and attempt.get("completion_emitted") is False
        and (close_start_ns is None or attempt.get("time_ns", 0) >= close_start_ns)
    ]
    check("fault_signal_attempt_by_exact_supervisor", bool(term_attempts),
          "no controlled SIGTERM attempt recorded by exact supervisor after close")

    contradiction = bool(
        (isinstance(stop_result, dict) and (stop_result.get("complete") is True
                                            or stop_result.get("original_reaped") is True))
        or (isinstance(status, dict) and status.get("complete") is True)
        or any(name in files for name in ("result.json", "withdrawn.json", "failure.json", "replacement.json"))
        or not (isinstance(pane_current, dict) and pane_current.get("pane_id") == backing_p)
        or backing_b not in tab_id_set
    )
    positive_complete = all(checks.values())
    return {
        "settled": positive_complete or contradiction,
        "positive_complete": positive_complete,
        "contradiction_observed": contradiction,
        "checks": checks,
        "reasons": reasons,
        "run_id": run_id,
        "workspace_id": workspace,
        "backing_tab_id": backing_b,
        "backing_pane_id": backing_p,
        "backing_terminal_id": backing_t,
        "child": child,
        "supervisor": supervisor,
        "helper": helper_identity,
        "ordinary": {
            "tab_id": ((baseline.get("ordinary") or {}).get("tab") or {}).get("tab_id"),
            "pane_id": (((baseline.get("ordinary") or {}).get("panes") or [{}])[0]).get("pane_id"),
            "terminal_id": (((baseline.get("ordinary") or {}).get("panes") or [{}])[0]).get("terminal_id"),
        },
    }


def _light_poll(reader: HerdrReader, session_entry: dict[str, Any], socket_path: str,
                state_root: Path | None, run_id: str, args: argparse.Namespace,
                helper_identity: dict[str, Any], supervisor_identity: dict[str, Any],
                child_identity: dict[str, Any], backing_pane_id: str) -> dict[str, Any]:
    snapshot_raw = reader.snapshot_cli()
    snapshot_state = snapshot_state_of(snapshot_raw)
    panes_payload = reader.safe("pane.list", "pane.list", {})
    panes = panes_payload.get("panes", []) if isinstance(panes_payload, dict) else []
    tabs_payload = reader.safe(f"tab.list:{args.workspace_id}", "tab.list", {"workspace_id": args.workspace_id})
    tabs_w = tabs_payload.get("tabs", []) if isinstance(tabs_payload, dict) else []
    helper_file = read_json(state_root / "helper.json") if state_root else None
    helper_record = exact_record((helper_identity or {}).get("pid"), (helper_identity or {}).get("start"))
    reconcile_status = read_status(state_root / "reconcile-status.json") if state_root else {"exists": False}
    focus_status = read_status(state_root / "focus-status.json") if state_root else {"exists": False}
    run_dir = state_root / "runs" / run_id if state_root else None
    files, mtimes = run_files(run_dir) if run_dir else ({}, {})
    pane_get = reader.safe("focus.pane.get", "pane.get", {"pane_id": backing_pane_id})
    process_get = reader.safe("focus.pane.process_info", "pane.process_info", {"pane_id": backing_pane_id})
    return {
        "time": time.time(),
        "time_ns": time.time_ns(),
        "snapshot": snapshot_raw,
        "snapshot_state": snapshot_state,
        "panes_global": panes,
        "tabs_by_workspace": {args.workspace_id: tabs_w},
        "pane": (pane_get or {}).get("pane") if isinstance(pane_get, dict) else None,
        "process_info": (process_get or {}).get("process_info") if isinstance(process_get, dict) else None,
        "helper": {
            "file": helper_file,
            "identity": helper_identity,
            "record": helper_record,
            "live_non_zombie": live(helper_record),
        },
        "reconcile_status": reconcile_status,
        "focus_status": focus_status,
        "files": files,
        "file_mtimes_ns": mtimes,
        "api_errors": reader.api_errors,
    }


class EventSubscription:
    def __init__(self, socket_path: str):
        self.socket_path = socket_path
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(8)
        self.socket.connect(socket_path)
        request = {
            "id": "stop-incomplete-observer-events",
            "method": "events.subscribe",
            "params": {"subscriptions": [
                {"type": "pane.focused"}, {"type": "pane.closed"},
                {"type": "pane.created"}, {"type": "tab.created"},
                {"type": "tab.closed"},
            ]},
        }
        self.socket.sendall(json.dumps(request).encode("utf-8") + b"\n")
        self.reader = self.socket.makefile("rb")
        ack_line = self.reader.readline(16 * 1024 * 1024)
        if not ack_line:
            raise RuntimeError("event subscription closed before ack")
        self.ack_raw = ack_line.decode("utf-8", "replace").strip()
        self.ack = json.loads(self.ack_raw)
        if not isinstance(self.ack, dict) or (self.ack.get("result") or {}).get("type") != "subscription_started":
            raise RuntimeError("event subscription ack invalid")
        self.socket.settimeout(None)
        self.events: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._read_loop, daemon=True)
        self.thread.start()

    def _read_loop(self) -> None:
        try:
            for line in self.reader:
                if self.stop_event.is_set():
                    break
                receive_ns = time.time_ns()
                raw = line.decode("utf-8", "replace").strip()
                if not raw:
                    continue
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = {"invalid_json": raw}
                with self.lock:
                    self.events.append({
                        "seq": len(self.events) + 1,
                        "receive_time_ns": receive_ns,
                        "raw": raw,
                        "parsed": parsed,
                    })
        except (OSError, ValueError):
            pass

    def snapshot(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.events)

    def close(self) -> None:
        self.stop_event.set()
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.socket.close()
        except OSError:
            pass
        try:
            self.reader.close()
        except OSError:
            pass
        self.thread.join(timeout=1.0)


def _event_name(entry: dict[str, Any]) -> Any:
    parsed = entry.get("parsed") or {}
    if not isinstance(parsed, dict):
        return None
    return parsed.get("event") or ((parsed.get("data") or {}).get("type") if isinstance(parsed.get("data"), dict) else None)


def _event_data(entry: dict[str, Any]) -> dict[str, Any]:
    parsed = entry.get("parsed") or {}
    data = parsed.get("data") if isinstance(parsed, dict) else None
    return data if isinstance(data, dict) else {}


def _rpc_request(reader: HerdrReader, request_id: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": request_id,
        "method": method,
        "params": params,
        "time_ns": time.time_ns(),
        "response": None,
        "error": None,
    }
    try:
        out["response"] = reader.rpc(method, params)
    except Exception as error:  # ObserverError/OSError/ValueError
        out["error"] = f"{type(error).__name__}: {error}"
    out["response_time_ns"] = time.time_ns()
    return out


def _focus_evaluation(pre: dict[str, Any], stop: dict[str, Any], final: dict[str, Any],
                      baseline_focus: dict[str, Any], selection: dict[str, Any],
                      events_doc: dict[str, Any], reconcile_updates: list[dict[str, Any]],
                      focus_status_before_selection: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []

    def check(name: str, value: Any, reason: str | None = None) -> None:
        checks[name] = bool(value)
        if not value:
            reasons.append(reason or name)

    run_id, base_entry = select_run(stop, stop.get("requested_origin_tab_id"))
    if not run_id or not isinstance(base_entry, dict):
        return {"settled": True, "positive_complete": False, "contradiction_observed": True,
                "checks": {"baseline_stop_one_run": False}, "reasons": ["stop baseline lacks one origin run"]}
    base_run = base_entry.get("run") or {}
    workspace = base_run.get("workspace_id")
    origin_tab = base_run.get("origin_tab_id")
    origin_pane = stop.get("requested_origin_pane_id")
    origin_terminal = ((pre.get("origin") or {}).get("pane") or {}).get("terminal_id")
    backing_b, backing_p, backing_t = base_run.get("tab_id"), base_run.get("pane_id"), base_run.get("terminal_id")
    helper_identity = ((stop.get("helper") or {}).get("identity") or (pre.get("helper") or {}).get("identity"))
    ordinary = (pre.get("ordinary") or {})
    ordinary_tab = (ordinary.get("tab") or {})
    ordinary_panes = ordinary.get("panes") or []
    ordinary_pane = ordinary_panes[0] if ordinary_panes else {}
    ordinary_tab_id = ordinary_tab.get("tab_id")
    ordinary_pane_id = ordinary_pane.get("pane_id")
    ordinary_terminal = ordinary_pane.get("terminal_id")
    stop_panes = pane_keys(stop)
    stop_tabs = {tab.get("tab_id") for tab in ((stop.get("tabs_by_workspace") or {}).get(workspace) or [])}

    subscription = events_doc.get("subscription") or {}
    check("subscription_started", subscription.get("started") is True, "event subscription not started")
    check("baseline_request_method",
          baseline_focus.get("request", {}).get("method") == "pane.focus"
          and (baseline_focus.get("request", {}).get("params") or {}).get("pane_id") == ordinary_pane_id
          and baseline_focus.get("error") is None,
          "baseline focus request to ordinary L failed")
    baseline_event = baseline_focus.get("event")
    check("baseline_event_if_present_is_ordinary_focus",
          baseline_event is None
          or (isinstance(baseline_event, dict)
              and _event_name(baseline_event) == "pane_focused"
              and _event_data(baseline_event).get("pane_id") == ordinary_pane_id),
          "unexpected baseline focus event")
    check("baseline_snapshot_focus",
          (baseline_focus.get("snapshot_state") or {}).get("focused_pane_id") == ordinary_pane_id,
          "baseline focus did not settle on L")
    quiescence = baseline_focus.get("quiescence") or {}
    check("baseline_quiescent",
          quiescence.get("topology_stable") is True
          and quiescence.get("two_fresh_reconciles_after_baseline") is True
          and quiescence.get("focus_status_unchanged") is True,
          "baseline focus did not reach quiescent helper reconciliation")

    selection_requests = selection.get("requests") or []
    check("exactly_one_selection_request",
          len(selection_requests) == 1
          and selection_requests[0].get("method") == "pane.focus"
          and (selection_requests[0].get("params") or {}).get("pane_id") == backing_p,
          "selection must be exactly one pane.focus on P")
    sel_req = selection_requests[0] if selection_requests else {}
    check("selection_request_succeeded",
          sel_req.get("error") is None and sel_req.get("response") is not None,
          "selection pane.focus P request failed")
    selection_start = sel_req.get("time_ns")
    selection_event = selection.get("event")
    check("selection_pane_focused_event_observed",
          isinstance(selection_event, dict)
          and _event_name(selection_event) == "pane_focused"
          and _event_data(selection_event).get("pane_id") == backing_p
          and (selection_event.get("receive_time_ns", 0) >= (selection_start or 0)),
          "selection pane_focused event for P not observed after request")
    events = events_doc.get("events") or []
    post_selection = [e for e in events if selection_start is not None and e.get("receive_time_ns", 0) >= selection_start]
    focused_events = [e for e in post_selection if _event_name(e) == "pane_focused"]
    bad_focus = [e for e in focused_events if _event_data(e).get("pane_id") != backing_p]
    bad_kinds = [e for e in post_selection if _event_name(e) in ("pane.created", "pane.closed", "tab.created", "tab.closed")]
    check("no_other_pane_focus_event_during_selection", not bad_focus,
          "pane_focused event for a different pane occurred during selection")
    check("no_pane_tab_create_close_event_during_selection", not bad_kinds,
          "pane/tab created/closed event occurred during selection")
    check("selection_event_in_post_window", any(
        _event_name(e) == "pane_focused" and _event_data(e).get("pane_id") == backing_p for e in post_selection),
        "no P pane_focused event in completed selection window")

    final_snapshot = final.get("snapshot_state") or {}
    check("final_snapshot_focus_backing",
          final_snapshot.get("focused_pane_id") == backing_p
          and (final_snapshot.get("focused_tab_id") in (None, backing_b)),
          "fresh final snapshot does not show P focused")
    check("final_pane_identity_retained",
          any(p.get("pane_id") == backing_p and p.get("terminal_id") == backing_t
              and p.get("tab_id") == backing_b and p.get("workspace_id") == workspace
              for p in (final.get("panes_global") or [])),
          "backing pane P identity/location changed")
    check("topology_unchanged_from_stop",
          pane_keys(final) == stop_panes
          and {tab.get("tab_id") for tab in ((final.get("tabs_by_workspace") or {}).get(workspace) or [])} == stop_tabs,
          "workspace pane/tab topology changed during selection")
    check("ordinary_sibling_preserved",
          _ordinary_ok(final, pre),
          "ordinary L tab/pane/terminal not preserved")
    check("no_new_run_directory", set(final.get("run_dirs") or []) == set(stop.get("run_dirs") or []))
    check("counter_unchanged", final.get("counter") == stop.get("counter"))
    final_files = (((final.get("runs") or {}).get(run_id) or {}).get("files") or {})
    check("no_replacement_file", "replacement.json" not in final_files)
    check("no_completion_files",
          not any(name in final_files for name in ("result.json", "withdrawn.json", "failure.json")),
          "completion/withdrawal/failure file appeared during focus selection")
    final_status = final_files.get("retirement-status.json")
    stop_status = (((stop.get("runs") or {}).get(run_id) or {}).get("files") or {}).get("retirement-status.json") or {}
    check("retirement_still_incomplete_stop",
          isinstance(final_status, dict)
          and final_status.get("run_id") == run_id
          and final_status.get("origin_tab_id") == origin_tab
          and final_status.get("stage") == "stop" and final_status.get("complete") is False
          and isinstance(final_status.get("reason"), str) and bool(final_status.get("reason").strip())
          and final_status.get("resources") == stop_status.get("resources"),
          "retirement status no longer incomplete stop with same resources")
    check("helper_live_exact",
          (final.get("helper") or {}).get("identity") == helper_identity
          and live((final.get("helper") or {}).get("record"))
          and exact((final.get("helper") or {}).get("record"), helper_identity),
          "helper exact identity not live after focus selection")
    fresh_reconciles = [u for u in reconcile_updates
                        if u.get("ok") is True and selection_start is not None
                        and u.get("time_ns") is not None and u.get("time_ns") >= selection_start]
    distinct_reconciles = sorted({int(u["time_ns"]) for u in fresh_reconciles})
    check("two_fresh_healthy_reconciles_after_selection", len(distinct_reconciles) >= 2,
          "fewer than two distinct healthy reconcile-status updates after selection")
    final_reconcile = final.get("reconcile_status") or {}
    check("final_reconcile_healthy",
          isinstance(final_reconcile.get("content"), dict) and final_reconcile["content"].get("ok") is True,
          "final reconcile-status not healthy")
    before_fs = focus_status_before_selection
    after_fs = final.get("focus_status") or {}
    check("focus_status_unchanged_or_absent",
          (before_fs.get("exists") is False and after_fs.get("exists") is False)
          or (before_fs.get("exists") is True and after_fs.get("exists") is True
              and before_fs.get("mtime_ns") == after_fs.get("mtime_ns")
              and before_fs.get("content") == after_fs.get("content")),
          "focus-status.json changed during selection")
    check("no_focus_status_error",
          not (after_fs.get("exists") is True
               and isinstance(after_fs.get("content"), dict)
               and after_fs["content"].get("ok") is False),
          "focus-status.json reports an error after selection")

    contradiction = bool(bad_focus or bad_kinds
                         or (selection_start is not None
                             and (final_snapshot.get("focused_pane_id") not in (None, backing_p)
                                  or not live((final.get("helper") or {}).get("record")))))
    positive_complete = all(checks.values())
    return {
        "settled": positive_complete or contradiction,
        "positive_complete": positive_complete,
        "contradiction_observed": contradiction,
        "checks": checks,
        "reasons": reasons,
        "run_id": run_id,
        "workspace_id": workspace,
        "backing_tab_id": backing_b,
        "backing_pane_id": backing_p,
        "backing_terminal_id": backing_t,
        "ordinary_tab_id": ordinary_tab_id,
        "ordinary_pane_id": ordinary_pane_id,
        "ordinary_terminal_id": ordinary_terminal,
        "helper": helper_identity,
        "reconcile_updates_after_selection": fresh_reconciles,
        "distinct_reconcile_time_ns": distinct_reconciles,
        "selection_start_ns": selection_start,
        "focus_status_before_selection": before_fs,
        "focus_status_after_selection": after_fs,
        "stop_retirement_status": stop_status,
        "final_retirement_status": final_status,
    }


def run_focus(args: argparse.Namespace, pre: dict[str, Any], stop: dict[str, Any]) -> int:
    reader = HerdrReader(args.session)
    reader.load_session()
    socket_path = reader.socket_path
    root = state_root_for(socket_path)
    run_id, base_entry = select_run(stop, stop.get("requested_origin_tab_id"))
    if not run_id or not isinstance(base_entry, dict):
        raise SystemExit("stop baseline has no unique origin run")
    base_run = base_entry.get("run") or {}
    workspace = base_run.get("workspace_id")
    backing_p = base_run.get("pane_id")
    ordinary_tab = ((pre.get("ordinary") or {}).get("tab") or {})
    ordinary_panes = (pre.get("ordinary") or {}).get("panes") or []
    ordinary_pane_id = ordinary_panes[0].get("pane_id") if ordinary_panes else None
    if not ordinary_pane_id:
        raise SystemExit("pre-close baseline lacks ordinary pane")
    helper_identity = (pre.get("helper") or {}).get("identity")
    supervisor_identity = ((base_entry.get("files") or {}).get("ready.json") or {}).get("supervisor") or (base_entry.get("files") or {}).get("supervisor.json")
    child_identity = (((base_entry.get("files") or {}).get("ready.json") or {}).get("child")
                      or ((base_entry.get("files") or {}).get("admission.json") or {}).get("child"))

    subscription = EventSubscription(socket_path)
    subscription_info = {
        "started": True,
        "ack": subscription.ack,
        "ack_raw": subscription.ack_raw,
        "time_ns": time.time_ns(),
        "event_types": ["pane.focused", "pane.closed", "pane.created", "tab.created", "tab.closed"],
        "socket_path": socket_path,
    }
    events_doc = {
        "session_name": args.session,
        "subscription": subscription_info,
        "events": [],
    }
    baseline_focus: dict[str, Any] = {}
    selection: dict[str, Any] = {}
    try:
        # 1) Establish non-backing baseline focus on ordinary L and wait for
        # quiescent helper reconciliation before the selection interval.
        baseline_request = _rpc_request(reader, "observer-baseline-focus", "pane.focus", {"pane_id": ordinary_pane_id})
        baseline_start_ns = baseline_request["time_ns"]
        focus_status_before_baseline = read_status(root / "focus-status.json") if root else {"exists": False}
        baseline_polls = []
        baseline_reconcile_times: list[int] = []
        baseline_quiescent_since = None
        baseline_deadline = time.monotonic() + 30.0
        while True:
            poll = _light_poll(reader, reader.session_entry or {}, socket_path, root, run_id, args,
                               helper_identity, supervisor_identity, child_identity, backing_p)
            baseline_polls.append({
                "time_ns": poll["time_ns"],
                "snapshot_focus": (poll.get("snapshot_state") or {}).get("focused_pane_id"),
                "reconcile_status": poll.get("reconcile_status"),
                "focus_status": poll.get("focus_status"),
                "pane_keys": sorted(map(str, pane_keys(poll))),
                "tab_ids": sorted(map(str, tab_ids(poll, workspace))),
                "helper_live": live((poll.get("helper") or {}).get("record")),
            })
            rc = poll.get("reconcile_status") or {}
            if isinstance(rc.get("content"), dict) and rc["content"].get("ok") is True and rc.get("time_ns") is not None:
                if rc["time_ns"] >= baseline_start_ns and rc["time_ns"] not in baseline_reconcile_times:
                    baseline_reconcile_times.append(int(rc["time_ns"]))
            events = subscription.snapshot()
            baseline_event = next((e for e in events
                                   if e.get("receive_time_ns", 0) >= baseline_start_ns
                                   and _event_name(e) == "pane_focused"
                                   and _event_data(e).get("pane_id") == ordinary_pane_id), None)
            topology_stable = (len(baseline_polls) >= 2
                               and baseline_polls[-1]["pane_keys"] == baseline_polls[-2]["pane_keys"]
                               and baseline_polls[-1]["tab_ids"] == baseline_polls[-2]["tab_ids"])
            focus_now = (poll.get("snapshot_state") or {}).get("focused_pane_id")
            focus_status_now = poll.get("focus_status") or {"exists": False}
            focus_status_unchanged = (
                focus_status_before_baseline.get("exists") == focus_status_now.get("exists")
                and (focus_status_before_baseline.get("exists") is False
                     or (focus_status_before_baseline.get("mtime_ns") == focus_status_now.get("mtime_ns")
                         and focus_status_before_baseline.get("content") == focus_status_now.get("content")))
            )
            baseline_ready = bool(
                focus_now == ordinary_pane_id
                and len(set(baseline_reconcile_times)) >= 2 and topology_stable
                and focus_status_unchanged
            )
            if baseline_ready:
                if baseline_quiescent_since is None:
                    baseline_quiescent_since = time.monotonic()
                if time.monotonic() - baseline_quiescent_since >= 0.5:
                    break
            else:
                baseline_quiescent_since = None
            if time.monotonic() >= baseline_deadline:
                break
            time.sleep(0.25)
        baseline_final_poll = _light_poll(reader, reader.session_entry or {}, socket_path, root, run_id, args,
                                          helper_identity, supervisor_identity, child_identity, backing_p)
        baseline_focus = {
            "request": baseline_request,
            "response": baseline_request.get("response"),
            "error": baseline_request.get("error"),
            "event": next((e for e in subscription.snapshot()
                           if e.get("receive_time_ns", 0) >= baseline_start_ns
                           and _event_name(e) == "pane_focused"
                           and _event_data(e).get("pane_id") == ordinary_pane_id), None),
            "snapshot_state": baseline_final_poll.get("snapshot_state"),
            "time_ns": baseline_final_poll.get("time_ns"),
            "polls": baseline_polls,
            "focus_status_before": focus_status_before_baseline,
            "quiescence": {
                "topology_stable": bool(len(baseline_polls) >= 2
                                        and baseline_polls[-1]["pane_keys"] == baseline_polls[-2]["pane_keys"]
                                        and baseline_polls[-1]["tab_ids"] == baseline_polls[-2]["tab_ids"]),
                "two_fresh_reconciles_after_baseline": len(set(baseline_reconcile_times)) >= 2,
                "focus_status_unchanged": (
                    focus_status_before_baseline.get("exists") == (baseline_final_poll.get("focus_status") or {}).get("exists")
                    and (focus_status_before_baseline.get("exists") is False
                         or (focus_status_before_baseline.get("mtime_ns") == (baseline_final_poll.get("focus_status") or {}).get("mtime_ns")
                             and focus_status_before_baseline.get("content") == (baseline_final_poll.get("focus_status") or {}).get("content")))
                ),
                "two_reconcile_times_ns": sorted(set(baseline_reconcile_times)),
                "baseline_focus_event_observed": baseline_focus.get("event") is not None,
            },
        }

        # 2) Exactly one public selection request on backing P, with event and
        # completed quiescence window.
        focus_status_before_selection = read_status(root / "focus-status.json") if root else {"exists": False}
        selection_request = _rpc_request(reader, "observer-selection-focus", "pane.focus", {"pane_id": backing_p})
        selection_start_ns = selection_request["time_ns"]
        selection_requests = [selection_request]
        selection_deadline = time.monotonic() + 30.0
        post_polls = []
        reconcile_updates: list[dict[str, Any]] = []
        positive_since = None
        while True:
            poll = _light_poll(reader, reader.session_entry or {}, socket_path, root, run_id, args,
                               helper_identity, supervisor_identity, child_identity, backing_p)
            post_polls.append({
                "time_ns": poll["time_ns"],
                "snapshot_focus": (poll.get("snapshot_state") or {}).get("focused_pane_id"),
                "reconcile_status": poll.get("reconcile_status"),
                "focus_status": poll.get("focus_status"),
                "pane_keys": sorted(map(str, pane_keys(poll))),
                "tab_ids": sorted(map(str, tab_ids(poll, workspace))),
                "helper_live": live((poll.get("helper") or {}).get("record")),
                "files": poll.get("files"),
            })
            rc = poll.get("reconcile_status") or {}
            if isinstance(rc.get("content"), dict) and rc["content"].get("ok") is True and rc.get("time_ns") is not None:
                if rc["time_ns"] >= selection_start_ns and all(int(rc["time_ns"]) != int(u["time_ns"]) for u in reconcile_updates):
                    reconcile_updates.append({
                        "time_ns": int(rc["time_ns"]),
                        "ok": True,
                        "time": rc["content"].get("time"),
                        "observed_ns": poll["time_ns"],
                    })
            events = subscription.snapshot()
            post_events = [e for e in events if e.get("receive_time_ns", 0) >= selection_start_ns]
            sel_event = next((e for e in post_events
                              if _event_name(e) == "pane_focused"
                              and _event_data(e).get("pane_id") == backing_p), None)
            bad_focus = [e for e in post_events
                         if _event_name(e) == "pane_focused" and _event_data(e).get("pane_id") != backing_p]
            bad_kinds = [e for e in post_events if _event_name(e) in ("pane.created", "pane.closed", "tab.created", "tab.closed")]
            focus_now = (poll.get("snapshot_state") or {}).get("focused_pane_id")
            fs_now = poll.get("focus_status") or {"exists": False}
            fs_unchanged = (
                focus_status_before_selection.get("exists") == fs_now.get("exists")
                and (focus_status_before_selection.get("exists") is False
                     or (focus_status_before_selection.get("mtime_ns") == fs_now.get("mtime_ns")
                         and focus_status_before_selection.get("content") == fs_now.get("content")))
            )
            positive_ready = bool(
                selection_request.get("error") is None and selection_request.get("response") is not None
                and sel_event is not None and focus_now == backing_p
                and len(reconcile_updates) >= 2 and not bad_focus and not bad_kinds
                and fs_unchanged and live((poll.get("helper") or {}).get("record"))
                and pane_keys(poll) == pane_keys(stop)
                and {tab.get("tab_id") for tab in ((poll.get("tabs_by_workspace") or {}).get(workspace) or [])}
                    == {tab.get("tab_id") for tab in ((stop.get("tabs_by_workspace") or {}).get(workspace) or [])}
            )
            if positive_ready:
                if positive_since is None:
                    positive_since = time.monotonic()
                if time.monotonic() - positive_since >= 1.5:
                    break
            else:
                positive_since = None
            if time.monotonic() >= selection_deadline:
                break
            time.sleep(0.25)
        final_state = gather_state(args)
        events_doc["events"] = subscription.snapshot()
        selection = {
            "requests": selection_requests,
            "request": selection_request,
            "response": selection_request.get("response"),
            "error": selection_request.get("error"),
            "event": next((e for e in events_doc["events"]
                           if e.get("receive_time_ns", 0) >= selection_start_ns
                           and _event_name(e) == "pane_focused"
                           and _event_data(e).get("pane_id") == backing_p), None),
            "time_ns": final_state.get("time_ns"),
            "polls": post_polls,
        }
        focus_assessment = _focus_evaluation(pre, stop, final_state, baseline_focus, selection,
                                             events_doc, reconcile_updates,
                                             focus_status_before_selection, args)
        focus_document = {
            "label": args.label,
            "time": time.time(),
            "time_ns": time.time_ns(),
            "session_name": args.session,
            "socket_path": socket_path,
            "session_dir": reader.session_dir,
            "state_root": str(root) if root else None,
            "subscription": subscription_info,
            "baseline_focus": baseline_focus,
            "selection": selection,
            "reconcile_updates_after_selection": reconcile_updates,
            "focus_status_before_selection": focus_status_before_selection,
            "final": final_state,
            "assessment": focus_assessment,
            "settled": bool(focus_assessment.get("settled")),
        }
        write_json(args.capture / f"observer-{args.label}.json", focus_document)
        write_json(args.capture / "observer-events.json", events_doc)
        print(json.dumps({
            "output": str(args.capture / f"observer-{args.label}.json"),
            "settled": focus_document["settled"],
            "positive_complete": focus_assessment.get("positive_complete"),
            "reconcile_updates": len(reconcile_updates),
        }))
        return 0
    finally:
        subscription.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("snapshot", "wait-pre", "wait-stop", "focus-selection"))
    parser.add_argument("--session", required=True)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--label", default="observer")
    parser.add_argument("--workspace-id")
    parser.add_argument("--origin-tab-id")
    parser.add_argument("--origin-pane-id")
    parser.add_argument("--ordinary-tab-id")
    parser.add_argument("--ordinary-pane-id")
    parser.add_argument("--ordinary-terminal-id")
    parser.add_argument("--fixture-record", type=Path)
    parser.add_argument("--fault-dir", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--pre-close", type=Path)
    args = parser.parse_args()
    if not args.capture.is_absolute() or not args.capture.is_dir():
        parser.error("capture must be an existing absolute directory")
    if args.fixture_record is not None and not args.fixture_record.is_absolute():
        parser.error("fixture-record must be absolute")
    if args.fault_dir is not None and not args.fault_dir.is_absolute():
        parser.error("fault-dir must be absolute")
    if args.baseline is not None and not args.baseline.is_absolute():
        parser.error("baseline must be absolute")
    if args.pre_close is not None and not args.pre_close.is_absolute():
        parser.error("pre-close must be absolute")

    if args.command in ("snapshot", "wait-pre"):
        if args.command == "snapshot":
            state = gather_state(args)
            assessment = _evaluate_precondition(state, args)
            state["assessment"] = assessment
            state["settled"] = bool(assessment.get("settled"))
            state["ordinary_request_ids"] = {
                "tab_id": args.ordinary_tab_id,
                "pane_id": args.ordinary_pane_id,
                "terminal_id": args.ordinary_terminal_id,
            }
            path = args.capture / f"observer-{args.label}.json"
            write_json(path, state)
            print(json.dumps({"output": str(path), "settled": state["settled"],
                              "reasons": assessment.get("reasons")}))
            return 0
        deadline = time.monotonic() + 30.0
        index = 0
        last = None
        while True:
            index += 1
            try:
                state = gather_state(args)
                assessment = _evaluate_precondition(state, args)
                state["assessment"] = assessment
                state["settled"] = bool(assessment.get("settled"))
                state["ordinary_request_ids"] = {
                    "tab_id": args.ordinary_tab_id,
                    "pane_id": args.ordinary_pane_id,
                    "terminal_id": args.ordinary_terminal_id,
                }
                write_json(args.capture / f"observer-pre-poll-{index:03d}.json", state)
                last = state
                if assessment.get("settled"):
                    break
            except (OSError, ValueError) as error:
                last = {"command": "wait-pre", "label": args.label, "time": time.time(),
                        "settled": False, "observer_error": str(error)}
            if time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        if last is None:
            last = {"command": "wait-pre", "label": args.label, "time": time.time(),
                    "settled": False, "observer_error": "no observation gathered"}
        path = args.capture / f"observer-{args.label}.json"
        write_json(path, last)
        print(json.dumps({"output": str(path), "settled": bool(last.get("settled")),
                          "polls": index}))
        return 0

    if args.command == "wait-stop":
        baseline = read_json(args.baseline) if args.baseline else None
        if not isinstance(baseline, dict):
            parser.error("wait-stop requires readable --baseline pre-close JSON")
        deadline = time.monotonic() + 30.0
        index = 0
        last = None
        while True:
            index += 1
            try:
                state = gather_state(args)
                assessment = _stop_evaluation(state, baseline, args)
                state["assessment"] = assessment
                state["settled"] = bool(assessment.get("settled"))
                write_json(args.capture / f"observer-stop-poll-{index:03d}.json", state)
                last = state
                if assessment.get("settled"):
                    break
            except (OSError, ValueError) as error:
                last = {"command": "wait-stop", "label": args.label, "time": time.time(),
                        "settled": False, "observer_error": str(error)}
            if time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        if last is None:
            last = {"command": "wait-stop", "label": args.label, "time": time.time(),
                    "settled": False, "observer_error": "no observation gathered"}
        path = args.capture / f"observer-{args.label}.json"
        write_json(path, last)
        print(json.dumps({"output": str(path), "settled": bool(last.get("settled")),
                          "polls": index}))
        return 0

    if args.command == "focus-selection":
        pre = read_json(args.pre_close) if args.pre_close else None
        stop = read_json(args.baseline) if args.baseline else None
        if not isinstance(pre, dict) or not isinstance(stop, dict):
            parser.error("focus-selection requires readable --pre-close and --baseline JSON")
        return run_focus(args, pre, stop)

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
