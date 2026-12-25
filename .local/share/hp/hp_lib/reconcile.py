"""Independent event helper: current-state ordering, labels and controller focus."""
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from .herdr import ApiError, Herdr, HpError, cli_environment
from .labels import backing_tab_label
from .state import OwnershipError, SessionStore, file_lock, process_identity, process_matches, read_json, validate_dedicated_pane, write_json


def ensure_helper(store, context):
    with file_lock(store.path / "helper-start.lock"):
        existing = read_json(store.path / "helper.json")
        if existing and process_matches(existing.get("process")):
            return
        log_fd = os.open(store.path / "helper.log", os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        try:
            subprocess.Popen([sys.executable, context["launcher"], "_helper", store.socket, str(store.path.parent)], stdin=subprocess.DEVNULL, stdout=log_fd, stderr=log_fd, start_new_session=True, env=cli_environment(store.socket))
        finally:
            os.close(log_fd)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            current = read_json(store.path / "helper.json")
            if current and process_matches(current.get("process")):
                return
            time.sleep(0.05)
        raise HpError("session helper did not publish readiness; no agent started")


def owned_backings(store, api):
    associations = read_json(store.path / "associations.json", {})
    owned = {}
    for origin, association in associations.items():
        # Retained association + live dedicated supervisor, not suffix matching.
        for run in store.runs():
            if run["origin_tab_id"] != origin or run["tab_id"] != association["tab_id"]:
                continue
            ready = read_json(store.run_path(run) / "ready.json")
            if ready is None:
                supervisor = read_json(store.run_path(run) / "supervisor.json")
                ready = {"supervisor": supervisor} if supervisor else None
            try:
                pane = validate_dedicated_pane(store, api, run, ready)
                if pane["tab_id"] == association["tab_id"]:
                    owned[origin] = association
                    break
            except OwnershipError:
                continue
            except ApiError as error:
                if error.kind == "pane_not_found":
                    continue
                raise
    return owned


def reconcile_tabs(store, api):
    with store.lock():
        owned = owned_backings(store, api)
        for origin, association in owned.items():
            tabs = api.tabs(association["workspace_id"])
            by_id = {tab["tab_id"]: tab for tab in tabs}
            if origin in by_id and association["tab_id"] in by_id:
                target = backing_tab_label(by_id[origin]["label"])
                if by_id[association["tab_id"]]["label"] != target:
                    api.call("tab.rename", tab_id=association["tab_id"], label=target)
        for workspace in {value["workspace_id"] for value in owned.values()}:
            tabs = api.tabs(workspace)
            backing_ids = {value["tab_id"] for value in owned.values() if value["workspace_id"] == workspace}
            order = [tab["tab_id"] for tab in tabs]
            desired = [item for item in order if item not in backing_ids] + [item for item in order if item in backing_ids]
            for index, item in enumerate(desired):
                # Fresh read after every move: no stale-index replay after failures.
                current = [tab["tab_id"] for tab in api.tabs(workspace)]
                if current[index] != item:
                    api.call("tab.move", tab_id=item, insert_index=index)
        store.healthy("reconcile")


def route_focus(store, api, pane_id):
    for run in store.runs():
        if run["pane_id"] != pane_id:
            continue
        path = store.run_path(run)
        if read_json(path / "result.json") or read_json(path / "withdrawn.json"):
            return
        with file_lock(path / "controller.lock"):
            controller = read_json(path / "controller.json")
            if not controller or not process_matches(controller.get("process")):
                return
            if controller["pane_id"] == pane_id:
                return
            if any(other["pane_id"] == controller["pane_id"] for other in store.runs()):
                return
            host = next((pane for pane in api.call("pane.list")["panes"] if pane["terminal_id"] == controller["terminal_id"]), None)
            if not host or any(other["pane_id"] == host["pane_id"] for other in store.runs()):
                return
            ready = read_json(path / "ready.json")
            validate_dedicated_pane(store, api, run, ready)
            # The native public API broadcasts this selection to all outer UIs.
            api.call("pane.focus", pane_id=host["pane_id"])
            store.healthy("focus")
        return


def run_helper(socket_path, root):
    store = SessionStore(socket_path, root)
    api = Herdr(socket_path)
    with file_lock(store.path / "helper.lock"):
        write_json(store.path / "helper.json", {"process": process_identity(), "socket": socket_path})
        events = None
        connected = False
        stream = reader = None

        def read_events(source, connection_events):
            try:
                for line in source:
                    event = json.loads(line)
                    if "error" in event:
                        break
                    connection_events.put(event, timeout=1)
            except (OSError, ValueError, queue.Full):
                pass
            finally:
                try:
                    connection_events.put(None, timeout=1)
                except queue.Full:
                    pass

        last_reconcile = 0
        while True:
            # Exit when selected server socket is replaced; do not borrow IDs
            # from a new instance or start/stop any server.
            try:
                if SessionStore(socket_path, root).identity != store.identity:
                    return 0
            except OSError:
                store.warning("reconcile", "server unavailable; correction incomplete")
                time.sleep(1)
                continue
            try:
                if not connected:
                    stream, reader = api.subscribe()
                    # Each reader owns its queue; stale EOF cannot disconnect a
                    # newer subscription after an API failure/recovery.
                    events = queue.Queue(maxsize=2048)
                    threading.Thread(target=read_events, args=(reader, events), daemon=True).start()
                    connected = True
                    last_reconcile = 0
                try:
                    event = events.get(timeout=0.5)
                except queue.Empty:
                    event = {}
                if event is None:
                    connected = False
                    reader.close()
                    stream.close()
                    store.warning("reconcile", "event link lost; correction incomplete")
                    continue
                if event.get("event") == "pane_focused":
                    try:
                        route_focus(store, api, event["data"]["pane_id"])
                    except (HpError, OSError) as error:
                        store.warning("focus", error)
                if event.get("event", "").startswith("tab_") or time.monotonic() - last_reconcile > 2:
                    reconcile_tabs(store, api)
                    last_reconcile = time.monotonic()
            except (HpError, OSError, ValueError) as error:
                store.warning("reconcile", error)
                if stream:
                    import socket
                    try:
                        stream.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    stream.close()
                if reader:
                    reader.close()
                connected = False
                time.sleep(0.5)
