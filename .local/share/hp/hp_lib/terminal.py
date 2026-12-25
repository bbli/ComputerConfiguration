"""Local terminal lifetime and incremental input framing, not agent key policy."""
import os
import re
import struct
import termios
import fcntl
import tty


RESTORE = b"\x1b[?2026l\x1b[<u\x1b[>4;0m\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1004l\x1b[?2004l\x1b[0m\x1b[?25h\x1b[?1049l"


def write_all(fd, data):
    view = memoryview(data)
    while view:
        count = os.write(fd, view)
        view = view[count:]


def terminal_size(fd=0):
    rows, cols, _, _ = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
    return max(cols, 1), max(rows, 1)


def resize_pty(fd, cols, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


class LocalTerminal:
    def __enter__(self):
        self.saved = termios.tcgetattr(0)
        tty.setraw(0)
        try:
            write_all(1, b"\x1b[?1049h\x1b[2J\x1b[H\x1b[?2004h\x1b[>1u")
        except BaseException:
            termios.tcsetattr(0, termios.TCSANOW, self.saved)
            raise
        return self

    def __exit__(self, *_):
        try:
            write_all(1, RESTORE)
        finally:
            termios.tcsetattr(0, termios.TCSANOW, self.saved)


class InputDecoder:
    """Keep escape sequences/paste opaque; reserve only logical Ctrl+B,q.

    Application Ctrl+C/D are forwarded, never converted into client signals.
    """
    def __init__(self):
        self.buffer = bytearray()
        self.prefix = None
        self.paste = False

    def feed(self, data):
        self.buffer.extend(data)
        output = []
        while self.buffer:
            token = self._token()
            if token is None:
                break
            if self.paste:
                if token == b"\x1b[201~":
                    self.paste = False
                output.append(("input", token))
                continue
            if token == b"\x1b[200~":
                if self.prefix:
                    output.append(("input", self.prefix))
                    self.prefix = None
                self.paste = True
                output.append(("input", token))
                continue
            key, press = self._key(token)
            if self.prefix:
                if key == "prefix" and not press:
                    # Suppress release/repeat events while a press is pending.
                    continue
                previous, self.prefix = self.prefix, None
                if key == "q" and press:
                    output.append(("detach", b""))
                    self.buffer.clear()
                    break
                if key == "prefix":
                    output.append(("input", token))
                    continue
                output.append(("input", previous))
            if key == "prefix" and press:
                self.prefix = token
            else:
                output.append(("input", token))
        return output

    def flush_escape(self):
        # Idle expiry preserves incomplete escapes verbatim rather than wedging
        # future input behind a truncated terminal report. Paste is never parsed
        # as a shortcut, including its fragmented closing marker.
        if self.buffer and self.buffer[0] == 27:
            data = (self.prefix or b"") + bytes(self.buffer)
            self.buffer.clear()
            self.prefix = None
            return [("input", data)]
        return []

    def _token(self):
        data = self.buffer
        if data[0] != 27:
            token = bytes(data[:1])
            del data[:1]
            return token
        if len(data) < 2:
            return None
        if data[1] == 91:
            for index in range(2, len(data)):
                if 0x40 <= data[index] <= 0x7e:
                    token = bytes(data[:index + 1])
                    del data[:index + 1]
                    return token
            return None
        if data[1] in (93, 80, 95):  # OSC/DCS/APC: opaque through ST or BEL
            for index in range(2, len(data)):
                if data[index] == 7 or data[index - 1:index + 1] == b"\x1b\\":
                    token = bytes(data[:index + 1])
                    del data[:index + 1]
                    return token
            return None
        token = bytes(data[:2])
        del data[:2]
        return token

    @staticmethod
    def _key(token):
        if token == b"\x02":
            return "prefix", True
        if token == b"q":
            return "q", True
        match = re.fullmatch(rb"\x1b\[(\d+)(?:;(\d+)(?::(\d+))?)?u", token)
        if match:
            code = int(match[1])
            mods = int(match[2] or b"1")
            event = int(match[3] or b"1")
            key = "prefix" if code == 98 and mods == 5 else "q" if code == 113 and mods == 1 else None
            return key, event == 1
        match = re.fullmatch(rb"\x1b\[27;(\d+);(\d+)~", token)
        if match:
            key = "prefix" if match[1] == b"5" and match[2] == b"98" else "q" if match[1] == b"1" and match[2] == b"113" else None
            return key, True
        return None, True
