"""Origin identity, authorized relocation and independently retained retirement.

Only the helper classifies origin loss. A terminal relationship and a complete
same-server topology read distinguish a move from destruction; labels do not.
"""
import time

from .herdr import HpError
from .state import (file_lock, process_matches, read_json, refresh_run,
                    validate_dedicated_pane, write_json)


def ready_identity(store, run):
    path = store.run_path(run)
    return (read_json(path / "ready.json") or read_json(path / "admission.json")
            or {"supervisor": read_json(path / "supervisor.json")})


def outcome(store, run, stage, complete=False, reason=None):
    write_json(store.run_path(run) / "retirement-status.json", {
        "run_id": run["id"], "origin_tab_id": run["origin_tab_id"],
        "stage": stage, "complete": complete, "reason": reason,
        "resources": {key: run.get(key) for key in ("workspace_id", "tab_id", "pane_id", "terminal_id")},
        "time": time.time(),
    })


def mark_retired(store, run, evidence):
    path = store.run_path(run)
    with file_lock(path / "admission.lock"):
        if not read_json(path / "retirement.json"):
            write_json(path / "retirement.json", {"run_id": run["id"], "evidence": evidence, "time": time.time()})
        if not (read_json(path / "admission.json") or read_json(path / "ready.json", {}).get("child")):
            write_json(path / "withdrawn.json", {"run_id": run["id"], "reason": "origin retired before original admission"})
        if not read_json(path / "retirement-status.json"):
            outcome(store, run, "requested")


def transfer_origin(store, api, origin, destination, workspace, hosts):
    """Union ownership; the destination's existing backing remains the winner."""
    associations = read_json(store.path / "associations.json", {})
    source = associations.get(origin)
    target = associations.get(destination)
    if not target and source:
        target = dict(source)
        associations[destination] = target
    for run in store.runs():
        if run["origin_tab_id"] != origin or read_json(store.run_path(run) / "retirement.json"):
            continue
        run["origin_tab_id"] = destination
        run["origin_hosts"] = hosts
        run["origin_move"] = {"previous_tab_id": origin, "tab_id": destination, "hosts": hosts}
        if target and run.get("tab_id") != target["tab_id"]:
            run["merge_target"] = target["tab_id"]
        store.save_run(run)
        write_json(store.run_path(run) / "origin-status.json", {
            "run_id": run["id"], "classification": "moved", "relationship": run["origin_move"],
        })
    associations.pop(origin, None)
    write_json(store.path / "associations.json", associations)


def reconcile_origins(store, api, event=None):
    """Resolve complete current relationships, never a timeout or label guess."""
    panes = api.call("pane.list")["panes"]
    by_terminal = {pane["terminal_id"]: pane for pane in panes}
    runs = list(store.runs())
    if event and event.get("event") == "pane_moved":
        data = event.get("data", {})
        previous = data.get("previous_tab_id")
        moved = data.get("pane", {})
        # A partial move never transfers tab ownership, even if a later close
        # has already reached the server before this queued event is consumed.
        if previous and not data.get("closed_tab_id"):
            for run in runs:
                if run["origin_tab_id"] == previous and moved.get("terminal_id") in run.get("origin_hosts", []):
                    run["origin_hosts"] = [host for host in run["origin_hosts"] if host != moved["terminal_id"]]
                    run["partial_move"] = data
                    store.save_run(run)
    for origin in {run["origin_tab_id"] for run in runs}:
        group = [run for run in runs if run["origin_tab_id"] == origin]
        active = [run for run in group if not read_json(store.run_path(run) / "retirement.json")]
        if not active:
            continue
        workspace = active[0]["workspace_id"]
        tabs = api.tabs(workspace)
        if any(tab["tab_id"] == origin for tab in tabs):
            hosts = [pane["terminal_id"] for pane in panes if pane["tab_id"] == origin]
            for run in active:
                # Current witnesses for the surviving origin, not controller ownership.
                if run.get("origin_hosts") != hosts:
                    run["origin_hosts"] = hosts
                    store.save_run(run)
            continue
        hosts = set(host for run in active for host in run.get("origin_hosts", []))
        relocated = [by_terminal[host] for host in hosts if host in by_terminal]
        destinations = {pane["tab_id"] for pane in relocated}
        known_backings = {run.get("tab_id") for run in runs}
        if (len(destinations) == 1 and relocated and len(relocated) == len(hosts) and origin not in destinations
                and all(pane["workspace_id"] == workspace for pane in relocated)
                and next(iter(destinations)) not in known_backings):
            destination = next(iter(destinations))
            destination_hosts = [pane["terminal_id"] for pane in panes if pane["tab_id"] == destination]
            transfer_origin(store, api, origin, destination, workspace, destination_hosts)
        elif hosts and not relocated:
            # Complete same-server reads exclude every previously witnessed host.
            evidence = {"classification": "closed", "origin_tab_id": origin,
                        "host_terminals": sorted(hosts), "observed_tab_ids": [tab["tab_id"] for tab in tabs]}
            for run in active:
                mark_retired(store, run, evidence)
        else:
            for run in active:
                write_json(store.run_path(run) / "origin-status.json", {
                    "run_id": run["id"], "classification": "unresolved",
                    "origin_tab_id": origin, "host_terminals": sorted(hosts),
                    "observed_hosts": relocated, "reason": "insufficient supported origin relocation/destruction relationship",
                })


