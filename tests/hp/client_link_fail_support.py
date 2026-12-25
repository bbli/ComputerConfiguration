"""CLIENT-LINK-FAIL real integration support.

Uses only real owned original-Herdr/Neovim/public-socket/procfs/rendered-screen
mechanics. One stable proxy directory carries both the public API socket and
the raw companion client-control socket. After the original hp attachment is
established and proven by real display/input, only that exact progressed
companion connection is genuinely closed without writing any synthetic bytes.
The listener and proxy inode stay in place. A separate ordinary hp attach is
submitted later through the same unchanged path.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from tests.hp.client_detach_support import ClientDetachRuntime
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _all_stat_rows,
    _json_envelope,
    _live_process,
    _proc_cmdline,
    _process_record,
    _process_stat,
    _process_subtree,
    _result,
    strip_ansi,
)
from tests.hp.start_attach_error_support import ControlDropProxy


LINK_FAIL_FIXTURE_SCRIPT = r'''#!/usr/bin/python3
import json, os, pathlib, secrets, select, sys, time
pid = os.getpid()
tail = pathlib.Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].split()
start = tail[19]
instance_nonce = secrets.token_hex(10)
record_dir = pathlib.Path(os.environ["CLIPI_FIXTURE_RECORD_DIR"])
trigger_path = record_dir.parent / "link-update-trigger"
token = pathlib.Path(os.environ["CLIPI_FIXTURE_TOKEN_FILE"]).read_text().strip()
def write_private(name, obj):
    tmp = record_dir / ("." + name + "-" + secrets.token_hex(4))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(json.dumps(obj) + "\n")
    os.replace(tmp, record_dir / name)
startup = {
    "pid": pid, "start": start, "nonce": instance_nonce,
    "argv": sys.argv, "cwd": os.getcwd(), "script": sys.argv[0],
    "stdin_isatty": os.isatty(0), "stdout_isatty": os.isatty(1),
    "stderr_isatty": os.isatty(2),
}
write_private(f"startup-{pid}-{instance_nonce}.json", startup)
print(f"LINKFAIL_READY:{token}:{instance_nonce}:PID={pid}:START={start}", flush=True)
count = 0
update_emitted = False
while True:
    ready, _, _ = select.select([sys.stdin], [], [], 0.1)
    if ready:
        line = sys.stdin.readline()
        if not line:
            break
        value = line.rstrip("\r\n")
        if value:
            count += 1
            write_private(f"input-{pid}-{instance_nonce}-{count:04d}.json", {
                "pid": pid, "start": start, "nonce": instance_nonce,
                "index": count, "line": value, "time": time.time(),
            })
            print(f"LINKFAIL_ECHO:{token}:{instance_nonce}:PID={pid}:START={start}:{value}", flush=True)
    if not update_emitted and trigger_path.exists():
        update_emitted = True
        marker = f"LINKFAIL_UPDATE:{token}:{instance_nonce}:PID={pid}:START={start}"
        write_private(f"update-{pid}-{instance_nonce}.json", {
            "pid": pid, "start": start, "nonce": instance_nonce,
            "time": time.time(), "marker": marker, "input_count": count,
        })
        print(marker, flush=True)
'''


class LinkCloseProxy:
    """Transparent raw companion forwarder with explicit exact-connection close."""

    def __init__(self, proxy_path: Path, target_path: str, save):
        self.proxy_path = proxy_path
        self.target_path = target_path
        self.save = save
        self.lock = threading.Lock()
        self._stop_event = threading.Event()
        self.listener: socket.socket | None = None
        self.accept_thread: threading.Thread | None = None
        self.connection_counter = 0
        self.event_counter = 0
        self.connections: dict[int, dict[str, Any]] = {}
        self.sockets: dict[int, tuple[socket.socket, socket.socket]] = {}
        self.threads: list[threading.Thread] = []

    def start(self) -> None:
        if self.proxy_path.exists():
            raise SetupError(f"client proxy socket already exists: {self.proxy_path}")
        if not Path(self.target_path).exists():
            raise SetupError(f"real Herdr client socket absent: {self.target_path}")
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.proxy_path))
        os.chmod(self.proxy_path, 0o600)
        listener.listen(64)
        listener.settimeout(0.25)
        self.listener = listener
        self.accept_thread = threading.Thread(target=self._accept_loop, name="hp-link-proxy-accept", daemon=True)
        self.accept_thread.start()
        self._record("client-link-proxy-started", {
            "proxy_path": str(self.proxy_path),
            "target_path": self.target_path,
            "time": time.time(),
        })

    def _record(self, event: str, payload: dict[str, Any]) -> None:
        with self.lock:
            self.event_counter += 1
            number = self.event_counter
        name = f"link-client-proxy-event-{number:04d}-{event}.json"
        self.save(name, json.dumps(payload, indent=2, default=str) + "\n")

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            listener = self.listener
            if listener is None:
                break
            try:
                client, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self.lock:
                self.connection_counter += 1
                number = self.connection_counter
                self.connections[number] = {
                    "connection": number,
                    "opened": time.time(),
                    "c2s_bytes": 0,
                    "s2c_bytes": 0,
                    "c2s_chunks": 0,
                    "s2c_chunks": 0,
                    "c2s_first_hex": None,
                    "s2c_first_hex": None,
                    "c2s_last_hex": None,
                    "s2c_last_hex": None,
                    "closed": False,
                    "closed_by_test": False,
                }
            thread = threading.Thread(
                target=self._serve, args=(client, number), name=f"hp-link-proxy-{number}", daemon=True
            )
            self.threads.append(thread)
            thread.start()

    def _serve(self, client: socket.socket, number: int) -> None:
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            upstream.settimeout(5)
            upstream.connect(self.target_path)
            upstream.settimeout(None)
        except OSError as error:
            for sock in (upstream, client):
                try:
                    sock.close()
                except OSError:
                    pass
            with self.lock:
                entry = self.connections[number]
                entry["closed"] = True
                entry["connect_error"] = str(error)
            return
        with self.lock:
            self.sockets[number] = (client, upstream)
            self.connections[number]["upstream_connected"] = True

        def pump(source: socket.socket, destination: socket.socket, direction: str) -> None:
            try:
                while True:
                    chunk = source.recv(65536)
                    if not chunk:
                        break
                    with self.lock:
                        entry = self.connections[number]
                        entry[f"{direction}_bytes"] += len(chunk)
                        entry[f"{direction}_chunks"] += 1
                        if entry[f"{direction}_first_hex"] is None:
                            entry[f"{direction}_first_hex"] = chunk[:512].hex()
                        entry[f"{direction}_last_hex"] = chunk[-256:].hex()
                        first = entry[f"{direction}_chunks"] == 1
                    if first:
                        self._record("client-link-real-bytes", {
                            "connection": number,
                            "direction": direction,
                            "length": len(chunk),
                            "bytes_hex": chunk[:512].hex(),
                            "time": time.time(),
                            "forwarded_unchanged": True,
                        })
                    destination.sendall(chunk)
                try:
                    destination.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
            except OSError:
                pass

        c2s = threading.Thread(target=pump, args=(client, upstream, "c2s"), daemon=True)
        s2c = threading.Thread(target=pump, args=(upstream, client, "s2c"), daemon=True)
        c2s.start()
        s2c.start()
        c2s.join()
        s2c.join()
        for sock in (client, upstream):
            try:
                sock.close()
            except OSError:
                pass
        with self.lock:
            self.connections[number]["closed"] = True
            self.connections[number]["closed_time"] = time.time()

    def _public_stats(self, entry: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in entry.items() if key not in ("closed_by_test",)}

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            entries = [dict(entry) for entry in self.connections.values()]
        return {
            "proxy_path": str(self.proxy_path),
            "target_path": self.target_path,
            "connections": self.connection_counter,
            "entries": entries,
            "captured_at": time.time(),
        }

    def wait_progressed_connection(self, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                candidates = [
                    dict(entry) for entry in self.connections.values()
                    if entry.get("upstream_connected")
                    and not entry.get("closed")
                    and entry.get("c2s_bytes", 0) > 0
                    and entry.get("s2c_bytes", 0) > 0
                ]
            if candidates:
                candidates.sort(key=lambda item: item["connection"])
                selected = candidates[0]
                self.save("stage2-progressed-control-connection.json", json.dumps(selected, indent=2) + "\n")
                return selected
            time.sleep(0.1)
        raise SetupError("active raw companion connection did not progress real bytes in both directions")

    def close_connection(self, connection_number: int) -> dict[str, Any]:
        with self.lock:
            entry = self.connections.get(connection_number)
            sockets = self.sockets.get(connection_number)
            if not entry or not sockets:
                raise SetupError(f"unknown companion connection: {connection_number}")
            if entry.get("closed") or entry.get("closed_by_test"):
                raise SetupError(f"companion connection already closed: {connection_number}")
            if entry.get("c2s_bytes", 0) <= 0 or entry.get("s2c_bytes", 0) <= 0:
                raise SetupError("refusing to close companion connection that never progressed both directions")
            entry["close_started_by_test"] = time.time()
            entry["closed_by_test"] = True
            client, upstream = sockets
        for sock in (client, upstream):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        wait_until = time.monotonic() + 2.0
        while time.monotonic() < wait_until:
            with self.lock:
                if self.connections[connection_number].get("closed"):
                    break
            time.sleep(0.02)
        with self.lock:
            result = dict(self.connections[connection_number])
            if not result.get("closed"):
                result["closed"] = True
                result["closed_time"] = time.time()
                self.connections[connection_number]["closed"] = True
                self.connections[connection_number]["closed_time"] = result["closed_time"]
        result["synthetic_bytes_written"] = 0
        result["closed_by_owned_proxy_after_progress"] = bool(
            result.get("closed_by_test") and result.get("c2s_bytes", 0) > 0 and result.get("s2c_bytes", 0) > 0
        )
        self.save("stage3-established-link-closed.json", json.dumps(result, indent=2, default=str) + "\n")
        self._record("client-control-connection-closed-by-test", result)
        return result

    def stop(self) -> dict[str, Any]:
        self._stop_event.set()
        if self.listener is not None:
            try:
                self.listener.close()
            except OSError:
                pass
        if self.accept_thread is not None:
            self.accept_thread.join(timeout=2)
        with self.lock:
            sockets = list(self.sockets.values())
        for client, upstream in sockets:
            for sock in (client, upstream):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
        if self.proxy_path.exists():
            try:
                self.proxy_path.unlink()
            except OSError as error:
                raise SetupError(f"could not remove owned client proxy socket: {error}") from None
        return self.snapshot()


class ClientLinkFailRuntime(ClientDetachRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.proxy_session_dir = self.private / "proxy-session"
        self.proxy_path = self.proxy_session_dir / "herdr.sock"
        self.client_proxy_path = self.proxy_session_dir / "herdr-client.sock"
        self.proxy: ControlDropProxy | None = None
        self.client_proxy: LinkCloseProxy | None = None
        self.proxy_store: Path | None = None
        self.proxy_info: dict[str, Any] | None = None
        self.update_trigger = self.private / "link-update-trigger"
        self.failed_stderr = self.private / "link-fail.stderr"
        self.failed_status = self.private / "link-fail.status"
        self.failed_marker = f"__HP_LINKFAIL_FAILED_{self.run_id.upper()}_RC="
        self.fixture_pi.write_text(LINK_FAIL_FIXTURE_SCRIPT, encoding="utf-8")
        self.fixture_pi.chmod(0o755)
        self.fixture_source = LINK_FAIL_FIXTURE_SCRIPT
        self.argsv = []
        self.allow_current_controller = False
        self._write_link_fail_identity()

    @staticmethod
    def normalized(text: str) -> str:
        value = text.replace("│", " ").replace("─", " ")
        return re.sub(r"\s+", " ", strip_ansi(value))

    def _write_link_fail_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "client_link_fail_support.py",
            self.repo / "tests" / "hp" / "test_client_link_fail.py",
        ):
            if path.is_file():
                extra[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        except Exception:
            head = None
        self.save(
            "client-link-fail-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "client_link_fail_files_sha256": extra,
                    "scenario": "CLIENT-LINK-FAIL",
                },
                indent=2,
            )
            + "\n",
        )

    def hp_bound_command(self, args: list[str] | None = None) -> str:
        assert self.proxy_path is not None
        command = shlex.join([self.hp_bin, *(args or [])])
        return f"HERDR_SOCKET_PATH={shlex.quote(str(self.proxy_path))} {command}"

    def build_hp_command(self) -> str:
        self.save("intended-argv.json", json.dumps([], indent=2) + "\n")
        return self.hp_bound_command([])

    def failed_command(self) -> str:
        command = self.build_hp_command()
        stderr_q = shlex.quote(str(self.failed_stderr))
        status_q = shlex.quote(str(self.failed_status))
        marker = self.failed_marker
        full = (
            f"{command} 2> {stderr_q}; rc=$?; cat {stderr_q} >&2; "
            f"printf '%s\\n' \"$rc\" > {status_q}; printf '{marker}%s__\\n' \"$rc\""
        )
        self.save("failed-hp-submitted-command.txt", full + "\n")
        return full

    # ---------- proxy / state ----------
    def start_proxy(self) -> dict[str, Any]:
        assert self.socket_path is not None
        self.proxy_session_dir.mkdir(mode=0o700, exist_ok=True)
        proxy = ControlDropProxy(self.proxy_path, self.socket_path, self.save)
        proxy.start()
        self.proxy = proxy
        client_target = str(Path(self.socket_path).with_name("herdr-client.sock"))
        client_proxy = LinkCloseProxy(self.client_proxy_path, client_target, self.save)
        client_proxy.start()
        self.client_proxy = client_proxy
        stat_result = os.stat(self.proxy_path)
        dir_stat = os.stat(self.proxy_session_dir)
        key = f"{os.path.realpath(self.proxy_path)}:{stat_result.st_dev}:{stat_result.st_ino}"
        digest = hashlib.sha256(key.encode()).hexdigest()[:24]
        self.proxy_store = self.private / "runtime" / "hp" / digest
        self.store_path = self.proxy_store
        if self.proxy_store.exists():
            raise SetupError("fresh proxy hp store unexpectedly exists after bind")
        info = {
            "proxy_path": str(self.proxy_path),
            "proxy_dev": stat_result.st_dev,
            "proxy_ino": stat_result.st_ino,
            "proxy_session_dir": str(self.proxy_session_dir),
            "proxy_session_dir_dev": dir_stat.st_dev,
            "proxy_session_dir_ino": dir_stat.st_ino,
            "proxy_store": str(self.proxy_store),
            "target_path": self.socket_path,
            "baseline_methods": proxy.snapshot()["method_names"],
            "time": time.time(),
        }
        self.proxy_info = info
        self.save("proxy-baseline.json", json.dumps(info, indent=2, default=str) + "\n")
        forward = self.verify_proxy_forward("proxy-baseline-forward")
        info["baseline_workspace_list_ok"] = True
        info["forward"] = forward
        self.save("proxy-baseline-forward-check.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def assert_no_hp_state(self) -> None:
        assert self.proxy_store is not None
        self.store_path = self.proxy_store
        if self.proxy_store.exists():
            raise SetupError(f"fresh proxy hp state unexpectedly exists: {self.proxy_store}")
        if self.update_trigger.exists():
            raise SetupError("agent update trigger unexpectedly exists before launch")

    def verify_proxy_forward(self, label: str) -> dict[str, Any]:
        assert self.proxy_path is not None
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(10)
        try:
            sock.connect(str(self.proxy_path))
            request_id = f"{label}-{self.run_id}"
            req = {"id": request_id, "method": "workspace.list", "params": {}}
            sock.sendall(json.dumps(req, separators=(",", ":")).encode() + b"\n")
            data = bytearray()
            while b"\n" not in data:
                chunk = sock.recv(65536)
                if not chunk:
                    raise SetupError(f"{label}: proxy EOF")
                data.extend(chunk)
            raw = bytes(data).split(b"\n", 1)[0]
            envelope = _json_envelope(raw)
            if not isinstance(_result(envelope), dict):
                raise SetupError(f"{label}: proxy workspace.list failed")
            stat_result = os.stat(self.proxy_path)
            info = {
                "label": label,
                "time": time.time(),
                "proxy_path": str(self.proxy_path),
                "proxy_dev": stat_result.st_dev,
                "proxy_ino": stat_result.st_ino,
                "workspace_list_ok": True,
                "response": envelope,
            }
            self.save(f"{label}.json", json.dumps(info, indent=2, default=str) + "\n")
            return info
        finally:
            sock.close()

    def proxy_inode_check(self, label: str) -> dict[str, Any]:
        assert self.proxy_path is not None and self.proxy_info is not None
        stat_result = os.stat(self.proxy_path)
        dir_stat = os.stat(self.proxy_session_dir)
        info = {
            "label": label,
            "proxy_path": str(self.proxy_path),
            "baseline_dev": self.proxy_info.get("proxy_dev"),
            "baseline_ino": self.proxy_info.get("proxy_ino"),
            "current_dev": stat_result.st_dev,
            "current_ino": stat_result.st_ino,
            "unchanged_inode": (
                stat_result.st_dev == self.proxy_info.get("proxy_dev")
                and stat_result.st_ino == self.proxy_info.get("proxy_ino")
            ),
            "dir_unchanged": (
                dir_stat.st_dev == self.proxy_info.get("proxy_session_dir_dev")
                and dir_stat.st_ino == self.proxy_info.get("proxy_session_dir_ino")
            ),
        }
        self.save(f"{label}-proxy-inode-check.json", json.dumps(info, indent=2) + "\n")
        return info

    def proxy_snapshot(self, label: str) -> dict[str, Any]:
        info = {
            "label": label,
            "time": time.time(),
            "api": self.proxy.snapshot() if self.proxy else None,
            "client": self.client_proxy.snapshot() if self.client_proxy else None,
        }
        self.save(f"{label}-proxy-snapshot.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def wait_progressed_connection(self) -> dict[str, Any]:
        assert self.client_proxy is not None
        return self.client_proxy.wait_progressed_connection(self.MAX_WAIT)

    def induce_link_close(self, connection_number: int) -> dict[str, Any]:
        assert self.client_proxy is not None
        fault = self.client_proxy.close_connection(connection_number)
        self.save("stage3-link-fault-witness.json", json.dumps(fault, indent=2, default=str) + "\n")
        return fault

    # ---------- launch / failure / shell ----------
    def submit_wrapped_launch(self, origin: Origin) -> str:
        command = self.failed_command()
        self.submit_line(origin, command, "stage2-hp-launch")
        return command

    def wait_failed_return(self, origin: Origin) -> dict[str, Any]:
        marker = self.failed_marker
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_pane = ""
        last_outer = ""
        while deadline.remaining() > 0:
            index += 1
            _, last_pane = self.pane_read(f"stage4-failed-return-{index:02}-pane", origin.pane_id)
            last_outer = self.tmux_capture(
                f"stage4-failed-return-{index:02}-outer", allow_failure=True
            ).stdout.decode("utf-8", "replace")
            npane, nouter = self.normalized(last_pane), self.normalized(last_outer)
            m_pane = re.search(re.escape(marker) + r"(-?\d+)__", npane)
            m_outer = re.search(re.escape(marker) + r"(-?\d+)__", nouter)
            files_ready = (
                self.failed_stderr.is_file()
                and self.failed_status.is_file()
                and self.failed_status.stat().st_size > 0
            )
            if m_pane and m_outer and files_ready:
                status_text = self.failed_status.read_text(encoding="utf-8", errors="replace").strip()
                try:
                    status = int(status_text)
                except ValueError:
                    status = None
                stderr_bytes = self.failed_stderr.read_bytes()
                self.save("failed-hp.stderr", stderr_bytes)
                self.save("failed-hp.status.txt", status_text + "\n")
                result = {
                    "marker": marker,
                    "marker_rc_pane": int(m_pane.group(1)),
                    "marker_rc_outer": int(m_outer.group(1)),
                    "status": status,
                    "stderr_text": stderr_bytes.decode("utf-8", "replace"),
                    "pane_text": last_pane,
                    "outer": last_outer,
                    "time": time.time(),
                }
                self.save("failed-hp-return.json", json.dumps(result, indent=2, default=str) + "\n")
                return result
            deadline.sleep(0.5)
        self.save("failed-hp-timeout-pane.txt", last_pane)
        self.save("failed-hp-timeout-outer.txt", last_outer)
        raise SetupError("failed established hp invocation did not return with status/marker within 30s")

    def wait_local_tree_gone(self) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_still: list[dict[str, Any]] = []
        while deadline.remaining() > 0:
            index += 1
            still = [item for item in self.old_tree if _live_process(int(item["pid"]), str(item["start"]))]
            last_still = still
            self.log(f"link-local-release wait index={index} tree_still={len(still)}")
            if not still:
                controller = self._read_json(self.hp_state["path"] / "controller.json") if self.hp_state else None
                info = {
                    "time": time.time(),
                    "index": index,
                    "old_tree_absent": True,
                    "old_tree_size": len(self.old_tree),
                    "still_live": [],
                    "controller_record": controller,
                    "controller_record_present": controller is not None,
                    "controller_live": bool(
                        isinstance(controller, dict)
                        and isinstance(controller.get("process"), dict)
                        and _live_process(
                            controller["process"].get("pid"), controller["process"].get("start")
                        )
                    ),
                }
                self.save("stage4-local-release.json", json.dumps(info, indent=2, default=str) + "\n")
                return info
            deadline.sleep(0.25)
        info = {"old_tree_absent": False, "still_live": last_still}
        self.save("stage4-local-release-timeout.json", json.dumps(info, indent=2, default=str) + "\n")
        raise SetupError("established failed hp client/control process tree remained live: " + json.dumps(info))

    # ---------- unattached update ----------
    def trigger_agent_update(self) -> dict[str, Any]:
        if self.update_trigger.exists():
            raise SetupError("update trigger unexpectedly already exists")
        content = json.dumps({"time": time.time(), "run_id": self.run_id}) + "\n"
        with open(self.update_trigger, "x", encoding="utf-8") as stream:
            stream.write(content)
        info = {"trigger_path": str(self.update_trigger), "time": time.time(), "content": content}
        self.save("stage5-update-trigger.json", json.dumps(info, indent=2) + "\n")
        return info

    def wait_backing_marker(self, pane_id: str, marker: str, label: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = ""
        while deadline.remaining() > 0:
            index += 1
            _, last = self.pane_read(f"{label}-{index:02}-backing", pane_id, fmt="text")
            if marker in self.normalized(last):
                info = {"marker": marker, "index": index, "backing_text": last, "time": time.time()}
                self.save(f"{label}-settled.json", json.dumps(info, indent=2, default=str) + "\n")
                return info
            deadline.sleep(0.5)
        self.save(f"{label}-timeout-backing.txt", last)
        raise SetupError(f"{label}: marker {marker!r} did not appear on backing")

    @staticmethod
    def update_marker(raw: dict[str, Any]) -> str:
        # token is not available in raw; marker is written by the fixture. The
        # caller computes the exact expected marker and passes it separately.
        raise NotImplementedError

    # Marker computation needs the fixture token; expose methods using self.token.
    def ready_marker(self, raw: dict[str, Any]) -> str:
        return (
            f"LINKFAIL_READY:{self.token}:{raw['nonce']}:"
            f"PID={raw['pid']}:START={raw['start']}"
        )

    def echo_marker(self, raw: dict[str, Any], value: str) -> str:
        return (
            f"LINKFAIL_ECHO:{self.token}:{raw['nonce']}:"
            f"PID={raw['pid']}:START={raw['start']}:{value}"
        )

    def expected_update_marker(self, raw: dict[str, Any]) -> str:
        return (
            f"LINKFAIL_UPDATE:{self.token}:{raw['nonce']}:"
            f"PID={raw['pid']}:START={raw['start']}"
        )

    def wait_fixture_update_exact(self, raw: dict[str, Any]) -> dict[str, Any]:
        pid, start, nonce = int(raw["pid"]), str(raw["start"]), str(raw["nonce"])
        path = self.records / f"update-{pid}-{nonce}.json"
        marker = self.expected_update_marker(raw)
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            record = self._read_json(path)
            if isinstance(record, dict):
                checks = {
                    "pid": record.get("pid") == pid,
                    "start": str(record.get("start")) == start,
                    "nonce": record.get("nonce") == nonce,
                    "marker_matches": record.get("marker") == marker,
                }
                self.save("stage5-fixture-update-record.json", json.dumps(record, indent=2) + "\n")
                if all(checks.values()):
                    return record
                raise AssertionError("fixture update record identity mismatch: " + json.dumps(record))
            deadline.sleep(0.25)
        raise SetupError("controlled fixture did not record the autonomous post-fault update within 30s")

    # ---------- manual attach ----------
    def submit_manual_attach(self, origin: Origin) -> str:
        command = self.hp_bound_command(["attach"])
        self.save("stage6-manual-attach-command.txt", command + "\n")
        self.log(f"manual attach exact command={command}")
        self.submit_line(origin, command, "stage6-manual-attach")
        return command

    def wait_attach_controller(self, state: dict[str, Any], old_controller: dict[str, Any]) -> dict[str, Any]:
        path = state["path"] / "controller.json"
        old_proc = old_controller["process"]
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
                    current.get("pane_id") == self.origin.pane_id
                    and current.get("terminal_id") == self.origin.terminal_id
                )
            self.log(
                f"attach-controller wait index={index} present={bool(current)} live={live} "
                f"new={new_identity} host_origin={host_new}"
            )
            if live and new_identity and host_new and current.get("token") != old_controller.get("token"):
                info = {
                    "controller": current,
                    "old_controller": old_controller,
                    "new_client_live": live,
                    "new_identity_differs": new_identity,
                    "controller_host_origin": host_new,
                    "new_token_differs": current.get("token") != old_controller.get("token"),
                }
                self.save("stage6-attach-controller.json", json.dumps(info, indent=2, default=str) + "\n")
                return info
            deadline.sleep(0.25)
        self.archive_hp_state("attach-controller-timeout")
        self.save("stage6-attach-controller-timeout.json", json.dumps({"last": last}, indent=2, default=str) + "\n")
        raise SetupError("manual hp attach did not establish a distinct live controller at the origin")

    def capture_controller_tree(self, controller: dict[str, Any], label: str) -> dict[str, Any]:
        proc = controller["process"]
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
        control_children = [
            item for item in tree
            if "terminal" in (item.get("cmdline") or [])
            and "session" in (item.get("cmdline") or [])
            and "control" in (item.get("cmdline") or [])
        ]
        info = {
            "controller": controller,
            "tree": tree,
            "control_children": control_children,
            "excluded_optional_helper": excluded,
            "matched": bool(tree) and bool(control_children),
        }
        self.save(f"{label}-controller-tree.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def wait_input_record_exact(self, raw: dict[str, Any], index_expected: int, line: str, label: str) -> dict[str, Any]:
        pid, start, nonce = int(raw["pid"]), str(raw["start"]), str(raw["nonce"])
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            files = self._input_files()
            if len(files) >= index_expected:
                record = self._read_json(files[index_expected - 1])
                if isinstance(record, dict):
                    checks = {
                        "pid": record.get("pid") == pid,
                        "start": str(record.get("start")) == start,
                        "nonce": record.get("nonce") == nonce,
                        "index": record.get("index") == index_expected,
                        "line": record.get("line") == line,
                    }
                    if all(checks.values()):
                        self.save(f"{label}-input-record.json", json.dumps(record, indent=2) + "\n")
                        return record
            deadline.sleep(0.25)
        raise AssertionError(f"{label}: exact fixture input record {index_expected} not observed")

    def read_input_records(self) -> list[dict[str, Any]]:
        records = []
        for path in self._input_files():
            value = self._read_json(path)
            if isinstance(value, dict):
                records.append(value)
        return records

    # ---------- exact-owned attribution ----------
    def _uses_owned_socket(self, pid: int) -> bool:
        try:
            entries = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            return False
        owned = set()
        if self.proxy_path:
            owned.add(f"HERDR_SOCKET_PATH={self.proxy_path}".encode())
        if self.socket_path:
            owned.add(f"HERDR_SOCKET_PATH={self.socket_path}".encode())
        return any(entry in owned for entry in entries)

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
        if self.allow_current_controller:
            current = self._read_json(state["path"] / "controller.json")
            if isinstance(current, dict) and isinstance(current.get("process"), dict):
                proc = current["process"]
                if proc.get("pid") and proc.get("start") and _live_process(proc.get("pid"), proc.get("start")):
                    rows = _all_stat_rows()
                    for pid in _process_subtree(rows, int(proc["pid"])):
                        record = _process_record(rows, pid)
                        if record:
                            allowed.append((int(record["pid"]), str(record["start"]), "current manual attach client/control"))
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
                    (self.proxy_path and str(self.proxy_path) in cmdtext)
                    or (self.store_path and str(self.store_path) in cmdtext)
                    or (self.socket_path and self.socket_path in cmdtext)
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
                    "reason": "unexpected owned hp/control process",
                }
            )
        return unexpected

    # ---------- cleanup ----------
    def stop_owned_helper(self) -> dict[str, Any]:
        if self.store_path is None:
            return {"already_gone": True, "reason": "no hp state"}
        helper = self._read_json(self.store_path / "helper.json")
        if not helper:
            return {"already_gone": True, "reason": "no helper published"}
        identity = helper.get("process") or {}
        pid, start = identity.get("pid"), identity.get("start")
        if not pid or not start or helper.get("socket") != str(self.proxy_path):
            raise SetupError("refusing ambiguous proxy helper teardown identity")
        if not _live_process(pid, start):
            return {"already_gone": True, "process": identity}
        expected = ["_helper", str(self.proxy_path), str(self.store_path.parent)]
        argv = _proc_cmdline(pid)
        if not argv or argv[-3:] != expected or str(self.hp_bin) not in argv:
            raise SetupError(f"refusing helper teardown: command identity changed for {pid}")
        record = {"process": identity, "socket": str(self.proxy_path), "argv": argv}
        self.save("cleanup-helper-before.json", json.dumps(record, indent=2) + "\n")
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = Deadline(3)
        while deadline.remaining() > 0 and _live_process(pid, start):
            deadline.sleep(0.05)
        if _live_process(pid, start):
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
                )
            else:
                record["ok"] = False
                record["remaining_resources"] = {
                    "session": self.session_name,
                    "tmux_socket": self.tmux_socket,
                    "socket": self.socket_path,
                    "private_root": str(self.private),
                }
        else:
            record["ok"] = True
        if self.client_proxy is not None:
            try:
                record["steps"]["client_proxy"] = self.client_proxy.stop()
            except Exception as error:
                record["errors"].append(f"client proxy stop: {error}")
                record["ok"] = False
        if self.proxy is not None:
            try:
                record["steps"]["proxy"] = self.proxy.stop()
            except Exception as error:
                record["errors"].append(f"proxy stop: {error}")
                record["ok"] = False
        if record["ok"]:
            try:
                shutil.rmtree(self.private)
                record["steps"]["private_runtime_removed"] = not self.private.exists()
            except Exception as error:
                record["ok"] = False
                record["errors"].append(f"private runtime cleanup: {error}")
        self.cleanup_result = record
        try:
            self.save("cleanup-with-proxy.json", json.dumps(record, indent=2, default=str) + "\n")
        except FileExistsError:
            pass
        return record
