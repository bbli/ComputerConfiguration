"""START-LAYOUT-ERROR support: lost layout.setup response reports uncertainty and preserves work.

Real owned original-Herdr-TUI session, ordinary interactive shell origin (no Neovim),
controlled offline caller-PATH pi fixture, one live locally detached sibling run A,
unrelated live shell tab U, and a transparent test-owned public-socket forwarding
proxy that drops exactly one real layout.apply response after forwarding the request
to the real server.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _all_stat_rows,
    _json_envelope,
    _live_process,
    _pane_from,
    _proc_cmdline,
    _process_stat,
    _result,
    _sgr_style,
    _snapshot_from,
    _tab_from,
    strip_ansi,
)
from tests.hp.start_preflight_support import StartPreflightRuntime


class PublicSocketForwardProxy:
    """Transparent public Unix-socket forwarding proxy with one response drop.

    Every client connection is connected unchanged to the real Herdr public
    socket and both directions are forwarded line-for-line. When armed, exactly
    one client request with method layout.apply is forwarded to the real server;
    the real response is read and recorded, then the client connection is closed
    without delivering that response. No synthetic response is produced and the
    real server always executes the forwarded request.
    """

    def __init__(self, proxy_path: Path, target_path: str, capture_save):
        self.proxy_path = proxy_path
        self.target_path = target_path
        self.save = capture_save
        self.lock = threading.Lock()
        self.armed = True
        self.dropped = False
        self.drop_id: str | None = None
        self.methods: list[dict[str, Any]] = []
        self.layout_requests: list[dict[str, Any]] = []
        self.layout_responses: list[dict[str, Any]] = []
        self.dropped_response: dict[str, Any] | None = None
        self._stop = threading.Event()
        self.listener: socket.socket | None = None
        self.accept_thread: threading.Thread | None = None
        self.connections: list[socket.socket] = []
        self.event_counter = 0

    def start(self) -> None:
        if self.proxy_path.exists():
            raise SetupError(f"proxy socket already exists: {self.proxy_path}")
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.proxy_path))
        os.chmod(self.proxy_path, 0o600)
        listener.listen(64)
        listener.settimeout(0.25)
        self.listener = listener
        self.accept_thread = threading.Thread(target=self._accept_loop, name="hp-proxy-accept", daemon=True)
        self.accept_thread.start()
        self.save(
            "proxy-started.json",
            json.dumps(
                {
                    "proxy_path": str(self.proxy_path),
                    "target_path": self.target_path,
                    "armed": True,
                    "time": time.time(),
                },
                indent=2,
            )
            + "\n",
        )

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            listener = self.listener
            if listener is None:
                break
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self.lock:
                self.connections.append(conn)
            threading.Thread(target=self._serve, args=(conn,), name="hp-proxy-conn", daemon=True).start()

    def _record(self, event: str, payload: dict[str, Any]) -> None:
        self.event_counter += 1
        self.save(
            f"proxy-event-{self.event_counter:04d}-{event}.json",
            json.dumps(payload, indent=2, default=str) + "\n",
        )

    def _serve(self, client: socket.socket) -> None:
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            upstream.settimeout(5)
            upstream.connect(self.target_path)
            upstream.settimeout(None)
        except OSError as error:
            try:
                upstream.close()
            except OSError:
                pass
            try:
                client.close()
            except OSError:
                pass
            self._record("connect-error", {"error": str(error)})
            return
        with self.lock:
            self.connections.append(upstream)

        def client_to_server() -> None:
            try:
                reader = client.makefile("rb")
                while True:
                    line = reader.readline()
                    if not line:
                        break
                    method = None
                    request_id = None
                    params = None
                    try:
                        parsed = json.loads(line)
                        if isinstance(parsed, dict):
                            method = parsed.get("method")
                            request_id = parsed.get("id")
                            params = parsed.get("params")
                    except Exception:
                        parsed = None
                    with self.lock:
                        self.methods.append(
                            {
                                "method": method,
                                "id": request_id,
                                "params": params,
                                "time": time.time(),
                            }
                        )
                        forward = True
                        if (
                            self.armed
                            and not self.dropped
                            and method == "layout.apply"
                            and request_id is not None
                        ):
                            self.armed = False
                            self.drop_id = str(request_id)
                            self.layout_requests.append(
                                {
                                    "id": request_id,
                                    "method": method,
                                    "params": params,
                                    "raw": line.decode("utf-8", "replace"),
                                    "time": time.time(),
                                    "forwarded_to_real_server": True,
                                }
                            )
                            self._record(
                                "layout-request-forwarded",
                                {
                                    "id": request_id,
                                    "method": method,
                                    "params": params,
                                    "raw": line.decode("utf-8", "replace"),
                                    "time": time.time(),
                                },
                            )
                    if not forward:
                        break
                    upstream.sendall(line)
                try:
                    upstream.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
            except OSError:
                pass

        def server_to_client() -> None:
            try:
                reader = upstream.makefile("rb")
                while True:
                    line = reader.readline()
                    if not line:
                        break
                    response_id = None
                    response_obj = None
                    try:
                        parsed = json.loads(line)
                        if isinstance(parsed, dict):
                            response_obj = parsed
                            response_id = parsed.get("id")
                    except Exception:
                        pass
                    drop_now = False
                    with self.lock:
                        if (
                            self.drop_id is not None
                            and response_id is not None
                            and str(response_id) == self.drop_id
                            and not self.dropped
                        ):
                            drop_now = True
                            self.dropped = True
                            self.dropped_response = {
                                "id": response_obj.get("id"),
                                "response": response_obj,
                                "raw": line.decode("utf-8", "replace"),
                                "time": time.time(),
                                "delivered_to_client": False,
                                "synthetic_error_written": False,
                            }
                            self.layout_responses.append(self.dropped_response)
                            self._record(
                                "layout-real-response-dropped",
                                {
                                    "id": response_obj.get("id"),
                                    "response": response_obj,
                                    "raw": line.decode("utf-8", "replace"),
                                    "time": time.time(),
                                    "delivered_to_client": False,
                                    "synthetic_error_written": False,
                                },
                            )
                    if drop_now:
                        try:
                            client.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        try:
                            client.close()
                        except OSError:
                            pass
                        try:
                            upstream.close()
                        except OSError:
                            pass
                        break
                    client.sendall(line)
            except OSError:
                pass
            finally:
                try:
                    client.close()
                except OSError:
                    pass
                try:
                    upstream.close()
                except OSError:
                    pass

        c2s = threading.Thread(target=client_to_server, name="hp-proxy-c2s", daemon=True)
        s2c = threading.Thread(target=server_to_client, name="hp-proxy-s2c", daemon=True)
        c2s.start()
        s2c.start()
        c2s.join()
        s2c.join()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "proxy_path": str(self.proxy_path),
                "target_path": self.target_path,
                "armed": self.armed,
                "dropped": self.dropped,
                "drop_id": self.drop_id,
                "methods": list(self.methods),
                "method_names": [item.get("method") for item in self.methods],
                "layout_request_count": len(self.layout_requests),
                "layout_requests": list(self.layout_requests),
                "layout_responses": list(self.layout_responses),
                "dropped_response": self.dropped_response,
                "captured_at": time.time(),
            }

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        if self.listener is not None:
            try:
                self.listener.close()
            except OSError:
                pass
        if self.accept_thread is not None:
            self.accept_thread.join(timeout=2)
        with self.lock:
            conns = list(self.connections)
        for conn in conns:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass
        if self.proxy_path.exists():
            try:
                self.proxy_path.unlink()
            except OSError as error:
                raise SetupError(f"could not remove owned proxy socket: {error}") from None
        return self.snapshot()


class StartLayoutErrorRuntime(StartPreflightRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.proxy_path = self.private / "proxy-herdr.sock"
        self.proxy: PublicSocketForwardProxy | None = None
        self.proxy_store: Path | None = None
        self.failed_stderr = self.private / "failed-hp.stderr"
        self.failed_status = self.private / "failed-hp.status"
        self.failed_marker = f"__HP_STARTLAYOUT_{self.run_id.upper()}_RC="
        self.u_marker = f"__HP_STARTLAYOUT_U_{self.run_id.upper()}__"
        self.u_record: dict[str, Any] | None = None
        self.stage1_baseline: dict[str, Any] | None = None
        self._write_layout_identity()

    def _write_layout_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "start_layout_error_support.py",
            self.repo / "tests" / "hp" / "test_start_layout_error.py",
        ):
            if path.is_file():
                extra[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True
            ).strip()
        except Exception:
            head = None
        self.save(
            "start-layout-error-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "start_layout_error_files_sha256": extra,
                    "scenario": "START-LAYOUT-ERROR",
                },
                indent=2,
            )
            + "\n",
        )

    # ---------- public helper reads ----------
    def _snapshot(self, label: str) -> dict[str, Any]:
        result = self.session_command(label, ["api", "snapshot"], allow_failure=False)
        return _snapshot_from(_json_envelope(result.stdout))

    def _tabs_for_workspace(self, label: str, workspace_id: str) -> list[dict[str, Any]]:
        result = self.session_command(label, ["tab", "list", "--workspace", workspace_id], allow_failure=False)
        return _result(_json_envelope(result.stdout)).get("tabs", [])

    def _panes_for_workspace(self, label: str, workspace_id: str) -> list[dict[str, Any]]:
        result = self.session_command(label, ["pane", "list", "--workspace", workspace_id], allow_failure=False)
        return _result(_json_envelope(result.stdout)).get("panes", [])

    def _tab_get(self, label: str, tab_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["tab", "get", tab_id], allow_failure=False)
        return _tab_from(_json_envelope(result.stdout))

    def _pane_get(self, label: str, pane_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["pane", "get", pane_id], allow_failure=False)
        return _pane_from(_json_envelope(result.stdout))

    # ---------- ordinary-shell origin, unrelated U ----------
    def capture_origin_shell(self, origin: Origin) -> dict[str, Any]:
        info = self._process_info("origin-shell-before-hp", origin.pane_id)
        _, text = self.pane_read("origin-shell-before-hp", origin.pane_id)
        foreground = info.get("foreground_processes") or []
        names = [str(p.get("name", "")) for p in foreground if isinstance(p, dict)]
        no_nvim = all("nvim" not in name.lower() for name in names)
        record = {
            "origin": origin.pane_id,
            "terminal_id": origin.terminal_id,
            "process_info": info,
            "text": text,
            "no_neovim_foreground": no_nvim,
            "neovim_launched_by_scenario": False,
        }
        self.save("origin-shell-before-hp.json", json.dumps(record, indent=2, default=str) + "\n")
        if not no_nvim:
            raise SetupError(f"Neovim unexpectedly running in ordinary origin shell: {names}")
        return record

    def create_unrelated_u(self, origin: Origin) -> dict[str, Any]:
        label = "User-Agents"
        created = self.session_command(
            "u-create",
            [
                "tab", "create", "--workspace", origin.workspace_id,
                "--cwd", str(self.cwd), "--label", label, "--no-focus",
            ],
            allow_failure=False,
        )
        body = _result(_json_envelope(created.stdout))
        tab, root = body.get("tab"), body.get("root_pane")
        pane_id = root.get("pane_id") if isinstance(root, dict) else (str(root) if root else None)
        if not isinstance(tab, dict) or not tab.get("tab_id") or not pane_id:
            raise SetupError(f"U tab create response missing tab/root pane: {created.stdout!r}")
        tab_id = tab["tab_id"]
        tab_info = self._tab_get("u-baseline-tab", tab_id)
        pane_info = self._pane_get("u-baseline-pane", pane_id)
        if (
            tab_info.get("tab_id") != tab_id
            or tab_info.get("workspace_id") != origin.workspace_id
            or tab_info.get("label") != label
            or tab_id == origin.tab_id
            or pane_info.get("pane_id") != pane_id
            or pane_info.get("tab_id") != tab_id
            or pane_info.get("workspace_id") != origin.workspace_id
        ):
            raise SetupError("unrelated U baseline public read-back invalid")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        shell_pid = shell_start = None
        shell_info: dict[str, Any] | None = None
        while deadline.remaining() > 0:
            index += 1
            shell_info = self._process_info(f"u-shell-{index:02}", pane_id)
            candidate = shell_info.get("shell_pid")
            if candidate and _live_process(candidate):
                stat = _process_stat(candidate)
                if stat:
                    shell_pid, shell_start = candidate, stat["start"]
                    break
            deadline.sleep(0.5)
        if not shell_pid or not shell_start:
            raise SetupError(f"U live shell process not established: {shell_info}")
        self.submit_line(
            Origin(origin.workspace_id, origin.workspace_label, tab_id, label, pane_id, pane_info["terminal_id"]),
            f"printf '%s\\n' {shlex.quote(self.u_marker)}",
            "u-marker",
        )
        # U is deliberately --no-focus, so the outer viewport intentionally stays on origin.
        text = self._wait_pane_text(pane_id, self.u_marker, "u-marker")
        record = {
            "tab_id": tab_id,
            "workspace_id": origin.workspace_id,
            "label": label,
            "pane_id": pane_id,
            "terminal_id": pane_info["terminal_id"],
            "shell_pid": shell_pid,
            "shell_start": shell_start,
            "marker": self.u_marker,
            "pane_text": text,
        }
        self.save("u-baseline.json", json.dumps(record, indent=2, default=str) + "\n")
        self.u_record = record
        return record

    def _wait_pane_text(self, pane_id: str, marker: str, label: str) -> str:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = ""
        while deadline.remaining() > 0:
            index += 1
            _, text = self.pane_read(f"u-marker-{label}-{index:02}-pane", pane_id)
            last = text
            if marker in self.normalized(text):
                return text
            deadline.sleep(0.5)
        raise SetupError(f"marker {marker} not rendered in U pane; last={last[-500:]!r}")

    def _wait_text_everywhere(self, pane_id: str, marker: str, label: str) -> str:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = ""
        while deadline.remaining() > 0:
            index += 1
            _, text = self.pane_read(f"u-marker-{label}-{index:02}-pane", pane_id)
            outer = self.tmux_capture(f"u-marker-{label}-{index:02}-outer", allow_failure=True).stdout.decode("utf-8", "replace")
            last = text
            if marker in self.normalized(text) and marker in self.normalized(outer):
                return text
            deadline.sleep(0.5)
        raise SetupError(f"marker {marker} not rendered in pane/outer; last={last[-500:]!r}")

    # ---------- proxy/store helpers ----------
    def start_proxy(self) -> dict[str, Any]:
        assert self.socket_path is not None
        if self.proxy_store is not None and self.proxy_store.exists():
            raise SetupError(f"fresh proxy hp store unexpectedly exists: {self.proxy_store}")
        proxy = PublicSocketForwardProxy(self.proxy_path, self.socket_path, self.save)
        proxy.start()
        self.proxy = proxy
        stat_result = os.stat(self.proxy_path)
        key = f"{os.path.realpath(self.proxy_path)}:{stat_result.st_dev}:{stat_result.st_ino}"
        digest = hashlib.sha256(key.encode()).hexdigest()[:24]
        self.proxy_store = self.private / "runtime" / "hp" / digest
        if self.proxy_store.exists():
            raise SetupError(f"fresh proxy hp store unexpectedly exists after bind: {self.proxy_store}")
        info = {
            "proxy_path": str(self.proxy_path),
            "proxy_dev": stat_result.st_dev,
            "proxy_ino": stat_result.st_ino,
            "proxy_store": str(self.proxy_store),
            "target_path": self.socket_path,
            "armed": True,
            "time": time.time(),
        }
        self.save("proxy-baseline.json", json.dumps(info, indent=2) + "\n")
        # Baseline read-only call through proxy proves it forwards to the real server.
        response = self._proxy_one_call("workspace.list", {})
        body = _result(response)
        if not isinstance(body, dict):
            raise SetupError("proxy baseline workspace.list failed")
        info["baseline_workspace_list_ok"] = True
        info["baseline_methods_after_call"] = proxy.snapshot()["method_names"]
        self.save("proxy-baseline-forward-check.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def _proxy_one_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(10)
        try:
            sock.connect(str(self.proxy_path))
            request = {"id": f"proxy-baseline-{self.run_id}-{method}", "method": method, "params": params}
            sock.sendall(json.dumps(request, separators=(",", ":")).encode() + b"\n")
            data = bytearray()
            while b"\n" not in data:
                chunk = sock.recv(65536)
                if not chunk:
                    raise SetupError(f"proxy baseline {method} EOF")
                data.extend(chunk)
            line = bytes(data).split(b"\n", 1)[0]
            return _json_envelope(line)
        finally:
            sock.close()

    def proxy_store_state(self, label: str) -> dict[str, Any]:
        assert self.proxy_store is not None
        root = self.proxy_store
        result: dict[str, Any] = {
            "label": label,
            "path": str(root),
            "exists": root.exists(),
            "runs": [],
            "session_files": [],
            "proxy_processes": self.proxy_store_processes(),
        }
        if root.exists():
            for path in sorted(root.iterdir()):
                if path.is_file():
                    result["session_files"].append(path.name)
            runs_dir = root / "runs"
            if runs_dir.is_dir():
                for run_dir in sorted(runs_dir.iterdir()):
                    if not run_dir.is_dir():
                        continue
                    files = sorted(p.name for p in run_dir.iterdir() if p.is_file())
                    withdrawn = run_dir / "withdrawn.json"
                    entry: dict[str, Any] = {
                        "run_dir": run_dir.name,
                        "files": files,
                        "withdrawn": json.loads(withdrawn.read_text(encoding="utf-8")) if withdrawn.is_file() else None,
                        "config_present": (run_dir / "config.json").is_file(),
                        "ready_present": (run_dir / "ready.json").is_file(),
                        "result_present": (run_dir / "result.json").is_file(),
                        "controller_present": (run_dir / "controller.json").is_file(),
                        "request_present": (run_dir / "request.json").is_file(),
                    }
                    result["runs"].append(entry)
        return result

    def proxy_store_processes(self) -> list[dict[str, Any]]:
        assert self.proxy_store is not None
        matches = []
        store_text = str(self.proxy_store)
        for pid, row in _all_stat_rows().items():
            cmd = _proc_cmdline(pid)
            joined = " ".join(cmd)
            attributable = (store_text in joined) or (str(self.proxy_path) in joined)
            if attributable and ("_helper" in joined or "_supervise" in joined):
                matches.append(
                    {
                        "pid": pid,
                        "start": row["start"],
                        "ppid": row["ppid"],
                        "cmdline": cmd,
                    }
                )
        return sorted(matches, key=lambda item: (item["pid"], item["start"]))

    def _marker(self, label: str) -> str:
        return f"__HP_STARTLAYOUT_{label.upper()}_RC="

    def failed_command(self) -> str:
        assert self.proxy_path is not None
        base = shlex.join([str(self.hp_bin), *self.argsv])
        hp_token = shlex.quote(str(self.hp_bin))
        if hp_token not in base:
            raise SetupError("unexpected build_hp_command layout; cannot bind proxy socket")
        bound = base.replace(
            hp_token,
            f"HERDR_SOCKET_PATH={shlex.quote(str(self.proxy_path))} {hp_token}",
            1,
        )
        marker = self._marker("failed")
        stderr_q = shlex.quote(str(self.failed_stderr))
        status_q = shlex.quote(str(self.failed_status))
        command = (
            f"{bound} 2> {stderr_q}; rc=$?; cat {stderr_q} >&2; "
            f"printf '%s\\n' \"$rc\" > {status_q}; printf '{marker}%s__\\n' \"$rc\""
        )
        self.save("failed-hp-submitted-command.txt", command + "\n")
        return command

    def submit_failed_launch(self, origin: Origin, baseline: dict[str, Any]) -> dict[str, Any]:
        if self.proxy is None:
            raise SetupError("proxy not started")
        command = self.failed_command()
        self.submit_line(origin, command, "failed-layout")
        returned = self.wait_failed_return(origin)
        post1 = self.capture_layout_observation("failed-post1", origin, baseline)
        time.sleep(1.2)
        post2 = self.capture_layout_observation("failed-post2", origin, baseline)
        proxy_now = self.proxy.snapshot()
        self.save("proxy-final.json", json.dumps(proxy_now, indent=2, default=str) + "\n")
        # shell usability after return
        self.submit_line(origin, f"printf '%s\\n' __HP_STARTLAYOUT_SHELL_OK_{self.run_id}__", "shell-ok")
        shell_ok = self._wait_text_everywhere(origin.pane_id, f"__HP_STARTLAYOUT_SHELL_OK_{self.run_id}__", "shell-ok")
        return {
            "returned": returned,
            "post1": post1,
            "post2": post2,
            "proxy": proxy_now,
            "shell_ok": shell_ok,
        }

    def wait_failed_return(self, origin: Origin) -> dict[str, Any]:
        marker = self._marker("failed")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_pane = ""
        last_outer = ""
        while deadline.remaining() > 0:
            index += 1
            _, last_pane = self.pane_read(f"failed-wait-{index:02}-pane", origin.pane_id)
            outer_result = self.tmux_capture(f"failed-wait-{index:02}-outer", allow_failure=True)
            last_outer = outer_result.stdout.decode("utf-8", "replace")
            npane = self.normalized(last_pane)
            nouter = self.normalized(last_outer)
            m_pane = re.search(re.escape(marker) + r"(-?\d+)__", npane)
            m_outer = re.search(re.escape(marker) + r"(-?\d+)__", nouter)
            files_ready = (
                self.failed_stderr.is_file()
                and self.failed_status.is_file()
                and self.failed_status.stat().st_size > 0
            )
            if m_pane and m_outer and files_ready:
                status_text = self.failed_status.read_text(encoding="utf-8", errors="replace").strip()
                try:
                    status = int(status_text)
                except ValueError:
                    status = None
                stderr_bytes = self.failed_stderr.read_bytes()
                self.save("failed-hp.stderr", stderr_bytes)
                self.save("failed-hp.status.txt", status_text + "\n")
                result = {
                    "marker": marker,
                    "marker_rc_pane": int(m_pane.group(1)),
                    "marker_rc_outer": int(m_outer.group(1)),
                    "status": status,
                    "stderr_text": stderr_bytes.decode("utf-8", "replace"),
                    "stderr_sha256": hashlib.sha256(stderr_bytes).hexdigest(),
                    "pane_text": last_pane,
                    "outer": last_outer,
                    "time": time.time(),
                    "timeout": False,
                }
                self.save("failed-hp-return.json", json.dumps(result, indent=2, default=str) + "\n")
                return result
            deadline.sleep(0.5)
        self.save("failed-hp-timeout-pane.txt", last_pane)
        self.save("failed-hp-timeout-outer.txt", last_outer)
        raise SetupError("START-LAYOUT-ERROR failed invocation did not return with status/marker within 30s")

    def _u_present(self, observation: dict[str, Any]) -> dict[str, Any]:
        if not self.u_record:
            return {"present": False}
        u = self.u_record
        tabs = observation["public"]["tabs"]
        panes = observation["public"]["panes"]
        tab = next((t for t in tabs if t.get("tab_id") == u["tab_id"]), None)
        pane = next((p for p in panes if p.get("pane_id") == u["pane_id"]), None)
        shell_live = _live_process(u["shell_pid"], u["shell_start"])
        text = observation["public"].get("pane_text", "")
        # origin pane text isn't U; capture U read directly in callers? use stored marker
        return {
            "tab": tab,
            "pane": pane,
            "shell_live": shell_live,
            "tab_matches": bool(tab and tab.get("label") == u["label"] and tab.get("workspace_id") == u["workspace_id"]),
            "pane_matches": bool(pane and pane.get("tab_id") == u["tab_id"] and pane.get("terminal_id") == u["terminal_id"]),
        }

    def capture_layout_observation(self, label: str, origin: Origin, baseline: dict[str, Any]) -> dict[str, Any]:
        obs = self.capture_full_observation(label, origin, baseline["state"])
        # public_state pane_text is origin; separately capture U pane text for marker preservation
        u_state = None
        if self.u_record:
            _, u_text = self.pane_read(f"layout-{label}-u-pane", self.u_record["pane_id"], fmt="text")
            u_outer = self.tmux_capture(f"layout-{label}-u-outer", allow_failure=True).stdout.decode("utf-8", "replace")
            u_tab = self._tab_get(f"layout-{label}-u-tab", self.u_record["tab_id"])
            u_pane = self._pane_get(f"layout-{label}-u-pane-get", self.u_record["pane_id"])
            u_state = {
                "tab": u_tab,
                "pane": u_pane,
                "shell_live": _live_process(self.u_record["shell_pid"], self.u_record["shell_start"]),
                "marker_pane": self.u_marker in self.normalized(u_text),
                "marker_outer": self.u_marker in self.normalized(u_outer),
                "pane_text": u_text,
            }
        proxy_store = self.proxy_store_state(label)
        obs["u_state"] = u_state
        obs["proxy_store"] = proxy_store
        obs["proxy"] = self.proxy.snapshot() if self.proxy else None
        obs["baseline_tab_ids"] = [t.get("tab_id") for t in baseline["observation"]["public"]["tabs"]]
        obs["baseline_pane_ids"] = [p.get("pane_id") for p in baseline["observation"]["public"]["panes"]]
        obs["new_tabs"] = [
            t for t in obs["public"]["tabs"] if t.get("tab_id") not in set(obs["baseline_tab_ids"])
        ]
        obs["new_panes"] = [
            p for p in obs["public"]["panes"] if p.get("pane_id") not in set(obs["baseline_pane_ids"])
        ]
        self.save(
            f"layout-{label}-full-observation.json",
            json.dumps(obs, indent=2, default=str) + "\n",
        )
        return obs

    def capture_stage1_baseline(self, origin: Origin, state: dict[str, Any]) -> dict[str, Any]:
        obs = self.capture_full_observation("stage1", origin, state)
        info = {
            "state": state,
            "observation": obs,
            "origin": {
                "workspace_id": origin.workspace_id,
                "tab_id": origin.tab_id,
                "pane_id": origin.pane_id,
                "terminal_id": origin.terminal_id,
                "label": origin.label,
            },
            "u": self.u_record,
            "proxy_baseline": {
                "proxy_path": str(self.proxy_path),
                "target_path": self.socket_path,
                "proxy_store": str(self.proxy_store) if self.proxy_store else None,
            },
        }
        self.save("start-layout-error-stage1-baseline.json", json.dumps(info, indent=2, default=str) + "\n")
        self.stage1_baseline = info
        return info

    def evaluate_preservation(self, obs: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
        base_obs = baseline["observation"]
        u = obs.get("u_state") or {}
        origin = baseline["origin"]
        tabs = obs["public"]["tabs"]
        panes = obs["public"]["panes"]
        origin_tab = next((t for t in tabs if t.get("tab_id") == origin["tab_id"]), None)
        origin_pane = next((p for p in panes if p.get("pane_id") == origin["pane_id"]), None)
        a = baseline["state"]
        a_run = a["run"]
        a_tab = next((t for t in tabs if t.get("tab_id") == a_run.get("tab_id")), None)
        a_pane = next((p for p in panes if p.get("pane_id") == a_run.get("pane_id")), None)
        snap = obs["public"]["snapshot"]
        base_agents = sorted((item.get("agent_id"), item.get("pane_id"), item.get("name")) for item in base_obs["public"]["agents"])
        now_agents = sorted((item.get("agent_id"), item.get("pane_id"), item.get("name")) for item in obs["public"]["agents"])
        return {
            "origin_tab_present": origin_tab is not None and origin_tab.get("label") == origin["label"],
            "origin_pane_present": origin_pane is not None and origin_pane.get("terminal_id") == origin["terminal_id"],
            "origin_focus_retained": snap.get("focused_workspace_id") == origin["workspace_id"]
            and snap.get("focused_tab_id") == origin["tab_id"]
            and snap.get("focused_pane_id") == origin["pane_id"],
            "a_tab_present": a_tab is not None,
            "a_pane_present": a_pane is not None and a_pane.get("terminal_id") == a_run.get("terminal_id"),
            "a_child_live": obs["a_child_live"] is True,
            "a_supervisor_live": obs["a_supervisor_live"] is True,
            "a_controller_absent": obs["a_controller_present"] is False,
            "a_fixture_count": len(obs["fixture_records"]),
            "a_one_fixture_record": len(obs["fixture_records"]) == 1,
            "decoy_absent": obs["decoy_invoked"] is False,
            "sentinel_absent": obs["sentinel_exists"] is False,
            "u_tab_matches": bool(u.get("tab", {}).get("tab_id") == self.u_record["tab_id"]
                                  and u.get("tab", {}).get("label") == "User-Agents"),
            "u_pane_matches": bool(u.get("pane", {}).get("pane_id") == self.u_record["pane_id"]
                                   and u.get("pane", {}).get("terminal_id") == self.u_record["terminal_id"]),
            "u_shell_live": bool(u.get("shell_live")),
            # U is intentionally --no-focus, so its marker is preserved in its own pane
            # text while the outer viewport legitimately stays on origin O.
            "u_marker_preserved": bool(u.get("marker_pane")),
            "agents_unchanged": base_agents == now_agents,
            "new_tab_count": len(obs["new_tabs"]),
            "new_pane_count": len(obs["new_panes"]),
        }

    # ---------- owned cleanup for proxy store helper/supervisor ----------
    def _stop_exact_process(self, record: dict[str, Any], label: str, identity_check) -> dict[str, Any]:
        pid, start = record.get("pid"), record.get("start")
        if not pid or not start:
            raise SetupError(f"refusing ambiguous {label}: missing pid/start")
        if not _live_process(pid, start):
            return {"already_gone": True, "process": record}
        argv = _proc_cmdline(pid)
        if not argv or not identity_check(argv):
            raise SetupError(f"refusing {label}: command identity changed for {pid}: {argv}")
        self.save(f"cleanup-{label}-before.json", json.dumps({"process": record, "argv": argv}, indent=2) + "\n")
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = Deadline(3)
        while deadline.remaining() > 0 and _live_process(pid, start):
            deadline.sleep(0.05)
        if _live_process(pid, start):
            if _proc_cmdline(pid) != argv:
                raise SetupError(f"{label} command changed before escalation")
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            deadline = Deadline(3)
            while deadline.remaining() > 0 and _live_process(pid, start):
                deadline.sleep(0.05)
        stopped = not _live_process(pid, start)
        self.save(
            f"cleanup-{label}-after.json",
            json.dumps({"process": record, "argv": argv, "stopped": stopped}, indent=2, default=str) + "\n",
        )
        if not stopped:
            raise SetupError(f"owned {label} still active")
        return {"stopped": True, "process": record, "argv": argv}

    def _owns_helper_argv(self, argv: list[str]) -> bool:
        expected = ["_helper", str(self.proxy_path), str(self.proxy_store.parent)]
        return argv[-3:] == expected and str(self.hp_bin) in argv

    def _owns_supervisor_argv(self, argv: list[str]) -> bool:
        if "_supervise" not in argv or self.proxy_store is None:
            return False
        return any(str(self.proxy_store) in item for item in argv)

    def stop_proxy_store_resources(self) -> dict[str, Any]:
        out: dict[str, Any] = {"helper": None, "supervisors": [], "proxy_stop": None, "errors": []}
        if self.proxy is None:
            out["helper"] = {"already_gone": True, "reason": "proxy not started"}
        elif self.proxy_store is not None:
            helper = self._read_json(self.proxy_store / "helper.json")
            if not isinstance(helper, dict):
                out["helper"] = {"already_gone": True, "reason": "no proxy helper published"}
            else:
                identity = helper.get("process") or {}
                if helper.get("socket") != str(self.proxy_path):
                    out["errors"].append("proxy helper socket mismatch")
                else:
                    try:
                        out["helper"] = self._stop_exact_process(
                            identity, "proxy-helper", self._owns_helper_argv
                        )
                    except Exception as error:
                        out["errors"].append(f"proxy helper: {error}")
        # Stop exact failed-run supervisors attributable to this proxy store.
        if self.proxy_store is not None:
            for proc in self.proxy_store_processes():
                if "_supervise" not in " ".join(proc["cmdline"]):
                    continue
                try:
                    out["supervisors"].append(
                        self._stop_exact_process(proc, f"proxy-supervisor-{proc['pid']}", self._owns_supervisor_argv)
                    )
                except Exception as error:
                    out["errors"].append(f"proxy supervisor {proc['pid']}: {error}")
        if self.proxy is not None:
            try:
                out["proxy_stop"] = self.proxy.stop()
            except Exception as error:
                out["errors"].append(f"proxy stop: {error}")
        return out

    def cleanup(self) -> dict[str, Any]:
        proxy_cleanup = self.stop_proxy_store_resources()
        base = super().cleanup()
        base.setdefault("steps", {})["proxy_store"] = proxy_cleanup
        if proxy_cleanup.get("errors"):
            base.setdefault("errors", []).extend(proxy_cleanup["errors"])
            base["ok"] = False
        self.save("cleanup-with-proxy.json", json.dumps(base, indent=2, default=str) + "\n")
        return base
