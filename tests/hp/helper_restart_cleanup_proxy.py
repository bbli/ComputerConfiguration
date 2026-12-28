#!/usr/bin/env python3
"""Transparent owned Herdr API proxy with a target-only pane.close request hold.

All ordinary requests and responses are forwarded unchanged.  Only a pane.close
whose exact pane_id is named in the capture-local hold-target.json is held before
forwarding, and is forwarded to the real server unchanged when its release file
appears.  No synthetic response, lifecycle record or product state is created.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import socket
import struct
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

SO_PEERCRED = 17
MAX_BUFFER = 24 * 1024 * 1024


def proc_identity(pid: int) -> dict[str, Any] | None:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        fields = raw[raw.rfind(") ") + 2:].split()
        if fields[0] == "Z":
            return None
        return {"pid": pid, "start": fields[19]}
    except (OSError, IndexError, ValueError):
        return None


def proc_argv(pid: int) -> list[str]:
    try:
        return [part.decode("utf-8", "replace") for part in
                Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if part]
    except OSError:
        return []


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".cleanup-proxy-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, default=str)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class Proxy:
    def __init__(self, args: argparse.Namespace):
        self.real_socket = args.real_socket
        self.proxy_socket = args.proxy_socket
        self.capture = args.capture.resolve()
        self.state_path = self.capture / "proxy-state.json"
        self.control_path = self.capture / "hold-target.json"
        self.trace_path = self.capture / "proxy-trace.jsonl"
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.connections = 0
        self.peers: list[dict[str, Any]] = []
        self.requests: dict[int, dict[str, Any]] = {}
        self.responses: list[dict[str, Any]] = []
        self.methods: list[dict[str, Any]] = []
        self.holds: list[dict[str, Any]] = []
        self.state: dict[str, Any] = {
            "process": proc_identity(os.getpid()), "real_socket": self.real_socket,
            "proxy_socket": self.proxy_socket, "started_ns": time.time_ns(),
            "peers": self.peers, "requests": [], "responses": self.responses,
            "methods": self.methods, "holds": self.holds,
            "subscription_acknowledged": None, "errors": [],
        }

    def trace(self, kind: str, **values: Any) -> None:
        with self.lock:
            entry = {"time_ns": time.time_ns(), "kind": kind, **values}
            with open(self.trace_path, "a", encoding="utf-8") as stream:
                stream.write(json.dumps(entry, default=str) + "\n")

    def publish(self) -> None:
        with self.lock:
            atomic_json(self.state_path, self.state)

    def error(self, message: str) -> None:
        with self.lock:
            self.state["errors"].append(message)
            self.publish()
        self.trace("error", message=message)

    def parse_line(self, line: bytes) -> Any | None:
        try:
            return json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None

    def record_request(self, conn: int, line: bytes) -> None:
        payload = self.parse_line(line)
        if not isinstance(payload, dict):
            return
        method = payload.get("method")
        request_id = payload.get("id")
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        with self.lock:
            entry = {"conn": conn, "id": request_id, "method": method,
                     "time_ns": time.time_ns(),
                     "params": {k: params[k] for k in
                                ("pane_id", "tab_id", "workspace_id", "source", "format")
                                if k in params}}
            self.requests[conn] = entry
            self.state["requests"] = [r for r in self.requests.values()
                                      if r.get("method") != "events.subscribe"]
            self.methods.append({k: entry[k] for k in ("conn", "id", "method", "time_ns")})
            del self.methods[:-1024]
        self.trace("request", **entry)

    def record_response(self, conn: int, line: bytes) -> None:
        payload = self.parse_line(line)
        if not isinstance(payload, dict):
            return
        request = None
        with self.lock:
            request = self.requests.get(conn)
            entry = {"conn": conn, "id": payload.get("id"),
                     "request_method": request.get("method") if request else None,
                     "time_ns": time.time_ns(),
                     "response_sha256": hashlib.sha256(line).hexdigest(),
                     "response_bytes": len(line)}
            self.responses.append(entry)
            del self.responses[:-256]
            if (request and request.get("method") == "events.subscribe"
                    and isinstance(payload.get("result"), dict)
                    and payload["result"].get("type") == "subscription_started"):
                self.state["subscription_acknowledged"] = {
                    **entry, "time_ns": time.time_ns()}
        self.trace("response", **entry)

    def hold_if_target(self, conn: int, peer: dict[str, Any], raw_line: bytes) -> None:
        payload = self.parse_line(raw_line)
        if not isinstance(payload, dict) or payload.get("method") != "pane.close":
            return
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        pane_id = params.get("pane_id")
        control = read_json(self.control_path)
        if not isinstance(control, dict) or control.get("pane_id") != pane_id:
            return
        release_path = control.get("release")
        if not isinstance(release_path, str) or not release_path:
            return
        if Path(release_path).exists():
            return
        with self.lock:
            # Avoid double-recording the same already-held request snapshot.
            existing = next((item for item in self.holds
                             if item.get("pane_id") == pane_id
                             and item.get("release_path") == release_path
                             and item.get("status") == "holding"
                             and item.get("request_id") == payload.get("id")), None)
            if existing is None:
                record = {
                    "pane_id": pane_id, "request_id": payload.get("id"),
                    "method": "pane.close", "conn": conn, "peer": peer,
                    "request": payload, "request_time_ns": time.time_ns(),
                    "release_path": release_path, "status": "holding",
                    "forwarded_to_real_server": False,
                    "request_sha256": hashlib.sha256(raw_line).hexdigest(),
                }
                self.holds.append(record)
                self.publish()
                self.trace("held_real_request", pane_id=pane_id,
                           request_id=payload.get("id"), peer=peer,
                           request_sha256=record["request_sha256"])
                held = record
            else:
                held = existing
        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline:
            if Path(release_path).exists() or self.stop.is_set():
                break
            time.sleep(0.02)
        released = Path(release_path).exists()
        with self.lock:
            held["status"] = "released" if released else "released_by_proxy_bound"
            held["release_observed_ns"] = time.time_ns()
            held["forwarded_to_real_server"] = True
            held["released_by_file"] = released
            self.publish()
        self.trace("forwarding_released_real_request", pane_id=pane_id,
                   request_id=payload.get("id"), released_by_file=released,
                   request_sha256=held["request_sha256"])

    def relay(self, source: socket.socket, destination: socket.socket,
              direction: str, conn: int, peer: dict[str, Any]) -> None:
        buffer = bytearray()
        json_mode: bool | None = True if direction == "request" else None
        try:
            while not self.stop.is_set():
                chunk = source.recv(65536)
                if not chunk:
                    break
                if json_mode is None:
                    json_mode = chunk.lstrip().startswith(b"{")
                if json_mode:
                    buffer.extend(chunk)
                    if len(buffer) > MAX_BUFFER:
                        self.error(f"connection {conn} JSON observation buffer exceeded bound")
                        destination.sendall(bytes(buffer)); buffer.clear()
                        json_mode = False
                        continue
                    while b"\n" in buffer:
                        line, _, remainder = buffer.partition(b"\n")
                        buffer[:] = remainder
                        raw_line = bytes(line) + b"\n"
                        if direction == "request":
                            self.record_request(conn, raw_line)
                            self.hold_if_target(conn, peer, raw_line)
                            destination.sendall(raw_line)
                        else:
                            self.record_response(conn, raw_line)
                            destination.sendall(raw_line)
                else:
                    destination.sendall(chunk)
            if buffer and not self.stop.is_set():
                destination.sendall(bytes(buffer))
                if json_mode:
                    if direction == "request":
                        self.record_request(conn, bytes(buffer))
                    else:
                        self.record_response(conn, bytes(buffer))
        except OSError as error:
            if not self.stop.is_set():
                self.trace("relay_end", conn=conn, direction=direction, error=str(error))
        finally:
            try:
                destination.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    def handle(self, client: socket.socket) -> None:
        with self.lock:
            self.connections += 1
            conn = self.connections
        peer_creds = client.getsockopt(socket.SOL_SOCKET, SO_PEERCRED, struct.calcsize("3i"))
        pid, uid, _gid = struct.unpack("3i", peer_creds)
        identity = proc_identity(pid)
        argv = proc_argv(pid)
        is_helper = "_helper" in argv and len(argv) >= 5 and argv[2:3] == ["_helper"] \
            and argv[1].endswith("/.local/bin/hp")
        peer = {"pid": pid, "uid": uid, "identity": identity, "argv": argv,
                "conn": conn, "target_helper": is_helper, "time_ns": time.time_ns()}
        with self.lock:
            self.peers.append(peer)
            del self.peers[:-128]
            if is_helper:
                self.state["target_helper"] = peer
            self.publish()
        self.trace("accepted", **peer)
        try:
            real = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            real.connect(self.real_socket)
        except OSError as error:
            self.error(f"connection {conn} real server connect failed: {error}")
            client.close()
            return
        t1 = threading.Thread(target=self.relay,
                              args=(client, real, "request", conn, peer), daemon=True)
        t2 = threading.Thread(target=self.relay,
                              args=(real, client, "response", conn, peer), daemon=True)
        t1.start(); t2.start()
        t1.join(); t2.join()
        try: client.close()
        except OSError: pass
        try: real.close()
        except OSError: pass
        self.trace("closed", conn=conn, peer=peer)

    def run(self) -> int:
        self.capture.mkdir(parents=True, exist_ok=True)
        if Path(self.proxy_socket).exists():
            Path(self.proxy_socket).unlink()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(self.proxy_socket)
        os.chmod(self.proxy_socket, 0o600)
        listener.listen(128)
        listener.settimeout(0.2)
        self.publish()
        self.trace("listening", proxy_socket=self.proxy_socket,
                   real_socket=self.real_socket, process=self.state["process"])

        def stop(_signum, _frame):
            self.stop.set()

        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, stop)
        try:
            while not self.stop.is_set():
                try:
                    client, _ = listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    if self.stop.is_set():
                        break
                    raise
                threading.Thread(target=self.handle, args=(client,), daemon=True).start()
        finally:
            try: listener.close()
            except OSError: pass
            self.state["stopped_ns"] = time.time_ns()
            self.publish()
            self.trace("stopped")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--real-socket", required=True)
    parser.add_argument("--proxy-socket", required=True)
    parser.add_argument("--capture", type=Path, required=True)
    args = parser.parse_args()
    if not args.capture.is_absolute():
        parser.error("capture must be absolute")
    return Proxy(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
