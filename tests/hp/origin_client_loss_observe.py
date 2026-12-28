#!/usr/bin/env python3
"""Passive observer for ORIGIN-CLIENT-LOSS.

Extends the existing read-only Herdr/private-state/proc observations with the
helper's fresh reconcile-status boundary and exact pre-loss local identities.
It never sends input, signals a process, or mutates Herdr, hp, tmux or Neovim.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from origin_close_observe import (
    HerdrReader, _ordinary_ok, exact_record, gather_state as gather_base,
    read_json, write_json,
)


RUN_FILES = (
    "run.json", "ready.json", "admission.json", "supervisor.json", "controller.json",
    "withdrawn.json", "result.json", "failure.json", "stop.json", "stop-result.json",
    "retirement.json", "retirement-status.json", "origin-status.json", "move.json",
    "move-status.json", "replacement.json", "presentation-warning.json",
)


def _live(record: Any) -> bool:
    return bool(isinstance(record, dict) and record.get("state") != "Z")


def _base_args(args: argparse.Namespace) -> SimpleNamespace:
    return SimpleNamespace(
        session=args.session,
        capture=args.capture,
        label=args.label,
        workspace_id=args.workspace_id,
        origin_tab_id=args.origin_tab_id,
        origin_pane_id=args.origin_pane_id,
        ordinary_tab_id=args.ordinary_tab_id,
        ordinary_pane_id=args.ordinary_pane_id,
        ordinary_terminal_id=args.ordinary_terminal_id,
        fixture_record=args.fixture_record,
        expected_runs=1,
        previous=None,
        baseline=None,
    )


def _local_watched(established_path: Path | None) -> dict[str, Any]:
    established = read_json(established_path) if established_path else None
    watched: dict[str, Any] = {}
    if not isinstance(established, dict):
        return watched
    for role in ("nvim_candidates", "client_candidates", "transport_candidates"):
        for record in (established.get("cycle") or {}).get(role) or []:
            identity = {"pid": record.get("pid"), "start": record.get("start")}
            current = exact_record(identity["pid"], identity["start"])
            watched[f"{role}:{identity['pid']}:{identity['start']}"] = {
                "identity": identity,
                "current": current,
                "present": current is not None,
                "live": bool(current and current.get("state") != "Z"),
            }
    return watched


def gather_state(args: argparse.Namespace) -> dict[str, Any]:
    state = gather_base(_base_args(args))
    root = Path(state["state_root"]) if state.get("state_root") else None
    reader = HerdrReader(args.session)
    reader.load_session()

    for entry in (state.get("runs") or {}).values():
        run_dir = Path(entry.get("dir") or "")
        mtimes: dict[str, int] = {}
        if run_dir.is_dir():
            for name in RUN_FILES:
                path = run_dir / name
                if path.exists():
                    try:
                        mtimes[name] = path.stat().st_mtime_ns
                    except OSError:
                        pass
        entry["file_mtimes_ns"] = mtimes

    reconcile_path = root / "reconcile-status.json" if root else None
    reconcile_value = read_json(reconcile_path) if reconcile_path else None
    reconcile_mtime = None
    if reconcile_path and reconcile_path.exists():
        try:
            reconcile_mtime = reconcile_path.stat().st_mtime_ns
        except OSError:
            reconcile_mtime = None

    backing_read = None
    target_run = next(
        (entry for entry in (state.get("runs") or {}).values()
         if (entry.get("run") or {}).get("origin_tab_id") == args.origin_tab_id),
        None,
    )
    if target_run:
        pane_id = (target_run.get("run") or {}).get("pane_id")
        if pane_id:
            result = reader.safe("backing.pane.read", "pane.read", {
                "pane_id": pane_id, "source": "visible", "format": "text", "strip_ansi": True,
            })
            if isinstance(result, dict):
                backing_read = result.get("read")

    fixture_path = Path(args.fixture_record) if getattr(args, "fixture_record", None) else None
    fixture_record = read_json(fixture_path) if fixture_path else None
    state["fixture"] = {
        "record_path": str(fixture_path) if fixture_path else None,
        "record": fixture_record,
    }
    state["reconcile_status"] = {
        "path": str(reconcile_path) if reconcile_path else None,
        "value": reconcile_value,
        "mtime_ns": reconcile_mtime,
    }
    state["backing_read"] = backing_read
    state["local_watched"] = _local_watched(
        Path(args.established) if getattr(args, "established", None) else None
    )
    state["api_errors"] = {**state.get("api_errors", {}), **reader.api_errors}
    return state


def _run_from_baseline(baseline: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    origin = baseline.get("requested_origin_tab_id")
    matches = [(run_id, entry) for run_id, entry in (baseline.get("runs") or {}).items()
               if (entry.get("run") or {}).get("origin_tab_id") == origin]
    if len(matches) != 1:
        return None, None
    return matches[0]


def _process_ids(records: Any) -> set[tuple[Any, str]]:
    return {(record.get("pid"), str(record.get("start")))
            for record in (records or []) if isinstance(record, dict)}


def evaluate_post_loss(
    state: dict[str, Any],
    baseline: dict[str, Any],
    args: argparse.Namespace,
    boundary_ns: int | None,
    after: dict[str, Any] | None = None,
) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []
    run_id, base_entry = _run_from_baseline(baseline)
    if not run_id or not isinstance(base_entry, dict):
        return {"settled": True, "positive_complete": False, "contradiction_observed": True,
                "checks": {"one_baseline_run": False}, "reasons": ["baseline must identify one origin run"]}

    base_run = base_entry.get("run") or {}
    base_files = base_entry.get("files") or {}
    base_ready = base_files.get("ready.json") or {}
    base_admission = base_files.get("admission.json") or {}
    a_identity = base_ready.get("child") or base_admission.get("child")
    supervisor_identity = base_ready.get("supervisor") or base_files.get("supervisor.json") or {}
    fixture_record = ((baseline.get("fixture") or {}).get("record") or {})
    if not isinstance(a_identity, dict) or not isinstance(supervisor_identity, dict):
        return {"settled": True, "positive_complete": False, "contradiction_observed": True,
                "checks": {"baseline_original_supervisor_identity": False},
                "reasons": ["baseline original/supervisor identity absent"]}

    checks["owned_session_running_same_identity"] = bool(
        (state.get("session_entry") or {}).get("running") is True
        and state.get("socket_path") == baseline.get("socket_path")
        and state.get("session_dir") == baseline.get("session_dir")
    )
    if not checks["owned_session_running_same_identity"]:
        reasons.append("owned named session identity/running state changed")
    snapshot = state.get("snapshot") or {}
    checks["snapshot_valid"] = bool(snapshot and not snapshot.get("error_status"))
    if not checks["snapshot_valid"]:
        reasons.append("public snapshot invalid/unavailable")
    checks["same_state_root"] = bool(state.get("state_root") and state.get("state_root") == baseline.get("state_root"))

    base_helper = baseline.get("helper") or {}
    helper = state.get("helper") or {}
    base_helper_identity = (base_helper.get("record") or {}).get("process")
    current_helper_identity = (helper.get("record") or {}).get("process")
    checks["same_live_helper_identity"] = bool(
        base_helper_identity and current_helper_identity == base_helper_identity
        and helper.get("live_non_zombie") is True
    )
    if not checks["same_live_helper_identity"]:
        reasons.append("helper identity changed/dead")

    checks["run_directory_set_unchanged"] = set(state.get("run_dirs") or []) == set(baseline.get("run_dirs") or [])
    checks["counter_unchanged"] = state.get("counter") == baseline.get("counter")
    if not checks["run_directory_set_unchanged"]:
        reasons.append("run directory set changed/new hp run UUID")
    if not checks["counter_unchanged"]:
        reasons.append("hp counter changed")

    current_entry = (state.get("runs") or {}).get(run_id) or {}
    current_run = current_entry.get("run") or {}
    checks["same_run_binding_fields"] = all(
        current_run.get(key) == base_run.get(key)
        for key in ("id", "origin_tab_id", "workspace_id", "tab_id", "pane_id", "terminal_id",
                    "command", "socket", "name", "kind")
    )
    if not checks["same_run_binding_fields"]:
        reasons.append("retained run binding fields changed")

    current_a = exact_record(a_identity.get("pid"), a_identity.get("start"))
    current_s = exact_record(supervisor_identity.get("pid"), supervisor_identity.get("start"))
    checks["original_a_live_same_identity"] = bool(
        current_a and current_a.get("state") != "Z"
        and current_a.get("pid") == a_identity.get("pid")
        and str(current_a.get("start")) == str(a_identity.get("start"))
    )
    checks["supervisor_s_live_same_identity"] = bool(
        current_s and current_s.get("state") != "Z"
        and current_s.get("pid") == supervisor_identity.get("pid")
        and str(current_s.get("start")) == str(supervisor_identity.get("start"))
    )
    if not checks["original_a_live_same_identity"]:
        reasons.append("original A no longer live under exact identity")
    if not checks["supervisor_s_live_same_identity"]:
        reasons.append("supervisor S no longer live under exact identity")

    workspace = base_run.get("workspace_id")
    origin_tab = base_run.get("origin_tab_id")
    origin_pane = baseline.get("requested_origin_pane_id")
    base_panes = baseline.get("panes_global") or []
    current_panes = state.get("panes_global") or []
    origin_pane_info = next((p for p in base_panes if p.get("pane_id") == origin_pane), None)
    backing_pane_info = next((p for p in base_panes if p.get("pane_id") == base_run.get("pane_id")), None)
    ordinary_pane_info = next((p for p in base_panes
                               if args.ordinary_pane_id and p.get("pane_id") == args.ordinary_pane_id), None)
    if not origin_pane_info or not backing_pane_info:
        return {"settled": True, "positive_complete": False, "contradiction_observed": True,
                "checks": {"baseline_origin_backing_panes": False},
                "reasons": ["baseline origin/backing pane identities missing"]}

    def same_pane(pane: dict[str, Any] | None) -> bool:
        if not isinstance(pane, dict):
            return False
        key = (pane.get("pane_id"), pane.get("terminal_id"), pane.get("tab_id"), pane.get("workspace_id"))
        return any((p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id")) == key
                   for p in current_panes)

    checks["origin_pane_terminal_tab_workspace_preserved"] = same_pane(origin_pane_info)
    checks["backing_pane_terminal_tab_workspace_preserved"] = same_pane(backing_pane_info)
    if not checks["origin_pane_terminal_tab_workspace_preserved"]:
        reasons.append("origin pane/terminal/tab/workspace identity changed or missing")
    if not checks["backing_pane_terminal_tab_workspace_preserved"]:
        reasons.append("backing pane/terminal/tab/workspace identity changed or missing")
    if ordinary_pane_info:
        checks["ordinary_sibling_public_identity_preserved"] = same_pane(ordinary_pane_info) and _ordinary_ok(state, args)
    else:
        checks["ordinary_sibling_public_identity_preserved"] = _ordinary_ok(state, args)
    if not checks["ordinary_sibling_public_identity_preserved"]:
        reasons.append("ordinary sibling tab/pane/terminal changed or missing")

    tabs_w = (state.get("tabs_by_workspace") or {}).get(workspace)
    checks["workspace_tabs_readable"] = isinstance(tabs_w, list)
    if not isinstance(tabs_w, list):
        reasons.append("workspace tab list unreadable")
        tabs_w = []
    tab_ids_w = {tab.get("tab_id") for tab in tabs_w}
    checks["origin_and_backing_tabs_preserved"] = bool(
        origin_tab in tab_ids_w and base_run.get("tab_id") in tab_ids_w
    )
    if not checks["origin_and_backing_tabs_preserved"]:
        reasons.append("origin or backing tab missing/replaced")

    base_pane_keys = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
                      for p in base_panes}
    current_pane_keys = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
                         for p in current_panes}
    checks["public_pane_identity_set_unchanged"] = current_pane_keys == base_pane_keys
    if not checks["public_pane_identity_set_unchanged"]:
        reasons.append("public pane/terminal/tab/workspace identity set changed")
    base_tab_keys = set()
    for wid, tabs in (baseline.get("tabs_by_workspace") or {}).items():
        for tab in tabs or []:
            base_tab_keys.add((tab.get("tab_id"), wid))
    current_tab_keys = set()
    for wid, tabs in (state.get("tabs_by_workspace") or {}).items():
        for tab in tabs or []:
            current_tab_keys.add((tab.get("tab_id"), wid))
    checks["public_tab_identity_set_unchanged"] = current_tab_keys == base_tab_keys
    if not checks["public_tab_identity_set_unchanged"]:
        reasons.append("public tab/workspace identity set changed")

    owned = state.get("owned_processes") or {}
    base_owned = baseline.get("owned_processes") or {}
    checks["no_owned_hp_client_after_loss"] = not owned.get("client")
    checks["no_owned_control_after_loss"] = not owned.get("control")
    if owned.get("client"):
        reasons.append("owned hp client still present after loss")
    if owned.get("control"):
        reasons.append("owned terminal control still present after loss")
    checks["supervisor_process_set_unchanged"] = _process_ids(owned.get("supervisor")) == _process_ids(base_owned.get("supervisor"))
    checks["helper_process_set_unchanged"] = _process_ids(owned.get("helper")) == _process_ids(base_owned.get("helper"))
    if not checks["supervisor_process_set_unchanged"]:
        reasons.append("supervisor process set changed/new supervisor appeared")
    if not checks["helper_process_set_unchanged"]:
        reasons.append("helper process set changed")

    origin_tree = (state.get("origin") or {}).get("process_tree") or []
    origin_nvim = [r for r in origin_tree
                   if "nvim" in str(r.get("comm", "")).lower()
                   or any("nvim" in Path(part).name for part in (r.get("cmdline") or [])[:2])]
    hp_bin = str(Path(__file__).resolve().parents[2] / ".local" / "bin" / "hp")
    origin_clients = [r for r in origin_tree if hp_bin in " ".join(r.get("cmdline") or [])]
    checks["origin_tree_has_no_nvim"] = not origin_nvim
    checks["origin_tree_has_no_hp_client"] = not origin_clients
    if origin_nvim:
        reasons.append("Neovim still present in origin process tree")
    if origin_clients:
        reasons.append("hp client still present in origin process tree")

    local_watched = state.get("local_watched") or {}
    checks["prior_exact_local_nvim_client_control_absent"] = bool(local_watched) and all(
        entry.get("present") is False and entry.get("current") is None
        for entry in local_watched.values()
    )
    if not checks["prior_exact_local_nvim_client_control_absent"]:
        reasons.append("a prior exact local Neovim/client/control identity remains present")

    files = current_entry.get("files") or {}
    for absent in ("stop.json", "stop-result.json", "retirement.json", "withdrawn.json",
                   "failure.json", "result.json"):
        checks[f"no_{absent}"] = absent not in files
        if absent in files:
            reasons.append(f"unexpected destructive/completion artifact {absent}")
    retirement = files.get("retirement-status.json")
    checks["no_complete_retirement_status"] = not (
        isinstance(retirement, dict) and retirement.get("complete") is True
    )
    if not checks["no_complete_retirement_status"]:
        reasons.append("retirement-status marked complete")
    origin_status = files.get("origin-status.json")
    checks["no_closed_or_moved_origin_status"] = not (
        isinstance(origin_status, dict) and origin_status.get("classification") in ("closed", "moved")
    )
    if not checks["no_closed_or_moved_origin_status"]:
        reasons.append("origin-status classified present origin as closed/moved")

    reconcile = state.get("reconcile_status") or {}
    reconcile_value = reconcile.get("value") or {}
    reconcile_mtime = reconcile.get("mtime_ns")
    checks["helper_reconcile_status_ok"] = bool(
        isinstance(reconcile_value, dict) and reconcile_value.get("ok") is True
    )
    if not checks["helper_reconcile_status_ok"]:
        reasons.append("helper reconcile-status missing or not ok")
    if boundary_ns is not None:
        checks["fresh_reconcile_after_post_loss_boundary"] = bool(
            reconcile_mtime is not None and reconcile_mtime > boundary_ns
        )
        if not checks["fresh_reconcile_after_post_loss_boundary"]:
            reasons.append("no helper reconcile-status update after post-loss boundary")
    else:
        checks["fresh_reconcile_after_post_loss_boundary"] = False
        reasons.append("post-loss boundary timestamp unavailable")
    if after is not None:
        previous_time_ns = after.get("time_ns") or 0
        checks["second_observation_at_least_one_second_later"] = bool(
            (state.get("time_ns") or 0) >= previous_time_ns + 1_000_000_000
        )
        checks["second_fresh_reconcile_after_first_observation"] = bool(
            reconcile_mtime is not None and reconcile_mtime > previous_time_ns
        )
        if not checks["second_observation_at_least_one_second_later"]:
            reasons.append("second observation less than 1s after first")
        if not checks["second_fresh_reconcile_after_first_observation"]:
            reasons.append("no second fresh helper reconcile-status after first observation")

    ki = fixture_record.get("pid") if isinstance(fixture_record, dict) else None
    ks = fixture_record.get("start") if isinstance(fixture_record, dict) else None
    checks["fixture_identity_matches_original_a"] = bool(
        ki == a_identity.get("pid") and str(ks) == str(a_identity.get("start"))
    )
    if not checks["fixture_identity_matches_original_a"]:
        reasons.append("fixture record identity differs from retained original A")

    positive_complete = all(checks.values())
    contradiction = bool(
        not checks["owned_session_running_same_identity"]
        or not checks["same_live_helper_identity"]
        or not checks["run_directory_set_unchanged"]
        or not checks["counter_unchanged"]
        or not checks["same_run_binding_fields"]
        or not checks["original_a_live_same_identity"]
        or not checks["supervisor_s_live_same_identity"]
        or not checks["origin_pane_terminal_tab_workspace_preserved"]
        or not checks["backing_pane_terminal_tab_workspace_preserved"]
        or not checks["ordinary_sibling_public_identity_preserved"]
        or not checks["public_pane_identity_set_unchanged"]
        or not checks["public_tab_identity_set_unchanged"]
        or not checks["no_owned_hp_client_after_loss"]
        or not checks["no_owned_control_after_loss"]
        or not checks["no_stop.json"]
        or not checks["no_stop-result.json"]
        or not checks["no_retirement.json"]
        or not checks["no_withdrawn.json"]
        or not checks["no_failure.json"]
        or not checks["no_result.json"]
        or not checks["no_complete_retirement_status"]
        or not checks["no_closed_or_moved_origin_status"]
    )
    return {
        "settled": positive_complete or contradiction,
        "positive_complete": positive_complete,
        "contradiction_observed": contradiction,
        "checks": checks,
        "reasons": reasons,
        "current_run_id": run_id,
        "original_a": current_a,
        "supervisor_s": current_s,
        "reconcile_status_mtime_ns": reconcile_mtime,
        "reconcile_status_value": reconcile_value,
        "post_loss_boundary_ns": boundary_ns,
    }


def preloss_ready(state: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []
    session = state.get("session_entry") or {}
    checks["session_running"] = session.get("running") is True and bool(state.get("socket_path"))
    checks["snapshot_valid"] = bool(state.get("snapshot") and not state.get("snapshot", {}).get("error_status"))
    helper = state.get("helper") or {}
    checks["helper_live"] = bool(helper.get("live_non_zombie") and (helper.get("record") or {}).get("process"))
    run_matches = [entry for entry in (state.get("runs") or {}).values()
                   if (entry.get("run") or {}).get("origin_tab_id") == args.origin_tab_id]
    checks["one_origin_run"] = len(run_matches) == 1
    if run_matches:
        entry = run_matches[0]
        files = entry.get("files") or {}
        controller = files.get("controller.json") or {}
        controller_process = controller.get("process") if isinstance(controller, dict) else None
        origin_pane = (state.get("origin") or {}).get("pane") or {}
        checks["controller_present_live_origin"] = bool(
            entry.get("controller_present") is True
            and isinstance(controller_process, dict)
            and entry.get("controller_record")
            and entry.get("controller_record").get("pid") == controller_process.get("pid")
            and str(entry.get("controller_record").get("start")) == str(controller_process.get("start"))
            and controller.get("pane_id") == args.origin_pane_id
            and controller.get("terminal_id") == origin_pane.get("terminal_id")
        )
        checks["established_run_live"] = bool(
            _live(entry.get("child_record")) and _live(entry.get("supervisor_record"))
        )
        checks["no_preloss_destructive_artifacts"] = not any(
            name in files for name in ("stop.json", "stop-result.json", "retirement.json",
                                      "withdrawn.json", "failure.json", "result.json")
        )
    origin = state.get("origin") or {}
    checks["origin_nvim_client_control_live"] = bool(
        origin.get("nvim_candidates") and origin.get("client_candidates") and origin.get("control_candidates")
    )
    checks["backing_read_present"] = bool((state.get("backing_read") or {}).get("text"))
    positive = all(checks.values())
    for key, value in checks.items():
        if not value:
            reasons.append(f"pre-loss not ready: {key}")
    return {"settled": positive, "positive_complete": positive, "checks": checks, "reasons": reasons}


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
    parser.add_argument("command", choices=("snapshot", "wait-pre-loss", "wait-post-loss"))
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
    parser.add_argument("--established", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--boundary-ns-file", type=Path)
    parser.add_argument("--after-observation", type=Path)
    args = parser.parse_args()
    if not args.capture.is_absolute() or not args.capture.is_dir():
        parser.error("capture must be an existing absolute directory")
    if args.fixture_record is not None and not args.fixture_record.is_absolute():
        parser.error("fixture record must be absolute")
    for name in ("established", "baseline", "boundary_ns_file", "after_observation"):
        value = getattr(args, name)
        if value is not None and not value.is_absolute():
            parser.error(f"{name} must be absolute")
    for required in ("session", "workspace_id", "origin_tab_id", "origin_pane_id"):
        if not getattr(args, required):
            parser.error(f"{required} is required")

    if args.command == "snapshot":
        state = gather_state(args)
        output = emit(args, state, {"settled": True})
        path = args.capture / f"observer-{args.label}.json"
        write_json(path, output)
        print(json.dumps({"output": str(path), "settled": True}))
        return 0

    if args.command == "wait-pre-loss":
        deadline = time.monotonic() + 30.0
        index = 0
        last: dict[str, Any] | None = None
        while True:
            index += 1
            try:
                state = gather_state(args)
                assessment = preloss_ready(state, args)
                state = emit(args, state, {"pre_loss_ready": assessment,
                                           "settled": bool(assessment.get("settled"))})
                last = state
                if assessment.get("settled"):
                    break
            except (OSError, ValueError, KeyError) as error:
                last = {"command": "wait-pre-loss", "label": args.label, "time": time.time(),
                        "settled": False, "observer_error": str(error)}
            if time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        if last is None:
            last = {"command": "wait-pre-loss", "label": args.label, "time": time.time(),
                    "settled": False, "observer_error": "no observation gathered"}
        path = args.capture / f"observer-{args.label}.json"
        write_json(path, last)
        print(json.dumps({"output": str(path), "settled": bool(last.get("settled")), "polls": index}))
        return 0

    baseline = read_json(args.baseline) if args.baseline else None
    if not isinstance(baseline, dict):
        parser.error("wait-post-loss requires readable --baseline pre-loss observer JSON")
    if not args.boundary_ns_file or not args.boundary_ns_file.exists():
        parser.error("wait-post-loss requires --boundary-ns-file")
    try:
        boundary_ns = int(args.boundary_ns_file.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        parser.error("boundary timestamp is unreadable")
    after = read_json(args.after_observation) if args.after_observation else None
    if args.after_observation and not isinstance(after, dict):
        parser.error("--after-observation must identify readable observer JSON")
    deadline = time.monotonic() + 30.0
    index = 0
    last: dict[str, Any] | None = None
    while True:
        index += 1
        try:
            state = gather_state(args)
            assessment = evaluate_post_loss(state, baseline, args, boundary_ns, after)
            state = emit(args, state, {"post_loss": assessment,
                                       "settled": bool(assessment.get("settled"))})
            last = state
            write_json(args.capture / f"observer-{args.label}-poll-{index:03d}.json", state)
            if assessment.get("settled"):
                break
        except (OSError, ValueError, KeyError) as error:
            last = {"command": "wait-post-loss", "label": args.label, "time": time.time(),
                    "settled": False, "observer_error": str(error)}
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    if last is None:
        last = {"command": "wait-post-loss", "label": args.label, "time": time.time(),
                "settled": False, "observer_error": "no observation gathered"}
    path = args.capture / f"observer-{args.label}.json"
    write_json(path, last)
    print(json.dumps({"output": str(path), "settled": bool(last.get("settled")), "polls": index}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
