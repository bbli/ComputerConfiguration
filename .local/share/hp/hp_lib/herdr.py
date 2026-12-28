"""Public JSON socket API; never starts or changes the selected server."""
import json
import os
import socket
from pathlib import Path


class HpError(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


class ApiError(HpError):
    def __init__(self, method, error):
        self.kind = error.get("code", "error")
        super().__init__(f"{method}: {self.kind}: {error.get('message', 'request failed')}")


def socket_path(env):
    if env.get("HERDR_SOCKET_PATH"):
        return str(Path(env["HERDR_SOCKET_PATH"]).absolute())
    config = env.get("HERDR_CONFIG_PATH")
    base = Path(config).parent if config else Path(env.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "herdr"
    session = env.get("HERDR_SESSION", "default")
    if session != "default":
        if not session or "/" in session or session in (".", ".."):
            raise HpError("invalid inherited Herdr session")
        base = base / "sessions" / session
    return str(base / "herdr.sock")


class Herdr:
    def __init__(self, path, timeout=8):
        self.path = str(path)
        self.timeout = timeout

    def connect(self, timeout=None):
        stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stream.settimeout(self.timeout if timeout is None else timeout)
        try:
            stream.connect(self.path)
        except OSError:
            stream.close()
            raise HpError(f"cannot connect to selected running Herdr server at {self.path}") from None
        return stream

    def call(self, method, **params):
        with self.connect() as stream:
            stream.sendall(json.dumps({"id": "hp:" + method, "method": method, "params": params}).encode() + b"\n")
            with stream.makefile("rb") as reader:
                line = reader.readline(16 * 1024 * 1024)
            if not line:
                raise HpError(f"{method}: response lost; completion unknown")
            try:
                response = json.loads(line)
            except ValueError:
                raise HpError(f"{method}: invalid response; completion unknown") from None
        if "error" in response:
            raise ApiError(method, response["error"])
        return response["result"]

    def subscribe(self):
        stream = self.connect()
        names = ("tab.created", "tab.closed", "tab.renamed", "tab.moved", "pane.focused", "pane.moved", "pane.closed")
        request = {"id": "hp-events", "method": "events.subscribe", "params": {"subscriptions": [{"type": name} for name in names]}}
        stream.sendall(json.dumps(request).encode() + b"\n")
        reader = stream.makefile("rb")
        try:
            ack = json.loads(reader.readline())
            if ack.get("result", {}).get("type") != "subscription_started":
                raise HpError("event subscription failed")
        except Exception:
            reader.close()
            stream.close()
            raise
        stream.settimeout(None)
        return stream, reader

    def pane(self, pane_id):
        return self.call("pane.get", pane_id=pane_id)["pane"]

    def tabs(self, workspace_id):
        return self.call("tab.list", workspace_id=workspace_id)["tabs"]

    def panes(self, workspace_id):
        return self.call("pane.list", workspace_id=workspace_id)["panes"]


def cli_environment(path):
    # No caller credentials passed to the transport child; original launch
    # application environment travels separately through private state.
    env = {key: value for key, value in os.environ.items() if key in ("PATH", "HOME", "LANG", "LC_ALL", "XDG_CONFIG_HOME", "HERDR_CONFIG_PATH")}
    env["HERDR_SOCKET_PATH"] = path
    env["HERDR_ENV"] = "1"
    return env
