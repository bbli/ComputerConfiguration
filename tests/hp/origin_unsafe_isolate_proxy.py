#!/usr/bin/env python3
"""Targeted test-only public-API observation proxy for CLEAN-UNSAFE-ISOLATE.

Forwards every JSON request/event unchanged between hp and the real named
Herdr server, except the exact helper's pane.process_info request for the
chosen A backing pane: the response shell_pid is replaced by a recorded
mismatch to make only A's ownership observation unsafe. No other response,
mutation, or process signal is synthesized or altered.
"""
from __future__ import annotations

import argparse
import copy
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
    fd, temporary = tempfile.mkstemp(prefix=".unsafe-proxy-", dir=path.parent)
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
        self.state_path = self.capture / "proxy-state.json"
        self.state_lock = threading.RLock()
        self.stop = threading.Event()
        self.state = {
            "pid": os.getpid(),
            "start": (proc_identity(os.getpid()) or {}).get("start"),
            "real_socket": self.real_socket,
            "proxy_socket": self.proxy_socket,
            "target_file": str(self.target_file),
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

    def transform_target(self, parsed: dict[str, Any], peer: dict[str, Any]) -> dict[str, Any] | None:
        if parsed.get("method") != "pane.process_info":
            return None
        params = parsed.get("params") or {}
        target = read_json(self.target_file)
        if not isinstance(target, dict) or target.get("phase") != "active":
            return None
        if not target.get("pane_id") or params.get("pane_id") != target.get("pane_id"):
            return None
        if not exact_identity(peer.get("identity"), target.get("helper")):
            return None
        return target

    def request_entry(self, connection_id: int, raw: bytes, parsed: dict[str, Any],
                      peer: dict[str, Any]) -> dict[str, Any]:
        target = self.transform_target(parsed, peer)
        entry = {
            "connection_id": connection_id,
            "peer": peer,
            "time_ns": time.time_ns(),
            "raw": raw.decode("utf-8", "replace"),
            "id": parsed.get("id"),
            "method": parsed.get("method"),
            "params": parsed.get("params") or {},
            "action": "intercept-transform" if target else "forward",
        }
        if target:
            entry["intercept"] = {
                "pane_id": target.get("pane_id"),
                "terminal_id": target.get("terminal_id"),
                "tab_id": target.get("tab_id"),
                "workspace_id": target.get("workspace_id"),
                "run_id": target.get("run_id"),
                "helper": target.get("helper"),
                "expected_shell_pid": target.get("expected_shell_pid"),
                "synthetic_shell_pid": target.get("synthetic_shell_pid"),
                "activation_time_ns": target.get("time_ns"),
            }
        with self.state_lock:
            self.state["requests"].append(entry)
        self.save()
        return entry

    def _connect_real(self) -> socket.socket:
        real = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        real.settimeout(8)
        real.connect(self.real_socket)
        real.setblocking(False)
        return real

    def _forward_response_line(self, entry: dict[str, Any] | None, line: bytes) -> bytes:
        if entry is None or entry.get("action") != "intercept-transform":
            if entry is not None:
                with self.state_lock:
                    entry["response"] = {
                        "time_ns": time.time_ns(),
                        "raw": line.decode("utf-8", "replace"),
                        "synthetic": False,
                    }
                self.save()
            return line
        try:
            original = json.loads(line.decode("utf-8"))
            changed = copy.deepcopy(original)
            result = changed.get("result")
            info = result.get("process_info") if isinstance(result, dict) else None
            if not isinstance(info, dict):
                raise ValueError("real process_info response lacks result.process_info")
            old = info.get("shell_pid")
            synthetic_value = int(entry["intercept"].get("synthetic_shell_pid"))
            info["shell_pid"] = synthetic_value
            synthetic = json.dumps(changed, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
            with self.state_lock:
                entry["response"] = {
                    "time_ns": time.time_ns(),
                    "raw": synthetic.decode("utf-8", "replace"),
                    "json": changed,
                    "original_raw": line.decode("utf-8", "replace"),
                    "original_json": original,
                    "synthetic": True,
                    "changed_field": "result.process_info.shell_pid",
                    "original_shell_pid": old,
                    "synthetic_shell_pid": synthetic_value,
                }
            self.save()
            return synthetic
        except (UnicodeDecodeError, ValueError, TypeError) as error:
            self.log_error(entry.get("connection_id", -1), f"response transform failed: {error}")
            with self.state_lock:
                entry["response"] = {
                    "time_ns": time.time_ns(),
                    "raw": line.decode("utf-8", "replace"),
                    "synthetic": False,
                    "transform_error": str(error),
                }
            self.save()
            return line

    def handle_client(self, client: socket.socket, connection_id: int) -> None:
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
                        entry = self.request_entry(connection_id, raw, parsed, peer)
                        if parsed.get("id") is not None:
                            request_by_id[str(parsed.get("id"))] = entry
                        if real is None:
                            real = self._connect_real()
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
                        out_line = self._forward_response_line(entry, line)
                        if not out_line.endswith(b"\n"):
                            out_line += b"\n"
                        try:
                            client.sendall(out_line)
                        except OSError as error:
                            self.log_error(connection_id, f"client delivery failed: {error}")
                            return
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
                connection_id += 1
                thread = threading.Thread(
                    target=self.handle_client, args=(client, connection_id), daemon=True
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
