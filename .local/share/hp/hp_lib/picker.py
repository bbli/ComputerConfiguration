"""Terminal-native fuzzy picker with live read-only screen previews."""
import os
import re
import select
import termios
import tty

_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[@-_])")


def _fit(text, width):
    """Keep ANSI styling while fitting at most width visible cells."""
    out = []
    used = 0
    index = 0
    for match in _ANSI.finditer(text):
        chunk = text[index:match.start()]
        if used < width:
            take = chunk[: width - used]
            out.append(take)
            used += len(take)
        out.append(match.group(0))
        index = match.end()
    chunk = text[index:]
    if used < width:
        out.append(chunk[: width - used])
    out.append("\x1b[0m")
    return "".join(out)


def _visible(text, width):
    plain = _ANSI.sub("", text).replace("\r", "")
    return plain[:width].ljust(width)


def _matches(query, row_text):
    needle = query.casefold()
    if not needle:
        return True
    haystack = row_text.casefold()
    position = 0
    for character in needle:
        found = haystack.find(character, position)
        if found < 0:
            return False
        position = found + 1
    return True


def _terminal_size():
    try:
        size = os.get_terminal_size(1)
        return max(40, size.columns), max(10, size.lines)
    except OSError:
        return 80, 24


def _render(candidates, filtered, selected, query, preview, cols, rows):
    left = max(20, int(cols * 0.4) - 1)
    divider_col = left + 2
    preview_col = left + 4
    right = max(8, cols - preview_col + 1)
    lines = ["\x1b[2J\x1b[H"]
    header = "hp: select an original live run (Esc cancels)"
    lines.append(f"\x1b[1;1H{_visible(header, left)}")
    lines.append(f"\x1b[2;1H{_visible('> ' + query, left)}")
    lines.append(f"\x1b[3;1H{_visible(f'{len(filtered)}/{len(candidates)}', left)}")
    for row in range(1, rows + 1):
        lines.append(f"\x1b[{row};{divider_col}H│")
    if filtered:
        selected = min(max(0, selected), len(filtered) - 1)
        visible_rows = rows - 4
        start = max(0, selected - visible_rows + 1)
        for offset, row in enumerate(filtered[start:start + visible_rows]):
            run, pane = row
            title = pane.get("title") or pane.get("terminal_title_stripped") or run["kind"]
            status = pane.get("agent_status", "unknown")
            marker = "> " if start + offset == selected else "  "
            text = f"{marker}{run['name']}    {title}    {status}"
            text = text.replace("\r", " ").replace("\n", " ")[:left]
            if start + offset == selected:
                text = f"\x1b[7m{text.ljust(left)}\x1b[0m"
            lines.append(f"\x1b[{4 + offset};1H{text}\x1b[K")
        try:
            text = preview(filtered[selected][0])
        except Exception:
            text = "Preview unavailable"
        if not isinstance(text, str):
            text = "Preview unavailable"
        preview_lines = [line.rstrip("\r") for line in text.split("\n")]
        for row in range(1, rows + 1):
            content = preview_lines[row - 1] if row - 1 < len(preview_lines) else ""
            lines.append(f"\x1b[{row};{preview_col}H{_fit(content, right)}\x1b[K")
    else:
        lines.append(f"\x1b[1;{preview_col}H{_visible('No matches', right)}")
    return "".join(lines)


def choose(candidates, preview, header=None):
    """Return the selected candidate tuple, or None when cancelled."""
    if not candidates:
        return None
    selected = 0
    query = ""
    stdin = 0
    stdout = 1
    old = termios.tcgetattr(stdin)
    try:
        tty.setraw(stdin)
        os.write(stdout, b"\x1b[?1049h\x1b[?25l")
        dirty = True
        while True:
            if dirty:
                cols, rows = _terminal_size()
                filtered = [
                    (run, pane)
                    for run, pane in candidates
                    if _matches(query, f"{run['name']} {pane.get('title') or pane.get('terminal_title_stripped') or run['kind']} {pane.get('agent_status', 'unknown')}")
                ]
                selected = min(selected, max(0, len(filtered) - 1)) if filtered else 0
                os.write(stdout, _render(candidates, filtered, selected, query, preview, cols, rows).encode("utf-8", "replace"))
                dirty = False
            ready, _, _ = select.select([stdin], [], [], 0.2)
            if not ready:
                dirty = True
                continue
            data = os.read(stdin, 4096)
            if not data:
                return None
            index = 0
            while index < len(data):
                byte = data[index]
                if byte == 0x1B:
                    rest = data[index:]
                    if rest.startswith(b"\x1b[A"):
                        if filtered:
                            selected = max(0, selected - 1)
                        index += 3
                    elif rest.startswith(b"\x1b[B"):
                        if filtered:
                            selected = min(len(filtered) - 1, selected + 1)
                        index += 3
                    elif rest.startswith(b"\x1b[5~"):
                        if filtered:
                            selected = max(0, selected - 5)
                        index += 4
                    elif rest.startswith(b"\x1b[6~"):
                        if filtered:
                            selected = min(len(filtered) - 1, selected + 5)
                        index += 4
                    else:
                        return None
                    dirty = True
                    continue
                if byte in (0x0D, 0x0A):
                    return filtered[selected] if filtered else None
                if byte in (0x03,):
                    return None
                if byte in (0x15,):
                    query = ""
                    selected = 0
                    dirty = True
                    index += 1
                    continue
                if byte in (0x7F, 0x08):
                    query = query[:-1]
                    selected = 0
                    dirty = True
                    index += 1
                    continue
                if 32 <= byte < 127:
                    query += chr(byte)
                    selected = 0
                    dirty = True
                index += 1
    finally:
        try:
            os.write(stdout, b"\x1b[0m\x1b[?25h\x1b[?1049l")
        except OSError:
            pass
        termios.tcsetattr(stdin, termios.TCSADRAIN, old)
