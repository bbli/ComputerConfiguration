#!/usr/bin/env python3
"""Real owned HELPER-RESTART-CLEANUP-PENDING scenario.

One stable owned original-Herdr server has real retired runs at multiple
pending stages (A stop, B remove), a completed run C, a deliberately
missing-status retired run D, an active nonretired run F, and a result-only
naturally exited run G, plus an unretired run E used only for the separate
malformed-status branch.  All records originate from real hp retirement and
supervisor behavior; test-only controls only hold stop signaling or a real
pane.close request, and keep the missing/malformed statuses observable.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tests.hp.helper_restart_dead_driver import (  # noqa: E402
    Driver as BaseDriver,
    HelperRuntime,
    atomic_json,
    find_children,
    identity,
    install_candidate,
    manifest,
    process_info,
    proc_alive,
    read_json,
    socket_identity,
    socket_store,
)
from tests.hp.helper_restart_state import fresh_state_capture  # noqa: E402
from tests.hp.place_a_support import Deadline, SetupError, _live_process  # noqa: E402


def install_effective_candidate(repo: Path, destination: Path) -> None:
    (destination / ".local" / "bin").mkdir(parents=True, exist_ok=True)
    install_candidate(repo, destination)


def source_hash(root: Path) -> dict[str, Any]:
    launcher = (root / ".local" / "bin" / "hp").resolve()
    library = root / ".local" / "share" / "hp" / "hp_lib"
    digest = hashlib.sha256()
    for path in [launcher, *sorted(library.glob("*.py"))]:
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return {"launcher": str(launcher), "sha256": digest.hexdigest()}


def file_snapshot(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
        info = path.stat()
        return {"exists": True, "sha256": hashlib.sha256(raw).hexdigest(),
                "size": len(raw), "mode": oct(info.st_mode & 0o777), "uid": info.st_uid,
                "text": raw.decode("utf-8", "replace")}
    except OSError:
        return {"exists": False}


def read_json_safe(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class CleanupRuntime(HelperRuntime):
    """HelperRuntime with optional per-role capture prefix for repeated origins."""
    save_prefix: str | None = None

    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.save_prefix: str | None = None

    def save(self, name: str, data: str | bytes) -> Path:
        relative = f"{self.save_prefix}/{name}" if self.save_prefix else name
        path = self.out / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = data.encode("utf-8") if isinstance(data, str) else data
        with open(path, "xb") as stream:
            stream.write(raw)
        return path


class Driver(BaseDriver):
    def __init__(self, args: argparse.Namespace):
        super().__init__(args)
        self.branch = "cleanup-pending"
        self.proxy_capture = self.capture / "proxy-helper"
        self.roles: dict[str, dict[str, Any]] = {}
        self.meta: dict[str, Any] = {}
        self.proxy_script = self.repo / "tests" / "hp" / "helper_restart_cleanup_proxy.py"
        self.primary_deploy = self.primary_capture / "deployment-primary"
        self.secondary_deploy = self.secondary_capture / "deployment-secondary"
        self.m_shell: dict[str, Any] | None = None
        self.extra_cleanup = {}

    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HELPER_RESTART_CLEANUP_PENDING: {time.time():.6f} {message}\n")

    def cleanup(self) -> None:
        # Release all test-only holds before teardown so no supervisor/proxy waits.
        for role in ("A", "D"):
            try:
                self.release_supervisor(role, "cleanup release")
            except Exception:
                pass
        control_path = self.proxy_capture / "hold-target.json"
        control = read_json(control_path)
        if isinstance(control, dict) and isinstance(control.get("release"), str):
            rel = Path(control["release"])
            if not rel.exists():
                atomic_json(rel, {"time_ns": time.time_ns(), "reason": "cleanup release"})
        self.watcher_stop.set()
        if self.watcher_thread:
            self.watcher_thread.join(timeout=2)
        self.save("watcher.json", self.watcher_records)
        # Archive all retained state before teardown (no request/config snapshots).
        for label, runtime in (("primary", self.primary), ("secondary", self.secondary)):
            if runtime and runtime.store_path and runtime.store_path.exists():
                archive = self.capture / "state-archive" / label
                archive.mkdir(parents=True, exist_ok=True)
                for name in ("helper.json", "helper-ready.json", "counter.json",
                             "reconcile-status.json", "focus-status.json", "associations.json",
                             "origin-status.json"):
                    src = runtime.store_path / name
                    if src.is_file():
                        (archive / name).write_bytes(src.read_bytes())
                for src in sorted(runtime.store_path.rglob("attempt.json")):
                    dst = archive / "helper-commands" / src.parent.name / "attempt.json"
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(src.read_bytes())
                runs_src = runtime.store_path / "runs"
                if runs_src.is_dir():
                    for src in sorted(runs_src.glob("*/*.json")):
                        if src.name in {"request.json", "config.json"}:
                            continue
                        dst = archive / "runs" / src.parent.name / src.name
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        dst.write_bytes(src.read_bytes())
        for label, runtime in (("primary", self.primary), ("secondary", self.secondary)):
            if runtime:
                try:
                    self.extra_cleanup[label + "_runtime"] = runtime.cleanup()
                except Exception as error:
                    self.extra_cleanup[label + "_runtime_error"] = f"{type(error).__name__}: {error}"
        if self.proxy:
            self.extra_cleanup["proxy"] = self.cleanup_exact_identity("proxy", self.proxy_identity)
            try:
                self.proxy.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    self.proxy.kill(); self.proxy.wait(timeout=2)
                except Exception:
                    pass
        for role, value in sorted(self.recorded_identities.items()):
            if role == "proxy":
                continue
            self.extra_cleanup[role] = self.cleanup_exact_identity(role, value)
        if self.proxy_socket:
            observer_dir = Path(self.proxy_socket).parent
            if observer_dir.name == "cleanup-observer" and str(observer_dir).startswith("/tmp/hp-pa-"):
                if observer_dir.exists():
                    try:
                        shutil.rmtree(observer_dir)
                        self.extra_cleanup["observer_dir"] = "removed"
                    except OSError as error:
                        self.extra_cleanup["observer_dir_error"] = str(error)
                else:
                    self.extra_cleanup["observer_dir"] = "already_gone"
        self.save("cleanup.json", self.extra_cleanup)

    def start_cleanup_proxy(self, runtime: HelperRuntime) -> None:
        observer_dir = Path(runtime.private) / "cleanup-observer"
        observer_dir.mkdir(mode=0o700, exist_ok=True)
        self.proxy_capture.mkdir(mode=0o700, exist_ok=True)
        proxy_socket = str(observer_dir / "herdr.sock")
        real_socket = Path(runtime.socket_path or "")
        if not real_socket.exists():
            raise SetupError("primary real socket unavailable before proxy")
        candidates = sorted(real_socket.parent.glob("*client*.sock"))
        real_client = candidates[0] if candidates else real_socket.with_name(real_socket.name + "-client.sock")
        if not real_client.exists():
            raise SetupError(f"real Herdr client socket absent for proxy: {real_socket}")
        client_link = observer_dir / "herdr-client.sock"
        if not client_link.exists():
            client_link.symlink_to(real_client)
        with open(self.proxy_capture / "proxy.stdout", "ab") as out, \
                open(self.proxy_capture / "proxy.stderr", "ab") as err:
            self.proxy = subprocess.Popen(
                [sys.executable, str(self.proxy_script), "--real-socket", str(real_socket),
                 "--proxy-socket", proxy_socket, "--capture", str(self.proxy_capture)],
                env=runtime.clean_env, cwd=str(runtime.private), stdin=subprocess.DEVNULL,
                stdout=out, stderr=err, start_new_session=True)
        self.proxy_identity = identity(self.proxy.pid)
        self.recorded_identities["proxy"] = self.proxy_identity
        atomic_json(self.proxy_capture / "proxy-launcher.json", {
            "process": self.proxy_identity, "time_ns": time.time_ns(),
            "real_socket": str(real_socket), "real_client": str(real_client),
            "proxy_socket": proxy_socket, "client_link": str(client_link),
        })

        def ready():
            state = read_json(self.proxy_capture / "proxy-state.json")
            return (state and state.get("process") == self.proxy_identity
                    and Path(proxy_socket).exists() and state)
        self.wait_until("cleanup proxy listening", ready)
        self.proxy_socket = proxy_socket

    def wait_direct_shell(self, runtime: HelperRuntime, origin, tag: str) -> None:
        counter = [0]

        def shell_ready():
            counter[0] += 1
            return runtime._process_info(f"shell-{tag}-{counter[0]}", origin.pane_id).get("shell_pid")
        self.wait_until(f"{tag} managed shell", shell_ready)
        marker = f"HELPER_PENDING_{tag.upper()}_READY"
        runtime.submit_line(origin, f"echo {marker}", f"{tag}-ready")
        read_counter = [0]

        def rendered():
            read_counter[0] += 1
            return marker in runtime.pane_read(
                f"{tag}-ready-read-{read_counter[0]}", origin.pane_id)[1]
        self.wait_until(f"{tag} rendered shell prompt", rendered)

    def export_role_env(self, runtime: HelperRuntime, origin, role: str, fixture_dir: Path,
                        deploy_hp: Path) -> dict[str, str]:
        envs = {
            "HERDR_SOCKET_PATH": self.proxy_socket,
            "XDG_RUNTIME_DIR": str(runtime.private / "runtime"),
            "FIXTURE_RECORD_DIR": str(fixture_dir),
        }
        self.export_shell(runtime, origin, envs, f"{role}-export")
        return envs

    def wait_helper_quiescent(self, runtime: HelperRuntime, role: str, timeout: float = 120.0) -> None:
        """Wait until the live helper has no queued session-lock work before launch.

        Test-only pacing: the transparent proxy and TUI API make each helper
        reconciliation pass slow; launching a new hp while a backlog of
        workspace/tab events is still being reconciled can leave the launch's
        blocking session-lock acquisition waiting beyond its setup bound.  This
        waits for an already-observed free session.lock interval without
        changing product behavior or the role stimulus.
        """
        store = runtime.store_path
        if not store or not (store / "helper.json").is_file():
            return
        deadline = Deadline(timeout)
        free_since = None
        while deadline.remaining() > 0:
            if (store / "helper.json").is_file() and (store / "helper-ready.json").is_file():
                lock_path = store / "session.lock"
                owners = self._lock_owners(lock_path)
                if not owners.get("held") and not owners.get("waiting"):
                    if free_since is None:
                        free_since = time.monotonic()
                    elif time.monotonic() - free_since >= 0.25:
                        self.save(f"{role}-helper-quiescent.json", {
                            "role": role, "time_ns": time.time_ns(),
                            "session_lock": owners,
                            "helper": read_json(store / "helper.json"),
                        })
                        return
                else:
                    free_since = None
            deadline.sleep(0.05)
        self.save(f"{role}-helper-quiescent-timeout.json", {
            "role": role, "time_ns": time.time_ns(),
            "session_lock": self._lock_owners(store / "session.lock"),
            "helper": read_json(store / "helper.json"),
            "reason": f"timed out waiting for helper quiescence before {role} launch",
        })
        raise SetupError(f"timed out waiting for helper quiescence before {role} launch")

    def launch_role(self, runtime: HelperRuntime, role: str, workspace_label: str,
                    origin_label: str, deploy_hp: Path, use_neovim: bool = False) -> dict[str, Any]:
        if hasattr(runtime, "save_prefix"):
            runtime.save_prefix = f"roles/{role}"
        try:
            origin = runtime.create_origin(workspace_label, origin_label)
        finally:
            if hasattr(runtime, "save_prefix"):
                runtime.save_prefix = None
        if use_neovim:
            nvim_callback = runtime.start_neovim(origin)
        else:
            self.wait_direct_shell(runtime, origin, role)
            nvim_callback = None
        fixture_dir = runtime.out / f"fixture-{role}"
        fixture_dir.mkdir(exist_ok=True)
        envs = self.export_role_env(runtime, origin, role, fixture_dir, deploy_hp)
        self.wait_helper_quiescent(runtime, role)
        command = shlex.join([
            str(deploy_hp), "run", str(self.repo / "tests" / "hp" / "helper_restart_fixture.py"),
            "--record-dir", str(fixture_dir), "--label", role,
        ])
        runtime.save(f"{role}-hp-command.txt", command + "\n")
        runtime.submit_line(origin, command, f"{role}-hp")
        startup_record = self.wait_fixture(fixture_dir, f"{role}-startup")
        startup = startup_record["startup"]

        def match_run():
            runs_dir = runtime.store_path / "runs"
            if not runs_dir.is_dir():
                return None
            for run_dir in sorted(runs_dir.iterdir()):
                if not run_dir.is_dir():
                    continue
                run = read_json(run_dir / "run.json")
                ready = read_json(run_dir / "ready.json")
                controller = read_json(run_dir / "controller.json")
                if not (run and ready and controller):
                    continue
                if run.get("origin_tab_id") != origin.tab_id:
                    continue
                child = ready.get("child") or {}
                if (child.get("pid") == startup.get("pid")
                        and str(child.get("start")) == str(startup.get("start"))):
                    return {
                        "path": str(run_dir), "run_id": run_dir.name, "run": run,
                        "ready": ready, "controller": controller,
                    }
            return None
        state = self.wait_until(f"{role} hp run publication", match_run, timeout=30.0)
        meta = {
            "role": role, "origin": {
                "workspace_id": origin.workspace_id, "tab_id": origin.tab_id,
                "pane_id": origin.pane_id, "terminal_id": origin.terminal_id,
                "label": origin_label, "workspace_label": workspace_label,
            },
            "fixture_dir": str(fixture_dir), "fixture_startup": startup,
            "run_id": state["run_id"], "run_path": state["path"],
            "run": state["run"], "ready": state["ready"],
            "controller": state["controller"], "hp_command": command,
            "deploy_hp": str(deploy_hp), "envs": {k: v for k, v in envs.items()
                                                   if k != "PYTHONPATH"},
            "nvim_callback": nvim_callback,
        }
        self.roles[role] = meta
        original = state["ready"]["child"]
        supervisor = state["ready"]["supervisor"]
        client = state["controller"]["process"]
        self.recorded_identities[f"{role}:original"] = original
        self.recorded_identities[f"{role}:supervisor"] = supervisor
        self.recorded_identities[f"{role}:client"] = client
        control = self.find_control_child(int(client["pid"]))
        if control:
            self.recorded_identities[f"{role}:control"] = {
                "pid": control["pid"], "start": control["start"]}
        return meta

    def expected_primary_helper(self, runtime: HelperRuntime, label: str) -> dict[str, Any]:
        source = source_hash(self.primary_deploy)
        store = runtime.store_path
        sock_info = socket_identity(self.proxy_socket)
        server_identity = f"{os.path.realpath(self.proxy_socket)}:{sock_info['dev']}:{sock_info['ino']}"

        def check():
            value = self.inspect_helper_state(runtime, store, f"{label}-{time.time_ns()}", save=False)
            hp = (value.get("helper") or {}).get("process") or {}
            argv = (value.get("process") or {}).get("argv") or []
            ready = read_json(store / "helper-ready.json")
            owned = (
                value["helper_live"] and len(value["lifetime_lock"].get("held", [])) == 1
                and not value["lifetime_lock"].get("waiting") and value["fd_has_lock"]
                and value["lifetime_lock"]["held"][0]["pid"] == hp.get("pid")
                and len(argv) == 5 and argv[2:5] == [
                    "_helper", self.proxy_socket, str(store.parent)]
                and ready and ready.get("process") == hp
                and ready.get("server") == server_identity and ready.get("source") == source
                and ready.get("subscription_acknowledged") and ready.get("initial_pass_completed")
            )
            return value if owned else None
        return self.wait_until("primary candidate helper ownership/readiness", check, timeout=20.0)

    def role_snapshot(self, role: str, tag: str) -> dict[str, Any]:
        meta = self.roles[role]
        run_path = Path(meta["run_path"])
        return {
            "role": role, "tag": tag, "time_ns": time.time_ns(),
            "run_id": meta["run_id"], "name": meta["run"].get("name"),
            "origin": meta["origin"], "run": read_json(run_path / "run.json"),
            "ready": read_json(run_path / "ready.json"),
            "controller": read_json(run_path / "controller.json"),
            "files": sorted(p.name for p in run_path.iterdir()) if run_path.exists() else [],
            "run_files": {name: file_snapshot(run_path / name)
                          for name in ("retirement.json", "retirement-status.json",
                                       "stop.json", "stop-result.json", "result.json",
                                       "withdrawn.json", "failure.json")
                          if (run_path / name).exists()},
            "processes": {
                "original": (process_info(int(meta["ready"]["child"]["pid"]))
                             if meta["ready"].get("child") else None),
                "supervisor": (process_info(int(meta["ready"]["supervisor"]["pid"]))
                               if meta["ready"].get("supervisor") else None),
                "client": (process_info(int(meta["controller"]["process"]["pid"]))
                           if (meta.get("controller") or {}).get("process") else None),
            },
        }

    def snapshot_roles(self, roles: list[str], tag: str) -> dict[str, Any]:
        return {"tag": tag, "time_ns": time.time_ns(),
                "roles": {role: self.role_snapshot(role, tag) for role in roles}}

    def topology(self, runtime: HelperRuntime, tag: str) -> dict[str, Any]:
        return {
            "time_ns": time.time_ns(),
            "snapshot": runtime.session_command(f"{tag}-snapshot", ["api", "snapshot"], allow_failure=False).stdout.decode(),
            "sessions": runtime.sessions(f"{tag}-sessions", allow_failure=True)[0],
        }

    def native_close_origin(self, runtime: HelperRuntime, role: str) -> dict[str, Any]:
        origin = self.roles[role]["origin"]
        start_ns = time.time_ns()
        result = runtime.session_command(f"native-close-{role}", ["tab", "close", origin["tab_id"]],
                                         allow_failure=False, timeout=30.0)
        end_ns = time.time_ns()
        record = {
            "role": role, "origin_tab_id": origin["tab_id"], "start_ns": start_ns,
            "end_ns": end_ns, "status": result.returncode,
            "stdout": result.stdout.decode("utf-8", "replace"),
            "stderr": result.stderr.decode("utf-8", "replace"),
        }
        self.save(f"native-close-{role}.json", record)
        return record

    def run_path(self, role: str) -> Path:
        return Path(self.roles[role]["run_path"])

    def wait_stage(self, role: str, stage: str, complete: bool, label: str,
                   timeout: float = 20.0, require_stop_result: bool = False) -> dict[str, Any]:
        path = self.run_path(role)

        def ready():
            intent = read_json(path / "retirement.json")
            status = read_json(path / "retirement-status.json")
            stop = read_json(path / "stop-result.json")
            if not intent or not status:
                return None
            if status.get("run_id") != self.roles[role]["run_id"]:
                return None
            if status.get("stage") != stage or status.get("complete") is not complete:
                return None
            if require_stop_result and not isinstance(stop, dict):
                return None
            return {"retirement": intent, "status": status, "stop_result": stop}
        return self.wait_until(label, ready, timeout=timeout)

    def create_restart_shell(self, runtime: HelperRuntime) -> dict[str, Any]:
        workspace = self.roles["F"]["origin"]["workspace_id"]
        create = runtime.session_command("restart-shell-create", [
            "tab", "create", "--workspace", workspace, "--cwd", str(self.repo),
            "--label", "RestartShell", "--no-focus",
        ], allow_failure=False)
        created = json.loads(create.stdout).get("result", {})
        tab = created["tab"]
        root_pane = created["root_pane"]
        pane_id = root_pane["pane_id"] if isinstance(root_pane, dict) else root_pane
        info = json.loads(runtime.session_command(
            "restart-shell-pane", ["pane", "get", pane_id], allow_failure=False).stdout)
        terminal_id = (info.get("result", {}).get("pane") or info.get("result") or info)["terminal_id"]
        counter = [0]

        def shell_ready():
            counter[0] += 1
            return runtime._process_info(f"m-shell-{counter[0]}", pane_id).get("shell_pid")
        self.wait_until("restart shell ready", shell_ready)
        marker = "HELPER_PENDING_M_SHELL_READY"
        runtime.session_command("m-ready-text", ["pane", "send-text", pane_id, f"echo {marker}"],
                                allow_failure=False)
        runtime.session_command("m-ready-enter", ["pane", "send-keys", pane_id, "enter"],
                                allow_failure=False)
        read_counter = [0]

        def rendered():
            read_counter[0] += 1
            return marker in runtime.pane_read(f"m-ready-read-{read_counter[0]}", pane_id)[1]
        self.wait_until("restart shell rendered prompt", rendered)
        return {"tab_id": tab["tab_id"], "pane_id": pane_id, "terminal_id": terminal_id}

    def proxy_hold_for(self, pane_id: str) -> dict[str, Any] | None:
        state = read_json(self.proxy_capture / "proxy-state.json") or {}
        for item in state.get("holds") or []:
            if item.get("pane_id") == pane_id and item.get("status") == "holding":
                return {"hold": item, "state": state}
        return None

    def pause_supervisor(self, role: str, reason: str) -> dict[str, Any]:
        sup = self.roles[role]["ready"]["supervisor"]
        info = process_info(int(sup["pid"]))
        if not info or not info["live"] or str(info["start"]) != str(sup["start"]):
            raise SetupError(f"{role} supervisor unavailable for exact stop-body pause")
        handle = os.pidfd_open(int(sup["pid"]))
        try:
            current = process_info(int(sup["pid"]))
            if not current or str(current["start"]) != str(sup["start"]):
                raise SetupError(f"{role} supervisor identity changed while pinning")
            signal.pidfd_send_signal(handle, signal.SIGSTOP)
        finally:
            os.close(handle)

        def paused():
            now = process_info(int(sup["pid"]))
            return {"process": now} if now and now.get("state") == "T" else None
        value = self.wait_until(f"{role} supervisor stopped at real stop boundary", paused,
                                timeout=5.0)
        record = {"role": role, "supervisor": sup, "process": value["process"],
                  "reason": reason, "time_ns": time.time_ns()}
        self.save(f"pause-{role}.json", record)
        return record

    def release_supervisor(self, role: str, reason: str) -> dict[str, Any]:
        sup = self.roles[role]["ready"]["supervisor"]
        info = process_info(int(sup["pid"]))
        if not info or not info["live"] or str(info["start"]) != str(sup["start"]):
            return {"role": role, "already_gone": True, "identity": sup,
                    "reason": reason, "time_ns": time.time_ns()}
        handle = os.pidfd_open(int(sup["pid"]))
        try:
            current = process_info(int(sup["pid"]))
            if not current or str(current["start"]) != str(sup["start"]):
                return {"role": role, "identity_changed": True, "identity": sup,
                        "reason": reason, "time_ns": time.time_ns()}
            signal.pidfd_send_signal(handle, signal.SIGCONT)
        finally:
            os.close(handle)
        record = {"role": role, "supervisor": sup, "reason": reason,
                  "time_ns": time.time_ns(), "released": True}
        self.save(f"release-{role}-stop.json", record)
        return record

    def configure_proxy_hold(self, pane_id: str, release: Path, label: str) -> None:
        release.unlink(missing_ok=True)
        atomic_json(self.proxy_capture / "hold-target.json", {
            "pane_id": pane_id, "release": str(release), "label": label,
            "configured_ns": time.time_ns(),
        })
        self.save(f"hold-target-{label}.json", read_json(self.proxy_capture / "hold-target.json"))

    def run_restart_command(self, runtime: HelperRuntime, label: str, shell: dict[str, Any],
                             deploy_hp: Path, secret_sentinel: str) -> dict[str, Any]:
        wrapper = self.primary_capture / f"{label}-wrapper.sh"
        pidfile = self.primary_capture / f"{label}.pid.json"
        stdout = self.primary_capture / f"{label}.stdout"
        stderr = self.primary_capture / f"{label}.stderr"
        status = self.primary_capture / f"{label}.status"
        for p in (pidfile, stdout, stderr, status):
            p.unlink(missing_ok=True)
        runtime_dir = str(runtime.private / "runtime")
        wrapper.write_text(
            "#!/bin/sh\n"
            f"start=$(awk '{{print $22}}' /proc/$$/stat)\n"
            f"printf '{{\"pid\":%s,\"start\":\"%s\"}}\\n' \"$$\" \"$start\" > {shlex.quote(str(pidfile))}\n"
            "exec env -u PYTHONPATH "
            f"XDG_RUNTIME_DIR={shlex.quote(runtime_dir)} "
            f"HERDR_SOCKET_PATH={shlex.quote(self.proxy_socket)} "
            f"HELPER_RESTART_SECRET_SENTINEL={shlex.quote(secret_sentinel)} "
            f"{shlex.quote(str(deploy_hp))} helper restart\n", encoding="utf-8")
        wrapper.chmod(0o700)
        command = (f"cd {shlex.quote(str(self.repo))} && /bin/sh {shlex.quote(str(wrapper))} "
                   f"> {shlex.quote(str(stdout))} 2> {shlex.quote(str(stderr))} < /dev/null; "
                   f"printf '%s\\n' $? > {shlex.quote(str(status))}")
        self.save(f"{label}-command.txt", command + "\n")
        store = runtime.store_path
        attempts_before = [str(p) for p in sorted((store / "helper-commands").glob("*/attempt.json"))]
        start_ns = time.time_ns()
        runtime.session_command(f"{label}-text", ["pane", "send-text", shell["pane_id"], command],
                                allow_failure=False)
        runtime.session_command(f"{label}-enter", ["pane", "send-keys", shell["pane_id"], "enter"],
                                allow_failure=False)

        def pid_ready():
            value = read_json(pidfile)
            return value if isinstance(value, dict) and value.get("pid") and value.get("start") else None

        def status_ready():
            text = status.read_text().strip() if status.exists() else ""
            return text if text else None
        pid_identity = self.wait_until(f"{label} wrapper pid publication", pid_ready, timeout=30.0)
        status_raw = self.wait_until(f"{label} command status", status_ready, timeout=30.0)
        end_ns = time.time_ns()
        stdout_text = stdout.read_text(encoding="utf-8", errors="replace") if stdout.exists() else ""
        stderr_text = stderr.read_text(encoding="utf-8", errors="replace") if stderr.exists() else ""
        attempts_after = [str(p) for p in sorted((store / "helper-commands").glob("*/attempt.json"))]
        new_paths = [p for p in attempts_after if p not in attempts_before]
        attempt_path = Path(new_paths[-1]) if len(new_paths) == 1 else None
        attempt = read_json(attempt_path) if attempt_path else None
        attempt_bytes = attempt_path.read_text(encoding="utf-8", errors="replace") if attempt_path else ""
        attempt_stat = None
        if attempt_path and attempt_path.exists():
            info = attempt_path.stat()
            dir_info = attempt_path.parent.stat()
            commands_info = attempt_path.parent.parent.stat()
            attempt_stat = {
                "path": str(attempt_path), "exists": True,
                "file_mode": oct(info.st_mode & 0o777), "uid": info.st_uid,
                "dir_mode": oct(dir_info.st_mode & 0o777), "dir_uid": dir_info.st_uid,
                "commands_mode": oct(commands_info.st_mode & 0o777),
                "commands_uid": commands_info.st_uid,
                "size": info.st_size,
            }
        diag_paths = {}
        for key, value in ((attempt or {}).get("paths") or {}).items():
            path = Path(value)
            try:
                info = path.stat()
                diag_paths[key] = {"path": value, "exists": True, "is_file": path.is_file(),
                                   "mode": oct(info.st_mode & 0o777), "uid": info.st_uid,
                                   "size": info.st_size}
            except OSError:
                diag_paths[key] = {"path": value, "exists": False, "is_file": False,
                                   "mode": None, "uid": None, "size": None}
        return {
            "label": label, "command": command, "wrapper": str(wrapper),
            "start_ns": start_ns, "end_ns": end_ns, "elapsed_ns": end_ns - start_ns,
            "pid_identity": pid_identity, "status_raw": status_raw,
            "stdout": stdout_text, "stderr": stderr_text,
            "attempt_paths_before": attempts_before, "attempt_paths_after": attempts_after,
            "new_attempt_paths": new_paths, "attempt_path": str(attempt_path) if attempt_path else None,
            "attempt": attempt, "attempt_sha256": hashlib.sha256(
                attempt_bytes.encode()).hexdigest() if attempt_path else None,
            "attempt_bytes_length": len(attempt_bytes), "attempt_stat": attempt_stat,
            "diag_paths": diag_paths, "secret_sentinel": secret_sentinel,
            "secret_present_in_attempt": bool(attempt_path and secret_sentinel in attempt_bytes),
        }

    def wait_reconcile_after(self, store: Path, end_ns: float, label: str) -> dict[str, Any]:
        threshold = end_ns / 1_000_000_000.0

        def fresh():
            value = read_json(store / "reconcile-status.json")
            if value and value.get("ok") is True and float(value.get("time", 0)) >= threshold:
                return value
            return None
        return self.wait_until(label, fresh, timeout=60.0)

    def establish_secondary(self) -> dict[str, Any]:
        install_effective_candidate(self.repo, self.secondary_deploy)
        self.deployments["secondary_candidate"] = manifest(self.secondary_deploy)
        self.deployments["secondary_source"] = source_hash(self.secondary_deploy)
        secondary = CleanupRuntime(self.repo, self.secondary_capture)
        secondary.hp_bin = str(self.secondary_deploy / ".local" / "bin" / "hp")
        self.secondary = secondary
        secondary.start_server()
        q_origin = secondary.create_origin(f"HelperPendingCompare{self.run_id}", "Review")
        secondary.store_path = secondary._store_for_socket()
        secondary.helper_socket_path = secondary.socket_path
        self.wait_direct_shell(secondary, q_origin, "secondary")
        q_fixture = self.secondary_capture / "fixture"
        q_fixture.mkdir(exist_ok=True)
        self.export_shell(secondary, q_origin, {
            "HERDR_SOCKET_PATH": secondary.socket_path,
            "XDG_RUNTIME_DIR": str(secondary.private / "runtime"),
            "FIXTURE_RECORD_DIR": str(q_fixture),
        }, "secondary-export")
        command = shlex.join([
            secondary.hp_bin, "run", str(self.repo / "tests" / "hp" / "helper_restart_fixture.py"),
            "--record-dir", str(q_fixture), "--label", "S2",
        ])
        secondary.submit_line(q_origin, command, "secondary-hp")
        startup_record = self.wait_fixture(q_fixture, "secondary-startup")
        startup = startup_record["startup"]

        def match_run():
            runs_dir = secondary.store_path / "runs"
            if not runs_dir.is_dir():
                return None
            for run_dir in sorted(runs_dir.iterdir()):
                if not run_dir.is_dir():
                    continue
                run = read_json(run_dir / "run.json")
                ready = read_json(run_dir / "ready.json")
                controller = read_json(run_dir / "controller.json")
                if not (run and ready and controller):
                    continue
                child = ready.get("child") or {}
                if (run.get("origin_tab_id") == q_origin.tab_id and
                        child.get("pid") == startup.get("pid") and
                        str(child.get("start")) == str(startup.get("start"))):
                    return {"path": str(run_dir), "run_id": run_dir.name, "run": run,
                            "ready": ready, "controller": controller}
            return None
        q_state = self.wait_until("secondary run publication", match_run, timeout=30.0)
        source = source_hash(self.secondary_deploy)

        def expected_helper():
            value = self.inspect_helper_state(secondary, secondary.store_path,
                                              f"h2-wait-{time.time_ns()}", save=False)
            helper_process = (value.get("helper") or {}).get("process") or {}
            ready = read_json(secondary.store_path / "helper-ready.json")
            owned = (
                value["helper_live"] and len(value["lifetime_lock"].get("held", [])) == 1
                and not value["lifetime_lock"].get("waiting") and value["fd_has_lock"]
                and value["lifetime_lock"]["held"][0]["pid"] == helper_process.get("pid")
                and ready and ready.get("process") == helper_process
                and ready.get("source") == source
                and ready.get("subscription_acknowledged") and ready.get("initial_pass_completed")
            )
            return value if owned else None
        q_h = self.wait_until("secondary helper ownership/readiness", expected_helper, timeout=20.0)
        self.recorded_identities["H2"] = q_h["helper"]["process"]
        self.recorded_identities["S2:original"] = q_state["ready"]["child"]
        self.recorded_identities["S2:supervisor"] = q_state["ready"]["supervisor"]
        self.recorded_identities["S2:client"] = q_state["controller"]["process"]
        control = self.find_control_child(int(q_state["controller"]["process"]["pid"]))
        if control:
            self.recorded_identities["S2:control"] = {"pid": control["pid"], "start": control["start"]}
        self.secondary_meta = {
            "origin": {"workspace_id": q_origin.workspace_id, "tab_id": q_origin.tab_id,
                       "pane_id": q_origin.pane_id, "terminal_id": q_origin.terminal_id},
            "fixture_dir": str(q_fixture), "fixture_startup": startup,
            "run_id": q_state["run_id"], "run": q_state["run"], "ready": q_state["ready"],
            "controller": q_state["controller"], "run_path": q_state["path"],
        }
        pre = {
            "session": {"name": secondary.session_name, "socket_path": secondary.socket_path,
                        "session_dir": str(secondary.session_dir),
                        "tmux_socket": secondary.tmux_socket,
                        "tmux_session": secondary.tmux_session,
                        "tmux_session_id": secondary.tmux_session_id,
                        "tui_pane_id": secondary.tui_pane_id},
            "socket_identity": socket_identity(secondary.socket_path),
            "deployment": str(self.secondary_deploy),
            "deployment_source": source,
            "state_root": str(secondary.store_path),
            "helper": q_h, "helper_argv": q_h["process"]["argv"],
            "meta": self.secondary_meta,
            "processes": secondary_processes(self, secondary, q_origin, q_state),
            "state": fresh_state_capture(secondary.store_path, q_state["run_id"], {
                "S2_original": q_state["ready"]["child"],
                "S2_supervisor": q_state["ready"]["supervisor"],
                "S2_client": q_state["controller"]["process"],
                "H2": q_h["helper"]["process"],
            }),
            "public_snapshot": secondary.session_command(
                "secondary-pre-snapshot", ["api", "snapshot"], allow_failure=False).stdout.decode(),
        }
        self.save("secondary-pre.json", pre)
        return pre

    def secondary_post(self, tag: str) -> dict[str, Any]:
        secondary = self.secondary
        meta = self.secondary_meta
        q_origin = type("OriginView", (), meta["origin"])
        q_state = {"path": Path(meta["run_path"]), "run_id": meta["run_id"],
                   "run": meta["run"], "ready": meta["ready"],
                   "controller": meta["controller"]}
        return {
            "tag": tag, "time_ns": time.time_ns(),
            "helper": self.inspect_helper_state(secondary, secondary.store_path,
                                                f"secondary-{tag}-helper"),
            "processes": secondary_processes(self, secondary, q_origin, q_state),
            "state": fresh_state_capture(secondary.store_path, meta["run_id"], {
                "S2_original": meta["ready"]["child"],
                "S2_supervisor": meta["ready"]["supervisor"],
                "S2_client": meta["controller"]["process"],
                "H2": self.recorded_identities["H2"],
            }),
            "run_files": sorted(p.name for p in Path(meta["run_path"]).iterdir()),
            "public_snapshot": secondary.session_command(
                f"secondary-{tag}-snapshot", ["api", "snapshot"], allow_failure=False).stdout.decode(),
        }

    def run(self) -> None:
        # Install the effective candidate into owned deployment copies.
        install_effective_candidate(self.repo, self.primary_deploy)
        primary_source = source_hash(self.primary_deploy)
        repo_source = source_hash(self.repo)
        self.deployments = {
            "primary_candidate": manifest(self.primary_deploy),
            "deployment_matches_repo": primary_source["sha256"] == repo_source["sha256"],
            "primary_source": primary_source,
            "repo_source": repo_source,
        }
        atomic_json(self.capture / "deployment-primary.json", self.deployments)
        if not self.deployments["deployment_matches_repo"]:
            raise SetupError("primary deployment does not match effective candidate source")
        self.log("candidate deployments prepared")

        primary = CleanupRuntime(self.repo, self.primary_capture)
        primary.hp_bin = str(self.primary_deploy / ".local" / "bin" / "hp")
        self.primary = primary
        primary.start_server()
        self.start_cleanup_proxy(primary)
        primary.helper_socket_path = self.proxy_socket
        primary.store_path = socket_store(self.proxy_socket, primary.private / "runtime")

        # Launch seven real runs. F is the one real clean-Neovim origin/client.
        order = [
            ("A", "W_A", "A_Stop", False),
            ("B", "W_B", "B_Remove", False),
            ("C", "W_C", "C_Complete", False),
            ("D", "W_D", "D_Missing", False),
            ("E", "W_E", "E_Malformed", False),
            ("G", "W_G", "G_Result", False),
            ("F", "W_F", "F_Active", True),
        ]
        for role, workspace_label, origin_label, use_neovim in order:
            self.launch_role(primary, role, f"{workspace_label}_{self.run_id}",
                             origin_label, Path(primary.hp_bin), use_neovim=use_neovim)
        self.wait_helper_quiescent(primary, "post-roles", timeout=120.0)

        h_info = self.expected_primary_helper(primary, "h-initial")
        h_identity = {"pid": h_info["helper"]["process"]["pid"],
                      "start": h_info["helper"]["process"]["start"]}
        self.recorded_identities["H"] = h_identity
        self.h_identity = h_identity
        self.h_argv = h_info["process"]["argv"]
        self.start_watcher(primary, primary.store_path, h_identity)

        # Real clean-Neovim active F client roundtrip before any origin close.
        f_before = self.roundtrip(primary, type("OriginView", (), self.roles["F"]["origin"]),
                                   Path(self.roles["F"]["fixture_dir"]),
                                   f"before-pending-{self.run_id}", "F-roundtrip-before")
        f_client_before = self.role_snapshot("F", "pre")

        # Establish independent second owned server/helper/runtime S2.
        secondary_pre = self.establish_secondary()

        # Natural exit of G with attached client -> result.json only, no retirement.
        g_origin = self.roles["G"]["origin"]
        primary.session_command("g-natural-exit-eof", [
            "pane", "send-keys", g_origin["pane_id"], "ctrl+d"], allow_failure=False)
        g_run_path = self.run_path("G")

        def g_exit_established():
            result = read_json(g_run_path / "result.json")
            if not result:
                return None
            controller = read_json(g_run_path / "controller.json")
            if controller is not None:
                return None
            return {"result": result}
        g_exit = self.wait_until("G natural exit result-only", g_exit_established, timeout=60.0)
        time.sleep(0.5)
        g_exit_record = {
            "result": g_exit["result"],
            "files": sorted(p.name for p in g_run_path.iterdir()),
            "hashes": {p.name: file_snapshot(p) for p in sorted(g_run_path.iterdir()) if p.is_file()},
            "retirement_exists": (g_run_path / "retirement.json").exists(),
            "stop_exists": (g_run_path / "stop.json").exists(),
            "controller": read_json(g_run_path / "controller.json"),
            "snapshot": self.role_snapshot("G", "after-natural-exit"),
        }
        self.save("g-natural-exit.json", g_exit_record)

        # C: genuine complete retirement via native origin close.
        c_close = self.native_close_origin(primary, "C")
        c_complete = self.wait_stage("C", "complete", True, "C complete retirement", timeout=120.0)
        c_record = {
            "native_close": c_close, "complete": c_complete,
            "files": sorted(p.name for p in self.run_path("C").iterdir()),
            "state": fresh_state_capture(primary.store_path, self.roles["C"]["run_id"], {
                "C_original": self.roles["C"]["ready"]["child"],
                "C_supervisor": self.roles["C"]["ready"]["supervisor"],
                "H": h_identity,
            }),
        }
        self.save("c-complete.json", c_record)

        # A and D: exact supervisor process is paused at the real stop boundary,
        # then native close retires the origin.  The supervisor cannot process
        # the stop request while paused, producing a genuine stop-pending state.
        for role in ("A", "D"):
            pause = self.pause_supervisor(role, "hold stop processing before native origin close")
            close = self.native_close_origin(primary, role)
            stage = self.wait_stage(role, "stop", False, f"{role} pending stop",
                                    timeout=120.0, require_stop_result=False)
            pending = {
                "native_close": close, "stage": stage, "pause": pause,
                "snapshot": self.role_snapshot(role, f"{role}-pending-stop"),
            }
            if role == "D":
                pending["status_backup"] = file_snapshot(self.run_path(role) / "retirement-status.json")
            self.save(f"{role.lower()}-stop-pending.json", pending)

        # Restart shell M created before the pending B removal hold.
        self.m_shell = self.create_restart_shell(primary)

        # B: stop completes, real pane.close request is held by proxy -> remove pending.
        b_pane = self.roles["B"]["run"]["pane_id"]
        b_release = self.primary_capture / "release-B-close.json"
        self.configure_proxy_hold(b_pane, b_release, "B")
        b_close = self.native_close_origin(primary, "B")

        def b_remove_held():
            status = read_json(self.run_path("B") / "retirement-status.json")
            hold = self.proxy_hold_for(b_pane)
            if not (status and status.get("stage") == "remove"
                    and status.get("complete") is False and hold):
                return None
            return {"status": status, "hold": hold}
        b_pending_obs = self.wait_until("B pending remove with held real close", b_remove_held,
                                        timeout=120.0)
        b_pending = {
            "native_close": b_close, "observation": b_pending_obs,
            "retirement": read_json(self.run_path("B") / "retirement.json"),
            "stop_result": read_json(self.run_path("B") / "stop-result.json"),
            "files": sorted(p.name for p in self.run_path("B").iterdir()),
            "snapshot": self.role_snapshot("B", "B-pending-remove"),
        }
        self.save("b-remove-pending.json", b_pending)

        # While helper H is blocked on B's real pane.close request, remove D's
        # status file to obtain the disclosed missing-status pending branch.
        d_status = self.run_path("D") / "retirement-status.json"
        d_backup = file_snapshot(d_status)
        d_status.unlink()
        self.save("d-status-missing.json", {
            "backup": d_backup, "exists_after_delete": d_status.exists(),
            "deleted_ns": time.time_ns(),
            "status_bytes_note": "removed only after real stop-pending retirement",
        })
        if d_status.exists():
            raise SetupError("D status file deletion for missing-status branch failed")

        # Establish primary pre-P1 snapshot.
        primary_pre = {
            "session": {"name": primary.session_name, "socket_path": primary.socket_path,
                        "session_dir": str(primary.session_dir),
                        "tmux_socket": primary.tmux_socket,
                        "tmux_session": primary.tmux_session,
                        "tmux_session_id": primary.tmux_session_id,
                        "tui_pane_id": primary.tui_pane_id},
            "real_socket_identity": socket_identity(primary.socket_path),
            "proxy": {"socket": self.proxy_socket,
                      "socket_identity": socket_identity(self.proxy_socket),
                      "process": self.proxy_identity,
                      "live_process": process_info(int(self.proxy_identity["pid"]))},
            "state_root": str(primary.store_path),
            "state_root_stat": {"mode": oct(primary.store_path.stat().st_mode & 0o777),
                                "uid": primary.store_path.stat().st_uid},
            "deployment": str(self.primary_deploy),
            "deployments": self.deployments,
            "helper": h_info, "helper_argv": self.h_argv,
            "helper_ready": read_json(primary.store_path / "helper-ready.json"),
            "helper_record": read_json(primary.store_path / "helper.json"),
            "m_shell": self.m_shell,
            "roles": {role: {k: v for k, v in meta.items()
                             if k not in ("nvim_callback",)}
                      for role, meta in self.roles.items()},
            "f_before_roundtrip": f_before,
            "f_before_snapshot": f_client_before,
            "snapshots": self.snapshot_roles(list(self.roles), "pre-p1"),
            "topology": self.topology(primary, "pre-p1"),
            "counter": read_json(primary.store_path / "counter.json"),
            "secondary_pre": secondary_pre,
        }
        self.save("primary-pre.json", primary_pre)

        # P1: explicit restart against A(stop)/B(remove)/D(missing) pending set.
        p1 = self.run_restart_command(primary, "p1", self.m_shell, Path(primary.hp_bin),
                                      f"SECRET-SENTINEL-{self.run_id}-P1")
        # Immediate pre-release evidence: holds and missing D must still be live.
        p1["helper_immediate"] = self.inspect_helper_state(primary, primary.store_path,
                                                            "p1-immediate-helper")
        p1["helper_record_immediate"] = read_json(primary.store_path / "helper.json")
        p1["helper_ready_immediate"] = read_json(primary.store_path / "helper-ready.json")
        p1["helper_acquisition_immediate"] = read_json(primary.store_path / "helper-acquisition.json")
        p1["helper_acquisition_exists_immediate"] = (
            primary.store_path / "helper-acquisition.json").exists()
        p1["helper_start_lock_immediate"] = self._lock_owners(primary.store_path / "helper-start.lock")
        p1["selected_helpers_immediate"] = self.scan_selected_helpers(
            self.proxy_socket, primary.store_path.parent)
        p1["attempt_paths_immediate"] = [str(p) for p in sorted(
            (primary.store_path / "helper-commands").glob("*/attempt.json"))]
        p1["d_status_exists_immediate"] = d_status.exists()
        p1["b_proxy_hold_immediate"] = self.proxy_hold_for(b_pane)
        p1["b_release_exists_immediate"] = b_release.exists()
        p1["a_paused_immediate"] = process_info(int(self.roles["A"]["ready"]["supervisor"]["pid"]))
        p1["d_paused_immediate"] = process_info(int(self.roles["D"]["ready"]["supervisor"]["pid"]))
        p1["a_pause_record"] = read_json(self.capture / "pause-A.json")
        p1["d_pause_record"] = read_json(self.capture / "pause-D.json")
        p1["snapshots_immediate"] = self.snapshot_roles(list(self.roles), "p1-immediate")
        p1["topology_immediate"] = self.topology(primary, "p1-immediate")
        p1["secondary_immediate"] = self.secondary_post("p1-immediate")
        p1["g_natural_file_exists_immediate"] = (g_run_path / "result.json").exists()
        p1["g_natural_file_sha_immediate"] = file_snapshot(g_run_path / "result.json").get("sha256")
        p1["counter_immediate"] = read_json(primary.store_path / "counter.json")
        self.save("p1.json", p1)

        # Release all holds only after the completed refusal evidence is captured.
        release_meta = {"time_ns": time.time_ns(), "B_close": str(b_release)}
        for role in ("A", "D"):
            release_meta[role] = self.release_supervisor(role, "P1 refusal captured")
        atomic_json(b_release, {"time_ns": time.time_ns(), "reason": "P1 refusal captured"})
        self.save("p1-release.json", release_meta)
        reconciled = self.wait_reconcile_after(primary.store_path, p1["end_ns"], "P1 fresh reconcile")
        time.sleep(1.1)
        f_after = self.roundtrip(primary, type("OriginView", (), self.roles["F"]["origin"]),
                                 Path(self.roles["F"]["fixture_dir"]),
                                 f"after-p1-{self.run_id}", "F-roundtrip-after-p1")
        p1_window = {
            "time_ns": time.time_ns(), "release": release_meta,
            "reconcile_status": read_json(primary.store_path / "reconcile-status.json"),
            "fresh_reconcile_observed": reconciled,
            "helper": self.inspect_helper_state(primary, primary.store_path, "p1-window-helper"),
            "helper_record": read_json(primary.store_path / "helper.json"),
            "helper_ready": read_json(primary.store_path / "helper-ready.json"),
            "helper_acquisition": read_json(primary.store_path / "helper-acquisition.json"),
            "helper_acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "attempt_paths": [str(p) for p in sorted(
                (primary.store_path / "helper-commands").glob("*/attempt.json"))],
            "f_after_roundtrip": f_after,
            "snapshots": self.snapshot_roles(list(self.roles), "p1-window"),
            "topology": self.topology(primary, "p1-window"),
            "counter": read_json(primary.store_path / "counter.json"),
            "g_natural": file_snapshot(g_run_path / "result.json"),
            "secondary": self.secondary_post("p1-window"),
            "proxy_state": read_json(self.proxy_capture / "proxy-state.json"),
        }
        self.save("p1-post-window.json", p1_window)

        # P2 branch: E is retired normally to remove, its real pane.close is held,
        # then its status file is made malformed while H is blocked.
        e_pane = self.roles["E"]["run"]["pane_id"]
        e_release = self.primary_capture / "release-E-close.json"
        self.configure_proxy_hold(e_pane, e_release, "E")
        e_close = self.native_close_origin(primary, "E")

        def e_remove_held():
            status = read_json(self.run_path("E") / "retirement-status.json")
            hold = self.proxy_hold_for(e_pane)
            if not (status and status.get("stage") == "remove"
                    and status.get("complete") is False and hold):
                return None
            return {"status": status, "hold": hold}
        e_pending_obs = self.wait_until("E pending remove with held real close", e_remove_held,
                                        timeout=120.0)
        e_status_path = self.run_path("E") / "retirement-status.json"
        e_valid_backup = file_snapshot(e_status_path)
        e_status_path.write_text('{"run_id": "HELPER-PENDING-CORRUPT", "stage":', encoding="utf-8")
        e_malformed = file_snapshot(e_status_path)
        self.save("e-status-malformed.json", {
            "native_close": e_close, "pending": e_pending_obs,
            "valid_backup": e_valid_backup, "malformed": e_malformed,
            "written_ns": time.time_ns(),
        })
        p2 = self.run_restart_command(primary, "p2", self.m_shell, Path(primary.hp_bin),
                                      f"SECRET-SENTINEL-{self.run_id}-P2")
        p2["helper_immediate"] = self.inspect_helper_state(primary, primary.store_path,
                                                            "p2-immediate-helper")
        p2["helper_record_immediate"] = read_json(primary.store_path / "helper.json")
        p2["helper_ready_immediate"] = read_json(primary.store_path / "helper-ready.json")
        p2["helper_acquisition_immediate"] = read_json(primary.store_path / "helper-acquisition.json")
        p2["helper_acquisition_exists_immediate"] = (
            primary.store_path / "helper-acquisition.json").exists()
        p2["selected_helpers_immediate"] = self.scan_selected_helpers(
            self.proxy_socket, primary.store_path.parent)
        p2["attempt_paths_immediate"] = [str(p) for p in sorted(
            (primary.store_path / "helper-commands").glob("*/attempt.json"))]
        p2["e_status_malformed_immediate"] = file_snapshot(e_status_path)
        p2["e_proxy_hold_immediate"] = self.proxy_hold_for(e_pane)
        p2["e_release_exists_immediate"] = e_release.exists()
        p2["p1_attempt_sha_immediate"] = file_snapshot(Path(p1["attempt_path"])) if p1.get("attempt_path") else None
        p2["snapshots_immediate"] = self.snapshot_roles(list(self.roles), "p2-immediate")
        p2["secondary_immediate"] = self.secondary_post("p2-immediate")
        self.save("p2.json", p2)

        # Release E hold and observe independent helper progress again.
        atomic_json(e_release, {"time_ns": time.time_ns(), "reason": "P2 refusal captured"})
        p2_reconciled = self.wait_reconcile_after(primary.store_path, p2["end_ns"], "P2 fresh reconcile")
        time.sleep(0.5)
        p2_window = {
            "release": {"time_ns": time.time_ns(), "E_close": str(e_release)},
            "fresh_reconcile_observed": p2_reconciled,
            "reconcile_status": read_json(primary.store_path / "reconcile-status.json"),
            "helper": self.inspect_helper_state(primary, primary.store_path, "p2-window-helper"),
            "helper_record": read_json(primary.store_path / "helper.json"),
            "helper_ready": read_json(primary.store_path / "helper-ready.json"),
            "selected_helpers": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "attempt_paths": [str(p) for p in sorted(
                (primary.store_path / "helper-commands").glob("*/attempt.json"))],
            "snapshots": self.snapshot_roles(list(self.roles), "p2-window"),
            "secondary": self.secondary_post("p2-window"),
            "proxy_state": read_json(self.proxy_capture / "proxy-state.json"),
        }
        self.save("p2-post-window.json", p2_window)

        # Final raw state after both explicit commands and independent progress.
        self.save("scenario.json", {
            "ok": True, "run_id": self.run_id, "deployments": self.deployments,
            "identities": self.recorded_identities,
            "roles": self.roles,
            "h_identity": h_identity,
            "p1_attempt_path": p1.get("attempt_path"),
            "p2_attempt_path": p2.get("attempt_path"),
            "g_result_sha256": g_exit_record["hashes"]["result.json"]["sha256"],
            "secondary_meta": self.secondary_meta,
        })
        self.stages.update({"p1_status": p1["status_raw"], "p2_status": p2["status_raw"]})

    def _lock_owners(self, path: Path) -> dict[str, Any]:
        if not path.exists():
            return {"exists": False, "held": [], "waiting": []}
        from tests.hp.helper_restart_dead_driver import lock_owners
        return lock_owners(path)


def secondary_processes(driver: Driver, runtime: HelperRuntime, origin, state: dict[str, Any]) -> dict[str, Any]:
    ready = state["ready"]
    controller = state["controller"]
    identity_map = {
        "helper": read_json(runtime.store_path / "helper.json"),
        "supervisor": {"process": ready.get("supervisor")},
        "original": {"process": ready.get("child")},
        "client": {"process": controller.get("process")},
    }
    result = {}
    for role, value in identity_map.items():
        identity_value = (value or {}).get("process")
        info = process_info(int(identity_value["pid"])) if identity_value and identity_value.get("pid") else None
        result[role] = {
            "identity": identity_value, "process": info,
            "live": bool(info and info["live"] and info["start"] == str((identity_value or {}).get("start"))),
        }
    control = driver.find_control_child(int(controller["process"]["pid"])) if controller.get("process") else None
    result["control_child"] = control
    result["controller_record"] = controller
    run_path = Path(state["path"])
    result["run_files"] = sorted(p.name for p in run_path.iterdir()) if run_path.exists() else []
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--repository", type=Path, required=True)
    args = parser.parse_args()
    if not args.capture.is_absolute() or not args.capture.is_dir():
        parser.error("capture must be an existing absolute directory")
    if not args.repository.is_absolute() or not args.repository.is_dir():
        parser.error("repository must be an existing absolute directory")
    driver = Driver(args)
    status = {"ok": False, "error": None, "cleanup_exception": None}
    try:
        driver.run()
        status = {"ok": True, "error": None, "cleanup_exception": None, **driver.stages}
    except BaseException as error:
        driver.error = f"{type(error).__name__}: {error}"
        status["error"] = driver.error
        status.update(getattr(driver, "stages", {}))
        print(f"HELPER_RESTART_CLEANUP_PENDING_ERROR: {driver.error}", file=sys.stderr)
        try:
            driver.save("scenario.json", {
                "ok": False, "error": driver.error, "run_id": driver.run_id,
                "deployments": driver.deployments,
                "stages": driver.stages, "identities": driver.recorded_identities,
                "roles": driver.roles,
            })
        except Exception:
            pass
    finally:
        try:
            driver.cleanup()
        except BaseException as cleanup_error:
            status["cleanup_exception"] = f"{type(cleanup_error).__name__}: {cleanup_error}"
        runtime_ok = all(
            v.get("ok") is not False for k, v in driver.extra_cleanup.items()
            if k in ("primary_runtime", "secondary_runtime") and isinstance(v, dict)
        ) and not any(k.endswith("runtime_error") for k in driver.extra_cleanup)
        exact_ok = not any(
            isinstance(v, dict) and v.get("disposition") in ("still_live", "identity_changed_not_signaled")
            for v in driver.extra_cleanup.values()
        )
        status["cleanup_ok"] = runtime_ok and exact_ok
        status["cleanup"] = driver.extra_cleanup
        atomic_json(args.capture / "driver-status.json", status)
    return 0 if status.get("ok") and status.get("cleanup_exception") is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
