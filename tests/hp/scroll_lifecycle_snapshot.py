#!/usr/bin/env python3
"""Provenance and passive multi-context snapshot support for LIFE-REATTACH."""
from __future__ import annotations

import argparse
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
    try:
        completed = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        status = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as error:
        status = "timeout"
        stdout, stderr = error.stdout or b"", error.stderr or b""
    ended = time.time()
    stem = capture / prefix
    Path(str(stem) + ".stdout").write_bytes(stdout)
    Path(str(stem) + ".stderr").write_bytes(stderr)
    Path(str(stem) + ".status").write_text(str(status) + "\n", encoding="utf-8")
    return {"argv": argv, "status": status, "time": started, "ended_time": ended,
            "stdout": stdout, "stderr": stderr}


def parse_json(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        return None


def socket_call(path: str, method: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    request = {"id": f"lifecycle:{method}:{time.time_ns()}", "method": method, "params": params}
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
        "tests/hp/scroll_lifecycle_fixture.py",
        "tests/hp/scroll_lifecycle_observer.vim",
        "tests/hp/scroll_lifecycle_wrapper.py",
        "tests/hp/scroll_lifecycle_setup.py",
        "tests/hp/scroll_lifecycle_snapshot.py",
        "tests/hp/scroll_lifecycle_action.py",
        "tests/hp/scroll_lifecycle_wait.py",
        "tests/hp/test_scroll_lifecycle.py",
    ]
    hashes = {}
    missing = []
    empty = []
    for relative in files:
        path = repo / relative
        if not path.is_file():
            missing.append(relative)
            continue
        if path.stat().st_size == 0:
            empty.append(relative)
        hashes[relative] = common.sha256_file(path)
    caches = sorted(str(path.relative_to(repo)) for path in repo.rglob("__pycache__") if path.is_dir())
    value = {
        "repo": str(repo),
        "git_head": head,
        "git_status_porcelain": status.splitlines(),
        "files_sha256": hashes,
        "missing": missing,
        "empty": empty,
        "pycache_at_provenance": caches,
        "time": time.time(),
    }
    common.atomic_json(capture / "lifecycle-provenance.json", value)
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
        result = run_capture(capture, f"lifecycle-{label}-{name}", argv, timeout)
        commands[name] = result
        return result

    cmd("sessions", [herdr, "session", "list", "--json"])
    session_entries = parse_json(commands["sessions"]["stdout"])
    session_entry = None
    if isinstance(session_entries, dict):
        for entry in session_entries.get("sessions") or []:
            if isinstance(entry, dict) and entry.get("name") == session:
                session_entry = entry
                break
    cmd("api-snapshot", [*session_args, "api", "snapshot"])
    snapshot_payload = parse_json(commands["api-snapshot"]["stdout"]) or {}
    snapshot_value = (snapshot_payload.get("result") or {}).get("snapshot") or {}
    for role in ("old", "new", "b"):
        pane = roles[role]["pane_id"]
        cmd(f"{role}-pane-get", [*session_args, "pane", "get", pane])
        cmd(f"{role}-process-info", [*session_args, "pane", "process-info", "--pane", pane])
        cmd(f"{role}-pane-read", [*session_args, "pane", "read", pane, "--source", "visible", "--format", "text"])
    cmd("outer-capture", [tmux, "-L", bindings["tmux_socket"], "capture-pane", "-p", "-t", bindings["tui_pane"]])
    cmd("outer-message", [tmux, "-L", bindings["tmux_socket"], "display-message", "-p", "-t", bindings["tui_pane"], "#{session_id} #{pane_id} #{pane_pid}"])

    panes_read = {}
    for role in ("old", "new", "b"):
        raw = parse_json(commands[f"{role}-pane-read"]["stdout"])
        if isinstance(raw, dict):
            result = raw.get("result") or {}
            read = result.get("read", result)
            panes_read[role] = read.get("text", "") if isinstance(read, dict) else ""
        else:
            panes_read[role] = commands[f"{role}-pane-read"]["stdout"].decode("utf-8", "replace")

    observers = {}
    for role in ("old", "new", "b"):
        observer_path = roles[role]["observer"]
        records, malformed = common.observer_records(observer_path)
        observers[role] = {
            "path": observer_path,
            "exists": Path(observer_path).is_file(),
            "record_count": len(records),
            "malformed": malformed,
            "latest": records[-1] if records else None,
        }

    startup = {
        "A": common.load_json(paths["a_startup"]),
        "B": common.load_json(paths["b_startup"]),
    }
    emitted = {
        "A": common.load_json(paths["a_emitted"]),
        "B": common.load_json(paths["b_emitted"]),
    }
    sizes = {
        "A": common.load_json(paths["a_size"]),
        "B": common.load_json(paths["b_size"]),
    }
    response = common.load_json(paths["a_response"])
    journals = {
        "A": common.parse_fixture_input(paths["a_input"], startup["A"] if isinstance(startup["A"], dict) else None),
        "B": common.parse_fixture_input(paths["b_input"], startup["B"] if isinstance(startup["B"], dict) else None),
    }

    def status_file(path: str) -> dict:
        p = Path(path)
        return {
            "path": path,
            "exists": p.is_file(),
            "raw": p.read_text(encoding="utf-8", errors="replace") if p.is_file() else None,
        }

    statuses = {
        "old": status_file(paths["old_status"]),
        "b": status_file(paths["b_status"]),
        "new": status_file(paths["new_status"]),
    }

    rows = common.all_stats()
    sidecar = {}
    for role in ("old", "new", "b"):
        sidecar[role] = common.load_json(paths[f"{role}_status"] + ".json")

    runs = []
    store = Path(bindings["store"])
    for run_path in common.run_directories(store):
        run = common.load_json(run_path / "run.json")
        config = common.load_json(run_path / "config.json")
        ready = common.load_json(run_path / "ready.json")
        controller_raw = common.load_json(run_path / "controller.json")
        supervisor = common.load_json(run_path / "supervisor.json")
        if not isinstance(run, dict):
            continue
        controller = common.redact(controller_raw) if isinstance(controller_raw, dict) else None
        layout_response = None
        if bindings.get("socket_path") and run.get("pane_id"):
            layout_response = socket_call(bindings["socket_path"], "layout.export", {"pane_id": run["pane_id"]})
            common.atomic_json(capture / f"lifecycle-{label}-layout-{run.get('pane_id', 'unknown')}.json", layout_response)
        runs.append({
            "path": str(run_path),
            "run": run,
            "config": config,
            "ready": ready,
            "supervisor": supervisor,
            "controller": controller,
            "controller_record_present": (run_path / "controller.json").is_file(),
            "flags": {
                name: (run_path / f"{name}.json").is_file()
                for name in ("result", "failure", "withdrawn", "stop")
            },
            "layout_export": layout_response,
        })

    def match_run(startup_record, origin_tab_id):
        if isinstance(startup_record, dict):
            identity = {"pid": startup_record.get("pid"), "start": str(startup_record.get("start"))}
            for item in runs:
                ready = item.get("ready") or {}
                if isinstance(ready, dict) and ready.get("child") == identity:
                    return item
        # pre-launch fallback for an established run by origin tab
        candidates = [item for item in runs if (item.get("run") or {}).get("origin_tab_id") == origin_tab_id]
        return candidates[0] if len(candidates) == 1 else None

    run_a = match_run(startup["A"], roles["old"]["tab_id"])
    run_b = match_run(startup["B"], roles["b"]["tab_id"])

    identity_records: dict[str, dict] = {}
    def add(role: str, pid, start=None):
        if pid is None:
            return
        identity_records[role] = {"pid": int(pid), "start": str(start) if start is not None else None}

    for role, obs in observers.items():
        latest = obs.get("latest")
        if isinstance(latest, dict):
            add(f"nvim_{role}", latest.get("nvim_pid"), rows.get(int(latest.get("nvim_pid")), {}).get("start"))
            add(f"terminal_job_{role}", latest.get("job_pid"), rows.get(int(latest.get("job_pid")), {}).get("start"))
    for role, run_obj in (("A", run_a), ("B", run_b)):
        if not run_obj:
            continue
        ready = run_obj.get("ready") or {}
        if isinstance(ready.get("supervisor"), dict):
            add(f"supervisor_{role}", ready["supervisor"].get("pid"), ready["supervisor"].get("start"))
        if isinstance(ready.get("child"), dict):
            add(f"child_{role}", ready["child"].get("pid"), ready["child"].get("start"))
    for key, record in (("A", startup["A"]), ("B", startup["B"])):
        if isinstance(record, dict):
            add(f"fixture_{key}", record.get("pid"), record.get("start"))

    current_client_role = None
    current_client_target = None
    if run_a:
        controller = run_a.get("controller")
        if isinstance(controller, dict) and isinstance(controller.get("process"), dict):
            pane_id = controller.get("pane_id")
            client_id = controller["process"]
            if pane_id == roles["old"]["pane_id"]:
                role = "old_client"
                current_client_target = "old"
            elif pane_id == roles["new"]["pane_id"]:
                role = "new_client"
                current_client_target = "new"
            else:
                role = f"other_a_client_{pane_id}"
            add(role, client_id.get("pid"), client_id.get("start"))
            backing_terminal = ((run_a.get("config") or {}).get("terminal_id") or (run_a.get("run") or {}).get("terminal_id"))
            controls = common.controls_for_client(rows, client_id, backing_terminal)
            for index, control in enumerate(controls):
                add(f"{role}_control_{index}", control["pid"], control["start"])
            current_client_role = role
    if run_b:
        controller = run_b.get("controller")
        if isinstance(controller, dict) and isinstance(controller.get("process"), dict):
            pane_id = controller.get("pane_id")
            client_id = controller["process"]
            role = "b_client" if pane_id == roles["b"]["pane_id"] else f"other_b_client_{pane_id}"
            add(role, client_id.get("pid"), client_id.get("start"))
            backing_terminal = ((run_b.get("config") or {}).get("terminal_id") or (run_b.get("run") or {}).get("terminal_id"))
            controls = common.controls_for_client(rows, client_id, backing_terminal)
            for index, control in enumerate(controls):
                add(f"{role}_control_{index}", control["pid"], control["start"])

    outer_pid = None
    outer_fields = commands["outer-message"]["stdout"].decode("utf-8", "replace").strip().split()
    if len(outer_fields) >= 3 and outer_fields[2].isdigit():
        outer_pid = int(outer_fields[2])
        add("outer", outer_pid, rows.get(outer_pid, {}).get("start"))

    # Preserve earlier roles (including now-dead displaced client/control) and
    # let current concrete observations override only equal role labels.
    merged: dict[str, dict] = {}
    for prior_path in sorted(capture.glob("lifecycle-*-observation.json")):
        if prior_path.name == f"lifecycle-{label}-observation.json":
            continue
        prior = common.load_json(prior_path)
        if isinstance(prior, dict):
            for item in prior.get("identity_records") or []:
                if isinstance(item, dict) and item.get("label") and item.get("pid") is not None and item.get("start"):
                    merged[item["label"]] = {"pid": int(item["pid"]), "start": str(item["start"])}
    for role, item in identity_records.items():
        if item["start"] is not None:
            merged[role] = item

    identity_facts = []
    for role, item in sorted(merged.items()):
        fact = common.identity_fact(item["pid"], item["start"], role)
        if fact is not None:
            identity_facts.append(fact)
    fact_map = {fact["label"]: fact for fact in identity_facts}

    # Geometry uses actual live process fds and the fixture's own size ledger.
    geometry = {"processes": {}, "fixture_ledger": sizes}
    for role in ("old_client", "new_client", "b_client", "supervisor_A", "supervisor_B", "terminal_job_old", "terminal_job_new", "terminal_job_b"):
        fact = fact_map.get(role)
        if fact:
            geometry["processes"][role] = common.tty_size(fact["pid"], fact["start"])
    for role in ("old", "new", "b"):
        latest = observers[role].get("latest")
        if isinstance(latest, dict):
            geometry[f"observer_{role}"] = {"height": latest.get("height"), "width": latest.get("width")}

    native_logs = []
    session_dir = bindings.get("session_dir")
    if session_dir:
        for filename in ("herdr-client.log", "herdr-server.log", "herdr.log"):
            source = Path(session_dir) / filename
            dest = capture / f"lifecycle-{label}-{filename}"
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
        "screens": {
            "old": panes_read.get("old", ""),
            "new": panes_read.get("new", ""),
            "b": panes_read.get("b", ""),
            "outer": commands["outer-capture"]["stdout"].decode("utf-8", "replace"),
        },
        "observers": observers,
        "startup": startup,
        "emitted": emitted,
        "sizes": sizes,
        "response": response,
        "journals": journals,
        "statuses": statuses,
        "wrapper_sidecars": sidecar,
        "runs": runs,
        "run_a_id": (run_a or {}).get("run", {}).get("id"),
        "run_b_id": (run_b or {}).get("run", {}).get("id"),
        "current_client_role": current_client_role,
        "current_client_target": current_client_target,
        "identity_records": [
            {"label": role, "pid": item["pid"], "start": item["start"]}
            for role, item in sorted(merged.items())
        ],
        "identity_facts": identity_facts,
        "geometry": geometry,
        "outer_pid": outer_pid,
        "native_logs": native_logs,
        "command_statuses": {name: value["status"] for name, value in commands.items()},
    }
    output = capture / f"lifecycle-{label}-observation.json"
    common.atomic_json(output, observation)
    print(json.dumps({"label": label, "time": observation["time"], "runs": len(runs), "current_client_role": current_client_role}, indent=2))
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
