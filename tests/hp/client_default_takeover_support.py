"""CLIENT-DEFAULT-TAKEOVER real integration support.

Uses a real owned original-Herdr-TUI session, real clean Neovim Terminal-mode
old client context, and a real sibling ordinary-shell pane in the same origin
tab for the new ordinary `hp attach` client.  The controlled external `pi`
fixture records PID/kernel-start, actual input, and actual agent PTY size; it
does not simulate controller transfer or product behavior.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shlex
import stat
import struct
import subprocess
import termios
import time
from pathlib import Path
from typing import Any

from tests.hp.env_attach_support import EnvAttachRuntimeMixin
from tests.hp.launch_repeat_support import LaunchRepeatRuntime
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _all_stat_rows,
    _json_envelope,
    _live_process,
    _pane_from,
    _process_record,
    _process_stat,
    _process_subtree,
    _result,
    _sgr_style,
    _snapshot_from,
    _tab_from,
    strip_ansi,
)

TAKEOVER_FIXTURE_SCRIPT = r'''#!/usr/bin/python3
import hashlib, json, os, pathlib, secrets, sys, threading, time
pid = os.getpid()
tail = pathlib.Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].split()
start = tail[19]
instance_nonce = secrets.token_hex(10)
record_dir = pathlib.Path(os.environ["CLIPI_FIXTURE_RECORD_DIR"])
token = pathlib.Path(os.environ["CLIPI_FIXTURE_TOKEN_FILE"]).read_text().strip()
keys = ["ENVATTACH_PROXY", "ENVATTACH_CUSTOM", "ENVATTACH_DUMMY"]
def env_snapshot():
    out = {}
    for key in keys:
        present = key in os.environ
        value = os.environ.get(key)
        out[key] = {"present": present, "sha256": hashlib.sha256(value.encode()).hexdigest() if present else None}
    return out
def terminal_observation():
    try:
        t = os.get_terminal_size(0)
        return {"ok": True, "rows": int(t.lines), "cols": int(t.columns),
                "lines": int(t.lines), "columns": int(t.columns)}
    except Exception as error:
        return {"ok": False, "error": str(error), "rows": None, "cols": None}
def write_private(name, obj):
    tmp = record_dir / ("." + name + "-" + secrets.token_hex(4))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(json.dumps(obj) + "\n")
    os.replace(tmp, record_dir / name)
size_now = terminal_observation()
startup = {"pid": pid, "start": start, "nonce": instance_nonce,
           "argv": sys.argv, "cwd": os.getcwd(), "script": sys.argv[0],
           "stdin_isatty": os.isatty(0), "stdout_isatty": os.isatty(1),
           "stderr_isatty": os.isatty(2), "size": size_now,
           "env_values": {key: os.environ.get(key) if key in os.environ else None for key in keys},
           "env_present": {key: (key in os.environ) for key in keys}}
write_private(f"startup-{pid}-{instance_nonce}.json", startup)
write_private(f"size-{pid}-{instance_nonce}.json",
              {"pid": pid, "start": start, "nonce": instance_nonce,
               "reason": "startup", "time": time.time(), **size_now})
last = [size_now]
def watch_size():
    while True:
        time.sleep(0.1)
        now = terminal_observation()
        old = last[0]
        if (now.get("ok"), now.get("rows"), now.get("cols")) != (old.get("ok"), old.get("rows"), old.get("cols")):
            last[0] = now
            try:
                write_private(f"size-{pid}-{instance_nonce}.json",
                              {"pid": pid, "start": start, "nonce": instance_nonce,
                               "reason": "change", "time": time.time(), **now})
            except OSError:
                pass
threading.Thread(target=watch_size, daemon=True).start()
print(f"CLIENT_TAKEOVER_READY:{token}:{instance_nonce}:PID={pid}:START={start}", flush=True)
count = 0
for line in sys.stdin:
    value = line.rstrip("\r\n")
    if not value:
        continue
    count += 1
    size = terminal_observation()
    write_private(f"input-{pid}-{instance_nonce}-{count:04d}.json",
                  {"pid": pid, "start": start, "nonce": instance_nonce,
                   "index": count, "line": value, "time": time.time(), **size})
    print(f"CLIENT_TAKEOVER_ECHO:{token}:{instance_nonce}:PID={pid}:START={start}:{value}", flush=True)
'''


class ClientDefaultTakeoverRuntimeMixin(EnvAttachRuntimeMixin):
    def _init_client_default_takeover(self) -> None:
        self._init_env_attach()
        self.argsv = []
        self.fixture_pi.write_text(TAKEOVER_FIXTURE_SCRIPT, encoding="utf-8")
        self.fixture_pi.chmod(0o755)
        self.fixture_source = TAKEOVER_FIXTURE_SCRIPT
        self.old_tty_probe = self.private / "old-client-tty.txt"
        self.new_tty_probe = self.private / "new-client-tty.txt"
        self.setup_old_tty: dict[str, int] | None = None
        self.setup_new_tty: dict[str, int] | None = None
        self.old_tty: dict[str, int] | None = None
        self.new_tty: dict[str, int] | None = None
        self.new_origin: Origin | None = None
        self.new_shell_pid: int | None = None
        self.new_shell_start: str | None = None
        self.old_tree: list[dict[str, Any]] = []
        self.old_raw: dict[str, Any] | None = None
        self.old_state: dict[str, Any] | None = None
        self.old_controller: dict[str, Any] | None = None
        self._write_client_default_takeover_identity()

    def _write_client_default_takeover_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "client_default_takeover_support.py",
            self.repo / "tests" / "hp" / "test_client_default_takeover.py",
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
            "client-default-takeover-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "client_default_takeover_files_sha256": extra,
                    "scenario": "CLIENT-DEFAULT-TAKEOVER",
                },
                indent=2,
            ) + "\n",
        )

    def build_hp_command(self) -> str:
        # Bare candidate invocation with the controlled fixture resolved as pi.
        # Do not redirect stderr: the displaced old client's notice is rendered
        # by its local terminal in the old client context.
        self.save("intended-argv.json", json.dumps([], indent=2) + "\n")
        return shlex.join([self.hp_bin])

    def _pane_get(self, label: str, pane_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["pane", "get", pane_id], allow_failure=False)
        return _pane_from(_json_envelope(result.stdout))

    def _tab_get(self, label: str, tab_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["tab", "get", tab_id], allow_failure=False)
        return _tab_from(_json_envelope(result.stdout))

    def split_sibling_client_pane(self, origin: Origin) -> Origin:
        split = self.session_command(
            "new-client-split",
            [
                "pane", "split", origin.pane_id,
                "--direction", "down", "--ratio", "0.35",
                "--cwd", str(self.cwd), "--no-focus",
            ],
            allow_failure=False,
        )
        body = _result(_json_envelope(split.stdout))
        pane = body.get("pane")
        if isinstance(pane, str):
            pane_id = pane
            pane_info = self._pane_get("new-client-pane-get", pane_id)
        elif isinstance(pane, dict):
            pane_id = pane.get("pane_id")
            if not pane_id:
                raise SetupError(f"pane split response missing pane_id: {split.stdout!r}")
            pane_info = self._pane_get("new-client-pane-get", pane_id)
        else:
            raise SetupError(f"pane split response missing pane: {split.stdout!r}")
        if pane_info.get("tab_id") != origin.tab_id or pane_info.get("workspace_id") != origin.workspace_id:
            raise SetupError("sibling client pane is not in the originating tab/workspace")
        if pane_info.get("pane_id") == origin.pane_id or pane_info.get("terminal_id") == origin.terminal_id:
            raise SetupError("sibling client pane does not have distinct pane/terminal identity")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        shell_pid = None
        shell_start = None
        while deadline.remaining() > 0:
            index += 1
            info = self._process_info(f"new-client-shell-{index:02}", pane_id)
            shell_pid = info.get("shell_pid")
            if shell_pid and _live_process(shell_pid):
                stat = _process_stat(shell_pid)
                if stat:
                    shell_start = stat["start"]
                    break
            deadline.sleep(0.25)
        if not shell_pid or not shell_start:
            raise SetupError("sibling ordinary shell process was not established")
        self.new_shell_pid = int(shell_pid)
        self.new_shell_start = str(shell_start)
        new_origin = Origin(
            workspace_id=origin.workspace_id,
            workspace_label=origin.workspace_label,
            tab_id=origin.tab_id,
            label=origin.label,
            pane_id=pane_id,
            terminal_id=pane_info["terminal_id"],
        )
        self.new_origin = new_origin
        self.save(
            "stage1-two-client-contexts.json",
            json.dumps(
                {
                    "old_pane_id": origin.pane_id,
                    "old_terminal_id": origin.terminal_id,
                    "new_pane_id": pane_id,
                    "new_terminal_id": new_origin.terminal_id,
                    "both_tab_id": origin.tab_id,
                    "workspace_id": origin.workspace_id,
                    "new_shell_pid": self.new_shell_pid,
                    "new_shell_start": self.new_shell_start,
                    "distinct_pane": pane_id != origin.pane_id,
                    "distinct_terminal": new_origin.terminal_id != origin.terminal_id,
                },
                indent=2,
                default=str,
            ) + "\n",
        )
        self.log(
            f"two client contexts old={origin.pane_id}/{origin.terminal_id} "
            f"new={pane_id}/{new_origin.terminal_id} tab={origin.tab_id}"
        )
        return new_origin

    def _probe_tty_size(self, view: Origin, probe_file: Path, label: str) -> dict[str, int]:
        if probe_file.exists():
            probe_file.unlink()
        command = (
            "/usr/bin/python3 -c 'import os; t=os.get_terminal_size(0); print(t.lines, t.columns)' "
            f"> {shlex.quote(str(probe_file))}"
        )
        self.submit_line(view, command, f"{label}-tty-probe")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            if probe_file.is_file():
                text = probe_file.read_text(encoding="utf-8", errors="replace").strip()
                if text:
                    parts = text.split()
                    if len(parts) >= 2:
                        try:
                            rows, cols = int(parts[0]), int(parts[1])
                        except ValueError:
                            rows = cols = 0
                        if rows > 0 and cols > 0:
                            info = {"rows": rows, "cols": cols}
                            self.save(f"{label}-tty-size.json", json.dumps(info, indent=2) + "\n")
                            self.log(f"{label} tty size rows={rows} cols={cols}")
                            return info
            deadline.sleep(0.25)
        raise SetupError(f"{label} real TTY size probe did not settle")

    def prepare_new_client_shell(self, new_origin: Origin) -> dict[str, Any]:
        probe = self.private / "new-client-shell-probe.txt"
        if probe.exists():
            probe.unlink()
        command = (
            f". {shlex.quote(str(self.e1_file))} && "
            f"{{ command -v pi; pwd; }} > {shlex.quote(str(probe))}"
        )
        self.submit_line(new_origin, command, "new-client-shell-probe")
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            if probe.is_file():
                lines = probe.read_text(encoding="utf-8", errors="replace").splitlines()
                if len(lines) >= 2 and lines[0].strip() and lines[1].strip():
                    info = {
                        "resolved_pi": lines[0].strip(),
                        "expected_pi": str(self.fixture_pi),
                        "cwd": lines[1].strip(),
                        "expected_cwd": str(self.cwd),
                        "decoy_invoked": self.decoy_invoked.exists(),
                        "sentinel_exists": self.sentinel.exists(),
                        "matched": (
                            lines[0].strip() == str(self.fixture_pi)
                            and Path(lines[1].strip()).resolve() == self.cwd.resolve()
                            and not self.decoy_invoked.exists()
                            and not self.sentinel.exists()
                        ),
                    }
                    self.save("stage1-new-client-shell-probe.json", json.dumps(info, indent=2) + "\n")
                    if not info["matched"]:
                        raise SetupError("new client shell pi/cwd context not established: " + json.dumps(info))
                    return info
            deadline.sleep(0.25)
        raise SetupError("new client shell pi/cwd probe did not settle within 30s")

    def setup_old_and_new_tty_sizes(self, origin: Origin) -> dict[str, Any]:
        assert self.new_origin is not None
        self.prepare_new_client_shell(self.new_origin)
        self.setup_old_tty = self._probe_tty_size(origin, self.old_tty_probe, "old-client")
        self.setup_new_tty = self._probe_tty_size(self.new_origin, self.new_tty_probe, "new-client")
        distinct = self.setup_old_tty != self.setup_new_tty
        info = {
            "old_client_setup_tty": self.setup_old_tty,
            "new_client_setup_tty": self.setup_new_tty,
            "distinct_sizes": distinct,
            "role": "initial context distinguishability only; takeover geometry is read from the live client TTY",
        }
        self.save("stage1-client-tty-sizes.json", json.dumps(info, indent=2) + "\n")
        if not distinct:
            raise SetupError("old/new client TTY sizes were not distinguishable: " + json.dumps(info))
        return info

    def _read_live_client_tty(self, pid: int, expected_start: str, label: str) -> dict[str, Any]:
        """Passively read current geometry from the live hp client process stdin."""
        pid = int(pid)
        expected_start = str(expected_start)
        info: dict[str, Any] = {
            "label": label,
            "pid": pid,
            "expected_start": expected_start,
            "ok": False,
        }
        if not _live_process(pid, expected_start):
            info["error"] = "live client process not found with expected kernel start"
            return info
        try:
            target = os.readlink(f"/proc/{pid}/fd/0")
            info["stdin_target"] = target
            stat_result = os.stat(target)
            if not stat.S_ISCHR(stat_result.st_mode):
                info["error"] = "fd/0 target is not a character TTY"
                return info
            fd = os.open(target, os.O_RDONLY | os.O_NOCTTY)
            try:
                packed = fcntl.ioctl(fd, termios.TIOCGWINSZ, struct.pack("HHHH", 0, 0, 0, 0))
                rows, cols, _, _ = struct.unpack("HHHH", packed)
            finally:
                os.close(fd)
            info.update(
                {
                    "ok": rows > 0 and cols > 0,
                    "rows": int(rows),
                    "cols": int(cols),
                    "device": target,
                    "dev": stat_result.st_dev,
                    "ino": stat_result.st_ino,
                    "probe": "read-only /proc/<live hp pid>/fd/0 + TIOCGWINSZ; no writes/ioctl-resize",
                }
            )
            if not info["ok"]:
                info["error"] = "TIOCGWINSZ returned nonpositive dimensions"
        except Exception as error:
            info["error"] = f"{type(error).__name__}: {error}"
        return info

    def sample_live_client_tty(self, pid: int, expected_start: str, label: str) -> dict[str, Any]:
        info = self._read_live_client_tty(pid, expected_start, label)
        self.save(f"{label}-live-tty.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def _latest_fixture_size(self, raw: dict[str, Any]) -> dict[str, Any] | None:
        pid = int(raw["pid"])
        start = str(raw["start"])
        nonce = str(raw["nonce"])
        path = self._size_file(pid, nonce)
        if not path.is_file():
            return None
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(record, dict):
            return None
        if record.get("pid") != pid or str(record.get("start")) != start or record.get("nonce") != nonce:
            return None
        return record

    def wait_live_geometry_agreement(
        self, raw: dict[str, Any], pid: int, expected_start: str, label: str, stable_seconds: float = 1.0
    ) -> dict[str, Any]:
        """Require exact live-client TTY and fixture PTY geometry over a completed window."""
        deadline = Deadline(self.MAX_WAIT)
        stable_since: float | None = None
        samples: list[dict[str, Any]] = []
        saw_valid_live = False
        last: dict[str, Any] | None = None
        index = 0
        while deadline.remaining() > 0:
            index += 1
            now = time.monotonic()
            live = self._read_live_client_tty(pid, expected_start, label)
            if live.get("ok"):
                saw_valid_live = True
            fixture = self._latest_fixture_size(raw)
            agree = bool(
                live.get("ok")
                and fixture
                and fixture.get("rows") == live.get("rows")
                and fixture.get("cols") == live.get("cols")
            )
            last = {"live": live, "fixture": fixture, "agree": agree}
            if agree:
                if stable_since is None:
                    stable_since = now
                if now - stable_since >= stable_seconds:
                    live_final = self._read_live_client_tty(pid, expected_start, label)
                    fixture_final = self._latest_fixture_size(raw)
                    final_agree = bool(
                        live_final.get("ok")
                        and fixture_final
                        and fixture_final.get("rows") == live_final.get("rows")
                        and fixture_final.get("cols") == live_final.get("cols")
                        and live_final.get("rows") == live.get("rows")
                        and live_final.get("cols") == live.get("cols")
                    )
                    samples.append(
                        {
                            "time": time.time(),
                            "monotonic": now,
                            "live": live_final,
                            "fixture": fixture_final,
                            "agree": final_agree,
                        }
                    )
                    if final_agree:
                        info = {
                            "label": label,
                            "matched": True,
                            "live_client_tty": live_final,
                            "fixture_size": fixture_final,
                            "stable_window_seconds": now - stable_since,
                            "stable_required_seconds": stable_seconds,
                            "samples": samples[-80:],
                            "poll_count": index,
                        }
                        self.save(f"{label}-live-geometry.json", json.dumps(info, indent=2, default=str) + "\n")
                        self.log(
                            f"{label} live geometry matched rows={live_final.get('rows')} "
                            f"cols={live_final.get('cols')} stable={now - stable_since:.3f}s"
                        )
                        return info
                    stable_since = None
            else:
                stable_since = None
            samples.append({"time": time.time(), "monotonic": now, **last})
            if len(samples) > 160:
                samples = samples[-160:]
            self.log(
                f"{label}-live-geometry wait index={index} live={live.get('rows')}x{live.get('cols')} "
                f"fixture={None if not fixture else str(fixture.get('rows')) + 'x' + str(fixture.get('cols'))} agree={agree}"
            )
            deadline.sleep(0.2)
        info = {
            "label": label,
            "matched": False,
            "live_client_tty": last.get("live") if last else None,
            "fixture_size": last.get("fixture") if last else None,
            "stable_required_seconds": stable_seconds,
            "samples": samples[-80:],
            "poll_count": index,
        }
        self.save(f"{label}-live-geometry-timeout.json", json.dumps(info, indent=2, default=str) + "\n")
        if not saw_valid_live:
            raise SetupError(f"{label}: live-client TTY geometry unavailable: {info}")
        raise AssertionError(f"{label}: live client/fixture PTY exact geometry agreement did not complete: {info}")

    def verify_input_geometry(
        self,
        raw: dict[str, Any],
        record: dict[str, Any],
        pid: int,
        expected_start: str,
        before: dict[str, Any],
        after: dict[str, Any],
        label: str,
    ) -> dict[str, Any]:
        """Bind an input record's actual geometry to live client TTY readings around it."""
        latest_fixture = self._latest_fixture_size(raw)
        if after.get("ok"):
            agree_deadline = time.monotonic() + 3.0
            while time.monotonic() < agree_deadline:
                if (
                    latest_fixture
                    and latest_fixture.get("rows") == after.get("rows")
                    and latest_fixture.get("cols") == after.get("cols")
                ):
                    break
                time.sleep(0.1)
                latest_fixture = self._latest_fixture_size(raw)
        checks = {
            "record_pid_start_nonce": (
                record.get("pid") == int(raw["pid"])
                and str(record.get("start")) == str(raw["start"])
                and record.get("nonce") == raw["nonce"]
            ),
            "before_live_geometry_valid": bool(before.get("ok")),
            "after_live_geometry_valid": bool(after.get("ok")),
            "record_matches_after_live_tty": bool(
                after.get("ok")
                and record.get("rows") == after.get("rows")
                and record.get("cols") == after.get("cols")
            ),
            "latest_fixture_matches_after_live_tty": bool(
                after.get("ok")
                and latest_fixture
                and latest_fixture.get("rows") == after.get("rows")
                and latest_fixture.get("cols") == after.get("cols")
            ),
        }
        info = {
            "label": label,
            "checks": checks,
            "matched": all(checks.values()),
            "before_live_tty": before,
            "after_live_tty": after,
            "input_record": record,
            "latest_fixture_size": latest_fixture,
            "before_equals_record": bool(
                before.get("ok")
                and before.get("rows") == record.get("rows")
                and before.get("cols") == record.get("cols")
            ),
        }
        self.save(f"{label}-input-geometry.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise AssertionError(f"{label}: input geometry did not match the live client TTY: {info}")
        self.log(
            f"{label} input geometry matched rows={after.get('rows')} cols={after.get('cols')} "
            f"before_equals_record={info['before_equals_record']}"
        )
        return info

    def observe_old_startup(self, origin: Origin, raw: dict[str, Any]) -> dict[str, Any]:
        pid = int(raw["pid"])
        start = str(raw["start"])
        nonce = str(raw["nonce"])
        ready = self.hp_state.get("ready") or {}
        child = ready.get("child") or {}
        proc_live = _live_process(pid, start)
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = None
        try:
            cmdline_raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            cmdline_raw = b""
        cmdline = [part.decode("utf-8", "replace") for part in cmdline_raw.split(b"\0") if part]
        info = {
            "pid": pid,
            "start": start,
            "nonce": nonce,
            "proc_live": proc_live,
            "proc_cwd": cwd,
            "proc_cmdline": cmdline,
            "expected_cmdline": ["/usr/bin/python3", str(self.fixture_pi)],
            "record_argv": raw.get("argv"),
            "expected_record_argv": [str(self.fixture_pi)],
            "record_cwd": raw.get("cwd"),
            "record_tty": [raw.get("stdin_isatty"), raw.get("stdout_isatty"), raw.get("stderr_isatty")],
            "script": raw.get("script"),
            "startup_size": raw.get("size"),
            "hp_child": child,
            "hp_child_matches": child.get("pid") == pid and str(child.get("start")) == start,
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
            "origin_pane": origin.pane_id,
        }
        checks = [
            proc_live,
            cwd is not None and Path(cwd).resolve() == self.cwd.resolve(),
            cmdline == info["expected_cmdline"],
            raw.get("argv") == info["expected_record_argv"],
            Path(str(raw.get("cwd"))).resolve() == self.cwd.resolve(),
            raw.get("stdin_isatty") is True,
            raw.get("stdout_isatty") is True,
            raw.get("stderr_isatty") is True,
            raw.get("script") == str(self.fixture_pi),
            raw.get("nonce") == nonce and bool(nonce),
            info["hp_child_matches"],
            not info["decoy_invoked"],
            not info["sentinel_exists"],
        ]
        info["matched"] = all(checks)
        self.save("stage2-old-startup-invocation.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise SetupError("old controlled fixture startup identity not established: " + json.dumps(info, indent=2, default=str))
        return info

    def _size_file(self, pid: int, nonce: str) -> Path:
        return self.records / f"size-{pid}-{nonce}.json"

    def _input_files(self) -> list[Path]:
        return sorted(self.records.glob("input-*.json"))

    def wait_input_record(self, raw: dict[str, Any], index_expected: int, label: str) -> dict[str, Any]:
        pid = int(raw["pid"])
        start = str(raw["start"])
        nonce = str(raw["nonce"])
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            files = self._input_files()
            if len(files) >= index_expected:
                path = files[index_expected - 1]
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                except ValueError:
                    record = None
                if isinstance(record, dict):
                    checks = {
                        "pid": record.get("pid") == pid,
                        "start": str(record.get("start")) == start,
                        "nonce": record.get("nonce") == nonce,
                        "index": record.get("index") == index_expected,
                    }
                    if all(checks.values()):
                        self.save(f"{label}-input-record.json", json.dumps(record, indent=2) + "\n")
                        return record
            self.log(f"{label}-input wait index={index} count={len(files)}")
            deadline.sleep(0.25)
        raise AssertionError(f"{label}: controlled fixture input record {index_expected} not observed")

    def capture_old_process_tree(self) -> list[dict[str, Any]]:
        assert self.old_controller is not None
        proc = self.old_controller["process"]
        helper = self._read_json(self.store_path / "helper.json") if self.store_path else None
        helper_proc = helper.get("process") if isinstance(helper, dict) else None
        excluded = []
        rows = _all_stat_rows()
        tree = []
        for pid in _process_subtree(rows, int(proc["pid"])):
            record = _process_record(rows, pid)
            if not record:
                continue
            item = {"pid": record["pid"], "start": record["start"], "state": record["state"], "cmdline": record["cmdline"]}
            if (
                isinstance(helper_proc, dict)
                and record["pid"] == helper_proc.get("pid")
                and str(record["start"]) == str(helper_proc.get("start"))
            ):
                excluded.append({**item, "reason": "optional shared helper; not required to exit"})
                continue
            tree.append(item)
        self.old_tree = tree
        self.save("stage2-old-client-process-tree.json", json.dumps({"tracked": tree, "excluded_optional_helper": excluded}, indent=2, default=str) + "\n")
        return tree

    def wait_old_tree_gone(self) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            still = [item for item in self.old_tree if _live_process(int(item["pid"]), str(item["start"]))]
            if not still:
                info = {"old_tree_absent": True, "old_tree_size": len(self.old_tree), "still_live": []}
                self.save("stage4-old-client-gone.json", json.dumps(info, indent=2) + "\n")
                return info
            self.log(f"old-tree wait index={index} still={[x['pid'] for x in still]}")
            deadline.sleep(0.25)
        info = {"old_tree_absent": False, "still_live": still}
        self.save("stage4-old-client-still-live.json", json.dumps(info, indent=2, default=str) + "\n")
        raise AssertionError(f"old hp client/control process tree remained live after takeover: {info}")

    def wait_takeover_controller(self, state: dict[str, Any]) -> dict[str, Any]:
        assert self.old_controller is not None and self.new_origin is not None
        old_proc = self.old_controller["process"]
        path = state["path"] / "controller.json"
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = None
        while deadline.remaining() > 0:
            index += 1
            current = self._read_json(path)
            last = current
            live = False
            new_identity = False
            host_new = False
            if isinstance(current, dict) and isinstance(current.get("process"), dict):
                proc = current["process"]
                live = _live_process(proc.get("pid"), proc.get("start"))
                new_identity = (
                    proc.get("pid") != old_proc.get("pid")
                    or str(proc.get("start")) != str(old_proc.get("start"))
                )
                host_new = (
                    current.get("pane_id") == self.new_origin.pane_id
                    and current.get("terminal_id") == self.new_origin.terminal_id
                )
            self.log(
                f"takeover-controller wait index={index} present={bool(current)} live={live} "
                f"new={new_identity} host_new={host_new} old_live={_live_process(old_proc.get('pid'), old_proc.get('start'))}"
            )
            if live and new_identity and host_new:
                info = {
                    "controller": current,
                    "old_controller": self.old_controller,
                    "new_client_live": live,
                    "new_identity_differs": new_identity,
                    "controller_host_new_pane": host_new,
                    "old_token_absent": current.get("token") != self.old_controller.get("token"),
                    "one_run_dir": len(self._run_dirs()) == 1,
                    "one_startup_record": len(self.startup_files()) == 1,
                }
                self.save("stage3-takeover-controller.json", json.dumps(info, indent=2, default=str) + "\n")
                self.hp_state = {**state, "controller": current}
                return current
            deadline.sleep(0.25)
        self.archive_hp_state("takeover-controller-timeout")
        self.save("stage3-takeover-controller-timeout.json", json.dumps({"last": last}, indent=2, default=str) + "\n")
        raise AssertionError("second ordinary hp attach did not establish a new live controller on the sibling pane")

    def wait_old_notice_and_shell(self, origin: Origin) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_text = ""
        while deadline.remaining() > 0:
            index += 1
            _, text = self.pane_read(f"old-notice-{index:02}", origin.pane_id, fmt="text")
            last_text = text
            if "displaced" in text and "backing agent retained" in text:
                notice = {"text": text, "observed": True}
                self.save("stage4-old-displaced-notice.json", json.dumps(notice, indent=2) + "\n")
                break
            deadline.sleep(0.5)
        else:
            self.save("stage4-old-notice-timeout.txt", last_text)
            raise AssertionError("old client pane did not show displaced-controller notice")
        marker = f"HP_TAKEOVER_OLD_SHELL_OK_{self.run_id.upper()}"
        prefix = "HP_TAKEOVER_OLD_"
        suffix = marker[len(prefix):]
        # Keep the command echo from containing the contiguous output marker.
        command = f"printf '%s%s\\n' {prefix} {suffix}"
        self.submit_line(origin, command, "old-shell-usable")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            _, text = self.pane_read(f"old-shell-usable-{index:02}", origin.pane_id, fmt="text")
            outer = strip_ansi(self.tmux_capture(f"old-shell-usable-{index:02}-outer", allow_failure=True).stdout)
            if marker in text and marker in outer:
                info = {
                    "marker": marker,
                    "notice_text": notice["text"],
                    "pane_text": text,
                    "outer_contains_marker": True,
                    "shell_command": command,
                    "marker_contiguous_only_after_execution": True,
                    "usable": True,
                }
                self.save("stage4-old-shell-usable.json", json.dumps(info, indent=2, default=str) + "\n")
                return info
            deadline.sleep(0.5)
        raise AssertionError("old client terminal did not return to a usable shell after displacement")

    def capture_public(self, label: str, origin: Origin, new_origin: Origin, state: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
        run = state["run"]
        P = run["pane_id"]
        W = origin.workspace_id
        snap = _snapshot_from(
            _json_envelope(self.session_command(f"{label}-snapshot", ["api", "snapshot"], allow_failure=False).stdout)
        )
        tabs = _result(_json_envelope(self.session_command(f"{label}-tabs", ["tab", "list", "--workspace", W], allow_failure=False).stdout)).get("tabs", [])
        panes = _result(_json_envelope(self.session_command(f"{label}-panes", ["pane", "list", "--workspace", W], allow_failure=False).stdout)).get("panes", [])
        agents = _result(_json_envelope(self.session_command(f"{label}-agents", ["agent", "list"], allow_failure=False).stdout)).get("agents", [])
        backing_tab = self._tab_get(f"{label}-backing-tab", run["tab_id"])
        backing_pane = self._pane_get(f"{label}-backing-pane", P)
        old_pane = self._pane_get(f"{label}-old-pane", origin.pane_id)
        new_pane = self._pane_get(f"{label}-new-pane", new_origin.pane_id)
        old_process = self._process_info(f"{label}-old-process", origin.pane_id)
        new_process = self._process_info(f"{label}-new-process", new_origin.pane_id)
        backing_process = self._process_info(f"{label}-backing-process", P)
        _, old_text = self.pane_read(f"{label}-old-text", origin.pane_id, fmt="text")
        old_read_ansi, _ = self.pane_read(f"{label}-old-ansi", origin.pane_id, fmt="ansi")
        _, new_text = self.pane_read(f"{label}-new-text", new_origin.pane_id, fmt="text")
        new_read_ansi, _ = self.pane_read(f"{label}-new-ansi", new_origin.pane_id, fmt="ansi")
        _, backing_text = self.pane_read(f"{label}-backing-text", P, fmt="text")
        outer = self.tmux_capture(f"{label}-outer", allow_failure=False).stdout.decode("utf-8", "replace")
        outer_ansi = self.tmux_capture(f"{label}-outer-ansi", color=True, allow_failure=False).stdout.decode("utf-8", "replace")
        controller = self._read_json(state["path"] / "controller.json")
        counter = self._read_json(self.store_path / "counter.json") if self.store_path else None
        info = {
            "time": __import__("time").time(),
            "snapshot": snap,
            "tabs": tabs,
            "panes": panes,
            "agents": agents,
            "backing_tab": backing_tab,
            "backing_pane": backing_pane,
            "backing_process": backing_process,
            "old_pane": old_pane,
            "new_pane": new_pane,
            "old_process": old_process,
            "new_process": new_process,
            "old_text": old_text,
            "old_ansi": old_read_ansi,
            "new_text": new_text,
            "new_ansi": new_read_ansi,
            "backing_text": backing_text,
            "outer": outer,
            "outer_ansi": outer_ansi,
            "controller": controller,
            "counter": counter,
            "run_dirs": [p.name for p in self._run_dirs()],
            "startup_records": [p.name for p in self.startup_files()],
            "input_records": [p.name for p in self._input_files()],
            "raw": raw,
        }
        self.save(f"{label}-public-capture.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def focus_style(self, capture: dict[str, Any], label: str) -> dict[str, Any]:
        label_text = self.origin.label
        matches = []
        for line in capture["outer_ansi"].splitlines():
            matches.extend(_sgr_style(line, label_text))
        style = matches[0]["style"] if matches else None
        snap = capture["snapshot"]
        info = {
            "focused_workspace_id": snap.get("focused_workspace_id"),
            "focused_tab_id": snap.get("focused_tab_id"),
            "focused_pane_id": snap.get("focused_pane_id"),
            "origin_style_matches": matches,
            "origin_style": style,
        }
        self.save(f"{label}-focus-style.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def evaluate_preconditions(self, origin: Origin, new_origin: Origin, raw: dict[str, Any], old_startup: dict[str, Any], old_tty: dict[str, int], setup_tty: dict[str, Any], old_input: dict[str, Any], old_live_geometry: dict[str, Any], old_input_geometry: dict[str, Any], old_ready: dict[str, Any], old_echo: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        run, ready, controller = state["run"], state["ready"], state["controller"]
        setup_new = setup_tty.get("new_client_setup_tty") or {}
        checks = {
            "same_origin_tab": origin.tab_id == new_origin.tab_id,
            "distinct_pane": origin.pane_id != new_origin.pane_id,
            "distinct_terminal": origin.terminal_id != new_origin.terminal_id,
            "setup_context_tty_distinct": bool(setup_tty.get("distinct_sizes")),
            "old_live_authority_differs_new_context": (old_tty.get("rows"), old_tty.get("cols")) != (setup_new.get("rows"), setup_new.get("cols")),
            "old_cleannvim_terminal": bool(getattr(self, "callback", None)),
            "old_startup_matches": bool(old_startup.get("matched")),
            "old_client_controller_live": _live_process(controller["process"]["pid"], controller["process"]["start"]),
            "old_controller_at_old_pane": controller.get("pane_id") == origin.pane_id and controller.get("terminal_id") == origin.terminal_id,
            "old_ready_displayed": bool(old_ready.get("settled")),
            "old_echo_displayed": bool(old_echo.get("settled")),
            "old_input_exact_line": old_input.get("line") == f"old-client-input-{self.run_id}",
            "old_input_size_matches_old_tty": old_input.get("rows") == old_tty.get("rows") and old_input.get("cols") == old_tty.get("cols"),
            "old_fixture_size_matches_live_tty": bool(old_live_geometry.get("matched")),
            "old_input_live_geometry_exact": bool(old_input_geometry.get("matched")),
            "one_run_dir": len(self._run_dirs()) == 1,
            "one_startup_record": len(self.startup_files()) == 1,
            "no_result": not (state["path"] / "result.json").exists(),
            "no_failure": not (state["path"] / "failure.json").exists(),
            "no_withdrawn": not (state["path"] / "withdrawn.json").exists(),
        }
        info = {
            "checks": checks,
            "matched": all(checks.values()),
            "old_tty": old_tty,
            "setup_tty": setup_tty,
            "old_live_geometry": old_live_geometry,
            "old_input_geometry": old_input_geometry,
        }
        self.save("stage2-old-client-established.json", json.dumps(info, indent=2, default=str) + "\n")
        if not all(checks.values()):
            raise SetupError("old hp client interactive precondition not established: " + json.dumps(info, indent=2, default=str))
        return info

    def evaluate_outcomes(self, origin: Origin, new_origin: Origin, state: dict[str, Any], raw: dict[str, Any], old_controller: dict[str, Any], new_controller: dict[str, Any], old_tty: dict[str, int], new_tty: dict[str, int], old_input: dict[str, Any], new_input: dict[str, Any], new_live_geometry: dict[str, Any], new_input_geometry: dict[str, Any], setup_tty: dict[str, Any], baseline: dict[str, Any], baseline_focus: dict[str, Any], post1: dict[str, Any], post2: dict[str, Any], old_shell: dict[str, Any], old_tree_gone: dict[str, Any], new_screen_old_ready: dict[str, Any], new_echo: dict[str, Any]) -> dict[str, Any]:
        run, ready = state["run"], state["ready"]
        Hs, child = ready["supervisor"], ready["child"]
        P, B = run["pane_id"], run["tab_id"]
        W, O, C = origin.workspace_id, origin.tab_id, origin.pane_id
        old_proc = old_controller["process"]
        new_proc = new_controller["process"]
        b_focus = baseline_focus
        p1_focus = self.focus_style(post1, "post1")
        p2_focus = self.focus_style(post2, "post2")
        old_ready_marker = f"CLIENT_TAKEOVER_READY:{self.token}:{raw['nonce']}:PID={raw['pid']}:START={raw['start']}"
        old_echo_marker = f"CLIENT_TAKEOVER_ECHO:{self.token}:{raw['nonce']}:PID={raw['pid']}:START={raw['start']}:old-client-input-{self.run_id}"
        new_line = f"new-client-input-{self.run_id}"
        new_echo_marker = f"CLIENT_TAKEOVER_ECHO:{self.token}:{raw['nonce']}:PID={raw['pid']}:START={raw['start']}:{new_line}"
        notice_text = old_shell.get("notice_text") or old_shell.get("pane_text") or ""
        forbidden_old = [
            "To resume this session:",
            "hp: cleanup warning",
            "original agent terminated by signal",
            "original agent exited before first attachment",
        ]
        def same_public_text_fields(cap):
            return {
                "snapshot_focus": (
                    cap["snapshot"].get("focused_workspace_id") == W
                    and cap["snapshot"].get("focused_tab_id") == O
                    and cap["snapshot"].get("focused_pane_id") == C
                ),
                "style_matches_baseline": False,
                "one_run": len(cap.get("run_dirs") or []) == 1,
                "one_startup": len(cap.get("startup_records") or []) == 1,
                "two_inputs": len(cap.get("input_records") or []) == 2,
                "no_result": not (state["path"] / "result.json").exists(),
                "no_failure": not (state["path"] / "failure.json").exists(),
                "no_withdrawn": not (state["path"] / "withdrawn.json").exists(),
            }
        p1_f = same_public_text_fields(post1)
        p2_f = same_public_text_fields(post2)
        p1_f["style_matches_baseline"] = p1_focus.get("origin_style") == b_focus.get("origin_style") and p1_focus.get("origin_style") is not None
        p2_f["style_matches_baseline"] = p2_focus.get("origin_style") == b_focus.get("origin_style") and p2_focus.get("origin_style") is not None
        checks = {
            "new_displayed_old_current_screen": bool(new_screen_old_ready.get("settled")),
            "new_displayed_old_echo": old_echo_marker in (post1.get("new_text") or "") or old_echo_marker in (post1.get("new_ansi") or ""),
            "new_input_exact_line": new_input.get("line") == new_line,
            "new_input_size_matches_new_tty": new_input.get("rows") == new_tty.get("rows") and new_input.get("cols") == new_tty.get("cols"),
            "new_input_size_differs_old_tty": (new_tty.get("rows"), new_tty.get("cols")) != (old_tty.get("rows"), old_tty.get("cols")),
            "new_fixture_size_matches_live_tty": bool(new_live_geometry.get("matched")),
            "new_input_live_geometry_exact": bool(new_input_geometry.get("matched")),
            "old_new_context_setup_distinct": bool(setup_tty.get("distinct_sizes")),
            "new_echo_displayed": bool(new_echo.get("settled")),
            "new_controller_live": _live_process(new_proc.get("pid"), new_proc.get("start")),
            "new_controller_differs_old": new_proc.get("pid") != old_proc.get("pid") or str(new_proc.get("start")) != str(old_proc.get("start")),
            "old_token_absent": new_controller.get("token") != old_controller.get("token"),
            "new_controller_at_new_pane": new_controller.get("pane_id") == new_origin.pane_id and new_controller.get("terminal_id") == new_origin.terminal_id,
            "old_client_process_dead": not _live_process(old_proc.get("pid"), old_proc.get("start")),
            "old_process_tree_gone": bool(old_tree_gone.get("old_tree_absent")),
            "old_notice_displaced": "displaced" in notice_text and "backing agent retained" in notice_text,
            "old_shell_usable": bool(old_shell.get("usable")) and bool(old_shell.get("outer_contains_marker")),
            "no_old_input_forwarded": len(self._input_files()) == 2,
            "old_no_exit_hint_or_cleanup": not any(token in notice_text or token in (post1.get("old_text") or "") or token in (post2.get("old_text") or "") for token in forbidden_old),
            "same_run_id": (self._read_json(state["path"] / "run.json") or {}).get("id") == run["id"],
            "same_run_name": (self._read_json(state["path"] / "run.json") or {}).get("name") == run["name"],
            "same_backing_pane": post1["backing_pane"].get("pane_id") == P and post2["backing_pane"].get("pane_id") == P,
            "same_backing_terminal": post1["backing_pane"].get("terminal_id") == state["config"].get("terminal_id"),
            "same_backing_tab": post1["backing_pane"].get("tab_id") == B,
            "same_supervisor_live": _live_process(Hs["pid"], Hs["start"]),
            "same_child_live": _live_process(child["pid"], child["start"]),
            "fixture_same_live": _live_process(raw["pid"], raw["start"]),
            "same_fixture_nonce": all(rec.get("nonce") == raw["nonce"] for rec in (old_input, new_input)),
            "one_run_dir": len(self._run_dirs()) == 1,
            "one_startup_record": len(self.startup_files()) == 1,
            "two_inputs": len(self._input_files()) == 2,
            "counter_unchanged": post1.get("counter") == baseline.get("counter") and post2.get("counter") == baseline.get("counter"),
            "public_agents_unchanged": post1.get("agents") == baseline.get("agents") and post2.get("agents") == baseline.get("agents"),
            "no_restart_new_launch": len(self._run_dirs()) == 1 and len(self.startup_files()) == 1 and len(self._input_files()) == 2,
            "baseline_public_focus": b_focus.get("focused_workspace_id") == W and b_focus.get("focused_tab_id") == O and b_focus.get("focused_pane_id") == C,
            "post1_public_focus": p1_f.get("snapshot_focus"),
            "post2_public_focus": p2_f.get("snapshot_focus"),
            "post1_style_matches_baseline": p1_f.get("style_matches_baseline"),
            "post2_style_matches_baseline": p2_f.get("style_matches_baseline"),
            "no_cleanup_result_failure_post1": p1_f.get("no_result") and p1_f.get("no_failure") and p1_f.get("no_withdrawn"),
            "no_cleanup_result_failure_post2": p2_f.get("no_result") and p2_f.get("no_failure") and p2_f.get("no_withdrawn"),
            "new_pane_same_origin_tab": new_origin.tab_id == O and origin.tab_id == O,
        }
        stages = {
            "Stage 3": {key: checks[key] for key in (
                "new_displayed_old_current_screen", "new_input_exact_line",
                "new_input_size_matches_new_tty", "new_input_size_differs_old_tty",
                "new_fixture_size_matches_live_tty", "new_input_live_geometry_exact",
                "old_new_context_setup_distinct", "new_echo_displayed",
                "new_controller_live", "new_controller_differs_old", "old_token_absent",
                "new_controller_at_new_pane", "same_run_id", "same_run_name",
                "same_backing_pane", "same_backing_terminal", "same_backing_tab",
                "one_run_dir", "one_startup_record", "counter_unchanged",
            )},
            "Stage 4": {key: checks[key] for key in (
                "old_client_process_dead", "old_process_tree_gone", "old_notice_displaced",
                "old_shell_usable", "no_old_input_forwarded", "old_no_exit_hint_or_cleanup",
                "new_controller_live", "old_token_absent", "new_pane_same_origin_tab",
            )},
            "Stage 5": {key: checks[key] for key in (
                "same_run_id", "same_run_name", "same_backing_pane", "same_backing_terminal",
                "same_backing_tab", "same_supervisor_live", "same_child_live",
                "fixture_same_live", "same_fixture_nonce", "one_run_dir",
                "one_startup_record", "two_inputs", "counter_unchanged",
                "public_agents_unchanged", "no_restart_new_launch",
                "baseline_public_focus", "post1_public_focus", "post2_public_focus",
                "post1_style_matches_baseline", "post2_style_matches_baseline",
                "no_cleanup_result_failure_post1", "no_cleanup_result_failure_post2",
            )},
        }
        info = {
            "checks": checks,
            "stages": stages,
            "stage_matched": {name: all(values.values()) for name, values in stages.items()},
            "matched": all(checks.values()),
            "all_stages_matched": all(all(values.values()) for values in stages.values()),
            "markers": {
                "old_ready": old_ready_marker,
                "old_echo": old_echo_marker,
                "new_echo": new_echo_marker,
            },
            "geometry": {
                "setup_tty": setup_tty,
                "old_authority_tty": old_tty,
                "new_authority_tty": new_tty,
                "new_live_geometry": new_live_geometry,
                "new_input_geometry": new_input_geometry,
            },
        }
        self.save("client-default-takeover-outcome-observations.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["all_stages_matched"]:
            raise AssertionError("CLIENT-DEFAULT-TAKEOVER outcome contradicted: " + json.dumps(info, indent=2, default=str))
        return info


class ClientDefaultTakeoverRuntime(ClientDefaultTakeoverRuntimeMixin, LaunchRepeatRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_client_default_takeover()
