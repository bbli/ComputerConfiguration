#!/usr/bin/env python3
"""Prepare real owned same-tab and independent clean-Neovim contexts for LIFE-REATTACH."""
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
    try:
        completed = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        status = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as error:
        status = "timeout"
        stdout, stderr = error.stdout or b"", error.stderr or b""
    ended = time.time()
    stem = capture / f"lifecycle-setup-{label}"
    Path(str(stem) + ".stdout").write_bytes(stdout)
    Path(str(stem) + ".stderr").write_bytes(stderr)
    Path(str(stem) + ".status").write_text(str(status) + "\n", encoding="utf-8")
    record = {
        "label": label,
        "argv": argv,
        "status": status,
        "time": started,
        "ended_time": ended,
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
            if isinstance(job_pid, int) and job_pid > 0 and common.process_matches({"pid": job_pid, "start": str(common.proc_stat(job_pid)["start"]) if common.proc_stat(job_pid) else None}):
                return last
        time.sleep(0.25)
    raise SetupFailure(f"{role} clean Neovim Terminal-mode not established: {last!r}")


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
    observer_script = repo / "tests/hp/scroll_lifecycle_observer.vim"
    if not observer_script.is_file():
        raise SetupFailure(f"observer missing: {observer_script}")
    hp = repo / ".local/bin/hp"
    wrapper = repo / "tests/hp/scroll_lifecycle_wrapper.py"
    fixture = repo / "tests/hp/scroll_lifecycle_fixture.py"
    python = sys.executable
    for path in (hp, wrapper, fixture):
        if not path.is_file():
            raise SetupFailure(f"required prepared/candidate file missing: {path}")

    herdr = args.herdr_bin
    nvim = args.nvim_bin
    session = args.session
    cwd = str(Path(args.cwd).resolve())

    # Independent unrelated origin in its own workspace/tab.
    rec = run_capture(capture, "b-workspace-create", session_cmd(herdr, session, [
        "workspace", "create", "--cwd", cwd, "--label", "LifecycleBWork", "--focus",
    ]))
    require_ok(rec, "b-workspace-create")
    body = envelope(rec["stdout"])
    b_ws = body["workspace"]
    b_tab = body["tab"]
    b_pane = body["root_pane"]
    rec = run_capture(capture, "b-tab-rename", session_cmd(herdr, session, [
        "tab", "rename", b_tab["tab_id"], "LifecycleBOrigin",
    ]))
    require_ok(rec, "b-tab-rename")

    # Target old origin.
    rec = run_capture(capture, "a-workspace-create", session_cmd(herdr, session, [
        "workspace", "create", "--cwd", cwd, "--label", "LifecycleAWork", "--focus",
    ]))
    require_ok(rec, "a-workspace-create")
    body = envelope(rec["stdout"])
    a_ws = body["workspace"]
    a_tab = body["tab"]
    old_pane = body["root_pane"]
    rec = run_capture(capture, "a-tab-rename", session_cmd(herdr, session, [
        "tab", "rename", a_tab["tab_id"], "LifecycleAOrigin",
    ]))
    require_ok(rec, "a-tab-rename")

    # Same-tab sibling new terminal context.
    rec = run_capture(capture, "new-pane-split", session_cmd(herdr, session, [
        "pane", "split", old_pane["pane_id"], "--direction", "down", "--ratio", "0.35",
        "--cwd", cwd, "--no-focus",
    ]))
    require_ok(rec, "new-pane-split")
    split_body = envelope(rec["stdout"])
    pane_value = split_body.get("pane")
    if isinstance(pane_value, dict):
        pane_id = pane_value.get("pane_id")
    elif isinstance(pane_value, str):
        pane_id = pane_value
    else:
        raise SetupFailure(f"pane split response lacks pane: {rec['stdout'][:800]}")
    if not pane_id:
        raise SetupFailure(f"pane split response lacks pane_id: {rec['stdout'][:800]}")
    rec_get = run_capture(capture, "new-pane-get", session_cmd(herdr, session, ["pane", "get", pane_id]))
    require_ok(rec_get, "new-pane-get")
    new_pane = envelope(rec_get["stdout"]).get("pane", {})
    if not new_pane.get("pane_id") or not new_pane.get("terminal_id"):
        raise SetupFailure(f"new pane lacks identities: {new_pane!r}")
    if new_pane.get("tab_id") != a_tab["tab_id"] or new_pane.get("workspace_id") != a_ws["workspace_id"]:
        raise SetupFailure("new sibling pane not in target A tab/workspace")
    if new_pane.get("pane_id") == old_pane["pane_id"] or new_pane.get("terminal_id") == old_pane.get("terminal_id"):
        raise SetupFailure("new sibling did not get distinct pane/terminal")

    paths = {
        "b": capture / "lifecycle-b-nvim.jsonl",
        "old": capture / "lifecycle-old-nvim.jsonl",
        "new": capture / "lifecycle-new-nvim.jsonl",
    }
    roles = [("b", b_pane), ("old", old_pane), ("new", new_pane)]
    launch_commands = {}
    for role, pane in roles:
        command_argv = [
            "env", f"HP_LIFECYCLE_EVENTS={paths[role]}",
            nvim, "--clean", "--cmd", f"source {observer_script}",
            "-c", "terminal", "-c", "startinsert",
        ]
        command = shlex.join(command_argv)
        launch_commands[role] = command
        rec = run_capture(capture, f"{role}-nvim-launch", session_cmd(herdr, session, [
            "pane", "run", pane["pane_id"], command,
        ]))
        require_ok(rec, f"{role}-nvim-launch")

    ready = {}
    for role in ("b", "old", "new"):
        observed = wait_shell(capture, role, paths[role])
        ready[role] = {
            "observer": str(paths[role]),
            "mode": observed.get("mode"),
            "nvim_pid": observed.get("nvim_pid"),
            "job_pid": observed.get("job_pid"),
            "buffer": observed.get("buffer"),
            "winid": observed.get("winid"),
            "height": observed.get("height"),
            "width": observed.get("width"),
        }

    observer_script_rel = "tests/hp/scroll_lifecycle_observer.vim"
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
        "observer_script": observer_script_rel,
        "roles": {},
        "paths": {
            "observer_b": str(paths["b"]),
            "observer_old": str(paths["old"]),
            "observer_new": str(paths["new"]),
            "a_startup": str(capture / "lifecycle-a-startup.json"),
            "a_input": str(capture / "lifecycle-a-input.jsonl"),
            "a_emitted": str(capture / "lifecycle-a-emitted.json"),
            "a_size": str(capture / "lifecycle-a-size.json"),
            "a_response": str(capture / "lifecycle-a-response.json"),
            "b_startup": str(capture / "lifecycle-b-startup.json"),
            "b_input": str(capture / "lifecycle-b-input.jsonl"),
            "b_emitted": str(capture / "lifecycle-b-emitted.json"),
            "b_size": str(capture / "lifecycle-b-size.json"),
            "old_status": str(capture / "lifecycle-old-status.txt"),
            "b_status": str(capture / "lifecycle-b-status.txt"),
            "new_status": str(capture / "lifecycle-new-status.txt"),
        },
        "old_notice": common.NOTICE,
        "old_shell_marker": common.OLD_SHELL_MARKER,
        "old_shell_text": "printf '%s\\n' LIFE''SHELL_OK",
        "launch_commands": launch_commands,
    }

    def role_entry(pane: dict, observer: Path) -> dict:
        return {
            "workspace_id": pane.get("workspace_id"),
            "tab_id": pane.get("tab_id"),
            "pane_id": pane.get("pane_id"),
            "terminal_id": pane.get("terminal_id"),
            "observer": str(observer),
        }

    bindings["roles"] = {
        "b": role_entry(b_pane, paths["b"]),
        "old": role_entry(old_pane, paths["old"]),
        "new": role_entry(new_pane, paths["new"]),
    }

    commands = {}
    def wrapper_command(role: str, marker: str, status_path: Path, hp_argv: list[str]) -> str:
        tokens = [
            python, str(wrapper), "--status", str(status_path), "--marker", marker,
            "--runtime-dir", str(runtime_short), "--hp", str(hp), "--", *hp_argv,
        ]
        return shlex.join(tokens)

    a_args = [
        "run", str(fixture), "--role", "A",
        "--record", bindings["paths"]["a_startup"],
        "--input", bindings["paths"]["a_input"],
        "--emitted", bindings["paths"]["a_emitted"],
        "--size-ledger", bindings["paths"]["a_size"],
        "--response-ledger", bindings["paths"]["a_response"],
    ]
    b_args = [
        "run", str(fixture), "--role", "B",
        "--record", bindings["paths"]["b_startup"],
        "--input", bindings["paths"]["b_input"],
        "--emitted", bindings["paths"]["b_emitted"],
        "--size-ledger", bindings["paths"]["b_size"],
    ]
    commands["old_hp"] = wrapper_command("old", "LIFEOLD_RETURNED", Path(bindings["paths"]["old_status"]), a_args)
    commands["b_hp"] = wrapper_command("b", "LIFEB_RETURNED", Path(bindings["paths"]["b_status"]), b_args)
    commands["new_attach"] = wrapper_command("new", "LIFENEW_RETURNED", Path(bindings["paths"]["new_status"]), ["attach"])
    bindings["commands"] = commands
    bindings["ready"] = ready
    bindings["time"] = time.time()

    common.atomic_json(capture / "lifecycle-bindings.json", bindings)
    log(capture, f"contexts ready old={old_pane['pane_id']}/{old_pane.get('terminal_id')} new={new_pane['pane_id']}/{new_pane.get('terminal_id')} b={b_pane['pane_id']}/{b_pane.get('terminal_id')}")
    print(json.dumps({"bindings": str(capture / "lifecycle-bindings.json"), "ready": ready}, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SetupFailure as error:
        print(f"lifecycle setup failed: {error}", file=sys.stderr)
        raise SystemExit(1)
