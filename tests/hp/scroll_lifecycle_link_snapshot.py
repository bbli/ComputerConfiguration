#!/usr/bin/env python3
"""Provenance and passive multi-boundary snapshot support for LIFE-LINK-ERROR."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scroll_lifecycle_common as common


def run_capture(capture: Path, prefix: str, argv: list[str], timeout: float = 20.0) -> dict:
    started = time.time()
    started_ns = time.time_ns()
    try:
        completed = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        status = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as error:
        status = "timeout"
        stdout, stderr = error.stdout or b"", error.stderr or b""
    ended = time.time()
    ended_ns = time.time_ns()
    stem = capture / prefix
    Path(str(stem) + ".stdout").write_bytes(stdout)
    Path(str(stem) + ".stderr").write_bytes(stderr)
    Path(str(stem) + ".status").write_text(str(status) + "\n", encoding="utf-8")
    return {
        "argv": argv,
        "status": status,
        "time": started,
        "time_ns": started_ns,
        "ended_time": ended,
        "ended_time_ns": ended_ns,
        "stdout": stdout,
        "stderr": stderr,
    }


def parse_json(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return None


def result_of(payload: Any) -> Any:
    return payload.get("result") if isinstance(payload, dict) else None


def find_session(payload: Any, name: str):
    if isinstance(payload, dict):
        for entry in payload.get("sessions") or []:
            if isinstance(entry, dict) and entry.get("name") == name:
                return entry
        if payload.get("name") == name and "running" in payload:
            return payload
        for key in ("result", "session"):
            if key in payload:
                found = find_session(payload[key], name)
                if found:
                    return found
    elif isinstance(payload, list):
        for entry in payload:
            found = find_session(entry, name)
            if found:
                return found
    return None


def socket_call(path: str, method: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    request = {"id": f"lifecycle-link:{method}:{time.time_ns()}", "method": method, "params": params}
    stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stream.settimeout(timeout)
    try:
        stream.connect(path)
        stream.sendall((json.dumps(request, separators=(",", ":")) + "\n").encode("utf-8"))
        data = bytearray()
        while b"\n" not in data:
            chunk = stream.recv(262144)
            if not chunk:
                break
            data.extend(chunk)
        if b"\n" not in data:
            return {"id": request["id"], "error": {"code": "lost", "message": "no complete response"}}
        return json.loads(bytes(data).split(b"\n", 1)[0].decode("utf-8"))
    except Exception as error:
        return {"id": request["id"], "error": {"code": "io", "message": str(error)}}
    finally:
        stream.close()


def layout_leaf_command(root: Any, pane_id: str):
    if not isinstance(root, dict):
        return None
    if root.get("type") == "pane":
        return root.get("command") if root.get("pane_id") == pane_id else None
    for key in ("first", "second"):
        found = layout_leaf_command(root.get(key), pane_id)
        if found is not None:
            return found
    return None


def terminal_source_observation(repo: Path) -> dict:
    relative = ".local/share/hp/hp_lib/terminal.py"
    path = repo / relative
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    tree = ast.parse(text)
    restore = None
    restore_source = None
    enter_source = None
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "RESTORE"
        ):
            restore_source = ast.get_source_segment(text, node)
            try:
                literal = ast.literal_eval(node.value)
            except Exception:
                literal = None
            if isinstance(literal, bytes):
                restore = literal.decode("latin-1")
        if isinstance(node, ast.ClassDef) and node.name == "LocalTerminal":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "__enter__":
                    enter_source = ast.get_source_segment(text, item)
    return {
        "path": relative,
        "sha256": common.sha256_file(path),
        "restore": restore,
        "restore_source": restore_source,
        "enter_source": enter_source,
        "restore_contains_1049": bool(restore is not None and "?1049" in restore),
        "enter_contains_1049h": bool(enter_source is not None and "?1049h" in enter_source),
        "enter_contains_47h": bool(enter_source is not None and "?47h" in enter_source),
        "enter_contains_1047h": bool(enter_source is not None and "?1047h" in enter_source),
        "enter_writes_2004h": bool(enter_source is not None and "?2004h" in enter_source),
    }


def provenance(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    capture = Path(args.capture_dir).resolve()
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, timeout=10).strip()
    status = subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"], text=True, timeout=10)
    files = [
        ".local/bin/hp",
        ".local/share/hp/hp_lib/cli.py",
        ".local/share/hp/hp_lib/client.py",
        ".local/share/hp/hp_lib/output.py",
        ".local/share/hp/hp_lib/supervisor.py",
        ".local/share/hp/hp_lib/terminal.py",
        ".local/share/hp/hp_lib/state.py",
        ".local/share/hp/hp_lib/herdr.py",
        ".config/herdr/config.toml",
        "docs/hp.md",
        "tests/hp/scroll_lifecycle_common.py",
        "tests/hp/scroll_lifecycle_observer.vim",
        "tests/hp/scroll_lifecycle_link_bin/pi",
        "tests/hp/scroll_lifecycle_link_wrapper.py",
        "tests/hp/scroll_lifecycle_link_action.py",
        "tests/hp/scroll_lifecycle_link_setup.py",
        "tests/hp/scroll_lifecycle_link_snapshot.py",
        "tests/hp/scroll_lifecycle_link_wait.py",
        "tests/hp/scroll_lifecycle_link_fault.py",
        "tests/hp/test_scroll_lifecycle.py",
    ]
    hashes = {}
    missing = []
    empty = []
    modes = {}
    for relative in files:
        path = repo / relative
        if not path.is_file():
            missing.append(relative)
            continue
        if path.stat().st_size == 0:
            empty.append(relative)
        hashes[relative] = common.sha256_file(path)
        modes[relative] = oct(path.stat().st_mode & 0o777)
    caches = sorted(str(path.relative_to(repo)) for path in repo.rglob("__pycache__") if path.is_dir())
    value = {
        "repo": str(repo),
        "git_head": head,
        "git_status_porcelain": status.splitlines(),
        "files_sha256": hashes,
        "file_modes": modes,
        "missing": missing,
        "empty": empty,
        "terminal_source": terminal_source_observation(repo),
        "pycache_at_provenance": caches,
        "time": time.time(),
        "time_ns": time.time_ns(),
    }
    common.atomic_json(capture / "lifecycle-link-provenance.json", value)
    print(json.dumps({"repo": str(repo), "head": head, "missing": missing, "empty": empty}, indent=2))
    return 0 if not missing and not empty else 1


def snapshot(args: argparse.Namespace) -> int:
    bindings = common.load_json(args.bindings)
    if not isinstance(bindings, dict):
        raise SystemExit("bindings unavailable")
    capture = Path(bindings["capture_dir"]).resolve()
    label = args.label
    paths = bindings["paths"]
    roles = bindings["roles"]
    herdr = bindings["herdr_bin"]
    tmux = bindings["tmux_bin"]
    session = bindings["session"]
    session_args = [herdr, "--session", session]
    commands: dict[str, dict] = {}

    def cmd(name: str, argv: list[str], timeout: float = 20.0) -> dict:
        result = run_capture(capture, f"lifecycle-link-{label}-{name}", argv, timeout)
        commands[name] = result
        return result

    cmd("sessions", [herdr, "session", "list", "--json"])
    session_entry = find_session(parse_json(commands["sessions"]["stdout"]), session)
    cmd("api-snapshot", [*session_args, "api", "snapshot"])
    snapshot_payload = parse_json(commands["api-snapshot"]["stdout"]) or {}
    snapshot_value = (result_of(snapshot_payload) or {}).get("snapshot") or {}

    for role in ("origin", "sibling"):
        pane = roles[role]["pane_id"]
        cmd(f"{role}-pane-get", [*session_args, "pane", "get", pane])
        cmd(f"{role}-process-info", [*session_args, "pane", "process-info", "--pane", pane])
        cmd(f"{role}-pane-read", [*session_args, "pane", "read", pane, "--source", "visible", "--format", "text"])
        cmd(f"{role}-pane-read-ansi", [*session_args, "pane", "read", pane, "--source", "visible", "--format", "ansi"])

    workspace_id = roles["origin"].get("workspace_id")
    if workspace_id:
        cmd("tabs", [*session_args, "tab", "list", "--workspace", str(workspace_id)])
        cmd("panes", [*session_args, "pane", "list", "--workspace", str(workspace_id)])
    cmd("outer-capture", [tmux, "-L", bindings["tmux_socket"], "capture-pane", "-p", "-t", bindings["tui_pane"]])
    cmd(
        "outer-message",
        [tmux, "-L", bindings["tmux_socket"], "display-message", "-p", "-t", bindings["tui_pane"], "#{session_id} #{pane_id} #{pane_pid}"],
    )

    def parse_pane(role: str) -> dict:
        body = parse_json(commands[f"{role}-pane-get"]["stdout"])
        return (result_of(body) or {}).get("pane") or {}

    origin_pane = parse_pane("origin")
    sibling_pane = parse_pane("sibling")

    def pane_read_text(role: str) -> str:
        raw = parse_json(commands[f"{role}-pane-read"]["stdout"])
        if isinstance(raw, dict):
            result = raw.get("result") or {}
            read = result.get("read", result)
            return read.get("text", "") if isinstance(read, dict) else ""
        return commands[f"{role}-pane-read"]["stdout"].decode("utf-8", "replace")

    observer_path = Path(paths["observer"])
    records, malformed = common.observer_records(observer_path)
    latest_observer = records[-1] if records else None

    startup = common.load_json(paths["startup"])
    emitted = common.load_json(paths["emitted"])
    journal = common.parse_fixture_input(paths["input"], startup if isinstance(startup, dict) else None)

    def status_file(path: str) -> dict:
        p = Path(path)
        return {
            "path": path,
            "exists": p.is_file(),
            "raw": p.read_text(encoding="utf-8", errors="replace") if p.is_file() else None,
            "mtime": p.stat().st_mtime if p.is_file() else None,
        }

    status_info = status_file(paths["status"])
    sidecar = common.load_json(paths["status_sidecar"])
    post_record = common.load_json(paths.get("post"))
    helper_ledgers = {
        name: common.load_json(capture / f"lifecycle-link-action-{name}.json")
        for name in ("fault", "post", "exit")
    }
    cleanup_warning_lines = []
    warning_sources = []
    if isinstance(latest_observer, dict):
        warning_sources.extend(str(line) for line in (latest_observer.get("buffer_lines") or []))
    origin_screen = pane_read_text("origin")
    if origin_screen:
        warning_sources.extend(origin_screen.splitlines())
    for line in warning_sources:
        if "hp: cleanup warning:" in line and line not in cleanup_warning_lines:
            cleanup_warning_lines.append(line)

    rows = common.all_stats()
    runs = []
    store = Path(bindings["store"])
    for run_path in common.run_directories(store):
        run = common.load_json(run_path / "run.json")
        config = common.load_json(run_path / "config.json")
        ready = common.load_json(run_path / "ready.json")
        result = common.load_json(run_path / "result.json")
        controller_raw = common.load_json(run_path / "controller.json")
        supervisor = common.load_json(run_path / "supervisor.json")
        if not isinstance(run, dict):
            continue
        controller = common.redact(controller_raw) if isinstance(controller_raw, dict) else None
        layout_response = None
        layout_command = None
        if bindings.get("socket_path") and run.get("pane_id"):
            layout_response = socket_call(bindings["socket_path"], "layout.export", {"pane_id": run["pane_id"]})
            common.atomic_json(capture / f"lifecycle-link-{label}-layout-{run.get('pane_id', 'unknown')}.json", layout_response)
            layout_body = result_of(layout_response) or {}
            layout = layout_body.get("layout") if isinstance(layout_body, dict) else None
            root = layout.get("root") if isinstance(layout, dict) else None
            layout_command = layout_leaf_command(root, str(run.get("pane_id")))
        runs.append({
            "path": str(run_path),
            "run": run,
            "config": config,
            "ready": ready,
            "result": result,
            "supervisor": supervisor,
            "controller": controller,
            "controller_raw_present": isinstance(controller_raw, dict),
            "controller_record_present": (run_path / "controller.json").is_file(),
            "flags": {
                name: (run_path / f"{name}.json").is_file()
                for name in ("result", "failure", "withdrawn", "stop")
            },
            "layout_export": layout_response,
            "layout_root_command": layout_command,
        })

    def match_run(startup_record):
        if not isinstance(startup_record, dict):
            return None
        identity = {"pid": startup_record.get("pid"), "start": str(startup_record.get("start"))}
        for item in runs:
            ready = item.get("ready") or {}
            if isinstance(ready, dict) and ready.get("child") == identity:
                return item
        return None

    primary_run = match_run(startup)
    backing_pane = ((primary_run or {}).get("config") or {}).get("pane_id") if primary_run else None
    backing_pane_info = {}
    backing_process_info = {}
    backing_screen = ""
    if backing_pane:
        backing_get = cmd("backing-pane-get", [*session_args, "pane", "get", backing_pane])
        backing_pane_info = (result_of(parse_json(backing_get["stdout"])) or {}).get("pane") or {}
        backing_info = cmd("backing-process-info", [*session_args, "pane", "process-info", "--pane", backing_pane])
        backing_process_info = (result_of(parse_json(backing_info["stdout"])) or {}).get("process_info") or {}
        backing_read = cmd("backing-pane-read", [*session_args, "pane", "read", backing_pane, "--source", "visible", "--format", "text"])
        backing_raw = parse_json(backing_read["stdout"])
        if isinstance(backing_raw, dict):
            result = backing_raw.get("result") or {}
            read = result.get("read", result)
            backing_screen = read.get("text", "") if isinstance(read, dict) else ""
        else:
            backing_screen = backing_read["stdout"].decode("utf-8", "replace")

    identity_records: dict[str, dict] = {}
    observed_control_labels: set[str] = set()

    def add(label_name: str, pid, start=None):
        if pid is None:
            return
        if start is None:
            row = rows.get(int(pid))
            start = row.get("start") if row else None
        if start is not None:
            identity_records[label_name] = {"pid": int(pid), "start": str(start)}

    if isinstance(startup, dict):
        add("fixture", startup.get("pid"), startup.get("start"))
    if primary_run:
        ready = primary_run.get("ready") or {}
        if isinstance(ready.get("supervisor"), dict):
            add("supervisor", ready["supervisor"].get("pid"), ready["supervisor"].get("start"))
        if isinstance(ready.get("child"), dict):
            add("child", ready["child"].get("pid"), ready["child"].get("start"))
        controller = primary_run.get("controller") or {}
        if isinstance(controller.get("process"), dict):
            process = controller["process"]
            add("client", process.get("pid"), process.get("start"))
            backing_terminal = ((primary_run.get("config") or {}).get("terminal_id") or (primary_run.get("run") or {}).get("terminal_id"))
            controls = common.controls_for_client(rows, process, backing_terminal)
            for index, control in enumerate(controls):
                control_label = f"control_{index}"
                add(control_label, control["pid"], control["start"])
                observed_control_labels.add(control_label)
    if isinstance(latest_observer, dict):
        add("nvim", latest_observer.get("nvim_pid"))
        add("terminal_job", latest_observer.get("job_pid"))
    outer_fields = commands["outer-message"]["stdout"].decode("utf-8", "replace").strip().split()
    outer_pid = int(outer_fields[2]) if len(outer_fields) >= 3 and outer_fields[2].isdigit() else None
    if outer_pid is not None:
        add("outer", outer_pid)
    sibling_proc = bindings.get("sibling_process") or {}
    add("sibling_process", sibling_proc.get("pid"), sibling_proc.get("start"))
    sibling_shell = bindings.get("sibling_shell") or {}
    if sibling_shell:
        add("sibling_shell", sibling_shell.get("pid"), sibling_shell.get("start"))
    else:
        info = (result_of(parse_json(commands["sibling-process-info"]["stdout"])) or {}).get("process_info") or {}
        if info.get("shell_pid") is not None:
            add("sibling_shell", info.get("shell_pid"))

    merged: dict[str, dict] = {}
    for prior_path in sorted(capture.glob("lifecycle-link-*-observation.json")):
        if prior_path.name == f"lifecycle-link-{label}-observation.json":
            continue
        prior = common.load_json(prior_path)
        if isinstance(prior, dict):
            for item in prior.get("identity_records") or []:
                if isinstance(item, dict) and item.get("label") and item.get("pid") is not None and item.get("start"):
                    merged[item["label"]] = {"pid": int(item["pid"]), "start": str(item["start"])}
            for item in prior.get("identity_facts") or []:
                if isinstance(item, dict) and item.get("is_descendant_of_client") and item.get("label"):
                    observed_control_labels.add(str(item["label"]))
    for label_name, item in identity_records.items():
        merged[label_name] = {"pid": item["pid"], "start": item["start"]}

    identity_facts = []
    for label_name, item in sorted(merged.items()):
        fact = common.identity_fact(item["pid"], item["start"], label_name)
        if fact is not None:
            identity_facts.append(fact)
    # Controls were discovered under a live selected client using
    # controls_for_client's ancestry check; retain that observation in facts.
    for fact in identity_facts:
        if fact["label"] in observed_control_labels:
            fact["is_descendant_of_client"] = True
    fact_map = {item["label"]: item for item in identity_facts}

    panes_payload = result_of(parse_json(commands.get("panes", {}).get("stdout", b""))) or {}
    pane_list = panes_payload.get("panes") if isinstance(panes_payload, dict) else None
    if not isinstance(pane_list, list):
        pane_list = snapshot_value.get("panes") if isinstance(snapshot_value, dict) else []
    workspace_panes = []
    for pane in pane_list or []:
        if isinstance(pane, dict):
            workspace_panes.append({key: pane.get(key) for key in ("pane_id", "workspace_id", "tab_id", "terminal_id", "focused", "label")})
    tabs_payload = result_of(parse_json(commands.get("tabs", {}).get("stdout", b""))) or {}
    tabs = tabs_payload.get("tabs") if isinstance(tabs_payload, dict) else []

    native_logs = []
    session_dir = bindings.get("session_dir")
    if session_dir:
        for filename in ("herdr-client.log", "herdr-server.log", "herdr.log"):
            source = Path(session_dir) / filename
            dest = capture / f"lifecycle-link-{label}-{filename}"
            if source.is_file():
                shutil.copyfile(source, dest)
                native_logs.append({"source": str(source), "dest": str(dest), "exists": True})
            else:
                native_logs.append({"source": str(source), "dest": str(dest), "exists": False})

    observation = {
        "label": label,
        "time": time.time(),
        "time_ns": time.time_ns(),
        "capture_dir": str(capture),
        "bindings": str(Path(args.bindings).resolve()),
        "session": session,
        "session_entry": session_entry,
        "snapshot": snapshot_value,
        "origin_pane": origin_pane,
        "sibling_pane": sibling_pane,
        "origin_process_info": (result_of(parse_json(commands["origin-process-info"]["stdout"])) or {}).get("process_info") or {},
        "sibling_process_info": (result_of(parse_json(commands["sibling-process-info"]["stdout"])) or {}).get("process_info") or {},
        "backing_pane": backing_pane_info,
        "backing_process_info": backing_process_info,
        "screens": {
            "origin": pane_read_text("origin"),
            "sibling": pane_read_text("sibling"),
            "outer": commands["outer-capture"]["stdout"].decode("utf-8", "replace"),
            "backing": backing_screen,
        },
        "observer": {
            "path": str(observer_path),
            "exists": observer_path.is_file(),
            "record_count": len(records),
            "malformed": malformed,
            "latest": latest_observer,
            "time_us": latest_observer.get("time_us") if isinstance(latest_observer, dict) else None,
        },
        "startup": startup,
        "emitted": emitted,
        "post_record": post_record,
        "helper_ledgers": helper_ledgers,
        "journal": journal,
        "status": status_info,
        "wrapper_sidecar": sidecar,
        "cleanup_warning": {
            "present": bool(cleanup_warning_lines),
            "lines": cleanup_warning_lines,
        },
        "runs": runs,
        "primary_run_id": (primary_run or {}).get("run", {}).get("id"),
        "workspace_panes": workspace_panes,
        "tabs": tabs if isinstance(tabs, list) else [],
        "identity_records": [
            {"label": label_name, "pid": item["pid"], "start": item["start"]}
            for label_name, item in sorted(merged.items())
        ],
        "identity_facts": identity_facts,
        "outer_pid": outer_pid,
        "native_logs": native_logs,
        "command_statuses": {name: value["status"] for name, value in commands.items()},
    }
    output = capture / f"lifecycle-link-{label}-observation.json"
    common.atomic_json(output, observation)
    print(json.dumps({
        "label": label,
        "time": observation["time"],
        "runs": len(runs),
        "primary_run_id": observation["primary_run_id"],
        "controller_present": primary_run.get("controller_record_present") if primary_run else False,
        "status_exists": status_info["exists"],
    }, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    prov = sub.add_parser("provenance")
    prov.add_argument("--repo", required=True)
    prov.add_argument("--capture-dir", required=True)
    snap = sub.add_parser("snapshot")
    snap.add_argument("--bindings", required=True)
    snap.add_argument("--label", required=True)
    args = parser.parse_args()
    if args.command == "provenance":
        return provenance(args)
    return snapshot(args)


if __name__ == "__main__":
    raise SystemExit(main())
