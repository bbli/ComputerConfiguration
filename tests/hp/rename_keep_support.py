"""RENAME-KEEP-RUN support: preserve live hp identity across explicit origin rename.

Extends the retained real original-Herdr-TUI/private-tmux/clean-Neovim rename
runtime. The controlled external pi fixture is the real hp original child; no
Herdr backend, helper, supervisor, attach or lifecycle behavior is mocked.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _json_envelope,
    _live_process,
    _pane_from,
    _process_stat,
    _result,
    _sgr_style,
    _tab_from,
    strip_ansi,
)
from tests.hp.rename_origin_support import RenameOriginRuntime


class RenameKeepRuntime(RenameOriginRuntime):
    """Real rename/attach runtime with pre-rename event and sibling attach capture."""

    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._write_rename_keep_identity()

    def _write_rename_keep_identity(self) -> None:
        existing = self._read_json(self.out / "source-identity.json") or {}
        files: dict[str, str] = {}
        candidates = [
            *sorted((self.repo / ".local" / "share" / "hp" / "hp_lib").glob("*.py")),
            self.repo / "docs" / "hp.md",
            self.repo / "tests" / "hp" / "rename_origin_support.py",
            self.repo / "tests" / "hp" / "test_rename_origin.py",
            self.repo / "tests" / "hp" / "rename_keep_support.py",
            self.repo / "tests" / "hp" / "test_origin_rename_keep.py",
            self.repo / "tests" / "hp" / "place_a_support.py",
            self.repo / "tests" / "hp" / "cli_pi_support.py",
            self.repo / "tests" / "hp" / "launch_repeat_support.py",
            self.repo / "tests" / "hp" / "lite_support.py",
            self.repo / "tests" / "hp" / "label_support.py",
        ]
        for path in candidates:
            if path.is_file():
                files[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True
            ).strip()
        except Exception:
            head = None
        try:
            status = subprocess.check_output(
                ["git", "-C", str(self.repo), "status", "--short"], text=True
            )
        except Exception:
            status = None
        self.save(
            "rename-keep-source-identity.json",
            json.dumps(
                {
                    "existing_source_identity": existing,
                    "git_head": head,
                    "git_status": status,
                    "rename_keep_files_sha256": files,
                    "scenario": "RENAME-KEEP-RUN",
                },
                indent=2,
                default=str,
            )
            + "\n",
        )

    # ---------- Stage 1: owned runtime/session/dedicated identity witnesses ----------
    def observe_actual_invocation(self, origin, record: dict[str, Any]) -> dict[str, Any]:
        """Validate the real controlled invocation while allowing candidate defaults.

        The retained CLI-PI helper requires an exact argv equal to the caller's
        explicit args. Current hp intentionally prepends its documented default
        provider/model pair for default launches. Here the real process and
        record must agree on both that prefix and the exact caller payload; the
        rename claim does not require suppressing the candidate's default args.
        """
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
        observed_cmdline = [
            part.decode("utf-8", "replace") for part in cmdline_raw.split(b"\0") if part
        ]
        record_argv = record.get("argv")
        ready = self.hp_state["ready"]
        child = ready.get("child", {})
        payload_len = len(self.argsv)
        proc_suffix = observed_cmdline[-payload_len:] if payload_len else observed_cmdline
        record_suffix = (
            record_argv[-payload_len:]
            if isinstance(record_argv, list) and payload_len
            else record_argv
        )
        proc_prefix = (
            observed_cmdline[2:-payload_len]
            if payload_len and len(observed_cmdline) >= payload_len + 2
            else []
        )
        record_prefix = (
            record_argv[1:-payload_len]
            if isinstance(record_argv, list)
            and payload_len
            and len(record_argv) >= payload_len + 1
            else []
        )
        facts = {
            "pid": pid,
            "start": start,
            "proc_live": proc_live,
            "proc_stat_start": stat_start,
            "proc_cwd": cwd,
            "proc_exe": exe,
            "proc_cmdline": observed_cmdline,
            "record_argv": record_argv,
            "caller_payload": self.argsv,
            "observed_prefix": proc_prefix,
            "record_prefix": record_prefix,
            "proc_suffix_matches_caller_payload": proc_suffix == self.argsv,
            "record_suffix_matches_caller_payload": record_suffix == self.argsv,
            "proc_record_prefix_agree": proc_prefix == record_prefix,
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
                cwd is not None and Path(cwd).resolve() == self.cwd.resolve(),
                bool(observed_cmdline)
                and observed_cmdline[0] == "/usr/bin/python3"
                and len(observed_cmdline) >= 2
                and observed_cmdline[1] == str(self.fixture_pi),
                facts["proc_suffix_matches_caller_payload"],
                facts["record_suffix_matches_caller_payload"],
                facts["proc_record_prefix_agree"],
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
            raise AssertionError(
                "RENAME-KEEP-RUN actual invocation facts differ from intended executable/cwd/caller payload: "
                + json.dumps(facts, indent=2)
            )
        return facts

    def capture_stage1_session(self) -> dict[str, Any]:
        entry, result = self.sessions("stage1-session-entry", allow_failure=False)
        checks = {
            "entry_present": isinstance(entry, dict),
            "entry_name_matches": bool(entry and entry.get("name") == self.session_name),
            "entry_running": bool(entry and entry.get("running") is True),
            "socket_matches_owned": bool(
                entry and entry.get("socket_path") == self.socket_path and self.socket_path
            ),
            "session_dir_matches_owned": bool(
                entry
                and self.session_dir is not None
                and Path(str(entry.get("session_dir"))) == self.session_dir
            ),
        }
        snapshot = self._snapshot("stage1-session-snapshot")
        outer = self.tmux_capture("stage1-session-outer", allow_failure=False)
        outer_text = strip_ansi(outer.stdout)
        checks.update(
            {
                "snapshot_version": bool(snapshot.get("version")),
                "outer_nonblank": bool(outer_text.strip()),
                "session_command_status_zero": result.returncode == 0,
            }
        )
        info = {
            "entry": entry,
            "session_command_status": result.returncode,
            "socket_path": self.socket_path,
            "session_dir": str(self.session_dir) if self.session_dir else None,
            "snapshot": snapshot,
            "outer_text": outer_text,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("stage1-session-entry.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise SetupError(
                "RENAME-KEEP-RUN Stage 1 owned session/API/client not established: "
                + json.dumps(checks, indent=2)
            )
        return info

    # ---------- Stage 2: event window and existing-client active stream ----------
    def capture_stage2_focus_window(
        self,
        subscription,
        origin: Origin,
        state: dict[str, Any],
        start_seq: int,
        settled_seq: int,
    ) -> dict[str, Any]:
        W, O, C = origin.workspace_id, origin.tab_id, origin.pane_id
        entries = subscription.entries()
        window = [entry for entry in entries if start_seq < entry["seq"] <= settled_seq]
        focus = [
            entry
            for entry in window
            if entry["payload"].get("event")
            in {"workspace_focused", "tab_focused", "pane_focused"}
        ]
        violations: list[dict[str, Any]] = []
        for entry in focus:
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
        checks = {
            "subscription_acked": bool(subscription.acked),
            "subscription_no_protocol_error": subscription.protocol_error is None,
            "subscription_open_through_settle": not subscription.eof,
            "no_non_origin_focus_through_relabel": not violations,
        }
        info = {
            "start_seq": start_seq,
            "settled_seq": settled_seq,
            "subscription_ack_raw": subscription.ack_raw.decode("utf-8", "replace"),
            "total_entries": len(entries),
            "window_entries": window,
            "focus_entries": focus,
            "focus_violations": violations,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("stage2-focus-window.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise SetupError(
                "RENAME-KEEP-RUN Stage 2 pre-rename focus window invalid: "
                + json.dumps(checks, indent=2)
            )
        return info

    def capture_stage2_active_stream(
        self,
        origin: Origin,
        state: dict[str, Any],
        baseline: dict[str, Any],
        record: dict[str, Any],
        input_line: str,
        echo_marker: str,
        echo_summary: dict[str, Any],
    ) -> dict[str, Any]:
        run, ready, old_controller = state["run"], state["ready"], state["controller"]
        controller_now = self._read_json(state["path"] / "controller.json")
        helper = self.inspect_helper("stage2-active-helper")
        forbidden = {
            name: self._read_json(state["path"] / name)
            for name in ("result.json", "withdrawn.json", "retirement.json", "failure.json")
        }
        checks = {
            "input_line_exact": input_line,
            "echo_marker_settled_all": bool(echo_summary.get("settled")),
            "controller_same_process_live": bool(
                isinstance(controller_now, dict)
                and controller_now.get("process") == old_controller.get("process")
                and controller_now.get("pane_id") == origin.pane_id
                and controller_now.get("terminal_id") == origin.terminal_id
                and _live_process(
                    old_controller["process"]["pid"], old_controller["process"]["start"]
                )
            ),
            "supervisor_same_live": _live_process(
                ready["supervisor"]["pid"], ready["supervisor"]["start"]
            ),
            "child_same_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "fixture_same_live": _live_process(record["pid"], record["start"]),
            "helper_owned_live": bool(helper.get("owned_live")),
            "one_run_dir": len(self._run_dirs_for_state(state)) == 1,
            "one_fixture_record": len(sorted(self.records.glob("record-*.json"))) == 1,
            "no_result": forbidden["result.json"] is None,
            "no_withdrawn": forbidden["withdrawn.json"] is None,
            "no_retirement": forbidden["retirement.json"] is None,
            "no_failure": forbidden["failure.json"] is None,
            "same_run_id": run.get("id") == baseline.get("run_id"),
        }
        info = {
            "input_line": input_line,
            "echo_marker": echo_marker,
            "echo_summary": echo_summary,
            "controller_now": controller_now,
            "helper": helper,
            "forbidden_run_state": forbidden,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("stage2-active-stream.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise AssertionError(
                "RENAME-KEEP-RUN Stage 2 existing client stream mismatch: "
                + json.dumps(checks, indent=2)
            )
        return info

    # ---------- Stage 3: real sibling origin pane and explicit takeover ----------
    def split_origin_sibling_pane(self, origin: Origin) -> tuple[Origin, dict[str, Any]]:
        split = self.session_command(
            "stage3-sibling-split",
            [
                "pane",
                "split",
                origin.pane_id,
                "--direction",
                "down",
                "--ratio",
                "0.35",
                "--cwd",
                str(self.cwd),
                "--no-focus",
            ],
            allow_failure=False,
        )
        body = _result(_json_envelope(split.stdout))
        pane = body.get("pane")
        if isinstance(pane, str):
            pane_id = pane
            pane_info = self._pane_get("stage3-sibling-pane-get", pane_id)
        elif isinstance(pane, dict):
            pane_id = pane.get("pane_id")
            if not pane_id:
                raise SetupError(f"sibling split response missing pane_id: {split.stdout!r}")
            pane_info = self._pane_get("stage3-sibling-pane-get", pane_id)
        else:
            raise SetupError(f"sibling split response missing pane: {split.stdout!r}")
        if (
            pane_info.get("tab_id") != origin.tab_id
            or pane_info.get("workspace_id") != origin.workspace_id
            or pane_info.get("pane_id") == origin.pane_id
            or pane_info.get("terminal_id") == origin.terminal_id
        ):
            raise SetupError(
                "sibling client pane is not a distinct pane/terminal in the originating tab"
            )
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        shell_pid = None
        shell_start = None
        shell_info: dict[str, Any] = {}
        while deadline.remaining() > 0:
            index += 1
            shell_info = self._process_info(f"stage3-sibling-shell-{index:02}", pane_id)
            candidate = shell_info.get("shell_pid")
            if candidate and _live_process(candidate):
                stat = _process_stat(candidate)
                if stat:
                    shell_pid, shell_start = candidate, stat["start"]
                    break
            deadline.sleep(0.25)
        if not shell_pid or not shell_start:
            raise SetupError("sibling client ordinary shell process was not established")
        sibling = Origin(
            workspace_id=origin.workspace_id,
            workspace_label=origin.workspace_label,
            tab_id=origin.tab_id,
            label=origin.label,
            pane_id=pane_id,
            terminal_id=pane_info["terminal_id"],
        )
        info = {
            "split_command": split.argv,
            "split_status": split.returncode,
            "split_stdout": split.stdout.decode("utf-8", "replace"),
            "split_stderr": split.stderr.decode("utf-8", "replace"),
            "pane": pane_info,
            "process_info": shell_info,
            "shell": {"pid": int(shell_pid), "start": str(shell_start)},
            "same_origin_tab": pane_info.get("tab_id") == origin.tab_id,
            "same_workspace": pane_info.get("workspace_id") == origin.workspace_id,
            "distinct_pane": pane_id != origin.pane_id,
            "distinct_terminal": pane_info.get("terminal_id") != origin.terminal_id,
            "matched": bool(
                split.returncode == 0
                and pane_info.get("tab_id") == origin.tab_id
                and pane_info.get("workspace_id") == origin.workspace_id
                and pane_id != origin.pane_id
                and pane_info.get("terminal_id") != origin.terminal_id
                and _live_process(int(shell_pid), str(shell_start))
            ),
        }
        self.save("stage3-sibling-pane.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise SetupError("RENAME-KEEP-RUN Stage 3 sibling pane not established")
        self.log(
            f"sibling origin pane={sibling.pane_id} terminal={sibling.terminal_id} "
            f"shell={shell_pid}/{shell_start}"
        )
        return sibling, info

    def prepare_sibling_shell(self, sibling: Origin) -> dict[str, Any]:
        prefix = "HP_RENAME_KEEP_SIBLING_"
        suffix = f"{self.run_id.upper()}_OK"
        marker = prefix + suffix
        command = f"printf '%s%s\\n' {prefix} {suffix}"
        self.submit_line(sibling, command, "stage3-sibling-shell-ready")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        pane_text = outer_text = ""
        while deadline.remaining() > 0:
            index += 1
            _, pane_text = self.pane_read(f"stage3-sibling-ready-{index:02}", sibling.pane_id)
            outer = self.tmux_capture(f"stage3-sibling-ready-{index:02}-outer", allow_failure=True)
            outer_text = strip_ansi(outer.stdout)
            self.log(
                f"sibling-shell-ready index={index} pane={marker in pane_text} "
                f"outer={marker in outer_text}"
            )
            if marker in pane_text and marker in outer_text:
                info = {
                    "marker": marker,
                    "command": command,
                    "pane_text": pane_text,
                    "outer_text": outer_text,
                    "matched": True,
                }
                self.save(
                    "stage3-sibling-shell-ready.json",
                    json.dumps(info, indent=2, default=str) + "\n",
                )
                return info
            deadline.sleep(0.5)
        info = {
            "marker": marker,
            "command": command,
            "pane_text": pane_text,
            "outer_text": outer_text,
            "matched": False,
        }
        self.save(
            "stage3-sibling-shell-timeout.json",
            json.dumps(info, indent=2, default=str) + "\n",
        )
        raise SetupError("sibling ordinary shell did not accept a command within 30s")

    def submit_sibling_attach(self, sibling: Origin) -> str:
        command = shlex.join([self.hp_bin, "attach"])
        self.save("stage3-attach-command.txt", command + "\n")
        self.submit_line(sibling, command, "stage3-attach")
        return command

    def wait_sibling_takeover_controller(
        self,
        state: dict[str, Any],
        old_controller: dict[str, Any],
        sibling: Origin,
    ) -> dict[str, Any]:
        old_proc = old_controller["process"]
        path = state["path"] / "controller.json"
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last: dict[str, Any] | None = None
        while deadline.remaining() > 0:
            index += 1
            current = self._read_json(path)
            last = current
            live = new_identity = host_sibling = old_dead = False
            if isinstance(current, dict) and isinstance(current.get("process"), dict):
                proc = current["process"]
                live = _live_process(proc.get("pid"), proc.get("start"))
                new_identity = (
                    proc.get("pid") != old_proc.get("pid")
                    or str(proc.get("start")) != str(old_proc.get("start"))
                )
                host_sibling = (
                    current.get("pane_id") == sibling.pane_id
                    and current.get("terminal_id") == sibling.terminal_id
                )
                old_dead = not _live_process(old_proc.get("pid"), old_proc.get("start"))
            self.log(
                f"sibling-takeover wait index={index} present={bool(current)} live={live} "
                f"new={new_identity} host_sibling={host_sibling} old_dead={old_dead}"
            )
            if live and new_identity and host_sibling and old_dead:
                info = {
                    "controller": current,
                    "old_controller": old_controller,
                    "new_client_live": live,
                    "new_identity_differs": new_identity,
                    "controller_host_sibling": host_sibling,
                    "controller_host_origin_tab": current.get("pane_id") == sibling.pane_id
                    and current.get("terminal_id") == sibling.terminal_id,
                    "old_token_absent": current.get("token") != old_controller.get("token"),
                    "old_client_dead": old_dead,
                    "one_run_dir": len(self._run_dirs_for_state(state)) == 1,
                    "one_fixture_record": len(sorted(self.records.glob("record-*.json"))) == 1,
                }
                self.save(
                    "stage3-attach-controller.json",
                    json.dumps(info, indent=2, default=str) + "\n",
                )
                if not all(
                    info[key]
                    for key in (
                        "new_client_live",
                        "new_identity_differs",
                        "controller_host_sibling",
                        "old_token_absent",
                        "old_client_dead",
                        "one_run_dir",
                        "one_fixture_record",
                    )
                ):
                    raise AssertionError(f"takeover controller continuity invalid: {info}")
                self.hp_state = {**state, "controller": current}
                return info
            deadline.sleep(0.25)
        self.archive_hp_state("sibling-takeover-timeout")
        self.save(
            "stage3-attach-controller-timeout.json",
            json.dumps({"last": last}, indent=2, default=str) + "\n",
        )
        raise SetupError(
            "explicit hp attach from sibling origin pane did not establish a live takeover controller within 30s"
        )

    def observe_old_client_displaced(
        self, origin: Origin, old_controller: dict[str, Any]
    ) -> dict[str, Any]:
        old_proc = old_controller["process"]
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_text = ""
        notice: dict[str, Any] | None = None
        while deadline.remaining() > 0:
            index += 1
            _, text = self.pane_read(f"stage3-old-notice-{index:02}", origin.pane_id)
            last_text = text
            if "displaced" in text and "backing agent retained" in text:
                notice = {"text": text, "observed": True}
                break
            deadline.sleep(0.5)
        if notice is None:
            self.save("stage3-old-notice-timeout.txt", last_text)
            raise AssertionError("old hp client pane did not show displaced-controller notice")
        prefix = "HP_RENAME_KEEP_OLD_SHELL_"
        suffix = f"{self.run_id.upper()}_OK"
        marker = prefix + suffix
        command = f"printf '%s%s\\n' {prefix} {suffix}"
        self.submit_line(origin, command, "stage3-old-shell-usable")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        pane_text = outer_text = ""
        while deadline.remaining() > 0:
            index += 1
            _, pane_text = self.pane_read(f"stage3-old-shell-usable-{index:02}", origin.pane_id)
            outer = self.tmux_capture(
                f"stage3-old-shell-usable-{index:02}-outer", allow_failure=True
            )
            outer_text = strip_ansi(outer.stdout)
            self.log(
                f"old-shell-usable index={index} pane={marker in pane_text} "
                f"outer={marker in outer_text}"
            )
            if marker in pane_text and marker in outer_text:
                info = {
                    "old_controller": old_controller,
                    "old_client_dead": not _live_process(
                        old_proc.get("pid"), old_proc.get("start")
                    ),
                    "notice": notice,
                    "shell_marker": marker,
                    "shell_command": command,
                    "pane_text": pane_text,
                    "outer_text": outer_text,
                    "usable": True,
                    "shell_marker_contiguous_only_after_execution": True,
                    "matched": bool(
                        not _live_process(old_proc.get("pid"), old_proc.get("start"))
                        and "displaced" in notice["text"]
                    ),
                }
                self.save(
                    "stage3-old-client-displaced.json",
                    json.dumps(info, indent=2, default=str) + "\n",
                )
                if not info["matched"]:
                    raise AssertionError("old client/controller displacement not confirmed")
                return info
            deadline.sleep(0.5)
        info = {
            "old_controller": old_controller,
            "old_client_dead": not _live_process(old_proc.get("pid"), old_proc.get("start")),
            "notice": notice,
            "shell_marker": marker,
            "shell_command": command,
            "pane_text": pane_text,
            "outer_text": outer_text,
            "usable": False,
            "matched": False,
        }
        self.save(
            "stage3-old-shell-timeout.json",
            json.dumps(info, indent=2, default=str) + "\n",
        )
        raise AssertionError("old client terminal did not return to a usable shell after takeover")

    def capture_sibling_final(self, sibling: Origin) -> dict[str, Any]:
        pane = self._pane_get("stage3-sibling-final-pane", sibling.pane_id)
        process = self._process_info("stage3-sibling-final-process", sibling.pane_id)
        read_text, text = self.pane_read("stage3-sibling-final-text", sibling.pane_id)
        read_ansi, ansi = self.pane_read(
            "stage3-sibling-final-ansi", sibling.pane_id, fmt="ansi"
        )
        info = {
            "pane": pane,
            "process_info": process,
            "text": text,
            "read_text": read_text,
            "ansi": ansi,
            "read_ansi": read_ansi,
            "matched": bool(
                pane.get("pane_id") == sibling.pane_id
                and pane.get("tab_id") == sibling.tab_id
                and pane.get("terminal_id") == sibling.terminal_id
                and pane.get("workspace_id") == sibling.workspace_id
            ),
        }
        self.save("stage3-sibling-final.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise AssertionError("sibling client pane final identity mismatch")
        return info

    def evaluate_stage3_final_sibling(
        self,
        origin: Origin,
        sibling: Origin,
        state: dict[str, Any],
        baseline: dict[str, Any],
        stage2: dict[str, Any],
        record: dict[str, Any],
        u: dict[str, Any],
        attachment: dict[str, Any],
        ready_marker: str,
        echo_marker: str,
        echo_summary: dict[str, Any],
        final: dict[str, Any],
        sibling_final: dict[str, Any],
        fence: dict[str, Any],
        start_seq: int,
    ) -> dict[str, Any]:
        run, ready, controller = (
            self.hp_state["run"],
            self.hp_state["ready"],
            self.hp_state["controller"],
        )
        P, B, C, O, W = (
            run["pane_id"],
            run["tab_id"],
            origin.pane_id,
            origin.tab_id,
            origin.workspace_id,
        )
        layout_root = final["layout_export"].get("layout", {}).get("root", {})

        def find_leaf(node: dict[str, Any]) -> dict[str, Any] | None:
            if node.get("type") == "pane":
                return node if node.get("pane_id") == P else None
            return find_leaf(node.get("first", {})) or find_leaf(node.get("second", {}))

        leaf = find_leaf(layout_root)
        tabs = final["tabs"]
        backing_tab = final["backing_tab"]
        backing_pane = final["backing_pane"]
        backing_process = final["backing_process"]
        snap = final["snapshot"]
        base_style = (
            stage2.get("outer_origin_styles") or [{}]
        )[0].get("style")
        final_origin_styles: list[dict[str, Any]] = []
        final_backing_styles: list[dict[str, Any]] = []
        for line in final["outer_ansi"].splitlines():
            final_origin_styles.extend(_sgr_style(line, self.review_origin_label))
            final_backing_styles.extend(_sgr_style(line, self.review_backing_label))
        final_origin_style = (
            final_origin_styles[0]["style"] if final_origin_styles else None
        )
        final_backing_style = (
            final_backing_styles[0]["style"] if final_backing_styles else None
        )
        style_matches = bool(
            base_style is not None
            and final_origin_style == base_style
            and final_backing_style is not None
            and final_backing_style != final_origin_style
        )
        entries = fence.get("entries", [])
        fence1_seq = fence.get("fence1_seq")
        allowed_panes = {C, sibling.pane_id}
        in_window = [
            entry
            for entry in entries
            if start_seq < entry["seq"] < (fence1_seq or 0)
            and entry["payload"].get("event")
            in {"workspace_focused", "tab_focused", "pane_focused"}
        ]
        violations: list[dict[str, Any]] = []
        for entry in in_window:
            event = entry["payload"].get("event")
            data = entry["payload"].get("data", {})
            if event == "workspace_focused":
                wrong = data.get("workspace_id") != W
            elif event == "tab_focused":
                wrong = data.get("tab_id") != O or data.get("workspace_id") != W
            else:
                wrong = (
                    data.get("pane_id") not in allowed_panes
                    or data.get("workspace_id") != W
                )
            if wrong:
                violations.append({"seq": entry["seq"], "payload": entry["payload"]})
        u_state = self.capture_u_state(u, "stage3")
        controller_now = self._read_json(state["path"] / "controller.json")
        old_proc = baseline["controller"]["process"]
        checks = {
            "same_run_id": run.get("id") == baseline["run_id"],
            "same_pane_tab_origin": P == baseline["pane_id"]
            and B == baseline["tab_id"]
            and origin.tab_id == baseline["origin_tab_id"]
            and C == baseline["origin_pane_id"],
            "backing_label_review_agents": backing_tab.get("tab_id") == B
            and backing_tab.get("label") == self.review_backing_label
            and backing_tab.get("workspace_id") == W,
            "origin_label_review": final["origin_tab"].get("tab_id") == O
            and final["origin_tab"].get("label") == self.review_origin_label,
            "backing_pane_same_workspace_tab_terminal": backing_pane.get("workspace_id")
            == W
            and backing_pane.get("tab_id") == B
            and backing_pane.get("terminal_id") == baseline["terminal_id"],
            "supervisor_same_live": _live_process(
                ready["supervisor"]["pid"], ready["supervisor"]["start"]
            ),
            "child_same_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "fixture_same_live": _live_process(record["pid"], record["start"]),
            "controller_new_live": bool(
                isinstance(controller_now, dict)
                and controller_now.get("process") == controller.get("process")
                and controller_now.get("process") != old_proc
                and _live_process(controller["process"]["pid"], controller["process"]["start"])
            ),
            "old_client_dead": not _live_process(old_proc["pid"], old_proc["start"]),
            "controller_host_sibling": controller.get("pane_id") == sibling.pane_id
            and controller.get("terminal_id") == sibling.terminal_id,
            "old_token_absent": controller.get("token")
            != baseline["controller"].get("token"),
            "one_run_dir": len(self._run_dirs_for_state(state)) == 1,
            "one_fixture_record": len(sorted(self.records.glob("record-*.json"))) == 1,
            "backing_process_supervisor_same": backing_process.get("shell_pid")
            == ready["supervisor"]["pid"],
            "layout_command_matches": bool(
                leaf and leaf.get("command") == run.get("command")
            ),
            "backing_contains_ready": ready_marker in final["backing_text"],
            "sibling_contains_ready": ready_marker in sibling_final["text"],
            "outer_contains_ready": ready_marker in strip_ansi(final["outer"]),
            "backing_contains_echo": echo_marker in final["backing_text"],
            "sibling_contains_echo": echo_marker in sibling_final["text"],
            "outer_contains_echo": echo_marker in strip_ansi(final["outer"]),
            "echo_marker_settled_all": bool(echo_summary.get("settled")),
            "final_public_selected_origin_tab": snap.get("focused_workspace_id") == W
            and snap.get("focused_tab_id") == O
            and snap.get("focused_pane_id") in allowed_panes,
            "outer_origin_style_retained": style_matches,
            "event_subscription_valid": bool(fence.get("valid")),
            "event_fence1_received": fence1_seq is not None,
            "event_fence2_received": fence.get("fence2_seq") is not None,
            "no_non_origin_focus": not violations,
            "u_unchanged": u_state["matched"],
            "duplicate_label_preserved": sum(
                1 for tab in tabs if tab.get("label") == self.review_backing_label
            )
            >= 2,
            "same_sibling_terminal": sibling_final["pane"].get("terminal_id")
            == sibling.terminal_id,
        }
        result = {
            "checks": checks,
            "in_window_focus_count": len(in_window),
            "focus_violations": violations,
            "style_evidence": {
                "stage2_origin_styles": stage2.get("outer_origin_styles", []),
                "final_origin_styles": final_origin_styles,
                "final_backing_styles": final_backing_styles,
            },
            "u_state": u_state,
            "controller_now": controller_now,
            "attachment": attachment,
            "matched": all(checks.values()),
        }
        self.save("stage3-outcome.json", json.dumps(result, indent=2, default=str) + "\n")
        self.save(
            "stage3-outer-focus-style.json",
            json.dumps(result["style_evidence"], indent=2, default=str) + "\n",
        )
        if not result["matched"]:
            failed = {k: v for k, v in checks.items() if not v}
            raise AssertionError(
                f"RENAME-KEEP-RUN Stage 3 outcome mismatch: {json.dumps(failed, indent=2)}"
            )
        return result
