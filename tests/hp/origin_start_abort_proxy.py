#!/usr/bin/env python3
"""Transparent test-only public-socket latch for ORIGIN-START-ABORT.

All JSON requests/events are forwarded unchanged to the real named Herdr
server. Only an exact helper's pane.close for the retained dedicated pane,
after the matching stop-result reports complete/reaped, is held until the
observer-driven proxy release marker exists. The original request is then
forwarded unchanged and the real server response is returned. No response is
synthesized. This is test support, not product source.
"""
from __future__ import annotations

import argparse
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
    fd, temporary = tempfile.mkstemp(prefix=".abort-proxy-", dir=path.parent)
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
        self.target_file = self.capture / "proxy-target-pane.json"
        self.release_file = self.capture / "proxy-release-pane-close"
        self.state_path = self.capture / "proxy-state.json"
        self.state_lock = threading.RLock()
        self.stop = threading.Event()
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

    def request_entry(self, connection_id: int, raw: bytes, parsed: dict[str, Any],
                      peer: dict[str, Any]) -> dict[str, Any]:
        entry = {
            "connection_id": connection_id,
            "peer": peer,
            "time_ns": time.time_ns(),
            "raw": raw.decode("utf-8", "replace"),
            "id": parsed.get("id"),
            "method": parsed.get("method"),
            "params": parsed.get("params") or {},
            "action": "forward",
        }
        with self.state_lock:
            self.state["requests"].append(entry)
        self.save()
        return entry

    def hold_target(self, parsed: dict[str, Any], peer: dict[str, Any]) -> dict[str, Any] | None:
        if parsed.get("method") != "pane.close":
            return None
        params = parsed.get("params") or {}
        target = read_json(self.target_file)
        if not isinstance(target, dict):
            return None
        if not target.get("pane_id") or params.get("pane_id") != target.get("pane_id"):
            return None
        peer_identity = peer.get("identity") if isinstance(peer, dict) else None
        if not exact_identity(peer_identity, target.get("helper")):
            return None
        run_dir = Path(target.get("run_dir") or "")
        stop = read_json(run_dir / "stop-result.json") if target.get("run_dir") else None
        if not (isinstance(stop, dict)
                and stop.get("run_id") == target.get("run_id")
                and stop.get("child") == target.get("child")
                and stop.get("complete") is True
                and stop.get("original_reaped") is True):
            return None
        return target

    def wait_release(self, entry: dict[str, Any], target: dict[str, Any]) -> None:
        with self.state_lock:
            entry["hold"] = {
                "state": "held",
                "time_ns": time.time_ns(),
                "target_pane_id": target.get("pane_id"),
                "target_terminal_id": target.get("terminal_id"),
                "target_tab_id": target.get("tab_id"),
                "target_run_id": target.get("run_id"),
                "target_helper": target.get("helper"),
                "max_hold_seconds": self.args.hold_seconds,
                "release_marker_present": False,
                "timed_out": False,
            }
        self.save()
        deadline = time.monotonic() + self.args.hold_seconds
        while not self.release_file.exists() and time.monotonic() < deadline:
            time.sleep(0.03)
        released_by_marker = self.release_file.exists()
        with self.state_lock:
            entry["hold"].update({
                "state": "release-forward" if released_by_marker else "timeout-forward",
                "released_time_ns": time.time_ns(),
                "release_marker_present": released_by_marker,
                "timed_out": not released_by_marker,
            })
        self.save()

    def _connect_real(self) -> socket.socket:
        real = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        real.settimeout(8)
        real.connect(self.real_socket)
        real.setblocking(False)
        return real

    def handle_client(self, client: socket.socket, connection_id: int) -> None:
        peer_pid, peer_uid, _ = struct.unpack(
            "3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        )
        peer = {
            "pid": peer_pid,
            "uid": peer_uid,
            "identity": proc_identity(peer_pid),
        }
        real = None
        try:
            client.setblocking(False)
            client_buffer = bytearray()
            real_buffer = bytearray()
            request_by_id: dict[str, dict[str, Any]] = {}
            while not self.stop.is_set():
                import select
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
                        request_by_id[str(parsed.get("id"))] = entry
                        target = self.hold_target(parsed, peer)
                        if target:
                            self.wait_release(entry, target)
                            with self.state_lock:
                                entry["forward_time_ns"] = time.time_ns()
                            self.save()
                        if real is None:
                            # Lazy connection keeps idle socket timeouts out of
                            # the test latch window and forwards the real request
                            # only after release.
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
                    try:
                        client.sendall(data)
                    except OSError as error:
                        self.log_error(connection_id, f"client delivery failed: {error}")
                        break
                    while b"\n" in real_buffer:
                        line, _, rest = real_buffer.partition(b"\n")
                        real_buffer[:] = rest
                        if not line.strip():
                            continue
                        try:
                            response = json.loads(line.decode("utf-8"))
                        except (UnicodeDecodeError, ValueError):
                            continue
                        request_id = response.get("id")
                        if request_id is not None:
                            raw_request = request_by_id.get(str(request_id))
                            if raw_request is not None:
                                with self.state_lock:
                                    raw_request["response"] = {
                                        "time_ns": time.time_ns(),
                                        "raw": line.decode("utf-8", "replace"),
                                        "json": response,
                                        "delivered_to_client": True,
                                    }
                                self.save()
                            if request_id == "hp-events" and "result" in response:
                                with self.state_lock:
                                    self.state.setdefault("subscriptions", []).append({
                                        "connection_id": connection_id,
                                        "peer": peer,
                                        "ack_time_ns": time.time_ns(),
                                        "raw": line.decode("utf-8", "replace"),
                                    })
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
    parser.add_argument("--hold-seconds", type=float, default=7.0)
    args = parser.parse_args()
    args.capture = args.capture.resolve()
    if not args.capture.is_dir():
        parser.error("capture directory must exist")
    if args.hold_seconds <= 0 or args.hold_seconds >= 7.5:
        parser.error("hold-seconds must be positive and below hp socket timeout")
    proxy = Proxy(args)

    def stop(_signum, _frame):
        proxy.stop.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    proxy.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
