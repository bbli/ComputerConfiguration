#!/usr/bin/env python3
"""Passive observer for ORIGIN-CLOSE-SOLE.

Reads only the owned named Herdr session, its public event stream, the owned
hp state root, fixture evidence and /proc.  It never signals or mutates the
product, fixture, Herdr, tmux or Neovim.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from origin_close_child_observe import gather_state as gather_child_state
from origin_close_observe import (
    HerdrReader, _leaf_command, exact_record, proc_record, read_json,
    state_root_for, uses_socket, all_processes, write_json,
)


def owned_processes(socket_path: str, root: Path | None) -> dict[str, list[dict[str, Any]]]:
    hp_bin = str(Path(__file__).resolve().parents[2] / ".local" / "bin" / "hp")
    owned: dict[str, list[dict[str, Any]]] = {"helper": [], "supervisor": [], "client": [], "control": []}
    for pid, record in sorted(all_processes().items()):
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
    return owned


def gather_state(args: argparse.Namespace) -> dict[str, Any]:
    gather_started_ns = time.time_ns()
    child_args = SimpleNamespace(
        session=args.session,
        workspace_id=args.workspace_id,
        origin_tab_id=args.origin_tab_id,
        origin_pane_id=args.origin_pane_id,
        ordinary_tab_id=None,
        fixture_record=args.fixture_record,
        label=args.label,
    )
    state = gather_child_state(child_args)
    root = Path(state["state_root"]) if state.get("state_root") else None
    reader = HerdrReader(args.session)
    reader.load_session()
    workspace_panes: list[dict[str, Any]] = []
    for pane in state.get("panes_global") or []:
        if pane.get("workspace_id") != args.workspace_id:
            continue
        pane_id = pane.get("pane_id")
        layout_result = reader.safe(f"workspace.layout:{pane_id}", "layout.export", {"pane_id": pane_id})
        layout = layout_result.get("layout") if isinstance(layout_result, dict) else None
        info_result = reader.safe(f"workspace.process:{pane_id}", "pane.process_info", {"pane_id": pane_id})
        workspace_panes.append({
            "pane": pane,
            "layout": layout,
            "leaf_command": _leaf_command(layout, pane_id) if layout and pane_id else None,
            "process_info": info_result.get("process_info") if isinstance(info_result, dict) else None,
        })
    state["workspace_panes"] = workspace_panes
    state["workspace_tabs"] = (state.get("tabs_by_workspace") or {}).get(args.workspace_id)
    state["associations"] = read_json(root / "associations.json") if root else None
    state["owned_processes"] = owned_processes(state.get("socket_path") or "", root)
    close_start = args.capture / "native-close-start.ns"
    if close_start.exists():
        try:
            state["native_close_start_ns"] = int(close_start.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            state["native_close_start_ns"] = None
    state["workspace_api_errors"] = reader.api_errors
    state["gather_started_ns"] = gather_started_ns
    if args.fixture_record:
        state["fixture_record_path"] = str(args.fixture_record)
    if args.origin_tab_id:
        state["requested_origin_tab_id"] = args.origin_tab_id
    if args.origin_pane_id:
        state["requested_origin_pane_id"] = args.origin_pane_id
    return state


def _baseline_run(baseline: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    origin = baseline.get("requested_origin_tab_id")
    matches = []
    for run_id, entry in (baseline.get("runs") or {}).items():
        run = entry.get("run") or {}
        if run.get("origin_tab_id") == origin:
            matches.append((run_id, entry))
    if len(matches) != 1:
        return None, None
    return matches[0]


def _target_files(state: dict[str, Any], run_id: str) -> dict[str, Any]:
    return (((state.get("runs") or {}).get(run_id) or {}).get("files") or {})


def _ordinary_process_evidence(entry: dict[str, Any] | None, run_command: Any) -> bool:
    entry = entry or {}
    leaf = entry.get("leaf_command")
    if leaf is not None:
        leaf_text = " ".join(leaf) if isinstance(leaf, list) else str(leaf)
        if leaf == run_command or "_supervise" in leaf_text:
            return False
    process_info = entry.get("process_info") or {}
    processes = process_info.get("foreground_processes") or []
    if not processes:
        return False
    for process in processes:
        argv = process.get("argv") or []
        text = " ".join(str(part) for part in argv) + " " + str(process.get("cmdline") or "") + " " + str(process.get("name") or "")
        if "_supervise" in text:
            return False
        if isinstance(run_command, list) and argv == run_command:
            return False
    return True


def evaluate_sole_close(state: dict[str, Any], baseline: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    reasons: list[str] = []
    checks: dict[str, Any] = {}
    run_id, base_entry = _baseline_run(baseline)
    if not run_id or not isinstance(base_entry, dict):
        return {"settled": True, "positive_complete": False, "contradiction_observed": True,
                "checks": {"one_baseline_run": False}, "reasons": ["baseline must identify exactly one origin run"]}
    run = base_entry.get("run") or {}
    base_files = base_entry.get("files") or {}
    expected_child = (base_files.get("ready.json") or {}).get("child") or (base_files.get("admission.json") or {}).get("child")
    supervisor_identity = (base_files.get("ready.json") or {}).get("supervisor") or base_files.get("supervisor.json") or {}
    fixture_base = baseline.get("fixture") or {}
    a_record = fixture_base.get("record") or {}
    c_doc = fixture_base.get("child_record") or {}
    c_value = c_doc.get("value") if isinstance(c_doc, dict) else None
    a_identity = {"pid": a_record.get("pid"), "start": a_record.get("start")}
    c_identity = {"pid": (c_value or {}).get("pid"), "start": (c_value or {}).get("start")}
    if not a_identity.get("pid") or a_identity.get("start") is None or not c_identity.get("pid") or c_identity.get("start") is None:
        return {"settled": True, "positive_complete": False, "contradiction_observed": True,
                "checks": {"baseline_fixture_identities": False}, "reasons": ["baseline A/C fixture identities absent"]}

    origin_o = baseline.get("requested_origin_tab_id")
    origin_po = baseline.get("requested_origin_pane_id")
    api_errors = state.get("api_errors") or {}
    critical_readable = ("pane.list" not in api_errors
                         and f"tab.list:{args.workspace_id}" not in api_errors)
    if not critical_readable:
        return {
            "settled": False, "positive_complete": False, "contradiction_observed": False,
            "premature_removal_observed": False, "premature_complete_observed": False,
            "checks": {"current_public_topology_readable": False},
            "reasons": ["current public pane.list/tab.list[W] unavailable; not treated as contradiction"],
            "current_run_id": run_id, "process_a": ((state.get("fixture") or {}).get("process_a")),
            "process_c": ((state.get("fixture") or {}).get("process_c")),
        }
    origin_ho = ((baseline.get("origin") or {}).get("pane") or {}).get("terminal_id")
    workspace = args.workspace_id
    backing_b = run.get("tab_id")
    backing_pa = run.get("pane_id")
    backing_ta = run.get("terminal_id")

    current_a = ((state.get("fixture") or {}).get("process_a"))
    current_c = ((state.get("fixture") or {}).get("process_c"))
    a_absent = current_a is None
    c_absent = current_c is None
    checks["a_absent_including_zombie"] = a_absent
    checks["c_absent_including_zombie"] = c_absent
    if not a_absent:
        reasons.append(f"original A still present state {current_a.get('state')}")
    if not c_absent:
        reasons.append(f"covered child C still present state {current_c.get('state')}")

    files = _target_files(state, run_id)
    stop = files.get("stop-result.json")
    stop_ok = bool(isinstance(stop, dict) and stop.get("run_id") == run_id
                   and stop.get("complete") is True and stop.get("original_reaped") is True
                   and stop.get("child") == expected_child)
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

    supervisor_current = exact_record(supervisor_identity.get("pid"), supervisor_identity.get("start"))
    supervisor_absent = supervisor_current is None
    checks["supervisor_absent_including_zombie"] = supervisor_absent
    if not supervisor_absent:
        reasons.append(f"supervisor still present state {supervisor_current.get('state')}")

    panes = state.get("panes_global") or []
    origin_present = any(
        p.get("tab_id") == origin_o or p.get("pane_id") == origin_po or p.get("terminal_id") == origin_ho
        for p in panes
    )
    tabs_w = state.get("workspace_tabs")
    checks["workspace_tabs_readable"] = isinstance(tabs_w, list)
    if not isinstance(tabs_w, list):
        reasons.append("workspace W tab list unreadable")
        tabs_w = []
    origin_tab_present = any(t.get("tab_id") == origin_o for t in tabs_w)
    origin_absent = not origin_present and not origin_tab_present
    checks["origin_absent_no_relocation"] = origin_absent
    if not origin_absent:
        reasons.append("origin O/PO/HO still present/relocated")

    b_pane_present = any(
        p.get("pane_id") == backing_pa or p.get("terminal_id") == backing_ta or p.get("tab_id") == backing_b
        for p in panes
    )
    b_tab_present = any(t.get("tab_id") == backing_b for t in tabs_w)
    b_present = b_pane_present or b_tab_present
    checks["backing_absent_from_global_panes"] = not b_pane_present
    checks["backing_tab_absent_from_w"] = not b_tab_present
    if b_present:
        reasons.append("backing B/PA/TA still present")

    new_tabs = [t for t in tabs_w if t.get("tab_id") not in {origin_o, backing_b}]
    checks["exactly_one_new_workspace_tab"] = len(new_tabs) == 1
    n_tab = new_tabs[0] if len(new_tabs) == 1 else None
    if len(new_tabs) > 1:
        reasons.append(f"more than one new W tab: {[t.get('tab_id') for t in new_tabs]}")
    if n_tab is None:
        reasons.append("no unique new ordinary tab N in W")
    n_id = n_tab.get("tab_id") if n_tab else None
    n_workspace_ok = bool(n_tab and n_tab.get("workspace_id") == workspace and n_id not in {origin_o, backing_b})
    checks["new_tab_in_same_workspace"] = n_workspace_ok
    if not n_workspace_ok:
        reasons.append("new tab is not in same workspace W")
    n_panes = [p for p in panes if p.get("workspace_id") == workspace and p.get("tab_id") == n_id] if n_id else []
    n_pane = n_panes[0] if len(n_panes) == 1 else None
    checks["new_tab_has_one_root_pane"] = len(n_panes) == 1
    if len(n_panes) != 1:
        reasons.append(f"new tab panes={len(n_panes)}")
    n_pane_id = n_pane.get("pane_id") if n_pane else None
    n_terminal_id = n_pane.get("terminal_id") if n_pane else None
    n_ws_entry = next((entry for entry in (state.get("workspace_panes") or [])
                       if (entry.get("pane") or {}).get("pane_id") == n_pane_id), None)
    n_leaf = (n_ws_entry or {}).get("leaf_command")
    n_ordinary_leaf = _ordinary_process_evidence(n_ws_entry, run.get("command"))
    checks["new_tab_leaf_is_ordinary_not_hp"] = n_ordinary_leaf
    if n_id and not n_ordinary_leaf:
        reasons.append("new tab has neither ordinary leaf command nor ordinary foreground shell process evidence")

    baseline_pane_keys = {
        (p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
        for p in (baseline.get("panes_global") or [])
    }
    current_pane_keys = {
        (p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
        for p in panes
    }
    expected_new_pane_keys = {(n_pane_id, n_terminal_id, n_id, workspace)} if n_pane else set()
    unexpected_panes = (current_pane_keys - baseline_pane_keys) - expected_new_pane_keys
    checks["no_unexpected_new_pane_identity"] = not unexpected_panes
    if unexpected_panes:
        reasons.append(f"unexpected new pane identities: {sorted(unexpected_panes)}")
    baseline_tab_keys = set()
    for wid, tabs in (baseline.get("tabs_by_workspace") or {}).items():
        for tab in tabs or []:
            baseline_tab_keys.add((tab.get("tab_id"), wid, tab.get("label")))
    current_tab_keys = set()
    for wid, tabs in (state.get("tabs_by_workspace") or {}).items():
        for tab in tabs or []:
            current_tab_keys.add((tab.get("tab_id"), wid, tab.get("label")))
    expected_new_tab_keys = {(n_id, workspace, n_tab.get("label"))} if n_tab else set()
    unexpected_tabs = (current_tab_keys - baseline_tab_keys) - expected_new_tab_keys
    checks["no_unexpected_new_tab_identity"] = not unexpected_tabs
    if unexpected_tabs:
        reasons.append(f"unexpected new tabs: {sorted(unexpected_tabs)}")

    check_what = bool((state.get("counter") == baseline.get("counter")))
    checks["counter_unchanged"] = check_what
    if not check_what:
        reasons.append("counter changed")
    checks["same_run_directories"] = set(state.get("run_dirs") or []) == set(baseline.get("run_dirs") or [])
    if not checks["same_run_directories"]:
        reasons.append("run directory set changed/new run UUID present")
    associations = state.get("associations") or {}
    adopted = False
    if isinstance(associations, dict) and n_id:
        for key, value in associations.items():
            if key == n_id or (isinstance(value, dict) and value.get("tab_id") == n_id):
                adopted = True
    checks["new_tab_not_hp_association"] = not adopted
    if adopted:
        reasons.append("new tab N adopted as an hp origin/backing association")
    current_run = (state.get("runs") or {}).get(run_id) or {}
    current_run_doc = current_run.get("run") or {}
    reused = bool(n_id and (current_run_doc.get("tab_id") == n_id or current_run_doc.get("origin_tab_id") == n_id))
    checks["run_not_reassigned_to_new_tab"] = not reused
    if reused:
        reasons.append("retained run reassigned to N")

    checks["no_owned_hp_supervisor_process"] = not (state.get("owned_processes") or {}).get("supervisor")
    if (state.get("owned_processes") or {}).get("supervisor"):
        reasons.append("owned _supervise process still present")

    close_observed = not origin_absent or bool(state.get("native_close_start_ns"))
    # Before close O is present. After close, reject target removal/complete
    # while A/C remain present or stop evidence is absent.
    removal_or_complete_claimed = (close_observed and (not b_present or retirement_complete))
    premature_removal = bool(removal_or_complete_claimed and (
        not a_absent or not c_absent or not stop_ok
    ))
    checks["no_premature_removal_or_retirement_before_a_c_and_stop"] = not premature_removal
    if premature_removal:
        reasons.append("backing removal/retirement complete before A/C absence and stop evidence")
    premature_success = bool((stop_ok and (not a_absent or not c_absent))
                             or (retirement_complete and (not a_absent or not c_absent or not stop_ok)))
    checks["no_complete_claim_while_a_c_unsettled"] = not premature_success
    if premature_success:
        reasons.append("complete/reaped claim while A/C remains or stop evidence absent")
    premature_without_n = bool(close_observed and not b_present and not n_tab)
    checks["backing_not_removed_without_replacement_n"] = not premature_without_n
    if premature_without_n:
        reasons.append("backing removed while no replacement N exists in same W")
    complete_with_backing = bool(retirement_complete and b_present)
    checks["retirement_complete_only_after_backing_gone"] = not complete_with_backing
    if complete_with_backing:
        reasons.append("retirement complete while backing still present")

    positive_complete = all(checks.values()) and close_observed
    contradiction = bool(
        not checks["counter_unchanged"]
        or not checks["same_run_directories"]
        or not checks["no_unexpected_new_pane_identity"]
        or not checks["no_unexpected_new_tab_identity"]
        or adopted or reused
        or premature_removal or premature_success
        or premature_without_n or complete_with_backing
        or len(new_tabs) > 1
    )
    return {
        "settled": positive_complete or contradiction,
        "positive_complete": positive_complete,
        "contradiction_observed": contradiction,
        "premature_removal_observed": premature_removal,
        "premature_complete_observed": premature_success,
        "checks": checks,
        "reasons": reasons,
        "current_run_id": run_id,
        "new_tab_id": n_id,
        "new_pane_id": n_pane_id,
        "new_terminal_id": n_terminal_id,
        "process_a": current_a,
        "process_c": current_c,
        "supervisor_process": supervisor_current,
        "b_present": b_present,
        "origin_absent": origin_absent,
    }


def subscribe_events(socket_path: str) -> tuple[socket.socket, list[dict[str, Any]], list[str], bytearray]:
    stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stream.settimeout(8)
    stream.connect(socket_path)
    request = {
        "id": f"sole-events-{os.getpid()}-{time.time_ns()}",
        "method": "events.subscribe",
        "params": {"subscriptions": [
            {"type": "tab.created"}, {"type": "pane.created"}, {"type": "pane.closed"},
        ]},
    }
    stream.sendall(json.dumps(request).encode("utf-8") + b"\n")
    buffer = bytearray()
    while b"\n" not in buffer:
        data = stream.recv(65536)
        if not data:
            raise RuntimeError("events.subscribe ended before acknowledgment")
        buffer.extend(data)
    line, _, rest = buffer.partition(b"\n")
    ack = json.loads(line.decode("utf-8"))
    if ack.get("error") or (ack.get("result") or {}).get("type") != "subscription_started":
        raise RuntimeError(f"events.subscribe failed: {ack}")
    stream.setblocking(False)
    return stream, [], [], bytearray(rest)


def drain_events(stream: socket.socket, events: list[dict[str, Any]], errors: list[str], buffer: bytearray) -> None:
    while True:
        try:
            data = stream.recv(65536)
        except BlockingIOError:
            break
        except OSError as error:
            errors.append(f"event receive failed: {error}")
            break
        if not data:
            errors.append("event subscription EOF")
            break
        buffer.extend(data)
    while b"\n" in buffer:
        line, _, rest = buffer.partition(b"\n")
        buffer[:] = rest
        if not line.strip():
            continue
        try:
            events.append(json.loads(line.decode("utf-8")))
        except (ValueError, UnicodeDecodeError) as error:
            errors.append(f"invalid event line: {error}")


def watch_command(args: argparse.Namespace) -> int:
    capture = args.capture
    baseline = read_json(args.baseline) if args.baseline else None
    subscription_path = capture / "observer-subscription.json"
    if not isinstance(baseline, dict):
        write_json(subscription_path, {"started": False, "pid": os.getpid(),
                                       "error": "readable baseline observer JSON required"})
        return 1
    try:
        reader = HerdrReader(args.session)
        reader.load_session()
        stream, events, event_errors, event_buffer = subscribe_events(reader.socket_path)
    except (OSError, RuntimeError, ValueError, Exception) as error:
        write_json(subscription_path, {"started": False, "pid": os.getpid(), "error": str(error)})
        return 1
    write_json(subscription_path, {
        "started": True, "pid": os.getpid(), "time": time.time(), "time_ns": time.time_ns(),
        "socket_path": reader.socket_path, "session_name": args.session,
        "event_types": ["tab.created", "pane.created", "pane.closed"],
    })
    deadline = time.monotonic() + 30.0
    index = 0
    last: dict[str, Any] | None = None
    try:
        while True:
            index += 1
            drain_events(stream, events, event_errors, event_buffer)
            try:
                state = gather_state(args)
                assessment = evaluate_sole_close(state, baseline, args)
                state = {**state, "close_assessment": assessment,
                         "settled": bool(assessment.get("settled")),
                         "subscription": read_json(subscription_path),
                         "events_seen": len(events), "event_errors_seen": list(event_errors)}
                last = state
                write_json(capture / f"observer-post-close-{index:03d}.json", state)
                if assessment.get("settled"):
                    break
            except (OSError, ValueError, KeyError) as error:
                last = {"command": "watch", "label": args.label, "time": time.time(),
                        "time_ns": time.time_ns(), "settled": False, "observer_error": str(error)}
            if time.monotonic() >= deadline:
                break
            time.sleep(0.5)
    finally:
        drain_events(stream, events, event_errors, event_buffer)
        stream.close()
        if last is None:
            last = {"command": "watch", "label": args.label, "time": time.time(),
                    "time_ns": time.time_ns(), "settled": False, "observer_error": "no observation gathered"}
        final = {**last, "settled": bool((last.get("close_assessment") or {}).get("settled")),
                 "events_seen": len(events), "event_errors_seen": list(event_errors)}
        write_json(capture / "observer-post-close.json", final)
        write_json(capture / "observer-events.json", {
            "session_name": args.session,
            "subscription": read_json(subscription_path),
            "events": events,
            "errors": event_errors,
            "captured_at": time.time(),
            "captured_at_ns": time.time_ns(),
        })
        print(json.dumps({"output": str(capture / "observer-post-close.json"),
                          "settled": bool(final.get("settled")), "polls": index}))
    return 0


def start_watch(args: argparse.Namespace) -> int:
    capture = args.capture
    subscription_path = capture / "observer-subscription.json"
    subscription_path.unlink(missing_ok=True)
    (capture / "observer-post-close.json").unlink(missing_ok=True)
    (capture / "observer-events.json").unlink(missing_ok=True)
    argv = [
        sys.executable, os.path.abspath(__file__), "watch",
        "--session", args.session,
        "--capture", str(args.capture),
        "--label", args.label,
        "--workspace-id", args.workspace_id,
        "--origin-tab-id", args.origin_tab_id,
        "--origin-pane-id", args.origin_pane_id,
        "--baseline", str(args.baseline),
    ]
    if args.fixture_record:
        argv += ["--fixture-record", str(args.fixture_record)]
    stdout = open(capture / "observer-watch.stdout", "ab")
    stderr = open(capture / "observer-watch.stderr", "ab")
    try:
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                   start_new_session=True)
    finally:
        stdout.close()
        stderr.close()
    record = proc_record(process.pid)
    write_json(capture / "observer-watch-process.json", {
        "pid": process.pid, "start": record.get("start") if record else None,
        "time": time.time(), "argv": argv,
    })
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        subscription = read_json(subscription_path)
        if isinstance(subscription, dict) and subscription.get("pid") == process.pid:
            if subscription.get("started") is True:
                print(json.dumps({"output": str(subscription_path), "started": True,
                                  "pid": process.pid}))
                return 0
            print(json.dumps({"output": str(subscription_path), "started": False,
                              "pid": process.pid, "error": subscription.get("error")}))
            return 1
        if process.poll() is not None:
            print(json.dumps({"output": str(subscription_path), "started": False,
                              "pid": process.pid, "error": "watch process exited before subscription"}))
            return 1
        time.sleep(0.1)
    print(json.dumps({"output": str(subscription_path), "started": False,
                      "pid": process.pid, "error": "subscription readiness timeout"}))
    return 1


def await_watch(args: argparse.Namespace) -> int:
    capture = args.capture
    record = read_json(capture / "observer-watch-process.json")
    if not isinstance(record, dict) or not record.get("pid") or record.get("start") is None:
        print(json.dumps({"settled": False, "error": "watch process record missing"}))
        return 1
    deadline = time.monotonic() + 35.0
    while time.monotonic() < deadline:
        current = exact_record(record.get("pid"), record.get("start"))
        if current is None:
            break
        time.sleep(0.2)
    else:
        print(json.dumps({"settled": False, "error": "watch process did not exit within bound"}))
        return 2
    final = read_json(capture / "observer-post-close.json")
    settled = bool(isinstance(final, dict) and final.get("settled"))
    print(json.dumps({"output": str(capture / "observer-post-close.json"), "settled": settled}))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("snapshot", "watch", "start-watch", "await-watch"))
    parser.add_argument("--session")
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--label", default="snapshot")
    parser.add_argument("--workspace-id")
    parser.add_argument("--origin-tab-id")
    parser.add_argument("--origin-pane-id")
    parser.add_argument("--fixture-record", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    if not args.capture.is_absolute() or not args.capture.is_dir():
        parser.error("capture must be an existing absolute directory")
    if args.fixture_record is not None and not args.fixture_record.is_absolute():
        parser.error("fixture record must be absolute")
    if args.baseline is not None and not args.baseline.is_absolute():
        parser.error("baseline must be absolute")
    if args.command == "await-watch":
        return await_watch(args)
    for required in ("session", "workspace_id", "origin_tab_id", "origin_pane_id"):
        if not getattr(args, required):
            parser.error(f"{required} is required for {args.command}")
    if args.fixture_record is None:
        parser.error(f"--fixture-record is required for {args.command}")
    if args.command == "snapshot":
        state = gather_state(args)
        state["settled"] = True
        out = args.capture / f"observer-{args.label}.json"
        write_json(out, state)
        print(json.dumps({"output": str(out), "settled": True}))
        return 0
    if args.command == "start-watch":
        if args.baseline is None or not args.baseline.is_absolute():
            parser.error("--baseline absolute path required for start-watch")
        return start_watch(args)
    if args.command == "watch":
        if args.baseline is None or not args.baseline.is_absolute():
            parser.error("--baseline absolute path required for watch")
        return watch_command(args)
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
