"""START-ROLLBACK-ERROR support: failed rollback truthfully reports incomplete cleanup.

Builds on the retained START-ATTACH-ERROR real harness.  A transparent public
API proxy forwards real Herdr JSON requests/responses unchanged, but when armed
for the new A run's exact pane ID it forwards the real public ``pane.close``
request, records the real successful response, and drops delivery of that
response to hp.  The attachment control stream fault is the retained one-shot
drop from the parent harness.  No synthetic response or product instrumentation
is used.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from tests.hp.place_a_support import SetupError, _json_envelope, _result
from tests.hp.start_attach_error_support import StartAttachErrorRuntime


class PaneCloseDropProxy:
    """Transparent public-socket forwarder with one-shot pane.close response loss."""

    def __init__(self, proxy_path: Path, target_path: str, save):
        self.proxy_path = proxy_path
        self.target_path = target_path
        self.save = save
        self.lock = threading.Lock()
        self.armed = False
        self.fired = False
        self.target_pane_id: str | None = None
        self.close_dropped_event = threading.Event()
        self.close_dropped = False
        self.close_requests: list[dict[str, Any]] = []
        self.dropped_response: dict[str, Any] | None = None
        self.methods: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self.listener: socket.socket | None = None
        self.accept_thread: threading.Thread | None = None
        self.connections: list[socket.socket] = []
        self.event_counter = 0

    def start(self) -> None:
        if self.proxy_path.exists():
            raise SetupError(f"proxy socket already exists: {self.proxy_path}")
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.proxy_path))
        os.chmod(self.proxy_path, 0o600)
        listener.listen(64)
        listener.settimeout(0.25)
        self.listener = listener
        self.accept_thread = threading.Thread(
            target=self._accept_loop, name="hp-close-proxy-accept", daemon=True
        )
        self.accept_thread.start()
        self.save(
            "close-proxy-started.json",
            json.dumps(
                {"proxy_path": str(self.proxy_path), "target_path": self.target_path, "time": time.time()},
                indent=2,
            )
            + "\n",
        )

    def arm_close(self, pane_id: str) -> None:
        with self.lock:
            self.armed = True
            self.target_pane_id = pane_id
            self.close_dropped_event.clear()
        self._record("close-fault-armed", {"pane_id": pane_id, "time": time.time()})

    def wait_close_dropped(self, timeout: float = 30.0) -> bool:
        return self.close_dropped_event.wait(timeout)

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
            threading.Thread(
                target=self._serve, args=(conn,), name="hp-close-proxy-conn", daemon=True
            ).start()

    def _record(self, event: str, payload: dict[str, Any]) -> None:
        self.event_counter += 1
        self.save(
            f"close-proxy-event-{self.event_counter:04d}-{event}.json",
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
        state = {"close_connection": False}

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
                    matched = False
                    with self.lock:
                        self.methods.append(
                            {"method": method, "id": request_id, "params": params, "time": time.time()}
                        )
                        if (
                            self.armed
                            and not self.fired
                            and method == "pane.close"
                            and isinstance(params, dict)
                            and params.get("pane_id") == self.target_pane_id
                        ):
                            self.armed = False
                            self.fired = True
                            state["close_connection"] = True
                            matched = True
                            record = {
                                "id": request_id,
                                "method": method,
                                "params": params,
                                "raw": line.decode("utf-8", "replace"),
                                "time": time.time(),
                                "forwarded_to_real_server": False,
                            }
                            self.close_requests.append(record)
                            self._record("close-request-matched", record)
                    upstream.sendall(line)
                    if matched:
                        with self.lock:
                            self.close_requests[-1]["forwarded_to_real_server"] = True
                            self.close_requests[-1]["forwarded_at"] = time.time()
                        self._record(
                            "close-request-forwarded",
                            {
                                "id": request_id,
                                "method": method,
                                "params": params,
                                "forwarded_to_real_server": True,
                                "time": time.time(),
                            },
                        )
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
                        drop_now = state["close_connection"] and not self.close_dropped
                        if drop_now:
                            response_obj = None
                            try:
                                parsed = json.loads(line)
                                if isinstance(parsed, dict):
                                    response_obj = parsed
                            except Exception:
                                pass
                            self.close_dropped = True
                            self.dropped_response = {
                                "response": response_obj,
                                "raw": line.decode("utf-8", "replace"),
                                "time": time.time(),
                                "delivered_to_client": False,
                                "synthetic_error_written": False,
                            }
                            self._record("close-real-response-dropped", self.dropped_response)
                            self.close_dropped_event.set()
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

        c2s = threading.Thread(target=client_to_server, name="hp-close-proxy-c2s", daemon=True)
        s2c = threading.Thread(target=server_to_client, name="hp-close-proxy-s2c", daemon=True)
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
                "fired": self.fired,
                "target_pane_id": self.target_pane_id,
                "close_dropped": self.close_dropped,
                "close_requests": list(self.close_requests),
                "dropped_response": self.dropped_response,
                "methods": list(self.methods),
                "method_names": [item.get("method") for item in self.methods],
                "connections": len(self.connections),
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


class StartRollbackErrorRuntime(StartAttachErrorRuntime):
    """Real runtime with a second one-shot response loss on A's public pane.close."""

    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.failed_marker = f"__HP_STARTROLLBACK_FAILED_{self.run_id.upper()}_RC="
        self.u_marker = f"__HP_STARTROLLBACK_U_{self.run_id.upper()}__"
        self.proxy: PaneCloseDropProxy | None = None

    def _write_case_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "start_rollback_error_support.py",
            self.repo / "tests" / "hp" / "test_start_rollback_error.py",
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
            "start-rollback-error-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "start_rollback_error_files_sha256": extra,
                    "scenario": "START-ROLLBACK-ERROR",
                },
                indent=2,
            )
            + "\n",
        )

    def start_proxy(self) -> dict[str, Any]:
        assert self.socket_path is not None
        self.proxy_session_dir.mkdir(mode=0o700, exist_ok=True)
        proxy = PaneCloseDropProxy(self.proxy_path, self.socket_path, self.save)
        proxy.start()
        self.proxy = proxy
        from tests.hp.start_attach_error_support import ClientControlDropProxy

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

    def arm_close_fault(self, pane_id: str) -> dict[str, Any]:
        assert self.proxy is not None
        self.proxy.arm_close(pane_id)
        return self.proxy.snapshot()

    def wait_close_dropped(self, timeout: float = 30.0) -> bool:
        assert self.proxy is not None
        return self.proxy.wait_close_dropped(timeout)
