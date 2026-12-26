"""Private original-output delivery; Herdr remains the terminal-state authority.

The supervisor owns this channel. A late client pauses PTY reads until a backing
cursor report witnesses processing of earlier output, then restores one fresh
Herdr frame before resuming. No frame/raw timeline is inferred from timestamps.
"""
import base64
import json
import os
import re
import socket
import struct
import time

from .herdr import HpError
from .state import process_matches, read_json
from .terminal import write_all

MAX_PENDING = 8 * 1024 * 1024
CPR = re.compile(rb"\x1b\[\d+;\d+R")


def packet(value):
    return json.dumps(value, separators=(",", ":")).encode() + b"\n"


class TerminalModes:
    """Retain mode-setting sequences, not cells, cursor or a terminal emulator."""
    def __init__(self):
        self.pending = bytearray()
        self.private = {}
        self.keyboard = b""
        self.modify_keys = b""
        self.sgr = bytearray()
        self.boundary_state = "ground"
        self.csi = bytearray()
        self.synchronized = False

    @property
    def at_boundary(self):
        return self.boundary_state == "ground" and not self.synchronized

    def feed(self, data):
        # Only inject the backing query between complete escape strings and
        # completed synchronized-output blocks, never inside a fragmented OSC.
        for byte in data:
            state = self.boundary_state
            if state == "ground":
                if byte == 27:
                    self.boundary_state = "escape"
            elif state == "escape":
                if byte == 91:
                    self.boundary_state = "csi"
                    self.csi.clear()
                elif byte in (93, 80, 95, 94, 88):
                    self.boundary_state = "string"
                elif byte in (40, 41, 42, 43, 35, 37):
                    self.boundary_state = "intermediate"
                else:
                    self.boundary_state = "ground"
            elif state == "intermediate":
                self.boundary_state = "ground"
            elif state == "csi":
                self.csi.append(byte)
                if 0x40 <= byte <= 0x7e:
                    if self.csi == b"?2026h":
                        self.synchronized = True
                    elif self.csi == b"?2026l":
                        self.synchronized = False
                    self.boundary_state = "ground"
                elif len(self.csi) > 4096:
                    self.csi.clear()
            elif state == "string":
                if byte == 7:
                    self.boundary_state = "ground"
                elif byte == 27:
                    self.boundary_state = "string_escape"
            elif state == "string_escape":
                self.boundary_state = "ground" if byte == 92 else "string"
        self.pending.extend(data)
        while self.pending:
            start = self.pending.find(b"\x1b[")
            if start < 0:
                self.pending[:] = b"\x1b" if self.pending.endswith(b"\x1b") else b""
                return
            del self.pending[:start]
            match = re.match(rb"\x1b\[[0-?]*[ -/]*[@-~]", self.pending)
            if not match:
                if len(self.pending) > 4096:
                    self.pending.clear()
                return
            token = match[0]
            del self.pending[:len(token)]
            mode = re.fullmatch(rb"\x1b\[\?([\d;]+)([hl])", token)
            if mode:
                for number in mode[1].split(b";"):
                    # Alternate screens must be managed by their original bytes,
                    # never entered just to display a restored screen.
                    if number not in (b"47", b"1047", b"1049", b"2026"):
                        self.private[number] = b"\x1b[?" + number + mode[2]
            if re.fullmatch(rb"\x1b\[>[\d;]*u", token):
                self.keyboard = token.replace(b">", b"=", 1)
            elif re.fullmatch(rb"\x1b\[=[\d;]*u", token):
                self.keyboard = token
            elif re.fullmatch(rb"\x1b\[<[\d;]*u", token):
                self.keyboard = b"\x1b[=0u"
            elif re.fullmatch(rb"\x1b\[>4;\d+m", token):
                self.modify_keys = token
            elif re.fullmatch(rb"\x1b\[[\d;:]*m", token):
                if token in (b"\x1b[m", b"\x1b[0m") or token.startswith(b"\x1b[0;"):
                    self.sgr.clear()
                self.sgr.extend(token)
                if len(self.sgr) > 4096:
                    del self.sgr[:-4096]

    def snapshot(self):
        return b"".join(self.private.values()) + self.keyboard + self.modify_keys + bytes(self.sgr)


