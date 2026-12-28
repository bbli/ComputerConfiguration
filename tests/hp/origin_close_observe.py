#!/usr/bin/env python3
"""Passive public-API, private-state and /proc observer for ORIGIN-CLOSE-ALL.

This helper performs only public read requests to the named owned Herdr session
and passive file/procfs reads.  It never mutates Herdr, hp state, tmux, Neovim,
or the fixture, and it records observations rather than asserting a verdict.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


class ObserverError(RuntimeError):
    pass


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".observer-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False, default=str)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def proc_record(pid: int | None, *, with_cmdline: bool = True) -> dict[str, Any] | None:
    if not pid:
        return None
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8")
        left, right = raw.rfind("("), raw.rfind(")")
        if left < 0 or right <= left:
            return None
        comm = raw[left + 1 : right]
        fields = raw[right + 2 :].split()
        if len(fields) < 20:
            return None
        result = {
            "pid": int(pid),
            "comm": comm,
            "state": fields[0],
            "ppid": int(fields[1]),
            "pgrp": int(fields[2]),
            "session": int(fields[3]),
            "start": str(fields[19]),
        }
        if with_cmdline:
            try:
                parts = Path(f"/proc/{int(pid)}/cmdline").read_bytes().split(b"\0")
                result["cmdline"] = [part.decode("utf-8", "replace") for part in parts if part]
            except OSError:
                result["cmdline"] = []
        return result
    except (OSError, ValueError, IndexError):
        return None


def exact_record(pid: Any, start: Any) -> dict[str, Any] | None:
    if not pid or start is None:
        return None
    record = proc_record(int(pid))
    if record and record["start"] == str(start):
        return record
    return None


def all_processes() -> dict[int, dict[str, Any]]:
    rows: dict[int, dict[str, Any]] = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            record = proc_record(int(entry.name))
            if record:
                rows[record["pid"]] = record
    return rows


def uses_socket(pid: int, socket_path: str) -> bool:
    if not socket_path:
        return False
    try:
        entries = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return False
    return f"HERDR_SOCKET_PATH={socket_path}".encode() in entries


class HerdrReader:
    def __init__(self, session_name: str):
        self.session_name = session_name
        self.herdr = shutil.which("herdr")
        if not self.herdr:
            raise ObserverError("herdr executable not found")
        self.session_entry: dict[str, Any] | None = None
        self.socket_path = ""
        self.session_dir = ""
        self.api_errors: dict[str, Any] = {}

    def load_session(self) -> None:
        completed = subprocess.run(
            [self.herdr, "session", "list", "--json"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10,
        )
        if completed.returncode != 0:
            raise ObserverError(f"session list failed: {completed.stderr.decode('utf-8','replace')}")
        payload = json.loads(completed.stdout.decode("utf-8"))
        sessions = payload.get("sessions", []) if isinstance(payload, dict) else []
        entry = next((item for item in sessions if isinstance(item, dict) and item.get("name") == self.session_name), None)
        if not entry:
            raise ObserverError(f"owned session entry absent: {self.session_name}")
        self.session_entry = entry
        self.socket_path = str(entry.get("socket_path") or "")
        self.session_dir = str(entry.get("session_dir") or "")

    def rpc(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 8.0) -> Any:
        if not self.socket_path:
            self.load_session()
        stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stream.settimeout(timeout)
        try:
            stream.connect(self.socket_path)
            request = {"id": f"observer:{method}:{time.time_ns()}", "method": method, "params": params or {}}
            stream.sendall(json.dumps(request).encode("utf-8") + b"\n")
            with stream.makefile("rb") as reader:
                line = reader.readline(16 * 1024 * 1024)
            if not line:
                raise ObserverError(f"{method}: empty response")
            payload = json.loads(line.decode("utf-8"))
            if "error" in payload:
                error = payload["error"]
                raise ObserverError(f"{method}: {error.get('code')}: {error.get('message')}")
            if "result" not in payload:
                raise ObserverError(f"{method}: no result")
            return payload["result"]
        finally:
            stream.close()

    def safe(self, key: str, method: str, params: dict[str, Any] | None = None) -> Any:
        try:
            return self.rpc(method, params)
        except (ObserverError, OSError, ValueError) as error:
            self.api_errors[key] = str(error)
            return None

    def snapshot_cli(self) -> Any:
        completed = subprocess.run(
            [self.herdr, "--session", self.session_name, "api", "snapshot"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10,
        )
        if completed.returncode != 0:
            return {"error_status": completed.returncode, "stderr": completed.stderr.decode("utf-8", "replace")}
        try:
            return json.loads(completed.stdout.decode("utf-8"))
        except ValueError:
            return {"invalid_json": completed.stdout.decode("utf-8", "replace")}


def state_root_for(socket_path: str) -> Path | None:
    if not socket_path:
        return None
    try:
        info = os.stat(socket_path)
    except OSError:
        return None
    key = f"{os.path.realpath(socket_path)}:{info.st_dev}:{info.st_ino}"
    digest = hashlib.sha256(key.encode()).hexdigest()[:24]
    base = Path(os.environ.get("XDG_RUNTIME_DIR", f"/tmp/hp-{os.getuid()}")) / "hp"
    return base / digest


def _leaf_command(layout: Any, pane_id: str) -> Any:
    root = layout.get("root") if isinstance(layout, dict) else None
    if not isinstance(root, dict):
        return None
    def find(node: Any) -> Any:
        if not isinstance(node, dict):
            return None
        if node.get("type") == "pane":
            return node if node.get("pane_id") == pane_id else None
        return find(node.get("first")) or find(node.get("second"))
    leaf = find(root)
    return leaf.get("command") if isinstance(leaf, dict) else None


def gather_state(args: argparse.Namespace, *, watch: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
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

    state_run_dirs: list[str] = []
    counter = None
    helper_file = None
    runs: dict[str, Any] = {}
    all_records = all_processes()
    if root:
        runs_root = root / "runs"
        if runs_root.is_dir():
            state_run_dirs = sorted(item.name for item in runs_root.iterdir() if item.is_dir())
        counter = read_json(root / "counter.json")
        helper_file = read_json(root / "helper.json")
        for run_dir in sorted(runs_root.iterdir()) if runs_root.is_dir() else []:
            if not run_dir.is_dir():
                continue
            run_id = run_dir.name
            files: dict[str, Any] = {}
            for name in (
                "run.json", "ready.json", "admission.json", "supervisor.json", "controller.json",
                "withdrawal.json", "withdrawn.json", "result.json", "failure.json", "stop.json",
                "stop-result.json", "retirement.json", "retirement-status.json", "origin-status.json",
                "move.json", "move-status.json", "replacement.json", "presentation-warning.json",
            ):
                path = run_dir / name
                if path.exists():
                    files[name] = read_json(path, {"unreadable": True})
            run = files.get("run.json") if isinstance(files.get("run.json"), dict) else {}
            ready = files.get("ready.json") if isinstance(files.get("ready.json"), dict) else {}
            admission = files.get("admission.json") if isinstance(files.get("admission.json"), dict) else {}
            supervisor_doc = files.get("supervisor.json") if isinstance(files.get("supervisor.json"), dict) else {}
            controller_doc = files.get("controller.json") if isinstance(files.get("controller.json"), dict) else None
            child_identity = ready.get("child") or admission.get("child")
            supervisor_identity = ready.get("supervisor") or supervisor_doc
            controller_identity = controller_doc.get("process") if isinstance(controller_doc, dict) else None
            child_record = exact_record(child_identity.get("pid") if isinstance(child_identity, dict) else None,
                                        child_identity.get("start") if isinstance(child_identity, dict) else None)
            supervisor_record = exact_record(supervisor_identity.get("pid") if isinstance(supervisor_identity, dict) else None,
                                             supervisor_identity.get("start") if isinstance(supervisor_identity, dict) else None)
            controller_record = exact_record(controller_identity.get("pid") if isinstance(controller_identity, dict) else None,
                                             controller_identity.get("start") if isinstance(controller_identity, dict) else None)
            pane_id = run.get("pane_id")
            pane_result = reader.safe(f"pane.get:{run_id}", "pane.get", {"pane_id": pane_id}) if pane_id else None
            pane = pane_result.get("pane") if isinstance(pane_result, dict) else None
            process_result = reader.safe(f"pane.process_info:{run_id}", "pane.process_info", {"pane_id": pane_id}) if pane_id else None
            process_info = process_result.get("process_info") if isinstance(process_result, dict) else None
            layout_result = reader.safe(f"layout.export:{run_id}", "layout.export", {"pane_id": pane_id}) if pane_id else None
            layout = layout_result.get("layout") if isinstance(layout_result, dict) else None
            leaf_command = _leaf_command(layout, pane_id) if pane_id else None
            dedicated_checks = {
                "pane_present": isinstance(pane, dict),
                "pane_terminal_matches": bool(pane and run.get("terminal_id") and pane.get("terminal_id") == run.get("terminal_id")),
                "pane_tab_matches": bool(pane and run.get("tab_id") and pane.get("tab_id") == run.get("tab_id")),
                "pane_workspace_matches": bool(pane and run.get("workspace_id") and pane.get("workspace_id") == run.get("workspace_id")),
                "supervisor_identity_present": bool(supervisor_identity),
                "supervisor_live_non_zombie": bool(supervisor_record and supervisor_record.get("state") != "Z"),
                "child_identity_present": bool(child_identity),
                "child_live_non_zombie": bool(child_record and child_record.get("state") != "Z"),
                "shell_pid_matches_supervisor": bool(process_info and supervisor_identity and process_info.get("shell_pid") == supervisor_identity.get("pid")),
                "command_matches": bool(run.get("command") is not None and leaf_command == run.get("command")),
                "ready_child_matches_admission": bool(ready.get("child") is not None and ready.get("child") == admission.get("child")),
            }
            run_tabs = tabs_by_workspace.get(run.get("workspace_id")) or []
            run_tab = next((tab for tab in run_tabs if isinstance(tab, dict) and tab.get("tab_id") == run.get("tab_id")), None)
            runs[run_id] = {
                "dir": str(run_dir),
                "run": run,
                "files": files,
                "pane": pane,
                "process_info": process_info,
                "layout": layout,
                "leaf_command": leaf_command,
                "tab": run_tab,
                "controller_present": controller_doc is not None,
                "child_record": child_record,
                "supervisor_record": supervisor_record,
                "controller_record": controller_record,
                "dedicated_checks": dedicated_checks,
                "dedicated_ok": all(dedicated_checks.values()),
            }

    helper_identity = helper_file.get("process") if isinstance(helper_file, dict) else None
    helper_record = exact_record(helper_identity.get("pid") if isinstance(helper_identity, dict) else None,
                                 helper_identity.get("start") if isinstance(helper_identity, dict) else None)
    helper_snapshot = {
        "record": helper_file,
        "process": helper_record,
        "live_non_zombie": bool(helper_record and helper_record.get("state") != "Z"),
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

    origin_pane = None
    origin_process_info = None
    origin_layout = None
    origin_text = None
    origin_process_tree: list[dict[str, Any]] = []
    if args.origin_pane_id:
        result = reader.safe("origin.pane.get", "pane.get", {"pane_id": args.origin_pane_id})
        origin_pane = result.get("pane") if isinstance(result, dict) else None
        result = reader.safe("origin.pane.process_info", "pane.process_info", {"pane_id": args.origin_pane_id})
        origin_process_info = result.get("process_info") if isinstance(result, dict) else None
        result = reader.safe("origin.layout.export", "layout.export", {"pane_id": args.origin_pane_id})
        origin_layout = result.get("layout") if isinstance(result, dict) else None
        result = reader.safe("origin.pane.read", "pane.read", {
            "pane_id": args.origin_pane_id, "source": "visible", "format": "text", "strip_ansi": True,
        })
        read = result.get("read") if isinstance(result, dict) else None
        origin_text = read.get("text") if isinstance(read, dict) else None
        root_pid = origin_process_info.get("shell_pid") if isinstance(origin_process_info, dict) else None
        if root_pid:
            children: dict[int, list[int]] = {}
            for pid, record in all_records.items():
                children.setdefault(record["ppid"], []).append(pid)
            pending = [root_pid]
            seen = set()
            while pending:
                pid = pending.pop(0)
                if pid in seen or pid not in all_records:
                    continue
                seen.add(pid)
                origin_process_tree.append(all_records[pid])
                pending.extend(children.get(pid, []))
    origin_nvim = []
    origin_clients = []
    origin_controls = []
    for record in origin_process_tree:
        cmdline = record.get("cmdline") or []
        cmdtext = " ".join(cmdline)
        if any("nvim" in Path(part).name for part in cmdline[:2]) or "nvim" in str(record.get("comm", "")).lower():
            origin_nvim.append(record)
        if hp_bin in cmdtext and "_helper" not in cmdline and "_supervise" not in cmdline:
            origin_clients.append(record)
        if any(word in cmdline for word in ("terminal", "session", "control")):
            origin_controls.append(record)

    ordinary = {}
    if args.ordinary_tab_id:
        tab = None
        for tabs in tabs_by_workspace.values():
            if isinstance(tabs, list):
                found = next((item for item in tabs if isinstance(item, dict) and item.get("tab_id") == args.ordinary_tab_id), None)
                if found:
                    tab = found
                    break
        ordinary["tab"] = tab
        ordinary["panes"] = [pane for pane in panes_global if pane.get("tab_id") == args.ordinary_tab_id]

    watched: dict[str, Any] = {}
    for label, identity in (watch or {}).items():
        if not isinstance(identity, dict):
            watched[label] = {"identity": identity, "current": None}
            continue
        current = exact_record(identity.get("pid"), identity.get("start"))
        watched[label] = {"identity": identity, "current": current, "present": current is not None,
                          "live": bool(current and current.get("state") != "Z")}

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
        "origin": {
            "tab_id": args.origin_tab_id,
            "pane_id": args.origin_pane_id,
            "pane": origin_pane,
            "process_info": origin_process_info,
            "layout": origin_layout,
            "rendered_text": origin_text,
            "process_tree": origin_process_tree,
            "nvim_candidates": origin_nvim,
            "client_candidates": origin_clients,
            "control_candidates": origin_controls,
        },
        "ordinary": ordinary,
        "helper": helper_snapshot,
        "runs": runs,
        "run_dirs": state_run_dirs,
        "counter": counter,
        "owned_processes": owned,
        "watched_processes": watched,
    }


def _origin_ok(state: dict[str, Any], args: argparse.Namespace, previous: dict[str, Any] | None = None) -> tuple[bool, str | None]:
    pane = state["origin"].get("pane")
    if not isinstance(pane, dict):
        return False, "origin pane absent/unreadable"
    if pane.get("pane_id") != args.origin_pane_id or pane.get("tab_id") != args.origin_tab_id:
        return False, "origin pane identity mismatch"
    if args.workspace_id and pane.get("workspace_id") != args.workspace_id:
        return False, "origin pane workspace mismatch"
    tabs = state["tabs_by_workspace"].get(args.workspace_id) if args.workspace_id else None
    if not isinstance(tabs, list) or not any(tab.get("tab_id") == args.origin_tab_id for tab in tabs):
        return False, "origin tab absent"
    if previous is not None:
        old_terminal = (previous.get("origin") or {}).get("pane", {}).get("terminal_id")
        if old_terminal != pane.get("terminal_id"):
            return False, "origin terminal identity changed"
    return True, None


def _ordinary_ok(state: dict[str, Any], args: argparse.Namespace) -> bool:
    if not args.ordinary_tab_id:
        return True
    tab = state["ordinary"].get("tab")
    panes = state["ordinary"].get("panes") or []
    if not isinstance(tab, dict) or tab.get("tab_id") != args.ordinary_tab_id:
        return False
    if args.ordinary_pane_id and not any(p.get("pane_id") == args.ordinary_pane_id for p in panes):
        return False
    if args.ordinary_terminal_id and not any(p.get("terminal_id") == args.ordinary_terminal_id for p in panes):
        return False
    return True


def evaluate_established(
    state: dict[str, Any], args: argparse.Namespace, previous: dict[str, Any] | None = None
) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []
    ok_origin, reason = _origin_ok(state, args, previous)
    checks["origin_identity_preserved"] = ok_origin
    if reason:
        reasons.append(reason)
    checks["ordinary_sibling_preserved"] = _ordinary_ok(state, args)
    if not checks["ordinary_sibling_preserved"]:
        reasons.append("ordinary sibling tab/pane mismatch")
    checks["helper_live"] = bool(state["helper"].get("live_non_zombie"))
    if not checks["helper_live"]:
        reasons.append("helper exact process not live")
    all_dirs = state["run_dirs"]
    checks["expected_run_directory_count"] = len(all_dirs) == args.expected_runs
    if not checks["expected_run_directory_count"]:
        reasons.append(f"run dirs={len(all_dirs)} expected={args.expected_runs}")
    associated = []
    for run_id, entry in state["runs"].items():
        run = entry.get("run") if isinstance(entry.get("run"), dict) else {}
        if run.get("origin_tab_id") == args.origin_tab_id:
            associated.append(run_id)
    checks["associated_run_count"] = len(associated) == args.expected_runs
    if not checks["associated_run_count"]:
        reasons.append(f"associated runs={len(associated)} expected={args.expected_runs}")
    fixture = read_json(Path(args.fixture_record)) if args.fixture_record else None
    checks["fixture_record_present"] = isinstance(fixture, dict) and bool(fixture.get("pid")) and fixture.get("start") is not None
    if not checks["fixture_record_present"]:
        reasons.append("fixture record absent")
    all_established = bool(associated)
    backing_tabs = set()
    backing_panes = set()
    fixture_run_id = None
    for run_id in associated:
        entry = state["runs"][run_id]
        run = entry["run"]
        if not entry.get("dedicated_ok"):
            all_established = False
            reasons.append(f"{run_id}: dedicated identity incomplete")
        files = entry.get("files", {})
        for absent_name in ("result.json", "failure.json", "withdrawn.json", "retirement.json"):
            if absent_name in files:
                all_established = False
                reasons.append(f"{run_id}: pre-close {absent_name} exists")
        backing_tabs.add(run.get("tab_id"))
        backing_panes.add(run.get("pane_id"))
        if fixture and isinstance(fixture, dict):
            child = (entry["files"].get("ready.json") or {}).get("child") or (entry["files"].get("admission.json") or {}).get("child")
            if isinstance(child, dict) and child.get("pid") == fixture.get("pid") and str(child.get("start")) == str(fixture.get("start")):
                fixture_run_id = run_id
    checks["all_runs_established_live_dedicated"] = all_established
    checks["one_owned_backing_tab"] = len(backing_tabs) == 1
    if len(backing_tabs) != 1:
        reasons.append(f"backing tabs={backing_tabs}")
    if len(backing_tabs) == 1:
        backing = next(iter(backing_tabs))
        backing_pane_ids = {pane.get("pane_id") for pane in state["panes_global"] if pane.get("tab_id") == backing}
        checks["backing_contains_only_runs"] = backing_pane_ids == backing_panes
        if backing_pane_ids != backing_panes:
            reasons.append("backing pane set differs from owned runs")
    else:
        checks["backing_contains_only_runs"] = False
    checks["fixture_is_one_run_child"] = fixture_run_id is not None
    if fixture_run_id is None:
        reasons.append("fixture identity does not match a live run child")
    current_run = state["runs"].get(fixture_run_id) if fixture_run_id else None
    current_terminal = ((current_run or {}).get("run") or {}).get("terminal_id")
    tree = state["origin"].get("process_tree") or []
    nvim = [r for r in tree if any("nvim" in Path(part).name for part in (r.get("cmdline") or [])[:2])
            or "nvim" in str(r.get("comm", "")).lower()]
    hp_bin = str(Path(__file__).resolve().parents[2] / ".local" / "bin" / "hp")
    clients = [r for r in tree if hp_bin in " ".join(r.get("cmdline") or [])
               and "_helper" not in (r.get("cmdline") or []) and "_supervise" not in (r.get("cmdline") or [])]
    controls = [r for r in tree if current_terminal in (r.get("cmdline") or [])
                and all(word in (r.get("cmdline") or []) for word in ("terminal", "session", "control"))]
    live = lambda r: r.get("state") != "Z"
    nvim = [r for r in nvim if live(r)]
    clients = [r for r in clients if live(r)]
    controls = [r for r in controls if live(r)]
    checks["nvim_live_in_origin_tree"] = bool(nvim)
    checks["hp_client_live_in_origin_tree"] = bool(clients)
    checks["control_transport_live_for_current_run"] = bool(controls)
    if not nvim:
        reasons.append("no live Neovim in origin process tree")
    if not clients:
        reasons.append("no live hp client in origin process tree")
    if not controls:
        reasons.append("no live terminal control transport for current run")
    checks["origin_foreground_has_nvim"] = any(
        ("nvim" in str(item.get("name", "")).lower()) or any("nvim" in Path(part).name for part in (item.get("argv") or []))
        for item in ((state["origin"].get("process_info") or {}).get("foreground_processes") or [])
    )
    if not checks["origin_foreground_has_nvim"]:
        reasons.append("origin foreground process does not show Neovim")
    settled = all(checks.values())
    return {
        "settled": settled,
        "checks": checks,
        "reasons": reasons,
        "current_run_id": fixture_run_id,
        "current_run_terminal_id": current_terminal,
        "fixture_record": fixture,
        "nvim_candidates": nvim,
        "client_candidates": clients,
        "transport_candidates": controls,
        "origin_terminal_id": (state["origin"].get("pane") or {}).get("terminal_id"),
    }


def evaluate_after_quit(state: dict[str, Any], args: argparse.Namespace, previous: dict[str, Any]) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []
    old_cycle = previous.get("cycle") or {}
    for role in ("nvim_candidates", "client_candidates", "transport_candidates"):
        for record in old_cycle.get(role) or []:
            current = exact_record(record.get("pid"), record.get("start"))
            if current is not None:
                checks[f"{role}:{record.get('pid')}:{record.get('start')}:absent"] = False
                reasons.append(f"{role} exact identity still present for pid {record.get('pid')}")
            else:
                checks[f"{role}:{record.get('pid')}:{record.get('start')}:absent"] = True
    old_terminal = (previous.get("origin") or {}).get("pane", {}).get("terminal_id")
    pane = state["origin"].get("pane") or {}
    checks["origin_pane_present_same_terminal"] = bool(pane and pane.get("terminal_id") == old_terminal
                                                       and pane.get("pane_id") == args.origin_pane_id
                                                       and pane.get("tab_id") == args.origin_tab_id)
    if not checks["origin_pane_present_same_terminal"]:
        reasons.append("origin pane/terminal/tab not preserved after quit")
    tabs = state["tabs_by_workspace"].get(args.workspace_id) if args.workspace_id else None
    checks["origin_tab_present"] = bool(isinstance(tabs, list) and any(t.get("tab_id") == args.origin_tab_id for t in tabs))
    if not checks["origin_tab_present"]:
        reasons.append("origin tab absent after quit")
    checks["ordinary_sibling_preserved"] = _ordinary_ok(state, args)
    if not checks["ordinary_sibling_preserved"]:
        reasons.append("ordinary sibling missing after quit")
    tree = state["origin"].get("process_tree") or []
    hp_bin = str(Path(__file__).resolve().parents[2] / ".local" / "bin" / "hp")
    nvim_in_tree = [r for r in tree if any("nvim" in Path(part).name for part in (r.get("cmdline") or [])[:2])
                    or "nvim" in str(r.get("comm", "")).lower()]
    clients_in_tree = [r for r in tree if hp_bin in " ".join(r.get("cmdline") or [])]
    checks["origin_tree_has_no_nvim"] = not nvim_in_tree
    checks["origin_tree_has_no_hp_client"] = not clients_in_tree
    if nvim_in_tree:
        reasons.append("Neovim process remains in origin process tree")
    if clients_in_tree:
        reasons.append("hp client process remains in origin process tree")
    checks["global_owned_client_control_absent"] = not state["owned_processes"]["client"] and not state["owned_processes"]["control"]
    if not checks["global_owned_client_control_absent"]:
        reasons.append("owned hp client/control remains globally")
    foreground = ((state["origin"].get("process_info") or {}).get("foreground_processes") or [])
    checks["origin_foreground_not_nvim_or_hp"] = not any(
        "nvim" in str(item.get("name", "")).lower()
        or "nvim" in " ".join(item.get("argv") or [])
        or hp_bin in " ".join(item.get("argv") or [])
        for item in foreground
    )
    if not checks["origin_foreground_not_nvim_or_hp"]:
        reasons.append("origin foreground still shows Neovim/hp")
    checks["helper_live"] = bool(state["helper"].get("live_non_zombie"))
    old_runs = previous.get("runs") or {}
    for run_id, old_entry in old_runs.items():
        run = (old_entry.get("run") or {})
        if run.get("origin_tab_id") != args.origin_tab_id:
            continue
        current_entry = state["runs"].get(run_id)
        if not current_entry:
            checks[f"run_preserved:{run_id}"] = False
            reasons.append(f"run directory {run_id} absent after quit")
            continue
        checks[f"run_preserved:{run_id}"] = bool(current_entry.get("dedicated_ok"))
        files = current_entry.get("files") or {}
        for absent_name in ("result.json", "failure.json", "withdrawn.json", "retirement.json", "stop-result.json"):
            present = absent_name in files
            checks[f"no_{absent_name}:{run_id}"] = not present
            if present:
                reasons.append(f"{run_id}: unexpected {absent_name} after local quit")
        if not checks[f"run_preserved:{run_id}"]:
            reasons.append(f"{run_id}: original/supervisor/dedicated identity not preserved live")
    settled = bool(checks) and all(checks.values())
    return {"settled": settled, "checks": checks, "reasons": reasons}


def _run_identity_from_entry(entry: dict[str, Any]) -> dict[str, Any]:
    files = entry.get("files") or {}
    run = entry.get("run") or {}
    ready = files.get("ready.json") or {}
    admission = files.get("admission.json") or {}
    supervisor = ready.get("supervisor") or (files.get("supervisor.json") or {})
    child = ready.get("child") or admission.get("child")
    return {
        "run_id": run.get("id"),
        "origin_tab_id": run.get("origin_tab_id"),
        "workspace_id": run.get("workspace_id"),
        "tab_id": run.get("tab_id"),
        "pane_id": run.get("pane_id"),
        "terminal_id": run.get("terminal_id"),
        "child": child,
        "supervisor": supervisor,
    }


def evaluate_close(state: dict[str, Any], args: argparse.Namespace, baseline: dict[str, Any]) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    reasons: list[str] = []
    baseline_runs = {}
    for run_id, entry in (baseline.get("runs") or {}).items():
        run = entry.get("run") or {}
        if run.get("origin_tab_id") == baseline.get("requested_origin_tab_id"):
            baseline_runs[run_id] = _run_identity_from_entry(entry)
    baseline_run_dirs = set(baseline.get("run_dirs") or [])
    baseline_panes = baseline.get("panes_global") or []
    baseline_pane_keys = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id")) for p in baseline_panes}
    baseline_tab_keys = set()
    for wid, tabs in (baseline.get("tabs_by_workspace") or {}).items():
        for tab in tabs or []:
            baseline_tab_keys.add((tab.get("tab_id"), wid, tab.get("label")))
    current_panes = state.get("panes_global") or []
    current_pane_keys = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id")) for p in current_panes}
    current_tab_keys = set()
    for wid, tabs in (state.get("tabs_by_workspace") or {}).items():
        for tab in tabs or []:
            current_tab_keys.add((tab.get("tab_id"), wid, tab.get("label")))
    target_tabs = {r.get("tab_id") for r in baseline_runs.values()}
    target_panes = {r.get("pane_id") for r in baseline_runs.values()}
    target_terminals = {r.get("terminal_id") for r in baseline_runs.values()}
    origin_tab = baseline.get("requested_origin_tab_id")
    origin_pane = baseline.get("requested_origin_pane_id")
    origin_terminal = ((baseline.get("origin") or {}).get("pane") or {}).get("terminal_id")

    stop_ok = {}
    original_absent = {}
    supervisor_absent = {}
    for run_id, identity in baseline_runs.items():
        files = (state.get("runs", {}).get(run_id) or {}).get("files") or {}
        stop = files.get("stop-result.json")
        stop_match = bool(isinstance(stop, dict) and stop.get("run_id") == run_id
                          and stop.get("complete") is True and stop.get("original_reaped") is True
                          and identity.get("child") and stop.get("child") == identity.get("child"))
        stop_ok[run_id] = stop_match
        checks[f"stop_complete_reaped:{run_id}"] = stop_match
        if not stop_match:
            reasons.append(f"{run_id}: matching complete/reaped stop-result absent")
        child = identity.get("child") or {}
        child_present = exact_record(child.get("pid"), child.get("start"))
        original_absent[run_id] = child_present is None
        checks[f"original_exact_absent_including_zombie:{run_id}"] = child_present is None
        if child_present is not None:
            reasons.append(f"{run_id}: original exact pid/start still present state {child_present.get('state')}")
        supervisor = identity.get("supervisor") or {}
        supervisor_record = exact_record(supervisor.get("pid"), supervisor.get("start"))
        supervisor_absent[run_id] = supervisor_record is None
        checks[f"supervisor_exact_absent_including_zombie:{run_id}"] = supervisor_record is None
        if supervisor_record is not None:
            reasons.append(f"{run_id}: supervisor exact pid/start still present state {supervisor_record.get('state')}")

    checks["no_target_terminal_or_pane_in_global_panes"] = not any(
        pane.get("terminal_id") in target_terminals or pane.get("pane_id") in target_panes
        for pane in current_panes
    )
    if not checks["no_target_terminal_or_pane_in_global_panes"]:
        reasons.append("target terminal/pane still in global pane.list")
    checks["no_target_backing_tab_pane"] = not any(pane.get("tab_id") in target_tabs for pane in current_panes)
    if not checks["no_target_backing_tab_pane"]:
        reasons.append("backing tab still has panes")
    tabs_w = state.get("tabs_by_workspace", {}).get(args.workspace_id)
    checks["workspace_tabs_readable"] = isinstance(tabs_w, list)
    if not isinstance(tabs_w, list):
        reasons.append("workspace W tab list unreadable/absent")
    checks["origin_and_backing_tabs_absent"] = isinstance(tabs_w, list) and not any(
        tab.get("tab_id") == origin_tab or tab.get("tab_id") in target_tabs for tab in tabs_w
    )
    if not checks["origin_and_backing_tabs_absent"]:
        reasons.append("origin/backing tab remains in workspace W")
    checks["ordinary_sibling_preserved"] = _ordinary_ok(state, args)
    if not checks["ordinary_sibling_preserved"]:
        reasons.append("ordinary sibling workspace/tab/pane/terminal not preserved")
    checks["same_run_directories"] = set(state.get("run_dirs") or []) == baseline_run_dirs
    if not checks["same_run_directories"]:
        reasons.append("run directory set changed/new run UUID present")
    checks["counter_unchanged"] = state.get("counter") == baseline.get("counter")
    if not checks["counter_unchanged"]:
        reasons.append("counter.json changed")
    checks["no_new_pane_identity"] = not (current_pane_keys - baseline_pane_keys)
    if not checks["no_new_pane_identity"]:
        reasons.append("new pane/terminal identity present")
    checks["no_new_tab_identity"] = not (current_tab_keys - baseline_tab_keys)
    if not checks["no_new_tab_identity"]:
        reasons.append("new tab identity present")
    checks["no_owned_client_or_control_process"] = not state["owned_processes"]["client"] and not state["owned_processes"]["control"]
    if not checks["no_owned_client_or_control_process"]:
        reasons.append("owned hp client/control process still present")

    tabs_w_present = isinstance(tabs_w, list)
    target_backing_tab_removed = bool(tabs_w_present and not any(
        tab.get("tab_id") in target_tabs for tab in tabs_w
    ))
    removal_observed = bool(
        checks["no_target_terminal_or_pane_in_global_panes"]
        or checks["no_target_backing_tab_pane"]
        or target_backing_tab_removed
    )
    premature_removal = bool(removal_observed and (
        any(exact_record((i.get("child") or {}).get("pid"), (i.get("child") or {}).get("start")) is not None
            for i in baseline_runs.values())
        or not all(stop_ok.values())
    ))
    checks["no_premature_removal_before_original_stop"] = not premature_removal
    if premature_removal:
        reasons.append("target backing/terminal disappeared before matching complete/reaped stop evidence")
    contradiction = (
        not checks["same_run_directories"] or not checks["counter_unchanged"]
        or not checks["no_new_pane_identity"] or not checks["no_new_tab_identity"]
        or not checks["ordinary_sibling_preserved"] or not checks["workspace_tabs_readable"]
        or premature_removal
    )
    positive_complete = all(checks.values())
    finished = positive_complete or bool(contradiction)
    return {
        "settled": finished,
        "positive_complete": positive_complete,
        "contradiction_observed": bool(contradiction),
        "checks": checks,
        "reasons": reasons,
        "premature_removal_observed": premature_removal,
        "baseline_run_ids": sorted(baseline_runs),
    }


def watch_identities_for_close(baseline: dict[str, Any]) -> dict[str, dict[str, Any]]:
    watch = {}
    origin = ((baseline.get("origin") or {}).get("pane") or {})
    if origin.get("terminal_id"):
        pass
    for run_id, entry in (baseline.get("runs") or {}).items():
        run = entry.get("run") or {}
        if run.get("origin_tab_id") != baseline.get("requested_origin_tab_id"):
            continue
        identity = _run_identity_from_entry(entry)
        if isinstance(identity.get("child"), dict):
            watch[f"child:{run_id}"] = identity["child"]
        if isinstance(identity.get("supervisor"), dict):
            watch[f"supervisor:{run_id}"] = identity["supervisor"]
    return watch


def watch_identities_for_quit(previous: dict[str, Any]) -> dict[str, dict[str, Any]]:
    watch = {}
    for role in ("nvim_candidates", "client_candidates", "transport_candidates"):
        for record in (previous.get("cycle") or {}).get(role) or []:
            watch[f"{role}:{record.get('pid')}:{record.get('start')}"] = {
                "pid": record.get("pid"), "start": record.get("start")
            }
    return watch


def emit(args: argparse.Namespace, state: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    if extra:
        state.update(extra)
    if args.requested_origin_tab_id:
        state["requested_origin_tab_id"] = args.requested_origin_tab_id
    if args.requested_origin_pane_id:
        state["requested_origin_pane_id"] = args.requested_origin_pane_id
    return state


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("snapshot", "wait-established", "wait-after-quit", "wait-close"))
    parser.add_argument("--session", required=True)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--workspace-id")
    parser.add_argument("--origin-tab-id")
    parser.add_argument("--origin-pane-id")
    parser.add_argument("--ordinary-tab-id")
    parser.add_argument("--ordinary-pane-id")
    parser.add_argument("--ordinary-terminal-id")
    parser.add_argument("--fixture-record")
    parser.add_argument("--expected-runs", type=int)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    if not args.capture.is_absolute() or not args.capture.is_dir():
        parser.error("capture must be an existing absolute directory")
    args.requested_origin_tab_id = args.origin_tab_id
    args.requested_origin_pane_id = args.origin_pane_id
    if getattr(args, "previous", None) is not None and not args.previous.is_absolute():
        parser.error("previous path must be absolute")
    if getattr(args, "baseline", None) is not None and not args.baseline.is_absolute():
        parser.error("baseline path must be absolute")
    if args.command == "snapshot":
        state = gather_state(args)
        output = emit(args, state, {"settled": True})
        path = args.capture / f"observer-{args.label}.json"
        write_json(path, output)
        print(json.dumps({"output": str(path), "settled": True}))
        return 0

    deadline = time.monotonic() + 30.0
    index = 0
    previous = read_json(args.previous) if getattr(args, "previous", None) else None
    baseline = read_json(args.baseline) if getattr(args, "baseline", None) else None
    if args.command == "wait-after-quit" and not isinstance(previous, dict):
        parser.error("wait-after-quit requires readable --previous established observer JSON")
    if args.command == "wait-close" and not isinstance(baseline, dict):
        parser.error("wait-close requires readable --baseline pre-close observer JSON")
    watch = {}
    if args.command == "wait-after-quit":
        watch = watch_identities_for_quit(previous)
    elif args.command == "wait-close":
        watch = watch_identities_for_close(baseline)
    last = None
    while True:
        index += 1
        try:
            state = gather_state(args, watch=watch)
            if args.command == "wait-established":
                if not args.expected_runs or not args.fixture_record or not args.origin_tab_id or not args.origin_pane_id:
                    parser.error("wait-established requires --expected-runs --fixture-record --origin-tab-id --origin-pane-id")
                evaluation = evaluate_established(state, args, previous)
                extra = {"cycle": evaluation}
            elif args.command == "wait-after-quit":
                evaluation = evaluate_after_quit(state, args, previous)
                extra = {"after_quit": evaluation}
            else:
                evaluation = evaluate_close(state, args, baseline)
                extra = {"close_assessment": evaluation}
            extra = {**extra, "settled": bool(evaluation.get("settled"))}
            output = emit(args, state, extra)
            last = output
            if args.command == "wait-close":
                write_json(args.capture / f"observer-post-close-{index:03d}.json", output)
            if evaluation.get("settled"):
                break
        except (ObserverError, OSError, ValueError) as error:
            last = {"command": args.command, "label": args.label, "time": time.time(),
                    "settled": False, "observer_error": str(error)}
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    if last is None:
        last = {"command": args.command, "label": args.label, "time": time.time(),
                "settled": False, "observer_error": "no observation gathered"}
    path = args.capture / f"observer-{args.label}.json"
    write_json(path, last)
    print(json.dumps({"output": str(path), "settled": bool(last.get("settled")), "polls": index}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
