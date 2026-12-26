#!/usr/bin/env python3
"""Bounded owned-client stop/resume fault helper and independent post marker/exit."""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scroll_lifecycle_common as common


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".lifecycle-link-flag-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def run_command(capture: Path, stem: str, argv: list[str], timeout: float = 15.0) -> dict:
    started = time.time()
    try:
        completed = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        status, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as error:
        status, stdout, stderr = "timeout", error.stdout or b"", error.stderr or b""
    ended = time.time()
    Path(str(capture / f"{stem}.stdout")).write_bytes(stdout)
    Path(str(capture / f"{stem}.stderr")).write_bytes(stderr)
    Path(str(capture / f"{stem}.status")).write_text(str(status) + "\n", encoding="utf-8")
    return {
        "argv": argv, "status": status, "time": started, "ended_time": ended,
        "stdout": stdout.decode("utf-8", "replace"), "stderr": stderr.decode("utf-8", "replace"),
    }


def flags_present(run_path: Path) -> list[str]:
    return [name for name in ("result", "failure", "withdrawn", "stop") if (run_path / f"{name}.json").is_file()]


def facts_map(observation: dict) -> dict[str, dict]:
    return {
        item["label"]: item
        for item in (observation.get("identity_facts") or [])
        if isinstance(item, dict) and isinstance(item.get("label"), str)
    }


def find_run(bindings: dict, startup: dict):
    child = {"pid": startup.get("pid"), "start": str(startup.get("start"))}
    found = common.find_run_by_child(bindings["store"], child)
    if not found:
        raise RuntimeError("matching original hp run unavailable")
    return found


def poll_backing_marker(bindings: dict, marker: str, deadline: float, capture_name: str) -> dict:
    capture = Path(bindings["capture_dir"]).resolve()
    herdr = bindings["herdr_bin"]
    session = bindings["session"]
    backing_pane = bindings.get("_backing_pane")
    last = {"matched": False, "status": None, "text": "", "attempts": 0}
    while True:
        last["attempts"] += 1
        result = run_command(
            capture,
            f"lifecycle-link-{capture_name}-poll-{last['attempts']:03d}",
            [herdr, "--session", session, "pane", "read", backing_pane, "--source", "visible", "--format", "text"],
            timeout=max(1.0, min(8.0, max(0.2, deadline - time.monotonic()))),
        )
        last["status"] = result["status"]
        last["time"] = result["time"]
        last["argv"] = result["argv"]
        if result["status"] == 0:
            last["text"] = result["stdout"]
            if marker in result["stdout"]:
                last["matched"] = True
                last["matched_time"] = time.time()
                last["matched_time_ns"] = time.time_ns()
                Path(capture / f"lifecycle-link-{capture_name}-backing-read.txt").write_text(result["stdout"], encoding="utf-8")
                last["backing_read_file"] = str(capture / f"lifecycle-link-{capture_name}-backing-read.txt")
                break
        if time.monotonic() >= deadline:
            Path(capture / f"lifecycle-link-{capture_name}-backing-read.txt").write_text(last["text"], encoding="utf-8")
            last["backing_read_file"] = str(capture / f"lifecycle-link-{capture_name}-backing-read.txt")
            break
        time.sleep(0.2)
    return last