class OutputRelay:
    """Own bounded delivery, pause/resume and completion for the original run."""
    def __init__(self, path, run_id):
        self.path = path
        self.run_id = run_id
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path / "output.sock"))
        os.chmod(path / "output.sock", 0o600)
        self.server.listen(4)
        self.server.setblocking(False)
        self.peer = None
        self.subscribed = False
        self.incoming = bytearray()
        self.outgoing = bytearray()
        self.startup = bytearray()
        self.startup_lost = False
        self.first = True
        self.position = 0
        self.paused = False
        self.barrier = False
        self.snapshot_requested = False
        self.barrier_input = bytearray()
        self.pause_at = None
        self.modes = TerminalModes()
        self.result = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.disconnect()
        self.server.close()
        (self.path / "output.sock").unlink(missing_ok=True)

    def disconnect(self):
        if self.peer:
            self.peer.close()
        self.peer = None
        self.subscribed = False
        self.incoming.clear()
        self.outgoing.clear()
        self.paused = self.barrier = self.snapshot_requested = False
        self.pause_at = None
        self.barrier_input.clear()

    def queue(self, value):
        if self.peer:
            self.outgoing.extend(packet(value))
            if len(self.outgoing) > MAX_PENDING * 2:
                # A stalled disposable client must not stall or kill the agent.
                self.disconnect()

    def ready(self, snapshot):
        self.queue({"type": "ready", "run_id": self.run_id,
                    "position": self.position if snapshot else 0,
                    "snapshot": snapshot,
                    "modes": base64.b64encode(self.modes.snapshot()).decode()})

    def service(self):
        try:
            peer, _ = self.server.accept()
        except BlockingIOError:
            peer = None
        if peer:
            uid = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
            if uid != os.getuid():
                peer.close()
            else:
                if self.peer:
                    try:
                        self.peer.send(packet({"type": "displaced", "run_id": self.run_id}))
                    except OSError:
                        pass
                self.disconnect()
                self.peer = peer
                peer.setblocking(False)
        if not self.peer:
            return
        try:
            try:
                data = self.peer.recv(65536)
            except BlockingIOError:
                data = None
            if data == b"":
                self.disconnect()
                return
            if data:
                self.incoming.extend(data)
                if len(self.incoming) > 65536:
                    self.disconnect()
                    return
                while b"\n" in self.incoming:
                    line, _, rest = self.incoming.partition(b"\n")
                    self.incoming[:] = rest
                    command = json.loads(line)
                    if command.get("run_id") != self.run_id:
                        self.disconnect()
                        return
                    if command["type"] == "attach":
                        self.subscribed = True
                        self.paused = True
                        self.pause_at = time.monotonic()
                        if command.get("initial") and self.first:
                            if self.startup_lost:
                                self.queue({"type": "error", "message": "initial output exceeded delivery buffer"})
                            else:
                                self.ready(False)
                                if self.startup:
                                    self.queue({"type": "output", "position": 0,
                                                "bytes": base64.b64encode(self.startup).decode()})
                            self.startup.clear()
                            self.first = False
                        else:
                            self.first = False
                            self.startup.clear()
                            self.snapshot_requested = True
                            self.paused = False
                            self.pause_at = time.monotonic()
                            self.begin_snapshot()
                    elif command["type"] == "resume":
                        self.paused = False
                        self.pause_at = None
                    elif command["type"] == "release":
                        self.disconnect()
                        return
                    else:
                        self.disconnect()
                        return
            self.begin_snapshot()
            if self.pause_at and time.monotonic() - self.pause_at > 30:
                self.queue({"type": "error", "message": "current-screen handoff timed out"})
                self.paused = self.barrier = self.snapshot_requested = False
                self.pause_at = None
            if self.outgoing:
                try:
                    count = self.peer.send(self.outgoing)
                    del self.outgoing[:count]
                except BlockingIOError:
                    pass
        except (OSError, ValueError, KeyError):
            self.disconnect()

    def begin_snapshot(self):
        if self.snapshot_requested and self.modes.at_boundary:
            self.snapshot_requested = False
            self.paused = self.barrier = True
            # Same backing PTY: response witnesses preceding output processing.
            write_all(1, b"\x1b[6n")

    def backing_input(self, data):
        if not self.barrier:
            return data
        self.barrier_input.extend(data)
        match = CPR.search(self.barrier_input)
        if match:
            data = bytes(self.barrier_input[:match.start()] + self.barrier_input[match.end():])
            self.barrier_input.clear()
            self.barrier = False
            self.ready(True)
            return data
        # Keep only a possible fragmented response, never hold ordinary input.
        start = self.barrier_input.rfind(b"\x1b")
        if start >= 0 and re.fullmatch(rb"\x1b(?:\[(?:\d*(?:;\d*)?)?)?", self.barrier_input[start:]):
            data = bytes(self.barrier_input[:start])
            del self.barrier_input[:start]
            return data
        data = bytes(self.barrier_input)
        self.barrier_input.clear()
        return data

    def publish(self, data):
        self.modes.feed(data)
        if self.first:
            if len(self.startup) + len(data) <= MAX_PENDING:
                self.startup.extend(data)
            else:
                self.startup_lost = True
                self.startup.clear()
        if self.subscribed and not self.snapshot_requested:
            self.queue({"type": "output", "position": self.position,
                        "bytes": base64.b64encode(data).decode()})
        self.position += len(data)

    def finish(self, result):
        self.result = result
        self.queue({"type": "end", "run_id": self.run_id,
                    "position": self.position, "result": result})


def connect_output(path, run, token, initial):
    """Bind to the retained supervisor, not merely an equal path/run name."""
    ready = read_json(path / "ready.json")
    stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stream.settimeout(30)
    try:
        stream.connect(str(path / "output.sock"))
        pid, uid, _ = struct.unpack("3i", stream.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.getuid() or not ready or pid != ready["supervisor"]["pid"] or not process_matches(ready["supervisor"]):
            raise HpError("original output supervisor identity changed")
        stream.sendall(packet({"type": "attach", "run_id": run["id"],
                               "token": token, "initial": initial}))
        buffer = bytearray()
        while b"\n" not in buffer:
            data = stream.recv(65536)
            if not data:
                raise HpError("original output link ended before attachment")
            buffer.extend(data)
        line, _, rest = buffer.partition(b"\n")
        event = json.loads(line)
        if event.get("type") != "ready" or event.get("run_id") != run["id"]:
            raise HpError("original output attachment failed: " + event.get("message", "invalid readiness"))
        stream.settimeout(None)
        return stream, event, bytearray(rest)
    except BaseException:
        stream.close()
        raise
