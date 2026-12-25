"""CLI-HELP: real hp help output and non-effects through a clean Neovim origin."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from tests.hp.place_a_support import (
    Deadline,
    Origin,
    PlaceARuntime,
    SetupError,
    _all_stat_rows,
    _json_envelope,
    _live_process,
    _pane_from,
    _process_record,
    _process_stat,
    _process_subtree,
    _proc_cmdline,
    _result,
    _sgr_style,
    _snapshot_from,
    _tab_from,
    strip_ansi,
)

HELP_USAGE_TOKENS = {
    "default_launch": ("hp [pi arguments...]", "launch pi"),
    "explicit_run": ("hp run <agent-executable> [args...]", "launch an explicitly selected coding agent"),
    "attach": ("hp attach", "reattach a live run from this origin tab"),
    "escape": ("hp -- [literal pi arguments...]", "escape a leading wrapper word"),
    "help": ("hp help", "show this wrapper help"),
}


class HelpRuntime(PlaceARuntime):
    """Real owned session + clean Neovim + controlled PATH sentinels for CLI-HELP."""

    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.cwd = self.private / "caller-cwd"
        self.cwd.mkdir(mode=0o700)
        self.sentinel_bin = self.private / "sentinel-bin"
        self.sentinel_bin.mkdir(mode=0o700)
        self.sentinel_dir = self.private / "sentinel-markers"
        self.sentinel_dir.mkdir(mode=0o700)
        self.help_state_root = self.private / "runtime" / "hp"
        self.sentinel_paths: dict[str, Path] = {}
        for name in ("pi", "herdr", "fzf"):
            script = self.sentinel_bin / name
            marker = self.sentinel_dir / f"{name}-invoked"
            script.write_text(
                "#!/bin/sh\n"
                f"printf '%s %s\\n' \"$0\" \"$*\" >> {shlex.quote(str(marker))}\n"
                "exit 97\n",
                encoding="utf-8",
            )
            script.chmod(0o755)
            self.sentinel_paths[name] = marker
        self.help_path = f"{self.sentinel_bin}:{self.minimal_path}"
        self._write_help_identity()

    def _write_help_identity(self) -> None:
        paths = [
            self.repo / ".local" / "bin" / "hp",
            *sorted((self.repo / ".local" / "share" / "hp" / "hp_lib").glob("*.py")),
            self.repo / "tests" / "hp" / "cli_help_support.py",
            self.repo / "tests" / "hp" / "test_cli_help.py",
        ]
        files: dict[str, dict[str, Any]] = {}
        for path in paths:
            if path.is_file():
                st = path.stat()
                files[str(path)] = {
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "mode": oct(st.st_mode & 0o7777),
                }
        try:
            head = subprocess.check_output(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True
            ).strip()
        except Exception:
            head = None
        self.save(
            "cli-help-source-identity.json",
            json.dumps(
                {
                    "checkout": str(self.repo),
                    "git_head": head,
                    "files": files,
                    "scenario": "CLI-HELP",
                    "capture_dir": str(self.out),
                    "private_runtime": str(self.private),
                },
                indent=2,
            )
            + "\n",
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
        tab_info = _tab_from(
            _json_envelope(self.session_command("origin-tab-get", ["tab", "get", tab_id], allow_failure=False).stdout)
        )
        pane_info = _pane_from(
            _json_envelope(self.session_command("origin-pane-get", ["pane", "get", pane_id], allow_failure=False).stdout)
        )
        snap = _snapshot_from(
            _json_envelope(self.session_command("origin-baseline-snapshot", ["api", "snapshot"], allow_failure=False).stdout)
        )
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
        self.log(
            f"origin workspace={workspace_id} tab={tab_id} pane={pane_id} "
            f"terminal={origin.terminal_id} cwd={self.cwd} label={origin_label}"
        )
        return origin

    def _private_tree(self, root: Path) -> dict[str, Any]:
        if not root.exists():
            return {"exists": False, "entries": []}
        entries = []
        for path in sorted(root.rglob("*")):
            stat = path.lstat()
            entries.append(
                {
                    "path": str(path.relative_to(root)),
                    "kind": "dir" if path.is_dir() else "file",
                    "mode": oct(stat.st_mode & 0o7777),
                    "size": stat.st_size,
                }
            )
        return {"exists": True, "entries": entries}

    def _sentinel_state(self) -> dict[str, Any]:
        state: dict[str, Any] = {}
        for name, marker in self.sentinel_paths.items():
            state[name] = {
                "path": str(marker),
                "exists": marker.exists(),
                "content": marker.read_text(encoding="utf-8", errors="replace") if marker.exists() else None,
            }
        return state

    def _hp_processes(self) -> list[dict[str, Any]]:
        matches = []
        for pid, row in _all_stat_rows().items():
            cmd = _proc_cmdline(pid)
            joined = " ".join(cmd)
            # Attribute only processes carrying this fixture's exact session
            # socket or private state root. The shared hp launcher path alone
            # is not ownership: unrelated sessions and old fixtures use it too.
            attributable = (
                (self.socket_path and self.socket_path in joined)
                or str(self.help_state_root) in joined
            )
            if attributable and ("_helper" in joined or "_supervise" in joined or self.hp_bin in joined):
                matches.append({"pid": pid, "start": row["start"], "ppid": row["ppid"], "cmdline": cmd})
        return matches

    def _process_snapshot(self, callback: dict[str, Any]) -> dict[str, Any]:
        rows = _all_stat_rows()
        job_pid = int(callback["job_pid"])
        nvim_pid = int(callback["nvim_pid"])
        subtree = _process_subtree(rows, job_pid)
        job_cwd = None
        try:
            job_cwd = os.readlink(f"/proc/{job_pid}/cwd")
        except OSError:
            pass
        return {
            "job_pid": job_pid,
            "nvim_pid": nvim_pid,
            "job": _process_record(rows, job_pid),
            "nvim": _process_record(rows, nvim_pid),
            "job_cwd": job_cwd,
            "job_subtree": [_process_record(rows, pid) for pid in subtree],
            "hp_processes": self._hp_processes(),
        }

    def _public_state(self, label: str, origin: Origin) -> dict[str, Any]:
        snapshot = _snapshot_from(
            _json_envelope(self.session_command(f"{label}-snapshot", ["api", "snapshot"], allow_failure=False).stdout)
        )
        agents_payload = self.socket_call(f"{label}-agent-list", "agent.list", {})
        tabs_payload = self.socket_call(f"{label}-tab-list", "tab.list", {"workspace_id": origin.workspace_id})
        panes_payload = self.socket_call(f"{label}-pane-list", "pane.list", {"workspace_id": origin.workspace_id})
        workspaces_payload = self.socket_call(f"{label}-workspace-list", "workspace.list", {})
        tab = _tab_from(
            _json_envelope(self.session_command(f"{label}-origin-tab", ["tab", "get", origin.tab_id], allow_failure=False).stdout)
        )
        pane = _pane_from(
            _json_envelope(self.session_command(f"{label}-origin-pane", ["pane", "get", origin.pane_id], allow_failure=False).stdout)
        )
        process = self._process_info(f"{label}-origin-process", origin.pane_id)
        read_text, text = self.pane_read(f"{label}-pane-text", origin.pane_id, fmt="text")
        read_ansi, _ = self.pane_read(f"{label}-pane-ansi", origin.pane_id, fmt="ansi")
        outer = self.tmux_capture(f"{label}-outer", allow_failure=False).stdout.decode("utf-8", "replace")
        outer_ansi = self.tmux_capture(f"{label}-outer-ansi", color=True, allow_failure=False).stdout.decode("utf-8", "replace")
        styles = [match["style"] for match in _sgr_style(outer_ansi, origin.label)]
        return {
            "snapshot": snapshot,
            "agents": _result(agents_payload).get("agents", []),
            "tabs": _result(tabs_payload).get("tabs", []),
            "panes": _result(panes_payload).get("panes", []),
            "workspaces": _result(workspaces_payload).get("workspaces", []),
            "origin_tab": tab,
            "origin_pane": pane,
            "origin_process": process,
            "pane_text": text,
            "pane_ansi": read_ansi.get("text"),
            "outer": outer,
            "outer_ansi": outer_ansi,
            "origin_label_styles": styles,
        }

    def public_projection(self, state: dict[str, Any]) -> dict[str, Any]:
        snap = state["snapshot"]
        def pick(item: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
            return {key: item.get(key) for key in keys}
        return {
            "focused_workspace_id": snap.get("focused_workspace_id"),
            "focused_tab_id": snap.get("focused_tab_id"),
            "focused_pane_id": snap.get("focused_pane_id"),
            "workspaces": [
                pick(item, ("workspace_id", "label", "number", "active_tab_id", "tab_count", "pane_count"))
                for item in sorted(state["workspaces"], key=lambda item: str(item.get("workspace_id")))
            ],
            "tabs": [
                pick(item, ("tab_id", "workspace_id", "label", "number", "pane_count", "focused", "agent_status"))
                for item in sorted(state["tabs"], key=lambda item: str(item.get("tab_id")))
            ],
            "panes": [
                pick(item, ("pane_id", "workspace_id", "tab_id", "terminal_id", "cwd", "foreground_cwd", "focused", "agent_status"))
                for item in sorted(state["panes"], key=lambda item: str(item.get("pane_id")))
            ],
            "agents": state["agents"],
            "workspace_layouts": snap.get("layouts", []),
            "origin_labelled_styles": state["origin_label_styles"],
        }

    def prepare_baseline(self, origin: Origin) -> dict[str, Any]:
        self.assert_no_hp_state()
        callback = self.callback
        public = self._public_state("baseline", origin)
        procs = self._process_snapshot(callback)
        private_tree = self._private_tree(self.help_state_root)
        sentinels = self._sentinel_state()
        baseline = {
            "origin": {
                "workspace_id": origin.workspace_id,
                "tab_id": origin.tab_id,
                "pane_id": origin.pane_id,
                "terminal_id": origin.terminal_id,
                "label": origin.label,
            },
            "callback": callback,
            "public": public,
            "processes": procs,
            "hp_state_root": str(self.help_state_root),
            "private_tree": private_tree,
            "sentinels": sentinels,
            "sentinels_absent": all(not value["exists"] for value in sentinels.values()),
            "expected_cwd": str(self.cwd),
        }
        self.save("baseline.json", json.dumps(baseline, indent=2, default=str) + "\n")
        return baseline

    def build_help_line(self) -> str:
        env_cmd = [
            "/usr/bin/env",
            f"HOME={self.private / 'home'}",
            f"XDG_RUNTIME_DIR={self.private / 'runtime'}",
            f"XDG_CONFIG_HOME={self.private / 'xdg_config'}",
            f"XDG_CACHE_HOME={self.private / 'xdg_cache'}",
            f"XDG_STATE_HOME={self.private / 'xdg_state'}",
            f"PI_CODING_AGENT_DIR={self.private / 'pi-agent'}",
            "PI_TELEMETRY=0",
            "PI_OFFLINE=1",
            f"PATH={self.help_path}",
            self.hp_bin,
            "help",
        ]
        return shlex.join(env_cmd) + "; printf '\\n__HP_HELP_STATUS__=%s\\n' \"$?\""

    def submit_line(self, origin: "Origin", line: str, label: str) -> None:
        self.save(f"{label}-line.txt", line + "\n")
        text = self.session_command(f"{label}-text", ["pane", "send-text", origin.pane_id, line], allow_failure=False)
        self.log(f"{label}-text disposition status={text.returncode}")
        enter = self.session_command(f"{label}-enter", ["pane", "send-keys", origin.pane_id, "enter"], allow_failure=False)
        self.log(f"{label}-enter disposition status={enter.returncode}")

    def submit_help(self, origin: Origin) -> dict[str, Any]:
        command = self.build_help_line()
        self.save("help-command.txt", command + "\n")
        self.log(f"help command={command}")
        text = self.session_command("help-text", ["pane", "send-text", origin.pane_id, command], allow_failure=False)
        self.log(f"help-text disposition status={text.returncode}")
        enter = self.session_command("help-enter", ["pane", "send-keys", origin.pane_id, "enter"], allow_failure=False)
        self.log(f"help-enter disposition status={enter.returncode}")
        return {"command": command, "text_status": text.returncode, "enter_status": enter.returncode}

    @staticmethod
    def _normalized(text: str) -> str:
        return re.sub(r"\s+", " ", strip_ansi(text)).strip().lower()

    def wait_help_result(self, origin: Origin) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        pane_text = ""
        outer_text = ""
        while deadline.remaining() > 0:
            index += 1
            _, pane_text = self.pane_read(f"help-wait-pane-{index:02}", origin.pane_id, fmt="text")
            outer = self.tmux_capture(f"help-wait-outer-{index:02}", allow_failure=True)
            outer_text = outer.stdout.decode("utf-8", "replace")
            stripped = strip_ansi(pane_text)
            if re.search(r"(?m)^__HP_HELP_STATUS__=\d+\r?$", stripped):
                break
            deadline.sleep(0.25)
        else:
            self.save("help-wait-timeout-pane.txt", pane_text)
            self.save("help-wait-timeout-outer.txt", outer_text)
            raise SetupError("hp help completion/status witness did not appear within 30s")
        # Consume fresh full renders after the status marker boundary.
        _, pane_text = self.pane_read("help-result-pane-text", origin.pane_id, fmt="text")
        read_ansi, _ = self.pane_read("help-result-pane-ansi", origin.pane_id, fmt="ansi")
        outer = self.tmux_capture("help-result-outer", allow_failure=False)
        outer_ansi = self.tmux_capture("help-result-outer-ansi", color=True, allow_failure=False)
        outer_text = outer.stdout.decode("utf-8", "replace")
        stripped_pane = strip_ansi(pane_text)
        stripped_outer = strip_ansi(outer_text)
        pane_norm = self._normalized(pane_text)
        outer_norm = self._normalized(outer_text)
        status_match = re.search(r"(?m)^__HP_HELP_STATUS__=(\d+)\r?$", stripped_pane)
        usage = {}
        for role, tokens in HELP_USAGE_TOKENS.items():
            usage[role] = {
                "tokens": list(tokens),
                "pane": all(token in pane_norm for token in tokens),
                "outer": all(token in outer_norm for token in tokens),
            }
        # Confirm the invoking terminal still accepts ordinary shell input.
        self.submit_line(origin, "echo __HP_HELP_SHELL_OK__=accepted", "help-shell-check")
        shell_deadline = Deadline(self.MAX_WAIT)
        check_index = 0
        shell_text = ""
        shell_outer = ""
        while shell_deadline.remaining() > 0:
            check_index += 1
            _, shell_text = self.pane_read(f"help-shell-pane-{check_index:02}", origin.pane_id, fmt="text")
            shell_outer = self.tmux_capture(f"help-shell-outer-{check_index:02}", allow_failure=True).stdout.decode("utf-8", "replace")
            shell_pane_echo = re.search(r"(?m)^__HP_HELP_SHELL_OK__=accepted\r?$", strip_ansi(shell_text))
            shell_outer_echo = re.search(r"__HP_HELP_SHELL_OK__=accepted", strip_ansi(shell_outer))
            if shell_pane_echo and shell_outer_echo:
                break
            shell_deadline.sleep(0.25)
        else:
            self.save("help-shell-timeout-pane.txt", shell_text)
            self.save("help-shell-timeout-outer.txt", shell_outer)
        shell_ok = bool(
            re.search(r"(?m)^__HP_HELP_SHELL_OK__=accepted\r?$", strip_ansi(shell_text))
            and re.search(r"__HP_HELP_SHELL_OK__=accepted", strip_ansi(shell_outer))
        )
        result = {
            "pane_text": pane_text,
            "pane_ansi": read_ansi.get("text"),
            "outer": outer_text,
            "outer_ansi": outer_ansi.stdout.decode("utf-8", "replace"),
            "status": int(status_match.group(1)) if status_match else None,
            "usage": usage,
            "shell_check_text": shell_text,
            "shell_check_outer": shell_outer,
            "shell_usable": shell_ok,
        }
        self.save("help-result.json", json.dumps(result, indent=2, default=str) + "\n")
        return result

    def observe_post(self, label: str, origin: Origin, baseline: dict[str, Any]) -> dict[str, Any]:
        callback = baseline["callback"]
        public = self._public_state(label, origin)
        procs = self._process_snapshot(callback)
        private_tree = self._private_tree(self.help_state_root)
        sentinels = self._sentinel_state()
        state = {
            "label": label,
            "time": time.time(),
            "public": public,
            "processes": procs,
            "private_tree": private_tree,
            "sentinels": sentinels,
            "sentinels_absent": all(not value["exists"] for value in sentinels.values()),
        }
        self.save(f"{label}.json", json.dumps(state, indent=2, default=str) + "\n")
        return state

    def evaluate(
        self,
        origin: Origin,
        baseline: dict[str, Any],
        submission: dict[str, Any],
        help_result: dict[str, Any],
        post1: dict[str, Any],
        post2: dict[str, Any],
    ) -> dict[str, Any]:
        cb = baseline["callback"]
        proc_baseline = baseline["processes"]
        base_proj = self.public_projection(baseline["public"])
        p1_proj = self.public_projection(post1["public"])
        p2_proj = self.public_projection(post2["public"])
        nvim_baseline = proc_baseline.get("nvim") or {}
        job_baseline = proc_baseline.get("job") or {}
        nvim_after_ok = bool(nvim_baseline and _live_process(int(cb["nvim_pid"]), str(nvim_baseline.get("start"))))
        job_after_ok = bool(job_baseline and _live_process(int(cb["job_pid"]), str(job_baseline.get("start"))))
        nvim_baseline_live = bool(nvim_baseline and nvim_baseline.get("state") != "Z")
        job_baseline_live = bool(job_baseline and job_baseline.get("state") != "Z")
        baseline_child_ids = {item["pid"] for item in proc_baseline["job_subtree"] if item and item["pid"] != int(cb["job_pid"])}
        def child_ids(state: dict[str, Any]) -> set[int]:
            return {
                item["pid"]
                for item in state["processes"]["job_subtree"]
                if item and item["pid"] != int(cb["job_pid"])
            }
        baseline_ok = bool(
            self.server_reached
            and self.origin is not None
            and "t" in str(cb.get("mode", ""))
            and "TERMINAL" in baseline["public"]["pane_text"]
            and "TERMINAL" in baseline["public"]["outer"]
            and proc_baseline.get("job_cwd") == str(self.cwd)
            and nvim_baseline_live
            and job_baseline_live
            and baseline["sentinels_absent"]
            and not baseline["private_tree"]["exists"]
            and not proc_baseline.get("hp_processes")
        )
        usage = help_result["usage"]
        all_usage = all(value["pane"] and value["outer"] for value in usage.values())
        stage2_matched = bool(
            submission["text_status"] == 0
            and submission["enter_status"] == 0
            and all_usage
            and help_result["status"] == 0
            and help_result["shell_usable"]
        )
        post_window = bool(
            float(post2["time"]) - float(post1["time"]) >= 0.8
            and post2["time"] > post1["time"]
        )
        private_absent_both = not post1["private_tree"]["exists"] and not post2["private_tree"]["exists"]
        no_hp_procs_both = not post1["processes"]["hp_processes"] and not post2["processes"]["hp_processes"]
        no_new_children = (
            child_ids(post1) == baseline_child_ids
            and child_ids(post2) == baseline_child_ids
        )
        public_preserved = base_proj == p1_proj == p2_proj
        stage3_matched = bool(
            post_window
            and private_absent_both
            and post1["sentinels_absent"]
            and post2["sentinels_absent"]
            and no_hp_procs_both
            and no_new_children
            and public_preserved
        )
        stage4_matched = bool(
            public_preserved
            and post1["public"]["snapshot"].get("focused_workspace_id") == origin.workspace_id
            and post1["public"]["snapshot"].get("focused_tab_id") == origin.tab_id
            and post1["public"]["snapshot"].get("focused_pane_id") == origin.pane_id
            and post2["public"]["snapshot"].get("focused_workspace_id") == origin.workspace_id
            and post2["public"]["snapshot"].get("focused_tab_id") == origin.tab_id
            and post2["public"]["snapshot"].get("focused_pane_id") == origin.pane_id
            and nvim_after_ok
            and job_after_ok
            and post1["public"]["origin_label_styles"]
            and post1["public"]["origin_label_styles"] == baseline["public"]["origin_label_styles"]
            and post2["public"]["origin_label_styles"] == baseline["public"]["origin_label_styles"]
        )
        observations = {
            "stages": {
                "Stage 1": {
                    "matched": baseline_ok,
                    "status": "MATCHED" if baseline_ok else "UNVERIFIED",
                    "origin": origin.__dict__,
                    "callback": cb,
                    "sentinels_absent": baseline["sentinels_absent"],
                    "private_state_root_exists": baseline["private_tree"]["exists"],
                    "hp_processes": proc_baseline.get("hp_processes", []),
                    "expected_cwd": str(self.cwd),
                    "job_cwd": proc_baseline.get("job_cwd"),
                    "nvim_live_at_baseline": nvim_baseline_live,
                    "job_live_at_baseline": job_baseline_live,
                },
                "Stage 2": {
                    "matched": stage2_matched,
                    "status": "MATCHED" if stage2_matched else "CONTRADICTED",
                    "submission": submission,
                    "status": help_result["status"],
                    "usage": usage,
                    "shell_usable": help_result["shell_usable"],
                },
                "Stage 3": {
                    "matched": stage3_matched,
                    "status": "MATCHED" if stage3_matched else "CONTRADICTED",
                    "post_window_seconds": float(post2["time"]) - float(post1["time"]),
                    "private_absent_both": private_absent_both,
                    "sentinels_absent_both": post1["sentinels_absent"] and post2["sentinels_absent"],
                    "sentinels_post1": post1["sentinels"],
                    "sentinels_post2": post2["sentinels"],
                    "hp_processes_post1": post1["processes"]["hp_processes"],
                    "hp_processes_post2": post2["processes"]["hp_processes"],
                    "baseline_child_ids": sorted(baseline_child_ids),
                    "post1_child_ids": sorted(child_ids(post1)),
                    "post2_child_ids": sorted(child_ids(post2)),
                    "public_preserved": public_preserved,
                },
                "Stage 4": {
                    "matched": stage4_matched,
                    "status": "MATCHED" if stage4_matched else "CONTRADICTED",
                    "public_preserved": public_preserved,
                    "baseline_focus": [base_proj["focused_workspace_id"], base_proj["focused_tab_id"], base_proj["focused_pane_id"]],
                    "post1_focus": [p1_proj["focused_workspace_id"], p1_proj["focused_tab_id"], p1_proj["focused_pane_id"]],
                    "post2_focus": [p2_proj["focused_workspace_id"], p2_proj["focused_tab_id"], p2_proj["focused_pane_id"]],
                    "origin_label_styles_baseline": baseline["public"]["origin_label_styles"],
                    "origin_label_styles_post1": post1["public"]["origin_label_styles"],
                    "origin_label_styles_post2": post2["public"]["origin_label_styles"],
                    "nvim_live_same_start": nvim_after_ok,
                    "job_live_same_start": job_after_ok,
                },
            },
            "baseline_projection": base_proj,
            "post1_projection": p1_proj,
            "post2_projection": p2_proj,
        }
        observations["all_preconditions_matched"] = bool(observations["stages"]["Stage 1"]["matched"])
        observations["all_outcomes_matched"] = bool(stage2_matched and stage3_matched and stage4_matched)
        self.save("cli-help-outcome-observations.json", json.dumps(observations, indent=2, default=str) + "\n")
        return observations