def fault(args: argparse.Namespace) -> int:
    bindings = common.load_json(args.bindings)
    if not isinstance(bindings, dict):
        raise SystemExit("bindings unavailable")
    capture = Path(bindings["capture_dir"]).resolve()
    paths = bindings["paths"]
    roles = bindings["roles"]
    startup = common.load_json(paths["startup"])
    base = common.load_json(capture / "lifecycle-link-base-observation.json")
    if not isinstance(startup, dict) or not isinstance(base, dict):
        raise SystemExit("startup/base observation unavailable")
    run_path, run, ready, config = find_run(bindings, startup)
    backing_pane = config.get("pane_id")
    if not backing_pane:
        raise RuntimeError("backing pane unavailable")
    bindings["_backing_pane"] = backing_pane
    base_facts = facts_map(base)
    target = base_facts.get("client")
    controller = common.load_json(run_path / "controller.json")
    if not isinstance(target, dict) or not isinstance(controller, dict):
        raise RuntimeError("established client identity unavailable")
    target_pid = int(target.get("pid"))
    target_start = str(target.get("start"))
    process = controller.get("process") or {}
    if process.get("pid") != target_pid or str(process.get("start")) != target_start:
        raise RuntimeError("controller did not match base client identity")
    if controller.get("pane_id") != roles["origin"]["pane_id"] or controller.get("terminal_id") != roles["origin"]["terminal_id"]:
        raise RuntimeError("client not at origin pane/terminal")
    if not common.process_matches({"pid": target_pid, "start": target_start}):
        raise RuntimeError("target client not live")
    other_labels = ("fixture", "child", "supervisor", "nvim", "terminal_job", "outer", "sibling_process", "sibling_shell")
    for label in other_labels:
        fact = base_facts.get(label)
        if isinstance(fact, dict) and fact.get("pid") == target_pid:
            raise RuntimeError(f"target client pid equals {label}")
    fixture_fact = base_facts.get("fixture")
    supervisor_fact = base_facts.get("supervisor")
    if not isinstance(fixture_fact, dict) or not isinstance(supervisor_fact, dict):
        raise RuntimeError("original identities unavailable")
    expected_nonce = str(startup.get("nonce") or "")
    sentinel = str(startup.get("bulk_done_marker") or "")
    token = f"LE_LINK_BULK_TRIGGER_{expected_nonce}"
    ledger = {
        "kind": "fault",
        "started_time": time.time(),
        "started_time_ns": time.time_ns(),
        "client": {"pid": target_pid, "start": target_start},
        "excluded_labels": list(other_labels),
        "fixture": {"pid": fixture_fact.get("pid"), "start": str(fixture_fact.get("start"))},
        "supervisor": {"pid": supervisor_fact.get("pid"), "start": str(supervisor_fact.get("start"))},
        "controller_token_sha256_before": common.redact(controller).get("token_sha256"),
        "backing_pane": backing_pane,
        "signals": [],
        "stopped_state": None,
        "bulk_trigger_token": token,
        "signals_sent_only_to_target": True,
    }
    error = None
    stopped = False
    try:
        os.kill(target_pid, signal.SIGSTOP)
        ledger["signals"].append({"signal": "SIGSTOP", "pid": target_pid, "start": target_start, "time": time.time(), "time_ns": time.time_ns()})
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            row = common.proc_stat(target_pid)
            if row and str(row.get("start")) == target_start and row.get("state") in ("T", "t"):
                ledger["stopped_state"] = row.get("state")
                break
            time.sleep(0.02)
        if ledger["stopped_state"] is None:
            raise RuntimeError("client did not reach stopped state after SIGSTOP")
        stopped = True
        write_text_atomic(Path(paths["bulk_trigger"]), token + "\n")
        ledger["trigger_time"] = time.time()
        ledger["trigger_time_ns"] = time.time_ns()
        deadline = time.monotonic() + args.timeout
        emitted = None
        while time.monotonic() < deadline:
            value = common.load_json(paths["emitted"])
            if (isinstance(value, dict) and value.get("bulk_complete") is True
                    and value.get("pid") == startup.get("pid")
                    and str(value.get("start")) == str(startup.get("start"))
                    and value.get("nonce") == expected_nonce
                    and isinstance(value.get("bulk_emission_time_ns"), int)):
                emitted = value
                break
            time.sleep(0.05)
        if emitted is None:
            raise RuntimeError("bounded original bulk emission not observed before deadline")
        ledger["emitted"] = emitted
        backing = poll_backing_marker(bindings, sentinel, deadline, "fault")
        ledger["backing_read"] = backing
        if not backing.get("matched"):
            raise RuntimeError("original bulk sentinel not observed at backing pane")
        snapshot_command = run_command(
            capture, "lifecycle-link-fault-api-snapshot",
            [bindings["herdr_bin"], "--session", bindings["session"], "api", "snapshot"],
            timeout=max(1.0, min(10.0, max(0.2, deadline - time.monotonic()))),
        )
        pane_command = run_command(
            capture, "lifecycle-link-fault-backing-pane-get",
            [bindings["herdr_bin"], "--session", bindings["session"], "pane", "get", backing_pane],
            timeout=max(1.0, min(10.0, max(0.2, deadline - time.monotonic()))),
        )
        controller_now = common.load_json(run_path / "controller.json")
        flags = flags_present(run_path)
        original_live = common.process_matches({"pid": fixture_fact.get("pid"), "start": str(fixture_fact.get("start"))})
        supervisor_live = common.process_matches({"pid": supervisor_fact.get("pid"), "start": str(supervisor_fact.get("start"))})
        controller_same = bool(
            isinstance(controller_now, dict)
            and (controller_now.get("process") or {}).get("pid") == target_pid
            and str((controller_now.get("process") or {}).get("start")) == target_start
            and common.redact(controller_now).get("token_sha256") == ledger["controller_token_sha256_before"]
        )
        ledger["during_fault"] = {
            "api_snapshot_status": snapshot_command["status"],
            "backing_pane_get_status": pane_command["status"],
            "flags": flags,
            "original_live": original_live,
            "supervisor_live": supervisor_live,
            "controller_same": controller_same,
            "controller_present": isinstance(controller_now, dict),
            "time": time.time(),
            "time_ns": time.time_ns(),
        }
        if snapshot_command["status"] != 0 or pane_command["status"] != 0:
            raise RuntimeError("owned server/backing pane not observed live during fault")
        if flags or not original_live or not supervisor_live or not controller_same:
            raise RuntimeError("during-fault invariant failed")
    except Exception as caught:
        error = f"{type(caught).__name__}: {caught}"
    finally:
        cont_sent = False
        resumed_state = None
        if stopped:
            row = common.proc_stat(target_pid)
            if row and str(row.get("start")) == target_start:
                try:
                    os.kill(target_pid, signal.SIGCONT)
                    cont_sent = True
                    ledger["signals"].append({
                        "signal": "SIGCONT", "pid": target_pid, "start": target_start,
                        "time": time.time(), "time_ns": time.time_ns(),
                    })
                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline:
                        cur = common.proc_stat(target_pid)
                        if not cur or str(cur.get("start")) != target_start:
                            resumed_state = "gone"
                            break
                        if cur.get("state") not in ("T", "t"):
                            resumed_state = cur.get("state")
                            break
                        time.sleep(0.02)
                except OSError as caught:
                    if error is None:
                        error = f"SIGCONT failed: {caught}"
            elif error is None:
                error = "target identity changed before SIGCONT; no signal sent"
        ledger["cont_sent"] = cont_sent
        ledger["resumed_state"] = resumed_state
        ledger["error"] = error
        ledger["ended_time"] = time.time()
        ledger["ended_time_ns"] = time.time_ns()
        ledger["status"] = 0 if error is None and cont_sent else 1
        common.atomic_json(capture / "lifecycle-link-action-fault.json", ledger)
    print(json.dumps({"status": ledger["status"], "error": error, "signals": ledger["signals"]}, default=str))
    return int(ledger["status"])


