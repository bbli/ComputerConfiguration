#!/usr/bin/env python3
"""Passive snapshot/provenance support for KEY-CTRL-B. Sends no input."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".tmp-{os.getpid()}")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def find_session(payload: Any, name: str) -> dict[str, Any] | None:
    if isinstance(payload, dict):
        sessions = payload.get("sessions")
        if isinstance(sessions, list):
            for entry in sessions:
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


def result_of(payload: Any) -> Any:
    return payload.get("result") if isinstance(payload, dict) else None


def parse_payload(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def run_capture(capture: Path, label: str, name: str, argv: list[str], timeout: float = 20.0) -> dict[str, Any]:
    started = time.time()
    try:
        completed = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        status: Any = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as error:
        status = "timeout"
        stdout, stderr = error.stdout or b"", error.stderr or b""
    elapsed = time.time() - started
    stem = capture / f"scroll-input-{label}-{name}"
    stem.with_suffix(".stdout").write_bytes(stdout)
    stem.with_suffix(".stderr").write_bytes(stderr)
    stem.with_suffix(".status").write_text(str(status) + "\n", encoding="utf-8")
    return {
        "argv": argv,
        "status": status,
        "time": time.time(),
        "elapsed": elapsed,
        "stdout_path": str(stem.with_suffix(".stdout")),
        "stderr_path": str(stem.with_suffix(".stderr")),
        "status_path": str(stem.with_suffix(".status")),
        "stdout": stdout,
        "stderr": stderr,
    }


def proc_stat(pid: int) -> dict[str, Any] | None:
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8")
        left = raw.rfind("(")
        right = raw.rfind(")")
        if left < 0 or right < left:
            return None
        fields = raw[right + 2 :].split()
        return {
            "pid": int(pid),
            "comm": raw[left + 1 : right],
            "state": fields[0],
            "ppid": int(fields[1]),
            "start": fields[19],
        }
    except (OSError, IndexError, ValueError):
        return None


def proc_cmdline(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
        return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
    except OSError:
        return []


def all_stats() -> dict[int, dict[str, Any]]:
    rows: dict[int, dict[str, Any]] = {}
    for item in Path("/proc").iterdir():
        if item.name.isdigit():
            facts = proc_stat(int(item.name))
            if facts:
                rows[facts["pid"]] = facts
    return rows


def ancestors(rows: dict[int, dict[str, Any]], pid: int) -> list[int]:
    chain: list[int] = []
    seen: set[int] = set()
    current = int(pid)
    while current in rows and current not in seen:
        seen.add(current)
        chain.append(current)
        parent = rows[current]["ppid"]
        if parent <= 1 or parent == current:
            break
        current = parent
    return chain


def identity_fact(rows: dict[int, dict[str, Any]], expected: dict[str, Any] | None) -> dict[str, Any] | None:
    if not expected or expected.get("pid") is None:
        return None
    pid = int(expected["pid"])
    row = rows.get(pid)
    expected_start = str(expected["start"]) if expected.get("start") is not None else None
    return {
        "pid": pid,
        "expected_start": expected_start,
        "start": str(row["start"]) if row else None,
        "state": row.get("state") if row else None,
        "ppid": row.get("ppid") if row else None,
        "comm": row.get("comm") if row else None,
        "cmdline": proc_cmdline(pid),
        "live": bool(row and row.get("state") != "Z" and (expected_start is None or str(row["start"]) == expected_start)),
        "same_identity": bool(row and (expected_start is None or str(row["start"]) == expected_start)),
    }


def socket_call(socket_path: str, method: str, params: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    import socket
    request_id = f"scroll-input:{method}:{time.time_ns()}"
    stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stream.settimeout(timeout)
    try:
        stream.connect(socket_path)
        stream.sendall((json.dumps({"id": request_id, "method": method, "params": params}) + "\n").encode("utf-8"))
        with stream.makefile("rb") as reader:
            line = reader.readline(16 * 1024 * 1024)
        if not line:
            return {"request_id": request_id, "error": "response lost"}
        return json.loads(line)
    finally:
        stream.close()


def layout_leaf_command(root: Any, pane_id: str) -> list[str] | None:
    if not isinstance(root, dict):
        return None
    if root.get("type") == "pane":
        return root.get("command") if root.get("pane_id") == pane_id else None
    for key in ("first", "second"):
        found = layout_leaf_command(root.get(key), pane_id)
        if found is not None:
            return found
    return None


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: ("[redacted]" if k == "token" else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def write_provenance(args: argparse.Namespace) -> int:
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
        "tests/hp/scroll_input_fixture.py",
        "tests/hp/scroll_input_observer.vim",
        "tests/hp/scroll_input_wait.py",
        "tests/hp/scroll_input_snapshot.py",
        "tests/hp/test_scroll_input.py",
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
        hashes[relative] = sha256(path)
    pycache = sorted(str(path.relative_to(repo)) for path in repo.rglob("__pycache__") if path.is_dir())
    value = {
        "repo": str(repo),
        "git_head": head,
        "git_status_porcelain": status.splitlines(),
        "files_sha256": hashes,
        "missing": missing,
        "empty": empty,
        "pycache_at_provenance": pycache,
        "time": time.time(),
    }
    write_json(capture / "scroll-input-provenance.json", value)
    print(json.dumps({"repo": str(repo), "head": head, "missing": missing, "empty": empty}, indent=2))
    # Runtime caches are reported, not correctness requirements. The actual
    # candidate/support file hashes and executing paths establish provenance.
    return 0 if not missing and not empty else 1


def save_snapshot(args: argparse.Namespace) -> int:
    capture = Path(args.capture_dir).resolve()
    label = args.label
    repo = Path(args.repo).resolve()
    store = Path(args.store).resolve()
    herdr = args.herdr_bin
    tmux = args.tmux_bin
    session = args.session
    origin = args.origin
    commands: dict[str, Any] = {}

    def command(name: str, argv: list[str], timeout: float = 20.0) -> dict[str, Any]:
        outcome = run_capture(capture, label, name, argv, timeout)
        commands[name] = outcome
        return outcome

    command("sessions", [herdr, "session", "list", "--json"])
    session_entries = parse_payload(commands["sessions"]["stdout"])
    session_entry = find_session(session_entries, session)
    session_args = [herdr, "--session", session]
    snapshot_result = command("api-snapshot", [*session_args, "api", "snapshot"])
    origin_result = command("origin-pane", [*session_args, "pane", "get", origin])
    process_result = command("origin-process-info", [*session_args, "pane", "process-info", "--pane", origin])
    agents_result = command("agents", [*session_args, "agent", "list"])
    command("origin-screen-text", [*session_args, "pane", "read", origin, "--source", "visible", "--format", "text"])
    command("origin-screen-ansi", [*session_args, "pane", "read", origin, "--source", "visible", "--format", "ansi"])
    tmux_prefix = [tmux, "-L", args.tmux_socket]
    command("outer-screen", [*tmux_prefix, "capture-pane", "-p", "-t", args.tui_pane])
    command("outer-message", [*tmux_prefix, "display-message", "-p", "-t", args.tui_pane, "#{session_id} #{pane_id} #{pane_pid}"])

    snapshot_payload = parse_payload(snapshot_result["stdout"])
    snapshot_value = result_of(snapshot_payload) or {}
    if isinstance(snapshot_value, dict) and isinstance(snapshot_value.get("snapshot"), dict):
        snapshot_value = snapshot_value["snapshot"]

    origin_payload = parse_payload(origin_result["stdout"])
    origin_pane = (result_of(origin_payload) or {}).get("pane") or {}
    workspace_id = origin_pane.get("workspace_id")
    if workspace_id:
        command("tabs", [*session_args, "tab", "list", "--workspace", str(workspace_id)])
        command("panes", [*session_args, "pane", "list", "--workspace", str(workspace_id)])

    process_payload = parse_payload(process_result["stdout"])
    process_info = (result_of(process_payload) or {}).get("process_info") or {}
    foreground = process_info.get("foreground_processes") or []

    events_path = capture / "scroll-input-nvim-events.jsonl"
    events: list[dict[str, Any]] = []
    if events_path.is_file():
        for line in events_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                events.append(item)
    latest_event = events[-1] if events else None
    latest_by_buffer: dict[str, Any] = {}
    for item in events:
        latest_by_buffer[str(item.get("buffer"))] = item

    rows = all_stats()
    startup = None
    startup_path = capture / "scroll-input-startup.json"
    if startup_path.is_file():
        try:
            startup = json.loads(startup_path.read_text(encoding="utf-8"))
        except ValueError:
            startup = None

    runs: list[dict[str, Any]] = []
    run_dirs = sorted({path.parent for path in store.rglob("run.json")}) if store.is_dir() else []
    for run_path in run_dirs:
        def load(name: str) -> Any:
            file = run_path / name
            if not file.is_file():
                return None
            try:
                return json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
        run = load("run.json")
        config = load("config.json")
        ready = load("ready.json")
        controller_raw = load("controller.json")
        supervisor = load("supervisor.json")
        if not isinstance(run, dict):
            continue
        controller = redact(controller_raw) if isinstance(controller_raw, dict) else None
        controller_process = controller.get("process") if isinstance(controller, dict) else None
        matches_fixture = bool(
            startup and isinstance(ready, dict) and isinstance(ready.get("child"), dict)
            and ready["child"].get("pid") == startup.get("pid")
            and str(ready["child"].get("start")) == str(startup.get("start"))
        )
        controls = []
        if isinstance(controller_process, dict) and controller_process.get("pid") is not None:
            client_pid = int(controller_process["pid"])
            terminal_id = str((config or {}).get("terminal_id") or "")
            for probe_pid in rows:
                if probe_pid == client_pid or client_pid not in ancestors(rows, probe_pid):
                    continue
                cmdline = proc_cmdline(probe_pid)
                cmdtext = " ".join(cmdline)
                if "terminal" in cmdline and "session" in cmdline and "control" in cmdline and (
                    not terminal_id or terminal_id in cmdline or terminal_id in cmdtext
                ):
                    controls.append({
                        "pid": probe_pid,
                        "start": rows[probe_pid]["start"],
                        "state": rows[probe_pid]["state"],
                        "ppid": rows[probe_pid]["ppid"],
                        "cmdline": cmdline,
                        "ancestors_of_client": ancestors(rows, client_pid),
                        "is_descendant_of_client": True,
                    })
        controls.sort(key=lambda item: item["pid"])
        layout_file = None
        layout_export = None
        socket_path = session_entry.get("socket_path") if isinstance(session_entry, dict) else None
        if socket_path and run.get("pane_id"):
            response = socket_call(str(socket_path), "layout.export", {"pane_id": run["pane_id"]})
            layout_file = capture / f"scroll-input-{label}-layout-{run['pane_id']}.json"
            write_json(layout_file, response)
            layout_result = result_of(response) or {}
            layout = layout_result.get("layout") if isinstance(layout_result, dict) else None
            root = layout.get("root") if isinstance(layout, dict) else None
            layout_export = {
                "response_path": str(layout_file),
                "root_command": layout_leaf_command(root, str(run.get("pane_id"))),
            }
        runs.append({
            "path": str(run_path),
            "relative_path": str(run_path.relative_to(store)) if store.is_dir() else str(run_path),
            "run": run,
            "config": config,
            "ready": ready,
            "supervisor": supervisor,
            "controller": controller,
            "controller_record_present": (run_path / "controller.json").is_file(),
            "matches_startup_fixture": matches_fixture,
            "flags": {
                "result": (run_path / "result.json").is_file(),
                "failure": (run_path / "failure.json").is_file(),
                "withdrawn": (run_path / "withdrawn.json").is_file(),
                "stop": (run_path / "stop.json").is_file(),
            },
            "controls": controls,
            "layout_export": layout_export,
        })

    # Select fixture-matching run as primary; expose all runs too.
    primary = next((item for item in runs if item.get("matches_startup_fixture")), runs[0] if len(runs) == 1 else None)
    fixture_id = None
    if isinstance(startup, dict) and startup.get("pid") is not None:
        fixture_id = {"pid": startup["pid"], "start": startup.get("start")}
    supervisor_id = primary["ready"].get("supervisor") if primary and isinstance(primary.get("ready"), dict) else None
    child_id = primary["ready"].get("child") if primary and isinstance(primary.get("ready"), dict) else None
    controller = primary.get("controller") if primary else None
    client_id = controller.get("process") if isinstance(controller, dict) else None
    control_facts = [identity_fact(rows, item) for item in (primary.get("controls") if primary else [])]
    # Keep control facts aligned with controls; identity_fact returns exact pid/start.
    for fact, control in zip(control_facts, (primary.get("controls") if primary else [])):
        if fact:
            fact["label"] = f"control_{control['pid']}"
            fact["is_descendant_of_client"] = bool(control.get("is_descendant_of_client"))

    latest_job_id = None
    if isinstance(latest_event, dict) and isinstance(latest_event.get("job_pid"), int) and latest_event["job_pid"] > 0:
        row = rows.get(int(latest_event["job_pid"]))
        if row:
            latest_job_id = {"pid": row["pid"], "start": row["start"]}

    event_nvim_pids = sorted({int(e["nvim_pid"]) for e in events if isinstance(e.get("nvim_pid"), int) and e["nvim_pid"] > 0})
    nvim_expected = None
    if len(event_nvim_pids) == 1:
        row = rows.get(event_nvim_pids[0])
        if row:
            nvim_expected = {"pid": row["pid"], "start": row["start"]}
    if nvim_expected is None:
        for item in foreground:
            if isinstance(item, dict) and item.get("pid") is not None:
                names = [str(item.get("name") or "")] + [str(v) for v in (item.get("argv") or [])[:2]]
                if any("nvim" in os.path.basename(v).lower() for v in names if v):
                    nvim_expected = {"pid": item.get("pid"), "start": rows.get(int(item["pid"]))["start"] if int(item["pid"]) in rows else None}
                    break

    outer_expected = None
    outer_fields = commands["outer-message"]["stdout"].decode("utf-8", "replace").strip().split()
    if len(outer_fields) >= 3 and outer_fields[2].isdigit():
        outer_pid = int(outer_fields[2])
        row = rows.get(outer_pid)
        if row:
            outer_expected = {"pid": outer_pid, "start": row["start"], "tmux_session_id": outer_fields[0], "tmux_pane_id": outer_fields[1]}

    client_chain = ancestors(rows, int(client_id["pid"])) if isinstance(client_id, dict) and client_id.get("pid") in rows else []
    terminal_job_ancestor = bool(latest_job_id and isinstance(client_id, dict) and latest_job_id["pid"] in ancestors(rows, int(client_id["pid"])))

    identities = {
        "fixture": identity_fact(rows, fixture_id),
        "supervisor": identity_fact(rows, supervisor_id),
        "child": identity_fact(rows, child_id),
        "client": identity_fact(rows, client_id),
        "controls": control_facts,
        "nvim": identity_fact(rows, nvim_expected),
        "outer": identity_fact(rows, outer_expected),
        "terminal_job": identity_fact(rows, latest_job_id),
    }
    if identities["fixture"]:
        identities["fixture"]["label"] = "fixture"

    journal_path = capture / "scroll-input-journal.jsonl"
    journal_records: list[Any] = []
    malformed = 0
    if journal_path.is_file():
        for line in journal_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                journal_records.append(json.loads(line))
            except ValueError:
                malformed += 1
    journal_bytes = bytearray()
    identity_valid = malformed == 0
    for item in journal_records:
        try:
            chunk = base64.b64decode(item["bytes_b64"], validate=True)
        except (KeyError, ValueError, TypeError):
            identity_valid = False
            continue
        if item.get("byte_length") != len(chunk):
            identity_valid = False
        if isinstance(startup, dict):
            if any(item.get(k) != startup.get(k) for k in ("pid", "start", "nonce")):
                identity_valid = False
        journal_bytes.extend(chunk)
    journal_copy = capture / f"scroll-input-{label}-journal.jsonl"
    if journal_path.is_file():
        journal_copy.write_bytes(journal_path.read_bytes())

    origin_text_path = Path(commands["origin-screen-text"]["stdout_path"])
    outer_text_path = Path(commands["outer-screen"]["stdout_path"])
    origin_text = origin_text_path.read_text(encoding="utf-8", errors="replace") if origin_text_path.is_file() else ""
    outer_text = outer_text_path.read_text(encoding="utf-8", errors="replace") if outer_text_path.is_file() else ""
    status_path = capture / "scroll-input-return-status.txt"
    status_text = status_path.read_text(encoding="utf-8", errors="replace") if status_path.is_file() else None

    native_logs = []
    if isinstance(session_entry, dict) and session_entry.get("session_dir"):
        session_dir = Path(str(session_entry["session_dir"]))
        for filename in ("herdr-client.log", "herdr-server.log", "herdr.log"):
            source = session_dir / filename
            dest = capture / f"scroll-input-{label}-{filename}"
            if source.is_file():
                shutil.copyfile(source, dest)
                native_logs.append({"source": str(source), "dest": str(dest), "exists": True})
            else:
                native_logs.append({"source": str(source), "dest": str(dest), "exists": False})

    order_path = capture / "scroll-input-order-observation.json"
    receipt_path = capture / "scroll-input-receipt-observation.json"
    procedure_log = capture / "procedure.log"
    observation = {
        "label": label,
        "time": time.time(),
        "capture_dir": str(capture),
        "repo": str(repo),
        "session": session,
        "session_entry": {k: v for k, v in (session_entry or {}).items() if k in ("name", "default", "running", "session_dir", "socket_path")},
        "snapshot": snapshot_value,
        "origin_pane": origin_pane,
        "origin_process_info": process_info,
        "origin_process_has_nvim": any(
            isinstance(item, dict) and (
                (identities["nvim"] and item.get("pid") == identities["nvim"]["pid"])
                or "nvim" in str(item.get("name", "")).lower()
                or any("nvim" in str(part) for part in (item.get("argv") or []))
            ) for item in foreground
        ),
        "tabs": result_of(parse_payload(commands["tabs"]["stdout"])) if "tabs" in commands else None,
        "panes": result_of(parse_payload(commands["panes"]["stdout"])) if "panes" in commands else None,
        "agents": result_of(parse_payload(agents_result["stdout"])),
        "runs": runs,
        "primary_run": primary,
        "identities": identities,
        "client_ancestors": [rows[p] | {"cmdline": proc_cmdline(p)} for p in client_chain if p in rows],
        "terminal_job_is_ancestor_of_client": terminal_job_ancestor,
        "events_path": str(events_path),
        "events": events,
        "latest_event": latest_event,
        "latest_by_buffer": latest_by_buffer,
        "startup": startup,
        "journal": {
            "path": str(journal_path),
            "copy_path": str(journal_copy),
            "exists": journal_path.is_file(),
            "records": journal_records,
            "malformed": malformed,
            "identity_and_shape_valid": identity_valid,
            "bytes_b64": base64.b64encode(bytes(journal_bytes)).decode("ascii"),
            "bytes_hex": bytes(journal_bytes).hex(),
            "byte_length": len(journal_bytes),
        },
        "return_status": {
            "path": str(status_path),
            "exists": status_path.is_file(),
            "raw": status_text,
        },
        "return_marker_present": bool(re.search(r"HP_CLIENT_RETURNED_[0-9]+", origin_text) or re.search(r"HP_CLIENT_RETURNED_[0-9]+", outer_text)),
        "screens": {"origin_text": origin_text, "outer_text": outer_text},
        "native_logs": native_logs,
        "order_observation": json.loads(order_path.read_text(encoding="utf-8")) if order_path.is_file() else None,
        "receipt_observation": json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.is_file() else None,
        "procedure_log_present": procedure_log.is_file(),
        "command_statuses": {name: value["status"] for name, value in commands.items()},
    }
    write_json(capture / f"scroll-input-{label}-observation.json", observation)
    print(json.dumps({"label": label, "time": observation["time"], "runs": len(runs), "matched_fixture_runs": sum(1 for r in runs if r.get("matches_startup_fixture"))}, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    prov = sub.add_parser("provenance")
    prov.add_argument("--repo", required=True)
    prov.add_argument("--capture-dir", required=True)
    snap = sub.add_parser("snapshot")
    snap.add_argument("--label", required=True)
    snap.add_argument("--capture-dir", required=True)
    snap.add_argument("--repo", required=True)
    snap.add_argument("--store", required=True)
    snap.add_argument("--herdr-bin", required=True)
    snap.add_argument("--tmux-bin", required=True)
    snap.add_argument("--session", required=True)
    snap.add_argument("--tmux-socket", required=True)
    snap.add_argument("--tui-pane", required=True)
    snap.add_argument("--origin", required=True)
    args = parser.parse_args()
    if args.command == "provenance":
        return write_provenance(args)
    return save_snapshot(args)


if __name__ == "__main__":
    raise SystemExit(main())
