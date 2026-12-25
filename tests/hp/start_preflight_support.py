"""START-PREFLIGHT support: unusable launch prerequisites reject before effects.

Real owned original-Herdr-TUI session, clean Neovim Terminal-mode origin,
controlled offline caller-PATH pi fixture, one live detached run A as baseline,
and four representative failed-prerequisite shell requests. No product code is
mocked or instrumented.
"""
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

from tests.hp.mode_print_support import ModePrintRuntime
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _all_stat_rows,
    _live_process,
    _proc_cmdline,
    _process_stat,
    strip_ansi,
)


class StartPreflightRuntime(ModePrintRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.preflight_dir = self.private / "start-preflight"
        self.preflight_dir.mkdir(mode=0o700)
        self.missing_agent = self.private / "no-such-agent"
        self.unusable_cwd = self.private / "unusable-cwd"
        self.unreachable_socket = self.private / "unreachable-herdr-server.sock"
        self._write_start_preflight_identity()

    def _write_start_preflight_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "start_preflight_support.py",
            self.repo / "tests" / "hp" / "test_start_preflight.py",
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
            "start-preflight-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "start_preflight_files_sha256": extra,
                    "scenario": "START-PREFLIGHT",
                },
                indent=2,
            )
            + "\n",
        )

    def _read_sessions_entry(self, label: str) -> dict[str, Any]:
        entry, result = self.sessions(label, allow_failure=False)
        if not isinstance(entry, dict):
            raise SetupError(f"owned named session entry missing: {result.stdout!r} {result.stderr!r}")
        return entry

    def server_identity(self, label: str) -> dict[str, Any]:
        assert self.socket_path is not None
        stat_result = os.stat(self.socket_path)
        inodes: list[str] = []
        for line in Path("/proc/net/unix").read_text(encoding="utf-8").splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 8 and fields[-1] == self.socket_path:
                inodes.append(fields[6])
        pids: set[int] = set()
        for inode in inodes:
            needle = f"socket:[{inode}]"
            for proc in Path("/proc").iterdir():
                if not proc.name.isdigit():
                    continue
                fd_dir = proc / "fd"
                try:
                    entries = list(fd_dir.iterdir())
                except OSError:
                    continue
                for fd in entries:
                    try:
                        if os.readlink(fd) == needle:
                            pids.add(int(proc.name))
                            break
                    except OSError:
                        continue
        processes: list[dict[str, Any]] = []
        for pid in sorted(pids):
            stat = _process_stat(pid)
            if not stat:
                continue
            processes.append(
                {
                    "pid": pid,
                    "start": stat["start"],
                    "ppid": stat["ppid"],
                    "cmdline": _proc_cmdline(pid),
                }
            )
        info = {
            "label": label,
            "time": time.time(),
            "socket_path": self.socket_path,
            "socket_realpath": os.path.realpath(self.socket_path),
            "socket_dev": stat_result.st_dev,
            "socket_ino": stat_result.st_ino,
            "unix_listen_inodes": sorted(inodes),
            "server_processes": processes,
        }
        self.save(
            f"start-preflight-{label}-server-identity.json",
            json.dumps(info, indent=2, default=str) + "\n",
        )
        if not inodes or not processes:
            raise SetupError(f"owned server PID/socket identity not established: {info}")
        return info

    def session_baseline(self, label: str) -> dict[str, Any]:
        entry = self._read_sessions_entry(f"sp-{label}-session-entry")
        info = {
            "name": entry.get("name"),
            "running": entry.get("running"),
            "socket_path": entry.get("socket_path"),
            "session_dir": entry.get("session_dir"),
        }
        self.save(
            f"start-preflight-{label}-session-entry.json",
            json.dumps(info, indent=2, default=str) + "\n",
        )
        return info

    def capture_full_observation(self, label: str, origin: Origin, state: dict[str, Any]) -> dict[str, Any]:
        base = super().capture_observation(label, origin, state)
        extra = {
            "server_identity": self.server_identity(f"sp-{label}"),
            "owned_session": self.session_baseline(label),
            "absent_socket_path": str(self.unreachable_socket),
            "absent_socket_absent": not self.unreachable_socket.exists(),
            "time": time.time(),
        }
        base.update(extra)
        self.save(
            f"start-preflight-{label}-observation.json",
            json.dumps(base, indent=2, default=str) + "\n",
        )
        return base

    def prepare_baseline(self, origin: Origin) -> tuple[dict[str, Any], dict[str, Any]]:
        self.assert_no_hp_state()
        self.submit_hp(origin)
        state = self.wait_for_hp_state()
        record = self.wait_fixture_record()
        self.observe_actual_invocation(origin, record)
        P = state["run"]["pane_id"]
        C = origin.pane_id
        ready_marker = f"CLIPI_READY:{self.token}:PID={record['pid']}:START={record['start']}"
        self.wait_marker_everywhere(P, C, ready_marker, "a-ready")
        self.detach_first_client(origin, state)
        deadline = Deadline(self.MAX_WAIT)
        last = None
        while deadline.remaining() > 0:
            last = super().capture_observation("baseline-precheck", origin, state)
            processes = last["owned_hp_processes"]
            if (
                last["a_child_live"]
                and last["a_supervisor_live"]
                and not last["a_controller_present"]
                and len(last["fixture_records"]) == 1
                and any("_helper" in " ".join(item["cmdline"]) for item in processes)
                and any("_supervise" in " ".join(item["cmdline"]) for item in processes)
                and not last["decoy_invoked"]
                and not last["sentinel_exists"]
            ):
                baseline = self.capture_full_observation("baseline", origin, state)
                self.save(
                    "stage1-baseline.json",
                    json.dumps(
                        {
                            "origin": {
                                "workspace_id": origin.workspace_id,
                                "tab_id": origin.tab_id,
                                "pane_id": origin.pane_id,
                                "terminal_id": origin.terminal_id,
                                "label": origin.label,
                            },
                            "run": state["run"],
                            "ready": state["ready"],
                            "fixture_record": record,
                            "checks": {
                                "a_child_live": baseline["a_child_live"],
                                "a_supervisor_live": baseline["a_supervisor_live"],
                                "a_controller_absent": not baseline["a_controller_present"],
                                "one_fixture_record": len(baseline["fixture_records"]) == 1,
                                "decoy_absent": not baseline["decoy_invoked"],
                                "sentinel_absent": not baseline["sentinel_exists"],
                                "owned_server_process_count": len(baseline["server_identity"]["server_processes"]),
                            },
                        },
                        indent=2,
                        default=str,
                    )
                    + "\n",
                )
                return state, baseline
            deadline.sleep(0.5)
        raise SetupError("baseline live detached A/helper/supervisor not established: " + json.dumps(last, indent=2, default=str))

    @staticmethod
    def _marker(label: str) -> str:
        return f"__HP_STARTPREFLIGHT_{label.upper()}_RC="

    def wait_request_return(
        self,
        origin: Origin,
        label: str,
        stderr_path: Path,
        status_path: Path,
        probe_path: Path,
    ) -> dict[str, Any]:
        marker = self._marker(label)
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_pane = ""
        last_outer = ""
        while deadline.remaining() > 0:
            index += 1
            _, last_pane = self.pane_read(
                f"sp-{label}-wait-{index:02}-pane", origin.pane_id
            )
            outer_result = self.tmux_capture(
                f"sp-{label}-wait-{index:02}-outer", allow_failure=True
            )
            last_outer = outer_result.stdout.decode("utf-8", "replace")
            npane = self.normalized(last_pane)
            nouter = self.normalized(last_outer)
            m_pane = re.search(re.escape(marker) + r"(-?\d+)__", npane)
            m_outer = re.search(re.escape(marker) + r"(-?\d+)__", nouter)
            files_ready = (
                stderr_path.is_file()
                and status_path.is_file()
                and status_path.stat().st_size > 0
                and probe_path.is_file()
                and probe_path.stat().st_size > 0
            )
            self.log(
                f"start-preflight {label} wait index={index} marker_pane={bool(m_pane)} "
                f"marker_outer={bool(m_outer)} files_ready={files_ready}"
            )
            if m_pane and m_outer and files_ready:
                status_text = status_path.read_text(encoding="utf-8", errors="replace").strip()
                try:
                    status = int(status_text)
                except ValueError as error:
                    raise SetupError(f"invalid status witness for {label}: {status_text!r}") from error
                stderr_bytes = stderr_path.read_bytes()
                self.save(f"start-preflight-{label}.stderr", stderr_bytes)
                self.save(f"start-preflight-{label}.status.txt", status_text + "\n")
                probe_text = probe_path.read_text(encoding="utf-8", errors="replace").strip()
                self.save(f"start-preflight-{label}.probe.txt", probe_text + "\n")
                self.save(f"start-preflight-{label}-return-pane.txt", last_pane)
                self.save(f"start-preflight-{label}-return-outer.txt", last_outer)
                result = {
                    "label": label,
                    "marker": marker,
                    "marker_rc_pane": int(m_pane.group(1)),
                    "marker_rc_outer": int(m_outer.group(1)),
                    "status": status,
                    "stderr_text": stderr_bytes.decode("utf-8", "replace"),
                    "stderr_sha256": hashlib.sha256(stderr_bytes).hexdigest(),
                    "probe_text": probe_text,
                    "pane_text": last_pane,
                    "outer": last_outer,
                    "marker_pane": True,
                    "marker_outer": True,
                }
                self.save(
                    f"start-preflight-{label}-return.json",
                    json.dumps(result, indent=2, default=str) + "\n",
                )
                return result
            deadline.sleep(0.5)
        self.save(f"start-preflight-{label}-timeout-pane.txt", last_pane)
        self.save(f"start-preflight-{label}-timeout-outer.txt", last_outer)
        raise SetupError(f"START-PREFLIGHT {label} completion did not establish within 30s")

    def _request_command(self, kind: str, label: str) -> tuple[str, dict[str, Any]]:
        hp = shlex.quote(self.hp_bin)
        stderr_path = self.preflight_dir / f"{label}.stderr"
        status_path = self.preflight_dir / f"{label}.status"
        probe_path = self.preflight_dir / f"{label}.probe"
        marker = self._marker(label)
        suffix = (
            f"; rc=$?; cat {shlex.quote(str(stderr_path))} >&2; "
            f"printf '%s\\n' \"$rc\" > {shlex.quote(str(status_path))}; "
            f"printf '{marker}%s__\\n' \"$rc\""
        )
        info: dict[str, Any] = {
            "kind": kind,
            "label": label,
            "stderr_path": str(stderr_path),
            "status_path": str(status_path),
            "probe_path": str(probe_path),
            "marker": marker,
        }
        if kind == "missing-exe":
            self.unusable_cwd.mkdir(mode=0o700, exist_ok=True)
            request = f"{hp} run {shlex.quote(str(self.missing_agent))} --model fixture/missing-model"
            probe = (
                f"if [ ! -e {shlex.quote(str(self.missing_agent))} ] && "
                f"[ -x {shlex.quote(str(self.fixture_pi))} ]; then "
                f"printf 'missing-exe\\n' > {shlex.quote(str(probe_path))}; "
                f"else printf 'unexpected\\n' > {shlex.quote(str(probe_path))}; fi; "
            )
            command = f"{probe}{request} 2> {shlex.quote(str(stderr_path))}{suffix}"
            info.update({"request": request, "expected_probe": "missing-exe"})
        elif kind == "unusable-cwd":
            self.unusable_cwd.mkdir(mode=0o700, exist_ok=True)
            probe = (
                f"if [ ! -d \"$PWD\" ]; then printf 'cwd-not-directory\\n' > {shlex.quote(str(probe_path))}; "
                f"else printf 'cwd-still-present\\n' > {shlex.quote(str(probe_path))}; fi; "
            )
            request = f"{hp} --model fixture/cwd-model"
            inner = (
                f"cd {shlex.quote(str(self.unusable_cwd))} && "
                f"rmdir {shlex.quote(str(self.unusable_cwd))} && {probe}"
                f"{request} 2> {shlex.quote(str(stderr_path))}{suffix}; "
                f"cd {shlex.quote(str(self.cwd))}"
            )
            command = f"( {inner} )"
            info.update({"request": request, "expected_probe": "cwd-not-directory", "bad_cwd": str(self.unusable_cwd)})
        elif kind == "missing-context":
            request = f"{hp} --model fixture/context-model"
            probe = (
                f"if env -u HERDR_ENV -u HERDR_PANE_ID sh -c "
                f"'test -z \"${{HERDR_ENV+x}}\" && test -z \"${{HERDR_PANE_ID+x}}\"'; then "
                f"printf 'missing-context\\n' > {shlex.quote(str(probe_path))}; "
                f"else printf 'context-present\\n' > {shlex.quote(str(probe_path))}; fi; "
            )
            command = (
                f"{probe}env -u HERDR_ENV -u HERDR_PANE_ID {shlex.quote(self.hp_bin)} "
                f"--model fixture/context-model 2> {shlex.quote(str(stderr_path))}{suffix}"
            )
            info.update({"request": request, "expected_probe": "missing-context"})
        elif kind == "absent-socket":
            if self.unreachable_socket.exists():
                raise SetupError("unreachable socket path unexpectedly exists before request")
            request = f"HERDR_SOCKET_PATH={shlex.quote(str(self.unreachable_socket))} {hp} --model fixture/socket-model"
            probe = (
                f"if [ ! -e {shlex.quote(str(self.unreachable_socket))} ]; then "
                f"printf 'absent-socket\\n' > {shlex.quote(str(probe_path))}; "
                f"else printf 'socket-present\\n' > {shlex.quote(str(probe_path))}; fi; "
            )
            command = (
                f"{probe}HERDR_SOCKET_PATH={shlex.quote(str(self.unreachable_socket))} "
                f"{shlex.quote(self.hp_bin)} --model fixture/socket-model "
                f"2> {shlex.quote(str(stderr_path))}{suffix}"
            )
            info.update(
                {
                    "request": request,
                    "expected_probe": "absent-socket",
                    "unreachable_socket": str(self.unreachable_socket),
                }
            )
        else:
            raise SetupError(f"unknown START-PREFLIGHT request kind: {kind}")
        info["command"] = command
        return command, info

    @staticmethod
    def diagnostic_for(kind: str, text: str) -> bool:
        lowered = text.lower()
        if kind == "missing-exe":
            return "hp:" in lowered and "agent executable unavailable" in lowered
        if kind == "unusable-cwd":
            return "hp:" in lowered and (
                "caller working directory is unusable" in lowered or "operation failed" in lowered
            )
        if kind == "missing-context":
            return "hp:" in lowered and "herdr" in lowered and (
                "must run inside" in lowered or "managed pane" in lowered
            )
        if kind == "absent-socket":
            return "hp:" in lowered and "herdr" in lowered and (
                "cannot connect" in lowered or "selected running herdr server" in lowered
            )
        return False

    def invoke_preflight_request(
        self,
        origin: Origin,
        state: dict[str, Any],
        baseline: dict[str, Any],
        kind: str,
        label: str,
    ) -> dict[str, Any]:
        command, info = self._request_command(kind, label)
        info["time"] = time.time()
        self.save(f"start-preflight-{label}-submitted-command.txt", command + "\n")
        self.save(f"start-preflight-{label}-request.json", json.dumps(info, indent=2, default=str) + "\n")
        self.submit_line(origin, command, f"sp-{label}")
        returned = self.wait_request_return(
            origin,
            label,
            Path(info["stderr_path"]),
            Path(info["status_path"]),
            Path(info["probe_path"]),
        )
        post1 = self.capture_full_observation(f"{label}-post1", origin, state)
        time.sleep(1.2)
        post2 = self.capture_full_observation(f"{label}-post2", origin, state)
        diagnostic = returned["stderr_text"]
        pane_diag = self.diagnostic_for(kind, self.normalized(returned["pane_text"]))
        outer_diag = self.diagnostic_for(kind, self.normalized(returned["outer"]))
        checks = {
            "precondition_probe": returned["probe_text"] == info["expected_probe"],
            "hp_diagnostic_stderr": self.diagnostic_for(kind, diagnostic),
            "hp_diagnostic_pane": pane_diag,
            "hp_diagnostic_outer": outer_diag,
            "nonzero_status": returned["status"] != 0,
            "marker_rc_matches_status": (
                returned["marker_rc_pane"] == returned["status"]
                and returned["marker_rc_outer"] == returned["status"]
            ),
            "shell_return_markers_pane_outer": bool(
                returned["marker_pane"] and returned["marker_outer"]
            ),
            "public_post1_preserved": post1["public_projection"] == baseline["public_projection"],
            "public_post2_preserved": post2["public_projection"] == baseline["public_projection"],
            "stable_private_post1_preserved": post1["stable_private"] == baseline["stable_private"],
            "stable_private_post2_preserved": post2["stable_private"] == baseline["stable_private"],
            "hp_processes_post1_preserved": post1["owned_hp_processes"] == baseline["owned_hp_processes"],
            "hp_processes_post2_preserved": post2["owned_hp_processes"] == baseline["owned_hp_processes"],
            "fixture_records_post1_preserved": post1["fixture_records"] == baseline["fixture_records"],
            "fixture_records_post2_preserved": post2["fixture_records"] == baseline["fixture_records"],
            "a_child_live_post1": post1["a_child_live"] is True,
            "a_child_live_post2": post2["a_child_live"] is True,
            "a_supervisor_live_post1": post1["a_supervisor_live"] is True,
            "a_supervisor_live_post2": post2["a_supervisor_live"] is True,
            "a_controller_still_absent_post1": post1["a_controller_present"] is False,
            "a_controller_still_absent_post2": post2["a_controller_present"] is False,
            "decoy_not_invoked": not post1["decoy_invoked"] and not post2["decoy_invoked"],
            "sentinel_absent": not post1["sentinel_exists"] and not post2["sentinel_exists"],
            "server_identity_post1_preserved": (
                post1["server_identity"]["socket_dev"] == baseline["server_identity"]["socket_dev"]
                and post1["server_identity"]["socket_ino"] == baseline["server_identity"]["socket_ino"]
                and post1["server_identity"]["server_processes"] == baseline["server_identity"]["server_processes"]
            ),
            "server_identity_post2_preserved": (
                post2["server_identity"]["socket_dev"] == baseline["server_identity"]["socket_dev"]
                and post2["server_identity"]["socket_ino"] == baseline["server_identity"]["socket_ino"]
                and post2["server_identity"]["server_processes"] == baseline["server_identity"]["server_processes"]
            ),
            "owned_session_post1_preserved": post1["owned_session"] == baseline["owned_session"],
            "owned_session_post2_preserved": post2["owned_session"] == baseline["owned_session"],
            "absent_socket_absent_post1": post1["absent_socket_absent"] is True,
            "absent_socket_absent_post2": post2["absent_socket_absent"] is True,
            "baseline_had_one_fixture_record": len(baseline["fixture_records"]) == 1,
        }
        result = {
            "kind": kind,
            "label": label,
            "request": info["request"],
            "command": command,
            "probe_text": returned["probe_text"],
            "status": returned["status"],
            "diagnostic_stderr": returned["stderr_text"].strip(),
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save(
            f"start-preflight-{label}-outcome.json",
            json.dumps(result, indent=2, default=str) + "\n",
        )
        return result