def post(args: argparse.Namespace) -> int:
    bindings = common.load_json(args.bindings)
    if not isinstance(bindings, dict):
        raise SystemExit("bindings unavailable")
    capture = Path(bindings["capture_dir"]).resolve()
    paths = bindings["paths"]
    startup = common.load_json(paths["startup"])
    base = common.load_json(capture / "lifecycle-link-base-observation.json")
    if not isinstance(startup, dict) or not isinstance(base, dict):
        raise SystemExit("startup/base observation unavailable")
    run_path, run, ready, config = find_run(bindings, startup)
    base_facts = facts_map(base)
    fixture_fact = base_facts.get("fixture")
    supervisor_fact = base_facts.get("supervisor")
    if not isinstance(fixture_fact, dict) or not isinstance(supervisor_fact, dict):
        raise RuntimeError("original identities unavailable")
    backing_pane = config.get("pane_id")
    bindings["_backing_pane"] = backing_pane
    expected_nonce = str(startup.get("nonce") or "")
    marker = str(startup.get("post_marker") or "")
    token = f"LE_LINK_POST_TRIGGER_{expected_nonce}"
    ledger = {
        "kind": "post",
        "started_time": time.time(),
        "started_time_ns": time.time_ns(),
        "fixture": {"pid": fixture_fact.get("pid"), "start": str(fixture_fact.get("start"))},
        "supervisor": {"pid": supervisor_fact.get("pid"), "start": str(supervisor_fact.get("start"))},
        "post_marker": marker,
        "trigger_token": token,
        "backing_pane": backing_pane,
        "controller_present_before": (run_path / "controller.json").is_file(),
        "flags_before": flags_present(run_path),
    }
    error = None
    try:
        if ledger["controller_present_before"]:
            raise RuntimeError("controller reappeared before independent post trigger")
        if ledger["flags_before"]:
            raise RuntimeError("completion/failure/stop flags appeared before independent post trigger")
        if not common.process_matches({"pid": fixture_fact.get("pid"), "start": str(fixture_fact.get("start"))}):
            raise RuntimeError("original fixture not live before independent post trigger")
        if not common.process_matches({"pid": supervisor_fact.get("pid"), "start": str(supervisor_fact.get("start"))}):
            raise RuntimeError("original supervisor not live before independent post trigger")
        write_text_atomic(Path(paths["post_trigger"]), token + "\n")
        ledger["trigger_time"] = time.time()
        ledger["trigger_time_ns"] = time.time_ns()
        deadline = time.monotonic() + args.timeout
        post_record = None
        while time.monotonic() < deadline:
            value = common.load_json(paths["post"])
            if (isinstance(value, dict) and value.get("post_complete") is True
                    and value.get("pid") == startup.get("pid")
                    and str(value.get("start")) == str(startup.get("start"))
                    and value.get("nonce") == expected_nonce
                    and value.get("post_marker") == marker
                    and isinstance(value.get("emission_time_ns"), int)):
                post_record = value
                break
            time.sleep(0.05)
        if post_record is None:
            raise RuntimeError("post-error original emission not observed")
        ledger["post_record"] = post_record
        backing = poll_backing_marker(bindings, marker, deadline, "post")
        ledger["backing_read"] = backing
        observer = common.latest_observer(paths["observer"])
        local_lines = (observer or {}).get("buffer_lines") or [] if isinstance(observer, dict) else []
        ledger["local_buffer_contains_marker"] = any(common.marker_matches(line, marker) for line in local_lines)
        ledger["controller_present_after"] = (run_path / "controller.json").is_file()
        ledger["flags_after"] = flags_present(run_path)
        ledger["original_live_after"] = common.process_matches({"pid": fixture_fact.get("pid"), "start": str(fixture_fact.get("start"))})
        ledger["supervisor_live_after"] = common.process_matches({"pid": supervisor_fact.get("pid"), "start": str(supervisor_fact.get("start"))})
        if not backing.get("matched"):
            raise RuntimeError("post-error marker not observed at backing pane")
        if ledger["local_buffer_contains_marker"]:
            raise RuntimeError("post-error marker unexpectedly appeared locally")
        if ledger["controller_present_after"] or ledger["flags_after"] or not ledger["original_live_after"] or not ledger["supervisor_live_after"]:
            raise RuntimeError("post-error original/controller invariant failed")
    except Exception as caught:
        error = f"{type(caught).__name__}: {caught}"
    ledger["error"] = error
    ledger["ended_time"] = time.time()
    ledger["ended_time_ns"] = time.time_ns()
    ledger["status"] = 0 if error is None else 1
    common.atomic_json(capture / "lifecycle-link-action-post.json", ledger)
    print(json.dumps({"status": ledger["status"], "error": error, "marker": marker}, default=str))
    return int(ledger["status"])


