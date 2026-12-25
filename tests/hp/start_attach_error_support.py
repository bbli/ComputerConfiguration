"""START-ATTACH-ERROR support: failed first attachment rolls back only the new run.

Uses the real candidate, clean Neovim origin, controlled offline external pi
fixture, a prior successful sibling B plus user shell U in one positively owned
shared backing tab, and a transparent public-socket proxy that pauses the first
terminal control request (for pre-fault observation) and drops its real response
before any frame reaches hp. Rollback proceeds over the same transparent proxy.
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

from tests.hp.mode_print_support import ModePrintRuntime
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _all_stat_rows,
    _json_envelope,
    _live_process,
    _pane_from,
    _proc_cmdline,
    _process_stat,
    _result,
    _snapshot_from,
    _tab_from,
    strip_ansi,
)


class ControlDropProxy:
    """Transparent Unix-socket forwarder for a one-shot control-response drop.

    Ordinary requests/responses are forwarded unchanged line by line. When armed,
    the first public request whose method names a terminal control/attach stream
    is recorded, held until release_control() so the caller can observe the live
    run before the fault, forwarded to the real server, and then the first real
    response line on that connection is recorded and dropped before delivery.
    No synthetic answer/error is generated; subsequent connections remain
    transparent for rollback and later invocations.
    """

    def __init__(self, proxy_path: Path, target_path: str, save):
        self.proxy_path = proxy_path
        self.target_path = target_path
        self.save = save
        self.lock = threading.Lock()
        self.armed = False
        self.control_seen_event = threading.Event()
        self.control_release_event = threading.Event()
        self.control_dropped_event = threading.Event()
        self.control_fired = False
        self.control_released = False
        self.control_dropped = False
        self.control_requests: list[dict[str, Any]] = []
        self.dropped_response: dict[str, Any] | None = None
        self.methods: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self.listener: socket.socket | None = None
        self.accept_thread: threading.Thread | None = None
        self.connections: list[socket.socket] = []
        self.event_counter = 0

    @staticmethod
    def is_control_method(method: Any) -> bool:
        if not isinstance(method, str):
            return False
        low = method.lower()
        return "terminal" in low and ("control" in low or "attach" in low)

    def start(self) -> None:
        if self.proxy_path.exists():
            raise SetupError(f"proxy socket already exists: {self.proxy_path}")
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.proxy_path))
        os.chmod(self.proxy_path, 0o600)
        listener.listen(64)
        listener.settimeout(0.25)
        self.listener = listener
        self.accept_thread = threading.Thread(target=self._accept_loop, name="hp-control-proxy-accept", daemon=True)
        self.accept_thread.start()
        self.save(
            "proxy-started.json",
            json.dumps(
                {
                    "proxy_path": str(self.proxy_path),
                    "target_path": self.target_path,
                    "armed": False,
                    "time": time.time(),
                },
                indent=2,
            )
            + "\n",
        )

    def arm(self) -> None:
        with self.lock:
            self.armed = True
            self.control_seen_event.clear()
            self.control_release_event.clear()
            self.control_dropped_event.clear()
        self._record("proxy-armed", {"armed": True, "time": time.time()})

    def release_control(self) -> None:
        with self.lock:
            self.control_released = True
        self.control_release_event.set()
        self._record("control-released-by-test", {"time": time.time()})

    def wait_control_seen(self, timeout: float = 30.0) -> bool:
        return self.control_seen_event.wait(timeout)

    def wait_control_dropped(self, timeout: float = 30.0) -> bool:
        return self.control_dropped_event.wait(timeout)

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            listener = self.listener
            if listener is None:
                break
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self.lock:
                self.connections.append(conn)
            threading.Thread(target=self._serve, args=(conn,), name="hp-control-proxy-conn", daemon=True).start()

    def _record(self, event: str, payload: dict[str, Any]) -> None:
        self.event_counter += 1
        self.save(
            f"proxy-event-{self.event_counter:04d}-{event}.json",
            json.dumps(payload, indent=2, default=str) + "\n",
        )

    def _serve(self, client: socket.socket) -> None:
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
            self._record("connect-error", {"error": str(error), "time": time.time()})
            return
        with self.lock:
            self.connections.append(upstream)
        state = {"control_connection": False}

        def client_to_server() -> None:
            try:
                reader = client.makefile("rb")
                while True:
                    line = reader.readline()
                    if not line:
                        break
                    method = request_id = params = None
                    try:
                        parsed = json.loads(line)
                        if isinstance(parsed, dict):
                            method = parsed.get("method")
                            request_id = parsed.get("id")
                            params = parsed.get("params")
                    except Exception:
                        pass
                    handled_control = False
                    with self.lock:
                        self.methods.append(
                            {"method": method, "id": request_id, "params": params, "time": time.time()}
                        )
                        if self.armed and not self.control_fired and self.is_control_method(method):
                            self.control_fired = True
                            self.armed = False
                            state["control_connection"] = True
                            handled_control = True
                            record = {
                                "id": request_id,
                                "method": method,
                                "params": params,
                                "raw": line.decode("utf-8", "replace"),
                                "time": time.time(),
                                "forwarded_to_real_server": False,
                                "held_before_forward": True,
                            }
                            self.control_requests.append(record)
                            self._record("control-request-held", record)
                    if handled_control:
                        self.control_seen_event.set()
                        self.control_release_event.wait(15.0)
                        with self.lock:
                            self.control_requests[-1]["forwarded_to_real_server"] = True
                            self.control_requests[-1]["released_at"] = time.time()
                        self._record(
                            "control-request-forwarded",
                            {
                                "id": request_id,
                                "method": method,
                                "params": params,
                                "raw": line.decode("utf-8", "replace"),
                                "forwarded_to_real_server": True,
                                "time": time.time(),
                            },
                        )
                    upstream.sendall(line)
                try:
                    upstream.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
            except OSError:
                pass

        def server_to_client() -> None:
            try:
                reader = upstream.makefile("rb")
                while True:
                    line = reader.readline()
                    if not line:
                        break
                    with self.lock:
                        control_conn = state["control_connection"]
                        drop_now = control_conn and not self.control_dropped
                        if drop_now:
                            response_obj = None
                            try:
                                parsed = json.loads(line)
                                if isinstance(parsed, dict):
                                    response_obj = parsed
                            except Exception:
                                pass
                            self.control_dropped = True
                            self.dropped_response = {
                                "response": response_obj,
                                "raw": line.decode("utf-8", "replace"),
                                "time": time.time(),
                                "delivered_to_client": False,
                                "synthetic_error_written": False,
                                "was_terminal_frame": bool(
                                    isinstance(response_obj, dict) and response_obj.get("type") == "terminal.frame"
                                ),
                            }
                            self._record("control-real-response-dropped", self.dropped_response)
                            self.control_dropped_event.set()
                    if drop_now:
                        for sock in (client, upstream):
                            try:
                                sock.shutdown(socket.SHUT_RDWR)
                            except OSError:
                                pass
                            try:
                                sock.close()
                            except OSError:
                                pass
                        break
                    client.sendall(line)
            except OSError:
                pass
            finally:
                for sock in (client, upstream):
                    try:
                        sock.close()
                    except OSError:
                        pass

        c2s = threading.Thread(target=client_to_server, name="hp-control-proxy-c2s", daemon=True)
        s2c = threading.Thread(target=server_to_client, name="hp-control-proxy-s2c", daemon=True)
        c2s.start()
        s2c.start()
        c2s.join()
        s2c.join()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "proxy_path": str(self.proxy_path),
                "target_path": self.target_path,
                "armed": self.armed,
                "control_fired": self.control_fired,
                "control_released": self.control_released,
                "control_dropped": self.control_dropped,
                "control_requests": list(self.control_requests),
                "dropped_response": self.dropped_response,
                "methods": list(self.methods),
                "method_names": [item.get("method") for item in self.methods],
                "captured_at": time.time(),
            }

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        if self.listener is not None:
            try:
                self.listener.close()
            except OSError:
                pass
        if self.accept_thread is not None:
            self.accept_thread.join(timeout=2)
        with self.lock:
            conns = list(self.connections)
        for conn in conns:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass
        if self.proxy_path.exists():
            try:
                self.proxy_path.unlink()
            except OSError as error:
                raise SetupError(f"could not remove owned proxy socket: {error}") from None
        return self.snapshot()


class ClientControlDropProxy:
    """Raw transparent forwarder for the derived herdr-client.sock.

    The first client protocol connection accepted after arm() is the attachment
    control stream. Its bytes are forwarded unchanged to the real client socket.
    The first real server bytes are recorded and dropped before delivery to hp,
    then both ends are closed. No synthetic bytes are generated. Earlier/later
    connections and all requests remain transparent.
    """

    def __init__(self, proxy_path: Path, target_path: str, save):
        self.proxy_path = proxy_path
        self.target_path = target_path
        self.save = save
        self.lock = threading.Lock()
        self.armed = False
        self.control_fired = False
        self.control_dropped = False
        self.control_released = True
        self.control_requests: list[dict[str, Any]] = []
        self.dropped_response: dict[str, Any] | None = None
        self.connection_counter = 0
        self._stop = threading.Event()
        self.listener: socket.socket | None = None
        self.accept_thread: threading.Thread | None = None
        self.connections: list[socket.socket] = []
        self.event_counter = 0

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
        self.accept_thread = threading.Thread(target=self._accept_loop, name="hp-client-proxy-accept", daemon=True)
        self.accept_thread.start()
        self._record("client-proxy-started", {"proxy_path": str(self.proxy_path), "target_path": self.target_path, "time": time.time()})

    def arm(self) -> None:
        with self.lock:
            self.armed = True
            self.control_fired = False
            self.control_dropped = False
            self.control_released = False
        self._record("client-proxy-armed", {"time": time.time()})

    def release_control(self) -> None:
        with self.lock:
            self.control_released = True
        self._record("client-control-released-by-test", {"time": time.time()})

    def wait_control_seen(self, timeout: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                if self.control_requests:
                    return True
            time.sleep(0.02)
        return False

    def wait_control_dropped(self, timeout: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                if self.control_dropped:
                    return True
            time.sleep(0.02)
        return False

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            listener = self.listener
            if listener is None:
                break
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self.lock:
                self.connection_counter += 1
                number = self.connection_counter
                self.connections.append(conn)
            threading.Thread(target=self._serve, args=(conn, number), name=f"hp-client-proxy-{number}", daemon=True).start()

    def _record(self, event: str, payload: dict[str, Any]) -> None:
        self.event_counter += 1
        self.save(
            f"client-proxy-event-{self.event_counter:04d}-{event}.json",
            json.dumps(payload, indent=2, default=str) + "\n",
        )

    def _serve(self, client: socket.socket, connection_number: int) -> None:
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
            self._record("client-connect-error", {"connection": connection_number, "error": str(error)})
            return
        with self.lock:
            self.connections.append(upstream)
            claim = self.armed and not self.control_fired
            if claim:
                self.control_fired = True
                self.armed = False
            state = {"control": claim}
        if claim:
            item = {
                "connection": connection_number,
                "time": time.time(),
                "forwarded_to_real_server": True,
                "held_before_forward": False,
                "note": "first client-protocol connection after arm; attachment control stream",
            }
            with self.lock:
                self.control_requests.append(item)
            self._record("client-control-request-connection", item)

        if claim:
            wait_deadline = time.monotonic() + 15.0
            while time.monotonic() < wait_deadline and not self._stop.is_set():
                with self.lock:
                    released = self.control_released
                if released:
                    break
                time.sleep(0.02)
            self._record("client-control-release-observed", {"connection": connection_number, "time": time.time()})

        def c2s() -> None:
            try:
                while True:
                    chunk = client.recv(65536)
                    if not chunk:
                        break
                    if state["control"]:
                        self._record(
                            "client-control-request-bytes",
                            {"connection": connection_number, "bytes_hex": chunk.hex(), "length": len(chunk), "forwarded": True, "time": time.time()},
                        )
                    upstream.sendall(chunk)
                try:
                    upstream.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
            except OSError:
                pass

        def s2c() -> None:
            try:
                while True:
                    chunk = upstream.recv(65536)
                    if not chunk:
                        break
                    drop_now = False
                    if state["control"]:
                        with self.lock:
                            if not self.control_dropped:
                                self.control_dropped = True
                                drop_now = True
                                self.dropped_response = {
                                    "connection": connection_number,
                                    "raw_hex": chunk.hex(),
                                    "length": len(chunk),
                                    "time": time.time(),
                                    "delivered_to_client": False,
                                    "synthetic_error_written": False,
                                }
                                self._record("client-control-real-response-dropped", self.dropped_response)
                    if drop_now:
                        for sock in (client, upstream):
                            try:
                                sock.shutdown(socket.SHUT_RDWR)
                            except OSError:
                                pass
                            try:
                                sock.close()
                            except OSError:
                                pass
                        break
                    client.sendall(chunk)
            except OSError:
                pass
            finally:
                for sock in (client, upstream):
                    try:
                        sock.close()
                    except OSError:
                        pass

        threads = [
            threading.Thread(target=c2s, name="hp-client-proxy-c2s", daemon=True),
            threading.Thread(target=s2c, name="hp-client-proxy-s2c", daemon=True),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "proxy_path": str(self.proxy_path),
                "target_path": self.target_path,
                "armed": self.armed,
                "control_fired": self.control_fired,
                "control_released": self.control_released,
                "control_dropped": self.control_dropped,
                "control_requests": list(self.control_requests),
                "dropped_response": self.dropped_response,
                "connections": self.connection_counter,
                "captured_at": time.time(),
            }

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        if self.listener is not None:
            try:
                self.listener.close()
            except OSError:
                pass
        if self.accept_thread is not None:
            self.accept_thread.join(timeout=2)
        with self.lock:
            conns = list(self.connections)
        for conn in conns:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass
        if self.proxy_path.exists():
            try:
                self.proxy_path.unlink()
            except OSError as error:
                raise SetupError(f"could not remove owned client proxy socket: {error}") from None
        return self.snapshot()


class StartAttachErrorRuntime(ModePrintRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.proxy_session_dir = self.private / "proxy-session"
        self.proxy_path = self.proxy_session_dir / "herdr.sock"
        self.client_proxy_path = self.proxy_session_dir / "herdr-client.sock"
        self.proxy: ControlDropProxy | None = None
        self.client_proxy: ClientControlDropProxy | None = None
        self.proxy_store: Path | None = None
        self.failed_stderr = self.private / "failed-hp.stderr"
        self.failed_status = self.private / "failed-hp.status"
        self.failed_marker = f"__HP_STARTATTACH_FAILED_{self.run_id.upper()}_RC="
        self.u_marker = f"__HP_STARTATTACH_U_{self.run_id.upper()}__"
        self.u_record: dict[str, Any] | None = None
        self.baseline: dict[str, Any] | None = None
        self.a_state: dict[str, Any] | None = None
        self.c_state: dict[str, Any] | None = None
        self._write_case_identity()

    def _write_case_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "start_attach_error_support.py",
            self.repo / "tests" / "hp" / "test_start_attach_error.py",
        ):
            if path.is_file():
                extra[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        except Exception:
            head = None
        self.save(
            "start-attach-error-source-identity.json",
            json.dumps(
                {**identity, "git_head": head, "start_attach_error_files_sha256": extra, "scenario": "START-ATTACH-ERROR"},
                indent=2,
            )
            + "\n",
        )

    # ---------- public helpers ----------
    def _snapshot(self, label: str) -> dict[str, Any]:
        result = self.session_command(label, ["api", "snapshot"], allow_failure=False)
        return _snapshot_from(_json_envelope(result.stdout))

    def _tabs(self, label: str, workspace_id: str) -> list[dict[str, Any]]:
        result = self.session_command(label, ["tab", "list", "--workspace", workspace_id], allow_failure=False)
        return _result(_json_envelope(result.stdout)).get("tabs", [])

    def _panes(self, label: str, workspace_id: str) -> list[dict[str, Any]]:
        result = self.session_command(label, ["pane", "list", "--workspace", workspace_id], allow_failure=False)
        return _result(_json_envelope(result.stdout)).get("panes", [])

    def _tab_get(self, label: str, tab_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["tab", "get", tab_id], allow_failure=False)
        return _tab_from(_json_envelope(result.stdout))

    def _pane_get(self, label: str, pane_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["pane", "get", pane_id], allow_failure=False)
        return _pane_from(_json_envelope(result.stdout))

    def _agents(self, label: str) -> list[dict[str, Any]]:
        result = self.session_command(label, ["agent", "list"], allow_failure=False)
        return _result(_json_envelope(result.stdout)).get("agents", [])

    def _wait_marker_everywhere(self, pane_id: str, origin_pane_id: str, marker: str, label: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = {"backing": "", "origin": "", "outer": ""}
        while deadline.remaining() > 0:
            index += 1
            _, backing = self.pane_read(f"{label}-{index:02}-backing", pane_id)
            _, origin = self.pane_read(f"{label}-{index:02}-origin", origin_pane_id)
            outer = strip_ansi(self.tmux_capture(f"{label}-{index:02}-outer", allow_failure=True).stdout)
            seen = {
                "backing": marker in self.normalized(backing),
                "origin": marker in self.normalized(origin),
                "outer": marker in self.normalized(outer),
            }
            last = {"backing": backing, "origin": origin, "outer": outer}
            self.log(f"{label} poll={index} seen={seen}")
            if all(seen.values()):
                self.save(f"{label}-settled-backing.txt", backing)
                self.save(f"{label}-settled-origin.txt", origin)
                self.save(f"{label}-settled-outer.txt", outer)
                return {"marker": marker, "seen": seen, "settled": True, "last_index": index}
            deadline.sleep(0.5)
        self.save(f"{label}-timeout.json", json.dumps(last, indent=2, default=str) + "\n")
        raise SetupError(f"{label} marker {marker!r} did not settle in backing/origin/outer")

    def _wait_pane_marker(self, pane_id: str, marker: str, label: str) -> str:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = ""
        while deadline.remaining() > 0:
            index += 1
            _, last = self.pane_read(f"{label}-{index:02}-pane", pane_id)
            if marker in self.normalized(last):
                self.save(f"{label}-settled-pane.txt", last)
                return last
            deadline.sleep(0.5)
        raise SetupError(f"{label} marker {marker!r} did not appear in pane {pane_id}; last={last[-500:]!r}")

    def _submit_to_pane(self, pane_id: str, line: str, label: str) -> None:
        self.save(f"{label}-line.txt", line + "\n")
        text = self.session_command(f"{label}-text", ["pane", "send-text", pane_id, line], allow_failure=False)
        self.log(f"{label}-text disposition status={text.returncode}")
        enter = self.session_command(f"{label}-enter", ["pane", "send-keys", pane_id, "enter"], allow_failure=False)
        self.log(f"{label}-enter disposition status={enter.returncode}")

    # ---------- proxy / state ----------
    def start_proxy(self) -> dict[str, Any]:
        assert self.socket_path is not None
        self.proxy_session_dir.mkdir(mode=0o700, exist_ok=True)
        proxy = ControlDropProxy(self.proxy_path, self.socket_path, self.save)
        proxy.start()
        self.proxy = proxy
        client_target = str(Path(self.socket_path).with_name("herdr-client.sock"))
        client_proxy = ClientControlDropProxy(self.client_proxy_path, client_target, self.save)
        client_proxy.start()
        self.client_proxy = client_proxy
        stat_result = os.stat(self.proxy_path)
        key = f"{os.path.realpath(self.proxy_path)}:{stat_result.st_dev}:{stat_result.st_ino}"
        digest = hashlib.sha256(key.encode()).hexdigest()[:24]
        self.proxy_store = self.private / "runtime" / "hp" / digest
        if self.proxy_store.exists():
            raise SetupError("fresh proxy hp store unexpectedly exists after bind")
        self.store_path = self.proxy_store
        info = {
            "proxy_path": str(self.proxy_path),
            "proxy_dev": stat_result.st_dev,
            "proxy_ino": stat_result.st_ino,
            "proxy_store": str(self.proxy_store),
            "target_path": self.socket_path,
            "armed": False,
            "time": time.time(),
        }
        self.save("proxy-baseline.json", json.dumps(info, indent=2) + "\n")
        # Read-only baseline call through the chosen socket proves forwarding.
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(10)
        try:
            sock.connect(str(self.proxy_path))
            req = {"id": f"proxy-baseline-{self.run_id}", "method": "workspace.list", "params": {}}
            sock.sendall(json.dumps(req, separators=(",", ":")).encode() + b"\n")
            data = bytearray()
            while b"\n" not in data:
                chunk = sock.recv(65536)
                if not chunk:
                    raise SetupError("proxy baseline EOF")
                data.extend(chunk)
            if not isinstance(_result(_json_envelope(bytes(data).split(b"\n", 1)[0])), dict):
                raise SetupError("proxy baseline workspace.list failed")
            info["baseline_workspace_list_ok"] = True
        finally:
            sock.close()
        info["baseline_methods"] = proxy.snapshot()["method_names"]
        self.save("proxy-baseline-forward-check.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def arm_fault(self) -> None:
        assert self.client_proxy is not None
        self.client_proxy.arm()

    def wait_control_seen(self, timeout: float = 30.0) -> bool:
        assert self.client_proxy is not None
        return self.client_proxy.wait_control_seen(timeout)

    def release_control(self) -> None:
        assert self.client_proxy is not None
        self.client_proxy.release_control()

    def wait_control_dropped(self, timeout: float = 30.0) -> bool:
        assert self.client_proxy is not None
        return self.client_proxy.wait_control_dropped(timeout)

    def proxy_snapshot(self) -> dict[str, Any]:
        return {
            "api": self.proxy.snapshot() if self.proxy else None,
            "client": self.client_proxy.snapshot() if self.client_proxy else None,
        }

    def assert_no_hp_state(self) -> None:
        assert self.proxy_store is not None
        self.store_path = self.proxy_store
        if self.proxy_store.exists():
            raise SetupError(f"fresh proxy hp state unexpectedly exists: {self.proxy_store}")

    def build_hp_command(self) -> str:
        assert self.proxy_path is not None
        command = shlex.join([self.hp_bin, *self.argsv])
        bound = f"HERDR_SOCKET_PATH={shlex.quote(str(self.proxy_path))} {command}"
        index = 1
        while True:
            name = "intended-argv.json" if index == 1 else f"intended-argv-{index}.json"
            if not (self.out / name).exists():
                self.save(name, json.dumps(self.argsv, indent=2) + "\n")
                break
            index += 1
        return bound

    def _runs(self) -> list[dict[str, Any]]:
        assert self.store_path is not None
        result = []
        runs_dir = self.store_path / "runs"
        if not runs_dir.is_dir():
            return result
        for run_dir in sorted(runs_dir.iterdir()):
            if run_dir.is_dir():
                result.append(
                    {
                        "path": run_dir,
                        "run": self._read_json(run_dir / "run.json"),
                        "config": self._read_json(run_dir / "config.json"),
                        "ready": self._read_json(run_dir / "ready.json"),
                        "controller": self._read_json(run_dir / "controller.json"),
                        "result": self._read_json(run_dir / "result.json"),
                        "withdrawn": self._read_json(run_dir / "withdrawn.json"),
                    }
                )
        return result

    def _record_files(self) -> list[Path]:
        return sorted(self.records.glob("record-*.json"))

    def _read_record(self, path: Path) -> dict[str, Any] | None:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def wait_record_count(self, count: int, label: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            files = self._record_files()
            if len(files) == count:
                record = self._read_record(files[-1])
                if record:
                    self.save(f"{label}-fixture-record.json", json.dumps(record, indent=2) + "\n")
                    return record
            self.log(f"fixture count wait label={label} index={index} count={len(files)}")
            deadline.sleep(0.25)
        raise SetupError(f"fixture record count {count} not reached for {label}")

    def observe_record(self, record: dict[str, Any], ready: dict[str, Any], label: str) -> dict[str, Any]:
        pid, start = int(record["pid"]), str(record["start"])
        cmdline = [part.decode("utf-8", "replace") for part in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if part]
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = None
        facts = {
            "pid": pid,
            "start": start,
            "live": _live_process(pid, start),
            "cmdline": cmdline,
            "expected_cmdline_shebang": ["/usr/bin/python3", str(self.fixture_pi), *self.argsv],
            "record_argv": record.get("argv"),
            "expected_record_argv": [str(self.fixture_pi), *self.argsv],
            "cwd": cwd,
            "expected_cwd": str(self.cwd),
            "tty": [record.get("stdin_isatty"), record.get("stdout_isatty"), record.get("stderr_isatty")],
            "hp_child": ready.get("child"),
            "hp_child_matches": ready.get("child", {}).get("pid") == pid and str(ready.get("child", {}).get("start")) == start,
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
        }
        facts["matched"] = all(
            [
                facts["live"],
                facts["cmdline"] == facts["expected_cmdline_shebang"],
                facts["record_argv"] == facts["expected_record_argv"],
                cwd is not None and Path(cwd).resolve() == self.cwd.resolve(),
                all(flag is True for flag in facts["tty"]),
                facts["hp_child_matches"],
                not facts["decoy_invoked"],
                not facts["sentinel_exists"],
            ]
        )
        self.save(f"{label}-actual-invocation.json", json.dumps(facts, indent=2, default=str) + "\n")
        if not facts["matched"]:
            raise SetupError(f"controlled fixture invocation facts mismatch: {facts}")
        return facts

    # ---------- scenario setup ----------
    def create_u_in_backing(self, origin: Origin, backing_pane_id: str) -> dict[str, Any]:
        assert self.store_path is not None
        split = self.session_command(
            "u-split",
            ["pane", "split", backing_pane_id, "--direction", "down", "--cwd", str(self.cwd), "--no-focus"],
            allow_failure=False,
        )
        body = _result(_json_envelope(split.stdout))
        pane = body.get("pane") if isinstance(body, dict) else None
        if isinstance(pane, str):
            pane_id = pane
        elif isinstance(pane, dict):
            pane_id = pane.get("pane_id")
        else:
            pane_id = None
        if not pane_id:
            raise SetupError(f"pane split response missing new pane: {split.stdout!r}")
        pane_info = self._pane_get("u-pane", pane_id)
        tab_info = self._tab_get("u-tab", pane_info["tab_id"])
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        shell_pid = shell_start = None
        while deadline.remaining() > 0:
            index += 1
            info = self._process_info(f"u-shell-{index:02}", pane_id)
            shell_pid = info.get("shell_pid")
            if shell_pid and _live_process(shell_pid):
                stat = _process_stat(shell_pid)
                if stat:
                    shell_start = stat["start"]
                    break
            deadline.sleep(0.25)
        if not shell_pid or not shell_start:
            raise SetupError("U shell process not established")
        self._submit_to_pane(pane_id, f"printf '%s\\n' {shlex.quote(self.u_marker)}", "u-marker")
        text = self._wait_pane_marker(pane_id, self.u_marker, "u-marker")
        record = {
            "tab_id": pane_info["tab_id"],
            "workspace_id": pane_info["workspace_id"],
            "label": tab_info.get("label"),
            "pane_id": pane_id,
            "terminal_id": pane_info["terminal_id"],
            "shell_pid": shell_pid,
            "shell_start": shell_start,
            "marker": self.u_marker,
            "pane_text": text,
        }
        self.save("u-baseline.json", json.dumps(record, indent=2, default=str) + "\n")
        self.u_record = record
        return record

    def capture_public(self, label: str, origin: Origin) -> dict[str, Any]:
        snap = self._snapshot(f"{label}-snapshot")
        tabs = self._tabs(f"{label}-tabs", origin.workspace_id)
        panes = self._panes(f"{label}-panes", origin.workspace_id)
        agents = self._agents(f"{label}-agents")
        texts = {}
        ansi = {}
        processes = {}
        for tag, pane_id in (("backing", self.baseline_b_tab_pane if hasattr(self, "baseline_b_tab_pane") else origin.pane_id),):
            pass
        outer = self.tmux_capture(f"{label}-outer", allow_failure=True).stdout.decode("utf-8", "replace")
        outer_ansi = self.tmux_capture(f"{label}-outer-ansi", color=True, allow_failure=True).stdout.decode("utf-8", "replace")
        return {
            "time": time.time(),
            "snapshot": snap,
            "tabs": tabs,
            "panes": panes,
            "agents": agents,
            "outer": outer,
            "outer_ansi": outer_ansi,
        }

    def capture_pane_detail(self, label: str, pane_id: str) -> dict[str, Any]:
        read, text = self.pane_read(f"{label}-pane-read", pane_id, fmt="text")
        process = self._process_info(f"{label}-pane-process", pane_id)
        try:
            pane = self._pane_get(f"{label}-pane-get", pane_id)
        except Exception as error:
            pane = {"error": str(error)}
        return {"pane_id": pane_id, "pane": pane, "text": text, "read": read, "process": process}

    def prepare_b_baseline(self, origin: Origin) -> dict[str, Any]:
        self.assert_no_hp_state()
        self.submit_hp(origin)
        state = self.wait_for_hp_state()
        self.b_state = state
        self.baseline_b_tab_pane = state["run"]["pane_id"]
        record = self.wait_fixture_record()
        self.b_record = record
        self.observe_record(record, state["ready"], "b")
        marker = f"CLIPI_READY:{self.token}:PID={record['pid']}:START={record['start']}"
        self._wait_marker_everywhere(state["run"]["pane_id"], origin.pane_id, marker, "b-ready")
        detach = self.detach_first_client(origin, state)
        u = self.create_u_in_backing(origin, state["run"]["pane_id"])
        backing_tab = self._tab_get("b-backing-tab", state["run"]["tab_id"])
        base = self.capture_public("stage1-baseline", origin)
        baseline = {
            "origin": {
                "workspace_id": origin.workspace_id,
                "tab_id": origin.tab_id,
                "pane_id": origin.pane_id,
                "terminal_id": origin.terminal_id,
                "label": origin.label,
            },
            "b": {
                **state["run"],
                "supervisor": state["ready"]["supervisor"],
                "child": state["ready"]["child"],
                "marker": marker,
            },
            "u": u,
            "backing_tab": backing_tab,
            "public": base,
            "detach": detach,
            "fixture_record": record,
        }
        self.baseline = baseline
        self.save("stage1-baseline.json", json.dumps(baseline, indent=2, default=str) + "\n")
        return baseline

    # ---------- A launch/fault/rollback ----------
    def submit_a_launch(self, origin: Origin) -> str:
        assert self.client_proxy is not None
        self.arm_fault()
        command = self.failed_command()
        self.save("a-submitted-command.txt", command + "\n")
        self.submit_line(origin, command, "a-launch")
        return command

    def wait_a_ready_before_control(self, b_run_id: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = None
        while deadline.remaining() > 0:
            index += 1
            others = [entry for entry in self._runs() if entry["run"] and entry["run"].get("id") != b_run_id]
            last = others
            if len(others) == 1:
                entry = others[0]
                run, ready = entry["run"], entry["ready"]
                if (
                    isinstance(run, dict)
                    and isinstance(ready, dict)
                    and entry["controller"] is None
                    and _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"])
                    and _live_process(ready["child"]["pid"], ready["child"]["start"])
                ):
                    self.a_state = entry
                    return entry
            self.log(f"wait-a index={index} other_runs={len(others)}")
            deadline.sleep(0.2)
        raise SetupError(f"A live ready run before attachment not established: {last}")

    def capture_a_pre_fault(self, origin: Origin) -> dict[str, Any]:
        assert self.a_state is not None
        run, ready = self.a_state["run"], self.a_state["ready"]
        pane = self._pane_get("a-pre-pane", run["pane_id"])
        tab = self._tab_get("a-pre-tab", run["tab_id"])
        snapshot = self._snapshot("a-pre-snapshot")
        tabs = self._tabs("a-pre-tabs", origin.workspace_id)
        panes = self._panes("a-pre-panes", origin.workspace_id)
        agents = self._agents("a-pre-agents")
        process = self._process_info("a-pre-process", run["pane_id"])
        records = [self._read_record(path) for path in self._record_files()]
        record = records[-1] if records else None
        if not record:
            raise SetupError("A fixture record missing before fault")
        self.observe_record(record, ready, "a")
        obs = {
            "time": time.time(),
            "run": run,
            "ready": ready,
            "pane": pane,
            "tab": tab,
            "snapshot": snapshot,
            "tabs": tabs,
            "panes": panes,
            "agents": agents,
            "process": process,
            "fixture_records": records,
            "controller_present": self.a_state["controller"] is not None,
            "proxy": self.proxy_snapshot() if self.proxy else None,
            "b_live": _live_process(self.b_state["ready"]["child"]["pid"], self.b_state["ready"]["child"]["start"]),
            "u_live": _live_process(self.u_record["shell_pid"], self.u_record["shell_start"]),
        }
        self.save("stage2-a-pre-fault.json", json.dumps(obs, indent=2, default=str) + "\n")
        return obs

    def failed_command(self) -> str:
        assert self.proxy_path is not None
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

    def submit_a_failed(self, origin: Origin) -> dict[str, Any]:
        command = self.failed_command()
        self.submit_line(origin, command, "a-failed")
        return self.wait_failed_return(origin)

    def wait_failed_return(self, origin: Origin) -> dict[str, Any]:
        marker = self.failed_marker
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_pane = ""
        last_outer = ""
        while deadline.remaining() > 0:
            index += 1
            _, last_pane = self.pane_read(f"failed-wait-{index:02}-pane", origin.pane_id)
            last_outer = self.tmux_capture(f"failed-wait-{index:02}-outer", allow_failure=True).stdout.decode("utf-8", "replace")
            npane, nouter = self.normalized(last_pane), self.normalized(last_outer)
            m_pane = re.search(re.escape(marker) + r"(-?\d+)__", npane)
            m_outer = re.search(re.escape(marker) + r"(-?\d+)__", nouter)
            files_ready = self.failed_stderr.is_file() and self.failed_status.is_file() and self.failed_status.stat().st_size > 0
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
        raise SetupError("failed A invocation did not return with status/marker within 30s")

    def capture_post_rollback(self, label: str, origin: Origin) -> dict[str, Any]:
        assert self.a_state is not None
        run, ready = self.a_state["run"], self.a_state["ready"]
        # Wait bounded for A supervisor/child absence after completed pane close.
        deadline = Deadline(10)
        while deadline.remaining() > 0:
            if not _live_process(ready["child"]["pid"], ready["child"]["start"]) and not _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"]):
                break
            deadline.sleep(0.1)
        pane_get = self.session_command(
            f"{label}-a-pane-get", ["pane", "get", run["pane_id"]], allow_failure=True
        )
        tab_get = self.session_command(f"{label}-bt-tab-get", ["tab", "get", run["tab_id"]], allow_failure=True)
        public = self.capture_public(label, origin)
        result = self._read_json(self.a_state["path"] / "result.json")
        withdrawn = self._read_json(self.a_state["path"] / "withdrawn.json")
        stop = self._read_json(self.a_state["path"] / "stop.json")
        bt_layout = self.session_command(f"{label}-bt-layout", ["pane", "layout", "--pane", run["pane_id"]], allow_failure=True)
        obs = {
            "label": label,
            "time": time.time(),
            "a_run": run,
            "a_ready": ready,
            "a_result": result,
            "a_withdrawn": withdrawn,
            "a_stop": stop,
            "a_pane_get_status": pane_get.returncode,
            "a_pane_get_stderr": pane_get.stderr.decode("utf-8", "replace"),
            "a_child_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "a_supervisor_live": _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"]),
            "public": public,
            "bt_tab_get_status": tab_get.returncode,
            "bt_tab_get": _json_envelope(tab_get.stdout) if tab_get.returncode == 0 else None,
            "bt_layout_after_close_status": bt_layout.returncode,
            "b_child_live": _live_process(self.b_state["ready"]["child"]["pid"], self.b_state["ready"]["child"]["start"]),
            "b_supervisor_live": _live_process(self.b_state["ready"]["supervisor"]["pid"], self.b_state["ready"]["supervisor"]["start"]),
            "u_shell_live": _live_process(self.u_record["shell_pid"], self.u_record["shell_start"]),
            "proxy": self.proxy_snapshot() if self.proxy else None,
            "fixture_records": [self._read_record(path) for path in self._record_files()],
        }
        # Pane details for surviving B and U.
        obs["b_pane_detail"] = self.capture_pane_detail(f"{label}-b", self.b_state["run"]["pane_id"])
        obs["u_pane_detail"] = self.capture_pane_detail(f"{label}-u", self.u_record["pane_id"])
        self.save(f"{label}-rollback-observation.json", json.dumps(obs, indent=2, default=str) + "\n")
        return obs

    # ---------- actual attach proves A excluded, then later C ----------
    def detach_client(self, origin: Origin, state: dict[str, Any], label: str) -> dict[str, Any]:
        controller = state.get("controller") or {}
        Hc = controller.get("process")
        if not Hc:
            raise SetupError(f"{label}: no controller to detach")
        self.session_command(f"{label}-ctrl-b", ["pane", "send-keys", origin.pane_id, "ctrl+b"], allow_failure=False)
        self.session_command(f"{label}-q", ["pane", "send-text", origin.pane_id, "q"], allow_failure=False)
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            if not _live_process(Hc["pid"], Hc["start"]) and self._read_json(state["path"] / "controller.json") is None:
                marker = f"HpStartAttachReady{label.upper()}{self.run_id.upper()}Z"
                self._submit_to_pane(origin.pane_id, f"echo {marker}", f"{label}-shell")
                self._wait_pane_marker(origin.pane_id, marker, f"{label}-shell")
                res = {"detached": Hc, "shell_marker": marker}
                self.save(f"{label}-detach.json", json.dumps(res, indent=2) + "\n")
                return res
            deadline.sleep(0.2)
        raise SetupError(f"{label}: local detach did not release controller")

    def probe_attach_excludes_a(self, origin: Origin) -> dict[str, Any]:
        assert self.proxy is not None and self.b_state is not None
        command = f"HERDR_SOCKET_PATH={shlex.quote(str(self.proxy_path))} {shlex.quote(str(self.hp_bin))} attach"
        self.save("probe-attach-command.txt", command + "\n")
        self.submit_line(origin, command, "probe-attach")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            controller = self._read_json(self.b_state["path"] / "controller.json")
            if controller and _live_process(controller["process"]["pid"], controller["process"]["start"]):
                a_controller = self._read_json(self.a_state["path"] / "controller.json")
                res = {
                    "attached_run": "B",
                    "b_controller": controller,
                    "a_controller": a_controller,
                    "a_controller_absent": a_controller is None,
                    "command": command,
                }
                self.save("probe-attach-result.json", json.dumps(res, indent=2, default=str) + "\n")
                # Give the client a moment to complete establishment, then detach B again.
                time.sleep(0.5)
                state_with_controller = dict(self.b_state)
                state_with_controller["controller"] = controller
                self.detach_client(origin, state_with_controller, "probe-b")
                return res
            deadline.sleep(0.25)
        raise SetupError("actual hp attach did not reattach only surviving B (withdrawn A not excluded)")

    def submit_c_launch(self, origin: Origin) -> str:
        assert self.client_proxy is not None
        if self.client_proxy.snapshot()["armed"]:
            raise SetupError("proxy fault unexpectedly still armed before C")
        command = self.build_hp_command()
        self.save("c-submitted-command.txt", command + "\n")
        self.submit_line(origin, command, "c-launch")
        return command

    def wait_c_state(self, b_run_id: str, a_run_id: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            others = [
                entry for entry in self._runs()
                if entry["run"] and entry["run"].get("id") not in (b_run_id, a_run_id)
            ]
            if len(others) == 1:
                entry = others[0]
                run, ready, controller = entry["run"], entry["ready"], entry["controller"]
                if (
                    isinstance(ready, dict)
                    and isinstance(controller, dict)
                    and _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"])
                    and _live_process(ready["child"]["pid"], ready["child"]["start"])
                    and _live_process(controller["process"]["pid"], controller["process"]["start"])
                ):
                    self.c_state = entry
                    return entry
            self.log(f"wait-c index={index} others={len(others)}")
            deadline.sleep(0.25)
        raise SetupError("later C run/ready/controller not established")

    def capture_c(self, origin: Origin, record: dict[str, Any], ready_marker: str, echo_marker: str) -> dict[str, Any]:
        assert self.c_state is not None
        run, ready, controller = self.c_state["run"], self.c_state["ready"], self.c_state["controller"]
        self.observe_record(record, ready, "c")
        ready_summary = self._wait_marker_everywhere(run["pane_id"], origin.pane_id, ready_marker, "c-ready")
        unique_input = f"input-{self.run_id}"
        self.submit_line(origin, unique_input, "c-fixture-input")
        echo_summary = self._wait_marker_everywhere(run["pane_id"], origin.pane_id, echo_marker, "c-echo")
        public = self.capture_public("stage6-final", origin)
        tabs = public["tabs"]
        panes = public["panes"]
        agents = public["agents"]
        bt_tab = next((t for t in tabs if t.get("tab_id") == run["tab_id"]), None)
        c_pane = next((p for p in panes if p.get("pane_id") == run["pane_id"]), None)
        b_pane = next((p for p in panes if p.get("pane_id") == self.b_state["run"]["pane_id"]), None)
        u_pane = next((p for p in panes if p.get("pane_id") == self.u_record["pane_id"]), None)
        a_pane = next((p for p in panes if p.get("pane_id") == self.a_state["run"]["pane_id"]), None)
        snap = public["snapshot"]
        obs = {
            "time": time.time(),
            "c_run": run,
            "c_ready": ready,
            "c_controller": controller,
            "c_fixture_record": record,
            "ready_summary": ready_summary,
            "echo_summary": echo_summary,
            "public": public,
            "bt_tab": bt_tab,
            "c_pane": c_pane,
            "b_pane": b_pane,
            "u_pane": u_pane,
            "a_pane_present": a_pane is not None,
            "agents": agents,
            "c_child_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "b_child_live": _live_process(self.b_state["ready"]["child"]["pid"], self.b_state["ready"]["child"]["start"]),
            "u_shell_live": _live_process(self.u_record["shell_pid"], self.u_record["shell_start"]),
            "a_child_live": _live_process(self.a_state["ready"]["child"]["pid"], self.a_state["ready"]["child"]["start"]),
            "origin_focused": (
                snap.get("focused_workspace_id") == origin.workspace_id
                and snap.get("focused_tab_id") == origin.tab_id
                and snap.get("focused_pane_id") == origin.pane_id
            ),
            "proxy": self.proxy_snapshot() if self.proxy else None,
            "counter": self._read_json(self.proxy_store / "counter.json") if self.proxy_store else None,
            "a_still_withdrawn": self._read_json(self.a_state["path"] / "withdrawn.json") is not None,
            "a_result": self._read_json(self.a_state["path"] / "result.json"),
        }
        obs["b_pane_detail"] = self.capture_pane_detail("stage6-b", self.b_state["run"]["pane_id"])
        obs["u_pane_detail"] = self.capture_pane_detail("stage6-u", self.u_record["pane_id"])
        self.save("stage6-later-launch.json", json.dumps(obs, indent=2, default=str) + "\n")
        return obs

    # ---------- focus / cleanup ----------
    def evaluate_focus(self, origin: Origin, start_seq: int, fence: dict[str, Any]) -> dict[str, Any]:
        entries = fence.get("entries", [])
        fence1 = fence.get("fence1_seq")
        in_window = [
            entry
            for entry in entries
            if start_seq < entry["seq"] < (fence1 or 0)
            and entry["payload"].get("event") in {"workspace_focused", "tab_focused", "pane_focused"}
        ]
        violations = []
        for entry in in_window:
            event = entry["payload"].get("event")
            data = entry["payload"].get("data", {})
            if event == "workspace_focused":
                wrong = data.get("workspace_id") != origin.workspace_id
            elif event == "tab_focused":
                wrong = data.get("tab_id") != origin.tab_id or data.get("workspace_id") != origin.workspace_id
            else:
                wrong = data.get("pane_id") != origin.pane_id or data.get("workspace_id") != origin.workspace_id
            if wrong:
                violations.append({"seq": entry["seq"], "payload": entry["payload"]})
        result = {
            "valid": bool(fence.get("valid")),
            "fence1_seq": fence1,
            "fence2_seq": fence.get("fence2_seq"),
            "in_window_focus_count": len(in_window),
            "violations": violations,
            "no_non_origin_focus": not violations,
        }
        self.save("focus-window-assessment.json", json.dumps(result, indent=2, default=str) + "\n")
        return result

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
            stop = self.run_command("cleanup-session-stop", [self.herdr_bin, "session", "stop", self.session_name, "--json"], allow_failure=True, timeout=25)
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
                delete = self.run_command("cleanup-session-delete", [self.herdr_bin, "session", "delete", self.session_name, "--json"], allow_failure=True, timeout=25)
                record["steps"]["delete_status"] = delete.returncode
                if delete.returncode != 0:
                    record["errors"].append("owned named session delete failed")
                kill = self.tmux_command("cleanup-tmux-kill", ["kill-session", "-t", self.tmux_session_id or self.tmux_session], allow_failure=True, timeout=10)
                record["steps"]["tmux_kill_status"] = kill.returncode
                if kill.returncode != 0:
                    combined = (kill.stdout + kill.stderr).decode("utf-8", "replace")
                    if "can't find session" in combined.lower() or "no server running" in combined.lower():
                        record["steps"]["tmux_already_gone"] = True
                    else:
                        record["errors"].append(f"owned tmux session kill failed: {combined[:300]}")
                record["ok"] = not record["errors"] and delete.returncode == 0 and (kill.returncode == 0 or record["steps"].get("tmux_already_gone"))
            else:
                record["ok"] = False
                record["remaining_resources"] = {"session": self.session_name, "tmux_socket": self.tmux_socket, "socket": self.socket_path, "private_root": str(self.private)}
        else:
            record["ok"] = True
        # Stop the owned proxy before deleting its private socket directory.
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
