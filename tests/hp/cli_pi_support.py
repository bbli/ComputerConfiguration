"""CLI-PI: default hp invocation forwards ordered pi argv and caller cwd.

Real clean Neovim runs in an owned original-Herdr-TUI origin. The caller PATH
resolves private controlled Lite/pi executables. Lite records its handoff and
execs pi, which records its kernel startup facts and stays interactive. These
are external fixtures, not
hp instrumentation; hp's process spawning, PTY attachment and focus behavior
remain the real candidate under test.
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

from tests.hp.label_support import expected_backing_label
from tests.hp.lite_support import install_lite_fixture
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _json_envelope,
    _live_process,
    _pane_from,
    _result,
    _sgr_style,
    _snapshot_from,
    _tab_from,
    strip_ansi,
)


class CliPiRuntimeMixin:
    """Prepared CLI-PI fixture plus observations over the retained real harness."""

    def _init_cli_pi(self) -> None:
        self.cwd = self.private / "caller-cwd"
        self.cwd.mkdir(mode=0o700)
        self.operand_name = "operand file.txt"
        self.operand = self.cwd / self.operand_name
        self.operand.write_text("CLI-PI relative file operand\n", encoding="utf-8")
        self.caller_bin = self.private / "caller-bin"
        self.caller_bin.mkdir(mode=0o700)
        self.fixture_lite = install_lite_fixture(self.caller_bin)
        self.records = self.private / "records"
        self.records.mkdir(mode=0o700)
        self.decoy_bin = self.private / "decoy-bin"
        self.decoy_bin.mkdir(mode=0o700)
        self.decoy_invoked = self.private / "decoy-invoked"
        self.sentinel = self.private / "sentinel-must-not-exist"
        self.token = secrets.token_hex(6)
        self.token_file = self.private / "pi-token"
        self.token_file.write_text(self.token + "\n", encoding="utf-8")
        self.token_file.chmod(0o600)
        self.fixture_pi = self.caller_bin / "pi"
        self.fixture_pi.write_text(
            "#!/usr/bin/python3\n"
            "import json, os, pathlib, sys\n"
            "pid = os.getpid()\n"
            "tail = pathlib.Path(f'/proc/{pid}/stat').read_text().split(') ', 1)[1].split()\n"
            "start = tail[19]\n"
            "token = pathlib.Path(os.environ['CLIPI_FIXTURE_TOKEN_FILE']).read_text().strip()\n"
            "record_dir = pathlib.Path(os.environ['CLIPI_FIXTURE_RECORD_DIR'])\n"
            "record = {'pid': pid, 'start': start, 'argv': sys.argv, 'cwd': os.getcwd(),\n"
            "          'stdin_isatty': os.isatty(0), 'stdout_isatty': os.isatty(1),\n"
            "          'stderr_isatty': os.isatty(2), 'exe': sys.executable,\n"
            "          'script': sys.argv[0], 'token_is_argv': token in sys.argv}\n"
            "tmp = record_dir / f'.record-{pid}'\n"
            "tmp.write_text(json.dumps(record) + '\\n')\n"
            "os.replace(tmp, record_dir / f'record-{pid}.json')\n"
            "print(f'CLIPI_READY:{token}:PID={pid}:START={start}', flush=True)\n"
            "for line in sys.stdin:\n"
            "    value = line.rstrip('\\r\\n')\n"
            "    if value:\n"
            "        print(f'CLIPI_ECHO:{token}:{value}', flush=True)\n",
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
        self.argsv = [
            "--provider", "fixture-provider",
            "--model", "fixture/model[1m]",
            self.operand_name,
            f"prompt with spaces; touch {self.sentinel}",
        ]
        self.fixture_source = self.fixture_pi.read_text(encoding="utf-8")
        self.shell_probe = self.private / "shell-pi-resolution"
        self.cwd_probe = self.private / "shell-cwd-resolution"

    def _write_cli_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "cli_pi_support.py",
            self.repo / "tests" / "hp" / "test_cli_pi.py",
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
            "cli-pi-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "cli_pi_files_sha256": extra,
                    "scenario": "CLI-PI",
                },
                indent=2,
            ) + "\n",
        )

    def create_origin_at_cwd(self, workspace_label: str, origin_label: str) -> Origin:
        created = self.session_command(
            "workspace-create",
            ["workspace", "create", "--cwd", str(self.cwd), "--label", workspace_label, "--focus"],
            allow_failure=False,
        )
        result = _result(_json_envelope(created.stdout))
        workspace, tab, root_pane = result.get("workspace"), result.get("tab"), result.get("root_pane")
        if not isinstance(workspace, dict) or not isinstance(tab, dict) or root_pane is None:
            raise SetupError("workspace create response missing workspace/tab/root_pane")
        workspace_id = workspace["workspace_id"]
        tab_id = tab["tab_id"]
        pane_id = root_pane["pane_id"] if isinstance(root_pane, dict) else str(root_pane)
        self.session_command("origin-tab-rename", ["tab", "rename", tab_id, origin_label], allow_failure=False)
        tab_info = _tab_from(_json_envelope(self.session_command("origin-tab-get", ["tab", "get", tab_id], allow_failure=False).stdout))
        pane_info = _pane_from(_json_envelope(self.session_command("origin-pane-get", ["pane", "get", pane_id], allow_failure=False).stdout))
        snap = _snapshot_from(_json_envelope(self.session_command("origin-baseline-snapshot", ["api", "snapshot"], allow_failure=False).stdout))
        if (
            tab_info.get("label") != origin_label
            or tab_info.get("tab_id") != tab_id
            or tab_info.get("workspace_id") != workspace_id
            or pane_info.get("pane_id") != pane_id
            or pane_info.get("workspace_id") != workspace_id
            or pane_info.get("tab_id") != tab_id
        ):
            raise SetupError("fresh origin tab/pane read-back does not match created identities")
        if (
            snap.get("focused_workspace_id") != workspace_id
            or snap.get("focused_tab_id") != tab_id
            or snap.get("focused_pane_id") != pane_id
        ):
            raise SetupError("origin setup did not focus the created W/O/C")
        origin = Origin(
            workspace_id=workspace_id,
            workspace_label=workspace_label,
            tab_id=tab_id,
            label=origin_label,
            pane_id=pane_id,
            terminal_id=pane_info["terminal_id"],
        )
        self.origin = origin
        self.log(f"origin workspace={workspace_id} tab={tab_id} pane={pane_id} terminal={origin.terminal_id} cwd={self.cwd}")
        return origin

    def submit_line(self, origin: Origin, line: str, label: str) -> None:
        self.save(f"{label}-line.txt", line + "\n")
        text = self.session_command(f"{label}-text", ["pane", "send-text", origin.pane_id, line], allow_failure=False)
        self.log(f"{label}-text disposition status={text.returncode}")
        enter = self.session_command(f"{label}-enter", ["pane", "send-keys", origin.pane_id, "enter"], allow_failure=False)
        self.log(f"{label}-enter disposition status={enter.returncode}")

    def prepare_caller_shell(self, origin: Origin) -> dict[str, Any]:
        export = (
            f"export PATH={shlex.quote(str(self.caller_bin))}:$PATH "
            f"CLIPI_FIXTURE_TOKEN_FILE={shlex.quote(str(self.token_file))} "
            f"CLIPI_FIXTURE_RECORD_DIR={shlex.quote(str(self.records))} && "
            f"command -v pi > {shlex.quote(str(self.shell_probe))} && "
            f"pwd > {shlex.quote(str(self.cwd_probe))}"
        )
        self.submit_line(origin, export, "prepare-caller-shell")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            if (
                self.shell_probe.is_file()
                and self.cwd_probe.is_file()
                and self.shell_probe.read_text(encoding="utf-8").strip()
                and self.cwd_probe.read_text(encoding="utf-8").strip()
            ):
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
        }
        self.save("stage1-shell-context.json", json.dumps(info, indent=2) + "\n")
        if (
            resolved_pi != str(self.fixture_pi)
            or resolved_cwd != str(self.cwd)
            or not info["operand_exists"]
            or info["server_has_caller_bin"]
            or info["decoy_invoked_before"]
            or info["sentinel_exists_before"]
        ):
            raise SetupError(f"caller shell context not established: {info}")
        return info

    def build_hp_command(self) -> str:
        command = shlex.join([self.hp_bin, *self.argsv])
        self.save("intended-argv.json", json.dumps(self.argsv, indent=2) + "\n")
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
        expected_cmdline = ["/usr/bin/python3", str(self.fixture_pi), *self.argsv]
        record_argv = record.get("argv")
        expected_record_argv = [str(self.fixture_pi), *self.argsv]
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
            "hp_kind": self.hp_state["run"].get("kind"),
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
            "token_in_argv": self.token in json.dumps(self.argsv),
            "token_in_fixture_source": self.token in self.fixture_source,
            "origin_pane": origin.pane_id,
        }
        self.save("stage2-actual-invocation.json", json.dumps(facts, indent=2) + "\n")
        forwarding_ok = all(
            [
                proc_live,
                stat_start == start,
                reset_cwd_ok := (cwd is not None and Path(cwd).resolve() == self.cwd.resolve()),
                observed_cmdline == expected_cmdline,
                record_argv == expected_record_argv,
                Path(str(record.get("cwd"))).resolve() == self.cwd.resolve(),
                record.get("stdin_isatty") is True,
                record.get("stdout_isatty") is True,
                record.get("stderr_isatty") is True,
                record.get("script") == str(self.fixture_pi),
                facts["hp_child_matches"],
                facts["hp_kind"] == self.fixture_pi.name,
                not facts["decoy_invoked"],
                not facts["sentinel_exists"],
                not facts["token_in_argv"],
                not facts["token_in_fixture_source"],
            ]
        )
        facts["matched"] = forwarding_ok
        self.save("stage2-actual-invocation-assessed.json", json.dumps(facts, indent=2) + "\n")
        if not forwarding_ok:
            raise AssertionError("CLI-PI actual invocation facts differ from intended executable/cwd/argv: " + json.dumps(facts, indent=2))
        return facts

    def wait_marker_everywhere(self, P: str, C: str, marker: str, label: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        summary: dict[str, Any] = {"marker": marker, "seen": {}}
        while deadline.remaining() > 0:
            index += 1
            _, p_text = self.pane_read(f"{label}-{index:02}-backing", P)
            _, c_text = self.pane_read(f"{label}-{index:02}-origin", C)
            outer = self.tmux_capture(f"{label}-{index:02}-outer", allow_failure=True)
            o_text = strip_ansi(outer.stdout)
            seen = {
                "backing": marker in p_text,
                "origin": marker in c_text,
                "outer": marker in o_text,
            }
            summary["seen"] = seen
            summary["last_index"] = index
            self.log(f"{label} poll index={index} seen={seen}")
            if all(seen.values()):
                summary["settled"] = True
                self.save(f"{label}-settled-backing.txt", p_text)
                self.save(f"{label}-settled-origin.txt", c_text)
                self.save(f"{label}-settled-outer.txt", o_text)
                return summary
            deadline.sleep(0.5)
        summary["settled"] = False
        self.save(f"{label}-timeout-backing.txt", p_text)
        self.save(f"{label}-timeout-origin.txt", c_text)
        self.save(f"{label}-timeout-outer.txt", o_text)
        self.save(f"{label}-summary.json", json.dumps(summary, indent=2) + "\n")
        raise SetupError(f"{label} marker did not appear in backing/origin/outer within 30s")

    def evaluate_stage3(self, origin: Origin, record: dict[str, Any], ready_marker: str, echo_marker: str,
                        ready_summary: dict[str, Any], echo_summary: dict[str, Any],
                        final: dict[str, Any], fence: dict[str, Any], start_seq: int) -> dict[str, Any]:
        run = self.hp_state["run"]
        ready = self.hp_state["ready"]
        P, B, W, O, C = run["pane_id"], run["tab_id"], origin.workspace_id, origin.tab_id, origin.pane_id
        layout_root = final["layout_export"].get("layout", {}).get("root", {})
        def find_leaf(node: dict[str, Any]) -> dict[str, Any] | None:
            if node.get("type") == "pane":
                return node if node.get("pane_id") == P else None
            return find_leaf(node.get("first", {})) or find_leaf(node.get("second", {}))
        leaf = find_leaf(layout_root)
        tabs = final["tabs"]
        tab_ids = [tab.get("tab_id") for tab in tabs]
        backing_tab = final["backing_tab"]
        backing_pane = final["backing_pane"]
        backing_process = final["backing_process"]
        snap = final["snapshot"]
        baseline_ansi = (self.out / "origin-nvim-baseline-outer.ansi.txt").read_text(encoding="utf-8", errors="replace")
        base_matches = []
        for line in baseline_ansi.splitlines():
            base_matches.extend(_sgr_style(line, origin.label))
        final_origin_matches, final_backing_matches = [], []
        for line in final["outer_ansi"].splitlines():
            final_origin_matches.extend(_sgr_style(line, origin.label))
            final_backing_matches.extend(_sgr_style(line, expected_backing_label(origin.label)))
        base_style = base_matches[0]["style"] if base_matches else None
        final_origin_style = final_origin_matches[0]["style"] if final_origin_matches else None
        final_backing_style = final_backing_matches[0]["style"] if final_backing_matches else None
        style_matches = (
            base_style is not None
            and final_origin_style == base_style
            and final_backing_style is not None
            and final_backing_style != final_origin_style
        )
        entries = fence.get("entries", [])
        fence1_seq = fence.get("fence1_seq")
        valid_stream = bool(fence.get("valid"))
        in_window = [
            entry for entry in entries
            if start_seq < entry["seq"] < (fence1_seq or 0)
            and entry["payload"].get("event") in {"workspace_focused", "tab_focused", "pane_focused"}
        ]
        violations = []
        for entry in in_window:
            event = entry["payload"].get("event")
            data = entry["payload"].get("data", {})
            if event == "workspace_focused":
                wrong = data.get("workspace_id") != W
            elif event == "tab_focused":
                wrong = data.get("tab_id") != O or data.get("workspace_id") != W
            else:
                wrong = data.get("pane_id") != C or data.get("workspace_id") != W
            if wrong:
                violations.append({"seq": entry["seq"], "payload": entry["payload"]})
        public_origin_selected = (
            snap.get("focused_workspace_id") == W
            and snap.get("focused_tab_id") == O
            and snap.get("focused_pane_id") == C
        )
        checks = {
            "pane_belongs_workspace": backing_pane.get("workspace_id") == W,
            "pane_belongs_tab": backing_pane.get("tab_id") == B,
            "pane_terminal_matches": backing_pane.get("terminal_id") == run.get("terminal_id"),
            "tab_workspace_matches": backing_tab.get("workspace_id") == W,
            "tab_in_workspace_list": B in tab_ids,
            "tab_label_exact": backing_tab.get("label") == expected_backing_label(origin.label),
            "visible_outer_contains_label": expected_backing_label(origin.label) in strip_ansi(final["outer"]),
            "pane_process_supervisor_matches": backing_process.get("shell_pid") == ready["supervisor"]["pid"],
            "layout_command_matches": bool(leaf and leaf.get("command") == run.get("command")),
            "child_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "backing_contains_ready": ready_marker in final["backing_text"],
            "origin_contains_ready": ready_marker in final["origin_text"],
            "outer_contains_ready": ready_marker in strip_ansi(final["outer"]),
            "backing_contains_echo": echo_marker in final["backing_text"],
            "origin_contains_echo": echo_marker in final["origin_text"],
            "outer_contains_echo": echo_marker in strip_ansi(final["outer"]),
            "ready_marker_settled_all": bool(ready_summary.get("settled")),
            "echo_marker_settled_all": bool(echo_summary.get("settled")),
            "final_public_selected_origin": public_origin_selected,
            "outer_origin_style_retained": style_matches,
            "event_subscription_valid": valid_stream,
            "event_fence1_received": fence.get("fence1_seq") is not None,
            "event_fence2_received": fence.get("fence2_seq") is not None,
            "no_non_origin_focus": not violations,
        }
        result = {
            "checks": checks,
            "ready_marker": ready_marker,
            "echo_marker": echo_marker,
            "in_window_focus_count": len(in_window),
            "in_window_backing_focus_violations": violations,
            "style_evidence": {
                "baseline_origin_matches": base_matches,
                "final_origin_matches": final_origin_matches,
                "final_backing_matches": final_backing_matches,
            },
            "matched": all(checks.values()),
        }
        self.save("outer-focus-style.json", json.dumps(result["style_evidence"], indent=2) + "\n")
        self.save("stage3-placement-attachment.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise AssertionError("CLI-PI placement/attachment/focus differs: " + json.dumps(result, indent=2, default=str))
        return result
