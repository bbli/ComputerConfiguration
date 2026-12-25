"""START-BLOCKED: live startup approval prompt is displayed and user input reaches the same run.

Uses the retained real original-Herdr-TUI/private-tmux/clean-Neovim/public-socket/
procfs/rendered-screen/event harness. The controlled external executable named pi
is an offline fixture, not hp instrumentation.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from tests.hp.cli_pi_support import CliPiRuntimeMixin
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    PlaceARuntime,
    SetupError,
    _json_envelope,
    _live_process,
    _snapshot_from,
    strip_ansi,
)


class StartBlockedRuntime(CliPiRuntimeMixin, PlaceARuntime):
    """Prepared controlled startup-prompt fixture for START-BLOCKED."""

    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.cwd = self.private / "caller-cwd"
        self.cwd.mkdir(mode=0o700)
        self.operand_name = "operand file.txt"
        self.operand = self.cwd / self.operand_name
        self.operand.write_text("START-BLOCKED fixture cwd\n", encoding="utf-8")
        self.caller_bin = self.private / "caller-bin"
        self.caller_bin.mkdir(mode=0o700)
        self.records = self.private / "records"
        self.records.mkdir(mode=0o700)
        self.decoy_bin = self.private / "decoy-bin"
        self.decoy_bin.mkdir(mode=0o700)
        self.decoy_invoked = self.private / "decoy-invoked"
        self.sentinel = self.private / "sentinel-must-not-exist"
        self.token = secrets.token_hex(6)
        self.approval = f"approval-{self.run_id}-{secrets.token_hex(4)}"
        self.token_file = self.private / "pi-token"
        self.token_file.write_text(self.token + "\n", encoding="utf-8")
        self.token_file.chmod(0o600)
        self.approval_file = self.private / "pi-approval"
        self.approval_file.write_text(self.approval + "\n", encoding="utf-8")
        self.approval_file.chmod(0o600)
        self.fixture_pi = self.caller_bin / "pi"
        self.fixture_pi.write_text(
            "#!/usr/bin/python3\n"
            "import json, os, pathlib, select, sys, termios, time\n"
            "pid = os.getpid()\n"
            "tail = pathlib.Path(f'/proc/{pid}/stat').read_text().split(') ', 1)[1].split()\n"
            "start = tail[19]\n"
            "token = pathlib.Path(os.environ['BLOCKED_FIXTURE_TOKEN_FILE']).read_text().strip()\n"
            "approval = pathlib.Path(os.environ['BLOCKED_FIXTURE_APPROVAL_FILE']).read_text().strip()\n"
            "record_dir = pathlib.Path(os.environ['BLOCKED_FIXTURE_RECORD_DIR'])\n"
            "def atomic(name, obj):\n"
            "    tmp = record_dir / ('.tmp-' + name + '-' + str(pid))\n"
            "    tmp.write_text(json.dumps(obj) + '\\n')\n"
            "    os.replace(tmp, record_dir / name)\n"
            "prompt = f'BLOCKED_PROMPT:{token}:PID={pid}:START={start}'\n"
            "approved_marker = f'BLOCKED_APPROVED:{token}:PID={pid}:START={start}'\n"
            "record = {'pid': pid, 'start': start, 'argv': sys.argv, 'cwd': os.getcwd(),\n"
            "          'stdin_isatty': os.isatty(0), 'stdout_isatty': os.isatty(1),\n"
            "          'stderr_isatty': os.isatty(2), 'exe': sys.executable,\n"
            "          'script': sys.argv[0], 'state': 'waiting_for_approval',\n"
            "          'token_is_argv': token in sys.argv, 'approval_is_argv': approval in sys.argv}\n"
            "atomic(f'record-{pid}.json', record)\n"
            "try:\n"
            "    attrs = termios.tcgetattr(0)\n"
            "    attrs[3] = attrs[3] & ~(termios.ICANON | termios.ECHO)\n"
            "    attrs[6][termios.VMIN] = 0\n"
            "    attrs[6][termios.VTIME] = 0\n"
            "    termios.tcsetattr(0, termios.TCSANOW, attrs)\n"
            "except Exception:\n"
            "    pass\n"
            "print(prompt, flush=True)\n"
            "buf = b''\n"
            "received_bytes = 0\n"
            "received_lines = 0\n"
            "approved = False\n"
            "state = 'waiting'\n"
            "last_wait_write = 0.0\n"
            "while True:\n"
            "    now = time.time()\n"
            "    if now - last_wait_write >= 0.05:\n"
            "        atomic(f'wait-{pid}.json', {'pid': pid, 'start': start, 'state': state,\n"
            "            'prompt_emitted': True, 'received_bytes': received_bytes,\n"
            "            'received_lines': received_lines, 'approved': approved,\n"
            "            'approved_emitted': approved, 'time': now})\n"
            "        last_wait_write = now\n"
            "    ready, _, _ = select.select([0], [], [], 0.1)\n"
            "    if not ready:\n"
            "        continue\n"
            "    try:\n"
            "        chunk = os.read(0, 4096)\n"
            "    except OSError:\n"
            "        chunk = b''\n"
            "    if not chunk:\n"
            "        time.sleep(0.1)\n"
            "        continue\n"
            "    received_bytes += len(chunk)\n"
            "    buf += chunk\n"
            "    while True:\n"
            "        positions = [p for p in (buf.find(b'\\r'), buf.find(b'\\n')) if p >= 0]\n"
            "        if not positions:\n"
            "            break\n"
            "        idx = min(positions)\n"
            "        line = buf[:idx]\n"
            "        buf = buf[idx + 1:]\n"
            "        if not line:\n"
            "            continue\n"
            "        received_lines += 1\n"
            "        text = line.decode('utf-8', 'replace')\n"
            "        if text == approval and not approved:\n"
            "            approved = True\n"
            "            state = 'approved'\n"
            "            post = {'pid': pid, 'start': start, 'token': token,\n"
            "                    'received_line': text, 'exact_expected': True,\n"
            "                    'received_after_prompt': True, 'time': time.time(),\n"
            "                    'received_bytes_total': received_bytes,\n"
            "                    'received_lines_total': received_lines}\n"
            "            atomic(f'post-{pid}.json', post)\n"
            "            atomic(f'wait-{pid}.json', {'pid': pid, 'start': start, 'state': state,\n"
            "                'prompt_emitted': True, 'received_bytes': received_bytes,\n"
            "                'received_lines': received_lines, 'approved': approved,\n"
            "                'approved_emitted': True, 'time': time.time()})\n"
            "            last_wait_write = time.time()\n"
            "            print(approved_marker, flush=True)\n"
            "        elif not approved:\n"
            "            state = 'unexpected_input_before_approval'\n"
            "            atomic(f'unexpected-{pid}.json', {'pid': pid, 'start': start,\n"
            "                'received_line': text, 'exact_expected': text == approval,\n"
            "                'received_bytes': received_bytes, 'time': time.time()})\n"
            "        else:\n"
            "            print(f'BLOCKED_ECHO:{token}:{text}', flush=True)\n",
            encoding="utf-8",
        )
        self.fixture_pi.chmod(0o755)
        self.decoy_pi = self.decoy_bin / "pi"
        self.decoy_pi.write_text(
            "#!/bin/sh\n"
            f"printf 'DECOY-PI-SHOULD-NOT-RUN\\n' > {shlex.quote(str(self.decoy_invoked))}\n"
            "exit 93\n",
            encoding="utf-8",
        )
        self.decoy_pi.chmod(0o755)
        self.server_path = str(self.decoy_bin) + ":" + self.minimal_path
        self.clean_env["PATH"] = self.server_path
        self.argsv: list[str] = []
        self.fixture_source = self.fixture_pi.read_text(encoding="utf-8")
        self.shell_probe = self.private / "shell-pi-resolution"
        self.cwd_probe = self.private / "shell-cwd-resolution"
        self._write_start_blocked_identity()

    def _write_start_blocked_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "start_blocked_support.py",
            self.repo / "tests" / "hp" / "test_start_blocked.py",
        ):
            if path.is_file():
                extra[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True
            ).strip()
        except Exception:
            head = None
        self.save(
            "start-blocked-source-identity.json",
            json.dumps(
                {
                    "scenario": "START-BLOCKED",
                    "checkout": str(self.repo),
                    "git_head": head,
                    "candidate_files_sha256": identity.get("files_sha256", {}),
                    "scenario_files_sha256": extra,
                    "intended_argv": [],
                },
                indent=2,
            )
            + "\n",
        )

    def prompt_marker(self, record: dict[str, Any]) -> str:
        return f"BLOCKED_PROMPT:{self.token}:PID={record['pid']}:START={record['start']}"

    def approved_marker(self, record: dict[str, Any]) -> str:
        return f"BLOCKED_APPROVED:{self.token}:PID={record['pid']}:START={record['start']}"

    def prepare_caller_shell(self, origin: Origin) -> dict[str, Any]:
        export = (
            f"export PATH={shlex.quote(str(self.caller_bin))}:$PATH "
            f"BLOCKED_FIXTURE_TOKEN_FILE={shlex.quote(str(self.token_file))} "
            f"BLOCKED_FIXTURE_APPROVAL_FILE={shlex.quote(str(self.approval_file))} "
            f"BLOCKED_FIXTURE_RECORD_DIR={shlex.quote(str(self.records))} && "
            f"command -v pi > {shlex.quote(str(self.shell_probe))} && "
            f"pwd > {shlex.quote(str(self.cwd_probe))}"
        )
        self.submit_line(origin, export, "prepare-caller-shell")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            if self.shell_probe.is_file() and self.cwd_probe.is_file():
                break
            deadline.sleep(0.25)
        else:
            self.tmux_capture("prepare-shell-timeout", allow_failure=True)
            raise SetupError("caller shell did not resolve pi/cwd probe within 30s")
        resolved_pi = self.shell_probe.read_text(encoding="utf-8").strip()
        resolved_cwd = self.cwd_probe.read_text(encoding="utf-8").strip()
        proc_cwd = None
        job_pid = (getattr(self, "callback", None) or {}).get("job_pid")
        if job_pid:
            try:
                proc_cwd = os.readlink(f"/proc/{job_pid}/cwd")
            except OSError:
                proc_cwd = None
        info = {
            "resolved_pi": resolved_pi,
            "expected_pi": str(self.fixture_pi),
            "shell_resolved_cwd": resolved_cwd,
            "expected_cwd": str(self.cwd),
            "job_pid": job_pid,
            "proc_cwd": proc_cwd,
            "operand_exists": self.operand.is_file(),
            "server_has_caller_bin": str(self.caller_bin) in self.server_path,
            "decoy_invoked_before": self.decoy_invoked.exists(),
            "sentinel_exists_before": self.sentinel.exists(),
            "server_path_has_decoy": str(self.decoy_bin) in self.server_path,
        }
        self.save("stage1-shell-context.json", json.dumps(info, indent=2) + "\n")
        if (
            resolved_pi != str(self.fixture_pi)
            or resolved_cwd != str(self.cwd)
            or not info["operand_exists"]
            or info["server_has_caller_bin"]
            or not info["server_path_has_decoy"]
            or info["decoy_invoked_before"]
            or info["sentinel_exists_before"]
        ):
            raise SetupError(f"caller shell context not established: {info}")
        return info

    def build_hp_command(self) -> str:
        command = shlex.quote(self.hp_bin)
        self.save("intended-argv.json", "[]\n")
        self.save("intended-shell-command.txt", command + "\n")
        return command

    def wait_fixture_record(self) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            records = sorted(self.records.glob("record-*.json"))
            if len(records) == 1:
                try:
                    record = json.loads(records[0].read_text(encoding="utf-8"))
                except ValueError:
                    record = None
                if isinstance(record, dict):
                    self.save("fixture-record.json", json.dumps(record, indent=2) + "\n")
                    return record
            self.log(f"fixture-record wait index={index} count={len(records)}")
            deadline.sleep(0.25)
        self.tmux_capture("fixture-record-timeout", allow_failure=True)
        raise SetupError("controlled pi fixture startup record did not appear within 30s")

    def wait_wait_record(self, pid: int) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        path = self.records / f"wait-{pid}.json"
        index = 0
        while deadline.remaining() > 0:
            index += 1
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                record = None
            if isinstance(record, dict) and record.get("prompt_emitted") is True:
                self.save("fixture-wait-initial.json", json.dumps(record, indent=2) + "\n")
                return record
            deadline.sleep(0.1)
        raise SetupError("fixture wait/pre-response chronology record did not appear within 30s")

    def observe_actual_invocation(self, origin: Origin, record: dict[str, Any]) -> dict[str, Any]:
        pid = int(record["pid"])
        start = str(record["start"])
        proc_live = _live_process(pid, start)
        try:
            cmdline_raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            cmdline_raw = b""
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = None
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            exe = None
        try:
            stat_tail = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].split()
            stat_start = stat_tail[19]
        except (OSError, IndexError):
            stat_start = None
        observed_cmdline = [part.decode("utf-8", "replace") for part in cmdline_raw.split(b"\0") if part]
        expected_cmdline = ["/usr/bin/python3", str(self.fixture_pi)]
        record_argv = record.get("argv")
        expected_record_argv = [str(self.fixture_pi)]
        ready = self.hp_state["ready"]
        child = ready.get("child", {})
        facts = {
            "pid": pid,
            "start": start,
            "proc_live": proc_live,
            "proc_stat_start": stat_start,
            "proc_cwd": cwd,
            "proc_exe": exe,
            "proc_cmdline": observed_cmdline,
            "expected_cmdline_shebang": expected_cmdline,
            "record_argv": record_argv,
            "expected_record_argv": expected_record_argv,
            "record_cwd": record.get("cwd"),
            "record_stdin_isatty": record.get("stdin_isatty"),
            "record_stdout_isatty": record.get("stdout_isatty"),
            "record_stderr_isatty": record.get("stderr_isatty"),
            "record_script": record.get("script"),
            "hp_child": child,
            "hp_child_matches": child.get("pid") == pid and str(child.get("start")) == start,
            "expected_cwd": str(self.cwd),
            "expected_fixture_pi": str(self.fixture_pi),
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
            "token_in_argv": self.token in json.dumps(self.argsv) or bool(record.get("token_is_argv")),
            "approval_in_argv": self.approval in json.dumps(self.argsv) or bool(record.get("approval_is_argv")),
            "token_in_fixture_source": self.token in self.fixture_source,
            "approval_in_fixture_source": self.approval in self.fixture_source,
            "origin_pane": origin.pane_id,
        }
        self.save("stage2-actual-invocation.json", json.dumps(facts, indent=2) + "\n")
        forwarding_ok = all(
            [
                proc_live,
                stat_start == start,
                cwd is not None and Path(cwd).resolve() == self.cwd.resolve(),
                observed_cmdline == expected_cmdline,
                record_argv == expected_record_argv,
                Path(str(record.get("cwd"))).resolve() == self.cwd.resolve(),
                record.get("stdin_isatty") is True,
                record.get("stdout_isatty") is True,
                record.get("stderr_isatty") is True,
                record.get("script") == str(self.fixture_pi),
                facts["hp_child_matches"],
                not facts["decoy_invoked"],
                not facts["sentinel_exists"],
                not facts["token_in_argv"],
                not facts["approval_in_argv"],
                not facts["token_in_fixture_source"],
                not facts["approval_in_fixture_source"],
            ]
        )
        facts["matched"] = forwarding_ok
        self.save("stage2-actual-invocation-assessed.json", json.dumps(facts, indent=2) + "\n")
        if not forwarding_ok:
            raise AssertionError("START-BLOCKED actual invocation differs from prepared executable/cwd/argv: " + json.dumps(facts, indent=2))
        return facts

    def _read_json(self, path: Path) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _wait_json(self, path: Path, predicate, label: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            data = self._read_json(path)
            if isinstance(data, dict) and predicate(data):
                self.save(f"{label}-observed.json", json.dumps(data, indent=2) + "\n")
                return data
            self.log(f"{label} wait index={index}")
            deadline.sleep(0.05)
        raise SetupError(f"{label} did not appear within 30s")

    def wait_post_record(self, pid: int, record: dict[str, Any]) -> dict[str, Any]:
        path = self.records / f"post-{pid}.json"
        return self._wait_json(
            path,
            lambda d: d.get("pid") == pid and str(d.get("start")) == str(record["start"]) and d.get("exact_expected") is True and d.get("received_after_prompt") is True,
            "fixture-post-record",
        )

    def current_identity_snapshot(self, origin: Origin, record: dict[str, Any], label: str) -> dict[str, Any]:
        pid = int(record["pid"])
        runs = []
        runs_dir = self.store_path / "runs" if self.store_path else None
        if runs_dir is not None and runs_dir.is_dir():
            for run_dir in sorted(runs_dir.iterdir()):
                if not run_dir.is_dir():
                    continue
                runs.append({
                    "name": run_dir.name,
                    "run": self._read_json(run_dir / "run.json"),
                    "config": self._read_json(run_dir / "config.json"),
                    "ready": self._read_json(run_dir / "ready.json"),
                    "controller": self._read_json(run_dir / "controller.json"),
                    "result_present": (run_dir / "result.json").is_file(),
                    "withdrawn_present": (run_dir / "withdrawn.json").is_file(),
                    "failure_present": (run_dir / "failure.json").is_file(),
                })
        snap = _snapshot_from(_json_envelope(self.session_command(f"{label}-snapshot", ["api", "snapshot"], allow_failure=False).stdout))
        out: dict[str, Any] = {
            "run_count": len(runs),
            "runs": runs,
            "result_any": any(r["result_present"] for r in runs),
            "withdrawn_any": any(r["withdrawn_present"] for r in runs),
            "failure_any": any(r["failure_present"] for r in runs),
            "record_files": sorted(p.name for p in self.records.glob("record-*.json")),
            "post_present": (self.records / f"post-{pid}.json").is_file(),
            "unexpected_present": (self.records / f"unexpected-{pid}.json").is_file(),
            "wait": self._read_json(self.records / f"wait-{pid}.json"),
            "child_live": _live_process(int(record["pid"]), str(record["start"])),
            "public": {
                "focused_workspace_id": snap.get("focused_workspace_id"),
                "focused_tab_id": snap.get("focused_tab_id"),
                "focused_pane_id": snap.get("focused_pane_id"),
                "agents": sorted(
                    (a.get("pane_id"), a.get("terminal_id"), a.get("tab_id"), a.get("workspace_id"), a.get("name"))
                    for a in (snap.get("agents") or [])
                ),
                "tabs": sorted(
                    (t.get("tab_id"), t.get("workspace_id"), t.get("label"))
                    for t in (snap.get("tabs") or [])
                ),
                "panes": sorted(
                    (p.get("pane_id"), p.get("tab_id"), p.get("workspace_id"), p.get("terminal_id"))
                    for p in (snap.get("panes") or [])
                ),
            },
        }
        return out

    def capture_live_identity(self, origin: Origin, record: dict[str, Any], label: str) -> dict[str, Any]:
        ident = self.current_identity_snapshot(origin, record, label)
        self.save(f"{label}-live-identity.json", json.dumps(ident, indent=2, default=str) + "\n")
        return ident

    def sample_during_prompt(self, origin: Origin, record: dict[str, Any], label: str, marker: str) -> dict[str, Any]:
        pid = int(record["pid"])
        run = self.hp_state["run"]
        ready = self.hp_state["ready"]
        controller = self.hp_state["controller"]
        P = run["pane_id"]
        C = origin.pane_id
        _, p_text = self.pane_read(f"{label}-backing", P)
        _, c_text = self.pane_read(f"{label}-origin", C)
        outer = self.tmux_capture(f"{label}-outer", allow_failure=True)
        o_text = strip_ansi(outer.stdout)
        wait = self._read_json(self.records / f"wait-{pid}.json")
        unexpected = (self.records / f"unexpected-{pid}.json").is_file()
        post = (self.records / f"post-{pid}.json").is_file()
        snapshot = self.current_identity_snapshot(origin, record, label)
        checks = {
            "prompt_in_backing": marker in p_text,
            "prompt_in_origin": marker in c_text,
            "prompt_in_outer": marker in o_text,
            "wait_state_waiting": isinstance(wait, dict) and wait.get("state") == "waiting",
            "no_received_bytes": isinstance(wait, dict) and wait.get("received_bytes") == 0,
            "no_received_lines": isinstance(wait, dict) and wait.get("received_lines") == 0,
            "not_approved": isinstance(wait, dict) and wait.get("approved") is False,
            "no_post_record": post is False,
            "no_unexpected_record": unexpected is False,
            "child_live": snapshot["child_live"] is True,
            "no_result": snapshot["result_any"] is False,
            "no_withdrawn": snapshot["withdrawn_any"] is False,
            "no_failure": snapshot["failure_any"] is False,
            "one_run": snapshot["run_count"] == 1,
            "one_startup_record": len(snapshot["record_files"]) == 1,
            "controller_live": _live_process(controller["process"]["pid"], controller["process"]["start"]),
            "supervisor_live": _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"]),
        }
        result = {"label": label, "time": time.time(), "marker": marker, "checks": checks, "wait": wait, "snapshot": snapshot, "max_mtime": self._latest_record_mtime()}
        self.save(f"{label}-observation.json", json.dumps(result, indent=2, default=str) + "\n")
        if not all(checks.values()):
            raise AssertionError(f"{label} pre-response prompt state contradicted: {checks}")
        return result

    def _latest_record_mtime(self) -> float:
        times = []
        for path in self.records.iterdir():
            try:
                times.append(path.stat().st_mtime)
            except OSError:
                pass
        return max(times) if times else 0.0

    def sample_after_approval(self, origin: Origin, record: dict[str, Any], post: dict[str, Any], label: str, approved_marker: str) -> dict[str, Any]:
        pid = int(record["pid"])
        run = self.hp_state["run"]
        ready = self.hp_state["ready"]
        controller = self.hp_state["controller"]
        P = run["pane_id"]
        C = origin.pane_id
        _, p_text = self.pane_read(f"{label}-backing", P)
        _, c_text = self.pane_read(f"{label}-origin", C)
        outer = self.tmux_capture(f"{label}-outer", allow_failure=True)
        o_text = strip_ansi(outer.stdout)
        wait = self._read_json(self.records / f"wait-{pid}.json")
        snapshot = self.current_identity_snapshot(origin, record, label)
        checks = {
            "post_exact_expected": post.get("exact_expected") is True and post.get("received_line") == self.approval,
            "post_after_prompt": post.get("received_after_prompt") is True,
            "approved_marker_in_backing": approved_marker in p_text,
            "approved_marker_in_origin": approved_marker in c_text,
            "approved_marker_in_outer": approved_marker in o_text,
            "wait_approved": isinstance(wait, dict) and wait.get("state") == "approved" and wait.get("approved") is True,
            "received_bytes_nonzero": isinstance(wait, dict) and int(wait.get("received_bytes", 0)) > 0,
            "received_lines_one": isinstance(wait, dict) and wait.get("received_lines") == 1,
            "child_live": snapshot["child_live"] is True,
            "no_result": snapshot["result_any"] is False,
            "no_withdrawn": snapshot["withdrawn_any"] is False,
            "no_failure": snapshot["failure_any"] is False,
            "one_run": snapshot["run_count"] == 1,
            "one_startup_record": len(snapshot["record_files"]) == 1,
            "controller_live": _live_process(controller["process"]["pid"], controller["process"]["start"]),
            "supervisor_live": _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"]),
        }
        result = {"label": label, "time": time.time(), "checks": checks, "post": post, "wait": wait, "snapshot": snapshot}
        self.save(f"{label}-observation.json", json.dumps(result, indent=2, default=str) + "\n")
        if not all(checks.values()):
            raise AssertionError(f"{label} post-response/fixture state contradicted: {checks}")
        return result

    def evaluate_preservation(self, origin: Origin, record: dict[str, Any], baseline: dict[str, Any], post_state: dict[str, Any], final: dict[str, Any]) -> dict[str, Any]:
        base_run = baseline["runs"][0] if baseline["run_count"] == 1 else {}
        post_run = post_state["runs"][0] if post_state["run_count"] == 1 else {}
        b_ready = base_run.get("ready") or {}
        p_ready = post_run.get("ready") or {}
        b_controller = base_run.get("controller") or {}
        p_controller = post_run.get("controller") or {}
        b_run_data = base_run.get("run") or {}
        p_run_data = post_run.get("run") or {}
        checks = {
            "one_run_baseline": baseline["run_count"] == 1,
            "one_run_post": post_state["run_count"] == 1,
            "same_run_id": b_run_data.get("id") == p_run_data.get("id"),
            "same_pane_tab_terminal": (b_run_data.get("pane_id"), b_run_data.get("tab_id"), b_run_data.get("terminal_id")) == (p_run_data.get("pane_id"), p_run_data.get("tab_id"), p_run_data.get("terminal_id")),
            "same_supervisor": b_ready.get("supervisor") == p_ready.get("supervisor"),
            "same_child": b_ready.get("child") == p_ready.get("child"),
            "same_controller": b_controller.get("process") == p_controller.get("process"),
            "same_controller_host": (b_controller.get("pane_id"), b_controller.get("terminal_id")) == (p_controller.get("pane_id"), p_controller.get("terminal_id")),
            "same_fixture_record": baseline["record_files"] == post_state["record_files"],
            "same_startup_identity": record.get("pid") == post_state["wait"].get("pid") and str(record.get("start")) == str(post_state["wait"].get("start")),
            "no_result_baseline": baseline["result_any"] is False,
            "no_result_post": post_state["result_any"] is False,
            "no_withdrawn_baseline": baseline["withdrawn_any"] is False,
            "no_withdrawn_post": post_state["withdrawn_any"] is False,
            "no_second_run": post_state["run_count"] == 1 and baseline["run_count"] == 1,
            "no_unexpected_input": baseline["unexpected_present"] is False and post_state["unexpected_present"] is False,
            "same_public_focus_origin": baseline["public"]["focused_workspace_id"] == origin.workspace_id and baseline["public"]["focused_tab_id"] == origin.tab_id and baseline["public"]["focused_pane_id"] == origin.pane_id and post_state["public"]["focused_workspace_id"] == origin.workspace_id and post_state["public"]["focused_tab_id"] == origin.tab_id and post_state["public"]["focused_pane_id"] == origin.pane_id,
            "same_public_agents": baseline["public"]["agents"] == post_state["public"]["agents"],
            "same_public_tabs": baseline["public"]["tabs"] == post_state["public"]["tabs"],
            "same_public_panes": baseline["public"]["panes"] == post_state["public"]["panes"],
            "controller_host_baseline_origin": b_controller.get("pane_id") == origin.pane_id and b_controller.get("terminal_id") == origin.terminal_id,
            "controller_host_post_origin": p_controller.get("pane_id") == origin.pane_id and p_controller.get("terminal_id") == origin.terminal_id,
            "run_id_matches_hp_state": p_run_data.get("id") == self.hp_state["run"].get("id"),
            "child_live_final": _live_process(self.hp_state["ready"]["child"]["pid"], self.hp_state["ready"]["child"]["start"]),
        }
        # final public must still contain the same original agent/tab/pane identities
        final_agents = sorted(
            (a.get("pane_id"), a.get("terminal_id"), a.get("tab_id"), a.get("workspace_id"), a.get("name"))
            for a in (final.get("snapshot", {}).get("agents") or [])
        )
        checks["same_final_agents"] = final_agents == baseline["public"]["agents"]
        result = {"checks": checks, "matched": all(checks.values())}
        self.save("stage4-preservation-checks.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise AssertionError("START-BLOCKED preservation identity/focus outcome contradicted: " + json.dumps(result, indent=2, default=str))
        return result
