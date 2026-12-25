"""CLIENT-DETACH real integration support.

Ends an established local hp attachment through the real clean-Neovim
terminal input path and observes local release, terminal restoration and
preservation of the original origin-associated backing agent.  The controlled
external pi fixture records identity and real input; it does not simulate
detach, controller release, terminal restoration or completion.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from tests.hp.client_default_takeover_support import ClientDefaultTakeoverRuntime
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _all_stat_rows,
    _json_envelope,
    _live_process,
    _pane_from,
    _proc_cmdline,
    _process_record,
    _process_stat,
    _result,
    _snapshot_from,
    _tab_from,
    strip_ansi,
)


class ClientDetachRuntime(ClientDefaultTakeoverRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.original_context: dict[str, Any] | None = None
        self.baseline_tty_file = self.private / "detach-tty-baseline.txt"
        self.post_tty_file = self.private / "detach-tty-post.txt"
        self._write_client_detach_identity()

    def _write_client_detach_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "client_detach_support.py",
            self.repo / "tests" / "hp" / "test_client_detach.py",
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
            "client-detach-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "client_detach_files_sha256": extra,
                    "scenario": "CLIENT-DETACH",
                },
                indent=2,
            )
            + "\n",
        )

    def _pane_get(self, label: str, pane_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["pane", "get", pane_id], allow_failure=False)
        return _pane_from(_json_envelope(result.stdout))

    def _tab_get(self, label: str, tab_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["tab", "get", tab_id], allow_failure=False)
        return _tab_from(_json_envelope(result.stdout))

    def process_identity(self, pid: int, label: str) -> dict[str, Any]:
        stat = _process_stat(int(pid))
        return {
            "label": label,
            "pid": int(pid),
            "start": str(stat["start"]) if stat else None,
            "comm": stat.get("comm") if stat else None,
            "cmdline": _proc_cmdline(int(pid)),
            "live": bool(stat and stat.get("state") != "Z"),
        }

    def record_outer_identity(self, label: str) -> dict[str, Any]:
        result = self.tmux_command(
            f"{label}-display",
            [
                "display-message", "-p", "-t", self.tui_pane_id or "",
                "#{session_id} #{pane_id} #{pane_pid}",
            ],
            allow_failure=False,
        )
        fields = result.stdout.decode().strip().split()
        if len(fields) < 3:
            raise SetupError(f"{label}: outer tmux identity unavailable: {result.stdout!r}")
        session_id, pane_id, pid_text = fields[0], fields[1], fields[2]
        pid = int(pid_text)
        stat = _process_stat(pid)
        if not stat:
            raise SetupError(f"{label}: outer Herdr client process not found")
        cmdline = _proc_cmdline(pid)
        info = {
            "label": label,
            "tmux_socket": self.tmux_socket,
            "tmux_session_id": session_id,
            "tmux_pane_id": pane_id,
            "pid": pid,
            "start": str(stat["start"]),
            "cmdline": cmdline,
            "live": _live_process(pid, str(stat["start"])),
        }
        self.save(f"{label}-outer-identity.json", json.dumps(info, indent=2) + "\n")
        if not info["live"] or not any(self.herdr_bin in part for part in cmdline):
            raise SetupError(f"{label}: original outer UI identity not established: {info}")
        return info

    def server_identity(self, label: str) -> dict[str, Any]:
        entry, _ = self.sessions(f"{label}-sessions", allow_failure=False)
        if not entry or entry.get("running") is not True:
            raise SetupError(f"{label}: owned named Herdr session is not running: {entry}")
        if not self.socket_path:
            raise SetupError(f"{label}: socket path unavailable")
        stat = os.stat(self.socket_path)
        snap = _snapshot_from(
            _json_envelope(
                self.session_command(f"{label}-snapshot", ["api", "snapshot"], allow_failure=False).stdout
            )
        )
        info = {
            "label": label,
            "session_name": self.session_name,
            "running": entry.get("running"),
            "session_dir": entry.get("session_dir"),
            "socket_path": self.socket_path,
            "socket_dev": int(stat.st_dev),
            "socket_ino": int(stat.st_ino),
            "version": snap.get("version"),
            "protocol": snap.get("protocol"),
        }
        self.save(f"{label}-server-identity.json", json.dumps(info, indent=2) + "\n")
        return info

    def capture_original_context(self, origin: Origin) -> dict[str, Any]:
        callback = self.callback or {}
        nvim_pid = int(callback["nvim_pid"])
        job_pid = int(callback["job_pid"])
        context = {
            "time": time.time(),
            "server": self.server_identity("stage1-server"),
            "outer": self.record_outer_identity("stage1-outer"),
            "nvim": self.process_identity(nvim_pid, "nvim"),
            "embedded_shell": self.process_identity(job_pid, "embedded-shell"),
            "terminal_callback": callback,
            "origin": {
                "workspace_id": origin.workspace_id,
                "tab_id": origin.tab_id,
                "pane_id": origin.pane_id,
                "terminal_id": origin.terminal_id,
                "label": origin.label,
            },
        }
        self.original_context = context
        self.save("stage1-runtime-context.json", json.dumps(context, indent=2, default=str) + "\n")
        return context

    def capture_prelaunch_public(self, origin: Origin, label: str) -> dict[str, Any]:
        snapshot = _snapshot_from(
            _json_envelope(
                self.session_command(f"{label}-snapshot", ["api", "snapshot"], allow_failure=False).stdout
            )
        )
        tabs = _result(
            _json_envelope(
                self.session_command(
                    f"{label}-tabs", ["tab", "list", "--workspace", origin.workspace_id], allow_failure=False
                ).stdout
            )
        ).get("tabs", [])
        panes = _result(
            _json_envelope(
                self.session_command(
                    f"{label}-panes", ["pane", "list", "--workspace", origin.workspace_id], allow_failure=False
                ).stdout
            )
        ).get("panes", [])
        _, origin_text = self.pane_read(f"{label}-origin-text", origin.pane_id, fmt="text")
        outer_result = self.tmux_capture(f"{label}-outer-text", allow_failure=True)
        outer_text = strip_ansi(outer_result.stdout)
        outer_ansi_result = self.tmux_capture(f"{label}-outer-ansi", color=True, allow_failure=True)
        outer_ansi = outer_ansi_result.stdout.decode("utf-8", "replace")
        style_matches = []
        for line in outer_ansi.splitlines():
            style_matches.extend(self._style_matches(line, origin.label))
        info = {
            "time": time.time(),
            "snapshot": snapshot,
            "tabs": tabs,
            "panes": panes,
            "origin_text": origin_text,
            "outer_text": outer_text,
            "outer_ansi": outer_ansi,
            "origin_style_matches": style_matches,
            "origin_style": style_matches[0]["style"] if style_matches else None,
            "origin": origin.__dict__,
        }
        self.save(f"{label}-public-capture.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def capture_tty_mode(self, origin: Origin, path: Path, label: str) -> str:
        if path.exists():
            raise SetupError(f"{label}: tty-mode capture path unexpectedly already exists: {path}")
        command = f"printf '%s\\n' \"$(stty -g)\" > {shlex.quote(str(path))}"
        self.save(f"{label}-command.txt", command + "\n")
        self.log(f"{label} command={command}")
        self.submit_line(origin, command, label)
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            if path.is_file():
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                if lines and lines[0].strip():
                    mode = lines[0].strip()
                    self.save(
                        f"{label}-mode.json",
                        json.dumps({"mode": mode, "path": str(path), "index": index}, indent=2) + "\n",
                    )
                    return mode
            self.log(f"{label} wait index={index} file_exists={path.exists()}")
            deadline.sleep(0.25)
        self.pane_read(f"{label}-timeout-origin", origin.pane_id)
        self.tmux_capture(f"{label}-timeout-outer", allow_failure=True)
        raise SetupError(f"{label}: original embedded shell TTY-mode observation did not settle within 30s")

    def observe_fixture_startup(self, origin: Origin, raw: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        pid = int(raw["pid"])
        start = str(raw["start"])
        nonce = str(raw["nonce"])
        ready = state["ready"]
        child = ready["child"]
        cmdline = _proc_cmdline(pid)
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = None
        checks = {
            "fixture_live": _live_process(pid, start),
            "hp_child_matches": child.get("pid") == pid and str(child.get("start")) == start,
            "record_argv_exact": raw.get("argv") == [str(self.fixture_pi)],
            "record_script_exact": raw.get("script") == str(self.fixture_pi),
            "record_cwd_matches": bool(cwd) and Path(cwd).resolve() == self.cwd.resolve(),
            "record_tty": raw.get("stdin_isatty") is True
            and raw.get("stdout_isatty") is True
            and raw.get("stderr_isatty") is True,
            "nonce_present": bool(nonce),
            "proc_cmdline_matches_fixture": any(str(self.fixture_pi) == part for part in cmdline),
            "decoy_absent": not self.decoy_invoked.exists(),
            "sentinel_absent": not self.sentinel.exists(),
        }
        info = {
            "pid": pid,
            "start": start,
            "nonce": nonce,
            "record": raw,
            "proc_cmdline": cmdline,
            "proc_cwd": cwd,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("stage2-fixture-startup.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise SetupError("controlled fixture startup identity was not established: " + json.dumps(info))
        return info

    def validate_local_tree(self, state: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
        self.old_controller = state["controller"]
        tree = self.capture_old_process_tree()
        controller_pid = int(self.old_controller["process"]["pid"])
        controller_start = str(self.old_controller["process"]["start"])
        control_children = [
            item for item in tree
            if "terminal" in (item.get("cmdline") or [])
            and "session" in (item.get("cmdline") or [])
            and "control" in (item.get("cmdline") or [])
        ]
        checks = {
            "controller_in_tree": any(
                int(item["pid"]) == controller_pid and str(item["start"]) == controller_start
                for item in tree
            ),
            "control_child_present": bool(control_children),
            "tree_at_least_two_processes": len(tree) >= 2,
            "controller_record_at_origin": self.old_controller.get("pane_id") == self.origin.pane_id
            and self.old_controller.get("terminal_id") == self.origin.terminal_id,
        }
        info = {
            "controller": self.old_controller,
            "tree": tree,
            "control_children": control_children,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("stage2-local-client-tree.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise SetupError("established local hp/control process tree was not established: " + json.dumps(info))
        return info

    def capture_state(
        self,
        label: str,
        origin: Origin,
        state: dict[str, Any],
        raw: dict[str, Any],
        *,
        baseline_tty: str,
    ) -> dict[str, Any]:
        run = state["run"]
        P, B, W = run["pane_id"], run["tab_id"], origin.workspace_id
        snapshot = _snapshot_from(
            _json_envelope(
                self.session_command(f"{label}-snapshot", ["api", "snapshot"], allow_failure=False).stdout
            )
        )
        tabs = _result(
            _json_envelope(
                self.session_command(f"{label}-tabs", ["tab", "list", "--workspace", W], allow_failure=False).stdout
            )
        ).get("tabs", [])
        panes = _result(
            _json_envelope(
                self.session_command(f"{label}-panes", ["pane", "list", "--workspace", W], allow_failure=False).stdout
            )
        ).get("panes", [])
        agents = _result(
            _json_envelope(
                self.session_command(f"{label}-agents", ["agent", "list"], allow_failure=False).stdout
            )
        ).get("agents", [])
        layout_origin = _result(
            self.socket_call(f"{label}-origin-layout", "layout.export", {"pane_id": origin.pane_id})
        ).get("layout")
        layout_backing = _result(
            self.socket_call(f"{label}-backing-layout", "layout.export", {"pane_id": P})
        ).get("layout")
        origin_pane = self._pane_get(f"{label}-origin-pane", origin.pane_id)
        backing_pane = self._pane_get(f"{label}-backing-pane", P)
        backing_tab = self._tab_get(f"{label}-backing-tab", B)
        origin_process = self._process_info(f"{label}-origin-process", origin.pane_id)
        backing_process = self._process_info(f"{label}-backing-process", P)
        _, origin_text = self.pane_read(f"{label}-origin-text", origin.pane_id, fmt="text")
        _, origin_ansi = self.pane_read(f"{label}-origin-ansi", origin.pane_id, fmt="ansi")
        _, backing_text = self.pane_read(f"{label}-backing-text", P, fmt="text")
        outer_result = self.tmux_capture(f"{label}-outer-text", allow_failure=True)
        outer_text = strip_ansi(outer_result.stdout)
        outer_ansi_result = self.tmux_capture(f"{label}-outer-ansi", color=True, allow_failure=True)
        outer_ansi = outer_ansi_result.stdout.decode("utf-8", "replace")
        controller = self._read_json(state["path"] / "controller.json")
        counter = self._read_json(self.store_path / "counter.json") if self.store_path else None
        input_details = []
        for path in self._input_files():
            value = self._read_json(path)
            input_details.append({"name": path.name, "record": value})
        checkpoint = {
            "time": time.time(),
            "snapshot": snapshot,
            "tabs": tabs,
            "panes": panes,
            "agents": agents,
            "layout_origin": layout_origin,
            "layout_backing": layout_backing,
            "origin_pane": origin_pane,
            "backing_pane": backing_pane,
            "backing_tab": backing_tab,
            "origin_process": origin_process,
            "backing_process": backing_process,
            "origin_text": origin_text,
            "origin_ansi": origin_ansi,
            "backing_text": backing_text,
            "outer_text": outer_text,
            "outer_ansi": outer_ansi,
            "controller": controller,
            "counter": counter,
            "run": self._read_json(state["path"] / "run.json"),
            "config": self._read_json(state["path"] / "config.json"),
            "run_dirs": [path.name for path in self._run_dirs()],
            "startup_records": [path.name for path in self.startup_files()],
            "input_records": [path.name for path in self._input_files()],
            "input_details": input_details,
            "result_present": (state["path"] / "result.json").exists(),
            "failure_present": (state["path"] / "failure.json").exists(),
            "stop_present": (state["path"] / "stop.json").exists(),
            "withdrawn_present": (state["path"] / "withdrawn.json").exists(),
            "server": self.server_identity(f"{label}-server"),
            "outer": self.record_outer_identity(f"{label}-outer"),
            "nvim": self.process_identity(int((self.callback or {})["nvim_pid"]), "nvim"),
            "embedded_shell": self.process_identity(int((self.callback or {})["job_pid"]), "embedded-shell"),
            "supervisor": {
                **state["ready"]["supervisor"],
                "live": _live_process(
                    state["ready"]["supervisor"]["pid"], str(state["ready"]["supervisor"]["start"])
                ),
            },
            "child": {
                **state["ready"]["child"],
                "live": _live_process(
                    state["ready"]["child"]["pid"], str(state["ready"]["child"]["start"])
                ),
            },
            "fixture": {
                "pid": int(raw["pid"]),
                "start": str(raw["start"]),
                "nonce": str(raw["nonce"]),
                "live": _live_process(int(raw["pid"]), str(raw["start"])),
            },
            "baseline_tty_mode": baseline_tty,
            "unexpected_hp_processes": self.unexpected_hp_processes(state, raw),
        }
        self.save(f"{label}-public-capture.json", json.dumps(checkpoint, indent=2, default=str) + "\n")
        return checkpoint

    def _uses_owned_socket(self, pid: int) -> bool:
        if not self.socket_path:
            return False
        try:
            entries = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            return False
        return f"HERDR_SOCKET_PATH={self.socket_path}".encode() in entries

    def unexpected_hp_processes(self, state: dict[str, Any], raw: dict[str, Any]) -> list[dict[str, Any]]:
        allowed: list[tuple[int, str, str]] = []
        ready = state.get("ready") or {}
        supervisor = ready.get("supervisor") or {}
        if supervisor.get("pid") and supervisor.get("start"):
            allowed.append((int(supervisor["pid"]), str(supervisor["start"]), "original run supervisor"))
        helper = self._read_json(self.store_path / "helper.json") if self.store_path else None
        helper_proc = helper.get("process") if isinstance(helper, dict) else None
        if isinstance(helper_proc, dict) and helper_proc.get("pid") and helper_proc.get("start"):
            allowed.append((int(helper_proc["pid"]), str(helper_proc["start"]), "optional shared helper"))
        run_terminal = str(state.get("config", {}).get("terminal_id") or "")
        rows = _all_stat_rows()
        unexpected: list[dict[str, Any]] = []
        for pid in sorted(rows):
            row = rows[pid]
            if row.get("state") == "Z":
                continue
            record = _process_record(rows, pid)
            if not record:
                continue
            cmdline = record.get("cmdline") or []
            cmdtext = " ".join(cmdline)
            control_candidate = (
                "terminal" in cmdline and "session" in cmdline and "control" in cmdline
                and (not run_terminal or run_terminal in cmdline or run_terminal in cmdtext)
            )
            helper_candidate = (
                ("_helper" in cmdline or "_supervise" in cmdline)
                and (
                    (self.socket_path and self.socket_path in cmdtext)
                    or (self.store_path and str(self.store_path) in cmdtext)
                )
            )
            client_candidate = str(self.hp_bin) in cmdtext and self._uses_owned_socket(pid)
            candidate = client_candidate or helper_candidate or control_candidate
            if not candidate:
                continue
            if any(
                pid == allowed_pid and str(record.get("start")) == allowed_start
                for allowed_pid, allowed_start, _reason in allowed
            ):
                continue
            unexpected.append(
                {
                    "pid": pid,
                    "start": str(record.get("start")),
                    "cmdline": cmdline,
                    "reason": "unexpected hp/control process after local detach",
                }
            )
        return unexpected

    def submit_local_detach(self, origin: Origin) -> dict[str, Any]:
        self.log("local-detach send ctrl+b then q through input-active origin terminal")
        ctrl = self.session_command(
            "stage3-detach-ctrl-b", ["pane", "send-keys", origin.pane_id, "ctrl+b"], allow_failure=False
        )
        key = self.session_command(
            "stage3-detach-q", ["pane", "send-text", origin.pane_id, "q"], allow_failure=False
        )
        info = {
            "time": time.time(),
            "origin_pane_id": origin.pane_id,
            "sequence": ["ctrl+b", "q"],
            "delivery": ["pane send-keys ctrl+b", "pane send-text q"],
            "ctrl_status": ctrl.returncode,
            "q_status": key.returncode,
        }
        self.save("stage3-local-detach-input.json", json.dumps(info, indent=2) + "\n")
        return info

    def wait_local_release(self, state: dict[str, Any]) -> dict[str, Any]:
        controller_path = state["path"] / "controller.json"
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_still: list[dict[str, Any]] = []
        while deadline.remaining() > 0:
            index += 1
            still = [
                item for item in self.old_tree
                if _live_process(int(item["pid"]), str(item["start"]))
            ]
            controller = self._read_json(controller_path)
            last_still = still
            self.log(
                f"local-release wait index={index} tree_still={len(still)} "
                f"controller_present={bool(controller)}"
            )
            if not still and controller is None:
                info = {
                    "time": time.time(),
                    "index": index,
                    "old_tree_absent": True,
                    "old_tree_size": len(self.old_tree),
                    "still_live": [],
                    "controller_record_absent": True,
                    "controller_last_value": controller,
                }
                self.save("stage4-local-release.json", json.dumps(info, indent=2, default=str) + "\n")
                return info
            deadline.sleep(0.25)
        self.archive_hp_state("local-release-timeout")
        info = {
            "old_tree_absent": False,
            "still_live": last_still,
            "controller_record": self._read_json(controller_path),
        }
        self.save("stage4-local-release-timeout.json", json.dumps(info, indent=2, default=str) + "\n")
        raise SetupError("local detach did not release the exact hp/control tree and controller: " + json.dumps(info))

    def submit_shell_restoration_command(self, origin: Origin, marker: str) -> dict[str, Any]:
        prefix = marker.rsplit("OK_", 1)[0]
        suffix = "OK_" + marker.rsplit("OK_", 1)[1]
        command = (
            f"printf '%s\\n' \"$(stty -g)\" > {shlex.quote(str(self.post_tty_file))}; "
            f"printf '%s%s\\n' {shlex.quote(prefix)} {shlex.quote(suffix)}"
        )
        checks = {
            "contiguous_marker_absent_from_command": marker not in command,
            "command_has_split_output_parts": prefix != marker and suffix != marker,
        }
        info = {
            "marker": marker,
            "prefix": prefix,
            "suffix": suffix,
            "command": command,
            "post_tty_file": str(self.post_tty_file),
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("stage5-shell-restoration-command.json", json.dumps(info, indent=2) + "\n")
        if not info["matched"]:
            raise SetupError("shell restoration command does not separate output from echoed text")
        self.submit_line(origin, command, "stage5-shell-restoration")
        return info

    def wait_shell_restored(
        self,
        origin: Origin,
        marker: str,
        state: dict[str, Any],
        raw: dict[str, Any],
    ) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_pane = ""
        last_outer = ""
        last_post_mode = None
        while deadline.remaining() > 0:
            index += 1
            _, pane_text = self.pane_read(f"stage5-shell-restored-{index:02}", origin.pane_id)
            outer_result = self.tmux_capture(
                f"stage5-shell-restored-{index:02}-outer", allow_failure=True
            )
            outer_text = strip_ansi(outer_result.stdout)
            last_pane, last_outer = pane_text, outer_text
            post_mode = None
            if self.post_tty_file.is_file():
                lines = self.post_tty_file.read_text(encoding="utf-8", errors="replace").splitlines()
                if lines and lines[0].strip():
                    post_mode = lines[0].strip()
            last_post_mode = post_mode
            marker_origin = marker in pane_text
            marker_outer = marker in outer_text
            inputs = [self._read_json(path) for path in self._input_files()]
            unexpected = self.unexpected_hp_processes(state, raw)
            controller = self._read_json(state["path"] / "controller.json")
            self.log(
                f"shell-restored wait index={index} origin={marker_origin} outer={marker_outer} "
                f"post_mode={bool(post_mode)} inputs={len(inputs)} unexpected={len(unexpected)} "
                f"controller_present={bool(controller)}"
            )
            if marker_origin and marker_outer and post_mode:
                info = {
                    "time": time.time(),
                    "index": index,
                    "marker": marker,
                    "marker_in_origin": marker_origin,
                    "marker_in_outer": marker_outer,
                    "post_tty_mode": post_mode,
                    "inputs_at_marker": inputs,
                    "controller_record_absent": controller is None,
                    "unexpected_hp_processes": unexpected,
                }
                self.save("stage5-shell-restored.json", json.dumps(info, indent=2, default=str) + "\n")
                return info
            if controller is not None or unexpected:
                # Preserve the contrary observation but do not retry input.
                self.log("forbidden client/controller process observed during shell restoration window")
            deadline.sleep(0.5)
        self.save("stage5-shell-restoration-timeout-origin.txt", last_pane)
        self.save("stage5-shell-restoration-timeout-outer.txt", last_outer)
        self.save(
            "stage5-shell-restoration-timeout.json",
            json.dumps({"post_tty_mode": last_post_mode}, indent=2) + "\n",
        )
        raise SetupError("original embedded shell did not produce the executed split-output marker and post TTY mode")

    def focus_style(self, capture: dict[str, Any], label: str) -> dict[str, Any]:
        matches = []
        for line in capture["outer_ansi"].splitlines():
            matches.extend(self._style_matches(line, self.origin.label))
        style = matches[0]["style"] if matches else None
        snap = capture["snapshot"]
        info = {
            "label": label,
            "focused_workspace_id": snap.get("focused_workspace_id"),
            "focused_tab_id": snap.get("focused_tab_id"),
            "focused_pane_id": snap.get("focused_pane_id"),
            "origin_style_matches": matches,
            "origin_style": style,
        }
        self.save(f"{label}-focus-style.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    @staticmethod
    def _style_matches(line: str, label: str) -> list[dict[str, Any]]:
        from tests.hp.place_a_support import _sgr_style
        return _sgr_style(line, label)

    @staticmethod
    def _topology(capture: dict[str, Any]) -> dict[str, Any]:
        tabs = sorted(
            (str(tab.get("tab_id")), str(tab.get("workspace_id")), str(tab.get("label")))
            for tab in capture.get("tabs", [])
        )
        panes = sorted(
            (
                str(pane.get("pane_id")),
                str(pane.get("tab_id")),
                str(pane.get("workspace_id")),
                str(pane.get("terminal_id")),
            )
            for pane in capture.get("panes", [])
        )
        def pane_identity(pane):
            pane = pane or {}
            return {
                "pane_id": pane.get("pane_id"),
                "terminal_id": pane.get("terminal_id"),
                "tab_id": pane.get("tab_id"),
                "workspace_id": pane.get("workspace_id"),
            }

        def tab_identity(tab):
            tab = tab or {}
            return {
                "tab_id": tab.get("tab_id"),
                "workspace_id": tab.get("workspace_id"),
                "label": tab.get("label"),
            }

        return {
            "tabs": tabs,
            "panes": panes,
            "origin_pane": pane_identity(capture.get("origin_pane")),
            "backing_pane": pane_identity(capture.get("backing_pane")),
            "backing_tab": tab_identity(capture.get("backing_tab")),
            "layout_origin": capture.get("layout_origin"),
            "layout_backing": capture.get("layout_backing"),
        }

    def evaluate_preconditions(
        self,
        origin: Origin,
        callback: dict[str, Any],
        state: dict[str, Any],
        raw: dict[str, Any],
        startup: dict[str, Any],
        local_tree: dict[str, Any],
        baseline_tty: str,
        context: dict[str, Any],
        prelaunch: dict[str, Any],
        baseline: dict[str, Any],
        baseline_focus: dict[str, Any],
        ready: dict[str, Any],
        echo: dict[str, Any],
        old_input: dict[str, Any],
        old_line: str,
    ) -> dict[str, Any]:
        run, ready_state, controller = state["run"], state["ready"], state["controller"]
        checks = {
            "real_clean_nvim_terminal_mode": "t" in str(callback.get("mode", "")),
            "origin_tab_matches": run.get("origin_tab_id") == origin.tab_id,
            "prelaunch_public_focus": prelaunch["snapshot"].get("focused_workspace_id") == origin.workspace_id
            and prelaunch["snapshot"].get("focused_tab_id") == origin.tab_id
            and prelaunch["snapshot"].get("focused_pane_id") == origin.pane_id,
            "prelaunch_origin_style_present": prelaunch.get("origin_style") is not None,
            "origin_public_focus": baseline_focus.get("focused_workspace_id") == origin.workspace_id
            and baseline_focus.get("focused_tab_id") == origin.tab_id
            and baseline_focus.get("focused_pane_id") == origin.pane_id,
            "origin_style_present": baseline_focus.get("origin_style") is not None,
            "baseline_tty_mode_present": bool(baseline_tty),
            "fixture_startup_matched": bool(startup.get("matched")),
            "ready_displayed": bool(ready.get("settled")),
            "old_echo_displayed": bool(echo.get("settled")),
            "old_input_exact_line": old_input.get("line") == old_line,
            "one_run_dir": len(self._run_dirs()) == 1,
            "one_startup_record": len(self.startup_files()) == 1,
            "one_input_record": len(self._input_files()) == 1,
            "controller_live": _live_process(
                controller["process"]["pid"], controller["process"]["start"]
            ),
            "controller_at_origin": controller.get("pane_id") == origin.pane_id
            and controller.get("terminal_id") == origin.terminal_id,
            "local_client_control_tree_matched": bool(local_tree.get("matched")),
            "no_result_before": not (state["path"] / "result.json").exists(),
            "no_failure_before": not (state["path"] / "failure.json").exists(),
            "no_stop_before": not (state["path"] / "stop.json").exists(),
            "no_withdrawn_before": not (state["path"] / "withdrawn.json").exists(),
            "server_running_baseline": context["server"].get("running") is True,
            "outer_live_baseline": bool(context["outer"].get("live")),
            "nvim_live_baseline": bool(context["nvim"].get("live")),
            "embedded_shell_live_baseline": bool(context["embedded_shell"].get("live")),
            "origin_process_foreground_nvim": any(
                process.get("pid") == callback.get("nvim_pid")
                or "nvim" in str(process.get("name", "")).lower()
                or any("nvim" in part for part in (process.get("argv") or []))
                for process in (baseline.get("origin_process", {}).get("foreground_processes") or [])
            ),
            "baseline_controller_present": isinstance(baseline.get("controller"), dict),
        }
        info = {
            "checks": checks,
            "matched": all(checks.values()),
            "origin": origin.__dict__,
            "baseline_tty_mode": baseline_tty,
            "old_line": old_line,
        }
        self.save("stage1-stage3-preconditions.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise SetupError("CLIENT-DETACH preconditions not established: " + json.dumps(info))
        return info

    def evaluate_outcomes(
        self,
        origin: Origin,
        state: dict[str, Any],
        raw: dict[str, Any],
        context: dict[str, Any],
        baseline_tty: str,
        baseline: dict[str, Any],
        baseline_focus: dict[str, Any],
        release: dict[str, Any],
        shell_command: dict[str, Any],
        shell_restored: dict[str, Any],
        post1: dict[str, Any],
        post2: dict[str, Any],
        post1_focus: dict[str, Any],
        post2_focus: dict[str, Any],
        old_input: dict[str, Any],
        old_line: str,
    ) -> dict[str, Any]:
        run, ready = state["run"], state["ready"]
        P, B, W, O, C = run["pane_id"], run["tab_id"], origin.workspace_id, origin.tab_id, origin.pane_id
        Hs, child = ready["supervisor"], ready["child"]
        marker = shell_command["marker"]
        forbidden = [
            "To resume this session:",
            "hp: cleanup warning",
            "original agent exited",
            "original agent terminated",
            "hp: attachment stream ended",
            "displaced by a new attachment",
        ]
        base_topology = self._topology(baseline)
        post1_topology = self._topology(post1)
        post2_topology = self._topology(post2)
        base_style = baseline_focus.get("origin_style")
        release_controller_absent = release.get("controller_record_absent") is True
        shell_inputs = [self._read_json(path) for path in self._input_files()]
        shell_inputs_exact = (
            len(shell_inputs) == 1
            and isinstance(shell_inputs[0], dict)
            and shell_inputs[0].get("line") == old_line
            and shell_inputs[0].get("pid") == raw.get("pid")
            and str(shell_inputs[0].get("start")) == str(raw.get("start"))
            and shell_inputs[0].get("nonce") == raw.get("nonce")
        )
        def same_original_server(cap):
            return {
                "dev": cap["server"].get("socket_dev") == context["server"].get("socket_dev"),
                "ino": cap["server"].get("socket_ino") == context["server"].get("socket_ino"),
                "path": cap["server"].get("socket_path") == context["server"].get("socket_path"),
                "session_dir": cap["server"].get("session_dir") == context["server"].get("session_dir"),
                "version": cap["server"].get("version") == context["server"].get("version"),
                "protocol": cap["server"].get("protocol") == context["server"].get("protocol"),
                "running": cap["server"].get("running") is True,
            }
        def same_original_processes(cap):
            return {
                "outer_same_live": bool(cap["outer"].get("live"))
                and cap["outer"].get("pid") == context["outer"].get("pid")
                and cap["outer"].get("start") == context["outer"].get("start"),
                "nvim_same_live": bool(cap["nvim"].get("live"))
                and cap["nvim"].get("pid") == context["nvim"].get("pid")
                and cap["nvim"].get("start") == context["nvim"].get("start"),
                "shell_same_live": bool(cap["embedded_shell"].get("live"))
                and cap["embedded_shell"].get("pid") == context["embedded_shell"].get("pid")
                and cap["embedded_shell"].get("start") == context["embedded_shell"].get("start"),
            }
        def post_checks(cap, focus):
            server = same_original_server(cap)
            procs = same_original_processes(cap)
            pub_focus = (
                cap["snapshot"].get("focused_workspace_id") == W
                and cap["snapshot"].get("focused_tab_id") == O
                and cap["snapshot"].get("focused_pane_id") == C
            )
            style = base_style is not None and focus.get("origin_style") == base_style
            forbidden_seen = [
                token for token in forbidden
                if token in (cap.get("origin_text") or "") or token in (cap.get("outer_text") or "")
            ]
            return {
                **server,
                **procs,
                "public_focus_origin": pub_focus,
                "outer_style_retained": style,
                "same_topology": self._topology(cap) == base_topology,
                "same_public_agents": cap.get("agents") == baseline.get("agents"),
                "same_counter": cap.get("counter") == baseline.get("counter"),
                "origin_backing_same_ids": cap["origin_pane"].get("pane_id") == C
                and cap["origin_pane"].get("terminal_id") == origin.terminal_id
                and cap["backing_pane"].get("pane_id") == P
                and cap["backing_pane"].get("terminal_id") == state["config"].get("terminal_id")
                and cap["backing_pane"].get("tab_id") == B,
                "same_run_id": (cap.get("run") or {}).get("id") == run["id"],
                "same_run_name": (cap.get("run") or {}).get("name") == run["name"],
                "same_config_terminal": (cap.get("config") or {}).get("terminal_id") == state["config"].get("terminal_id"),
                "supervisor_live": bool(cap["supervisor"].get("live"))
                and cap["supervisor"].get("pid") == Hs["pid"]
                and str(cap["supervisor"].get("start")) == str(Hs["start"]),
                "child_live": bool(cap["child"].get("live"))
                and cap["child"].get("pid") == child["pid"]
                and str(cap["child"].get("start")) == str(child["start"]),
                "fixture_live": bool(cap["fixture"].get("live"))
                and cap["fixture"].get("pid") == raw["pid"]
                and str(cap["fixture"].get("start")) == str(raw["start"]),
                "controller_absent": cap.get("controller") is None,
                "one_run_dir": len(cap.get("run_dirs") or []) == 1,
                "one_startup_record": len(cap.get("startup_records") or []) == 1,
                "one_input_record": len(cap.get("input_records") or []) == 1
                and shell_inputs_exact,
                "no_result": cap.get("result_present") is False,
                "no_failure": cap.get("failure_present") is False,
                "no_stop": cap.get("stop_present") is False,
                "no_withdrawn": cap.get("withdrawn_present") is False,
                "no_unexpected_hp_processes": not cap.get("unexpected_hp_processes"),
                "no_forbidden_diagnostic": not forbidden_seen,
            }
        p1 = post_checks(post1, post1_focus)
        p2 = post_checks(post2, post2_focus)
        shell_visible = (
            shell_restored.get("marker_in_origin") is True
            and shell_restored.get("marker_in_outer") is True
        )
        checks = {
            "release_tree_and_controller": bool(release.get("old_tree_absent"))
            and release_controller_absent,
            "post1_all": all(p1.values()),
            "post2_all": all(p2.values()),
            "post1_focus_style": p1.get("public_focus_origin") is True and p1.get("outer_style_retained") is True,
            "post2_focus_style": p2.get("public_focus_origin") is True and p2.get("outer_style_retained") is True,
            "outer_ui_alive": p1.get("outer_same_live") is True and p2.get("outer_same_live") is True,
            "shell_marker_visible": shell_visible,
            "shell_command_output_only": marker not in shell_command["command"]
            and bool(shell_command.get("matched")),
            "post_tty_equal_baseline": shell_restored.get("post_tty_mode") == baseline_tty,
            "no_shell_input_forwarded": shell_inputs_exact,
            "controller_absent_at_marker": shell_restored.get("controller_record_absent") is True,
            "no_new_hp_process_at_marker": not shell_restored.get("unexpected_hp_processes"),
            "post_observations_separated": float(post2.get("time", 0)) - float(post1.get("time", 0)) >= 0.8,
        }
        stages = {
            "Stage 4": {
                "local_release": checks["release_tree_and_controller"],
                "same_agent_live": p1.get("supervisor_live") is True
                and p1.get("child_live") is True
                and p1.get("fixture_live") is True,
                "original_server_retained": p1.get("dev") is True
                and p1.get("ino") is True
                and p1.get("path") is True
                and p1.get("session_dir") is True
                and p1.get("version") is True
                and p1.get("protocol") is True
                and p1.get("running") is True,
                "original_nvim_shell_outer_live": p1.get("outer_same_live") is True
                and p1.get("nvim_same_live") is True
                and p1.get("shell_same_live") is True,
                "no_cleanup_or_replace_post1": p1.get("one_run_dir") is True
                and p1.get("one_startup_record") is True
                and p1.get("one_input_record") is True
                and p1.get("no_result") is True
                and p1.get("no_failure") is True
                and p1.get("no_stop") is True
                and p1.get("no_withdrawn") is True
                and p1.get("no_unexpected_hp_processes") is True,
                "no_cleanup_or_replace_post2": p2.get("one_run_dir") is True
                and p2.get("one_startup_record") is True
                and p2.get("one_input_record") is True
                and p2.get("no_result") is True
                and p2.get("no_failure") is True
                and p2.get("no_stop") is True
                and p2.get("no_withdrawn") is True
                and p2.get("no_unexpected_hp_processes") is True,
                "contrary_all_post1": p1,
                "contrary_all_post2": p2,
            },
            "Stage 5": {
                "post_tty_equal_baseline": checks["post_tty_equal_baseline"],
                "shell_marker_visible_in_origin_outer": shell_visible,
                "shell_command_output_only": checks["shell_command_output_only"],
                "no_shell_input_forwarded": checks["no_shell_input_forwarded"],
                "same_original_nvim_shell_outer": p1.get("outer_same_live") is True
                and p1.get("nvim_same_live") is True
                and p1.get("shell_same_live") is True
                and p2.get("outer_same_live") is True
                and p2.get("nvim_same_live") is True
                and p2.get("shell_same_live") is True,
                "post1_focus_style_retained": checks["post1_focus_style"],
                "post2_focus_style_retained": checks["post2_focus_style"],
                "post1_no_forbidden_diagnostic": p1.get("no_forbidden_diagnostic") is True,
                "post2_no_forbidden_diagnostic": p2.get("no_forbidden_diagnostic") is True,
                "post1_topology_agents_counter": p1.get("same_topology") is True
                and p1.get("same_public_agents") is True
                and p1.get("same_counter") is True
                and p1.get("origin_backing_same_ids") is True,
                "post2_topology_agents_counter": p2.get("same_topology") is True
                and p2.get("same_public_agents") is True
                and p2.get("same_counter") is True
                and p2.get("origin_backing_same_ids") is True,
                "post_observations_separated": checks["post_observations_separated"],
            },
        }
        info = {
            "checks": checks,
            "stages": stages,
            "stage_matched": {name: all(values.values()) for name, values in stages.items()},
            "matched": all(checks.values()),
            "all_stages_matched": all(all(values.values()) for values in stages.values()),
            "shell_marker": marker,
            "baseline_tty_mode": baseline_tty,
            "post_tty_mode": shell_restored.get("post_tty_mode"),
            "old_line": old_line,
        }
        self.save("client-detach-outcome-observations.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["all_stages_matched"]:
            raise AssertionError("CLIENT-DETACH outcome contradicted: " + json.dumps(info, default=str))
        return info
