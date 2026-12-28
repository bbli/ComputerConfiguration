#!/usr/bin/env python3
"""Passive observer and release-marker driver for ORIGIN-START-ABORT.

Reads the owned named Herdr session through its public API, the owned hp state
root bound to the test proxy socket, raw /proc identities, fixture records and
gate/proxy timing records. It writes release markers only after its own settled
evidence for the preceding stage. It never mutates Herdr, hp, fixture or proxy
behavior directly.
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


def identity_values(record: Any, child: Any = None) -> dict[str, Any] | None:
    if not isinstance(record, dict):
        return None
    pid = record.get("pid")
    start = record.get("start")
    if start is None and isinstance(record.get("child"), dict):
        pid = record["child"].get("pid")
        start = record["child"].get("start")
    if not pid or start is None:
        return None
    return {"pid": pid, "start": start}


def select_run(state: dict[str, Any], origin_tab: str) -> tuple[str | None, dict[str, Any] | None]:
    matches = [
        (run_id, entry) for run_id, entry in (state.get("runs") or {}).items()
        if (entry.get("run") or {}).get("origin_tab_id") == origin_tab
    ]
    if len(matches) != 1:
        return None, None
    return matches[0]


def pane_keys(state: dict[str, Any]) -> set[tuple[Any, ...]]:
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


def fixture_paths(record: Path) -> tuple[Path, Path, Path, Path]:
    stem = record.with_suffix("")
    return (
        Path(f"{stem}-child.json"),
        Path(f"{stem}-signals-a.json"),
        Path(f"{stem}-signals-c.json"),
        record,
    )


def fixture_bundle(record_path: Path) -> dict[str, Any]:
    child_path, signals_a_path, signals_c_path, base_path = fixture_paths(record_path)
    record = read_json(base_path)
    child = read_json(child_path)
    signals_a = read_json(signals_a_path)
    signals_c = read_json(signals_c_path)
    a_id = identity_values(record)
    c_id = identity_values(child) if isinstance(child, dict) else None
    if not c_id and isinstance(record, dict) and isinstance(record.get("child"), dict):
        c_id = {"pid": record["child"].get("pid"), "start": record["child"].get("start")}
    return {
        "record_path": str(base_path),
        "record": record,
        "child_path": str(child_path),
        "child_record": child,
        "signals_a_path": str(signals_a_path),
        "signals_c_path": str(signals_c_path),
        "signals_a": signals_a,
        "signals_c": signals_c,
        "identity_a": a_id,
        "identity_c": c_id,
        "process_a": exact_record((a_id or {}).get("pid"), (a_id or {}).get("start")),
        "process_c": exact_record((c_id or {}).get("pid"), (c_id or {}).get("start")),
    }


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
    started_ns = time.time_ns()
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
            child_identity = ready.get("child") or admission.get("child")
            child_record = exact_record(
                (child_identity or {}).get("pid"), (child_identity or {}).get("start"))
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
                "pane_error": reader.api_errors.get(f"pane.get:{run_dir.name}"),
                "process_info": ((process_get or {}).get("process_info") if isinstance(process_get, dict) else None),
                "layout": layout,
                "leaf_command": _leaf_command(layout, pane_id) if layout and pane_id else None,
                "supervisor_identity": supervisor_identity,
                "supervisor_record": supervisor_record,
                "child_identity": child_identity,
                "child_record": child_record,
            }

    fixture = fixture_bundle(Path(args.fixture_record).absolute()) if args.fixture_record else None
    target_run = next((entry_ for entry_ in runs.values()
                       if (entry_.get("run") or {}).get("origin_tab_id") == args.origin_tab_id), None)
    backing_read = None
    if target_run:
        backing_pane_id = (target_run.get("run") or {}).get("pane_id")
        if backing_pane_id:
            result = reader.safe("backing.pane.read", "pane.read", {
                "pane_id": backing_pane_id, "source": "visible", "format": "text", "strip_ansi": True,
            })
            if isinstance(result, dict):
                backing_read = result.get("read")

    origin_process_info = None
    origin_tree: list[dict[str, Any]] = []
    origin_rendered = None
    if args.origin_pane_id:
        result = reader.safe("origin.process_info", "pane.process_info", {"pane_id": args.origin_pane_id})
        origin_process_info = (result or {}).get("process_info") if isinstance(result, dict) else None
        shell_pid = (origin_process_info or {}).get("shell_pid")
        origin_tree = process_tree_for(shell_pid, all_records)
        result = reader.safe("origin.read", "pane.read", {
            "pane_id": args.origin_pane_id, "source": "visible", "format": "text", "strip_ansi": True,
        })
        if isinstance(result, dict):
            origin_rendered = (result.get("read") or {}).get("text")

    helper_pid = (helper_identity or {}).get("pid")
    proxy_socket_users = []
    for pid, record in sorted(all_records.items()):
        if uses_socket(pid, proxy_socket):
            proxy_socket_users.append({**record, "role": classify_hp_process(record, helper_pid)})
    caller_candidates = [
        record for record in proxy_socket_users if record.get("role") == "hp_cli"
    ]
    tree_pids = {record.get("pid") for record in origin_tree}
    for caller in caller_candidates:
        caller["in_origin_tree"] = caller.get("pid") in tree_pids
    origin_nvims = [
        record for record in origin_tree
        if "nvim" in str(record.get("comm", "")).lower()
        or any("nvim" in Path(part).name for part in (record.get("cmdline") or [])[:2])
    ]

    capture = Path(args.capture).resolve()
    gate_dir = capture / "gate"
    gate_blocked = read_json(gate_dir / "ready-blocked.json")
    gate_released = read_json(gate_dir / "ready-released.json")
    gate_published = read_json(gate_dir / "ready-published.json")
    release_ready = gate_dir / "release-ready"
    release_ready_mtime = release_ready.stat().st_mtime_ns if release_ready.exists() else None
    proxy_release = capture / "proxy-release-pane-close"
    proxy_release_mtime = proxy_release.stat().st_mtime_ns if proxy_release.exists() else None
    proxy_process = read_json(capture / "proxy-process.json")
    proxy_state = read_json(capture / "proxy-state.json")
    proxy_process_record = exact_record((proxy_process or {}).get("pid"), (proxy_process or {}).get("start"))
    fixture_path = Path(args.fixture_record).absolute() if args.fixture_record else None
    fixture_candidates = []
    if fixture_path:
        fixture_executable = str((Path(__file__).resolve().parent / "origin_close_child_fixture.py").resolve())
        for record in all_records.values():
            argv = record.get("cmdline") or []
            if any(str(part) == fixture_executable for part in argv):
                fixture_candidates.append(record)
    close_start_ns = None
    close_start_file = capture / "native-close-start.ns"
    if close_start_file.exists():
        try:
            close_start_ns = int(close_start_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            close_start_ns = None

    return {
        "time": time.time(),
        "time_ns": time.time_ns(),
        "gather_started_ns": started_ns,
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
        "fixture": fixture,
        "fixture_process_candidates": fixture_candidates,
        "backing_read": backing_read,
        "processes": {
            "proxy_socket_users": proxy_socket_users,
            "caller_candidates": caller_candidates,
            "origin_process_info": origin_process_info,
            "origin_process_tree": origin_tree,
            "origin_nvim_candidates": origin_nvims,
        },
        "origin_rendered_text": origin_rendered,
        "gate": {
            "blocked": gate_blocked,
            "released": gate_released,
            "published": gate_published,
            "release_ready_exists": release_ready.exists(),
            "release_ready_mtime_ns": release_ready_mtime,
        },
        "proxy": {
            "process": proxy_process,
            "process_record": proxy_process_record,
            "state": proxy_state,
            "release_marker_exists": proxy_release.exists(),
            "release_marker_mtime_ns": proxy_release_mtime,
        },
        "native_close_start_ns": close_start_ns,
        "requested_origin_tab_id": args.origin_tab_id,
        "requested_origin_pane_id": args.origin_pane_id,
    }


def _ordinary_present(state: dict[str, Any], args: argparse.Namespace) -> bool:
    panes = state.get("panes_global") or []
    tabs = ((state.get("tabs_by_workspace") or {}).get(args.workspace_id) or [])
    return bool(
        isinstance(tabs, list)
        and any(t.get("tab_id") == args.ordinary_tab_id for t in tabs)
        and any(p.get("pane_id") == args.ordinary_pane_id
                and p.get("terminal_id") == args.ordinary_terminal_id
                and p.get("tab_id") == args.ordinary_tab_id
                and p.get("workspace_id") == args.workspace_id for p in panes)
    )


def _term_events(signal_doc: Any, identity: Any, original_pid: int,
                 close_start_ns: int | None) -> bool:
    if not isinstance(signal_doc, dict):
        return False
    events = signal_doc.get("events") or []
    for event in events:
        if not isinstance(event, dict):
            continue
        if event.get("completion_emitted") is not False:
            return False
        if event.get("signal") != 15:
            continue
        if not exact(event, identity):
            continue
        if event.get("group") != original_pid or event.get("session") != original_pid:
            continue
        if event.get("busy_phase") != "busy" or event.get("phase") != "busy":
            continue
        if close_start_ns is None or event.get("time_ns", 0) < close_start_ns:
            continue
        return True
    return False


def _held_requests(state: dict[str, Any], pane_id: Any) -> list[dict[str, Any]]:
    pstate = ((state.get("proxy") or {}).get("state") or {})
    return [
        req for req in (pstate.get("requests") or [])
        if req.get("method") == "pane.close"
        and (req.get("params") or {}).get("pane_id") == pane_id
        and isinstance(req.get("hold"), dict)
    ]


def checks_ready_blocked(state: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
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
    helper_identity = helper.get("identity")
    check("helper_live_exact", helper.get("live") is True and exact(helper.get("record"), helper_identity))
    proxy = state.get("proxy") or {}
    check("proxy_process_live_exact", exact(proxy.get("process_record"), proxy.get("process"))
          and live(proxy.get("process_record")))

    run_id, entry = select_run(state, args.origin_tab_id)
    check("one_origin_run", bool(run_id and isinstance(entry, dict)))
    if not (run_id and isinstance(entry, dict)):
        return {"settled": False, "checks": checks, "reasons": reasons}
    run = entry.get("run") or {}
    files = entry.get("files") or {}
    mtimes = entry.get("file_mtimes_ns") or {}
    supervisor_identity = entry.get("supervisor_identity") or {}
    S = entry.get("supervisor_record")
    check("run_origin_workspace", run.get("origin_tab_id") == args.origin_tab_id
          and run.get("workspace_id") == args.workspace_id)
    B, PA, TA = run.get("tab_id"), run.get("pane_id"), run.get("terminal_id")
    check("backing_ids_present", bool(B and PA and TA))
    check("supervisor_live_exact", live(S) and exact(S, supervisor_identity))
    check("config_present", "config.json" in files)
    check("admission_present", "admission.json" in files)
    for absent in ("ready.json", "withdrawn.json", "retirement.json", "result.json",
                   "failure.json", "stop.json", "stop-result.json", "retirement-status.json"):
        check(f"no_{absent}", absent not in files)
    admission = files.get("admission.json") if isinstance(files.get("admission.json"), dict) else {}
    check("admission_supervisor_identity", exact({"pid": (admission.get("supervisor") or {}).get("pid"),
                                                  "start": (admission.get("supervisor") or {}).get("start")},
                                                 supervisor_identity))
    check("admission_child_present", isinstance(admission.get("child"), dict))
    check("entry_child_is_admission_child", entry.get("child_identity") == admission.get("child"))

    fixture = state.get("fixture") or {}
    a_identity = fixture.get("identity_a")
    c_identity = fixture.get("identity_c")
    a_record = fixture.get("record") if isinstance(fixture.get("record"), dict) else {}
    child_record = fixture.get("child_record") if isinstance(fixture.get("child_record"), dict) else {}
    check("fixture_a_c_identity", isinstance(a_identity, dict) and isinstance(c_identity, dict))
    check("admission_child_is_fixture_a", admission.get("child") == a_identity and bool(a_identity))
    cur_a = fixture.get("process_a")
    cur_c = fixture.get("process_c")
    check("fixture_a_live_exact", live(cur_a) and exact(cur_a, a_identity))
    check("fixture_c_live_exact", live(cur_c) and exact(cur_c, c_identity))
    if live(cur_a) and live(cur_c) and a_identity:
        check("fixture_a_group_session", cur_a.get("pgrp") == a_identity.get("pid")
              and cur_a.get("session") == a_identity.get("pid"))
        check("fixture_c_group_session_parent", cur_c.get("pgrp") == a_identity.get("pid")
              and cur_c.get("session") == a_identity.get("pid")
              and cur_c.get("ppid") == a_identity.get("pid"))
    check("fixture_a_phase_busy_child_ready", a_record.get("phase") == "busy"
          and a_record.get("child_ready") is True)
    check("fixture_c_ready_busy", child_record.get("phase") == "busy"
          and child_record.get("ready") is True
          and child_record.get("handlers_installed") is True)
    check("no_preclose_signals", fixture.get("signals_a") is None and fixture.get("signals_c") is None)
    # The supervisor is held before relay_agent starts, so the original's
    # output cannot yet be painted into the backing pane. Establish the real
    # TTY invocation from the fixture's own process-recorded TTY facts.
    check("fixture_a_real_tty", a_record.get("stdin_isatty") is True
          and a_record.get("stdout_isatty") is True
          and a_record.get("stderr_isatty") is True)

    pane_info = entry.get("pane") or {}
    process_info = entry.get("process_info") or {}
    check("backing_public_identity", pane_info.get("pane_id") == PA
          and pane_info.get("terminal_id") == TA and pane_info.get("tab_id") == B
          and pane_info.get("workspace_id") == args.workspace_id)
    check("backing_shell_pid_supervisor", process_info.get("shell_pid") == supervisor_identity.get("pid"))
    check("backing_leaf_command", entry.get("leaf_command") == run.get("command"))

    panes = state.get("panes_global") or []
    tabs_w = (state.get("tabs_by_workspace") or {}).get(args.workspace_id)
    check("workspace_tabs_readable", isinstance(tabs_w, list))
    tabs_w = tabs_w if isinstance(tabs_w, list) else []
    check("workspace_tab_set_exact", {t.get("tab_id") for t in tabs_w}
          == {args.origin_tab_id, args.ordinary_tab_id, B})
    origin_panes = [p for p in panes if p.get("pane_id") == args.origin_pane_id]
    check("origin_pane_present", len(origin_panes) == 1 and origin_panes[0].get("tab_id") == args.origin_tab_id)
    origin_terminal = origin_panes[0].get("terminal_id") if origin_panes else None
    check("workspace_panes_exact", {
        (p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
        for p in panes if p.get("workspace_id") == args.workspace_id
    } == {
        (args.origin_pane_id, origin_terminal, args.origin_tab_id, args.workspace_id),
        (args.ordinary_pane_id, args.ordinary_terminal_id, args.ordinary_tab_id, args.workspace_id),
        (PA, TA, B, args.workspace_id),
    })
    check("ordinary_preserved", _ordinary_present(state, args))

    processes = state.get("processes") or {}
    callers = processes.get("caller_candidates") or []
    nvims = processes.get("origin_nvim_candidates") or []
    origin_info = processes.get("origin_process_info") or {}
    rendered = state.get("origin_rendered_text") or ""
    check("caller_live_in_origin", bool(callers) and all(live(c) for c in callers)
          and any(c.get("in_origin_tree") for c in callers))
    check("origin_nvim_live", bool(nvims) and all(live(n) for n in nvims))
    check("origin_rendered_terminal", "-- TERMINAL --" in rendered)
    check("origin_foreground_nvim", any(
        "nvim" in str(item.get("name", "")).lower()
        or any("nvim" in Path(part).name for part in (item.get("argv") or []))
        for item in (origin_info.get("foreground_processes") or [])
    ))

    blocked = (state.get("gate") or {}).get("blocked")
    check("gate_blocked_exact", isinstance(blocked, dict)
          and blocked.get("phase") == "blocked"
          and blocked.get("pid") == (supervisor_identity or {}).get("pid")
          and str(blocked.get("start")) == str((supervisor_identity or {}).get("start"))
          and str(Path(blocked.get("run_path") or "").resolve()) == str(Path(entry.get("dir") or "").resolve())
          and blocked.get("destination") == str(Path(entry.get("dir") or "") / "ready.json")
          and str(blocked.get("source") or "").startswith(str(Path(entry.get("dir") or "") / ".publish-")))
    if isinstance(blocked, dict):
        check("gate_blocked_after_config", isinstance(blocked.get("time_ns"), int)
              and isinstance(mtimes.get("config.json"), int)
              and blocked["time_ns"] >= mtimes["config.json"])
        check("gate_blocked_has_admission_without_ready", blocked.get("admission_present") is True
              and blocked.get("ready_present") is False)
        check("gate_blocked_before_retirement", blocked.get("retirement_present") is False
              and blocked.get("stop_present") is False)
    gate = state.get("gate") or {}
    check("gate_not_yet_released", gate.get("released") is None
          and gate.get("published") is None
          and not gate.get("release_ready_exists"))
    # f-string label check above intentionally reports malformed if source missing.
    if not checks["gate_blocked_exact"]:
        reasons.append("gate_blocked_source_or_identity_invalid")
    for absent in ("result.json", "failure.json", "stop.json", "stop-result.json",
                   "withdrawn.json", "retirement.json", "retirement-status.json"):
        if absent in files:
            reasons.append(f"unexpected pre-close {absent}")
    settled = all(checks.values())
    result = {
        "settled": settled,
        "checks": checks,
        "reasons": reasons,
        "run_id": run_id,
        "backing_tab": B,
        "backing_pane": PA,
        "backing_terminal": TA,
        "origin_terminal": origin_terminal,
        "supervisor": supervisor_identity,
        "child": a_identity,
        "child_c": c_identity,
    }
    if settled:
        target = {
            "run_id": run_id,
            "origin_tab_id": args.origin_tab_id,
            "workspace_id": args.workspace_id,
            "tab_id": B,
            "pane_id": PA,
            "terminal_id": TA,
            "helper": helper_identity,
            "child": a_identity,
            "run_dir": str(Path(entry.get("dir") or "").resolve()),
            "time_ns": time.time_ns(),
        }
        write_json(Path(args.capture).resolve() / "proxy-target-pane.json", target)
        result["proxy_target"] = target
    return result


def checks_stop_held(state: dict[str, Any], baseline: dict[str, Any],
                     args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []

    def check(name: str, value: Any) -> None:
        checks[name] = bool(value)
        if not value:
            reasons.append(name)

    run_id, entry = select_run(state, args.origin_tab_id)
    base_run_id, base_entry = select_run(baseline, args.origin_tab_id)
    check("same_run", bool(run_id and run_id == base_run_id))
    if not (run_id and isinstance(entry, dict) and isinstance(base_entry, dict)):
        return {"settled": False, "checks": checks, "reasons": reasons}
    run = entry.get("run") or {}
    files = entry.get("files") or {}
    mtimes = entry.get("file_mtimes_ns") or {}
    base_run = base_entry.get("run") or {}
    B, PA, TA = base_run.get("tab_id"), base_run.get("pane_id"), base_run.get("terminal_id")
    S_base = base_entry.get("supervisor_identity") or {}
    S_now = entry.get("supervisor_record")
    check("supervisor_live_exact", live(S_now) and exact(S_now, S_base))
    base_helper = baseline.get("helper") or {}
    check("same_live_helper", (state.get("helper") or {}).get("live") is True
          and (state.get("helper") or {}).get("identity") == base_helper.get("identity"))
    check("helper_preserved", (state.get("helper") or {}).get("live") is True)

    fixture_base = baseline.get("fixture") or {}
    a_identity = fixture_base.get("identity_a")
    c_identity = fixture_base.get("identity_c")
    fixture_now = state.get("fixture") or {}
    check("original_a_absent_exact", exact_record((a_identity or {}).get("pid"), (a_identity or {}).get("start")) is None
          and fixture_now.get("process_a") is None)
    check("covered_c_absent_exact", exact_record((c_identity or {}).get("pid"), (c_identity or {}).get("start")) is None
          and fixture_now.get("process_c") is None)
    check("no_fixture_process_candidates", not (state.get("fixture_process_candidates") or []))

    close_start = state.get("native_close_start_ns")
    check("native_close_timestamp", isinstance(close_start, int))
    A_pid = (a_identity or {}).get("pid")
    sig_a = fixture_now.get("signals_a")
    sig_c = fixture_now.get("signals_c")
    check("signal_a_term_after_close_busy", _term_events(sig_a, a_identity, A_pid, close_start))
    check("signal_c_term_after_close_busy", _term_events(sig_c, c_identity, A_pid, close_start))

    stop = files.get("stop-result.json")
    check("stop_result_matches_complete_reaped",
          isinstance(stop, dict) and stop.get("run_id") == run_id
          and stop.get("complete") is True and stop.get("original_reaped") is True
          and stop.get("child") == (base_entry.get("child_identity")))
    check("admission_retained_for_admitted_a",
          isinstance(files.get("admission.json"), dict)
          and (files.get("admission.json") or {}).get("child") == a_identity
          and exact({"pid": ((files.get("admission.json") or {}).get("supervisor") or {}).get("pid"),
                     "start": ((files.get("admission.json") or {}).get("supervisor") or {}).get("start")},
                    S_base))
    check("retirement_present", isinstance(files.get("retirement.json"), dict))
    check("stop_request_present", isinstance(files.get("stop.json"), dict))
    check("no_withdrawn_for_admitted_a", "withdrawn.json" not in files)
    rs = files.get("retirement-status.json")
    check("retirement_incomplete", isinstance(rs, dict) and rs.get("run_id") == run_id
          and rs.get("complete") is not True)
    check("ready_still_absent", "ready.json" not in files)
    check("no_result_failure_while_blocked", "result.json" not in files and "failure.json" not in files)
    for absent in ("result.json", "failure.json"):
        if absent in files:
            reasons.append(f"unexpected {absent} while gate blocked")
    check("retirement_after_close", isinstance(close_start, int)
          and mtimes.get("retirement.json", 0) >= close_start)
    check("stop_after_close", isinstance(close_start, int)
          and mtimes.get("stop.json", 0) >= close_start)
    check("stop_result_after_close", isinstance(close_start, int)
          and mtimes.get("stop-result.json", 0) >= close_start)

    gate = state.get("gate") or {}
    blocked = gate.get("blocked")
    check("gate_still_blocked", isinstance(blocked, dict) and blocked.get("phase") == "blocked"
          and blocked.get("pid") == S_base.get("pid")
          and str(blocked.get("start")) == str(S_base.get("start")))
    check("gate_not_released_or_published", gate.get("released") is None
          and gate.get("published") is None and not gate.get("release_ready_exists"))
    check("ready_file_still_absent_state", "ready.json" not in files)

    panes = state.get("panes_global") or []
    tabs_w = (state.get("tabs_by_workspace") or {}).get(args.workspace_id)
    check("workspace_tabs_readable", isinstance(tabs_w, list))
    tabs_w = tabs_w if isinstance(tabs_w, list) else []
    check("origin_absent_no_relocation",
          not any(p.get("pane_id") == args.origin_pane_id
                  or p.get("terminal_id") == baseline.get("origin_terminal")
                  or p.get("tab_id") == args.origin_tab_id for p in panes)
          and not any(t.get("tab_id") == args.origin_tab_id for t in tabs_w))
    check("backing_still_present",
          any(p.get("pane_id") == PA and p.get("terminal_id") == TA
              and p.get("tab_id") == B and p.get("workspace_id") == args.workspace_id for p in panes)
          and any(t.get("tab_id") == B for t in tabs_w))
    check("ordinary_preserved", _ordinary_present(state, args))
    check("public_panes_subset_of_baseline", pane_keys(state) <= pane_keys(baseline))
    check("public_tabs_subset_of_baseline", tab_keys(state) <= tab_keys(baseline))
    check("same_run_directories", set(state.get("run_dirs") or []) == set(baseline.get("run_dirs") or []))
    check("counter_unchanged", state.get("counter") == baseline.get("counter"))

    proxy = state.get("proxy") or {}
    held = _held_requests(state, PA)
    check("proxy_release_not_written", not proxy.get("release_marker_exists"))
    check("proxy_holds_exact_helper_close", len(held) == 1)
    if len(held) == 1:
        req = held[0]
        h = req.get("hold") or {}
        peer_identity = ((req.get("peer") or {}).get("identity")
                         if isinstance(req.get("peer"), dict) else None)
        check("proxy_peer_is_helper", exact(peer_identity, base_helper.get("identity")))
        check("proxy_hold_state", h.get("state") == "held"
              and h.get("release_marker_present") is False
              and "response" not in req
              and h.get("timed_out") is False)
        check("proxy_hold_exact_target",
              h.get("target_pane_id") == PA and h.get("target_terminal_id") == TA
              and h.get("target_tab_id") == B and h.get("target_run_id") == run_id
              and h.get("target_helper") == base_helper.get("identity"))
        check("proxy_hold_after_stop", h.get("time_ns", 0) >= mtimes.get("stop-result.json", 1 << 62))
    settled = all(checks.values())
    result = {
        "settled": settled,
        "checks": checks,
        "reasons": reasons,
        "run_id": run_id,
        "backing_present": any(p.get("pane_id") == PA for p in panes),
        "supervisor_live": True,
    }
    if settled:
        marker = Path(args.capture).resolve() / "gate" / "release-ready"
        marker.write_text(f"{time.time_ns()}\n", encoding="utf-8")
        result["release_marker_written_ns"] = marker.stat().st_mtime_ns
        result["release_marker"] = str(marker)
    return result


def checks_late_ready(state: dict[str, Any], baseline: dict[str, Any],
                      stop_held: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []

    def check(name: str, value: Any) -> None:
        checks[name] = bool(value)
        if not value:
            reasons.append(name)

    run_id, entry = select_run(state, args.origin_tab_id)
    base_run_id, base_entry = select_run(baseline, args.origin_tab_id)
    stop_run_id, stop_entry = select_run(stop_held, args.origin_tab_id)
    check("same_run", bool(run_id and run_id == base_run_id == stop_run_id))
    if not (run_id and isinstance(entry, dict) and isinstance(base_entry, dict) and isinstance(stop_entry, dict)):
        return {"settled": False, "checks": checks, "reasons": reasons}
    run = entry.get("run") or {}
    base_run = base_entry.get("run") or {}
    files = entry.get("files") or {}
    mtimes = entry.get("file_mtimes_ns") or {}
    base_mtimes = stop_entry.get("file_mtimes_ns") or {}
    S_base = base_entry.get("supervisor_identity") or {}
    S_now = entry.get("supervisor_record")
    check("supervisor_live_exact", live(S_now) and exact(S_now, S_base))
    base_helper = baseline.get("helper") or {}
    check("same_live_helper", (state.get("helper") or {}).get("live") is True
          and (state.get("helper") or {}).get("identity") == base_helper.get("identity"))
    fixture_base = baseline.get("fixture") or {}
    a_identity = fixture_base.get("identity_a")
    c_identity = fixture_base.get("identity_c")
    fixture_now = state.get("fixture") or {}
    check("original_a_absent_exact", fixture_now.get("process_a") is None
          and exact_record((a_identity or {}).get("pid"), (a_identity or {}).get("start")) is None)
    check("covered_c_absent_exact", fixture_now.get("process_c") is None
          and exact_record((c_identity or {}).get("pid"), (c_identity or {}).get("start")) is None)
    check("no_fixture_process_candidates", not (state.get("fixture_process_candidates") or []))

    ready = files.get("ready.json")
    admission = files.get("admission.json")
    check("late_ready_present_exact", isinstance(ready, dict)
          and ready.get("run_id") == run_id
          and ready.get("supervisor") == S_base
          and ready.get("child") == a_identity)
    check("admission_retained_exact", isinstance(admission, dict) and admission == ready)
    check("ready_matches_admission", isinstance(ready, dict) and ready == admission)
    check("late_ready_file_mtime_present", "ready.json" in mtimes)
    check("retirement_retained", isinstance(files.get("retirement.json"), dict))
    check("no_withdrawn_for_admitted_a", "withdrawn.json" not in files)
    check("stop_retained", isinstance(files.get("stop.json"), dict)
          and isinstance(files.get("stop-result.json"), dict))
    stop = files.get("stop-result.json")
    check("stop_result_identity", isinstance(stop, dict) and stop.get("run_id") == run_id
          and stop.get("child") == a_identity and stop.get("complete") is True
          and stop.get("original_reaped") is True)
    rs = files.get("retirement-status.json")
    check("retirement_incomplete", isinstance(rs, dict) and rs.get("run_id") == run_id
          and rs.get("complete") is not True)
    check("no_failure", "failure.json" not in files)

    gate = state.get("gate") or {}
    blocked = gate.get("blocked")
    released = gate.get("released")
    published = gate.get("published")
    check("gate_blocked_record_retained", isinstance(blocked, dict)
          and blocked.get("pid") == S_base.get("pid")
          and str(blocked.get("start")) == str(S_base.get("start")))
    check("gate_released_record", isinstance(released, dict)
          and released.get("phase") == "released"
          and released.get("pid") == S_base.get("pid")
          and str(released.get("start")) == str(S_base.get("start"))
          and released.get("release_marker_present") is True)
    check("gate_published_record", isinstance(published, dict)
          and published.get("phase") == "published"
          and published.get("pid") == S_base.get("pid")
          and str(published.get("start")) == str(S_base.get("start")))
    if isinstance(released, dict):
        check("release_after_stop_result", released.get("time_ns", 0) >= base_mtimes.get("stop-result.json", 1 << 62))
        check("release_after_close", released.get("time_ns", 0) >= (state.get("native_close_start_ns") or 1 << 62))
    if isinstance(released, dict) and isinstance(published, dict):
        check("published_after_release", published.get("time_ns", 0) >= released.get("time_ns", 1 << 62))
    check("release_marker_exists", gate.get("release_ready_exists") is True
          and isinstance(gate.get("release_ready_mtime_ns"), int))
    if isinstance(released, dict) and isinstance(gate.get("release_ready_mtime_ns"), int):
        check("release_after_marker", released.get("time_ns", 0) >= gate["release_ready_mtime_ns"])

    B, PA, TA = base_run.get("tab_id"), base_run.get("pane_id"), base_run.get("terminal_id")
    panes = state.get("panes_global") or []
    tabs_w = (state.get("tabs_by_workspace") or {}).get(args.workspace_id)
    check("workspace_tabs_readable", isinstance(tabs_w, list))
    tabs_w = tabs_w if isinstance(tabs_w, list) else []
    check("origin_absent_no_relocation",
          not any(p.get("pane_id") == args.origin_pane_id
                  or p.get("terminal_id") == baseline.get("origin_terminal")
                  or p.get("tab_id") == args.origin_tab_id for p in panes)
          and not any(t.get("tab_id") == args.origin_tab_id for t in tabs_w))
    check("backing_still_present",
          any(p.get("pane_id") == PA and p.get("terminal_id") == TA and p.get("tab_id") == B for p in panes)
          and any(t.get("tab_id") == B for t in tabs_w))
    check("ordinary_preserved", _ordinary_present(state, args))
    check("public_panes_subset_of_baseline", pane_keys(state) <= pane_keys(baseline))
    check("public_tabs_subset_of_baseline", tab_keys(state) <= tab_keys(baseline))
    check("same_run_directories", set(state.get("run_dirs") or []) == set(baseline.get("run_dirs") or []))
    check("counter_unchanged", state.get("counter") == baseline.get("counter"))

    proxy = state.get("proxy") or {}
    held = _held_requests(state, PA)
    check("proxy_release_not_written", not proxy.get("release_marker_exists"))
    check("proxy_still_holds_exact_request", len(held) == 1)
    if len(held) == 1:
        req = held[0]
        h = req.get("hold") or {}
        check("proxy_hold_state", h.get("state") == "held"
              and h.get("release_marker_present") is False
              and "response" not in req and h.get("timed_out") is False)
        peer_identity = ((req.get("peer") or {}).get("identity")
                         if isinstance(req.get("peer"), dict) else None)
        check("proxy_peer_is_helper", exact(peer_identity, base_helper.get("identity")))
    processes = baseline.get("processes") or {}
    prior_callers = processes.get("caller_candidates") or []
    prior_nvims = processes.get("origin_nvim_candidates") or []
    check("prior_caller_absent", bool(prior_callers) and all(
        exact_record(c.get("pid"), c.get("start")) is None for c in prior_callers))
    check("prior_nvim_absent", bool(prior_nvims) and all(
        exact_record(n.get("pid"), n.get("start")) is None for n in prior_nvims))
    settled = all(checks.values())
    result = {
        "settled": settled,
        "checks": checks,
        "reasons": reasons,
        "run_id": run_id,
        "ready": ready,
        "ready_mtime_ns": mtimes.get("ready.json"),
        "gate_released_time_ns": (released or {}).get("time_ns"),
        "gate_published_time_ns": (published or {}).get("time_ns"),
        "backing_present": any(p.get("pane_id") == PA for p in panes),
        "caller_host_closed": True,
        "caller_error_text_applicable": False,
    }
    if settled:
        marker = Path(args.capture).resolve() / "proxy-release-pane-close"
        marker.write_text(f"{time.time_ns()}\n", encoding="utf-8")
        result["proxy_release_marker_written_ns"] = marker.stat().st_mtime_ns
        result["proxy_release_marker"] = str(marker)
    return result


def checks_complete(state: dict[str, Any], baseline: dict[str, Any],
                    stop_held: dict[str, Any], late: dict[str, Any],
                    args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []

    def check(name: str, value: Any) -> None:
        checks[name] = bool(value)
        if not value:
            reasons.append(name)

    run_id, entry = select_run(state, args.origin_tab_id)
    base_run_id, base_entry = select_run(baseline, args.origin_tab_id)
    late_run_id, late_entry = select_run(late, args.origin_tab_id)
    check("same_run", bool(run_id and run_id == base_run_id == late_run_id))
    if not (run_id and isinstance(entry, dict) and isinstance(base_entry, dict) and isinstance(late_entry, dict)):
        return {"settled": False, "checks": checks, "reasons": reasons}
    run = entry.get("run") or {}
    base_run = base_entry.get("run") or {}
    files = entry.get("files") or {}
    B, PA, TA = base_run.get("tab_id"), base_run.get("pane_id"), base_run.get("terminal_id")
    S = base_entry.get("supervisor_identity") or {}
    base_helper = baseline.get("helper") or {}
    fixture_base = baseline.get("fixture") or {}
    a_identity = fixture_base.get("identity_a")
    c_identity = fixture_base.get("identity_c")
    fixture_now = state.get("fixture") or {}
    check("same_live_helper", (state.get("helper") or {}).get("live") is True
          and (state.get("helper") or {}).get("identity") == base_helper.get("identity"))
    check("original_a_absent_exact", fixture_now.get("process_a") is None
          and exact_record((a_identity or {}).get("pid"), (a_identity or {}).get("start")) is None)
    check("covered_c_absent_exact", fixture_now.get("process_c") is None
          and exact_record((c_identity or {}).get("pid"), (c_identity or {}).get("start")) is None)
    check("supervisor_absent_exact", exact_record((S or {}).get("pid"), (S or {}).get("start")) is None)
    check("no_fixture_process_candidates", not (state.get("fixture_process_candidates") or []))

    panes = state.get("panes_global") or []
    tabs_w = (state.get("tabs_by_workspace") or {}).get(args.workspace_id)
    check("workspace_tabs_readable", isinstance(tabs_w, list))
    tabs_w = tabs_w if isinstance(tabs_w, list) else []
    check("origin_and_backing_absent", not any(
        p.get("pane_id") in {args.origin_pane_id, PA} or p.get("terminal_id") in {baseline.get("origin_terminal"), TA}
        or p.get("tab_id") in {args.origin_tab_id, B} for p in panes) and not any(
        t.get("tab_id") in {args.origin_tab_id, B} for t in tabs_w))
    check("ordinary_preserved", _ordinary_present(state, args))
    check("workspace_remaining_exact", tabs_w and {t.get("tab_id") for t in tabs_w}
          == {args.ordinary_tab_id})
    check("public_panes_subset_of_baseline", pane_keys(state) <= pane_keys(baseline))
    check("public_tabs_subset_of_baseline", tab_keys(state) <= tab_keys(baseline))
    check("same_run_directories", set(state.get("run_dirs") or []) == set(baseline.get("run_dirs") or []))
    check("counter_unchanged", state.get("counter") == baseline.get("counter"))

    rs = files.get("retirement-status.json")
    check("retirement_complete", isinstance(rs, dict) and rs.get("run_id") == run_id
          and rs.get("complete") is True)
    resources = (rs or {}).get("resources") if isinstance(rs, dict) else {}
    check("retirement_resource_ids", isinstance(resources, dict)
          and resources.get("pane_id") == PA and resources.get("terminal_id") == TA
          and resources.get("tab_id") == B and resources.get("workspace_id") == args.workspace_id)
    check("retirement_retained", isinstance(files.get("retirement.json"), dict))
    check("no_withdrawn_for_admitted_a", "withdrawn.json" not in files)
    ready = files.get("ready.json")
    admission = files.get("admission.json")
    check("late_ready_retained_exact", isinstance(ready, dict) and ready.get("run_id") == run_id
          and ready.get("supervisor") == S and ready.get("child") == a_identity)
    check("admission_retained_exact", isinstance(admission, dict) and admission == ready)
    check("stop_result_retained_exact", isinstance(files.get("stop-result.json"), dict)
          and (files.get("stop-result.json") or {}).get("run_id") == run_id
          and (files.get("stop-result.json") or {}).get("child") == a_identity
          and (files.get("stop-result.json") or {}).get("complete") is True
          and (files.get("stop-result.json") or {}).get("original_reaped") is True)
    check("no_failure", "failure.json" not in files)

    assoc = state.get("associations")
    base_assoc = baseline.get("associations") or {}
    check("no_new_or_ordinary_association", isinstance(assoc, dict)
          and all(key in base_assoc
                  and isinstance(value, dict)
                  and isinstance(base_assoc.get(key), dict)
                  and value.get("tab_id") == (base_assoc.get(key) or {}).get("tab_id")
                  and value.get("tab_id") != args.ordinary_tab_id
                  for key, value in assoc.items()))
    proxy = state.get("proxy") or {}
    held = _held_requests(state, PA)
    check("proxy_release_marker_present", proxy.get("release_marker_exists") is True
          and isinstance(proxy.get("release_marker_mtime_ns"), int))
    check("proxy_one_held_request", len(held) == 1)
    if len(held) == 1:
        req = held[0]
        h = req.get("hold") or {}
        response = req.get("response")
        check("proxy_released_by_marker", h.get("state") == "release-forward"
              and h.get("timed_out") is False and h.get("release_marker_present") is True)
        check("proxy_real_response_delivered", isinstance(response, dict)
              and response.get("delivered_to_client") is True
              and isinstance(response.get("json"), dict)
              and "error" not in response["json"] and "result" in response["json"])
        if isinstance(proxy.get("release_marker_mtime_ns"), int):
            check("proxy_release_after_marker",
                  h.get("released_time_ns", 0) >= proxy["release_marker_mtime_ns"])
        check("proxy_forward_after_release",
              req.get("forward_time_ns", 0) >= h.get("released_time_ns", 1 << 62))
        if isinstance(response, dict):
            check("proxy_response_after_forward",
                  response.get("time_ns", 0) >= req.get("forward_time_ns", 1 << 62))

    processes = baseline.get("processes") or {}
    prior_callers = processes.get("caller_candidates") or []
    prior_nvims = processes.get("origin_nvim_candidates") or []
    check("prior_caller_present_at_baseline", bool(prior_callers))
    check("prior_nvim_present_at_baseline", bool(prior_nvims))
    check("prior_caller_absent", bool(prior_callers) and all(
        exact_record(c.get("pid"), c.get("start")) is None for c in prior_callers))
    check("prior_nvim_absent", bool(prior_nvims) and all(
        exact_record(n.get("pid"), n.get("start")) is None for n in prior_nvims))
    check("no_new_caller", not (state.get("processes") or {}).get("caller_candidates"))
    check("pane_get_backing_not_found", "pane_not_found" in (entry.get("pane_error") or ""))

    settled = all(checks.values())
    return {
        "settled": settled,
        "checks": checks,
        "reasons": reasons,
        "run_id": run_id,
        "caller_host_closed": True,
        "caller_error_text_applicable": False,
        "no_live_eligible_run": isinstance(rs, dict) and rs.get("complete") is True
        and isinstance(files.get("ready.json"), dict) and isinstance(files.get("retirement.json"), dict),
    }


def checks_post_window(state: dict[str, Any], complete: dict[str, Any],
                       args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}

    def check(name: str, value: Any) -> None:
        checks[name] = bool(value)

    check("window_at_least_one_second",
          (state.get("time_ns") or 0) >= (complete.get("time_ns") or 0) + 1_000_000_000)
    check("same_pane_set", pane_keys(state) == pane_keys(complete))
    check("same_tab_set", tab_keys(state) == tab_keys(complete))
    check("ordinary_preserved", _ordinary_present(state, args))
    check("no_fixture_process_candidates", not (state.get("fixture_process_candidates") or []))
    check("fixture_a_c_absent", (state.get("fixture") or {}).get("process_a") is None
          and (state.get("fixture") or {}).get("process_c") is None)
    check("no_new_caller", not (state.get("processes") or {}).get("caller_candidates"))
    check("same_run_dirs_counter",
          set(state.get("run_dirs") or []) == set(complete.get("run_dirs") or [])
          and state.get("counter") == complete.get("counter"))
    run_id, entry = select_run(state, args.origin_tab_id)
    if not (run_id and isinstance(entry, dict)):
        check("run_dir_retained", False)
    else:
        files = entry.get("files") or {}
        check("run_dir_retained", True)
        check("retirement_still_complete",
              (files.get("retirement-status.json") or {}).get("complete") is True)
        check("retirement_retained", isinstance(files.get("retirement.json"), dict))
        check("no_withdrawn_for_admitted_a", "withdrawn.json" not in files)
        check("late_ready_retained", isinstance(files.get("ready.json"), dict)
              and (files.get("ready.json") or {}).get("run_id") == run_id)
    base_helper = (complete.get("helper") or {}).get("identity")
    check("same_live_helper", (state.get("helper") or {}).get("live") is True
          and (state.get("helper") or {}).get("identity") == base_helper)
    reasons = [key for key, value in checks.items() if not value]
    return {"settled": all(checks.values()), "checks": checks, "reasons": reasons}


def emit_common(args: argparse.Namespace, state: dict[str, Any],
                extra: dict[str, Any]) -> dict[str, Any]:
    state.update(extra)
    state["settled"] = bool(extra.get("settled", False))
    return state


def observe_stage(args: argparse.Namespace, command: str, label: str,
                  baseline: dict[str, Any] | None = None,
                  stop_held: dict[str, Any] | None = None,
                  late_ready: dict[str, Any] | None = None,
                  complete: dict[str, Any] | None = None) -> dict[str, Any]:
    args.label = label
    deadline = time.monotonic() + 30.0
    index = 0
    last: dict[str, Any] | None = None
    while True:
        index += 1
        try:
            state = gather_state(args)
            if command == "wait-ready-blocked":
                assessment = checks_ready_blocked(state, args)
            elif command == "wait-stop-held":
                assessment = checks_stop_held(state, baseline or {}, args)
            elif command == "wait-late-ready":
                assessment = checks_late_ready(state, baseline or {}, stop_held or {}, args)
            elif command == "wait-complete":
                assessment = checks_complete(state, baseline or {}, stop_held or {},
                                             late_ready or {}, args)
            else:
                assessment = checks_post_window(state, complete or {}, args)
            output = emit_common(args, state, {"assessment": assessment, **assessment})
            output["assessment"] = assessment
            last = output
            write_json(args.capture / f"observer-{label}-{index:03d}.json", output)
            if assessment.get("settled"):
                break
        except (OSError, ValueError, KeyError) as error:
            last = {"command": command, "label": label, "time": time.time(),
                    "time_ns": time.time_ns(), "settled": False, "observer_error": str(error)}
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    if last is None:
        last = {"command": command, "label": label, "time": time.time(),
                "time_ns": time.time_ns(), "settled": False, "observer_error": "no observation gathered"}
    last["polls"] = index
    path = args.capture / f"observer-{label}.json"
    write_json(path, last)
    return last


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=(
        "wait-ready-blocked", "wait-stop-held", "wait-late-ready",
        "wait-complete", "wait-post-window", "wait-chain",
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
    parser.add_argument("--stop-held", type=Path)
    parser.add_argument("--late-ready", type=Path)
    parser.add_argument("--complete", type=Path)
    parser.add_argument("--label", required=True)
    args = parser.parse_args()
    args.capture = args.capture.resolve()
    if not args.capture.is_absolute() or not args.capture.is_dir():
        parser.error("capture must be an existing absolute directory")
    for name in ("fixture_record", "baseline", "stop_held", "late_ready", "complete"):
        value = getattr(args, name)
        if value is not None and not Path(value).is_absolute():
            parser.error(f"{name.replace('_', '-')} must be absolute")
    baseline = read_json(args.baseline) if args.baseline else None
    stop_held = read_json(args.stop_held) if args.stop_held else None
    late_ready = read_json(args.late_ready) if args.late_ready else None
    complete = read_json(args.complete) if args.complete else None
    if args.command in ("wait-stop-held", "wait-chain") and not isinstance(baseline, dict):
        parser.error("wait-stop-held/wait-chain requires readable baseline observer JSON")
    if args.command == "wait-late-ready" and not (
            isinstance(baseline, dict) and isinstance(stop_held, dict)):
        parser.error("wait-late-ready requires readable baseline and stop-held observer JSON")
    if args.command == "wait-complete" and not (
            isinstance(baseline, dict) and isinstance(stop_held, dict)
            and isinstance(late_ready, dict)):
        parser.error("wait-complete requires baseline, stop-held, and late-ready observer JSON")
    if args.command == "wait-post-window" and not isinstance(complete, dict):
        parser.error("wait-post-window requires readable complete observer JSON")

    if args.command == "wait-chain":
        outputs: list[str] = []
        chain_stop = observe_stage(args, "wait-stop-held", "stop-held", baseline=baseline)
        outputs.append(str(args.capture / "observer-stop-held.json"))
        if not chain_stop.get("settled"):
            print(json.dumps({"output": str(args.capture / "observer-stop-held.json"),
                              "settled": False, "polls": chain_stop.get("polls"),
                              "stage": "stop-held", "outputs": outputs}))
            return 0
        chain_late = observe_stage(args, "wait-late-ready", "late-ready",
                                   baseline=baseline, stop_held=chain_stop)
        outputs.append(str(args.capture / "observer-late-ready.json"))
        if not chain_late.get("settled"):
            print(json.dumps({"output": str(args.capture / "observer-late-ready.json"),
                              "settled": False, "polls": chain_late.get("polls"),
                              "stage": "late-ready", "outputs": outputs}))
            return 0
        chain_complete = observe_stage(args, "wait-complete", "complete",
                                       baseline=baseline, stop_held=chain_stop,
                                       late_ready=chain_late)
        outputs.append(str(args.capture / "observer-complete.json"))
        if not chain_complete.get("settled"):
            print(json.dumps({"output": str(args.capture / "observer-complete.json"),
                              "settled": False, "polls": chain_complete.get("polls"),
                              "stage": "complete", "outputs": outputs}))
            return 0
        chain_post = observe_stage(args, "wait-post-window", "post-window",
                                   complete=chain_complete)
        outputs.append(str(args.capture / "observer-post-window.json"))
        print(json.dumps({"output": str(args.capture / "observer-post-window.json"),
                          "settled": bool(chain_post.get("settled")),
                          "polls": chain_post.get("polls"), "stage": "post-window",
                          "outputs": outputs}))
        return 0

    last = observe_stage(args, args.command, args.label, baseline=baseline,
                         stop_held=stop_held, late_ready=late_ready, complete=complete)
    path = args.capture / f"observer-{args.label}.json"
    print(json.dumps({"output": str(path), "settled": bool(last.get("settled")),
                      "polls": last.get("polls")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
