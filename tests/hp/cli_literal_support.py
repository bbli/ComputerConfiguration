"""CLI-LITERAL: escape reserved attach word launches new default pi run."""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

from tests.hp.cli_pi_support import CliPiRuntimeMixin
from tests.hp.launch_repeat_support import LaunchRepeatRuntime
from tests.hp.place_a_support import (
    Deadline,
    SetupError,
    _json_envelope,
    _live_process,
    _pane_from,
    _result,
    _tab_from,
    strip_ansi,
)


class CliLiteralRuntimeMixin(CliPiRuntimeMixin):
    """Real controlled-pi fixture, existing live control A, and escaped B."""

    def _init_cli_pi(self) -> None:
        super()._init_cli_pi()
        self.literal_args = ["attach"]
        self.literal_command = "hp -- attach"
        self.hp_shell_probe = self.private / "shell-hp-resolution"
        self.control_state: dict[str, Any] | None = None
        self.control_record: dict[str, Any] | None = None

    def _write_cli_identity(self) -> None:
        super()._write_cli_identity()
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "cli_literal_support.py",
            self.repo / "tests" / "hp" / "test_cli_literal.py",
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
            "cli-literal-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "cli_literal_files_sha256": extra,
                    "scenario": "CLI-LITERAL",
                },
                indent=2,
            ) + "\n",
        )

    def prepare_caller_shell(self, origin) -> dict[str, Any]:
        info = super().prepare_caller_shell(origin)
        hp_dir = str(Path(self.hp_bin).parent)
        export = (
            f"export PATH={shlex.quote(hp_dir)}:$PATH && "
            f"command -v hp > {shlex.quote(str(self.hp_shell_probe))}"
        )
        self.submit_line(origin, export, "prepare-literal-hp-path")
        deadline = Deadline(self.MAX_WAIT)
        resolved_hp = ""
        while deadline.remaining() > 0:
            if self.hp_shell_probe.is_file():
                resolved_hp = self.hp_shell_probe.read_text(encoding="utf-8").strip()
                if resolved_hp:
                    break
            deadline.sleep(0.25)
        else:
            self.tmux_capture("prepare-hp-path-timeout", allow_failure=True)
            raise SetupError("caller shell did not resolve hp within 30s")
        info["resolved_hp"] = resolved_hp
        info["expected_hp"] = self.hp_bin
        self.save("stage1-literal-shell-context.json", json.dumps(info, indent=2) + "\n")
        if resolved_hp != self.hp_bin:
            raise SetupError(f"caller shell hp resolution differs: {info}")
        return info

    def wait_record_for_pid(self, pid: int, label: str) -> dict[str, Any]:
        path = self.records / f"record-{pid}.json"
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            if path.is_file():
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                except ValueError:
                    record = None
                if isinstance(record, dict):
                    self.save(f"{label}-fixture-record.json", json.dumps(record, indent=2) + "\n")
                    return record
            self.log(f"{label}-fixture-record wait index={index} path={path}")
            deadline.sleep(0.25)
        self.tmux_capture(f"{label}-fixture-record-timeout", allow_failure=True)
        raise SetupError(f"{label}: controlled pi fixture record for pid {pid} did not appear within 30s")

    def observe_fixture_invocation(
        self,
        origin,
        state: dict[str, Any],
        record: dict[str, Any],
        expected_args: list[str],
        label: str,
    ) -> dict[str, Any]:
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
            stat_start = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].split()[19]
        except (OSError, IndexError):
            stat_start = None
        observed_cmdline = [part.decode("utf-8", "replace") for part in cmdline_raw.split(b"\0") if part]
        expected_cmdline = ["/usr/bin/python3", str(self.fixture_pi), *expected_args]
        expected_record_argv = [str(self.fixture_pi), *expected_args]
        child = state["ready"].get("child", {})
        facts = {
            "label": label,
            "pid": pid,
            "start": start,
            "proc_live": proc_live,
            "proc_stat_start": stat_start,
            "proc_cwd": cwd,
            "proc_exe": exe,
            "proc_cmdline": observed_cmdline,
            "expected_cmdline_shebang": expected_cmdline,
            "record_argv": record.get("argv"),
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
            "token_in_argv": self.token in json.dumps(expected_args),
            "token_in_fixture_source": self.token in self.fixture_source,
            "origin_pane": origin.pane_id,
        }
        self.save(f"{label}-actual-invocation.json", json.dumps(facts, indent=2) + "\n")
        forwarding_ok = all(
            [
                proc_live,
                stat_start == start,
                cwd is not None and Path(cwd).resolve() == self.cwd.resolve(),
                observed_cmdline == expected_cmdline,
                record.get("argv") == expected_record_argv,
                Path(str(record.get("cwd"))).resolve() == self.cwd.resolve(),
                record.get("stdin_isatty") is True,
                record.get("stdout_isatty") is True,
                record.get("stderr_isatty") is True,
                record.get("script") == str(self.fixture_pi),
                facts["hp_child_matches"],
                not facts["decoy_invoked"],
                not facts["sentinel_exists"],
                not facts["token_in_argv"],
                not facts["token_in_fixture_source"],
            ]
        )
        facts["matched"] = forwarding_ok
        self.save(f"{label}-actual-invocation-assessed.json", json.dumps(facts, indent=2) + "\n")
        if not forwarding_ok:
            raise AssertionError(
                f"{label}: controlled pi actual invocation differs from expected executable/cwd/argv: "
                + json.dumps(facts, indent=2)
            )
        return facts

    def submit_literal(self, origin) -> str:
        command = self.literal_command
        self.save("literal-submitted-command.txt", command + "\n")
        self.save("literal-intended-argv.json", json.dumps(self.literal_args, indent=2) + "\n")
        self.log(f"literal submit escape command={command!r}")
        text = self.session_command(
            "literal-submit-hp-text",
            ["pane", "send-text", origin.pane_id, command],
            allow_failure=False,
        )
        self.log(f"literal-submit-hp-text disposition status={text.returncode}")
        enter = self.session_command(
            "literal-submit-hp-enter",
            ["pane", "send-keys", origin.pane_id, "enter"],
            allow_failure=False,
        )
        self.log(f"literal-submit-hp-enter disposition status={enter.returncode}")
        return command

    def assert_control_a(
        self,
        origin,
        state: dict[str, Any],
        record: dict[str, Any],
        label: str,
    ) -> dict[str, Any]:
        run = state["run"]
        ready = state["ready"]
        P = run["pane_id"]
        controller = self._read_json(state["path"] / "controller.json")
        pane_payload = self.session_command(
            f"{label}-pane", ["pane", "get", P], allow_failure=False
        )
        pane = _pane_from(_json_envelope(pane_payload.stdout))
        tab_payload = self.session_command(
            f"{label}-tab", ["tab", "get", run["tab_id"]], allow_failure=False
        )
        tab = _tab_from(_json_envelope(tab_payload.stdout))
        process = self._process_info(f"{label}-process", P)
        checks = {
            "run_id": run.get("id"),
            "pane_id": P,
            "terminal_id": run.get("terminal_id"),
            "tab_id": run.get("tab_id"),
            "controller_absent": controller is None,
            "supervisor_live": _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"]),
            "child_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "fixture_live": _live_process(int(record["pid"]), str(record["start"])),
            "pane_present": pane.get("pane_id") == P,
            "pane_terminal_matches": pane.get("terminal_id") == run.get("terminal_id"),
            "pane_tab_matches": pane.get("tab_id") == run.get("tab_id"),
            "pane_workspace_matches": pane.get("workspace_id") == origin.workspace_id,
            "tab_present": tab.get("tab_id") == run.get("tab_id"),
            "process_supervisor_matches": process.get("shell_pid") == ready["supervisor"]["pid"],
        }
        result = {
            "label": label,
            "run": run,
            "ready": ready,
            "fixture_record": record,
            "pane": pane,
            "tab": tab,
            "process_info": process,
            "controller": controller,
            "checks": checks,
            "preserved": all(checks[key] for key in checks if key not in {
                "run_id", "pane_id", "terminal_id", "tab_id"
            }),
        }
        self.save(f"{label}-control.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["preserved"]:
            raise AssertionError(f"control run A was not preserved at {label}: " + json.dumps(result, indent=2, default=str))
        return result

    def evaluate_literal(
        self,
        origin,
        state_a: dict[str, Any],
        record_a: dict[str, Any],
        facts_a: dict[str, Any],
        detach_result: dict[str, Any],
        a_after_detach: dict[str, Any],
        state_b: dict[str, Any],
        record_b: dict[str, Any],
        facts_b: dict[str, Any],
        a_after_b: dict[str, Any],
        stage3: dict[str, Any],
    ) -> dict[str, Any]:
        run_a, run_b = state_a["run"], state_b["run"]
        ready_a, ready_b = state_a["ready"], state_b["ready"]
        checks = {
            "a_distinct_from_b_run_id": run_a.get("id") != run_b.get("id"),
            "a_distinct_from_b_pane": run_a.get("pane_id") != run_b.get("pane_id"),
            "a_distinct_from_b_terminal": run_a.get("terminal_id") != run_b.get("terminal_id"),
            "a_distinct_from_b_supervisor": ready_a["supervisor"] != ready_b["supervisor"],
            "a_distinct_from_b_child": ready_a["child"] != ready_b["child"],
            "a_fixture_distinct_from_b_fixture": record_a.get("pid") != record_b.get("pid"),
            "a_invocation_matched": bool(facts_a.get("matched")),
            "b_invocation_matched": bool(facts_b.get("matched")),
            "b_argv_exact_attach": record_b.get("argv") == [str(self.fixture_pi), "attach"],
            "b_argv_no_wrapper_separator": "--" not in list(record_b.get("argv") or []),
            "detach_result_present": bool(detach_result.get("detached_client")),
            "a_preserved_after_detach": bool(a_after_detach.get("preserved")),
            "a_preserved_after_b": bool(a_after_b.get("preserved")),
            "a_controller_absent_after_detach": bool(a_after_detach["checks"].get("controller_absent")),
            "a_controller_absent_after_b": bool(a_after_b["checks"].get("controller_absent")),
            "b_backing_attachment_normal": bool(stage3.get("matched")),
            "b_new_backing_distinct_from_a": run_b.get("pane_id") != run_a.get("pane_id"),
        }
        observations = {
            "stages": {
                "stage3_invocation": {
                    "a_facts": facts_a,
                    "b_facts": facts_b,
                    "a_record": record_a,
                    "b_record": record_b,
                    "checks": {
                        "a_invocation_matched": checks["a_invocation_matched"],
                        "b_invocation_matched": checks["b_invocation_matched"],
                        "b_argv_exact_attach": checks["b_argv_exact_attach"],
                    },
                    "matched": checks["a_invocation_matched"]
                    and checks["b_invocation_matched"]
                    and checks["b_argv_exact_attach"],
                },
                "stage4_preservation_attachment": {
                    "a_after_detach": a_after_detach,
                    "a_after_b": a_after_b,
                    "stage3": stage3,
                    "checks": {
                        key: value
                        for key, value in checks.items()
                        if key not in {
                            "a_invocation_matched",
                            "b_invocation_matched",
                            "b_argv_exact_attach",
                        }
                    },
                    "matched": all(
                        value
                        for key, value in checks.items()
                        if key not in {
                            "a_invocation_matched",
                            "b_invocation_matched",
                            "b_argv_exact_attach",
                        }
                    ),
                },
            },
            "checks": checks,
            "all_checks_matched": all(checks.values()),
        }
        self.save(
            "cli-literal-outcome-observations.json",
            json.dumps(observations, indent=2, default=str) + "\n",
        )
        if not observations["all_checks_matched"]:
            raise AssertionError(
                "CLI-LITERAL observations did not all match: " + json.dumps(observations, indent=2, default=str)
            )
        return observations
