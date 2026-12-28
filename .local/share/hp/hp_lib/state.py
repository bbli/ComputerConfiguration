"""Private retained identity, atomic publication, and bounded ownership checks."""
import contextlib
import fcntl
import hashlib
import json
import os
import stat
import tempfile
import time
from pathlib import Path

from .herdr import HpError


def private_directory(path):
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise HpError(f"unsafe hp state directory: {path}")
    return path


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)
    except FileNotFoundError:
        return default


def write_json(path, value):
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix=".publish-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextlib.contextmanager
def file_lock(path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def process_identity(pid=None):
    """Linux PID + kernel start ticks; never treat PID alone as an identity."""
    pid = pid or os.getpid()
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
        fields = text[text.rfind(")") + 2:].split()
        if fields[0] == "Z":
            return None
        return {"pid": int(pid), "start": fields[19]}
    except (OSError, IndexError, ValueError):
        return None


def process_matches(identity):
    return bool(identity and process_identity(identity["pid"]) == identity)


def wait_json(path, timeout=15, owner=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = read_json(path)
        if value is not None:
            return value
        if owner and not process_matches(owner):
            raise HpError("hp supervisor disappeared before publication; outcome unknown")
        time.sleep(0.03)
    raise HpError(f"timed out waiting for {Path(path).name}; outcome unknown")


class SessionStore:
    def __init__(self, socket_path, root=None):
        # Socket inode changes prevent old IDs from being borrowed after restart.
        info = os.stat(socket_path)
        key = f"{os.path.realpath(socket_path)}:{info.st_dev}:{info.st_ino}"
        digest = hashlib.sha256(key.encode()).hexdigest()[:24]
        base = Path(root) if root else Path(os.environ.get("XDG_RUNTIME_DIR", f"/tmp/hp-{os.getuid()}")) / "hp"
        private_directory(base)
        self.path = private_directory(base / digest)
        self.socket = socket_path
        self.identity = key
        private_directory(self.path / "runs")

    def lock(self):
        return file_lock(self.path / "session.lock")

    def runs(self):
        for path in sorted((self.path / "runs").iterdir()):
            if path.is_dir():
                run = read_json(path / "run.json")
                if run:
                    yield run

    def run_path(self, run):
        return self.path / "runs" / run["id"]

    def save_run(self, run):
        write_json(self.run_path(run) / "run.json", run)

    def warning(self, component, message):
        write_json(self.path / (component + "-status.json"), {"ok": False, "message": str(message), "time": time.time()})

    def healthy(self, component):
        write_json(self.path / (component + "-status.json"), {"ok": True, "time": time.time()})


def refresh_run(store, run):
    """Refresh only this original's retained, explicitly authorized location."""
    current = read_json(store.run_path(run) / "run.json")
    if current:
        for key in ("id", "command", "terminal_id", "workspace_id", "kind", "name", "cwd", "socket"):
            if key in run and current.get(key) != run[key]:
                raise HpError(f"{run['name']}: retained original identity changed")
        run.update(current)
    return run


def validate_live_run(store, api, run):
    refresh_run(store, run)
    path = store.run_path(run)
    if (read_json(path / "result.json") is not None or read_json(path / "withdrawn.json")
            or read_json(path / "retirement.json")):
        raise HpError(f"{run['name']}: original run unavailable")
    ready = read_json(path / "ready.json")
    if not ready or not process_matches(ready.get("supervisor")) or not process_matches(ready.get("child")):
        raise HpError(f"{run['name']}: original run unavailable")
    pane = validate_dedicated_pane(store, api, run, ready)
    return pane, ready


class OwnershipError(HpError):
    """Current observations establish that this is not our dedicated pane."""


def validate_dedicated_pane(store, api, run, ready):
    refresh_run(store, run)
    move = read_json(store.run_path(run) / "move.json")
    if move and move.get("run_id") == run["id"] and move.get("terminal_id") == run["terminal_id"]:
        current = api.pane(run["pane_id"])
        if (current["tab_id"] == move["target_tab_id"]
                and current["workspace_id"] == run["workspace_id"]
                and current["terminal_id"] == run["terminal_id"]):
            candidate = {**run, "pane_id": current["pane_id"], "tab_id": current["tab_id"]}
            validate_pane_location(api, candidate, ready)
            # Consumers can use the proven target before helper publication catches up.
            run.update(candidate)
            return current
    return validate_pane_location(api, run, ready)


def validate_pane_location(api, run, ready):
    """Strict occupant/location check; relocation authorization is a separate guard."""
    pane = api.pane(run["pane_id"])
    if pane["terminal_id"] != run["terminal_id"] or pane["workspace_id"] != run["workspace_id"] or pane["tab_id"] != run["tab_id"]:
        raise OwnershipError(f"{run['name']}: backing identity changed; cleanup unsafe")
    if not ready or not process_matches(ready.get("supervisor")):
        raise OwnershipError(f"{run['name']}: supervisor identity unavailable; cleanup unsafe")
    info = api.call("pane.process_info", pane_id=pane["pane_id"])["process_info"]
    if info.get("shell_pid") != ready["supervisor"]["pid"]:
        raise OwnershipError(f"{run['name']}: pane occupant changed; cleanup unsafe")
    root = api.call("layout.export", pane_id=pane["pane_id"])["layout"]["root"]

    def find(node):
        if node["type"] == "pane":
            return node if node.get("pane_id") == pane["pane_id"] else None
        return find(node["first"]) or find(node["second"])

    leaf = find(root)
    if not leaf or leaf.get("command") != run["command"]:
        raise OwnershipError(f"{run['name']}: dedicated command changed; cleanup unsafe")
    return pane
