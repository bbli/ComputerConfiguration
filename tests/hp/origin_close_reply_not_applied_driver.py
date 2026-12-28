#!/usr/bin/env python3
"""Prepared scenario driver for CLOSE-REPLY-NOT-APPLIED.

Runs against the runner-started owned named original Herdr TUI/clean Neovim
origin. It starts a transparent helper-socket proxy, launches one real hp
original-agent fixture with a covered child in the original process group,
closes the origin natively, waits for the exact helper's first pane.close to be
dropped without forwarding or reply, captures persisted incomplete state while
the backing survives, holds the retry before forwarding, captures that state,
then releases the real retry and waits for current-state complete convergence
and a bounded quiet window. All resources are cleaned up by exact identity.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from origin_close_observe import (
    HerdrReader, exact_record, proc_record, read_json, state_root_for, write_json,
)
from origin_unsafe_isolate_observe import exact, gather_state, live

ORIGIN_WORKSPACE_LABEL = "CloseReplyNotAppliedWork"
ORIGIN_TAB_LABEL = "EditorCloseReplyNotApplied"
ORDINARY_TAB_LABEL = "[EditorCloseReplyNotApplied]"
FORBIDDEN_MUTATIONS = {
    "pane.close", "pane.release_agent", "pane.focus", "pane.move",
    "pane.split", "pane.send_text", "pane.send_keys", "pane.run", "pane.resize",
    "pane.rename", "tab.create", "tab.close", "tab.rename", "layout.apply",
}

HERDR_ENV_KEYS = (
    "HERDR_ENV", "HERDR_PANE_ID", "HERDR_TAB_ID", "HERDR_WORKSPACE_ID",
    "HERDR_SOCKET_PATH", "HERDR_SESSION", "HERDR_TERMINAL_ID",
)


class DriverError(RuntimeError):
    pass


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
            "fixture-1": self.capture / "fixture.json",
        }
        self.stages: dict[str, Any] = {}
        self.proxy_proc: subprocess.Popen | None = None
        self.error: str | None = None
        self.run_id: str | None = None
        self.proxy_target: dict[str, Any] | None = None

    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HP_CLOSE_REPLY_NOT_APPLIED: {time.time():.6f} {message}\n")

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
                   interval: float = 0.2) -> Any:
        deadline = time.monotonic() + timeout
        last = None
        while True:
            last = predicate()
            if last:
                return last
            if time.monotonic() >= deadline:
                raise DriverError(f"timed out waiting for {label}")
            time.sleep(interval)

    def find_ids(self) -> dict[str, Any]:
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
        ordinary_tabs = [t for t in tabs if isinstance(t, dict) and t.get("label") == ORDINARY_TAB_LABEL]
        if len(ordinary_tabs) != 1:
            raise DriverError(f"expected one ordinary colliding-label tab {ORDINARY_TAB_LABEL!r}, got {len(ordinary_tabs)}")
        ordinary_tab_id = ordinary_tabs[0]["tab_id"]
        panes = result_of(rpc(self.real_socket, "pane.list", {})).get("panes", [])
        origin_panes = [p for p in panes if p.get("tab_id") == origin_tab_id and p.get("workspace_id") == workspace_id]
        ordinary_panes = [p for p in panes if p.get("tab_id") == ordinary_tab_id and p.get("workspace_id") == workspace_id]
        if len(origin_panes) != 1 or len(ordinary_panes) != 1:
            raise DriverError("expected one origin pane and one ordinary pane")
        return {
            "workspace_id": workspace_id,
            "origin_tab_id": origin_tab_id,
            "origin_pane_id": origin_panes[0]["pane_id"],
            "origin_terminal_id": origin_panes[0]["terminal_id"],
            "ordinary_tab_id": ordinary_tab_id,
            "ordinary_pane_id": ordinary_panes[0]["pane_id"],
            "ordinary_terminal_id": ordinary_panes[0]["terminal_id"],
        }

    def start_proxy(self) -> None:
        self.log("starting transparent helper-socket proxy")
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
                [sys.executable, str(self.repo / "tests" / "hp" / "origin_close_reply_not_applied_proxy.py"),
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

    def socket_identity(self, path: str) -> dict[str, Any] | None:
        try:
            info = os.stat(path)
        except OSError:
            return None
        return {"path": str(path), "st_dev": int(info.st_dev), "st_ino": int(info.st_ino)}

    def state(self, label: str, *, watch: dict[str, Any] | None = None) -> dict[str, Any]:
        state = gather_state(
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
        state["real_socket_identity"] = self.socket_identity(self.real_socket)
        state["proxy_socket_identity"] = self.socket_identity(self.proxy_socket)
        return state

    def proxy_state(self) -> dict[str, Any]:
        value = read_json(self.capture / "proxy-state.json")
        return value if isinstance(value, dict) else {"requests": [], "errors": []}

    def launch_run(self) -> None:
        record_path = self.fixture_records["fixture-1"]
        command = shlex.join([
            "env", f"HERDR_SOCKET_PATH={self.proxy_socket}",
            str(self.repo / ".local" / "bin" / "hp"), "run",
            str(self.repo / "tests" / "hp" / "origin_close_child_fixture.py"),
            "--record", str(record_path), "--marker", "CLOSE_REPLY_A",
        ])
        self.stages["hp_launch_ns"] = time.time_ns()
        self.send_text_enter(self.ids["origin_pane_id"], command, "hp-run")

        consecutive_ready: dict[str, Any] = {"count": 0}

        def ready():
            st = self.state("wait-run-ready")
            runs = st.get("runs") or {}
            fixture = (st.get("fixtures") or {}).get("fixture-1") or {}
            if len(runs) != 1 or len(st.get("run_dirs") or []) != 1:
                self.log(f"wait-run-ready runs={len(runs)} run_dirs={len(st.get('run_dirs') or [])}")
                consecutive_ready["count"] = 0
                return None
            run_id, entry = next(iter(runs.items()))
            run = entry.get("run") or {}
            controller_doc = entry.get("controller_doc") or {}
            controller_identity = entry.get("controller_identity")
            controller_record = entry.get("controller_record")
            record = fixture.get("record") or {}
            child = record.get("child") or {}
            ok = bool(run.get("origin_tab_id") == self.ids["origin_tab_id"]
                      and run.get("workspace_id") == self.ids["workspace_id"]
                      and entry.get("dedicated_ok") is True
                      and controller_doc.get("pane_id") == self.ids["origin_pane_id"]
                      and controller_doc.get("terminal_id") == self.ids["origin_terminal_id"]
                      and live(controller_record) and exact(controller_record, controller_identity)
                      and fixture.get("live") is True
                      and record.get("child_ready") is True
                      and child.get("pid") and child.get("start") is not None)
            self.log(f"wait-run-ready ok={ok} dedicated_ok={entry.get('dedicated_ok')} "
                     f"controller_pane={controller_doc.get('pane_id')} "
                     f"fixture_present={bool(record)} fixture_live={fixture.get('live')} "
                     f"child_ready={record.get('child_ready')} "
                     f"child_pid_present={bool(child.get('pid'))}")
            if not ok:
                consecutive_ready["count"] = 0
                return None
            consecutive_ready["count"] += 1
            if consecutive_ready["count"] >= 2:
                return st
            return None

        st = self.wait_until("hp run ready with fixture and covered child", ready, timeout=30.0, interval=0.3)
        self.run_id = next(iter((st.get("runs") or {}).keys()))
        self.stages["run_id"] = self.run_id

    def build_watch(self, state: dict[str, Any]) -> dict[str, dict[str, Any]]:
        watch: dict[str, dict[str, Any]] = {}
        helper = (state.get("helper") or {}).get("identity")
        if isinstance(helper, dict):
            watch["helper"] = {"pid": helper.get("pid"), "start": helper.get("start")}
        entry = ((state.get("runs") or {}).get(self.run_id) or {})
        for role, label in (("supervisor_identity", "supervisor_s"), ("child_identity", "child_a")):
            identity = entry.get(role)
            if isinstance(identity, dict):
                watch[label] = {"pid": identity.get("pid"), "start": identity.get("start")}
        fixture = (state.get("fixtures") or {}).get("fixture-1") or {}
        record = fixture.get("record") or {}
        child_c = record.get("child") or {}
        if child_c.get("pid") and child_c.get("start") is not None:
            watch["child_c"] = {"pid": child_c.get("pid"), "start": child_c.get("start")}
        for index, member in enumerate(entry.get("group_members") or []):
            if member.get("pid") is not None and member.get("start") is not None:
                watch[f"group_{index}_{member.get('pid')}"] = {
                    "pid": member.get("pid"), "start": member.get("start"),
                }
        return watch

    def precondition_problems(self, state: dict[str, Any]) -> list[str]:
        problems: list[str] = []
        if not (state.get("session_entry") or {}).get("running"):
            problems.append("session not running")
        if not (state.get("helper") or {}).get("exact_live"):
            problems.append("helper not exact live")
        origin = state.get("origin") or {}
        if not (origin.get("pane")
                and origin["pane"].get("pane_id") == self.ids["origin_pane_id"]
                and origin["pane"].get("tab_id") == self.ids["origin_tab_id"]
                and origin["pane"].get("workspace_id") == self.ids["workspace_id"]):
            problems.append("origin pane identity mismatch")
        if "-- TERMINAL --" not in (origin.get("rendered_text") or ""):
            problems.append("origin clean Neovim Terminal-mode not rendered")
        ordinary = state.get("ordinary") or {}
        if not (ordinary.get("tab")
                and ordinary["tab"].get("tab_id") == self.ids["ordinary_tab_id"]
                and ordinary["tab"].get("label") == ORDINARY_TAB_LABEL
                and ordinary.get("panes")
                and ordinary["panes"][0].get("pane_id") == self.ids["ordinary_pane_id"]
                and live(ordinary.get("shell_record"))):
            problems.append("ordinary colliding-label tab not established")
        runs = state.get("runs") or {}
        if set(runs) != {self.run_id} or set(state.get("run_dirs") or []) != {self.run_id}:
            problems.append("run directory set mismatch")
            return problems
        entry = runs[self.run_id]
        run = entry.get("run") or {}
        if run.get("origin_tab_id") != self.ids["origin_tab_id"] or run.get("workspace_id") != self.ids["workspace_id"]:
            problems.append("run origin/workspace mismatch")
        if self.ids["origin_terminal_id"] not in (run.get("origin_hosts") or []):
            problems.append("origin_hosts missing origin terminal")
        if entry.get("dedicated_ok") is not True:
            problems.append(f"dedicated validation failed: {entry.get('dedicated_checks')}")
        fixture = (state.get("fixtures") or {}).get("fixture-1") or {}
        record = fixture.get("record") or {}
        child = record.get("child") or {}
        if not (fixture.get("live") and record.get("child_ready") is True and child.get("pid")):
            problems.append("covered-child fixture not ready/live")
        if not (live(entry.get("child_record")) and exact(entry.get("child_record"), entry.get("child_identity"))):
            problems.append("original A not exact live")
        if not (live(entry.get("supervisor_record")) and exact(entry.get("supervisor_record"), entry.get("supervisor_identity"))):
            problems.append("supervisor not exact live")
        target = state.get("proxy", {}).get("target") or {}
        if not (target.get("phase") == "active"
                and target.get("run_id") == self.run_id
                and target.get("pane_id") == run.get("pane_id")
                and target.get("terminal_id") == run.get("terminal_id")
                and exact(target.get("helper"), (state.get("helper") or {}).get("identity"))):
            problems.append("proxy target does not bind exact run/helper")
        return problems

    def dropped_entry(self, state: dict[str, Any]) -> dict[str, Any] | None:
        pane_id = (((state.get("runs") or {}).get(self.run_id) or {}).get("run") or {}).get("pane_id")
        for entry in (state.get("requests") or []):
            if not isinstance(entry, dict):
                continue
            if (entry.get("method") == "pane.close"
                    and (entry.get("params") or {}).get("pane_id") == pane_id
                    and entry.get("intercept_kind") == "drop-request"
                    and entry.get("action") == "intercept-drop-request"
                    and entry.get("dropped") is True
                    and entry.get("forwarded_to_real_server") is False
                    and not entry.get("response")
                    and entry.get("delivered_to_client") is False):
                return entry
        return None

    def held_retry_entry(self, state: dict[str, Any]) -> dict[str, Any] | None:
        pane_id = (((state.get("runs") or {}).get(self.run_id) or {}).get("run") or {}).get("pane_id")
        for entry in (state.get("requests") or []):
            if not isinstance(entry, dict):
                continue
            if (entry.get("method") == "pane.close"
                    and (entry.get("params") or {}).get("pane_id") == pane_id
                    and entry.get("intercept_kind") == "hold-retry"
                    and entry.get("hold_state") == "holding"
                    and entry.get("forwarded_to_real_server") is False
                    and not entry.get("response")):
                return entry
        return None

    def retry_done_entry(self, state: dict[str, Any]) -> dict[str, Any] | None:
        pane_id = ((self.proxy_target or {}).get("pane_id")
                   or (((state.get("runs") or {}).get(self.run_id) or {}).get("run") or {}).get("pane_id"))
        for entry in (state.get("requests") or []):
            if not isinstance(entry, dict):
                continue
            if (entry.get("method") == "pane.close"
                    and (entry.get("params") or {}).get("pane_id") == pane_id
                    and entry.get("intercept_kind") == "hold-retry"
                    and entry.get("forwarded_to_real_server") is True
                    and entry.get("delivered_to_client") is True
                    and entry.get("response")):
                return entry
        return None

    def unexpected_mutations(self, requests: list[dict[str, Any]], helper_identity: dict[str, Any],
                            pane_a: Any, backing_tab: Any, allowed_closes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        unexpected: list[dict[str, Any]] = []
        allowed_ids = {id(entry) for entry in allowed_closes if isinstance(entry, dict)}
        for entry in requests:
            if not isinstance(entry, dict):
                continue
            if not exact((entry.get("peer") or {}).get("identity"), helper_identity):
                continue
            method = entry.get("method")
            params = entry.get("params") or {}
            if method == "pane.close":
                if id(entry) in allowed_ids:
                    continue
                unexpected.append(entry)
            elif method == "pane.release_agent":
                if params.get("pane_id") != pane_a:
                    unexpected.append(entry)
            elif method == "tab.move":
                if params.get("tab_id") != backing_tab:
                    unexpected.append(entry)
            elif method in FORBIDDEN_MUTATIONS:
                unexpected.append(entry)
        return unexpected

    def run(self) -> None:
        self.ids = self.find_ids()
        self.log(f"found ids={self.ids}")
        self.wait_until("origin clean Neovim Terminal-mode",
                        lambda: "-- TERMINAL --" in self.pane_read_text(self.ids["origin_pane_id"]),
                        timeout=15.0, interval=0.2)
        self.start_proxy()
        self.launch_run()

        baseline = self.state("baseline-no-watch")
        entry = (baseline.get("runs") or {}).get(self.run_id) or {}
        run = entry.get("run") or {}
        helper_identity = (baseline.get("helper") or {}).get("identity")
        if not helper_identity:
            raise DriverError("helper identity missing")
        self.proxy_target = {
            "phase": "active",
            "time_ns": time.time_ns(),
            "run_id": self.run_id,
            "pane_id": run.get("pane_id"),
            "terminal_id": run.get("terminal_id"),
            "tab_id": run.get("tab_id"),
            "workspace_id": self.ids["workspace_id"],
            "origin_tab_id": self.ids["origin_tab_id"],
            "helper": helper_identity,
        }
        write_json(self.capture / "proxy-target.json", self.proxy_target)
        self.stages["proxy_target"] = self.proxy_target
        watch = self.build_watch(baseline)
        self.stages["watch_identities"] = watch
        pre = self.state("baseline", watch=watch)
        problems = self.precondition_problems(pre)
        write_json(self.capture / "observer-baseline.json", pre)
        (self.capture / "proxy-state-baseline.json").write_text(
            json.dumps(self.proxy_state(), indent=2) + "\n", encoding="utf-8"
        )
        if problems:
            raise DriverError("precondition problems: " + "; ".join(problems))
        self.capture_outer("outer-baseline.txt")

        # Native explicit origin close.
        (self.capture / "native-close-start.ns").write_text(f"{time.time_ns()}\n", encoding="utf-8")
        self.cli("native-close", ["tab", "close", self.ids["origin_tab_id"]], timeout=30.0)
        (self.capture / "native-close-end.ns").write_text(f"{time.time_ns()}\n", encoding="utf-8")

        # Wait until exact helper pane.close is dropped without forwarding.
        def drop_ready():
            ps = self.proxy_state()
            if ps.get("errors"):
                return None
            entry = self.dropped_entry({"runs": pre.get("runs"), "requests": ps.get("requests")})
            return (ps, entry) if entry else None

        proxy_state_drop, dropped_entry = self.wait_until(
            "first exact pane.close dropped without forward/reply", drop_ready,
            timeout=30.0, interval=0.05,
        )
        self.stages["first_drop_time_ns"] = dropped_entry.get("drop_time_ns")
        # Direct public state immediately after the dropped first request.
        drop_observation = self.state("first-drop", watch=watch)
        write_json(self.capture / "observer-first-drop.json", drop_observation)
        (self.capture / "proxy-state-drop.json").write_text(
            json.dumps(proxy_state_drop, indent=2) + "\n", encoding="utf-8"
        )

        # Wait until the exact retry pane.close is held (not forwarded).
        def retry_hold_ready():
            ps = self.proxy_state()
            if ps.get("errors"):
                return None
            entry = self.held_retry_entry({"runs": pre.get("runs"), "requests": ps.get("requests")})
            return (ps, entry) if entry else None

        proxy_state_held, held_entry = self.wait_until(
            "exact retry pane.close held by proxy", retry_hold_ready,
            timeout=30.0, interval=0.05,
        )
        hold_start_ns = held_entry.get("hold_start_ns")
        self.log(f"held retry pane.close request at {hold_start_ns}")

        # Capture incomplete persistence while retry has not been forwarded.
        held = self.state("held-retry", watch=watch)
        write_json(self.capture / "observer-held.json", held)
        (self.capture / "proxy-state-held.json").write_text(
            json.dumps(self.proxy_state(), indent=2) + "\n", encoding="utf-8"
        )
        held_snapshot_ns = time.time_ns()
        write_json(self.capture / "proxy-release.json", {
            "run_id": self.run_id,
            "pane_id": self.proxy_target["pane_id"],
            "time_ns": time.time_ns(),
        })
        self.stages["hold_start_ns"] = hold_start_ns
        self.stages["held_snapshot_ns"] = held_snapshot_ns
        self.stages["release_written_ns"] = time.time_ns()

        def retry_done():
            ps = self.proxy_state()
            entry = self.retry_done_entry(ps)
            return (ps, entry) if entry else None

        proxy_state_retry, retry_entry = self.wait_until(
            "real retry pane.close response delivered", retry_done,
            timeout=30.0, interval=0.05,
        )
        (self.capture / "proxy-state-retry.json").write_text(
            json.dumps(proxy_state_retry, indent=2) + "\n", encoding="utf-8"
        )
        self.stages["retry_forward_time_ns"] = retry_entry.get("forward_time_ns")
        self.stages["retry_response_time_ns"] = (retry_entry.get("response") or {}).get("time_ns")
        self.stages["hold_duration_ns"] = int(retry_entry.get("forward_time_ns")) - int(held_entry.get("hold_start_ns"))
        self.stages["accept_to_forward_ns"] = int(retry_entry.get("forward_time_ns")) - int(held_entry.get("connection_accepted_ns"))

        # Direct post-retry observation.
        post_drop = self.state("post-retry", watch=watch)
        write_json(self.capture / "observer-post-retry.json", post_drop)

        # Wait for current-state convergence to complete and a bounded quiet
        # window including fresh periodic helper passes.
        polls: list[dict[str, Any]] = []
        complete_first_observed_ns: int | None = None
        reconcile_times_after_complete: set[int] = set()
        final_state = None
        settled = False
        stable_since: float | None = None
        deadline = time.monotonic() + 30.0
        index = 0
        while True:
            index += 1
            state = self.state(f"final-poll-{index:03d}", watch=watch)
            status = (((state.get("runs") or {}).get(self.run_id) or {}).get("files") or {}).get("retirement-status.json") or {}
            complete_now = bool(isinstance(status, dict)
                                and status.get("run_id") == self.run_id
                                and status.get("origin_tab_id") == self.ids["origin_tab_id"]
                                and status.get("complete") is True)
            if complete_now and complete_first_observed_ns is None:
                complete_first_observed_ns = state.get("time_ns")
            rc = state.get("reconcile_status") or {}
            if (complete_first_observed_ns is not None and isinstance(rc.get("content"), dict)
                    and rc["content"].get("ok") is True and rc.get("time_ns") is not None
                    and rc["time_ns"] >= complete_first_observed_ns):
                reconcile_times_after_complete.add(int(rc["time_ns"]))
            watchers = state.get("watchers") or {}
            s_gone = (not watchers.get("supervisor_s", {}).get("present_exact", True)
                      and not watchers.get("supervisor_s", {}).get("live", True))
            a_gone = (not watchers.get("child_a", {}).get("present_exact", True)
                      and not watchers.get("child_a", {}).get("live", True))
            c_gone = (not watchers.get("child_c", {}).get("present_exact", True)
                      and not watchers.get("child_c", {}).get("live", True))
            helper_live = (state.get("helper") or {}).get("exact_live") is True
            panes_w = [p for p in (state.get("panes_global") or [])
                       if p.get("workspace_id") == self.ids["workspace_id"]]
            tabs_w = ((state.get("tabs_by_workspace") or {}).get(self.ids["workspace_id"]) or [])
            final_topology_ok = (
                {p.get("pane_id") for p in panes_w} == {self.ids["ordinary_pane_id"]}
                and {t.get("tab_id") for t in tabs_w} == {self.ids["ordinary_tab_id"]}
                and any(t.get("tab_id") == self.ids["ordinary_tab_id"]
                        and t.get("label") == ORDINARY_TAB_LABEL for t in tabs_w)
                and any(p.get("pane_id") == self.ids["ordinary_pane_id"]
                        and p.get("terminal_id") == self.ids["ordinary_terminal_id"]
                        for p in panes_w)
            )
            ps = self.proxy_state()
            close_returns = [e for e in ps.get("requests") or []
                             if isinstance(e, dict) and e.get("method") == "pane.close"]
            closes_ok = (
                len(close_returns) == 2
                and close_returns[0].get("intercept_kind") == "drop-request"
                and close_returns[0].get("forwarded_to_real_server") is False
                and not close_returns[0].get("response")
                and close_returns[1].get("intercept_kind") == "hold-retry"
                and close_returns[1].get("forwarded_to_real_server") is True
                and (close_returns[1].get("response") or {}).get("success") is True
                and close_returns[1].get("delivered_to_client") is True
            )
            proxy_mutations = self.unexpected_mutations(
                ps.get("requests") or [], helper_identity,
                self.proxy_target["pane_id"], self.proxy_target["tab_id"],
                close_returns if closes_ok else [],
            )
            poll_summary = {
                "time_ns": state.get("time_ns"),
                "complete": complete_now,
                "status": status,
                "reconcile_status": rc,
                "panes": sorted((p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
                                for p in panes_w),
                "tabs": sorted((t.get("tab_id"), t.get("label")) for t in tabs_w),
                "run_dirs": sorted(state.get("run_dirs") or []),
                "counter": state.get("counter"),
                "watchers": watchers,
                "helper_live": helper_live,
                "close_count": len(close_returns),
                "proxy_mutation_count": len(proxy_mutations),
            }
            polls.append(poll_summary)
            all_ok = bool(
                complete_now and s_gone and a_gone and c_gone and helper_live
                and final_topology_ok and closes_ok and not proxy_mutations
                and set(state.get("run_dirs") or []) == {self.run_id}
                and state.get("counter") == pre.get("counter")
                and len(reconcile_times_after_complete) >= 2
                and complete_first_observed_ns is not None
                and state.get("time_ns", 0) - complete_first_observed_ns >= 1_000_000_000
            )
            if all_ok:
                if stable_since is None:
                    stable_since = time.monotonic()
                if time.monotonic() - stable_since >= 0.6:
                    final_state = state
                    settled = True
                    break
            else:
                stable_since = None
            if time.monotonic() >= deadline:
                final_state = state
                break
            time.sleep(0.2)
        if final_state is None:
            raise DriverError("final observation missing")
        final_doc = {
            **final_state,
            "polls": polls,
            "settled": settled,
            "complete_first_observed_ns": complete_first_observed_ns,
            "reconcile_times_after_complete": sorted(reconcile_times_after_complete),
            "held_request": held_entry,
            "dropped_request": dropped_entry,
            "retry_request": retry_entry,
        }
        write_json(self.capture / "observer-final.json", final_doc)
        (self.capture / "proxy-state-final.json").write_text(
            json.dumps(self.proxy_state(), indent=2) + "\n", encoding="utf-8"
        )
        self.capture_outer("outer-final.txt")
        write_json(self.capture / "capture-map.json", {"CLOSE-REPLY-NOT-APPLIED": str(self.capture.resolve())})
        self.stages["complete_first_observed_ns"] = complete_first_observed_ns
        self.stages["reconcile_times_after_complete"] = sorted(reconcile_times_after_complete)
        self.stages["settled"] = settled
        if not settled:
            raise DriverError(f"final convergence did not settle: complete_first={complete_first_observed_ns}")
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
        print(f"HP_CLOSE_REPLY_NOT_APPLIED_ERROR: {driver.error}", file=sys.stderr)
    finally:
        driver.cleanup()
        write_json(args.capture / "driver-status.json", status)
        try:
            write_json(args.capture / "capture-map.json",
                       {"CLOSE-REPLY-NOT-APPLIED": str(args.capture.resolve())})
        except OSError:
            pass
    return 0 if status.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
