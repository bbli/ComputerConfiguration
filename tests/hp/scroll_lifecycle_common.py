"""Shared read-only helpers for LIFE-REATTACH experiment support."""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import re
import stat
import struct
import tempfile
import termios
import time
from pathlib import Path
from typing import Any

NOTICE = "hp: controller displaced by a new attachment; backing agent retained"
OLD_SHELL_MARKER = "LIFESHELL_OK"


def load_json(path: Path | str, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def atomic_json(path: Path | str, value: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".lifecycle-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False, default=str)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        result = {}
        for key, child in value.items():
            if key == "token":
                result["token_sha256"] = sha256_bytes(str(child).encode()) if isinstance(child, str) else None
                result["token"] = "[redacted]"
            else:
                result[key] = redact(child)
        return result
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def proc_stat(pid: int) -> dict[str, Any] | None:
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8")
        left = raw.rfind("(")
        right = raw.rfind(")")
        if left < 0 or right < left:
            return None
        fields = raw[right + 2 :].split()
        if len(fields) < 20:
            return None
        return {
            "pid": int(pid),
            "comm": raw[left + 1 : right],
            "state": fields[0],
            "ppid": int(fields[1]),
            "start": fields[19],
        }
    except (OSError, IndexError, ValueError):
        return None


def proc_cmdline(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
        return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
    except OSError:
        return []


def all_stats() -> dict[int, dict[str, Any]]:
    rows: dict[int, dict[str, Any]] = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            row = proc_stat(int(entry.name))
            if row:
                rows[row["pid"]] = row
    return rows


def ancestors(rows: dict[int, dict[str, Any]], pid: int) -> list[int]:
    chain: list[int] = []
    seen: set[int] = set()
    current = int(pid)
    while current in rows and current not in seen and current > 1:
        seen.add(current)
        chain.append(current)
        parent = rows[current]["ppid"]
        if parent <= 1 or parent == current:
            break
        current = parent
    return chain


def descendants(rows: dict[int, dict[str, Any]], pid: int) -> list[int]:
    children: dict[int, list[int]] = {}
    for child_pid, row in rows.items():
        children.setdefault(row["ppid"], []).append(child_pid)
    result: list[int] = []
    pending = [int(pid)]
    seen: set[int] = set()
    while pending:
        current = pending.pop(0)
        if current in seen:
            continue
        seen.add(current)
        if current in rows:
            result.append(current)
            pending.extend(children.get(current, []))
    return result


def process_matches(identity: dict[str, Any] | None) -> bool:
    if not isinstance(identity, dict) or identity.get("pid") is None or identity.get("start") is None:
        return False
    current = proc_stat(int(identity["pid"]))
    return bool(current and current["state"] != "Z" and current["start"] == str(identity["start"]))


def identity_fact(pid: int | None, expected_start: str | None = None, label: str | None = None) -> dict[str, Any] | None:
    if pid is None:
        return None
    pid = int(pid)
    row = proc_stat(pid)
    same_start = bool(row and (expected_start is None or str(row["start"]) == str(expected_start)))
    result = {
        "pid": pid,
        "label": label,
        "expected_start": str(expected_start) if expected_start is not None else None,
        "start": str(row["start"]) if row else None,
        "state": row.get("state") if row else None,
        "ppid": row.get("ppid") if row else None,
        "comm": row.get("comm") if row else None,
        "cmdline": proc_cmdline(pid),
        "same_identity": same_start,
        "live": bool(row and row.get("state") != "Z" and same_start),
    }
    return result


def tty_size(pid: int | None, expected_start: str | None = None) -> dict[str, Any]:
    if pid is None:
        return {"ok": False, "error": "missing pid"}
    info: dict[str, Any] = {"pid": int(pid), "ok": False, "label": "tty_size"}
    row = proc_stat(int(pid))
    if not row:
        info["error"] = "process not found"
        return info
    info["start"] = row["start"]
    if expected_start is not None and str(row["start"]) != str(expected_start):
        info["error"] = "kernel start mismatch"
        return info
    try:
        target = os.readlink(f"/proc/{int(pid)}/fd/0")
        info["stdin_target"] = target
        st = os.stat(target)
        if not stat.S_ISCHR(st.st_mode):
            info["error"] = "not character TTY"
            return info
        fd = os.open(target, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            packed = fcntl.ioctl(fd, termios.TIOCGWINSZ, struct.pack("HHHH", 0, 0, 0, 0))
            rows, cols, _, _ = struct.unpack("HHHH", packed)
        finally:
            os.close(fd)
        info.update({"ok": rows > 0 and cols > 0, "rows": int(rows), "cols": int(cols), "device": target})
        if not info["ok"]:
            info["error"] = "nonpositive dimensions"
    except Exception as error:
        info["error"] = f"{type(error).__name__}: {error}"
    return info


def observer_records(path: Path | str) -> tuple[list[dict[str, Any]], int]:
    records: list[dict[str, Any]] = []
    malformed = 0
    p = Path(path)
    if p.is_file():
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except ValueError:
                malformed += 1
                continue
            if isinstance(value, dict):
                records.append(value)
    return records, malformed


def latest_observer(path: Path | str) -> dict[str, Any] | None:
    records, _ = observer_records(path)
    return records[-1] if records else None


def parse_fixture_input(path: Path | str, startup: dict[str, Any] | None) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    malformed = 0
    p = Path(path)
    if p.is_file():
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except ValueError:
                malformed += 1
                continue
            if isinstance(value, dict):
                records.append(value)
    data = bytearray()
    valid = malformed == 0
    for item in records:
        try:
            chunk = base64.b64decode(item["bytes_b64"], validate=True)
        except (KeyError, ValueError, TypeError):
            valid = False
            continue
        if item.get("byte_length") != len(chunk):
            valid = False
        if startup:
            if any(item.get(k) != startup.get(k) for k in ("pid", "start", "nonce")):
                valid = False
        data.extend(chunk)
    return {
        "path": str(p),
        "exists": p.is_file(),
        "records": records,
        "malformed": malformed,
        "identity_and_shape_valid": valid,
        "bytes_b64": base64.b64encode(bytes(data)).decode("ascii"),
        "bytes_hex": bytes(data).hex(),
        "byte_length": len(data),
    }


def controller_for_run(run_path: Path | str) -> dict[str, Any] | None:
    return load_json(Path(run_path) / "controller.json")


def run_directories(store: Path | str) -> list[Path]:
    store = Path(store)
    if not store.is_dir():
        return []
    return sorted({path.parent for path in store.rglob("run.json")})


def find_run_by_child(store: Path | str, child: dict[str, Any] | None, run_id: str | None = None) -> tuple[Path, dict[str, Any], dict[str, Any], dict[str, Any]] | None:
    for run_path in run_directories(store):
        run = load_json(run_path / "run.json")
        ready = load_json(run_path / "ready.json")
        config = load_json(run_path / "config.json")
        if not isinstance(run, dict) or not isinstance(ready, dict) or not isinstance(config, dict):
            continue
        if run_id is not None and run.get("id") != run_id:
            continue
        if child is not None:
            if ready.get("child") != child:
                continue
        return run_path, run, ready, config
    return None


def controls_for_client(rows: dict[int, dict[str, Any]], client: dict[str, Any] | None, terminal_id: str | None) -> list[dict[str, Any]]:
    if not isinstance(client, dict) or client.get("pid") is None:
        return []
    client_pid = int(client["pid"])
    if not process_matches(client):
        return []
    matches: list[dict[str, Any]] = []
    for probe_pid in descendants(rows, client_pid):
        if probe_pid == client_pid:
            continue
        cmdline = proc_cmdline(probe_pid)
        text = " ".join(cmdline)
        if "terminal" in cmdline and "session" in cmdline and "control" in cmdline and (not terminal_id or terminal_id in cmdline or terminal_id in text):
            row = rows[probe_pid]
            matches.append({
                "pid": probe_pid,
                "start": row["start"],
                "state": row["state"],
                "ppid": row["ppid"],
                "cmdline": cmdline,
                "is_descendant_of_client": True,
            })
    matches.sort(key=lambda item: item["pid"])
    return matches


def marker_matches(line: Any, marker: str) -> bool:
    return isinstance(line, str) and line.rstrip() == marker


def line_counts(lines: list[Any], marker: str) -> int:
    return sum(1 for line in lines if marker_matches(line, marker))


def all_visible_text(record: dict[str, Any] | None) -> str:
    if not isinstance(record, dict):
        return ""
    return "\n".join(str(x) for x in (record.get("visible_lines") or []))


def all_buffer_text(record: dict[str, Any] | None) -> str:
    if not isinstance(record, dict):
        return ""
    return "\n".join(str(x) for x in (record.get("buffer_lines") or []))


def marker_order_ok(lines: list[Any], markers: list[str], unique: bool = True) -> bool:
    positions: list[int] = []
    for marker in markers:
        hits = [index for index, line in enumerate(lines) if marker_matches(line, marker)]
        if not hits:
            return False
        if unique and len(hits) != 1:
            return False
        positions.append(hits[0])
    return positions == sorted(positions) and len(set(positions)) == len(positions)


def write_json_stdout(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))
