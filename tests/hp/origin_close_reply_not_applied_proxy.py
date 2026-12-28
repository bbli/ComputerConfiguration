#!/usr/bin/env python3
"""Transparent test-only proxy for CLOSE-REPLY-NOT-APPLIED.

Forwards every JSON request/event unchanged between hp and the real named
Herdr server except two exact helper-originated pane.close requests for the
target backing pane. The first is recorded and dropped without forwarding or
any reply. The second (the retry) is held until released, then forwarded
unchanged and its real response is delivered normally. No response is
synthesized and no mutation is fabricated.
"""
from __future__ import annotations

import argparse
import json
import os
import select
import signal
import socket
import struct
import tempfile
import threading
import time
from pathlib import Path
from typing import Any


def proc_identity(pid: int) -> dict[str, Any] | None:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        fields = raw[raw.rfind(") ") + 2 :].split()
        return {"pid": pid, "start": fields[19], "state": fields[0]}
    except (OSError, IndexError):
        return None


def atomic_json(path: Path, value: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".reply-proxy-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_json(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def exact_identity(record: Any, identity: Any) -> bool:
    return bool(isinstance(record, dict) and isinstance(identity, dict)
                and record.get("pid") == identity.get("pid")
                and str(record.get("start")) == str(identity.get("start")))


class Proxy:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.capture = args.capture.resolve()
        self.real_socket = str(args.real_socket)
        self.proxy_socket = str(args.proxy_socket)
        self.target_file = self.capture / "proxy-target.json"
        self.release_file = self.capture / "proxy-release.json"
        self.state_path = self.capture / "proxy-state.json"
        self.state_lock = threading.RLock()
        self.stop = threading.Event()
        self.close_count = 0
        self.close_lock = threading.Lock()
        self.state = {
            "pid": os.getpid(),
            "start": (proc_identity(os.getpid()) or {}).get("start"),
            "real_socket": self.real_socket,
            "proxy_socket": self.proxy_socket,
            "target_file": str(self.target_file),
            "release_file": str(self.release_file),
            "started_ns": time.time_ns(),
            "requests": [],
            "errors": [],
        }

    def save(self) -> None:
        with self.state_lock:
            atomic_json(self.state_path, self.state)

    def log_error(self, connection_id: int, error: Exception | str) -> None:
        with self.state_lock:
            self.state["errors"].append({
                "connection_id": connection_id,
                "time_ns": time.time_ns(),
                "error": str(error),
            })
        self.save()

    def active_target(self) -> dict[str, Any] | None:
        target = read_json(self.target_file)
        if not isinstance(target, dict):
            return None
        if target.get("phase") not in ("active", "release"):
            return None
        if not target.get("pane_id") or not target.get("helper"):
            return None
        return target

    def classify_target_close(self, parsed: dict[str, Any], peer: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        if parsed.get("method") != "pane.close":
            return None, None
        params = parsed.get("params") or {}
        target = self.active_target()
        if not target or params.get("pane_id") != target.get("pane_id"):
            return None, None
        if not exact_identity(peer.get("identity"), target.get("helper")):
            return None, None
        with self.close_lock:
            self.close_count += 1
            if self.close_count == 1:
                return target, "drop-request"
            if self.close_count == 2:
                return target, "hold-retry"
            return None, None

    def request_entry(self, connection_id: int, accepted_ns: int, raw: bytes,
                      parsed: dict[str, Any], peer: dict[str, Any],
                      target: dict[str, Any] | None, kind: str | None) -> dict[str, Any]:
        now = time.time_ns()
        entry: dict[str, Any] = {
            "connection_id": connection_id,
            "connection_accepted_ns": accepted_ns,
            "peer": peer,
            "time_ns": now,
            "raw": raw.decode("utf-8", "replace"),
            "id": parsed.get("id"),
            "method": parsed.get("method"),
            "params": parsed.get("params") or {},
            "action": ("intercept-drop-request" if kind == "drop-request"
                       else "intercept-hold" if kind == "hold-retry" else "forward"),
            "forwarded_to_real_server": False,
            "delivered_to_client": False,
            "dropped": False,
        }
        if target:
            entry.update({
                "intercept_kind": kind,
                "intercept": {
                    "pane_id": target.get("pane_id"),
                    "terminal_id": target.get("terminal_id"),
                    "tab_id": target.get("tab_id"),
                    "workspace_id": target.get("workspace_id"),
                    "run_id": target.get("run_id"),
                    "helper": target.get("helper"),
                    "activation_time_ns": target.get("time_ns"),
                },
            })
            if kind == "hold-retry":
                entry["hold_state"] = "holding"
                entry["hold_start_ns"] = now
            else:
                entry["hold_state"] = "dropped"
                entry["dropped"] = True
                entry["drop_time_ns"] = now
                entry["drop_reason"] = "exact request intentionally not forwarded; connection closed with no reply"
        with self.state_lock:
            self.state["requests"].append(entry)
        self.save()
        return entry

    def release_observed(self, entry: dict[str, Any]) -> bool:
        release = read_json(self.release_file)
        if not isinstance(release, dict):
            return False
        intercept = entry.get("intercept") or {}
        return (release.get("run_id") == intercept.get("run_id")
                and release.get("pane_id") == intercept.get("pane_id"))

    def _connect_real(self) -> socket.socket:
        real = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        real.settimeout(8)
        real.connect(self.real_socket)
        real.setblocking(False)
        return real

    def _response_for(self, entry: dict[str, Any] | None, line: bytes) -> bytes | None:
        if entry is not None:
            try:
                parsed = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                parsed = None
            response: dict[str, Any] = {
                "time_ns": time.time_ns(),
                "raw": line.decode("utf-8", "replace"),
                "json": parsed,
                "synthetic": False,
            }
            if isinstance(parsed, dict):
                response["success"] = "error" not in parsed and "result" in parsed
                response["error"] = parsed.get("error")
            else:
                response["success"] = False
                response["error"] = {"code": "invalid_json", "message": "response was not valid JSON"}
            with self.state_lock:
                entry["response"] = response
                entry["response_time_ns"] = response["time_ns"]
                entry["forwarded_to_real_server"] = True
            self.save()
        return line

    def handle_client(self, client: socket.socket, connection_id: int, accepted_ns: int) -> None:
        peer_pid, peer_uid, _ = struct.unpack(
            "3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        )
        peer = {"pid": peer_pid, "uid": peer_uid, "identity": proc_identity(peer_pid)}
        real = None
        try:
            client.setblocking(False)
            client_buffer = bytearray()
            real_buffer = bytearray()
            request_by_id: dict[str, dict[str, Any]] = {}
            while not self.stop.is_set():
                sockets = [client] + ([real] if real is not None else [])
                readable, _, _ = select.select(sockets, [], [], 0.2)
                if client in readable:
                    try:
                        data = client.recv(65536)
                    except (BlockingIOError, OSError):
                        data = b""
                    if not data:
                        break
                    client_buffer.extend(data)
                    while b"\n" in client_buffer:
                        raw, _, rest = client_buffer.partition(b"\n")
                        client_buffer[:] = rest
                        if not raw.strip():
                            continue
                        try:
                            parsed = json.loads(raw.decode("utf-8"))
                        except (UnicodeDecodeError, ValueError) as error:
                            self.log_error(connection_id, f"invalid client line: {error}")
                            if real is None:
                                real = self._connect_real()
                            real.sendall(raw + b"\n")
                            continue
                        target, kind = self.classify_target_close(parsed, peer)
                        entry = self.request_entry(connection_id, accepted_ns, raw, parsed, peer, target, kind)
                        if kind == "drop-request":
                            # The exact first close is not forwarded and has no
                            # reply; close only this helper connection.
                            return
                        if parsed.get("id") is not None:
                            request_by_id[str(parsed.get("id"))] = entry
                        if kind == "hold-retry":
                            # Hold the real retry until incomplete-state captures
                            # are complete, then forward it unchanged.
                            while not self.stop.is_set() and not self.release_observed(entry):
                                time.sleep(0.02)
                            if self.stop.is_set():
                                return
                            entry["release_observed_ns"] = time.time_ns()
                            entry["forward_time_ns"] = time.time_ns()
                            if real is None:
                                real = self._connect_real()
                            with self.state_lock:
                                entry["forwarded_to_real_server"] = True
                                entry["action"] = "intercept-hold-forward"
                                entry["hold_state"] = "released"
                            self.save()
                            try:
                                real.sendall(raw + b"\n")
                            except OSError as error:
                                self.log_error(connection_id, f"forward send failed: {error}")
                                break
                        else:
                            if real is None:
                                real = self._connect_real()
                            with self.state_lock:
                                entry["forwarded_to_real_server"] = True
                                entry["forward_time_ns"] = time.time_ns()
                            self.save()
                            try:
                                real.sendall(raw + b"\n")
                            except OSError as error:
                                self.log_error(connection_id, f"forward send failed: {error}")
                                break
                if real is not None and real in readable:
                    try:
                        data = real.recv(65536)
                    except (BlockingIOError, OSError):
                        data = b""
                    if not data:
                        break
                    real_buffer.extend(data)
                    while b"\n" in real_buffer:
                        line, _, rest = real_buffer.partition(b"\n")
                        real_buffer[:] = rest
                        entry = None
                        try:
                            response = json.loads(line.decode("utf-8"))
                        except (UnicodeDecodeError, ValueError):
                            response = None
                        if isinstance(response, dict) and response.get("id") is not None:
                            entry = request_by_id.pop(str(response.get("id")), None)
                        out_line = self._response_for(entry, line)
                        if out_line is None:
                            # Drop only this intercepted response by closing the
                            # matching client connection; other connections remain.
                            return
                        if not out_line.endswith(b"\n"):
                            out_line += b"\n"
                        try:
                            client.sendall(out_line)
                        except OSError as error:
                            self.log_error(connection_id, f"client delivery failed: {error}")
                            return
                        if entry is not None:
                            with self.state_lock:
                                entry["delivered_to_client"] = True
                                entry["delivery_time_ns"] = time.time_ns()
                            self.save()
        except (OSError, ValueError) as error:
            self.log_error(connection_id, error)
        finally:
            if real is not None:
                try:
                    real.close()
                except OSError:
                    pass
            try:
                client.close()
            except OSError:
                pass

    def run(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if os.path.exists(self.proxy_socket):
            raise RuntimeError(f"proxy socket already exists: {self.proxy_socket}")
        sock.bind(self.proxy_socket)
        os.chmod(self.proxy_socket, 0o600)
        sock.listen(32)
        sock.settimeout(0.2)
        atomic_json(self.capture / "proxy-process.json", {
            "pid": os.getpid(),
            "start": (proc_identity(os.getpid()) or {}).get("start"),
            "proxy_socket": self.proxy_socket,
            "real_socket": self.real_socket,
            "capture": str(self.capture),
            "time_ns": time.time_ns(),
        })
        connection_id = 0
        try:
            while not self.stop.is_set():
                try:
                    client, _ = sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                accepted_ns = time.time_ns()
                connection_id += 1
                thread = threading.Thread(
                    target=self.handle_client, args=(client, connection_id, accepted_ns), daemon=True
                )
                thread.start()
        finally:
            sock.close()
            try:
                os.unlink(self.proxy_socket)
            except OSError:
                pass
            atomic_json(self.capture / "proxy-stopped.json", {
                "pid": os.getpid(),
                "start": (proc_identity(os.getpid()) or {}).get("start"),
                "time_ns": time.time_ns(),
                "stopped": True,
            })
            self.save()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--real-socket", required=True)
    parser.add_argument("--proxy-socket", required=True)
    parser.add_argument("--capture", type=Path, required=True)
    args = parser.parse_args()
    args.capture = args.capture.resolve()
    if not args.capture.is_dir():
        parser.error("capture directory must exist")
    proxy = Proxy(args)

    def stop(_signum, _frame):
        proxy.stop.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    proxy.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
