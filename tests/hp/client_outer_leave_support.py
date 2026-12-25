"""CLIENT-OUTER-LEAVE real integration support.

Exercises the original Herdr TUI's configured native outer-client detach while a
real clean-Neovim embedded terminal retains the local hp client/control and its
origin-associated backing agent.  A distinct later outer client attaches to the
same named Herdr server for viewing and a unique input traverses the existing
Neovim/hp terminal path.  No hp detach/attach or workspace creation substitutes
for retention; the controlled external pi fixture only records identity and
echoes real input.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import signal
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
    _process_subtree,
    _result,
    _snapshot_from,
    _tab_from,
    strip_ansi,
)


class ClientOuterLeaveRuntime(ClientDefaultTakeoverRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.viewer_tmux_socket = f"hp-view-{self.run_id}"
        self.viewer_tmux_session = f"hp-tmux-view-{self.run_id}"
        self.viewer_created = False
        self.viewer_session_id: str | None = None
        self.viewer_pane_id: str | None = None
        self.viewer_outer_pid: int | None = None
        self.viewer_outer_start: str | None = None
        self.outer_session_id: str | None = None
        self.outer_pane_id: str | None = None
        self.outer_pid: int | None = None
        self.outer_start: str | None = None
        self.local_tree: list[dict[str, Any]] = []
        self.context_processes: dict[str, dict[str, Any]] = {}
        self._write_outer_leave_identity()

    def _write_outer_leave_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        import hashlib
        import subprocess

        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "client_outer_leave_support.py",
            self.repo / "tests" / "hp" / "test_client_outer_leave.py",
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
            "client-outer-leave-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "client_outer_leave_files_sha256": extra,
                    "scenario": "CLIENT-OUTER-LEAVE",
                },
                indent=2,
            )
            + "\n",
        )

    def _tmux_on(
        self,
        socket_name: str,
        label: str,
        args: list[str],
        *,
        allow_failure: bool = False,
        timeout: float = 30.0,
    ):
        return self.run_command(
            label,
            [self.tmux_bin, "-L", socket_name, *args],
            allow_failure=allow_failure,
            timeout=timeout,
        )

    def _capture_tmux_screen(
        self,
        label: str,
        pane_id: str,
        socket_name: str,
        *,
        color: bool = False,
        allow_failure: bool = False,
    ) -> tuple[Any, str]:
        args = ["capture-pane", "-p"]
        if color:
            args.append("-e")
        args.extend(["-t", pane_id])
        result = self._tmux_on(
            socket_name,
            label,
            args,
            allow_failure=allow_failure,
            timeout=10,
        )
        text = result.stdout.decode("utf-8", "replace")
        return result, (text if color else strip_ansi(text))

    def _parse_config_values(self, text: str, *, commented_defaults: bool = False) -> dict[str, str]:
        out: dict[str, str] = {}
        for line in text.splitlines():
            stripped = line.strip()
            if commented_defaults:
                match = re.match(r'^#\s*(prefix|detach)\s*=\s*"([^"]+)"', stripped)
            else:
                if not stripped or stripped.startswith("#"):
                    continue
                match = re.match(r'^(prefix|detach)\s*=\s*"([^"]+)"', stripped)
            if match:
                out[match.group(1)] = match.group(2)
        return out

    @staticmethod
    def _tmux_prefix_token(prefix: str) -> str:
        match = re.fullmatch(r"ctrl\+([a-zA-Z])", prefix)
        if match:
            return "C-" + match.group(1).lower()
        if len(prefix) == 1:
            return prefix
        raise SetupError(f"unsupported configured Herdr prefix for tmux delivery: {prefix!r}")

    def read_effective_detach_binding(self) -> dict[str, Any]:
        defaults_cp = self.run_command(
            "outer-herdr-default-config",
            [self.herdr_bin, "--default-config"],
            env=self.clean_env,
            allow_failure=False,
        )
        defaults_text = defaults_cp.stdout.decode("utf-8", "replace")
        default_values = self._parse_config_values(defaults_text, commented_defaults=True)
        default_prefix = default_values.get("prefix", "ctrl+b")
        default_detach = default_values.get("detach", "prefix+q")
        private_config_path = self.private / "xdg_config" / "herdr" / "config.toml"
        private_config_text = private_config_path.read_text(encoding="utf-8")
        private_values = self._parse_config_values(private_config_text)
        host_config_path = Path("/home/ir/.config/herdr/config.toml")
        host_text = host_config_path.read_text(encoding="utf-8") if host_config_path.is_file() else ""
        host_values = self._parse_config_values(host_text)
        effective_prefix = private_values.get("prefix", default_prefix)
        effective_detach = private_values.get("detach", default_detach)
        if not effective_detach.startswith("prefix+"):
            raise SetupError(f"configured detach is not a prefix binding: {effective_detach!r}")
        action = effective_detach[len("prefix+") :]
        if not action:
            raise SetupError("configured detach has empty action")
        tokens = [self._tmux_prefix_token(effective_prefix), action]
        info = {
            "herdr_default_config_path": str(self.out / "outer-herdr-default-config.stdout"),
            "default_prefix": default_prefix,
            "default_detach": default_detach,
            "owned_private_config_path": str(private_config_path),
            "owned_private_config_values": private_values,
            "owned_private_config_text": private_config_text,
            "host_normal_config_path": str(host_config_path),
            "host_normal_config_values": host_values,
            "owned_session_effective_prefix": effective_prefix,
            "owned_session_effective_detach": effective_detach,
            "effective_source": "owned per-session XDG config merged over Herdr defaults",
            "tmux_key_tokens": tokens,
            "no_config_edits": True,
            "server_session_dir": str(self.session_dir) if self.session_dir else None,
            "session_dir_is_under_owned_config": bool(
                self.session_dir
                and Path(self.session_dir).is_relative_to(self.private / "xdg_config" / "herdr")
            ),
        }
        self.save("stage0-native-detach-binding.json", json.dumps(info, indent=2) + "\n")
        if len(tokens) != 2:
            raise SetupError(f"unexpected native detach chord: {tokens!r}")
        self.log(
            f"configured native detach owned_prefix={effective_prefix} detach={effective_detach} "
            f"tmux_tokens={tokens} host_prefix={host_values.get('prefix')} default_prefix={default_prefix}"
        )
        return info

    def record_original_outer(self) -> dict[str, Any]:
        result = self.tmux_command(
            "stage1-original-outer-pane-info",
            [
                "display-message",
                "-p",
                "-t",
                self.tui_pane_id or "",
                "#{session_id} #{pane_id} #{pane_pid}",
            ],
            allow_failure=False,
        )
        fields = result.stdout.decode().strip().split()
        if len(fields) < 3:
            raise SetupError(f"original outer tmux pane identity unavailable: {result.stdout!r}")
        self.outer_session_id, self.outer_pane_id, pid_text = fields[0], fields[1], fields[2]
        self.outer_pid = int(pid_text)
        stat_result = _process_stat(self.outer_pid)
        if not stat_result:
            raise SetupError("original outer Herdr client process not found")
        self.outer_start = str(stat_result["start"])
        cmdline = _proc_cmdline(self.outer_pid)
        info = {
            "tmux_socket": self.tmux_socket,
            "tmux_session": self.tmux_session,
            "tmux_session_id": self.outer_session_id,
            "tmux_pane_id": self.outer_pane_id,
            "outer_process": {"pid": self.outer_pid, "start": self.outer_start},
            "outer_cmdline": cmdline,
            "outer_matches_herdr_session": (
                self.herdr_bin in cmdline
                and "--session" in cmdline
                and self.session_name in cmdline
            ),
            "outer_live": _live_process(self.outer_pid, self.outer_start),
            "captured_at": time.time(),
        }
        self.save("stage1-original-outer-client.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["outer_matches_herdr_session"] or not info["outer_live"]:
            raise SetupError(f"original outer Herdr client identity not established: {info}")
        return info

    def capture_context_process_starts(self, callback: dict[str, Any]) -> dict[str, dict[str, Any]]:
        info: dict[str, dict[str, Any]] = {}
        for key in ("nvim_pid", "job_pid"):
            pid = int(callback.get(key) or 0)
            stat_result = _process_stat(pid) if pid else None
            if not stat_result:
                raise SetupError(f"{key} process identity unavailable: {pid}")
            info[key] = {"pid": pid, "start": str(stat_result["start"])}
        self.context_processes = info
        self.save("stage1-neovim-and-job-processes.json", json.dumps(info, indent=2) + "\n")
        return info

    def capture_local_process_tree(self) -> list[dict[str, Any]]:
        assert self.old_controller is not None
        controller_proc = self.old_controller.get("process") or {}
        helper = self._read_json(self.store_path / "helper.json") if self.store_path else None
        helper_proc = helper.get("process") if isinstance(helper, dict) else None
        rows = _all_stat_rows()
        tracked: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        for pid in _process_subtree(rows, int(controller_proc["pid"])):
            record = _process_record(rows, pid)
            if not record:
                continue
            item = {
                "pid": record["pid"],
                "start": record["start"],
                "state": record["state"],
                "cmdline": record["cmdline"],
            }
            if (
                isinstance(helper_proc, dict)
                and record["pid"] == helper_proc.get("pid")
                and str(record["start"]) == str(helper_proc.get("start"))
            ):
                excluded.append({**item, "reason": "optional shared hp helper"})
                continue
            tracked.append(item)
        self.local_tree = tracked
        payload = {
            "time": time.time(),
            "controller": self.old_controller,
            "tracked": tracked,
            "excluded_optional_helper": excluded,
        }
        self.save("stage1-local-hp-client-control-tree.json", json.dumps(payload, indent=2, default=str) + "\n")
        if not tracked:
            raise SetupError("local hp client/control process tree was not established")
        return tracked

    def _local_tree_live(self) -> list[dict[str, Any]]:
        return [
            {
                **item,
                "live": _live_process(int(item["pid"]), str(item["start"])),
            }
            for item in self.local_tree
        ]

    def _helper_identity(self) -> dict[str, Any] | None:
        if not self.store_path:
            return None
        helper = self._read_json(self.store_path / "helper.json")
        if not isinstance(helper, dict):
            return None
        proc = helper.get("process") or {}
        return {
            "process": proc,
            "socket": helper.get("socket"),
            "live": _live_process(proc.get("pid"), proc.get("start")),
            "matches_originating_socket": helper.get("socket") == self.socket_path,
        }

    def capture_server_identity(self, label: str) -> dict[str, Any]:
        entry, result = self.sessions(f"{label}-session-entry", allow_failure=False)
        if not entry or not self.socket_path:
            raise SetupError(f"{label}: owned named server entry unavailable")
        stat_result = os.stat(self.socket_path)
        snapshot_result = self.session_command(
            f"{label}-server-snapshot", ["api", "snapshot"], allow_failure=False
        )
        snapshot = _snapshot_from(_json_envelope(snapshot_result.stdout))
        info = {
            "time": time.time(),
            "session_name": self.session_name,
            "session_entry": entry,
            "running": entry.get("running"),
            "session_dir": entry.get("session_dir"),
            "socket_path": entry.get("socket_path"),
            "socket_dev": stat_result.st_dev,
            "socket_ino": stat_result.st_ino,
            "version": snapshot.get("version"),
            "protocol": snapshot.get("protocol"),
            "snapshot_workspace_ids": sorted(
                str(w.get("workspace_id")) for w in snapshot.get("workspaces") or []
            ),
        }
        self.save(f"{label}-server-identity.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def capture_retained(
        self,
        label: str,
        origin: Origin,
        state: dict[str, Any],
        raw: dict[str, Any],
        *,
        outer_pane_id: str | None = None,
        outer_socket: str | None = None,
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
                self.session_command(
                    f"{label}-tabs", ["tab", "list", "--workspace", W], allow_failure=False
                ).stdout
            )
        ).get("tabs", [])
        panes = _result(
            _json_envelope(
                self.session_command(
                    f"{label}-panes", ["pane", "list", "--workspace", W], allow_failure=False
                ).stdout
            )
        ).get("panes", [])
        agents = _result(
            _json_envelope(
                self.session_command(f"{label}-agents", ["agent", "list"], allow_failure=False).stdout
            )
        ).get("agents", [])
        workspaces = _result(
            _json_envelope(
                self.session_command(f"{label}-workspaces", ["workspace", "list"], allow_failure=False).stdout
            )
        ).get("workspaces", [])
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
        outer_text = None
        outer_ansi = None
        if outer_pane_id and outer_socket:
            _, outer_text = self._capture_tmux_screen(
                f"{label}-outer-text", outer_pane_id, outer_socket, allow_failure=False
            )
            _, outer_ansi = self._capture_tmux_screen(
                f"{label}-outer-ansi", outer_pane_id, outer_socket, color=True, allow_failure=False
            )
        controller = self._read_json(state["path"] / "controller.json")
        counter = self._read_json(self.store_path / "counter.json") if self.store_path else None
        helper = self._helper_identity()
        local_live = self._local_tree_live()
        ready = state["ready"]
        supervisor, child = ready["supervisor"], ready["child"]
        context_live = {
            key: _live_process(proc["pid"], proc["start"])
            for key, proc in self.context_processes.items()
        }
        artifacts = {
            "result": self._read_json(state["path"] / "result.json"),
            "failure": self._read_json(state["path"] / "failure.json"),
            "withdrawn": self._read_json(state["path"] / "withdrawn.json"),
            "stop": self._read_json(state["path"] / "stop.json"),
        }
        info = {
            "time": time.time(),
            "label": label,
            "snapshot": snapshot,
            "tabs": tabs,
            "panes": panes,
            "agents": agents,
            "workspaces": workspaces,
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
            "helper": helper,
            "run": self._read_json(state["path"] / "run.json"),
            "ready": ready,
            "artifacts": artifacts,
            "run_dirs": sorted(path.name for path in self._run_dirs()),
            "startup_records": sorted(path.name for path in self.startup_files()),
            "input_records": sorted(path.name for path in self._input_files()),
            "local_tree_live": local_live,
            "local_tree_all_live": all(item["live"] for item in local_live),
            "context_process_live": context_live,
            "supervisor_live": _live_process(supervisor["pid"], supervisor["start"]),
            "child_live": _live_process(child["pid"], child["start"]),
            "fixture_live": _live_process(raw["pid"], raw["start"]),
        }
        self.save(f"{label}-retained-observation.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def deliver_native_outer_departure(self, binding: dict[str, Any]) -> dict[str, Any]:
        if not self.outer_pane_id:
            raise SetupError("original outer pane identity not recorded")
        tokens = list(binding.get("tmux_key_tokens") or [])
        if len(tokens) != 2:
            raise SetupError(f"configured native detach chord was not resolved: {tokens!r}")
        sends = []
        for index, token in enumerate(tokens, 1):
            result = self.tmux_command(
                f"stage2-native-departure-key-{index}",
                ["send-keys", "-t", self.outer_pane_id, token],
                allow_failure=False,
            )
            sends.append({"index": index, "token": token, "status": result.returncode})
            self.log(f"stage2 native outer departure key={index} token={token} status={result.returncode}")
            if index < len(tokens):
                time.sleep(0.25)
        info = {
            "time": time.time(),
            "binding": binding,
            "pane_id": self.outer_pane_id,
            "sends": sends,
            "literal_text_not_used": True,
        }
        self.save("stage2-native-departure-delivered.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def wait_original_outer_gone(self) -> dict[str, Any]:
        if not self.outer_pid or not self.outer_start:
            raise SetupError("original outer process identity not recorded")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last: dict[str, Any] = {}
        while deadline.remaining() > 0:
            index += 1
            live = _live_process(self.outer_pid, self.outer_start)
            probe = self.tmux_command(
                f"stage2-original-tmux-listing-{index:02}",
                ["list-sessions", "-F", "#{session_id}"],
                allow_failure=True,
                timeout=5,
            )
            sessions_text = probe.stdout.decode("utf-8", "replace")
            target_gone = probe.returncode != 0 or self.outer_session_id not in sessions_text.split()
            last = {
                "index": index,
                "time": time.time(),
                "old_outer_process_live": live,
                "tmux_probe_status": probe.returncode,
                "tmux_sessions_text": sessions_text,
                "tmux_target_gone": target_gone,
                "tmux_stderr": probe.stderr.decode("utf-8", "replace"),
            }
            self.log(
                f"stage2 outer-gone wait index={index} process_live={live} tmux_gone={target_gone}"
            )
            if not live and target_gone:
                info = {
                    **last,
                    "completed": True,
                    "old_outer_process": {"pid": self.outer_pid, "start": self.outer_start},
                    "old_tmux_session_id": self.outer_session_id,
                    "old_tmux_pane_id": self.outer_pane_id,
                }
                self.save("stage2-outer-departure-complete.json", json.dumps(info, indent=2, default=str) + "\n")
                return info
            deadline.sleep(0.25)
        self.save("stage2-outer-departure-timeout.json", json.dumps(last, indent=2, default=str) + "\n")
        raise AssertionError(f"native outer Herdr client departure did not complete: {last}")

    def start_later_outer_viewer(self) -> dict[str, Any]:
        command = 'exec "$1" --session "$2" 2> "$3"'
        result = self._tmux_on(
            self.viewer_tmux_socket,
            "stage3-viewer-tmux-new-session",
            [
                "-f", "/dev/null",
                "new-session", "-d", "-P",
                "-F", "#{session_id} #{pane_id} #{pane_pid}",
                "-s", self.viewer_tmux_session,
                "-x", "160", "-y", "48",
                "-c", str(self.repo),
                "/bin/sh", "-c", command, "sh",
                self.herdr_bin, self.session_name, str(self.out / "herdr-viewer.stderr"),
            ],
            allow_failure=False,
        )
        self.viewer_created = True
        fields = result.stdout.decode().strip().split()
        if len(fields) < 3:
            raise SetupError(f"later outer tmux session returned no IDs: {result.stdout!r}")
        self.viewer_session_id, self.viewer_pane_id, pid_text = fields[0], fields[1], fields[2]
        self.viewer_outer_pid = int(pid_text)
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        cmdline: list[str] = []
        while deadline.remaining() > 0:
            index += 1
            stat_result = _process_stat(self.viewer_outer_pid)
            cmdline = _proc_cmdline(self.viewer_outer_pid)
            if (
                stat_result
                and self.herdr_bin in cmdline
                and "--session" in cmdline
                and self.session_name in cmdline
                and _live_process(self.viewer_outer_pid, str(stat_result["start"]))
            ):
                self.viewer_outer_start = str(stat_result["start"])
                break
            deadline.sleep(0.25)
        else:
            raise SetupError("later outer Herdr client process identity did not establish within 30s")
        info = {
            "time": time.time(),
            "tmux_socket": self.viewer_tmux_socket,
            "tmux_session": self.viewer_tmux_session,
            "tmux_session_id": self.viewer_session_id,
            "tmux_pane_id": self.viewer_pane_id,
            "outer_process": {"pid": self.viewer_outer_pid, "start": self.viewer_outer_start},
            "outer_cmdline": cmdline,
            "distinct_from_original_outer": (
                self.viewer_outer_pid != self.outer_pid
                or self.viewer_outer_start != self.outer_start
            ),
            "original_outer_still_gone": not _live_process(self.outer_pid, self.outer_start),
            "live": _live_process(self.viewer_outer_pid, self.viewer_outer_start),
            "mode": "later viewing client attached to the same owned named server",
        }
        self.save("stage3-viewer-client-identity.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["live"] or not info["distinct_from_original_outer"] or not info["original_outer_still_gone"]:
            raise SetupError(f"distinct live later outer client not established: {info}")
        return info

    def wait_later_view_retained(self, markers: list[str], label: str) -> dict[str, Any]:
        assert self.viewer_pane_id is not None
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_text = ""
        last_ansi = ""
        while deadline.remaining() > 0:
            index += 1
            _, text = self._capture_tmux_screen(
                f"{label}-text-{index:02}",
                self.viewer_pane_id,
                self.viewer_tmux_socket,
                allow_failure=True,
            )
            _, ansi = self._capture_tmux_screen(
                f"{label}-ansi-{index:02}",
                self.viewer_pane_id,
                self.viewer_tmux_socket,
                color=True,
                allow_failure=True,
            )
            last_text, last_ansi = text, ansi
            seen = {marker: marker in text for marker in markers}
            if index == 1 or index % 6 == 0:
                self.log(f"{label} wait index={index} markers_seen={seen}")
            if markers and all(seen.values()):
                info = {
                    "settled": True,
                    "index": index,
                    "markers": markers,
                    "seen": seen,
                    "screen_text": text,
                    "screen_ansi": ansi,
                    "viewer_pane_id": self.viewer_pane_id,
                    "viewer_outer_process": {
                        "pid": self.viewer_outer_pid,
                        "start": self.viewer_outer_start,
                    },
                }
                self.save(f"{label}-settled.json", json.dumps(info, indent=2, default=str) + "\n")
                return info
            deadline.sleep(0.5)
        info = {
            "settled": False,
            "index": index,
            "markers": markers,
            "last_text": last_text,
            "last_ansi": last_ansi,
        }
        self.save(f"{label}-timeout.json", json.dumps(info, indent=2, default=str) + "\n")
        raise AssertionError(f"{label}: later outer UI did not display retained origin/A markers: {markers}")

    def wait_marker_all_views(
        self,
        backing_pane: str,
        origin_pane: str,
        marker: str,
        label: str,
    ) -> dict[str, Any]:
        assert self.viewer_pane_id is not None
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = {"backing": "", "origin": "", "outer": ""}
        while deadline.remaining() > 0:
            index += 1
            _, backing_text = self.pane_read(f"{label}-{index:02}-backing", backing_pane, fmt="text")
            _, origin_text = self.pane_read(f"{label}-{index:02}-origin", origin_pane, fmt="text")
            _, outer_text = self._capture_tmux_screen(
                f"{label}-{index:02}-outer",
                self.viewer_pane_id,
                self.viewer_tmux_socket,
                allow_failure=True,
            )
            last = {"backing": backing_text, "origin": origin_text, "outer": outer_text}
            seen = {
                "backing": marker in backing_text,
                "origin": marker in origin_text,
                "outer": marker in outer_text,
            }
            if index == 1 or index % 6 == 0:
                self.log(f"{label} poll index={index} seen={seen}")
            if all(seen.values()):
                info = {
                    "settled": True,
                    "index": index,
                    "marker": marker,
                    "seen": seen,
                    "backing_text": backing_text,
                    "origin_text": origin_text,
                    "outer_text": outer_text,
                    "viewer_pane_id": self.viewer_pane_id,
                }
                self.save(f"{label}-settled.json", json.dumps(info, indent=2, default=str) + "\n")
                return info
            deadline.sleep(0.5)
        info = {"settled": False, "index": index, "marker": marker, "last": last}
        self.save(f"{label}-timeout.json", json.dumps(info, indent=2, default=str) + "\n")
        raise AssertionError(f"{label}: marker did not appear in backing/origin/later-outer: {marker}")

    def _public_projection(self, cap: dict[str, Any]) -> dict[str, Any]:
        return {
            "tab_ids": sorted(str(t.get("tab_id")) for t in cap.get("tabs") or []),
            "pane_ids": sorted(str(p.get("pane_id")) for p in cap.get("panes") or []),
            "agent_records": cap.get("agents"),
            "workspace_ids": sorted(
                str(w.get("workspace_id")) for w in cap.get("workspaces") or []
            ),
            "origin_layout": cap.get("layout_origin"),
            "backing_layout": cap.get("layout_backing"),
        }

    def evaluate_stage1(
        self,
        origin: Origin,
        callback: dict[str, Any],
        raw: dict[str, Any],
        state: dict[str, Any],
        startup: dict[str, Any],
        ready: dict[str, Any],
        echo: dict[str, Any],
        old_input: dict[str, Any],
        baseline: dict[str, Any],
        server: dict[str, Any],
        binding: dict[str, Any],
    ) -> dict[str, Any]:
        run, ready_info, controller = state["run"], state["ready"], state["controller"]
        P, B = run["pane_id"], run["tab_id"]
        W, O, C = origin.workspace_id, origin.tab_id, origin.pane_id
        control_entries = [
            item
            for item in baseline.get("local_tree_live") or []
            if "terminal" in item.get("cmdline", [])
            and "session" in item.get("cmdline", [])
            and "control" in item.get("cmdline", [])
        ]
        checks = {
            "owned_named_session_running": server.get("running") is True,
            "session_dir_under_owned_config": bool(binding.get("session_dir_is_under_owned_config")),
            "effective_native_detach_chord_resolved": len(binding.get("tmux_key_tokens") or []) == 2,
            "original_outer_client_recorded_live": bool(self.outer_pid) and _live_process(self.outer_pid, self.outer_start),
            "original_outer_is_distinct_from_local_hp": self.outer_pid != (controller.get("process") or {}).get("pid"),
            "clean_nvim_terminal_mode": "t" in str(callback.get("mode", ""))
            and "TERMINAL" in (Path(self.out / "origin-nvim-mode-before.txt").read_text(encoding="utf-8")),
            "nvim_and_job_live": bool(self.context_processes)
            and all(_live_process(p["pid"], p["start"]) for p in self.context_processes.values()),
            "controlled_fixture_startup_matched": bool(startup.get("matched")),
            "exact_origin_binding": run.get("origin_tab_id") == O
            and run.get("pane_id") == P
            and run.get("tab_id") == B,
            "controller_live_at_origin": _live_process(
                (controller.get("process") or {}).get("pid"),
                (controller.get("process") or {}).get("start"),
            )
            and controller.get("pane_id") == C
            and controller.get("terminal_id") == origin.terminal_id,
            "control_transport_live": bool(control_entries),
            "local_tree_all_live": bool(baseline.get("local_tree_all_live")),
            "old_ready_displayed_all_views": bool(ready.get("settled")),
            "old_echo_displayed_all_views": bool(echo.get("settled")),
            "old_input_exact_line": old_input.get("line") == f"outer-leave-old-{self.run_id}",
            "old_input_pid_start_nonce": (
                old_input.get("pid") == int(raw["pid"])
                and str(old_input.get("start")) == str(raw["start"])
                and old_input.get("nonce") == raw.get("nonce")
            ),
            "one_run_dir": len(self._run_dirs()) == 1,
            "one_startup_record": len(self.startup_files()) == 1,
            "one_input_record": len(self._input_files()) == 1,
            "no_result_failure_withdrawal_stop": all(
                baseline.get("artifacts", {}).get(name) is None
                for name in ("result", "failure", "withdrawn", "stop")
            ),
            "agent_supervisor_child_fixture_live": (
                baseline.get("supervisor_live")
                and baseline.get("child_live")
                and baseline.get("fixture_live")
                and _live_process(ready_info["supervisor"]["pid"], ready_info["supervisor"]["start"])
                and _live_process(ready_info["child"]["pid"], ready_info["child"]["start"])
                and _live_process(raw["pid"], raw["start"])
            ),
            "no_decoy_or_sentinel": not self.decoy_invoked.exists() and not self.sentinel.exists(),
            "origin_and_outer_markers_visible": any(
                marker in (baseline.get("origin_text") or "")
                for marker in (
                    f"CLIENT_TAKEOVER_READY:{self.token}:{raw['nonce']}:PID={raw['pid']}:START={raw['start']}",
                    f"CLIENT_TAKEOVER_ECHO:{self.token}:{raw['nonce']}:PID={raw['pid']}:START={raw['start']}:outer-leave-old-{self.run_id}",
                )
            )
            and "OuterOrigin-" in (baseline.get("outer_text") or ""),
        }
        info = {
            "checks": checks,
            "matched": all(checks.values()),
            "controller": controller,
            "run": run,
            "ready": ready_info,
            "baseline_time": baseline.get("time"),
        }
        self.save("stage1-preconditions.json", json.dumps(info, indent=2, default=str) + "\n")
        if not all(checks.values()):
            raise SetupError("CLIENT-OUTER-LEAVE stage1 preconditions not established: " + json.dumps(info, indent=2, default=str))
        return info

    def _same_server(self, baseline: dict[str, Any], current: dict[str, Any]) -> dict[str, bool]:
        return {
            "session_running": current.get("running") is True,
            "same_session_dir": current.get("session_dir") == baseline.get("session_dir"),
            "same_socket_path": current.get("socket_path") == baseline.get("socket_path"),
            "same_socket_dev": current.get("socket_dev") == baseline.get("socket_dev"),
            "same_socket_ino": current.get("socket_ino") == baseline.get("socket_ino"),
            "same_version_protocol": (
                current.get("version") == baseline.get("version")
                and current.get("protocol") == baseline.get("protocol")
            ),
        }

    def _preservation_checks(
        self,
        origin: Origin,
        state: dict[str, Any],
        raw: dict[str, Any],
        baseline: dict[str, Any],
        current: dict[str, Any],
        old_ready_marker: str,
        old_echo_marker: str,
        *,
        require_old_markers: bool = True,
    ) -> dict[str, bool]:
        run, ready = state["run"], state["ready"]
        P, B = run["pane_id"], run["tab_id"]
        controller = baseline.get("controller") or {}
        current_controller = current.get("controller") or {}
        base_proj = self._public_projection(baseline)
        cap_proj = self._public_projection(current)
        helper_base = baseline.get("helper") or {}
        helper_now = current.get("helper") or {}
        context_live = current.get("context_process_live") or {}
        return {
            "same_controller_token": current_controller.get("token") == controller.get("token"),
            "same_controller_process_identity": current_controller.get("process") == controller.get("process"),
            "controller_process_live": _live_process(
                (current_controller.get("process") or {}).get("pid"),
                (current_controller.get("process") or {}).get("start"),
            ),
            "same_controller_host": (
                current_controller.get("pane_id") == origin.pane_id
                and current_controller.get("terminal_id") == origin.terminal_id
            ),
            "same_local_client_control_tree_live": bool(current.get("local_tree_all_live")),
            "same_local_client_control_tree_identities": [
                (i.get("pid"), str(i.get("start"))) for i in current.get("local_tree_live") or []
            ]
            == [(i.get("pid"), str(i.get("start"))) for i in baseline.get("local_tree_live") or []],
            "same_neovim_and_job_live": all(context_live.values()) and set(context_live) == {"nvim_pid", "job_pid"},
            "same_helper_live_identity": helper_now.get("live") is True
            and helper_now.get("process") == helper_base.get("process")
            and helper_now.get("socket") == helper_base.get("socket"),
            "same_server_side_agent_processes_live": (
                current.get("supervisor_live") is True
                and current.get("child_live") is True
                and current.get("fixture_live") is True
            ),
            "same_agent_process_identities": (
                current.get("ready", {}).get("supervisor") == ready.get("supervisor")
                and current.get("ready", {}).get("child") == ready.get("child")
                and int(raw["pid"]) == int((baseline.get("ready", {}).get("child") or {}).get("pid", -1))
                and str(raw["start"]) == str((baseline.get("ready", {}).get("child") or {}).get("start"))
            ),
            "same_run_identity": current.get("run") == baseline.get("run"),
            "same_tab_and_pane_topology": (
                cap_proj["tab_ids"] == base_proj["tab_ids"]
                and cap_proj["pane_ids"] == base_proj["pane_ids"]
                and cap_proj["workspace_ids"] == base_proj["workspace_ids"]
                and cap_proj["agent_records"] == base_proj["agent_records"]
            ),
            "same_origin_and_backing_layout": (
                cap_proj["origin_layout"] == base_proj["origin_layout"]
                and cap_proj["backing_layout"] == base_proj["backing_layout"]
            ),
            "origin_and_backing_present": (
                current.get("origin_pane", {}).get("pane_id") == origin.pane_id
                and current.get("origin_pane", {}).get("terminal_id") == origin.terminal_id
                and current.get("backing_pane", {}).get("pane_id") == P
                and current.get("backing_pane", {}).get("terminal_id") == state["config"].get("terminal_id")
                and current.get("backing_pane", {}).get("tab_id") == B
            ),
            "one_run_startup": len(current.get("run_dirs") or []) == 1
            and len(current.get("startup_records") or []) == 1,
            "no_result_failure_withdrawal_stop": all(
                current.get("artifacts", {}).get(name) is None
                for name in ("result", "failure", "withdrawn", "stop")
            ),
            "counter_unchanged": current.get("counter") == baseline.get("counter"),
            "same_current_agent_markers_in_origin_and_backing": (
                not require_old_markers
                or (
                    old_ready_marker in (current.get("origin_text") or "")
                    and old_echo_marker in (current.get("origin_text") or "")
                    and old_ready_marker in (current.get("backing_text") or "")
                    and old_echo_marker in (current.get("backing_text") or "")
                )
            ),
        }

    def evaluate_stage2(
        self,
        origin: Origin,
        server_baseline: dict[str, Any],
        server_after: dict[str, Any],
        departure: dict[str, Any],
        baseline: dict[str, Any],
        post1: dict[str, Any],
        post2: dict[str, Any],
    ) -> dict[str, Any]:
        checks = {
            "native_departure_sends_recorded": len(departure.get("sends") or []) == 2
            and all(s.get("status") == 0 for s in departure.get("sends") or []),
            "outer_departure_objectively_completed": departure.get("completed") is True
            and departure.get("old_outer_process_live") is False
            and departure.get("tmux_target_gone") is True,
            "outer_no_longer_live": not _live_process(self.outer_pid, self.outer_start),
            "same_named_server_running": bool(server_after.get("running")),
            **{f"after_departure_{k}": v for k, v in self._same_server(server_baseline, server_after).items()},
            "two_bounded_post_departure_observations": (
                float(post2.get("time", 0)) - float(post1.get("time", 0)) >= 1.0
            ),
            "no_new_workspace_tab_pane_agent": (
                self._public_projection(post1)["pane_ids"] == self._public_projection(baseline)["pane_ids"]
                and self._public_projection(post2)["pane_ids"] == self._public_projection(baseline)["pane_ids"]
                and self._public_projection(post1)["tab_ids"] == self._public_projection(baseline)["tab_ids"]
                and self._public_projection(post2)["tab_ids"] == self._public_projection(baseline)["tab_ids"]
                and self._public_projection(post1)["agent_records"] == self._public_projection(baseline)["agent_records"]
                and self._public_projection(post2)["agent_records"] == self._public_projection(baseline)["agent_records"]
            ),
        }
        # Compare local attachment and agent preservation at both windows.
        checks["post1_preservation"] = all(
            self._preservation_checks(
                origin,
                self.old_state or {},
                self.old_raw or {},
                baseline,
                post1,
                f"CLIENT_TAKEOVER_READY:{self.token}:{self.old_raw['nonce']}:PID={self.old_raw['pid']}:START={self.old_raw['start']}",
                f"CLIENT_TAKEOVER_ECHO:{self.token}:{self.old_raw['nonce']}:PID={self.old_raw['pid']}:START={self.old_raw['start']}:outer-leave-old-{self.run_id}",
            ).values()
        )
        checks["post2_preservation"] = all(
            self._preservation_checks(
                origin,
                self.old_state or {},
                self.old_raw or {},
                baseline,
                post2,
                f"CLIENT_TAKEOVER_READY:{self.token}:{self.old_raw['nonce']}:PID={self.old_raw['pid']}:START={self.old_raw['start']}",
                f"CLIENT_TAKEOVER_ECHO:{self.token}:{self.old_raw['nonce']}:PID={self.old_raw['pid']}:START={self.old_raw['start']}:outer-leave-old-{self.run_id}",
            ).values()
        )
        # Give detailed post checks separately, retaining the shared meaning.
        checks["post1_detailed"] = self._preservation_checks(
            origin, self.old_state or {}, self.old_raw or {}, baseline, post1,
            f"CLIENT_TAKEOVER_READY:{self.token}:{self.old_raw['nonce']}:PID={self.old_raw['pid']}:START={self.old_raw['start']}",
            f"CLIENT_TAKEOVER_ECHO:{self.token}:{self.old_raw['nonce']}:PID={self.old_raw['pid']}:START={self.old_raw['start']}:outer-leave-old-{self.run_id}",
        )
        checks["post2_detailed"] = self._preservation_checks(
            origin, self.old_state or {}, self.old_raw or {}, baseline, post2,
            f"CLIENT_TAKEOVER_READY:{self.token}:{self.old_raw['nonce']}:PID={self.old_raw['pid']}:START={self.old_raw['start']}",
            f"CLIENT_TAKEOVER_ECHO:{self.token}:{self.old_raw['nonce']}:PID={self.old_raw['pid']}:START={self.old_raw['start']}:outer-leave-old-{self.run_id}",
        )
        # Note: booleans in checks include detailed maps only as diagnostics; overall uses them as dict truthiness intentionally avoided.
        core = {
            "two_bounded_post_departure_observations": checks["two_bounded_post_departure_observations"],
            "native_departure_sends_recorded": checks["native_departure_sends_recorded"],
            "outer_departure_objectively_completed": checks["outer_departure_objectively_completed"],
            "outer_no_longer_live": checks["outer_no_longer_live"],
            "same_named_server_running": checks["same_named_server_running"],
            **{f"after_departure_{k}": v for k, v in self._same_server(server_baseline, server_after).items()},
            "no_new_workspace_tab_pane_agent": checks["no_new_workspace_tab_pane_agent"],
            "post1_preservation": checks["post1_preservation"],
            "post2_preservation": checks["post2_preservation"],
        }
        info = {
            "core_checks": core,
            "post1_preservation_checks": checks["post1_detailed"],
            "post2_preservation_checks": checks["post2_detailed"],
            "matched": all(core.values()),
            "server_baseline": server_baseline,
            "server_after_departure": server_after,
            "departure": departure,
            "post1_time": post1.get("time"),
            "post2_time": post2.get("time"),
        }
        self.save("stage2-outcome-observations.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise AssertionError("CLIENT-OUTER-LEAVE stage2 outcome contradicted: " + json.dumps(info, indent=2, default=str))
        return info

    def evaluate_stage3(
        self,
        origin: Origin,
        viewer: dict[str, Any],
        server_baseline: dict[str, Any],
        server_view: dict[str, Any],
        baseline: dict[str, Any],
        view_cap: dict[str, Any],
        later_view_screen: dict[str, Any],
        post1: dict[str, Any],
        post2: dict[str, Any],
        new_input: dict[str, Any],
        new_echo: dict[str, Any],
        old_ready_marker: str,
        old_echo_marker: str,
        new_echo_marker: str,
    ) -> dict[str, Any]:
        assert self.viewer_outer_pid and self.viewer_outer_start
        new_line = f"outer-leave-new-{self.run_id}"
        common_old = self._preservation_checks(
            origin, self.old_state or {}, self.old_raw or {}, baseline,
            post1, old_ready_marker, old_echo_marker, require_old_markers=False,
        )
        common_post2 = self._preservation_checks(
            origin, self.old_state or {}, self.old_raw or {}, baseline,
            post2, old_ready_marker, old_echo_marker, require_old_markers=False,
        )
        common_view = self._preservation_checks(
            origin, self.old_state or {}, self.old_raw or {}, baseline,
            view_cap, old_ready_marker, old_echo_marker,
        )
        checks = {
            "later_outer_distinct_live_client": (
                viewer.get("live") is True
                and viewer.get("distinct_from_original_outer") is True
                and viewer.get("original_outer_still_gone") is True
                and _live_process(self.outer_pid, self.outer_start) is False
                and _live_process(self.viewer_outer_pid, self.viewer_outer_start)
            ),
            "same_named_server_for_later_view": bool(server_view.get("running"))
            and all(self._same_server(server_baseline, server_view).values()),
            "later_outer_displays_retained_origin_and_A": bool(later_view_screen.get("settled"))
            and old_ready_marker in (later_view_screen.get("screen_text") or "")
            and old_echo_marker in (later_view_screen.get("screen_text") or "")
            and f"OuterOrigin-{self.run_id}" in (later_view_screen.get("screen_text") or ""),
            "view_capture_preserves_local_attachment": all(common_view.values()),
            "view_capture_local_tree_live": bool(view_cap.get("local_tree_all_live")),
            "view_capture_controller_same": (view_cap.get("controller") or {}).get("token")
            == (baseline.get("controller") or {}).get("token")
            and (view_cap.get("controller") or {}).get("process")
            == (baseline.get("controller") or {}).get("process"),
            "view_capture_no_new_run_or_controller": len(view_cap.get("run_dirs") or []) == 1
            and len(view_cap.get("startup_records") or []) == 1
            and len(view_cap.get("input_records") or []) == 1,
            "input2_same_fixture_identity": new_input.get("line") == new_line
            and new_input.get("index") == 2
            and new_input.get("pid") == int(self.old_raw["pid"])
            and str(new_input.get("start")) == str(self.old_raw["start"])
            and new_input.get("nonce") == self.old_raw.get("nonce"),
            "echo2_same_fixture_pid_start_nonce": new_echo_marker
            == f"CLIENT_TAKEOVER_ECHO:{self.token}:{self.old_raw['nonce']}:PID={self.old_raw['pid']}:START={self.old_raw['start']}:{new_line}",
            "new_echo_visible_in_backing_origin_new_outer": bool(new_echo.get("settled"))
            and all((new_echo.get("seen") or {}).values()),
            "post1_preservation_after_view_input": all(common_old.values()),
            "post2_preservation_after_view_input": all(common_post2.values()),
            "two_bounded_post_view_observations": float(post2.get("time", 0)) - float(post1.get("time", 0)) >= 1.0,
            "new_outer_still_same_live_process_after_input": _live_process(
                self.viewer_outer_pid, self.viewer_outer_start
            ),
            "no_replacement_controller_or_second_startup": (
                len(post1.get("run_dirs") or []) == 1
                and len(post2.get("run_dirs") or []) == 1
                and len(post1.get("startup_records") or []) == 1
                and len(post2.get("startup_records") or []) == 1
                and len(post1.get("input_records") or []) == 2
                and len(post2.get("input_records") or []) == 2
                and (post1.get("controller") or {}).get("token") == (baseline.get("controller") or {}).get("token")
                and (post2.get("controller") or {}).get("token") == (baseline.get("controller") or {}).get("token")
                and (post1.get("controller") or {}).get("process") == (baseline.get("controller") or {}).get("process")
                and (post2.get("controller") or {}).get("process") == (baseline.get("controller") or {}).get("process")
            ),
            "no_local_detach_notice_or_cleanup": (
                "controller displaced" not in (post1.get("origin_text") or "")
                and "controller displaced" not in (post2.get("origin_text") or "")
                and "original agent exited" not in (post1.get("origin_text") or "")
                and "original agent exited" not in (post2.get("origin_text") or "")
            ),
        }
        info = {
            "checks": checks,
            "matched": all(checks.values()),
            "later_viewer": viewer,
            "later_view_displayed": later_view_screen,
            "view_capture_checks": common_view,
            "post1_checks": common_old,
            "post2_checks": common_post2,
            "new_input": new_input,
            "new_echo": new_echo,
            "new_echo_marker": new_echo_marker,
        }
        self.save("stage3-outcome-observations.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise AssertionError("CLIENT-OUTER-LEAVE stage3 outcome contradicted: " + json.dumps(info, indent=2, default=str))
        return info

    def signal_owned_viewer(self, sig: int) -> None:
        """Validate the retained viewer identity immediately before each signal."""
        pid, start = self.viewer_outer_pid, self.viewer_outer_start
        if not pid or not start:
            raise RuntimeError("viewer cleanup identity was not retained")
        if not _live_process(pid, start):
            return
        expected = [self.herdr_bin, "--session", self.session_name]
        if _proc_cmdline(pid) != expected:
            raise RuntimeError("viewer client command identity changed before cleanup")
        if not _live_process(pid, start):
            return
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass

    def cleanup(self) -> dict[str, Any]:
        record: dict[str, Any] = {"ok": False, "steps": {}, "errors": []}
        self.log("cleanup begin owned-resource-only")
        try:
            record["steps"]["helper"] = self.stop_owned_helper()
        except Exception as error:
            record["errors"].append(f"owned helper cleanup: {error}")
        try:
            self.archive_hp_state("cleanup")
            self.copy_hp_stderr("cleanup")
            self.copy_native_logs("before-stop")
        except Exception as error:
            record["errors"].append(f"archive/log cleanup: {error}")
        viewer_gone = True
        if self.viewer_created:
            kill = self._tmux_on(
                self.viewer_tmux_socket,
                "cleanup-viewer-tmux-kill",
                ["kill-session", "-t", self.viewer_session_id or self.viewer_tmux_session],
                allow_failure=True,
                timeout=10,
            )
            record["steps"]["viewer_tmux_kill_status"] = kill.returncode
            if kill.returncode != 0:
                combined = (kill.stdout + kill.stderr).decode("utf-8", "replace")
                if "can't find session" in combined.lower() or "no server running" in combined.lower():
                    record["steps"]["viewer_tmux_already_gone"] = True
                else:
                    record["errors"].append(f"owned viewer tmux kill failed: {combined[:300]}")
            # Wait briefly for the exact owned later outer client process to exit.
            deadline = Deadline(3.0)
            while deadline.remaining() > 0 and self.viewer_outer_pid and _live_process(
                self.viewer_outer_pid, self.viewer_outer_start
            ):
                deadline.sleep(0.05)
            viewer_gone = not _live_process(self.viewer_outer_pid, self.viewer_outer_start)
            if not viewer_gone and self.viewer_outer_pid:
                # Confirm exact command identity before bounded escalation.
                viewer_cmdline = _proc_cmdline(self.viewer_outer_pid)
                if not (
                    self.herdr_bin in viewer_cmdline
                    and "--session" in viewer_cmdline
                    and self.session_name in viewer_cmdline
                ):
                    record["errors"].append("viewer client command identity changed before cleanup")
                else:
                    try:
                        self.signal_owned_viewer(signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    deadline = Deadline(3.0)
                    while deadline.remaining() > 0 and _live_process(
                        self.viewer_outer_pid, self.viewer_outer_start
                    ):
                        deadline.sleep(0.05)
                    if _live_process(self.viewer_outer_pid, self.viewer_outer_start):
                        try:
                            self.signal_owned_viewer(signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        deadline = Deadline(3.0)
                        while deadline.remaining() > 0 and _live_process(
                            self.viewer_outer_pid, self.viewer_outer_start
                        ):
                            deadline.sleep(0.05)
                    viewer_gone = not _live_process(self.viewer_outer_pid, self.viewer_outer_start)
            if not viewer_gone:
                record["errors"].append("owned later viewer outer process still active after bounded cleanup")
            record["steps"]["viewer_process_gone"] = viewer_gone
        stopped_ok = False
        if self.tmux_created:
            stop = self.run_command(
                "cleanup-session-stop",
                [self.herdr_bin, "session", "stop", self.session_name, "--json"],
                allow_failure=True,
                timeout=25,
            )
            record["steps"]["stop_status"] = stop.returncode
            if stop.returncode == 0:
                try:
                    data = _json_envelope(stop.stdout)
                    body = data.get("result") if isinstance(data.get("result"), dict) else data
                    session = body.get("session", {})
                    stopped_ok = body.get("stopped") is True and session.get("running") is False
                    record["steps"]["stop_response"] = body
                except Exception as error:
                    record["errors"].append(f"parse stop response: {error}")
            else:
                record["errors"].append(f"owned named session stop failed status={stop.returncode}")
            if stopped_ok:
                self.sessions("cleanup-sessions-after-stop", allow_failure=True)
                self.copy_native_logs("after-stop")
                delete = self.run_command(
                    "cleanup-session-delete",
                    [self.herdr_bin, "session", "delete", self.session_name, "--json"],
                    allow_failure=True,
                    timeout=25,
                )
                record["steps"]["delete_status"] = delete.returncode
                if delete.returncode != 0:
                    record["errors"].append("owned named session delete failed")
                kill = self.tmux_command(
                    "cleanup-tmux-kill",
                    ["kill-session", "-t", self.tmux_session_id or self.tmux_session],
                    allow_failure=True,
                    timeout=10,
                )
                record["steps"]["tmux_kill_status"] = kill.returncode
                if kill.returncode != 0:
                    combined = (kill.stdout + kill.stderr).decode("utf-8", "replace")
                    if "can't find session" in combined.lower() or "no server running" in combined.lower():
                        record["steps"]["tmux_already_gone"] = True
                    else:
                        record["errors"].append(f"owned tmux session kill failed: {combined[:300]}")
                record["ok"] = (
                    not record["errors"]
                    and delete.returncode == 0
                    and (kill.returncode == 0 or record["steps"].get("tmux_already_gone"))
                    and viewer_gone
                )
            else:
                record["ok"] = False
                record["remaining_resources"] = {
                    "session": self.session_name,
                    "tmux_socket": self.tmux_socket,
                    "tmux_session_id": self.tmux_session_id,
                    "viewer_tmux_socket": self.viewer_tmux_socket,
                    "viewer_tmux_session_id": self.viewer_session_id,
                    "socket": self.socket_path,
                    "private_root": str(self.private),
                }
        else:
            record["ok"] = viewer_gone
        if record["ok"]:
            try:
                import shutil
                shutil.rmtree(self.private)
                record["steps"]["private_runtime_removed"] = not self.private.exists()
            except Exception as error:
                record["ok"] = False
                record["errors"].append(f"private runtime cleanup: {error}")
        self.cleanup_result = record
        try:
            self.save("cleanup.json", json.dumps(record, indent=2, default=str) + "\n")
        except FileExistsError:
            pass
        self.log(f"cleanup end ok={record['ok']} errors={record['errors']}")
        return record
