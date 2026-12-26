#!/usr/bin/env python3
"""Prepare one owned origin and harmless sibling via public Herdr APIs for LIFE-LINK-ERROR."""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scroll_lifecycle_common as common


class SetupFailure(RuntimeError):
    pass


def run_capture(capture: Path, label: str, argv: list[str], timeout: float = 30.0) -> dict:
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
    stem = capture / f"lifecycle-link-setup-{label}"
    Path(str(stem) + ".stdout").write_bytes(stdout)
    Path(str(stem) + ".stderr").write_bytes(stderr)
    Path(str(stem) + ".status").write_text(str(status) + "\n", encoding="utf-8")
    record = {
        "label": label,
        "argv": argv,
        "status": status,
        "time": started,
        "time_ns": started_ns,
        "ended_time": ended,
        "ended_time_ns": ended_ns,
        "stdout": stdout.decode("utf-8", "replace"),
        "stderr": stderr.decode("utf-8", "replace"),
    }
    Path(str(stem) + ".json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    log(capture, f"command {label} status={status} argv={argv!r}")
    return record


def envelope(raw: str) -> dict:
    try:
        value = json.loads(raw)
    except ValueError as error:
        raise SetupFailure(f"invalid Herdr JSON response: {error}") from None
    if not isinstance(value, dict):
        raise SetupFailure("Herdr response is not object")
    if "error" in value:
        raise SetupFailure(f"Herdr API error: {value['error']}")
    result = value.get("result")
    if not isinstance(result, dict):
        raise SetupFailure("Herdr response has no result object")
    return result


def log(capture: Path, message: str) -> None:
    with open(capture / "procedure.log", "a", encoding="utf-8") as stream:
        stream.write(f"HP_HERDR_TUI_RUNNER: {time.time():.6f} {message}\n")
        stream.write(f"HP_HERDR_TUI_LIFECYCLE_SETUP: {time.time():.6f} {message}\n")


def session_cmd(herdr: str, session: str, args: list[str]) -> list[str]:
    return [herdr, "--session", session, *args]


def require_ok(record: dict, label: str) -> None:
    if record["status"] != 0:
        raise SetupFailure(f"{label} exited {record['status']}: {record['stderr'][:1200]}")


def wait_shell(capture: Path, role: str, observer: Path, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = common.latest_observer(observer)
        if isinstance(last, dict) and last.get("terminal") is True and last.get("mode") == "t":
            job_pid = last.get("job_pid")
            if isinstance(job_pid, int) and job_pid > 0 and common.process_matches(
                {"pid": job_pid, "start": str(common.proc_stat(job_pid)["start"]) if common.proc_stat(job_pid) else None}
            ):
                return last
        time.sleep(0.25)
    raise SetupFailure(f"{role} clean Neovim Terminal-mode not established: {last!r}")


def wait_sibling_sleep(capture: Path, herdr: str, session: str, pane_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        rec = run_capture(
            capture,
            "sibling-process-poll",
            session_cmd(herdr, session, ["pane", "process-info", "--pane", pane_id]),
            timeout=min(10.0, max(1.0, timeout)),
        )
        if rec["status"] == 0:
            try:
                body = envelope(rec["stdout"])
                info = body.get("process_info") or {}
                last = info
                for item in info.get("foreground_processes") or []:
                    if not isinstance(item, dict) or item.get("pid") is None:
                        continue
                    name = str(item.get("name") or "")
                    argv = [str(x) for x in (item.get("argv") or [])]
                    if "sleep" in name.lower() or any("sleep" in Path(x).name.lower() for x in argv):
                        pid = int(item["pid"])
                        row = common.proc_stat(pid)
                        if row and row.get("state") != "Z":
                            return {
                                "pid": pid,
                                "start": row["start"],
                                "name": name,
                                "argv": argv,
                                "process_info": info,
                            }
            except Exception:
                pass
        time.sleep(0.3)
    raise SetupFailure(f"sibling harmless sleep process not established: {last!r}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--herdr-bin", required=True)
    parser.add_argument("--nvim-bin", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--cwd", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--capture-dir", required=True)
    parser.add_argument("--runtime-short", required=True)
    parser.add_argument("--tmux-bin", required=True)
    parser.add_argument("--tmux-socket", required=True)
    parser.add_argument("--tmux-session-id", required=True)
    parser.add_argument("--tui-pane", required=True)
    parser.add_argument("--socket-path", required=True)
    parser.add_argument("--session-dir", required=True)
    args = parser.parse_args()
    capture = Path(args.capture_dir).resolve()
    repo = Path(args.repo).resolve()
    runtime_short = Path(args.runtime_short).absolute()
    if not runtime_short.is_dir():
        raise SetupFailure(f"runtime short directory missing: {runtime_short}")
    physical_runtime = runtime_short.resolve()
    expected_runtime = (capture / "private-runtime").resolve()
    if physical_runtime != expected_runtime:
        raise SetupFailure(f"runtime short target is not capture private-runtime: {physical_runtime} != {expected_runtime}")
    observer_script = repo / "tests/hp/scroll_lifecycle_observer.vim"
    hp = repo / ".local/bin/hp"
    wrapper = repo / "tests/hp/scroll_lifecycle_link_wrapper.py"
    fixture = repo / "tests/hp/scroll_lifecycle_link_bin/pi"
    for path in (observer_script, hp, wrapper, fixture):
        if not path.is_file():
            raise SetupFailure(f"required prepared/candidate file missing: {path}")
    if not os.access(fixture, os.X_OK) or fixture.name != "pi":
        raise SetupFailure(f"fixture must be executable pi-basename: {fixture}")
    herdr = args.herdr_bin
    nvim = args.nvim_bin
    session = args.session
    cwd = str(Path(args.cwd).resolve())

    rec = run_capture(capture, "workspace-create", session_cmd(herdr, session, [
        "workspace", "create", "--cwd", cwd, "--label", "LifeLinkWork", "--focus",
    ]))
    require_ok(rec, "workspace-create")
    body = envelope(rec["stdout"])
    workspace = body["workspace"]
    tab = body["tab"]
    origin_pane = body["root_pane"]
    rec = run_capture(capture, "tab-rename", session_cmd(herdr, session, [
        "tab", "rename", tab["tab_id"], "LifeLinkOrigin",
    ]))
    require_ok(rec, "tab-rename")

    rec = run_capture(capture, "sibling-pane-split", session_cmd(herdr, session, [
        "pane", "split", origin_pane["pane_id"], "--direction", "down", "--ratio", "0.30",
        "--cwd", cwd, "--no-focus",
    ]))
    require_ok(rec, "sibling-pane-split")
    split_body = envelope(rec["stdout"])
    pane_value = split_body.get("pane")
    if isinstance(pane_value, dict):
        sibling_id = pane_value.get("pane_id")
    elif isinstance(pane_value, str):
        sibling_id = pane_value
    else:
        raise SetupFailure(f"pane split response lacks pane: {rec['stdout'][:800]}")
    if not sibling_id:
        raise SetupFailure(f"pane split response lacks pane_id: {rec['stdout'][:800]}")
    rec = run_capture(capture, "sibling-pane-get", session_cmd(herdr, session, ["pane", "get", sibling_id]))
    require_ok(rec, "sibling-pane-get")
    sibling_pane = envelope(rec["stdout"]).get("pane", {})
    if sibling_pane.get("tab_id") != tab["tab_id"] or sibling_pane.get("workspace_id") != workspace["workspace_id"]:
        raise SetupFailure("sibling pane not in target origin tab/workspace")
    if sibling_pane.get("pane_id") == origin_pane["pane_id"] or sibling_pane.get("terminal_id") == origin_pane.get("terminal_id"):
        raise SetupFailure("sibling did not get distinct pane/terminal")

    # Harmless independent sibling process in this same origin tab.
    sibling_command = "sleep 600"
    rec = run_capture(capture, "sibling-run", session_cmd(herdr, session, [
        "pane", "run", sibling_pane["pane_id"], sibling_command,
    ]))
    require_ok(rec, "sibling-run")
    sibling_proc = wait_sibling_sleep(capture, herdr, session, sibling_pane["pane_id"])
    sibling_info = sibling_proc.get("process_info") or {}
    sibling_shell_pid = sibling_info.get("shell_pid")
    sibling_shell = None
    if isinstance(sibling_shell_pid, int) and sibling_shell_pid > 0:
        row = common.proc_stat(sibling_shell_pid)
        if row:
            sibling_shell = {"pid": sibling_shell_pid, "start": row["start"]}

    observer_path = capture / "lifecycle-link-nvim.jsonl"
    nvim_argv = [
        "env", f"HP_LIFECYCLE_EVENTS={observer_path}",
        nvim, "--clean", "--cmd", f"source {observer_script}",
        "-c", "terminal", "-c", "startinsert",
    ]
    nvim_command = shlex.join(nvim_argv)
    rec = run_capture(capture, "origin-nvim-launch", session_cmd(herdr, session, [
        "pane", "run", origin_pane["pane_id"], nvim_command,
    ]))
    require_ok(rec, "origin-nvim-launch")
    origin_ready = wait_shell(capture, "origin", observer_path)
    origin_process_info = run_capture(capture, "origin-process-info", session_cmd(herdr, session, [
        "pane", "process-info", "--pane", origin_pane["pane_id"],
    ]))

    def role_entry(pane: dict, observer: Path) -> dict:
        return {
            "workspace_id": pane.get("workspace_id"),
            "tab_id": pane.get("tab_id"),
            "pane_id": pane.get("pane_id"),
            "terminal_id": pane.get("terminal_id"),
            "observer": str(observer),
        }

    paths = {
        "observer": str(observer_path),
        "startup": str(capture / "lifecycle-link-startup.json"),
        "input": str(capture / "lifecycle-link-input.jsonl"),
        "emitted": str(capture / "lifecycle-link-emitted.json"),
        "post": str(capture / "lifecycle-link-post.json"),
        "bulk_trigger": str(capture / "lifecycle-link-bulk-trigger.flag"),
        "post_trigger": str(capture / "lifecycle-link-post-trigger.flag"),
        "exit_trigger": str(capture / "lifecycle-link-exit-trigger.flag"),
        "status": str(capture / "lifecycle-link-status.txt"),
        "status_sidecar": str(capture / "lifecycle-link-status.txt.json"),
    }
    fixture_args = [
        "run", str(fixture),
        "--record", paths["startup"],
        "--input", paths["input"],
        "--emitted", paths["emitted"],
        "--post", paths["post"],
        "--bulk-trigger", paths["bulk_trigger"],
        "--post-trigger", paths["post_trigger"],
        "--exit-trigger", paths["exit_trigger"],
    ]
    wrapper_argv = [
        sys.executable, str(wrapper),
        "--status", paths["status"],
        "--runtime-dir", str(runtime_short),
        "--hp", str(hp),
        "--", *fixture_args,
    ]
    hp_command = shlex.join(wrapper_argv)
    bindings = {
        "capture_dir": str(capture),
        "repo": str(repo),
        "herdr_bin": str(Path(herdr).absolute()),
        "nvim_bin": str(Path(nvim).absolute()),
        "tmux_bin": str(Path(args.tmux_bin).absolute()),
        "tmux_socket": args.tmux_socket,
        "tmux_session_id": args.tmux_session_id,
        "tui_pane": args.tui_pane,
        "session": session,
        "socket_path": args.socket_path,
        "session_dir": args.session_dir,
        "runtime_short": str(runtime_short),
        "physical_runtime": str(physical_runtime),
        "store": str(physical_runtime / "hp"),
        "observer_script": "tests/hp/scroll_lifecycle_observer.vim",
        "paths": paths,
        "roles": {
            "origin": role_entry(origin_pane, observer_path),
            "sibling": role_entry(sibling_pane, Path("")),
        },
        "sibling_process": sibling_proc,
        "sibling_shell": sibling_shell,
        "commands": {
            "hp": hp_command,
            "fixture": fixture_args,
            "nvim": nvim_command,
            "sibling": sibling_command,
            "harm": "LE_LINK_HARM",
            "shell": "printf 'LE_LINK_SHELL_OK\\n'",
        },
        "diagnostic": "hp: original output link ended; local delivery incomplete, agent completion unclaimed",
        "shell_marker": "LE_LINK_SHELL_OK",
        "expected_status": 1,
        "bulk_target_bytes": 14 * 1024 * 1024,
        "ready": {
            "origin": {
                "mode": origin_ready.get("mode"),
                "nvim_pid": origin_ready.get("nvim_pid"),
                "job_pid": origin_ready.get("job_pid"),
                "buffer": origin_ready.get("buffer"),
                "winid": origin_ready.get("winid"),
                "height": origin_ready.get("height"),
                "width": origin_ready.get("width"),
                "time_us": origin_ready.get("time_us"),
            },
            "origin_process_info_status": origin_process_info["status"],
        },
        "time": time.time(),
        "time_ns": time.time_ns(),
    }
    common.atomic_json(capture / "lifecycle-link-bindings.json", bindings)
    log(capture, f"context ready origin={origin_pane['pane_id']}/{origin_pane.get('terminal_id')} sibling={sibling_pane['pane_id']}/{sibling_pane.get('terminal_id')}")
    log(capture, f"origin clean Neovim launch command {nvim_command!r}")
    print(json.dumps({"bindings": str(capture / "lifecycle-link-bindings.json"), "origin": origin_ready, "sibling": sibling_proc}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SetupFailure as error:
        print(f"lifecycle link setup failed: {error}", file=sys.stderr)
        raise SystemExit(1)
