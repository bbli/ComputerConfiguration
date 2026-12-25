"""Real Herdr/Neovim integration harness for hp acceptance cases.

This is retained test support, not an in-process product test. The case test
runs a real clean Neovim inside an owned named original-Herdr session.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from tests.hp.label_support import expected_backing_label


class SetupError(RuntimeError):
    pass


class Deadline:
    def __init__(self, seconds: float = 30.0):
        self.end = time.monotonic() + seconds

    def remaining(self) -> float:
        return max(0.0, self.end - time.monotonic())

    def sleep(self, interval: float = 0.5) -> None:
        remaining = self.remaining()
        if remaining > 0:
            time.sleep(min(interval, remaining))


@dataclass
class Origin:
    workspace_id: str
    workspace_label: str
    tab_id: str
    label: str
    pane_id: str
    terminal_id: str


@dataclass
class CommandResult:
    argv: list[str]
    stdout: bytes
    stderr: bytes
    returncode: int


ANSI_RE = re.compile(
    rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[@-_])"
)


def strip_ansi(value: str | bytes) -> str:
    raw = value.encode() if isinstance(value, str) else value
    return ANSI_RE.sub(b"", raw).decode("utf-8", "replace")


def _vim_quote(value: str) -> str:
    return value.replace("'", "''")


def _json_envelope(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise SetupError(f"invalid JSON response: {error}") from None
    if not isinstance(value, dict):
        raise SetupError("JSON response is not an object")
    return value


def _result(payload: dict[str, Any]) -> dict[str, Any]:
    value = payload.get("result")
    if not isinstance(value, dict):
        raise SetupError("response has no result object")
    return value


def _pane_from(payload: dict[str, Any]) -> dict[str, Any]:
    result = _result(payload)
    if isinstance(result.get("pane"), dict):
        return result["pane"]
    if "pane_id" in result:
        return result
    raise SetupError("response has no pane")


def _tab_from(payload: dict[str, Any]) -> dict[str, Any]:
    result = _result(payload)
    if isinstance(result.get("tab"), dict):
        return result["tab"]
    if "tab_id" in result:
        return result
    raise SetupError("response has no tab")


def _snapshot_from(payload: dict[str, Any]) -> dict[str, Any]:
    result = _result(payload)
    snapshot = result.get("snapshot")
    if not isinstance(snapshot, dict):
        raise SetupError("response has no snapshot")
    return snapshot


def _find_session(payload: Any, name: str) -> dict[str, Any] | None:
    if isinstance(payload, dict):
        sessions = payload.get("sessions")
        if isinstance(sessions, list):
            for entry in sessions:
                if isinstance(entry, dict) and entry.get("name") == name:
                    return entry
        if payload.get("name") == name and "running" in payload:
            return payload
        for key in ("result", "session"):
            if key in payload:
                found = _find_session(payload[key], name)
                if found:
                    return found
    elif isinstance(payload, list):
        for entry in payload:
            found = _find_session(entry, name)
            if found:
                return found
    return None


def _process_stat(pid: int) -> dict[str, Any] | None:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        left = raw.rfind("(")
        right = raw.rfind(")")
        if left < 0 or right < left:
            return None
        comm = raw[left + 1 : right]
        fields = raw[right + 2 :].split()
        if len(fields) < 20:
            return None
        return {
            "pid": pid,
            "comm": comm,
            "state": fields[0],
            "ppid": int(fields[1]),
            "start": fields[19],
        }
    except (OSError, ValueError, IndexError):
        return None


def _proc_cmdline(pid: int) -> list[str]:
    try:
        parts = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        return [part.decode("utf-8", "replace") for part in parts if part]
    except OSError:
        return []


def _live_process(pid: int, start: str | None = None) -> bool:
    current = _process_stat(pid)
    return bool(current and current["state"] != "Z" and (start is None or current["start"] == start))


def _all_stat_rows() -> dict[int, dict[str, Any]]:
    rows: dict[int, dict[str, Any]] = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            row = _process_stat(int(entry.name))
            if row:
                rows[row["pid"]] = row
    return rows


def _process_record(rows: dict[int, dict[str, Any]], pid: int) -> dict[str, Any] | None:
    row = rows.get(pid)
    if not row:
        return None
    return {**row, "cmdline": _proc_cmdline(pid)}


def _process_subtree(rows: dict[int, dict[str, Any]], root: int) -> list[int]:
    children: dict[int, list[int]] = {}
    for pid, row in rows.items():
        children.setdefault(row["ppid"], []).append(pid)
    result: list[int] = []
    pending = [root]
    seen: set[int] = set()
    while pending:
        pid = pending.pop(0)
        if pid in seen:
            continue
        seen.add(pid)
        if pid in rows:
            result.append(pid)
            pending.extend(children.get(pid, []))
    return result


def _ancestors(rows: dict[int, dict[str, Any]], pid: int) -> list[int]:
    result: list[int] = []
    seen: set[int] = set()
    while pid in rows and pid not in seen and pid > 1:
        seen.add(pid)
        result.append(pid)
        pid = rows[pid]["ppid"]
    return result


def _sgr_style(line: str, label: str) -> list[dict[str, Any]]:
    """Return style signatures at exact label occurrences in tmux -e output."""
    cells: list[tuple[str, tuple[Any, ...]]] = []
    state: dict[str, Any] = {"fg": None, "bg": None, "attrs": frozenset()}
    def signature() -> tuple[Any, ...]:
        return (state["fg"], state["bg"], tuple(sorted(state["attrs"])))
    i = 0
    while i < len(line):
        if line[i] != "\x1b":
            cells.append((line[i], signature()))
            i += 1
            continue
        if i + 1 >= len(line):
            break
        if line[i + 1] == "[":
            end = i + 2
            while end < len(line) and not ("@" <= line[end] <= "~"):
                end += 1
            if end >= len(line):
                break
            final = line[end]
            params = line[i + 2 : end]
            if final == "m":
                numbers = [int(n or "0") for n in params.split(";")] if params else [0]
                p = 0
                while p < len(numbers):
                    n = numbers[p]
                    if n == 0:
                        state["fg"] = None
                        state["bg"] = None
                        state["attrs"] = frozenset()
                    elif n == 1:
                        state["attrs"] = state["attrs"] | {"bold"}
                    elif n == 2:
                        state["attrs"] = state["attrs"] | {"dim"}
                    elif n == 3:
                        state["attrs"] = state["attrs"] | {"italic"}
                    elif n == 4:
                        state["attrs"] = state["attrs"] | {"underline"}
                    elif n == 7:
                        state["attrs"] = state["attrs"] | {"reverse"}
                    elif n == 9:
                        state["attrs"] = state["attrs"] | {"strike"}
                    elif n in (22, 23, 24, 27, 29):
                        attr = {22: "bold", 23: "italic", 24: "underline", 27: "reverse", 29: "strike"}[n]
                        state["attrs"] = state["attrs"] - {attr, "dim"} if n == 22 else state["attrs"] - {attr}
                    elif 30 <= n <= 37 or 90 <= n <= 97:
                        state["fg"] = f"index:{n}"
                    elif n == 39:
                        state["fg"] = None
                    elif 40 <= n <= 47 or 100 <= n <= 107:
                        state["bg"] = f"index:{n}"
                    elif n == 49:
                        state["bg"] = None
                    elif n in (38, 48):
                        destination = "fg" if n == 38 else "bg"
                        if p + 2 < len(numbers) and numbers[p + 1] == 5:
                            state[destination] = f"256:{numbers[p + 2]}"
                            p += 2
                        elif p + 4 < len(numbers) and numbers[p + 1] == 2:
                            state[destination] = f"rgb:{numbers[p+2]},{numbers[p+3]},{numbers[p+4]}"
                            p += 4
                    p += 1
            i = end + 1
        elif line[i + 1] == "]" and len(line) > i + 2:
            bel = line.find("\x07", i + 2)
            st = line.find("\x1b\\", i + 2)
            ends = [x for x in (bel, st) if x >= 0]
            if not ends:
                break
            end = min(ends)
            i = end + (2 if end == st else 1)
        elif line[i + 1] in "()":
            i += 3
        else:
            i += 2
    text = "".join(char for char, _ in cells)
    matches: list[dict[str, Any]] = []
    start = 0
    while True:
        pos = text.find(label, start)
        if pos < 0:
            break
        start = pos + 1
        after = text[pos + len(label) : pos + len(label) + 1]
        if label and after == "-":
            continue
        style = tuple(cells[pos + offset][1] for offset in range(len(label)))
        matches.append({"column": pos, "style": style, "text": text})
    return matches


class EventsSubscription:
    def __init__(self, runtime: "PlaceARuntime"):
        self.rt = runtime
        self.path = runtime.out / "event-subscription.raw.jsonl"
        with open(self.path, "xb"):
            pass
        self.matches: list[dict[str, Any]] = []
        self.protocol_error: str | None = None
        self.eof = False
        self.acked = False
        self.stopping = False
        self.sock: socket.socket | None = None
        self.thread: threading.Thread | None = None
        self.cv = threading.Condition()
        self.seq = 0
        self.ack_raw: bytes = b""
        self._buffer = bytearray()
        self._start()

    def _start(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(10)
        sock.connect(self.rt.socket_path)
        request = {
            "id": f"hp-place-a-events-{self.rt.run_id}",
            "method": "events.subscribe",
            "params": {
                "subscriptions": [
                    {"type": "workspace.focused"},
                    {"type": "tab.focused"},
                    {"type": "pane.focused"},
                    {"type": "tab.renamed"},
                ]
            },
        }
        raw_request = json.dumps(request, separators=(",", ":")).encode() + b"\n"
        self.rt.save("event-subscription-request.json", raw_request)
        self.rt.log(f"event-subscription request id={request['id']} order=workspace,tab,pane,renamed")
        sock.sendall(raw_request)
        data = bytearray()
        while b"\n" not in data:
            chunk = sock.recv(65536)
            if not chunk:
                sock.close()
                raise SetupError("event subscription closed before acknowledgment")
            data.extend(chunk)
        line, _, remainder = data.partition(b"\n")
        self.ack_raw = bytes(line)
        self.rt.save("event-subscription-ack.json", self.ack_raw)
        ack = _json_envelope(self.ack_raw)
        self.acked = ack.get("result", {}).get("type") == "subscription_started"
        if not self.acked:
            sock.close()
            raise SetupError(f"event subscription not acknowledged: {ack}")
        self.rt.log("event-subscription acknowledged result.type=subscription_started")
        self.sock = sock
        self.sock.settimeout(0.2)
        if remainder:
            self._handle_chunk(remainder)
        self.thread = threading.Thread(target=self._reader, name="hp-event-reader", daemon=True)
        self.thread.start()

    def _handle_chunk(self, chunk: bytes) -> None:
        self._buffer.extend(chunk)
        while b"\n" in self._buffer:
            line, _, rest = self._buffer.partition(b"\n")
            self._buffer[:] = rest
            if not line:
                continue
            self._accept_line(bytes(line))

    def _accept_line(self, line: bytes) -> None:
        try:
            payload = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            with self.cv:
                self.protocol_error = f"invalid event JSON: {error}"
                self.cv.notify_all()
            return
        with self.cv:
            self.seq += 1
            entry = {
                "seq": self.seq,
                "arrival_monotonic": time.monotonic(),
                "raw": line.decode("utf-8", "replace"),
                "payload": payload,
            }
            self.matches.append(entry)
            if isinstance(payload, dict) and "error" in payload:
                self.protocol_error = json.dumps(payload["error"], sort_keys=True)
            with open(self.path, "ab") as stream:
                stream.write(line + b"\n")
                stream.flush()
            self.cv.notify_all()
        self.rt.log(f"event seq={entry['seq']} raw={entry['raw']}")

    def _reader(self) -> None:
        assert self.sock is not None
        while not self.stopping:
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                continue
            except OSError as error:
                if not self.stopping:
                    with self.cv:
                        self.eof = True
                        self.protocol_error = f"event socket error: {error}"
                        self.cv.notify_all()
                return
            if not chunk:
                if not self.stopping:
                    with self.cv:
                        self.eof = True
                        self.cv.notify_all()
                return
            self._handle_chunk(chunk)

    def entries(self) -> list[dict[str, Any]]:
        with self.cv:
            return list(self.matches)

    def snapshot_seq(self) -> int:
        with self.cv:
            return self.seq

    def wait_for(self, predicate: Callable[[dict[str, Any]], bool], after_seq: int, deadline: Deadline) -> dict[str, Any] | None:
        with self.cv:
            while True:
                if self.protocol_error or self.eof:
                    return None
                for entry in self.matches:
                    if entry["seq"] > after_seq and predicate(entry):
                        return entry
                remaining = deadline.remaining()
                if remaining <= 0:
                    return None
                self.cv.wait(timeout=min(0.5, remaining))

    def close(self) -> None:
        self.stopping = True
        sock = self.sock
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()
        if self.thread:
            self.thread.join(timeout=2)


class PlaceARuntime:
    MAX_WAIT = 30.0

    def __init__(self, repo_root: Path, capture_dir: Path):
        self.repo = repo_root.resolve()
        self.out = capture_dir
        self.run_id = secrets.token_hex(4)
        self.session_name = f"hp-verify-{self.run_id}"
        self.tmux_socket = f"hp-verify-{self.run_id}"
        self.tmux_session = f"hp-tmux-{self.run_id}"
        self.private = Path(f"/tmp/hp-pa-{self.run_id}")
        self.tmux_created = False
        self.server_reached = False
        self.session_dir: Path | None = None
        self.socket_path: str | None = None
        self.snapshot: dict[str, Any] | None = None
        self.tmux_session_id: str | None = None
        self.tui_pane_id: str | None = None
        self.subscription: EventsSubscription | None = None
        self.origin: Origin | None = None
        self.store_path: Path | None = None
        self.hp_state: dict[str, Any] = {}
        self.cleanup_result: dict[str, Any] | None = None
        self._proc_counter = 0
        self._prepare_private()
        self._discover()
        self._write_identity()

    def save(self, name: str, data: str | bytes) -> Path:
        path = self.out / name
        raw = data.encode("utf-8") if isinstance(data, str) else data
        with open(path, "xb") as stream:
            stream.write(raw)
        return path

    def log(self, message: str) -> None:
        path = self.out / "procedure.log"
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(f"HP_HERDR_TUI_RUNNER: {time.time():.6f} {message}\n")

    def _prepare_private(self) -> None:
        self.private.mkdir(mode=0o700, exist_ok=False)
        for name in ("runtime", "home", "xdg_config", "xdg_cache", "xdg_state", "pi-agent", "tmux", "tmp"):
            path = self.private / name
            path.mkdir(mode=0o700)
            path.chmod(0o700)
        (self.private / "runtime").chmod(0o700)
        config_dir = self.private / "xdg_config" / "herdr"
        config_dir.mkdir(mode=0o700, parents=True)
        config_file = config_dir / "config.toml"
        with open(config_file, "x", encoding="utf-8") as stream:
            stream.write("onboarding = false\n")
        config_file.chmod(0o600)
        self.save("private-herdr-config.toml", config_file.read_bytes())

    def _discover(self) -> None:
        names = ["herdr", "nvim", "tmux", "python3", "node", "rg", "fd", "fzf", "bash", "sh"]
        self.bins: dict[str, str | None] = {name: shutil.which(name) for name in names}
        for required in ("herdr", "nvim", "tmux", "python3", "node", "rg", "fd"):
            if not self.bins[required]:
                raise SetupError(f"required executable not found on PATH: {required}")
        self.herdr_bin = str(Path(self.bins["herdr"]).absolute())
        self.nvim_bin = str(Path(self.bins["nvim"]).absolute())
        self.tmux_bin = str(Path(self.bins["tmux"]).absolute())
        self.pi_bin = "/home/ir/Software/pi/pi"
        if not self.pi_bin or not Path(self.pi_bin).is_file():
            raise SetupError("real pi launcher missing at /home/ir/Software/pi/pi")
        hp = self.repo / ".local" / "bin" / "hp"
        if not hp.is_file() or not os.access(hp, os.X_OK):
            raise SetupError(f"candidate hp missing/not executable: {hp}")
        self.hp_bin = str(hp)
        path_parts = []
        # Discovered tool directories must precede /usr/bin: the host has an
        # old /usr/bin/node v12 while /usr/bin/env node in pi/tsx must find the
        # discovered Node v24 used by the real coding-agent dependency graph.
        for key in ("node", "rg", "fd", "fzf", "herdr", "nvim"):
            value = self.bins.get(key)
            if value:
                path_parts.append(str(Path(value).absolute().parent))
        path_parts.extend(["/usr/bin", "/bin", "/usr/local/bin"])
        self.minimal_path = ":".join(dict.fromkeys(path_parts))
        self.clean_env = {
            "HOME": str(self.private / "home"),
            "PATH": self.minimal_path,
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "SHELL": "/bin/sh",
            "LOGNAME": "hp-verifier",
            "USER": "hp-verifier",
            "XDG_RUNTIME_DIR": str(self.private / "runtime"),
            "XDG_CONFIG_HOME": str(self.private / "xdg_config"),
            "XDG_CACHE_HOME": str(self.private / "xdg_cache"),
            "XDG_STATE_HOME": str(self.private / "xdg_state"),
            "PI_CODING_AGENT_DIR": str(self.private / "pi-agent"),
            "PI_TELEMETRY": "0",
            "PI_OFFLINE": "1",
            "TMUX_TMPDIR": str(self.private / "tmux"),
            "TMPDIR": str(self.private / "tmp"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        versions: dict[str, Any] = {}
        for label, argv in (
            ("herdr", [self.herdr_bin, "--version"]),
            ("nvim", [self.nvim_bin, "--version"]),
            ("tmux", [self.tmux_bin, "-V"]),
            ("python3", [sys.executable, "--version"]),
            ("node", [self.bins["node"], "--version"]),
            ("rg", [self.bins["rg"], "--version"]),
            ("fd", [self.bins["fd"], "--version"]),
        ):
            try:
                cp = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
                versions[label] = {
                    "path": argv[0],
                    "status": cp.returncode,
                    "stdout": cp.stdout.decode("utf-8", "replace"),
                    "stderr": cp.stderr.decode("utf-8", "replace"),
                }
            except Exception as error:
                versions[label] = {"path": argv[0], "error": str(error)}
        self.save("versions.json", json.dumps(versions, indent=2) + "\n")
        self.log(
            f"bindings herdr={self.herdr_bin} nvim={self.nvim_bin} tmux={self.tmux_bin} "
            f"python={sys.executable} pi={self.pi_bin} repo={self.repo}"
        )

    def _write_identity(self) -> None:
        def digest(path: Path) -> str:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        paths = [
            self.repo / ".local" / "bin" / "hp",
            *sorted((self.repo / ".local" / "share" / "hp" / "hp_lib").glob("*.py")),
            Path(__file__),
            Path(__file__).with_name("test_place_a.py"),
            Path(self.pi_bin),
        ]
        files = {str(path): digest(path) for path in paths if path.is_file()}
        try:
            head = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        except Exception:
            head = None
        try:
            pi_head = subprocess.check_output(["git", "-C", "/home/ir/Software/pi", "rev-parse", "HEAD"], text=True).strip()
        except Exception:
            pi_head = None
        identity = {
            "checkout": str(self.repo),
            "git_head": head,
            "pi_repo_head": pi_head,
            "files_sha256": files,
            "capture_dir": str(self.out),
            "private_runtime": str(self.private),
            "run_id": self.run_id,
        }
        self.save("source-identity.json", json.dumps(identity, indent=2) + "\n")

    def run_command(
        self,
        label: str,
        argv: list[str],
        *,
        env: dict[str, str] | None = None,
        timeout: float = 30.0,
        cwd: Path | None = None,
        allow_failure: bool = True,
    ) -> CommandResult:
        self.log(f"command {label} argv={argv!r}")
        try:
            cp = subprocess.run(
                argv,
                env=env if env is not None else self.clean_env,
                cwd=str(cwd or self.repo),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
            result = CommandResult(argv, cp.stdout, cp.stderr, cp.returncode)
        except subprocess.TimeoutExpired as error:
            stdout = error.stdout or b""
            stderr = error.stderr or b""
            self.save(f"{label}.stdout", stdout)
            self.save(f"{label}.stderr", stderr)
            self.save(f"{label}.status", "timeout\n")
            self.log(f"command {label} timeout={timeout}")
            raise SetupError(f"{label}: command timed out") from None
        self.save(f"{label}.stdout", result.stdout)
        self.save(f"{label}.stderr", result.stderr)
        self.save(f"{label}.status", f"{result.returncode}\n")
        self.log(f"command {label} status={result.returncode}")
        if not allow_failure and result.returncode != 0:
            diagnostic = result.stderr.decode("utf-8", "replace")[:1200]
            raise SetupError(f"{label}: status {result.returncode}: {diagnostic}")
        return result

    def herdr_command(self, label: str, args: list[str], *, allow_failure: bool = False, timeout: float = 30.0) -> CommandResult:
        return self.run_command(
            label,
            [self.herdr_bin, *args],
            allow_failure=allow_failure,
            timeout=timeout,
        )

    def session_command(self, label: str, args: list[str], *, allow_failure: bool = False, timeout: float = 30.0) -> CommandResult:
        return self.run_command(
            label,
            [self.herdr_bin, "--session", self.session_name, *args],
            allow_failure=allow_failure,
            timeout=timeout,
        )

    def tmux_command(self, label: str, args: list[str], *, allow_failure: bool = False, timeout: float = 30.0) -> CommandResult:
        return self.run_command(
            label,
            [self.tmux_bin, "-L", self.tmux_socket, *args],
            allow_failure=allow_failure,
            timeout=timeout,
        )

    def tmux_capture(self, label: str, *, color: bool = False, allow_failure: bool = True) -> CommandResult:
        args = ["capture-pane", "-p"]
        if color:
            args.append("-e")
        args.extend(["-t", self.tui_pane_id or ""])
        self.log(f"tmux capture {label} color={color} target={self.tui_pane_id}")
        argv = [self.tmux_bin, "-L", self.tmux_socket, *args]
        try:
            cp = subprocess.run(argv, env=self.clean_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            result = CommandResult(argv, cp.stdout, cp.stderr, cp.returncode)
        except subprocess.TimeoutExpired as error:
            self.save(f"{label}.txt", error.stdout or b"")
            self.save(f"{label}.stderr", error.stderr or b"")
            raise SetupError(f"{label}: tmux capture timeout") from None
        base = f"{label}.ansi" if color else label
        self.save(f"{base}.txt", result.stdout)
        self.save(f"{base}.stderr", result.stderr)
        self.save(f"{base}.status", f"{result.returncode}\n")
        if not allow_failure and result.returncode != 0:
            raise SetupError(f"{label}: tmux capture failed")
        return result

    def sessions(self, label: str, *, allow_failure: bool = True) -> tuple[dict[str, Any] | None, CommandResult]:
        result = self.herdr_command(label, ["session", "list", "--json"], allow_failure=allow_failure)
        if result.returncode != 0:
            return None, result
        try:
            payload = _json_envelope(result.stdout)
        except SetupError:
            return None, result
        return _find_session(payload, self.session_name), result

    def start_server(self) -> None:
        initial, _ = self.sessions("sessions-initial", allow_failure=True)
        if initial is not None:
            raise SetupError(f"refusing existing named session {self.session_name}")
        self.log(
            f"owned resources before launch session={self.session_name} "
            f"tmux_socket={self.tmux_socket} tmux_session={self.tmux_session} "
            f"private_root={self.private}"
        )
        command = (
            'exec "$1" --session "$2" 2> "$3"'
        )
        result = self.tmux_command(
            "tmux-new-session",
            [
                "-f", "/dev/null", "new-session", "-d", "-P",
                "-F", "#{session_id} #{pane_id}",
                "-s", self.tmux_session,
                "-x", "160", "-y", "48",
                "-c", str(self.repo),
                "/bin/sh", "-c", command, "sh",
                self.herdr_bin, self.session_name, str(self.out / "herdr-tui.stderr"),
            ],
            allow_failure=False,
        )
        self.tmux_created = True
        fields = result.stdout.decode().strip().split()
        if len(fields) < 2:
            raise SetupError(f"tmux new-session returned no IDs: {result.stdout!r}")
        self.tmux_session_id, self.tui_pane_id = fields[0], fields[1]
        self.save(
            "owned-resources.json",
            json.dumps(
                {
                    "session": self.session_name,
                    "tmux_socket": self.tmux_socket,
                    "tmux_session": self.tmux_session,
                    "tmux_session_id": self.tmux_session_id,
                    "tui_pane_id": self.tui_pane_id,
                    "private_root": str(self.private),
                },
                indent=2,
            ) + "\n",
        )
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            entry, _ = self.sessions(f"sessions-start-{index:02}", allow_failure=True)
            if entry:
                self.session_dir = Path(entry["session_dir"])
                self.socket_path = entry["socket_path"]
                if entry.get("running"):
                    snapshot_result = self.session_command(
                        f"snapshot-start-{index:02}",
                        ["api", "snapshot"],
                        allow_failure=True,
                        timeout=max(0.5, deadline.remaining()),
                    )
                    if snapshot_result.returncode == 0:
                        try:
                            self.snapshot = _snapshot_from(_json_envelope(snapshot_result.stdout))
                            self.server_reached = True
                            break
                        except SetupError:
                            pass
            capture = self.tmux_capture(f"outer-startup-{index:02}", allow_failure=True)
            self.log(
                f"startup poll index={index} entry={'yes' if entry else 'no'} "
                f"snapshot={'yes' if self.snapshot else 'no'} outer_bytes={len(capture.stdout)}"
            )
            deadline.sleep(0.5)
        if not self.server_reached or not self.socket_path or not self.session_dir:
            self.copy_native_logs("startup-failed")
            self.tmux_capture("outer-startup-timeout", allow_failure=True)
            raise SetupError("owned named Herdr API/client did not produce a valid snapshot within 30s")
        self.log(
            f"server-ready session={self.session_name} socket={self.socket_path} "
            f"session_dir={self.session_dir} version={self.snapshot.get('version', 'unknown')}"
        )
        # Confirm the actual outer client viewport is nonblank. Its workspace label
        # becomes distinctive after origin setup.
        outer_deadline = Deadline(min(self.MAX_WAIT, max(1.0, deadline.remaining())))
        count = 0
        while outer_deadline.remaining() > 0:
            count += 1
            outer = self.tmux_capture(f"outer-ready-{count:02}", allow_failure=True)
            if outer.returncode == 0 and outer.stdout.strip():
                break
            outer_deadline.sleep(0.5)
        else:
            raise SetupError("owned outer Herdr viewport remained blank")
        self.save(
            "runtime-bindings.json",
            json.dumps(
                {
                    "session": self.session_name,
                    "socket_path": self.socket_path,
                    "session_dir": str(self.session_dir),
                    "tmux_session_id": self.tmux_session_id,
                    "tui_pane_id": self.tui_pane_id,
                    "private_root": str(self.private),
                    "minimal_path": self.minimal_path,
                },
                indent=2,
            ) + "\n",
        )
        self.copy_native_logs("startup")

    def copy_native_logs(self, label: str) -> None:
        if not self.session_dir:
            self.log(f"native-logs {label} unavailable session_dir=unknown")
            return
        for filename in ("herdr-client.log", "herdr-server.log", "herdr.log"):
            source = self.session_dir / filename
            if source.is_file():
                destination = f"native-{label}-{filename}"
                try:
                    self.save(destination, source.read_bytes())
                    self.log(f"native-logs {label} copied {filename} -> {destination}")
                except FileExistsError:
                    self.log(f"native-logs {label} duplicate destination {destination}")
            else:
                self.log(f"native-logs {label} missing {filename}")

    def socket_call(self, label: str, method: str, params: dict[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
        assert self.socket_path is not None
        request = {
            "id": f"hp-place-a:{self.run_id}:{label}",
            "method": method,
            "params": params,
        }
        request_bytes = json.dumps(request, separators=(",", ":")).encode() + b"\n"
        self.save(f"socket-{label}.request.json", request_bytes)
        self.log(f"socket {label} method={method} params={params!r}")
        deadline = Deadline(timeout)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(max(0.2, deadline.remaining()))
        try:
            sock.connect(self.socket_path)
            sock.sendall(request_bytes)
            data = bytearray()
            while b"\n" not in data and deadline.remaining() > 0:
                sock.settimeout(max(0.2, deadline.remaining()))
                chunk = sock.recv(262144)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > 32 * 1024 * 1024:
                    raise SetupError(f"{label}: socket response too large")
        except OSError as error:
            raise SetupError(f"{label}: public socket request failed: {error}") from None
        finally:
            sock.close()
        if b"\n" not in data:
            self.save(f"socket-{label}.response.raw", bytes(data))
            raise SetupError(f"{label}: public socket request returned no complete response")
        line, _, remainder = bytes(data).partition(b"\n")
        if remainder:
            self.save(f"socket-{label}.unexpected-tail", remainder)
        self.save(f"socket-{label}.response.json", line)
        try:
            payload = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise SetupError(f"{label}: invalid socket JSON: {error}") from None
        if payload.get("id") != request["id"]:
            raise SetupError(f"{label}: socket response id mismatch")
        if "error" in payload:
            raise SetupError(f"{label}: public API error {payload['error']}")
        self.log(f"socket {label} ok")
        return payload

    def pane_read(self, label: str, pane_id: str, *, source: str = "visible", fmt: str = "text") -> tuple[dict[str, Any], str]:
        payload = self.socket_call(
            label,
            "pane.read",
            {"pane_id": pane_id, "source": source, "format": fmt, "strip_ansi": fmt == "text"},
        )
        result = _result(payload)
        read = result.get("read", result)
        if "text" not in read:
            raise SetupError(f"{label}: pane.read response has no text")
        return read, strip_ansi(read["text"]) if fmt == "text" else read["text"]

    def create_origin(self, workspace_label: str, origin_label: str) -> Origin:
        created = self.session_command(
            "workspace-create",
            ["workspace", "create", "--cwd", str(self.repo), "--label", workspace_label, "--focus"],
            allow_failure=False,
        )
        payload = _json_envelope(created.stdout)
        result = _result(payload)
        workspace = result.get("workspace")
        tab = result.get("tab")
        root_pane = result.get("root_pane")
        if not isinstance(workspace, dict) or not isinstance(tab, dict) or root_pane is None:
            raise SetupError("workspace create response missing workspace/tab/root_pane")
        workspace_id = workspace["workspace_id"]
        tab_id = tab["tab_id"]
        pane_id = root_pane["pane_id"] if isinstance(root_pane, dict) else str(root_pane)
        renamed = self.session_command(
            "origin-tab-rename", ["tab", "rename", tab_id, origin_label], allow_failure=False
        )
        _json_envelope(renamed.stdout)
        tab_payload = _json_envelope(
            self.session_command("origin-tab-get", ["tab", "get", tab_id], allow_failure=False).stdout
        )
        tab_info = _tab_from(tab_payload)
        pane_payload = _json_envelope(
            self.session_command("origin-pane-get", ["pane", "get", pane_id], allow_failure=False).stdout
        )
        pane_info = _pane_from(pane_payload)
        snap_payload = _json_envelope(
            self.session_command("origin-baseline-snapshot", ["api", "snapshot"], allow_failure=False).stdout
        )
        snap = _snapshot_from(snap_payload)
        self.session_command("origin-tab-list", ["tab", "list", "--workspace", workspace_id], allow_failure=False)
        self.session_command("origin-pane-read", ["pane", "read", pane_id, "--source", "visible", "--format", "text"], allow_failure=False)
        self.tmux_capture("origin-created-outer", allow_failure=True)
        self.tmux_capture("origin-created-outer", color=True, allow_failure=True)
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
            f"terminal={origin.terminal_id} label={origin_label}"
        )
        return origin

    def _process_info(self, label: str, pane_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["pane", "process-info", "--pane", pane_id], allow_failure=False)
        payload = _json_envelope(result.stdout)
        body = _result(payload)
        info = body.get("process_info")
        if not isinstance(info, dict):
            raise SetupError(f"{label}: no process_info")
        return info

    def _write_nvim_capture_script(self) -> Path:
        output = (self.out / "nvim-term-enter.jsonl").as_posix()
        script = self.private / "nvim-place-a-capture.vim"
        content = (
            "let &shell='/bin/sh'\n"
            "function! HpPlaceACaptureTermEnter() abort\n"
            "  let l:channel = getbufvar(bufnr('%'), '&channel')\n"
            "  if empty(l:channel) || l:channel <= 0\n"
            "    let l:channel = get(b:, 'terminal_job_id', 0)\n"
            "  endif\n"
            "  let l:pid = jobpid(l:channel)\n"
            "  if empty(l:pid) || l:pid <= 0\n"
            "    let l:pid = get(b:, 'terminal_job_pid', 0)\n"
            "  endif\n"
            "  let l:data = {'nvim_pid': getpid(), 'buffer': bufnr('%'), "
            "'channel': l:channel, 'job_pid': l:pid, 'mode': mode(1), "
            "'terminal_job_id': get(b:, 'terminal_job_id', v:null), "
            "'terminal_job_pid': get(b:, 'terminal_job_pid', v:null)}\n"
            f"  call writefile([json_encode(l:data)], '{_vim_quote(output)}', 'a')\n"
            "endfunction\n"
            "autocmd TermEnter * call HpPlaceACaptureTermEnter()\n"
        )
        with open(script, "x", encoding="utf-8") as stream:
            stream.write(content)
        script.chmod(0o600)
        self.save("nvim-capture-script.vim", content)
        return script

    def start_neovim(self, origin: Origin) -> dict[str, Any]:
        # Wait for the managed shell's process facts before submitting :terminal.
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            info = self._process_info(f"origin-shell-info-{index:02}", origin.pane_id)
            if info.get("shell_pid") and info.get("foreground_processes"):
                break
            deadline.sleep(0.5)
        else:
            raise SetupError("origin managed shell did not present a foreground process")
        script = self._write_nvim_capture_script()
        argv = [
            self.nvim_bin,
            "--clean",
            "--cmd",
            f"source {script.as_posix()}",
            "-c",
            "terminal",
            "-c",
            "startinsert",
        ]
        import shlex
        command = shlex.join(argv)
        self.save("neovim-launch-command.txt", command + "\n")
        self.session_command("origin-nvim-run", ["pane", "run", origin.pane_id, command], allow_failure=False)
        callback_path = self.out / "nvim-term-enter.jsonl"
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        callback = None
        pane_text = ""
        outer_text = ""
        while deadline.remaining() > 0:
            index += 1
            info = self._process_info(f"origin-nvim-process-{index:02}", origin.pane_id)
            try:
                lines = callback_path.read_text(encoding="utf-8").splitlines()
                for line in reversed(lines):
                    parsed = json.loads(line)
                    if isinstance(parsed, dict) and parsed.get("nvim_pid") and parsed.get("job_pid"):
                        callback = parsed
                        break
            except (OSError, ValueError):
                callback = None
            _, pane_text = self.pane_read(f"origin-nvim-pane-{index:02}", origin.pane_id)
            outer = self.tmux_capture(f"origin-nvim-outer-{index:02}", allow_failure=True)
            outer_text = strip_ansi(outer.stdout)
            foreground = info.get("foreground_processes", [])
            fg_match = any(
                process.get("pid") == (callback or {}).get("nvim_pid")
                or "nvim" in str(process.get("name", "")).lower()
                or any("nvim" in part for part in (process.get("argv") or []))
                for process in foreground
            )
            if (
                callback
                and "t" in str(callback.get("mode", ""))
                and "TERMINAL" in pane_text
                and "TERMINAL" in outer_text
                and fg_match
            ):
                self.save("nvim-term-enter.selected.json", json.dumps(callback, indent=2) + "\n")
                self.save("origin-nvim-mode-before.txt", pane_text)
                self.log(
                    f"neovim terminal-mode nvim_pid={callback['nvim_pid']} job_pid={callback['job_pid']} "
                    f"channel={callback.get('channel')} mode={callback.get('mode')!r}"
                )
                break
            deadline.sleep(0.5)
        else:
            self.save("origin-nvim-mode-timeout.txt", pane_text)
            self.save("origin-nvim-outer-timeout.txt", outer_text)
            raise SetupError("real clean Neovim input-active terminal was not established/rendered")
        self.tmux_capture("origin-nvim-baseline-outer", allow_failure=False)
        self.tmux_capture("origin-nvim-baseline-outer", color=True, allow_failure=False)
        self.pane_read("origin-nvim-baseline-pane", origin.pane_id)
        self.callback = callback
        return callback

    def start_focus_subscription(self) -> EventsSubscription:
        self.subscription = EventsSubscription(self)
        self.save("event-subscription.started.json", json.dumps({"run_id": self.run_id, "time": time.time()}) + "\n")
        return self.subscription

    def _store_for_socket(self) -> Path:
        assert self.socket_path is not None
        info = os.stat(self.socket_path)
        key = f"{os.path.realpath(self.socket_path)}:{info.st_dev}:{info.st_ino}"
        digest = hashlib.sha256(key.encode()).hexdigest()[:24]
        return self.private / "runtime" / "hp" / digest

    def assert_no_hp_state(self) -> None:
        self.store_path = self._store_for_socket()
        if self.store_path.exists():
            raise SetupError(f"fresh private hp state unexpectedly exists: {self.store_path}")
        self.log(f"hp-store absent before submit path={self.store_path}")

    def build_hp_command(self) -> str:
        path_dirs = self.minimal_path
        env_pairs = [
            "/usr/bin/env",
            f"HOME={self.private / 'home'}",
            f"XDG_RUNTIME_DIR={self.private / 'runtime'}",
            f"XDG_CONFIG_HOME={self.private / 'xdg_config'}",
            f"XDG_CACHE_HOME={self.private / 'xdg_cache'}",
            f"XDG_STATE_HOME={self.private / 'xdg_state'}",
            f"PI_CODING_AGENT_DIR={self.private / 'pi-agent'}",
            "PI_TELEMETRY=0",
            "PI_OFFLINE=1",
            f"PATH={path_dirs}",
            self.hp_bin,
            "run",
            self.pi_bin,
            "--no-env",
            "--offline",
            "--no-session",
            "--no-extensions",
            "--no-skills",
            "--no-prompt-templates",
            "--no-themes",
            "--no-context-files",
            "--verbose",
        ]
        import shlex
        return shlex.join(env_pairs) + " 2> " + shlex.quote(str(self.private / "hp-client.stderr"))

    def copy_hp_stderr(self, label: str) -> None:
        path = self.private / "hp-client.stderr"
        if not path.is_file():
            return
        try:
            self.save(f"hp-client-{label}.stderr", path.read_bytes())
            self.log(f"hp-client stderr archived label={label} bytes={path.stat().st_size}")
        except FileExistsError:
            pass

    def submit_hp(self, origin: Origin) -> str:
        command = self.build_hp_command()
        self.save("submitted-command.txt", command + "\n")
        self.log(f"submit candidate command={command}")
        text = self.session_command("submit-hp-text", ["pane", "send-text", origin.pane_id, command], allow_failure=False)
        self.log(f"submit-hp-text disposition status={text.returncode}")
        enter = self.session_command("submit-hp-enter", ["pane", "send-keys", origin.pane_id, "enter"], allow_failure=False)
        self.log(f"submit-hp-enter disposition status={enter.returncode}")
        return command

    def archive_hp_state(self, label: str) -> dict[str, Any]:
        if not self.store_path or not self.store_path.exists():
            return {}
        saved: dict[str, str] = {}
        candidates = [
            "associations.json", "helper.json", "counter.json",
            "reconcile-status.json", "focus-status.json",
        ]
        session_files = []
        for name in candidates:
            path = self.store_path / name
            if path.is_file():
                session_files.append((name, path))
        runs_dir = self.store_path / "runs"
        if runs_dir.is_dir():
            for run_dir in sorted(runs_dir.iterdir()):
                if not run_dir.is_dir():
                    continue
                for name in (
                    "run.json", "config.json", "supervisor.json", "ready.json",
                    "controller.json", "presentation-warning.json", "failure.json",
                    "withdrawn.json", "result.json",
                ):
                    path = run_dir / name
                    if path.is_file():
                        session_files.append((f"run-{run_dir.name}-{name}", path))
        for name, path in session_files:
            destination = f"hp-state-{label}-{name}"
            try:
                self.save(destination, path.read_bytes())
                saved[str(path.relative_to(self.store_path))] = destination
            except (OSError, FileExistsError) as error:
                self.log(f"hp-state archive skipped {name}: {error}")
        self.save(f"hp-state-{label}-index.json", json.dumps(saved, indent=2) + "\n")
        return saved

    def wait_for_hp_state(self) -> dict[str, Any]:
        assert self.store_path is not None and self.origin is not None
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            runs = []
            runs_dir = self.store_path / "runs"
            if runs_dir.is_dir():
                for run_dir in sorted(runs_dir.iterdir()):
                    if not run_dir.is_dir():
                        continue
                    run = self._read_json(run_dir / "run.json")
                    config = self._read_json(run_dir / "config.json")
                    ready = self._read_json(run_dir / "ready.json")
                    controller = self._read_json(run_dir / "controller.json")
                    runs.append({
                        "path": run_dir,
                        "run": run,
                        "config": config,
                        "ready": ready,
                        "controller": controller,
                    })
            _, pane_text = self.pane_read(f"hp-wait-pane-{index:02}", self.origin.pane_id)
            self.log(
                f"hp-wait index={index} run_dirs={len(runs)} "
                f"ready={sum(bool(r['ready']) for r in runs)} "
                f"controller={sum(bool(r['controller']) for r in runs)}"
            )
            if len(runs) == 1:
                state = runs[0]
                run, config, ready, controller = state["run"], state["config"], state["ready"], state["controller"]
                result_path = state["path"] / "result.json"
                failure_path = state["path"] / "failure.json"
                withdrawn_path = state["path"] / "withdrawn.json"
                if controller is None and any(path.is_file() for path in (result_path, failure_path, withdrawn_path)):
                    self.archive_hp_state("early-failure")
                    self.copy_hp_stderr("early-failure")
                    self.save("hp-wait-early-pane.txt", pane_text)
                    self.tmux_capture("hp-wait-early-outer", allow_failure=True)
                    details = {
                        "result": self._read_json(result_path),
                        "failure": self._read_json(failure_path),
                        "withdrawn": self._read_json(withdrawn_path),
                    }
                    self.save("hp-wait-early-details.json", json.dumps(details, indent=2) + "\n")
                    raise SetupError("hp launch ended before controller establishment: " + json.dumps(details, default=str))
                if (
                    isinstance(run, dict)
                    and isinstance(config, dict)
                    and isinstance(ready, dict)
                    and isinstance(controller, dict)
                ):
                    if (
                        run.get("id")
                        and run.get("id") == config.get("id") == ready.get("run_id")
                        and run.get("origin_tab_id") == self.origin.tab_id
                        and _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"])
                        and _live_process(ready["child"]["pid"], ready["child"]["start"])
                        and _live_process(controller["process"]["pid"], controller["process"]["start"])
                    ):
                        self.hp_state = state
                        self.archive_hp_state("established")
                        self.save("hp-wait-established.json", json.dumps({"index": index, "run": run}, indent=2) + "\n")
                        return state
            deadline.sleep(0.5)
        self.archive_hp_state("timeout")
        self.copy_hp_stderr("timeout")
        self.save("hp-wait-timeout-pane.txt", pane_text)
        self.tmux_capture("hp-wait-timeout-outer", allow_failure=True)
        raise SetupError("hp run/config/ready/controller state did not establish within 30s")

    def _read_json(self, path: Path) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def verify_lineage(self) -> dict[str, Any]:
        assert self.origin is not None and self.subscription is not None
        state = self.hp_state
        run, config, ready, controller = state["run"], state["config"], state["ready"], state["controller"]
        A = ready["child"]
        Hs = ready["supervisor"]
        Hc = controller["process"]
        N_pid = self.callback["nvim_pid"]
        J_pid = self.callback["job_pid"]
        rows = _all_stat_rows()
        records: dict[int, dict[str, Any]] = {}
        for root in (A["pid"], Hs["pid"], Hc["pid"], N_pid, J_pid):
            for pid in _process_subtree(rows, root):
                record = _process_record(rows, pid)
                if record:
                    records[pid] = record
        for pid in _ancestors(rows, Hc["pid"]):
            record = _process_record(rows, pid)
            if record:
                records[pid] = record
        ancestors = _ancestors(rows, Hc["pid"])
        subtree_a = _process_subtree(rows, A["pid"])
        subtree_hs = _process_subtree(rows, Hs["pid"])
        subtree_n = _process_subtree(rows, N_pid)
        candidates = []
        for pid in subtree_a:
            record = records.get(pid) or _process_record(rows, pid)
            if not record or record["state"] == "Z":
                continue
            joined = " ".join(record["cmdline"])
            if ("tsx" in joined or "cli.ts" in joined) and ("coding-agent" in joined or "cli.ts" in joined):
                candidates.append(record)
        node_present = any(
            "node" in Path(record["cmdline"][0]).name.lower() or "node" in " ".join(record["cmdline"]).lower()
            for record in (records.get(pid) or _process_record(rows, pid) for pid in subtree_a)
            if record
        )
        pi_launcher = any(
            "/home/ir/Software/pi" in " ".join(record["cmdline"]) or record["cmdline"] and Path(record["cmdline"][0]).name == "pi"
            for record in (records.get(pid) or _process_record(rows, pid) for pid in subtree_a)
            if record
        )
        lineage = {
            "run_id": run["id"],
            "Hs": Hs,
            "A": A,
            "Hc": Hc,
            "N": self.callback,
            "J_pid": J_pid,
            "ancestors_of_Hc": ancestors,
            "subtree_A": subtree_a,
            "subtree_Hs": subtree_hs,
            "subtree_N": subtree_n,
            "records": list(records.values()),
            "tsx_node_candidates": candidates,
            "node_present": node_present,
            "pi_launcher_present": pi_launcher,
        }
        self.save("process-lineage.json", json.dumps(lineage, indent=2) + "\n")
        if J_pid not in ancestors or N_pid not in ancestors:
            raise SetupError(f"Hc ancestry does not include real job J={J_pid} and Neovim N={N_pid}")
        if not candidates or not node_present or not pi_launcher:
            raise SetupError("live original pi launcher/tsx Node lineage was not established")
        if controller.get("pane_id") != self.origin.pane_id or controller.get("terminal_id") != self.origin.terminal_id:
            raise SetupError("hp controller records a different host pane/terminal")
        return lineage

    def _native_ui(self, text: str) -> bool:
        clean = strip_ansi(text)
        return bool(re.search(r"pi v\d+\.\d+", clean, re.IGNORECASE)) and "interrupt" in clean.lower()

    def wait_native_ui(self, P: str, C: str) -> tuple[str, str]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        p_text = c_text = ""
        while deadline.remaining() > 0:
            index += 1
            _, p_text = self.pane_read(f"native-ui-{index:02}-backing", P)
            _, c_text = self.pane_read(f"native-ui-{index:02}-origin", C)
            self.log(
                f"native-ui poll index={index} backing_ui={self._native_ui(p_text)} "
                f"origin_ui={self._native_ui(c_text)}"
            )
            if self._native_ui(p_text) and self._native_ui(c_text):
                self.tmux_capture("before-marker-outer", allow_failure=True)
                self.save("before-marker-backing.txt", p_text)
                self.save("before-marker-origin.txt", c_text)
                return p_text, c_text
            deadline.sleep(0.5)
        self.tmux_capture("native-ui-timeout-outer", allow_failure=True)
        self.save("native-ui-timeout-backing.txt", p_text)
        self.save("native-ui-timeout-origin.txt", c_text)
        raise SetupError("native pi header/editor did not become visible in both backing and origin within 30s")

    def send_marker(self, origin: Origin) -> str:
        marker = f"HpPlaceA{self.run_id.upper()}Z"
        self.save("typed-marker.txt", marker + "\n")
        self.session_command("marker-text", ["pane", "send-text", origin.pane_id, marker], allow_failure=False)
        self.log(f"marker typed without Enter marker={marker}")
        return marker

    def wait_marker_ui(self, P: str, C: str, marker: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        summary: dict[str, Any] = {"marker": marker, "seen": {}}
        while deadline.remaining() > 0:
            index += 1
            _, p_text = self.pane_read(f"marker-{index:02}-backing", P)
            _, c_text = self.pane_read(f"marker-{index:02}-origin", C)
            outer = self.tmux_capture(f"marker-{index:02}-outer", allow_failure=True)
            o_text = strip_ansi(outer.stdout)
            seen = {
                "backing": marker in p_text,
                "origin": marker in c_text,
                "outer": marker in o_text,
                "backing_ui": self._native_ui(p_text),
                "origin_ui": self._native_ui(c_text),
            }
            summary["seen"] = seen
            summary["last_index"] = index
            self.log(f"marker poll index={index} seen={seen}")
            if all(seen.values()):
                summary["settled"] = True
                self.save("marker-settled-backing.txt", p_text)
                self.save("marker-settled-origin.txt", c_text)
                self.save("marker-settled-outer.txt", o_text)
                return summary
            deadline.sleep(0.5)
        summary["settled"] = False
        self.save("marker-timeout-backing.txt", p_text)
        self.save("marker-timeout-origin.txt", c_text)
        self.save("marker-timeout-outer.txt", o_text)
        self.save("marker-summary.json", json.dumps(summary, indent=2) + "\n")
        return summary

    def final_capture(self, origin: Origin) -> dict[str, Any]:
        assert self.store_path is not None
        state = self.hp_state
        run, ready, controller = state["run"], state["ready"], state["controller"]
        P = run["pane_id"]
        B = run["tab_id"]
        C = origin.pane_id
        W = origin.workspace_id
        final: dict[str, Any] = {}
        final["snapshot"] = _snapshot_from(
            _json_envelope(self.session_command("final-snapshot", ["api", "snapshot"], allow_failure=False).stdout)
        )
        final["tabs"] = _result(
            _json_envelope(
                self.session_command(
                    "final-tabs", ["tab", "list", "--workspace", W], allow_failure=False
                ).stdout
            )
        ).get("tabs", [])
        final["backing_tab"] = _tab_from(
            _json_envelope(
                self.session_command("final-backing-tab", ["tab", "get", B], allow_failure=False).stdout
            )
        )
        final["backing_pane"] = _pane_from(
            _json_envelope(
                self.session_command("final-backing-pane", ["pane", "get", P], allow_failure=False).stdout
            )
        )
        final["origin_tab"] = _tab_from(
            _json_envelope(
                self.session_command("final-origin-tab", ["tab", "get", origin.tab_id], allow_failure=False).stdout
            )
        )
        final["origin_pane"] = _pane_from(
            _json_envelope(
                self.session_command("final-origin-pane", ["pane", "get", C], allow_failure=False).stdout
            )
        )
        final["backing_process"] = self._process_info("final-backing-process", P)
        final["origin_process"] = self._process_info("final-origin-process", C)
        layout_payload = self.socket_call("final-layout-export", "layout.export", {"pane_id": P})
        final["layout_export"] = _result(layout_payload)
        for label, pane in (("backing", P), ("origin", C)):
            read_text, text = self.pane_read(f"final-{label}-text", pane, fmt="text")
            read_ansi, _ = self.pane_read(f"final-{label}-ansi", pane, fmt="ansi")
            final[f"{label}_text"] = text
            final[f"{label}_read_text"] = read_text
            final[f"{label}_read_ansi"] = read_ansi
        final["outer"] = self.tmux_capture("final-outer", allow_failure=False).stdout.decode("utf-8", "replace")
        final["outer_ansi"] = self.tmux_capture("final-outer", color=True, allow_failure=False).stdout.decode("utf-8", "replace")
        self.archive_hp_state("final")
        # Fresh process lineage at the final observation boundary.
        self.save("final-ready.json", json.dumps(ready, indent=2) + "\n")
        self.save("final-controller.json", json.dumps(controller, indent=2) + "\n")
        self.save("final-run.json", json.dumps(run, indent=2) + "\n")
        self.log("final capture frozen")
        return final

    def fence_and_close_subscription(self, origin: Origin) -> dict[str, Any]:
        assert self.subscription is not None
        sub = self.subscription
        result: dict[str, Any] = {"valid": False}
        fence_pred = lambda entry: (
            entry["payload"].get("event") == "tab_renamed"
            and entry["payload"].get("data", {}).get("tab_id") == origin.tab_id
            and entry["payload"].get("data", {}).get("label") == origin.label
        )
        fence1 = fence2 = None
        for number in (1, 2):
            start = sub.snapshot_seq()
            self.session_command(
                f"fence{number}-same-label-rename",
                ["tab", "rename", origin.tab_id, origin.label],
                allow_failure=False,
            )
            deadline = Deadline(self.MAX_WAIT)
            entry = sub.wait_for(fence_pred, start, deadline)
            result[f"fence{number}"] = entry
            if entry is None:
                break
            if number == 1:
                fence1 = entry
            else:
                fence2 = entry
            self.log(
                f"fence{number} matching tab_renamed seq={entry['seq']} tab={origin.tab_id} label={origin.label}"
            )
        entries = sub.entries()
        protocol_error = sub.protocol_error
        eof = sub.eof
        sub.close()
        valid = bool(fence1 and fence2 and not protocol_error and not eof)
        result.update(
            {
                "valid": valid,
                "protocol_error": protocol_error,
                "eof_before_close": eof,
                "entries": entries,
                "total_entries": len(entries),
            }
        )
        safe_entries = [
            {
                "seq": entry["seq"],
                "arrival_monotonic": entry["arrival_monotonic"],
                "raw": entry["raw"],
            }
            for entry in entries
        ]
        self.save(
            "events-summary.json",
            json.dumps(
                {
                    "valid": valid,
                    "protocol_error": protocol_error,
                    "eof_before_close": eof,
                    "fence1_seq": fence1["seq"] if fence1 else None,
                    "fence2_seq": fence2["seq"] if fence2 else None,
                    "entries": safe_entries,
                },
                indent=2,
            ) + "\n",
        )
        result["fence1_seq"] = fence1["seq"] if fence1 else None
        result["fence2_seq"] = fence2["seq"] if fence2 else None
        return result

    def evaluate_observations(self, origin: Origin, marker: str, marker_summary: dict[str, Any], final: dict[str, Any], fence: dict[str, Any], lineage: dict[str, Any]) -> dict[str, Any]:
        run = self.hp_state["run"]
        ready = self.hp_state["ready"]
        P = run["pane_id"]
        B = run["tab_id"]
        W = origin.workspace_id
        O = origin.tab_id
        C = origin.pane_id
        observations: dict[str, Any] = {
            "marker": marker,
            "marker_summary": marker_summary,
            "stages": {},
        }
        # Stage 3: public topology, labels, workspace, original lineage, visible backing.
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
        stage3 = {
            "pane_belongs_workspace": backing_pane.get("workspace_id") == W,
            "pane_belongs_tab": backing_pane.get("tab_id") == B,
            "pane_terminal_matches": backing_pane.get("terminal_id") == run.get("terminal_id"),
            "tab_workspace_matches": backing_tab.get("workspace_id") == W,
            "tab_in_workspace_list": B in tab_ids,
            "tab_label_exact": backing_tab.get("label") == expected_backing_label(origin.label),
            "visible_outer_contains_label": expected_backing_label(origin.label) in strip_ansi(final["outer"]),
            "pane_process_supervisor_matches": backing_process.get("shell_pid") == ready["supervisor"]["pid"],
            "layout_command_matches": bool(leaf and leaf.get("command") == run.get("command")),
            "original_lineage_live": (
                _live_process(ready["child"]["pid"], ready["child"]["start"])
                and _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"])
                and bool(lineage["tsx_node_candidates"])
            ),
            "backing_native_ui": self._native_ui(final["backing_text"]),
        }
        stage3["backing_contains_marker_diagnostic"] = marker in final["backing_text"]
        stage3["matched"] = all(stage3[key] for key in (
            "pane_belongs_workspace", "pane_belongs_tab", "pane_terminal_matches",
            "tab_workspace_matches", "tab_in_workspace_list", "tab_label_exact",
            "visible_outer_contains_label", "pane_process_supervisor_matches",
            "layout_command_matches", "original_lineage_live", "backing_native_ui",
        ))
        observations["stages"]["Stage 3"] = stage3

        # Stage 4: actual origin client native display and editor input.
        def editor_region(text: str, marker_text: str) -> dict[str, Any]:
            lines = strip_ansi(text).splitlines()
            def border(line: str) -> bool:
                stripped = line.strip()
                return stripped.count("─") >= 8 and stripped.count("─") >= max(2, len(stripped) // 2)
            for row, line in enumerate(lines):
                if marker_text in line:
                    prev = lines[row - 1] if row > 0 else ""
                    nxt = lines[row + 1] if row + 1 < len(lines) else ""
                    return {
                        "row": row,
                        "line": line,
                        "previous": prev,
                        "next": nxt,
                        "bordered": border(prev) and border(nxt),
                    }
            return {"row": None, "bordered": False}
        backing_editor = editor_region(final["backing_text"], marker)
        origin_editor = editor_region(final["origin_text"], marker)
        stage4 = {
            "origin_native_ui": self._native_ui(final["origin_text"]),
            "origin_contains_marker": marker in final["origin_text"],
            "outer_contains_marker": marker in strip_ansi(final["outer"]),
            "backing_editor_region": backing_editor,
            "origin_editor_region": origin_editor,
            "same_lineage_live": stage3["original_lineage_live"],
        }
        stage4["matched"] = all(
            [
                stage4["origin_native_ui"],
                stage4["origin_contains_marker"],
                stage4["outer_contains_marker"],
                bool(backing_editor.get("bordered")),
                bool(origin_editor.get("bordered")),
                stage4["same_lineage_live"],
            ]
        )
        observations["stages"]["Stage 4"] = stage4

        # Stage 5: actual native focus publication, two-phase event tail, outer style.
        snap = final["snapshot"]
        baseline_ansi = (self.out / "origin-nvim-baseline-outer.ansi.txt").read_text(encoding="utf-8", errors="replace")
        base_matches = []
        for line in baseline_ansi.splitlines():
            base_matches.extend(_sgr_style(line, origin.label))
        final_origin_matches = []
        final_backing_matches = []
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
        style_evidence = {
            "baseline_origin_matches": base_matches,
            "final_origin_matches": final_origin_matches,
            "final_backing_matches": final_backing_matches,
            "style_matches": style_matches,
        }
        self.save("outer-focus-style.json", json.dumps(style_evidence, indent=2) + "\n")
        entries = fence.get("entries", [])
        fence1_seq = fence.get("fence1_seq")
        valid_stream = bool(fence.get("valid"))
        in_window = [
            entry for entry in entries
            if fence1_seq is not None and entry["seq"] < fence1_seq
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
        stage5 = {
            "final_public_selected_origin": public_origin_selected,
            "outer_origin_style_retained": style_matches,
            "event_subscription_valid": valid_stream,
            "event_fence1_received": fence.get("fence1_seq") is not None,
            "event_fence2_received": fence.get("fence2_seq") is not None,
            "in_window_focus_count": len(in_window),
            "in_window_backing_focus_violations": violations,
        }
        if not valid_stream or not stage5["event_fence1_received"] or not stage5["event_fence2_received"]:
            stage5["status"] = "UNVERIFIED"
        elif public_origin_selected and style_matches and not violations:
            stage5["status"] = "MATCHED"
        else:
            stage5["status"] = "CONTRADICTED"
        stage5["matched"] = stage5["status"] == "MATCHED"
        observations["stages"]["Stage 5"] = stage5
        observations["all_outcomes_matched"] = bool(
            stage3["matched"] and stage4["matched"] and stage5["matched"]
        )
        self.save("outcome-observations.json", json.dumps(observations, indent=2, default=str) + "\n")
        return observations

    def stop_owned_helper(self) -> dict[str, Any]:
        """Quiesce this fixture's exact helper before deleting its state tree.

        This is post-observation owned-resource teardown, never production or
        agent input. PID/start/socket/argv ownership must all match before a
        signal; do not hide filesystem cleanup errors with ignore_errors.
        """
        if self.store_path is None:
            return {"already_gone": True, "reason": "no hp state established"}
        helper = self._read_json(self.store_path / "helper.json")
        if not helper:
            return {"already_gone": True, "reason": "no helper published"}
        identity = helper.get("process") or {}
        pid, start = identity.get("pid"), identity.get("start")
        if not pid or not start or helper.get("socket") != self.socket_path:
            raise SetupError("refusing ambiguous helper teardown identity")
        if not _live_process(pid, start):
            return {"already_gone": True, "process": identity}
        expected = ["_helper", self.socket_path, str(self.store_path.parent)]
        argv = _proc_cmdline(pid)
        if not argv or argv[-3:] != expected or self.hp_bin not in argv:
            raise SetupError(f"refusing helper teardown: command identity changed for {pid}")
        record = {"process": identity, "socket": self.socket_path, "argv": argv}
        self.save("cleanup-helper-before.json", json.dumps(record, indent=2) + "\n")
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = Deadline(3)
        while deadline.remaining() > 0 and _live_process(pid, start):
            deadline.sleep(0.05)
        if _live_process(pid, start):
            # Recheck identity at escalation, never signal a reused PID.
            if _proc_cmdline(pid) != argv:
                raise SetupError("helper command changed before cleanup escalation")
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            deadline = Deadline(3)
            while deadline.remaining() > 0 and _live_process(pid, start):
                deadline.sleep(0.05)
        record["stopped"] = not _live_process(pid, start)
        self.save("cleanup-helper-after.json", json.dumps(record, indent=2) + "\n")
        if not record["stopped"]:
            raise SetupError("owned helper still active; private fixture retained")
        return record

    def cleanup(self) -> dict[str, Any]:
        record: dict[str, Any] = {"ok": False, "steps": {}, "errors": []}
        self.log("cleanup begin owned-resource-only")
        try:
            # Quiesce the exact fixture helper before either snapshotting or
            # deleting files it atomically republishes while the server stops.
            record["steps"]["helper"] = self.stop_owned_helper()
        except Exception as error:
            record["errors"].append(f"owned helper cleanup: {error}")
        try:
            self.archive_hp_state("cleanup")
            self.copy_hp_stderr("cleanup")
        except Exception as error:
            record["errors"].append(f"archive hp state: {error}")
        try:
            self.copy_native_logs("before-stop")
        except Exception as error:
            record["errors"].append(f"copy before stop logs: {error}")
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
                record["ok"] = not record["errors"] and delete.returncode == 0 and (
                    kill.returncode == 0 or record["steps"].get("tmux_already_gone")
                )
            else:
                record["ok"] = False
                record["remaining_resources"] = {
                    "session": self.session_name,
                    "tmux_socket": self.tmux_socket,
                    "tmux_session_id": self.tmux_session_id,
                    "socket": self.socket_path,
                    "private_root": str(self.private),
                }
        else:
            record["ok"] = True
        if record["ok"]:
            try:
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
