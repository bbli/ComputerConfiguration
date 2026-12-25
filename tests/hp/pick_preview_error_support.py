"""PICK-PREVIEW-ERROR support: real picker survives a read-only preview failure.

The candidate and its launches run through a transparent test-owned session-like
Unix socket directory (public API plus companion raw client forwarder) so the
same hp state is selected for launch and attach.  The public forwarder drops only
the real response to an armed read-only `pane.read` for highlighted A.  It writes
no synthetic response/error and does not kill or otherwise alter A.  Separate
live-run validation and attachment proceed over the same transparent transport.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import shlex
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from tests.hp.pick_multi_support import PickMultiRuntimeBase
from tests.hp.place_a_support import Deadline, SetupError, _live_process, _proc_cmdline, _result, _json_envelope
from tests.hp.start_attach_error_support import ClientControlDropProxy


class PreviewReadDropProxy:
    """Transparent API forwarder that loses matched preview read responses."""

    def __init__(self, proxy_path: Path, target_path: str, save):
        self.proxy_path = proxy_path
        self.target_path = target_path
        self.save = save
        self.lock = threading.Lock()
        self.armed = False
        self.target_pane: str | None = None
        self._stop = threading.Event()
        self.listener: socket.socket | None = None
        self.accept_thread: threading.Thread | None = None
        self.connections: list[socket.socket] = []
        self.event_counter = 0
        self.methods: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self.dropped: list[dict[str, Any]] = []
        self.dropped_event = threading.Event()

    def set_target(self, pane_id: str) -> None:
        with self.lock:
            self.target_pane = pane_id
        self._record("target-set", {"pane_id": pane_id, "time": time.time()})

    def arm(self) -> None:
        with self.lock:
            if not self.target_pane:
                raise SetupError("preview proxy target pane was not set")
            self.armed = True
            self.dropped_event.clear()
        self._record("preview-fault-armed", {"target_pane": self.target_pane, "time": time.time()})

    def release(self) -> None:
        with self.lock:
            self.armed = False
        self._record("preview-fault-released", {"time": time.time()})

    def wait_dropped(self, timeout: float = 30.0) -> bool:
        return self.dropped_event.wait(timeout)

    def start(self) -> None:
        if self.proxy_path.exists():
            raise SetupError(f"proxy socket already exists: {self.proxy_path}")
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(self.proxy_path))
            os.chmod(self.proxy_path, 0o600)
            listener.listen(64)
        except OSError:
            listener.close()
            raise
        listener.settimeout(0.25)
        self.listener = listener
        self.accept_thread = threading.Thread(target=self._accept_loop, name="hp-preview-proxy-accept", daemon=True)
        self.accept_thread.start()
        self._record("proxy-started", {"proxy_path": str(self.proxy_path), "target_path": self.target_path, "time": time.time()})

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
            threading.Thread(target=self._serve, args=(conn,), name="hp-preview-proxy-conn", daemon=True).start()

    def _record(self, event: str, payload: dict[str, Any]) -> None:
        self.event_counter += 1
        self.save(
            f"api-proxy-event-{self.event_counter:04d}-{event}.json",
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
        pending: queue.Queue[dict[str, Any] | None] = queue.Queue()

        def client_to_server() -> None:
            try:
                reader = client.makefile("rb")
                while True:
                    line = reader.readline()
                    if not line:
                        break
                    parsed: dict[str, Any] = {}
                    try:
                        obj = json.loads(line)
                        if isinstance(obj, dict):
                            parsed = obj
                    except Exception:
                        pass
                    method, params = parsed.get("method"), parsed.get("params")
                    request_id = parsed.get("id")
                    drop = False
                    with self.lock:
                        self.methods.append({"method": method, "id": request_id, "params": params, "time": time.time()})
                        if (
                            self.armed and method == "pane.read" and isinstance(params, dict)
                            and params.get("pane_id") == self.target_pane
                        ):
                            drop = True
                            record = {
                                "id": request_id,
                                "method": method,
                                "params": params,
                                "raw": line.decode("utf-8", "replace"),
                                "time": time.time(),
                                "forwarded_to_real_server": False,
                                "drop_response": True,
                            }
                            self.requests.append(record)
                            self._record("preview-read-request-armed", record)
                    pending.put({"drop": drop, "id": request_id, "method": method, "params": params, "raw": line.decode("utf-8", "replace")})
                    upstream.sendall(line)
                    if drop:
                        with self.lock:
                            self.requests[-1]["forwarded_to_real_server"] = True
                        self._record("preview-read-forwarded", {"id": request_id, "method": method, "params": params, "registered_pending_drop": True, "time": time.time()})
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
                    try:
                        info = pending.get_nowait()
                    except queue.Empty:
                        info = None
                    if info is not None and info.get("drop"):
                        response_obj = None
                        try:
                            response_obj = json.loads(line)
                        except Exception:
                            pass
                        record = {
                            "id": info.get("id"),
                            "method": info.get("method"),
                            "params": info.get("params"),
                            "real_response": response_obj,
                            "raw": line.decode("utf-8", "replace"),
                            "time": time.time(),
                            "delivered_to_client": False,
                            "synthetic_error_written": False,
                        }
                        with self.lock:
                            self.dropped.append(record)
                        self._record("preview-read-real-response-dropped", record)
                        self.dropped_event.set()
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

        c2s = threading.Thread(target=client_to_server, name="hp-preview-proxy-c2s", daemon=True)
        s2c = threading.Thread(target=server_to_client, name="hp-preview-proxy-s2c", daemon=True)
        c2s.start()
        s2c.start()
        c2s.join()
        s2c.join()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "proxy_path": str(self.proxy_path),
                "target_path": self.target_path,
                "target_pane": self.target_pane,
                "armed": self.armed,
                "methods": list(self.methods),
                "method_names": [m.get("method") for m in self.methods],
                "requests": list(self.requests),
                "dropped": list(self.dropped),
                "dropped_count": len(self.dropped),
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


class PickPreviewErrorRuntime(PickMultiRuntimeBase):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_pick_multi()
        self.proxy_session_dir = self.private / "proxy-session"
        self.proxy_path = self.proxy_session_dir / "herdr.sock"
        self.client_proxy_path = self.proxy_session_dir / "herdr-client.sock"
        self.proxy: PreviewReadDropProxy | None = None
        self.client_proxy: ClientControlDropProxy | None = None
        self.proxy_store: Path | None = None
        self._write_preview_identity()

    def _write_preview_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "pick_preview_error_support.py",
            self.repo / "tests" / "hp" / "test_pick_preview_error.py",
        ):
            if path.is_file():
                extra[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        except Exception:
            head = None
        self.save(
            "pick-preview-error-source-identity.json",
            json.dumps({**identity, "git_head": head, "pick_preview_error_files_sha256": extra, "scenario": "PICK-PREVIEW-ERROR"}, indent=2) + "\n",
        )

    def start_proxies(self) -> dict[str, Any]:
        assert self.socket_path is not None
        self.proxy_session_dir.mkdir(mode=0o700, exist_ok=True)
        proxy = PreviewReadDropProxy(self.proxy_path, self.socket_path, self.save)
        proxy.start()
        self.proxy = proxy
        client_target = str(Path(self.socket_path).with_name("herdr-client.sock"))
        client_proxy = ClientControlDropProxy(self.client_proxy_path, client_target, self.save)
        client_proxy.start()
        self.client_proxy = client_proxy
        info = os.stat(self.proxy_path)
        key = f"{os.path.realpath(self.proxy_path)}:{info.st_dev}:{info.st_ino}"
        digest = hashlib.sha256(key.encode()).hexdigest()[:24]
        self.proxy_store = self.private / "runtime" / "hp" / digest
        self.store_path = self.proxy_store
        if self.proxy_store.exists():
            raise SetupError("fresh proxy hp state unexpectedly exists after bind")
        record = {
            "proxy_path": str(self.proxy_path),
            "proxy_dev": info.st_dev,
            "proxy_ino": info.st_ino,
            "proxy_store": str(self.proxy_store),
            "client_proxy_path": str(self.client_proxy_path),
            "target_path": self.socket_path,
            "target_client_path": client_target,
            "armed": False,
            "time": time.time(),
        }
        self.save("proxy-baseline.json", json.dumps(record, indent=2) + "\n")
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
            record["baseline_workspace_list_ok"] = True
        finally:
            sock.close()
        record["baseline_methods"] = proxy.snapshot()["method_names"]
        self.save("proxy-baseline-forward-check.json", json.dumps(record, indent=2, default=str) + "\n")
        return record

    def assert_no_hp_state(self) -> None:
        if self.proxy_store is None:
            raise SetupError("proxy store was not initialized")
        self.store_path = self.proxy_store
        if self.proxy_store.exists():
            raise SetupError(f"fresh proxy hp state unexpectedly exists: {self.proxy_store}")

    def _bound(self, command: str) -> str:
        assert self.proxy_path is not None
        return f"HERDR_SOCKET_PATH={shlex.quote(str(self.proxy_path))} {command}"

    def build_hp_command(self) -> str:
        if not self.current_role_arg:
            raise SetupError("current fixture role argument not set")
        return self._bound(shlex.join([self.hp_bin, self.current_role_arg]))

    def submit_role_launch(self, origin, phase: str, role_arg: str) -> str:
        self.current_role_arg = role_arg
        command = self._bound(shlex.join([self.hp_bin, role_arg]))
        self.save(f"{phase}-submitted-command.txt", command + "\n")
        self.log(f"{phase} submit proxy-bound candidate command={command}")
        self.session_command(f"{phase}-submit-hp-text", ["pane", "send-text", origin.pane_id, command], allow_failure=False)
        self.session_command(f"{phase}-submit-hp-enter", ["pane", "send-keys", origin.pane_id, "enter"], allow_failure=False)
        return command

    def submit_attach(self, origin) -> str:
        command = self._bound(shlex.join([self.hp_bin, "attach"]))
        self.save("attach-command.txt", command + "\n")
        self.log(f"attach exact proxy-bound command={command}")
        self.submit_line(origin, command, "attach-command")
        return command

    def arm_preview_fault(self, pane_id: str) -> None:
        assert self.proxy is not None
        self.proxy.set_target(pane_id)
        self.proxy.arm()

    def wait_preview_dropped(self, timeout: float = 30.0) -> bool:
        assert self.proxy is not None
        return self.proxy.wait_dropped(timeout)

    def release_preview_fault(self) -> None:
        assert self.proxy is not None
        self.proxy.release()

    def proxy_snapshot(self) -> dict[str, Any]:
        return {"api": self.proxy.snapshot() if self.proxy else None, "client": self.client_proxy.snapshot() if self.client_proxy else None}

    def stop_owned_helper(self) -> dict[str, Any]:
        if self.store_path is None:
            return {"already_gone": True, "reason": "no hp state established"}
        helper = self._read_json(self.store_path / "helper.json")
        if not helper:
            return {"already_gone": True, "reason": "no helper published"}
        identity = helper.get("process") or {}
        pid, start = identity.get("pid"), identity.get("start")
        assert self.proxy_path is not None
        if not pid or not start or helper.get("socket") != str(self.proxy_path):
            raise SetupError("refusing ambiguous proxy helper teardown identity")
        if not _live_process(pid, start):
            return {"already_gone": True, "process": identity}
        expected = ["_helper", str(self.proxy_path), str(self.store_path.parent)]
        argv = _proc_cmdline(pid)
        if not argv or argv[-3:] != expected or self.hp_bin not in argv:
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