def finish(args: argparse.Namespace) -> int:
    bindings = common.load_json(args.bindings)
    if not isinstance(bindings, dict):
        raise SystemExit("bindings unavailable")
    capture = Path(bindings["capture_dir"]).resolve()
    paths = bindings["paths"]
    startup = common.load_json(paths["startup"])
    if not isinstance(startup, dict):
        raise SystemExit("startup unavailable")
    identity = {"pid": startup.get("pid"), "start": str(startup.get("start"))}
    token = f"LE_LINK_EXIT_TRIGGER_{startup.get('nonce')}"
    ledger = {
        "kind": "exit",
        "started_time": time.time(), "started_time_ns": time.time_ns(),
        "fixture": identity, "trigger_token": token,
        "live_before": common.process_matches(identity),
    }
    error = None
    try:
        if not ledger["live_before"]:
            raise RuntimeError("fixture not live before bounded scenario exit")
        write_text_atomic(Path(paths["exit_trigger"]), token + "\n")
        ledger["trigger_time"] = time.time()
        ledger["trigger_time_ns"] = time.time_ns()
        deadline = time.monotonic() + args.timeout
        while time.monotonic() < deadline:
            if not common.process_matches(identity):
                ledger["fixture_dead"] = True
                ledger["dead_time"] = time.time()
                ledger["dead_time_ns"] = time.time_ns()
                break
            time.sleep(0.05)
        else:
            ledger["fixture_dead"] = False
            raise RuntimeError("fixture did not exit after scenario exit trigger")
    except Exception as caught:
        error = f"{type(caught).__name__}: {caught}"
    ledger["error"] = error
    ledger["ended_time"] = time.time()
    ledger["ended_time_ns"] = time.time_ns()
    ledger["status"] = 0 if error is None else 1
    common.atomic_json(capture / "lifecycle-link-action-exit.json", ledger)
    print(json.dumps({"status": ledger["status"], "error": error}, default=str))
    return int(ledger["status"])


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("fault", "post", "exit"):
        item = sub.add_parser(name)
        item.add_argument("--bindings", required=True)
        item.add_argument("--timeout", type=float, default=28.0 if name != "exit" else 10.0)
    args = parser.parse_args()
    if args.command == "fault":
        return fault(args)
    if args.command == "post":
        return post(args)
    return finish(args)


if __name__ == "__main__":
    raise SystemExit(main())
