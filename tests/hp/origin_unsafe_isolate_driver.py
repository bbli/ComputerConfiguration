#!/usr/bin/env python3
"""Prepared scenario driver for CLEAN-UNSAFE-ISOLATE.

Runs inside the inner execution worker shell against the runner-started owned
named Herdr TUI/clean Neovim origin. It starts a targeted public-API proxy,
launches two real hp fixture runs in the same origin, makes only the
lexicographically first run's helper ownership observation unsafe, closes the
origin natively, observes the healthy sibling finish while the unsafe run stays
truthfully incomplete, selects the retained unsafe backing pane, records raw
artifacts, and cleans up only exact owned processes.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from origin_close_observe import (
    HerdrReader, exact_record, proc_record, read_json, state_root_for, write_json,
)
from origin_unsafe_isolate_observe import (
    exact, gather_state, live, read_status, snapshot_state_of,
)

ORIGIN_WORKSPACE_LABEL = "UnsafeIsolateWork"
ORIGIN_TAB_LABEL = "EditorUnsafeIsolate"
ORDINARY_TAB_LABEL = "EditorUnsafeIsolate"  # deliberate confusable same-name sibling
FORBIDDEN_MUTATIONS = {
    "pane.close", "pane.release_agent", "pane.focus", "pane.move",
    "pane.split", "pane.send_text", "pane.send_keys", "pane.run", "pane.resize",
    "pane.rename", "tab.create", "tab.close", "tab.move", "tab.rename",
}

HERDR_ENV_KEYS = (
    "HERDR_ENV", "HERDR_PANE_ID", "HERDR_TAB_ID", "HERDR_WORKSPACE_ID",
    "HERDR_SOCKET_PATH", "HERDR_SESSION", "HERDR_TERMINAL_ID",
)


class DriverError(RuntimeError):
    pass


class EventSubscription:
    def __init__(self, socket_path: str):
        self.socket_path = socket_path
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(8)
        self.socket.connect(socket_path)
        request = {
            "id": "unsafe-isolate-observer-events",
            "method": "events.subscribe",
            "params": {"subscriptions": [
                {"type": "pane.focused"}, {"type": "pane.closed"},
                {"type": "pane.created"}, {"type": "tab.created"},
                {"type": "tab.closed"},
            ]},
        }
        self.socket.sendall(json.dumps(request).encode("utf-8") + b"\n")
        self.reader = self.socket.makefile("rb")
        ack_line = self.reader.readline(16 * 1024 * 1024)
        if not ack_line:
            raise DriverError("event subscription closed before ack")
        self.ack_raw = ack_line.decode("utf-8", "replace").strip()
        self.ack = json.loads(self.ack_raw)
        if not isinstance(self.ack, dict) or (self.ack.get("result") or {}).get("type") != "subscription_started":
            raise DriverError("event subscription ack invalid")
        self.socket.settimeout(None)
        self.events: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._read_loop, daemon=True)
        self.thread.start()

    def _read_loop(self) -> None:
        try:
            for line in self.reader:
                if self.stop_event.is_set():
                    break
                receive_ns = time.time_ns()
                raw = line.decode("utf-8", "replace").strip()
                if not raw:
                    continue
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = {"invalid_json": raw}
                with self.lock:
                    self.events.append({
                        "seq": len(self.events) + 1,
                        "receive_time_ns": receive_ns,
                        "raw": raw,
                        "parsed": parsed,
                    })
        except (OSError, ValueError):
            pass

    def snapshot(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.events)

    def close(self) -> None:
        self.stop_event.set()
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        for handle in (self.socket, self.reader):
            try:
                handle.close()
            except OSError:
                pass
        self.thread.join(timeout=1.0)


def event_name(entry: Any) -> Any:
    parsed = entry.get("parsed") or {} if isinstance(entry, dict) else {}
    if not isinstance(parsed, dict):
        return None
    data = parsed.get("data")
    return parsed.get("event") or (data.get("type") if isinstance(data, dict) else None)


def event_data(entry: Any) -> dict[str, Any]:
    parsed = entry.get("parsed") or {} if isinstance(entry, dict) else {}
    data = parsed.get("data") if isinstance(parsed, dict) else None
    return data if isinstance(data, dict) else {}


def result_of(payload: Any) -> Any:
    return payload.get("result") if isinstance(payload, dict) and "result" in payload else payload


def rpc(socket_path: str, method: str, params: dict[str, Any] | None = None, *, timeout: float = 8.0) -> Any:
    stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stream.settimeout(timeout)
    try:
        stream.connect(socket_path)
        request = {"id": f"driver:{method}:{time.time_ns()}", "method": method, "params": params or {}}
        stream.sendall(json.dumps(request).encode("utf-8") + b"\n")
        with stream.makefile("rb") as reader:
            line = reader.readline(16 * 1024 * 1024)
        if not line:
            raise RuntimeError(f"{method}: empty response")
        payload = json.loads(line.decode("utf-8"))
        if "error" in payload:
            error = payload["error"]
            raise RuntimeError(f"{method}: {error.get('code')}: {error.get('message')}")
        if "result" not in payload:
            raise RuntimeError(f"{method}: no result")
        return payload["result"]
    finally:
        stream.close()


def rpc_record(socket_path: str, request_id: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": request_id, "method": method, "params": params,
        "time_ns": time.time_ns(), "response": None, "error": None,
    }
    try:
        out["response"] = rpc(socket_path, method, params)
    except Exception as error:  # noqa: BLE001
        out["error"] = f"{type(error).__name__}: {error}"
    out["response_time_ns"] = time.time_ns()
    return out


class Driver:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.capture = args.capture.resolve()
        self.repo = args.repository.resolve()
        self.session = os.environ["HERDR_SESSION_NAME"]
        self.herdr = os.environ.get("HERDR_BIN") or "/home/ir/.local/bin/herdr"
        self.real_socket = os.environ.get("SOCKET_PATH") or str(args.socket or "")
        if not self.real_socket:
            raise DriverError("SOCKET_PATH is required")
        self.tmux_socket = os.environ.get("TMUX_SOCKET") or ""
        self.tui_pane_id = os.environ.get("TUI_PANE_ID") or ""
        self.env = os.environ.copy()
        for key in HERDR_ENV_KEYS:
            self.env.pop(key, None)
        self.env["PYTHONUNBUFFERED"] = "1"
        self.proxy_socket = str((self.capture / "herdr.sock").resolve())
        self.fixture_records: dict[str, Path] = {
            "fixture-1": self.capture / "fixture-1.json",
            "fixture-2": self.capture / "fixture-2.json",
        }
        self.stages: dict[str, Any] = {}
        self.proxy_proc: subprocess.Popen | None = None
        self.subscription: EventSubscription | None = None
        self.error: str | None = None
        self.first_hp_launch_ns: int | None = None

    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HP_UNSAFE_ISOLATE: {time.time():.6f} {message}\n")

    def cli(self, prefix: str, args: list[str], *, timeout: float = 30.0,
            allow_failure: bool = False) -> subprocess.CompletedProcess:
        self.log(f"cli {prefix} {args!r}")
        try:
            cp = subprocess.run(
                [self.herdr, "--session", self.session, *args],
                env=self.env, cwd=str(self.repo), stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=timeout,
            )
        except subprocess.TimeoutExpired as error:
            (self.capture / f"{prefix}.stdout").write_bytes(error.stdout or b"")
            (self.capture / f"{prefix}.stderr").write_bytes(error.stderr or b"")
            (self.capture / f"{prefix}.status").write_text("timeout\n", encoding="utf-8")
            raise DriverError(f"{prefix}: command timed out: {args!r}") from None
        (self.capture / f"{prefix}.stdout").write_bytes(cp.stdout)
        (self.capture / f"{prefix}.stderr").write_bytes(cp.stderr)
        (self.capture / f"{prefix}.status").write_text(f"{cp.returncode}\n", encoding="utf-8")
        if cp.returncode != 0 and not allow_failure:
            raise DriverError(f"{prefix}: status {cp.returncode}: {cp.stderr.decode('utf-8','replace')[:800]}")
        return cp

    def cli_json(self, prefix: str, args: list[str], *, timeout: float = 30.0) -> Any:
        cp = self.cli(prefix, args, timeout=timeout, allow_failure=False)
        try:
            return result_of(json.loads(cp.stdout.decode("utf-8")))
        except ValueError as error:
            raise DriverError(f"{prefix}: invalid JSON: {error}") from None

    def send_text_enter(self, pane_id: str, command: str, prefix: str) -> None:
        self.cli(f"{prefix}-send-text", ["pane", "send-text", pane_id, command])
        self.cli(f"{prefix}-send-enter", ["pane", "send-keys", pane_id, "enter"])

    def send_keys(self, pane_id: str, keys: list[str], prefix: str) -> None:
        self.cli(prefix, ["pane", "send-keys", pane_id, *keys])

    def pane_read_text(self, pane_id: str) -> str:
        result = rpc(self.real_socket, "pane.read", {
            "pane_id": pane_id, "source": "visible", "format": "text", "strip_ansi": True,
        })
        return ((result or {}).get("read") or {}).get("text") or ""

    def capture_outer(self, name: str) -> None:
        if not self.tmux_socket or not self.tui_pane_id:
            return
        cp = subprocess.run(
            [os.environ.get("TMUX_BIN", "/usr/local/bin/tmux"), "-L", self.tmux_socket,
             "capture-pane", "-p", "-t", self.tui_pane_id],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
        )
        (self.capture / name).write_bytes(cp.stdout)
        (self.capture / f"{name}.stderr").write_bytes(cp.stderr)
        (self.capture / f"{name}.status").write_text(f"{cp.returncode}\n", encoding="utf-8")

    def wait_until(self, label: str, predicate, *, timeout: float = 30.0,
                   interval: float = 0.3) -> Any:
        deadline = time.monotonic() + timeout
        last = None
        while True:
            last = predicate()
            if last:
                return last
            if time.monotonic() >= deadline:
                raise DriverError(f"timed out waiting for {label}")
            time.sleep(interval)

    def find_origin(self) -> dict[str, Any]:
        workspaces = result_of(rpc(self.real_socket, "workspace.list", {})).get("workspaces", [])
        matches = [w for w in workspaces if isinstance(w, dict) and w.get("label") == ORIGIN_WORKSPACE_LABEL]
        if len(matches) != 1:
            raise DriverError(f"expected one {ORIGIN_WORKSPACE_LABEL!r} workspace, got {len(matches)}")
        workspace_id = matches[0]["workspace_id"]
        tabs = result_of(rpc(self.real_socket, "tab.list", {"workspace_id": workspace_id})).get("tabs", [])
        origin_tabs = [t for t in tabs if isinstance(t, dict) and t.get("label") == ORIGIN_TAB_LABEL]
        if len(origin_tabs) != 1:
            raise DriverError(f"expected one {ORIGIN_TAB_LABEL!r} origin tab, got {len(origin_tabs)}")
        origin_tab_id = origin_tabs[0]["tab_id"]
        panes = result_of(rpc(self.real_socket, "pane.list", {})).get("panes", [])
        origin_panes = [p for p in panes if p.get("tab_id") == origin_tab_id and p.get("workspace_id") == workspace_id]
        if len(origin_panes) != 1:
            raise DriverError(f"expected one origin pane, got {len(origin_panes)}")
        pane = origin_panes[0]
        return {
            "workspace_id": workspace_id,
            "origin_tab_id": origin_tab_id,
            "origin_pane_id": pane["pane_id"],
            "origin_terminal_id": pane["terminal_id"],
        }

    def start_proxy(self) -> None:
        self.log("starting targeted public-API proxy")
        # Herdr's terminal-control CLI derives an adjacent -client.sock from
        # HERDR_SOCKET_PATH. Link that endpoint to the real named session's
        # client socket so only the JSON public API traverses the test proxy.
        real_socket_path = Path(self.real_socket)
        if real_socket_path.name.endswith(".sock"):
            real_client = real_socket_path.with_name(real_socket_path.name[:-5] + "-client.sock")
        else:
            real_client = real_socket_path.with_name(real_socket_path.name + "-client.sock")
        client_link = self.capture / "herdr-client.sock"
        if client_link.exists() or client_link.is_symlink():
            client_link.unlink()
        if not real_client.exists():
            raise DriverError(f"real Herdr client socket absent: {real_client}")
        client_link.symlink_to(real_client)
        write_json(self.capture / "client-socket-link.json", {
            "link": str(client_link),
            "target": str(real_client),
            "proxy_socket": self.proxy_socket,
            "created_ns": time.time_ns(),
        })
        out = open(self.capture / "proxy.stdout", "ab")
        err = open(self.capture / "proxy.stderr", "ab")
        try:
            self.proxy_proc = subprocess.Popen(
                [sys.executable, str(self.repo / "tests" / "hp" / "origin_unsafe_isolate_proxy.py"),
                 "--real-socket", self.real_socket, "--proxy-socket", self.proxy_socket,
                 "--capture", str(self.capture)],
                env=self.env, cwd=str(self.repo), stdin=subprocess.DEVNULL,
                stdout=out, stderr=err, start_new_session=True,
            )
        finally:
            out.close()
            err.close()
        (self.capture / "proxy-launcher.json").write_text(
            json.dumps({"pid": self.proxy_proc.pid, "time_ns": time.time_ns()}) + "\n",
            encoding="utf-8",
        )

        def ready():
            process = read_json(self.capture / "proxy-process.json")
            if not isinstance(process, dict) or not Path(self.proxy_socket).exists():
                return None
            record = exact_record(process.get("pid"), process.get("start"))
            if not live(record):
                return None
            return process

        self.wait_until("proxy readiness", ready, timeout=30.0, interval=0.2)
        self.stages["proxy_started_ns"] = time.time_ns()

    def state(self, label: str, *, watch: dict[str, Any] | None = None) -> dict[str, Any]:
        return gather_state(
            session=self.session,
            proxy_socket=self.proxy_socket,
            workspace_id=self.ids["workspace_id"],
            origin_tab_id=self.ids["origin_tab_id"],
            origin_pane_id=self.ids["origin_pane_id"],
            ordinary_tab_id=self.ids["ordinary_tab_id"],
            ordinary_pane_id=self.ids["ordinary_pane_id"],
            ordinary_terminal_id=self.ids["ordinary_terminal_id"],
            capture=self.capture,
            fixture_records=self.fixture_records,
            repository=self.repo,
            watch_identities=watch,
            label=label,
        )

    def wait_controller_and_fixture(self, *, fixture_name: str, run_count: int) -> dict[str, Any]:
        def ready():
            st = self.state(f"wait-{fixture_name}")
            runs = st.get("runs") or {}
            if len(runs) != run_count or len(st.get("run_dirs") or []) != run_count:
                return None
            fixture = (st.get("fixtures") or {}).get(fixture_name) or {}
            if not fixture.get("live"):
                return None
            target = None
            for entry in runs.values():
                run = entry.get("run") or {}
                child = entry.get("child_identity")
                controller_identity = entry.get("controller_identity")
                controller_record = entry.get("controller_record")
                if (run.get("origin_tab_id") == self.ids["origin_tab_id"]
                        and entry.get("dedicated_ok") is True
                        and entry.get("controller_doc")
                        and controller_identity
                        and live(controller_record) and exact(controller_record, controller_identity)
                        and (entry.get("controller_doc") or {}).get("pane_id") == self.ids["origin_pane_id"]
                        and (entry.get("controller_doc") or {}).get("terminal_id") == self.ids["origin_terminal_id"]
                        and (entry.get("files") or {}).get("controller.json")):
                    if run_count == 1 or child == fixture.get("identity"):
                        target = entry
            return st if target else None

        return self.wait_until(f"controller/fixture {fixture_name}", ready, timeout=30.0, interval=0.3)

    def launch_run(self, *, fixture_name: str, marker: str, prefix: str, run_count: int) -> None:
        record_path = self.fixture_records[fixture_name]
        command = shlex.join([
            "env", f"HERDR_SOCKET_PATH={self.proxy_socket}",
            str(self.repo / ".local" / "bin" / "hp"), "run",
            str(self.repo / "tests" / "hp" / "origin_close_fixture.py"),
            "--record", str(record_path), "--marker", marker,
        ])
        if self.first_hp_launch_ns is None:
            self.first_hp_launch_ns = time.time_ns()
            self.stages["first_hp_launch_ns"] = self.first_hp_launch_ns
        self.send_text_enter(self.ids["origin_pane_id"], command, prefix)
        self.wait_controller_and_fixture(fixture_name=fixture_name, run_count=run_count)

    def open_second_terminal(self) -> None:
        origin_pane = self.ids["origin_pane_id"]
        self.send_keys(origin_pane, ["ctrl+backslash", "ctrl+n"], "leave-terminal-mode")
        def left_normal():
            return "-- TERMINAL --" not in self.pane_read_text(origin_pane)
        self.wait_until("leave Neovim Terminal-mode", left_normal, timeout=10.0, interval=0.2)
        self.send_text_enter(origin_pane, ":split | terminal", "open-split-terminal")
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if "-- TERMINAL --" in self.pane_read_text(origin_pane):
                break
            time.sleep(0.2)
        else:
            self.send_keys(origin_pane, ["i"], "enter-second-terminal-mode")
            def term_mode():
                return "-- TERMINAL --" in self.pane_read_text(origin_pane)
            self.wait_until("second terminal input-active mode", term_mode, timeout=10.0, interval=0.2)
        time.sleep(0.2)

    def proxy_state(self) -> dict[str, Any]:
        value = read_json(self.capture / "proxy-state.json")
        return value if isinstance(value, dict) else {"requests": [], "errors": []}

    def wait_proxy_activation(self, target_run_id: str, other_run_id: str) -> None:
        def ready():
            st = self.proxy_state()
            helper = self.helper_identity
            requests = st.get("requests") or []
            transformed = False
            forwarded_b = False
            pane_a = self.run_entries[target_run_id]["run"].get("pane_id")
            pane_b = self.run_entries[other_run_id]["run"].get("pane_id")
            synthetic = self.proxy_target["synthetic_shell_pid"]
            for entry in requests:
                if not isinstance(entry, dict):
                    continue
                if not exact(entry.get("peer", {}).get("identity"), helper):
                    continue
                params = entry.get("params") or {}
                response = entry.get("response") or {}
                if (entry.get("method") == "pane.process_info"
                        and params.get("pane_id") == pane_a):
                    if entry.get("action") == "intercept-transform":
                        payload = response.get("json") or {}
                        result = payload.get("result") if isinstance(payload, dict) else None
                        info = result.get("process_info") if isinstance(result, dict) else None
                        if (response.get("synthetic") is True and isinstance(info, dict)
                                and info.get("shell_pid") == synthetic):
                            transformed = True
                if (entry.get("method") == "pane.process_info"
                        and params.get("pane_id") == pane_b
                        and entry.get("action") == "forward"
                        and response and not response.get("synthetic")):
                    forwarded_b = True
            return transformed and forwarded_b

        self.wait_until("helper A unsafe interception and B forwarded", ready, timeout=20.0, interval=0.3)

    def build_watch(self, state: dict[str, Any], a_id: str, b_id: str) -> dict[str, dict[str, Any]]:
        watch: dict[str, dict[str, Any]] = {}
        if state.get("helper", {}).get("identity"):
            watch["helper"] = dict(state["helper"]["identity"])
        for name, rid in (("A", a_id), ("B", b_id)):
            entry = (state.get("runs") or {}).get(rid) or {}
            for role in ("child_identity", "supervisor_identity"):
                identity = entry.get(role)
                if isinstance(identity, dict):
                    watch[f"{name}_{role.split('_')[0]}"] = {"pid": identity.get("pid"), "start": identity.get("start")}
            for index, member in enumerate(entry.get("group_members") or []):
                watch[f"{name}_group_{index}_{member.get('pid')}"] = {
                    "pid": member.get("pid"), "start": member.get("start"),
                }
        return watch

    def precondition_problems(self, state: dict[str, Any], a_id: str, b_id: str) -> list[str]:
        problems: list[str] = []
        if not state.get("session_entry", {}).get("running"):
            problems.append("session not running")
        if not state.get("helper", {}).get("exact_live"):
            problems.append("helper not exact live")
        origin = state.get("origin") or {}
        if not (origin.get("pane") and origin["pane"].get("pane_id") == self.ids["origin_pane_id"]
                and origin["pane"].get("terminal_id") == self.ids["origin_terminal_id"]
                and origin["pane"].get("tab_id") == self.ids["origin_tab_id"]
                and origin["pane"].get("workspace_id") == self.ids["workspace_id"]):
            problems.append("origin pane identity mismatch")
        if "-- TERMINAL --" not in (origin.get("rendered_text") or ""):
            problems.append("origin clean Neovim Terminal-mode not rendered")
        if not any(live(r) for r in origin.get("nvim_candidates") or []):
            problems.append("origin Neovim process missing")
        if len([r for r in origin.get("client_candidates") or [] if live(r)]) < 2:
            problems.append("fewer than two live hp clients in origin tree")
        ordinary = state.get("ordinary") or {}
        if not (ordinary.get("tab") and ordinary["tab"].get("tab_id") == self.ids["ordinary_tab_id"]
                and ordinary["tab"].get("workspace_id") == self.ids["workspace_id"]
                and ordinary.get("panes")
                and ordinary["panes"][0].get("pane_id") == self.ids["ordinary_pane_id"]
                and ordinary["panes"][0].get("terminal_id") == self.ids["ordinary_terminal_id"]
                and live(ordinary.get("shell_record"))
                and ordinary.get("process_info") is not None):
            problems.append("ordinary L tab/pane/shell not established")
        runs = state.get("runs") or {}
        if set(runs) != {a_id, b_id} or set(state.get("run_dirs") or []) != {a_id, b_id}:
            problems.append("exactly two origin run directories not present")
            return problems
        tabs_w = (state.get("tabs_by_workspace") or {}).get(self.ids["workspace_id"]) or []
        tab_ids = {tab.get("tab_id") for tab in tabs_w}
        backing_tab = (runs[a_id].get("run") or {}).get("tab_id")
        if backing_tab != (runs[b_id].get("run") or {}).get("tab_id"):
            problems.append("runs not in one shared backing tab")
        if backing_tab in {self.ids["origin_tab_id"], self.ids["ordinary_tab_id"]}:
            problems.append("backing tab collides with origin/ordinary")
        if tab_ids != {self.ids["origin_tab_id"], backing_tab, self.ids["ordinary_tab_id"]}:
            problems.append(f"workspace tab set mismatch: {tab_ids}")
        backing_panes = {p.get("pane_id") for p in state.get("panes_global") or [] if p.get("tab_id") == backing_tab}
        run_panes = {(runs[rid].get("run") or {}).get("pane_id") for rid in (a_id, b_id)}
        if backing_panes != run_panes:
            problems.append("shared backing pane set differs from A/B")
        fixture_by_identity = {}
        for fixture in (state.get("fixtures") or {}).values():
            if fixture.get("identity"):
                fixture_by_identity[(fixture["identity"].get("pid"), str(fixture["identity"].get("start")))] = fixture
        for rid in (a_id, b_id):
            entry = runs[rid]
            run = entry.get("run") or {}
            if run.get("origin_tab_id") != self.ids["origin_tab_id"] or run.get("workspace_id") != self.ids["workspace_id"]:
                problems.append(f"{rid}: origin/workspace mismatch")
            if self.ids["origin_terminal_id"] not in (run.get("origin_hosts") or []):
                problems.append(f"{rid}: origin_hosts missing origin terminal")
            if entry.get("dedicated_ok") is not True:
                problems.append(f"{rid}: real dedicated validation failed: {entry.get('dedicated_checks')}")
            child = entry.get("child_identity") or {}
            supervisor = entry.get("supervisor_identity") or {}
            if not (live(entry.get("child_record")) and exact(entry.get("child_record"), child)):
                problems.append(f"{rid}: child not exact live")
            if not (live(entry.get("supervisor_record")) and exact(entry.get("supervisor_record"), supervisor)):
                problems.append(f"{rid}: supervisor not exact live")
            cdoc = entry.get("controller_doc") or {}
            cid = entry.get("controller_identity") or {}
            if not (cdoc.get("pane_id") == self.ids["origin_pane_id"]
                    and cdoc.get("terminal_id") == self.ids["origin_terminal_id"]
                    and live(entry.get("controller_record")) and exact(entry.get("controller_record"), cid)):
                problems.append(f"{rid}: live controller not bound to origin host")
            fixture = fixture_by_identity.get((child.get("pid"), str(child.get("start"))))
            if not fixture:
                problems.append(f"{rid}: fixture record does not match child")
            else:
                rec = fixture.get("record") or {}
                if not (fixture.get("live") and exact(fixture.get("process"), fixture.get("identity"))
                        and rec.get("stdin_isatty") is True and rec.get("stdout_isatty") is True
                        and rec.get("stderr_isatty") is True):
                    problems.append(f"{rid}: fixture not live TTY")
            files = entry.get("files") or {}
            for absent in ("result.json", "failure.json", "withdrawn.json", "retirement.json",
                           "stop.json", "stop-result.json", "retirement-status.json", "replacement.json"):
                if absent in files:
                    problems.append(f"{rid}: unexpected pre-close {absent}")
        proxy_process = state.get("proxy", {}).get("process") or {}
        proxy_record = state.get("proxy", {}).get("process_record")
        if not (live(proxy_record) and exact(proxy_record, proxy_process)):
            problems.append("proxy process not live exact")
        target = state.get("proxy", {}).get("target") or {}
        a_run = runs[a_id].get("run") or {}
        a_supervisor = runs[a_id].get("supervisor_identity") or {}
        if not (target.get("phase") == "active"
                and target.get("run_id") == a_id
                and target.get("pane_id") == a_run.get("pane_id")
                and target.get("terminal_id") == a_run.get("terminal_id")
                and target.get("tab_id") == a_run.get("tab_id")
                and target.get("workspace_id") == self.ids["workspace_id"]
                and exact(target.get("helper"), state.get("helper", {}).get("identity"))
                and target.get("expected_shell_pid") == a_supervisor.get("pid")
                and target.get("synthetic_shell_pid") != target.get("expected_shell_pid")):
            problems.append("proxy activation does not bind exact A/helper identity")
        if target.get("time_ns", 0) < (proxy_process.get("time_ns") or target.get("time_ns", 0)):
            problems.append("proxy activation predates proxy start")
        return problems

    def run(self) -> None:
        self.ids = self.find_origin()
        self.log(f"found origin ids={self.ids}")
        # Origin already has runner-established clean Neovim; verify input mode.
        def origin_term():
            return "-- TERMINAL --" in self.pane_read_text(self.ids["origin_pane_id"])
        self.wait_until("origin clean Neovim Terminal-mode", origin_term, timeout=15.0, interval=0.2)
        # Create preserved ordinary workspace tab L with confusable same label.
        result = self.cli_json("ordinary-tab-create", [
            "tab", "create", "--workspace", self.ids["workspace_id"],
            "--cwd", str(self.repo), "--label", ORDINARY_TAB_LABEL, "--no-focus",
        ])
        tab = result.get("tab") or {}
        root_pane = result.get("root_pane") or {}
        self.ids.update({
            "ordinary_tab_id": tab.get("tab_id"),
            "ordinary_pane_id": root_pane.get("pane_id"),
            "ordinary_terminal_id": root_pane.get("terminal_id"),
        })
        if not all(self.ids.get(key) for key in ("ordinary_tab_id", "ordinary_pane_id", "ordinary_terminal_id")):
            raise DriverError(f"ordinary tab creation response incomplete: {result}")
        self.start_proxy()

        # Run 1 in origin's existing clean Neovim terminal buffer.
        self.launch_run(fixture_name="fixture-1", marker="ORIGIN_UNSAFE_1", prefix="hp-run-1", run_count=1)
        # Keep run 1's client alive in a hidden split terminal; open a second
        # terminal in the same clean Neovim/origin pane for run 2.
        self.open_second_terminal()
        self.launch_run(fixture_name="fixture-2", marker="ORIGIN_UNSAFE_2", prefix="hp-run-2", run_count=2)

        initial = self.state("pre-target")
        runs = initial.get("runs") or {}
        if len(runs) != 2:
            raise DriverError(f"expected two established runs, got {len(runs)}")
        # Make the lexicographically first retained run A so helper's sorted
        # run iteration always observes A's unsafe identity before valid B.
        a_id, b_id = sorted(runs)[0], sorted(runs)[1]
        self.run_entries = runs
        self.helper_identity = (initial.get("helper") or {}).get("identity")
        if not self.helper_identity:
            raise DriverError("helper identity missing")
        a_entry = runs[a_id]
        a_run = a_entry.get("run") or {}
        a_supervisor = a_entry.get("supervisor_identity") or {}
        synthetic = int(a_supervisor.get("pid")) + 1_000_000
        proxy_process = (initial.get("proxy") or {}).get("process") or {}
        self.proxy_target = {
            "phase": "active",
            "time_ns": time.time_ns(),
            "run_id": a_id,
            "pane_id": a_run.get("pane_id"),
            "terminal_id": a_run.get("terminal_id"),
            "tab_id": a_run.get("tab_id"),
            "workspace_id": self.ids["workspace_id"],
            "helper": self.helper_identity,
            "expected_shell_pid": a_supervisor.get("pid"),
            "synthetic_shell_pid": synthetic,
            "proxy_pid": proxy_process.get("pid"),
            "proxy_start": proxy_process.get("start"),
        }
        self.stages["a_run_id"] = a_id
        self.stages["b_run_id"] = b_id
        self.stages["proxy_target"] = self.proxy_target
        write_json(self.capture / "proxy-target.json", self.proxy_target)
        self.wait_proxy_activation(a_id, b_id)

        pre = self.state("pre-close")
        problems = self.precondition_problems(pre, a_id, b_id)
        if problems:
            write_json(self.capture / "observer-pre-close.json", pre)
            (self.capture / "proxy-state-pre-close.json").write_text(
                json.dumps(self.proxy_state(), indent=2) + "\n", encoding="utf-8"
            )
            raise DriverError("precondition problems: " + "; ".join(problems))
        watch = self.build_watch(pre, a_id, b_id)
        self.stages["watch_identities"] = watch
        # Re-gather with watchers attached for uniform downstream artifact shape.
        pre = self.state("pre-close", watch=watch)
        write_json(self.capture / "observer-pre-close.json", pre)
        (self.capture / "proxy-state-pre-close.json").write_text(
            json.dumps(self.proxy_state(), indent=2) + "\n", encoding="utf-8"
        )
        self.capture_outer("outer-pre-close.txt")

        # Explicit native origin close; do not hold or alter the public close.
        (self.capture / "native-close-start.ns").write_text(f"{time.time_ns()}\n", encoding="utf-8")
        self.cli("native-close", ["tab", "close", self.ids["origin_tab_id"]], timeout=30.0)
        (self.capture / "native-close-end.ns").write_text(f"{time.time_ns()}\n", encoding="utf-8")
        close_start_ns = int((self.capture / "native-close-start.ns").read_text(encoding="utf-8").strip())

        def panes_by_key(state: dict[str, Any]) -> set[tuple[Any, ...]]:
            return {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
                    for p in (state.get("panes_global") or []) if p.get("workspace_id") == self.ids["workspace_id"]}

        def tab_ids(state: dict[str, Any]) -> set[Any]:
            return {tab.get("tab_id") for tab in ((state.get("tabs_by_workspace") or {}).get(self.ids["workspace_id"]) or [])}

        stop_reconcile_times: set[int] = set()
        outcomes_visible_ns: int | None = None
        final_stop_state: dict[str, Any] | None = None
        stop_polls: list[dict[str, Any]] = []
        stop_loop_settled = False
        stop_deadline = time.monotonic() + 30.0
        poll_index = 0
        while True:
            poll_index += 1
            state = self.state(f"stop-poll-{poll_index:03d}", watch=watch)
            stop_polls.append({
                "time_ns": state.get("time_ns"),
                "reconcile_status": state.get("reconcile_status"),
                "watchers": state.get("watchers"),
                "snapshot_focus": (state.get("snapshot_state") or {}).get("focused_pane_id"),
            })
            write_json(self.capture / f"observer-stop-poll-{poll_index:03d}.json", state)
            rc = state.get("reconcile_status") or {}
            if isinstance(rc.get("content"), dict) and rc["content"].get("ok") is True and rc.get("time_ns") is not None:
                if rc["time_ns"] >= close_start_ns:
                    stop_reconcile_times.add(int(rc["time_ns"]))
            a_files = (((state.get("runs") or {}).get(a_id) or {}).get("files") or {})
            b_files = (((state.get("runs") or {}).get(b_id) or {}).get("files") or {})
            a_status = a_files.get("retirement-status.json") or {}
            b_status = b_files.get("retirement-status.json") or {}
            b_stop = b_files.get("stop-result.json") or {}
            b_done = (isinstance(b_status, dict) and b_status.get("complete") is True
                      and isinstance(b_stop, dict) and b_stop.get("complete") is True
                      and b_stop.get("original_reaped") is True)
            a_incomplete = (isinstance(a_status, dict) and a_status.get("stage") == "ownership"
                            and a_status.get("complete") is False
                            and isinstance(a_status.get("reason"), str) and bool(a_status.get("reason", "").strip()))
            if a_incomplete and b_done and outcomes_visible_ns is None:
                outcomes_visible_ns = state.get("time_ns")
            watchers = state.get("watchers") or {}
            b_watch_gone = all(
                not watchers.get(f"B_{key}", {}).get("present_exact", True)
                for key in ("child", "supervisor")
            ) and all(
                not entry.get("present_exact", True)
                for key, entry in watchers.items() if key.startswith("B_group_")
            )
            origin_gone = not any(
                p.get("tab_id") == self.ids["origin_tab_id"]
                or p.get("pane_id") == self.ids["origin_pane_id"]
                or p.get("terminal_id") == self.ids["origin_terminal_id"]
                for p in state.get("panes_global") or []
            ) and self.ids["origin_tab_id"] not in tab_ids(state)
            ordinary = state.get("ordinary") or {}
            ordinary_ok = (
                ordinary.get("tab") is not None
                and any(p.get("pane_id") == self.ids["ordinary_pane_id"]
                        and p.get("terminal_id") == self.ids["ordinary_terminal_id"]
                        for p in state.get("panes_global") or [])
                and live(ordinary.get("shell_record"))
            )
            a_run = ((state.get("runs") or {}).get(a_id) or {})
            a_pane = a_run.get("pane") or {}
            backing_tab = (a_run.get("run") or {}).get("tab_id")
            backing_panes = {p.get("pane_id") for p in state.get("panes_global") or [] if p.get("tab_id") == backing_tab}
            b_pane_id = ((pre.get("runs") or {}).get(b_id, {}).get("run") or {}).get("pane_id")
            b_terminal_id = ((pre.get("runs") or {}).get(b_id, {}).get("run") or {}).get("terminal_id")
            a_live = (
                live(a_run.get("child_record")) and exact(a_run.get("child_record"), a_run.get("child_identity"))
                and live(a_run.get("supervisor_record")) and exact(a_run.get("supervisor_record"), a_run.get("supervisor_identity"))
                and bool([w for k, w in watchers.items() if k.startswith("A_")])
                and all(w.get("live") for k, w in watchers.items() if k.startswith("A_"))
                and (a_run.get("process_info") or {}).get("shell_pid") == (a_run.get("supervisor_identity") or {}).get("pid")
            )
            shared_ok = (
                backing_tab in tab_ids(state)
                and backing_panes == {a_run.get("run", {}).get("pane_id")}
                and not any(p.get("pane_id") == b_pane_id or p.get("terminal_id") == b_terminal_id
                            for p in state.get("panes_global") or [])
            )
            fresh_times = [t for t in stop_reconcile_times if outcomes_visible_ns is not None and t >= outcomes_visible_ns]
            settled = bool(
                origin_gone and ordinary_ok and a_incomplete and b_done and b_watch_gone
                and a_live and shared_ok and state.get("helper", {}).get("exact_live")
                and len(set(fresh_times)) >= 2
            )
            if settled:
                final_stop_state = state
                stop_loop_settled = True
                break
            if time.monotonic() >= stop_deadline:
                final_stop_state = state
                break
            time.sleep(0.3)
        if final_stop_state is None:
            raise DriverError("stop observation missing")
        write_json(self.capture / "observer-stop.json", {
            **final_stop_state,
            "polls": stop_polls,
            "reconcile_updates_after_close": sorted(stop_reconcile_times),
            "outcomes_visible_ns": outcomes_visible_ns,
            "stop_settled": stop_loop_settled,
        })
        (self.capture / "proxy-state-stop.json").write_text(
            json.dumps(self.proxy_state(), indent=2) + "\n", encoding="utf-8"
        )
        stop_final = read_json(self.capture / "observer-stop.json")
        if not isinstance(stop_final, dict) or not stop_final.get("stop_settled"):
            raise DriverError(f"Stage 2 did not settle within bounded window: outcomes_visible_ns={outcomes_visible_ns}")
        # Require the exact outcome-specific absence/liveness conditions again
        # on the final saved state before entering focus selection.
        if (stop_final.get("runs", {}).get(b_id, {}).get("files", {}).get("stop-result.json", {}).get("complete") is not True
                or stop_final.get("runs", {}).get(a_id, {}).get("files", {}).get("retirement-status.json", {}).get("stage") != "ownership"
                or not stop_final.get("helper", {}).get("exact_live")):
            raise DriverError("Stage 2 final outcomes incomplete")
        stop_compare = {
            "panes": sorted(map(str, panes_by_key(stop_final))),
            "tabs": sorted(map(str, tab_ids(stop_final))),
            "run_dirs": sorted(stop_final.get("run_dirs") or []),
            "counter": stop_final.get("counter"),
        }

        # Event subscription and baseline focus on preserved ordinary L.
        self.subscription = EventSubscription(self.real_socket)
        subscription_info = {
            "started": True,
            "ack": self.subscription.ack,
            "ack_raw": self.subscription.ack_raw,
            "time_ns": time.time_ns(),
            "event_types": ["pane.focused", "pane.closed", "pane.created", "tab.created", "tab.closed"],
            "socket_path": self.real_socket,
        }
        root = state_root_for(self.proxy_socket)
        focus_status_before_baseline = read_status(root / "focus-status.json") if root else {"exists": False}
        baseline_request = rpc_record(self.real_socket, "observer-baseline-focus", "pane.focus",
                                      {"pane_id": self.ids["ordinary_pane_id"]})
        baseline_start_ns = baseline_request["time_ns"]
        baseline_reconcile_times: set[int] = set()
        baseline_polls: list[dict[str, Any]] = []
        baseline_since: float | None = None
        baseline_final_state = None
        baseline_event = None
        baseline_deadline = time.monotonic() + 30.0
        while True:
            poll = self.state("focus-baseline-poll", watch=watch)
            baseline_polls.append({
                "time_ns": poll.get("time_ns"),
                "snapshot_focus": (poll.get("snapshot_state") or {}).get("focused_pane_id"),
                "reconcile_status": poll.get("reconcile_status"),
                "focus_status": poll.get("focus_status"),
                "pane_keys": sorted(map(str, panes_by_key(poll))),
                "tab_ids": sorted(map(str, tab_ids(poll))),
                "helper_live": poll.get("helper", {}).get("exact_live"),
            })
            rc = poll.get("reconcile_status") or {}
            if isinstance(rc.get("content"), dict) and rc["content"].get("ok") is True and rc.get("time_ns") is not None:
                if rc["time_ns"] >= baseline_start_ns:
                    baseline_reconcile_times.add(int(rc["time_ns"]))
            events_now = self.subscription.snapshot()
            baseline_event = next((e for e in events_now
                                   if e.get("receive_time_ns", 0) >= baseline_start_ns
                                   and event_name(e) == "pane_focused"
                                   and event_data(e).get("pane_id") == self.ids["ordinary_pane_id"]), None)
            focus_now = (poll.get("snapshot_state") or {}).get("focused_pane_id")
            fs_now = poll.get("focus_status") or {"exists": False}
            fs_unchanged = (
                focus_status_before_baseline.get("exists") == fs_now.get("exists")
                and (focus_status_before_baseline.get("exists") is False
                     or (focus_status_before_baseline.get("mtime_ns") == fs_now.get("mtime_ns")
                         and focus_status_before_baseline.get("content") == fs_now.get("content")))
            )
            topology_stable = (len(baseline_polls) >= 2
                               and baseline_polls[-1]["pane_keys"] == baseline_polls[-2]["pane_keys"]
                               and baseline_polls[-1]["tab_ids"] == baseline_polls[-2]["tab_ids"])
            ready = bool(
                baseline_request.get("error") is None and baseline_request.get("response") is not None
                and focus_now == self.ids["ordinary_pane_id"]
                and len(set(baseline_reconcile_times)) >= 2
                and topology_stable and fs_unchanged
                and poll.get("helper", {}).get("exact_live")
            )
            if ready:
                if baseline_since is None:
                    baseline_since = time.monotonic()
                if time.monotonic() - baseline_since >= 0.5:
                    baseline_final_state = poll
                    break
            else:
                baseline_since = None
            if time.monotonic() >= baseline_deadline:
                baseline_final_state = poll
                break
            time.sleep(0.25)
        focus_status_before_selection = read_status(root / "focus-status.json") if root else {"exists": False}
        selection_request = rpc_record(self.real_socket, "observer-selection-focus", "pane.focus",
                                       {"pane_id": ((pre.get("runs") or {}).get(a_id, {}).get("run") or {}).get("pane_id")})
        selection_start_ns = selection_request["time_ns"]
        selection_reconcile_times: set[int] = set()
        selection_polls: list[dict[str, Any]] = []
        positive_since: float | None = None
        selection_final_state = None
        selection_event = None
        selection_deadline = time.monotonic() + 30.0
        while True:
            poll = self.state("focus-selection-poll", watch=watch)
            selection_polls.append({
                "time_ns": poll.get("time_ns"),
                "snapshot_focus": (poll.get("snapshot_state") or {}).get("focused_pane_id"),
                "reconcile_status": poll.get("reconcile_status"),
                "focus_status": poll.get("focus_status"),
                "pane_keys": sorted(map(str, panes_by_key(poll))),
                "tab_ids": sorted(map(str, tab_ids(poll))),
                "helper_live": poll.get("helper", {}).get("exact_live"),
                "watchers": poll.get("watchers"),
                "files": ((poll.get("runs") or {}).get(a_id) or {}).get("files"),
            })
            rc = poll.get("reconcile_status") or {}
            if isinstance(rc.get("content"), dict) and rc["content"].get("ok") is True and rc.get("time_ns") is not None:
                if rc["time_ns"] >= selection_start_ns:
                    selection_reconcile_times.add(int(rc["time_ns"]))
            events_now = self.subscription.snapshot()
            post_events = [e for e in events_now if e.get("receive_time_ns", 0) >= selection_start_ns]
            selection_event = next((e for e in post_events
                                    if event_name(e) == "pane_focused"
                                    and event_data(e).get("pane_id") == ((pre.get("runs") or {}).get(a_id, {}).get("run") or {}).get("pane_id")), None)
            bad_focus = [e for e in post_events
                         if event_name(e) == "pane_focused"
                         and event_data(e).get("pane_id") != ((pre.get("runs") or {}).get(a_id, {}).get("run") or {}).get("pane_id")]
            bad_kinds = [e for e in post_events if event_name(e) in {"pane.created", "pane.closed", "tab.created", "tab.closed"}]
            focus_now = (poll.get("snapshot_state") or {}).get("focused_pane_id")
            focus_tab_now = (poll.get("snapshot_state") or {}).get("focused_tab_id")
            a_run_final = (poll.get("runs") or {}).get(a_id) or {}
            a_run = a_run_final.get("run") or {}
            a_files = a_run_final.get("files") or {}
            a_status = a_files.get("retirement-status.json") or {}
            stop_status = (((stop_final.get("runs") or {}).get(a_id) or {}).get("files") or {}).get("retirement-status.json") or {}
            status_semantic_same = (
                isinstance(a_status, dict) and isinstance(stop_status, dict)
                and a_status.get("run_id") == stop_status.get("run_id")
                and a_status.get("origin_tab_id") == stop_status.get("origin_tab_id")
                and a_status.get("stage") == "ownership" and a_status.get("complete") is False
                and isinstance(a_status.get("reason"), str) and bool(a_status.get("reason", "").strip())
                and a_status.get("resources") == stop_status.get("resources")
            )
            fs_now = poll.get("focus_status") or {"exists": False}
            fs_unchanged = (
                focus_status_before_selection.get("exists") == fs_now.get("exists")
                and (focus_status_before_selection.get("exists") is False
                     or (focus_status_before_selection.get("mtime_ns") == fs_now.get("mtime_ns")
                         and focus_status_before_selection.get("content") == fs_now.get("content")))
            )
            proxies = self.proxy_state()
            helper_req_mutation = []
            for entry in proxies.get("requests") or []:
                if not isinstance(entry, dict) or entry.get("time_ns", 0) < selection_start_ns:
                    continue
                if not exact(entry.get("peer", {}).get("identity"), self.helper_identity):
                    continue
                if entry.get("method") in FORBIDDEN_MUTATIONS:
                    helper_req_mutation.append(entry)
            watchers = poll.get("watchers") or {}
            a_watch_live = all(w.get("live") for k, w in watchers.items() if k.startswith("A_"))
            topology_same = (
                sorted(map(str, panes_by_key(poll))) == stop_compare["panes"]
                and sorted(map(str, tab_ids(poll))) == stop_compare["tabs"]
                and sorted(poll.get("run_dirs") or []) == stop_compare["run_dirs"]
                and poll.get("counter") == stop_compare["counter"]
            )
            ordinary = poll.get("ordinary") or {}
            ordinary_ok = (
                ordinary.get("tab") is not None
                and any(p.get("pane_id") == self.ids["ordinary_pane_id"]
                        and p.get("terminal_id") == self.ids["ordinary_terminal_id"]
                        for p in poll.get("panes_global") or [])
                and live(ordinary.get("shell_record"))
            )
            a_live = (
                live(a_run_final.get("child_record"))
                and exact(a_run_final.get("child_record"), a_run_final.get("child_identity"))
                and live(a_run_final.get("supervisor_record"))
                and exact(a_run_final.get("supervisor_record"), a_run_final.get("supervisor_identity"))
                and a_watch_live and ordinary_ok and topology_same
            )
            ready = bool(
                selection_request.get("error") is None and selection_request.get("response") is not None
                and selection_event is not None and not bad_focus and not bad_kinds
                and focus_now == a_run.get("pane_id") and focus_tab_now == a_run.get("tab_id")
                and status_semantic_same
                and all(name not in a_files for name in ("result.json", "withdrawn.json", "failure.json", "replacement.json"))
                and a_live
                and poll.get("helper", {}).get("exact_live")
                and len(set(selection_reconcile_times)) >= 2
                and fs_unchanged and not helper_req_mutation
            )
            if ready:
                if positive_since is None:
                    positive_since = time.monotonic()
                if time.monotonic() - positive_since >= 1.5:
                    selection_final_state = poll
                    break
            else:
                positive_since = None
            if time.monotonic() >= selection_deadline:
                selection_final_state = poll
                break
            time.sleep(0.25)
        final_state = self.state("focus-final", watch=watch)
        events_doc = {
            "session_name": self.session,
            "subscription": subscription_info,
            "events": self.subscription.snapshot(),
        }
        write_json(self.capture / "observer-events.json", events_doc)
        (self.capture / "proxy-state-final.json").write_text(
            json.dumps(self.proxy_state(), indent=2) + "\n", encoding="utf-8"
        )
        focus_document = {
            "label": "focus-selection",
            "time": time.time(),
            "time_ns": time.time_ns(),
            "session_name": self.session,
            "real_socket": self.real_socket,
            "proxy_socket": self.proxy_socket,
            "state_root": str(root) if root else None,
            "subscription": subscription_info,
            "baseline_focus": {
                "request": baseline_request,
                "response": baseline_request.get("response"),
                "error": baseline_request.get("error"),
                "event": baseline_event,
                "snapshot_state": (baseline_final_state or {}).get("snapshot_state"),
                "time_ns": (baseline_final_state or {}).get("time_ns"),
                "polls": baseline_polls,
                "focus_status_before": focus_status_before_baseline,
                "focus_status_after": (baseline_final_state or {}).get("focus_status"),
                "quiescence": {
                    "topology_stable": bool(len(baseline_polls) >= 2
                                            and baseline_polls[-1]["pane_keys"] == baseline_polls[-2]["pane_keys"]
                                            and baseline_polls[-1]["tab_ids"] == baseline_polls[-2]["tab_ids"]),
                    "two_fresh_reconciles_after_baseline": len(set(baseline_reconcile_times)) >= 2,
                    "two_reconcile_times_ns": sorted(baseline_reconcile_times),
                    "baseline_focus_event_observed": baseline_event is not None,
                    "focus_status_unchanged": (
                        focus_status_before_baseline.get("exists")
                        == ((baseline_final_state or {}).get("focus_status") or {}).get("exists")
                        and (focus_status_before_baseline.get("exists") is False
                             or (focus_status_before_baseline.get("mtime_ns")
                                 == ((baseline_final_state or {}).get("focus_status") or {}).get("mtime_ns")
                                 and focus_status_before_baseline.get("content")
                                 == ((baseline_final_state or {}).get("focus_status") or {}).get("content")))
                    ),
                },
            },
            "selection": {
                "requests": [selection_request],
                "request": selection_request,
                "response": selection_request.get("response"),
                "error": selection_request.get("error"),
                "event": selection_event,
                "time_ns": selection_final_state.get("time_ns") if selection_final_state else final_state.get("time_ns"),
                "polls": selection_polls,
            },
            "reconcile_updates_after_selection": sorted(selection_reconcile_times),
            "focus_status_before_selection": focus_status_before_selection,
            "final": final_state,
            "events": self.subscription.snapshot(),
            "stop_final_summary": stop_compare,
        }
        write_json(self.capture / "observer-focus-selection.json", focus_document)
        write_json(self.capture / "capture-map.json", {"CLEAN-UNSAFE-ISOLATE": str(self.capture)})
        self.capture_outer("outer-final.txt")
        self.stages["stop_outcomes_visible_ns"] = outcomes_visible_ns
        self.stages["selection_start_ns"] = selection_start_ns
        self.stages["selection_final_snapshot"] = (final_state.get("snapshot_state") or {}).get("focused_pane_id")
        self.stages["ok"] = True

    def save_cleanup_identities(self) -> None:
        root = state_root_for(self.proxy_socket)
        if not root:
            return
        helper_file = read_json(root / "helper.json") if (root / "helper.json").exists() else None
        doc: dict[str, Any] = {"helper": (helper_file or {}).get("process") if isinstance(helper_file, dict) else None, "runs": {}}
        runs_root = root / "runs"
        if runs_root.is_dir():
            for run_dir in sorted(runs_root.iterdir()):
                if not run_dir.is_dir():
                    continue
                files = {}
                for name in ("ready.json", "admission.json", "supervisor.json", "controller.json"):
                    path = run_dir / name
                    if path.exists():
                        files[name] = read_json(path)
                doc["runs"][run_dir.name] = files
        write_json(self.capture / "driver-identities.json", doc)

    def cleanup(self) -> None:
        try:
            if self.subscription:
                self.subscription.close()
        except OSError:
            pass
        self.save_cleanup_identities()
        try:
            cp = subprocess.run(
                [sys.executable, str(self.repo / "tests" / "hp" / "origin_unsafe_isolate_cleanup.py"),
                 "--capture", str(self.capture)],
                env=self.env, cwd=str(self.repo), stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=45,
            )
            (self.capture / "cleanup.stdout").write_bytes(cp.stdout)
            (self.capture / "cleanup.stderr").write_bytes(cp.stderr)
            (self.capture / "cleanup.status").write_text(f"{cp.returncode}\n", encoding="utf-8")
        except Exception as error:  # noqa: BLE001
            self.log(f"cleanup error: {type(error).__name__}: {error}")
        if self.proxy_proc is not None:
            try:
                self.proxy_proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--socket")
    args = parser.parse_args()
    if not args.capture.is_absolute() or not args.capture.is_dir():
        parser.error("capture must be an existing absolute directory")
    if not args.repository.is_absolute() or not args.repository.is_dir():
        parser.error("repository must be an existing absolute directory")
    driver = Driver(args)
    status: dict[str, Any] = {"ok": False, "error": None}
    try:
        driver.run()
        status.update(driver.stages)
        status["ok"] = True
    except Exception as error:  # noqa: BLE001
        driver.error = f"{type(error).__name__}: {error}"
        status.update(driver.stages)
        status["ok"] = False
        status["error"] = driver.error
        print(f"HP_UNSAFE_ISOLATE_ERROR: {driver.error}", file=sys.stderr)
    finally:
        driver.cleanup()
        write_json(args.capture / "driver-status.json", status)
        write_json(args.capture / "capture-map.json", {"CLEAN-UNSAFE-ISOLATE": str(args.capture.resolve())})
    return 0 if status.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