def consolidate_backing_panes(store, api):
    for run in store.runs():
        path = store.run_path(run)
        if not run.get("merge_target") or read_json(path / "retirement.json"):
            continue
        try:
            target = run["merge_target"]
            ready = ready_identity(store, run)
            move = read_json(path / "move.json")
            if move:
                current = next((pane for pane in api.call("pane.list")["panes"]
                                if pane["terminal_id"] == run["terminal_id"]), None)
                if current and current["tab_id"] == target and current["workspace_id"] == run["workspace_id"]:
                    # Only our previously retained exact source->target operation authorizes refresh.
                    from .state import validate_pane_location
                    validate_pane_location(api, {**run, **{key: current[key] for key in ("pane_id", "tab_id")}}, ready)
                    run.update({key: current[key] for key in ("pane_id", "tab_id")})
                    run.pop("merge_target", None)
                    store.save_run(run)
                    write_json(path / "move-status.json", {"run_id": run["id"], "complete": True, "pane": current})
                    continue
            source = validate_dedicated_pane(store, api, run, ready)
            destination = api.call("layout.export", tab_id=target)["layout"]["focused_pane_id"]
            # Verify target still belongs to this destination origin, not a label match.
            target_run = next((other for other in store.runs()
                               if other["origin_tab_id"] == run["origin_tab_id"] and other.get("tab_id") == target), None)
            if not target_run:
                raise HpError("merge target has no retained owned run")
            validate_dedicated_pane(store, api, target_run, ready_identity(store, target_run))
            write_json(path / "move.json", {"run_id": run["id"], "source": source,
                                           "target_tab_id": target, "terminal_id": run["terminal_id"]})
            try:
                api.call("pane.move", pane_id=source["pane_id"], destination={
                    "type": "tab", "tab_id": target, "target_pane_id": destination, "split": "down"}, focus=False)
            except (HpError, OSError):
                # Completion is resolved from the terminal's current location next pass.
                pass
        except (HpError, OSError, StopIteration) as error:
            write_json(path / "move-status.json", {"run_id": run["id"], "complete": False, "reason": str(error)})


def request_stop(store, run):
    path = store.run_path(run)
    with file_lock(path / "admission.lock"):
        admission = read_json(path / "admission.json") or read_json(path / "ready.json")
        if not admission:
            write_json(path / "withdrawn.json", {"run_id": run["id"], "reason": "launch withdrawn before admission"})
            return True
        write_json(path / "stop.json", {"run_id": run["id"]})
    result = read_json(path / "stop-result.json")
    return bool(result and result.get("complete") and result.get("original_reaped")
                and result.get("run_id") == run["id"] and result.get("child") == admission.get("child"))


