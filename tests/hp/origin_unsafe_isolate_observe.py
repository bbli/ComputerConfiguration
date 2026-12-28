#!/usr/bin/env python3
"""Passive state gatherer for CLEAN-UNSAFE-ISOLATE.

Reads the owned named Herdr session through its real public API, the owned hp
state root bound to the test proxy socket, /proc identities, fixture records
and proxy activation inputs. It records raw observations; it does not assert
product behavior or mutate Herdr/hp/fixture state.
"""
from __future__ import annotations

import json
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
    return bool(isinstance(record, dict) and record.get("state") not in (None, "Z"))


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


def group_members_for(child_identity: Any,
                      all_records: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(child_identity, dict) or not child_identity.get("pid"):
        return []
    leader = int(child_identity["pid"])
    return [
        record for record in all_records.values()
        if record.get("pgrp") == leader and record.get("session") == leader
    ]


def fixture_bundle(record_path: Path,
                   all_records: dict[int, dict[str, Any]]) -> dict[str, Any]:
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
        "live": live(process),
        "group_members": group_members_for(identity, all_records),
    }


def gather_state(*, session: str, proxy_socket: str, workspace_id: str,
                 origin_tab_id: str, origin_pane_id: str,
                 ordinary_tab_id: str, ordinary_pane_id: str, ordinary_terminal_id: str,
                 capture: Path, fixture_records: dict[str, Path], repository: Path,
                 watch_identities: dict[str, dict[str, Any]] | None = None,
                 label: str = "") -> dict[str, Any]:
    reader = HerdrReader(session)
    reader.load_session()
    entry = reader.session_entry or {}
    real_socket = reader.socket_path
    proxy_socket = str(Path(proxy_socket).absolute())
    root = state_root_for(proxy_socket)
    panes_payload = reader.safe("pane.list", "pane.list", {})
    panes_global = panes_payload.get("panes", []) if isinstance(panes_payload, dict) else []
    workspace_ids = {workspace_id}
    for pane in panes_global:
        if pane.get("workspace_id"):
            workspace_ids.add(pane["workspace_id"])
    tabs_by_workspace: dict[str, Any] = {}
    for wid in sorted(workspace_ids):
        payload = reader.safe(f"tab.list:{wid}", "tab.list", {"workspace_id": wid})
        tabs_by_workspace[wid] = payload.get("tabs", []) if isinstance(payload, dict) else None
    snapshot_raw = reader.snapshot_cli()
    snapshot_state = snapshot_state_of(snapshot_raw)
    all_records = all_processes()

    helper_file = read_json(root / "helper.json") if root else None
    helper_identity = helper_file.get("process") if isinstance(helper_file, dict) else None
    helper_record = exact_record((helper_identity or {}).get("pid"), (helper_identity or {}).get("start"))
    counter = read_json(root / "counter.json") if root else None
    associations = read_json(root / "associations.json") if root else None
    reconcile_status = read_status(root / "reconcile-status.json") if root else {"exists": False}
    focus_status = read_status(root / "focus-status.json") if root else {"exists": False}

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
                "group_members": group_members_for(child_identity, all_records),
                "dedicated_checks": dedicated_checks,
                "dedicated_ok": all(dedicated_checks.values()),
            }

    hp_bin = str((Path(repository) / ".local" / "bin" / "hp").resolve())
    owned = {"helper": [], "supervisor": [], "client": [], "control": [], "other": []}
    for pid, record in sorted(all_records.items()):
        cmdline = record.get("cmdline") or []
        cmdtext = " ".join(cmdline)
        socket_match = uses_socket(pid, proxy_socket)
        if "_helper" in cmdline and (proxy_socket in cmdtext or socket_match):
            owned["helper"].append(record)
        elif "_supervise" in cmdline and root is not None and str(root) in cmdtext:
            owned["supervisor"].append(record)
        elif socket_match and hp_bin in cmdtext and "_helper" not in cmdline and "_supervise" not in cmdline:
            owned["client"].append(record)
        elif socket_match and any(word in cmdline for word in ("terminal", "session", "control")):
            owned["control"].append(record)

    origin: dict[str, Any] = {
        "tab_id": origin_tab_id,
        "pane_id": origin_pane_id,
        "pane": None,
        "process_info": None,
        "layout": None,
        "rendered_text": None,
        "process_tree": [],
        "nvim_candidates": [],
        "client_candidates": [],
        "control_candidates": [],
    }
    if origin_pane_id:
        result = reader.safe("origin.pane.get", "pane.get", {"pane_id": origin_pane_id})
        origin["pane"] = (result or {}).get("pane") if isinstance(result, dict) else None
        result = reader.safe("origin.pane.process_info", "pane.process_info", {"pane_id": origin_pane_id})
        origin["process_info"] = (result or {}).get("process_info") if isinstance(result, dict) else None
        result = reader.safe("origin.layout.export", "layout.export", {"pane_id": origin_pane_id})
        origin["layout"] = (result or {}).get("layout") if isinstance(result, dict) else None
        result = reader.safe("origin.pane.read", "pane.read", {
            "pane_id": origin_pane_id, "source": "visible", "format": "text", "strip_ansi": True,
        })
        if isinstance(result, dict):
            origin["rendered_text"] = (result.get("read") or {}).get("text")
        shell_pid = (origin["process_info"] or {}).get("shell_pid")
        tree = process_tree_for(shell_pid, all_records)
        origin["process_tree"] = tree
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

    fixtures = {
        name: fixture_bundle(Path(path), all_records)
        for name, path in (fixture_records or {}).items()
    }

    capture = Path(capture)
    proxy_process = read_json(capture / "proxy-process.json")
    proxy_target = read_json(capture / "proxy-target.json")
    proxy_state_path = capture / "proxy-state.json"
    proxy_state_mtime = proxy_state_path.stat().st_mtime_ns if proxy_state_path.exists() else None
    proxy = {
        "process": proxy_process,
        "process_record": exact_record((proxy_process or {}).get("pid"), (proxy_process or {}).get("start")),
        "target": proxy_target,
        "state_path": str(proxy_state_path),
        "state_mtime_ns": proxy_state_mtime,
    }

    watched: dict[str, Any] = {}
    for label_, identity in (watch_identities or {}).items():
        if not isinstance(identity, dict):
            watched[label_] = {"identity": identity, "current": None, "present_exact": False, "live": False}
            continue
        current = exact_record(identity.get("pid"), identity.get("start"))
        live_now = live(current)
        if live_now:
            current = proc_record(int(identity["pid"]))
        watched[label_] = {
            "identity": identity,
            "current": current,
            "present_exact": bool(current and str(current.get("start")) == str(identity.get("start"))),
            "live": bool(current and str(current.get("start")) == str(identity.get("start")) and current.get("state") != "Z"),
        }

    return {
        "time": time.time(),
        "time_ns": time.time_ns(),
        "label": label,
        "session_name": session,
        "session_entry": entry,
        "real_socket": real_socket,
        "proxy_socket": proxy_socket,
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
            "exact_live": live(helper_record) and exact(helper_record, helper_identity),
        },
        "runs": runs,
        "run_dirs": run_dirs,
        "counter": counter,
        "associations": associations,
        "reconcile_status": reconcile_status,
        "focus_status": focus_status,
        "owned_processes": owned,
        "fixtures": fixtures,
        "proxy": proxy,
        "watchers": watched,
        "requested_workspace_id": workspace_id,
        "requested_origin_tab_id": origin_tab_id,
        "requested_origin_pane_id": origin_pane_id,
        "requested_ordinary_tab_id": ordinary_tab_id,
        "requested_ordinary_pane_id": ordinary_pane_id,
        "requested_ordinary_terminal_id": ordinary_terminal_id,
    }