def remove_stopped_pane(store, api, run, retirement=False):
    """Current-state removal, with process completion supplied by the caller."""
    refresh_run(store, run)
    path = store.run_path(run)
    panes = api.call("pane.list")["panes"]
    current = next((pane for pane in panes if pane["terminal_id"] == run["terminal_id"]), None)
    ready = ready_identity(store, run)
    if current is None:
        if process_matches(ready.get("supervisor")):
            raise HpError("terminal removed but dedicated supervisor shutdown not yet established")
        return True
    pane = validate_dedicated_pane(store, api, run, ready)
    try:
        api.call("pane.release_agent", pane_id=pane["pane_id"], source="hp:" + run["id"], agent=run["kind"])
    except (HpError, OSError):
        pass  # presentation release is not process/resource completion
    tabs = api.tabs(run["workspace_id"])
    tab = next(tab for tab in tabs if tab["tab_id"] == pane["tab_id"])
    if len(tabs) == 1 and tab["pane_count"] == 1:
        if not retirement:
            return False  # preserve historical natural-exit sole-pane behavior
        replacement = read_json(path / "replacement.json")
        if replacement and replacement.get("tab_id"):
            if not any(tab["tab_id"] == replacement["tab_id"] for tab in tabs):
                raise HpError("ordinary replacement no longer present; final backing retained")
        else:
            if replacement:
                raise HpError("ordinary replacement creation outcome uncertain; final backing retained")
            write_json(path / "replacement.json", {"before": [tab["tab_id"] for tab in tabs]})
            created = api.call("tab.create", workspace_id=run["workspace_id"], cwd=run["cwd"], focus=False)
            replacement = {"tab_id": created["tab"]["tab_id"], "terminal_id": created["root_pane"]["terminal_id"]}
            write_json(path / "replacement.json", replacement)
            tabs = api.tabs(run["workspace_id"])
            if not any(tab["tab_id"] == replacement["tab_id"] for tab in tabs):
                raise HpError("ordinary replacement existence not confirmed")
    validate_dedicated_pane(store, api, run, ready)
    try:
        api.call("pane.close", pane_id=pane["pane_id"])
    except (HpError, OSError):
        pass  # applied/not-applied is established by current state, not reply
    if any(item["terminal_id"] == run["terminal_id"] for item in api.call("pane.list")["panes"]):
        raise HpError("exact dedicated terminal still present; pane removal incomplete")
    deadline = time.monotonic() + 2
    while process_matches(ready.get("supervisor")):
        if time.monotonic() >= deadline:
            raise HpError("dedicated supervisor shutdown not yet established")
        time.sleep(0.03)
    return True


def advance_retirement(store, api, run):
    path = store.run_path(run)
    try:
        status = read_json(path / "retirement-status.json", {})
        if status.get("complete"):
            return
        # A stopped original's result remains valid across lost close replies.
        stopped = status.get("stage") in ("remove", "complete")
        if not stopped:
            validate_dedicated_pane(store, api, run, ready_identity(store, run))
            if not request_stop(store, run):
                result = read_json(path / "stop-result.json", {})
                outcome(store, run, "stop", reason=result.get("reason") or "awaiting original reap/covered-group termination")
                return
            outcome(store, run, "remove")
            stopped = True
        if remove_stopped_pane(store, api, run, retirement=True):
            outcome(store, run, "complete", complete=True)
    except (HpError, OSError, StopIteration) as error:
        outcome(store, run, "remove" if locals().get("stopped") else "ownership", reason=str(error))


def reconcile_lifecycle(store, api, event=None):
    # Locks protect metadata publication, never await a child's shutdown here.
    with store.lock():
        try:
            reconcile_origins(store, api, event)
        except (HpError, OSError) as error:
            store.warning("origin", error)
            for run in store.runs():
                if not read_json(store.run_path(run) / "retirement.json"):
                    write_json(store.run_path(run) / "origin-status.json", {
                        "run_id": run["id"], "classification": "unresolved",
                        "origin_tab_id": run["origin_tab_id"], "host_terminals": run.get("origin_hosts", []),
                        "reason": f"current origin relationship unavailable: {error}",
                    })
        consolidate_backing_panes(store, api)
    for run in store.runs():
        if read_json(store.run_path(run) / "retirement.json"):
            with file_lock(store.run_path(run) / "cleanup.lock"):
                advance_retirement(store, api, run)
