#!/usr/bin/env python3
"""Real owned HELPER-RESTART-ATTACH-BUSY scenario.

An old live helper H owns an established original/client runtime. The updated
public restart starts replacement J, whose real first-pass responses are held.
An ordinary hp attach from a sibling pane in the SAME origin tab must fail busy
without taking over the existing controller. Releasing the responses lets that
same restart complete; a quiet window checks no queued attach, then an explicit
attach retry normally takes over the same original through the same supervisor.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
from types import SimpleNamespace
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tests.hp.helper_restart_dead_driver import (  # noqa: E402
    Driver as BaseDriver,
    HelperRuntime,
    atomic_json,
    fd_contains,
    find_children,
    identity,
    install_candidate,
    install_tree,
    lock_owners,
    manifest,
    process_info,
    proc_alive,
    read_json,
    socket_identity,
    socket_store,
    start_wall,
)
from tests.hp.helper_restart_state import fresh_state_capture  # noqa: E402
from tests.hp.place_a_support import Deadline, SetupError, _proc_cmdline  # noqa: E402

CONTROL_KEYS = (
    "PYTHONPATH",
    "HP_HELPER_RESTART_CAPTURE_MAP",
    "HP_HELPER_RESTART_NOT_READY_PROXY",
    "HP_HELPER_RESTART_START_GATE",
    "HP_HELPER_RESTART_STOP_GATE",
    "HP_HELPER_RESTART_UNSAFE_GATE",
)


def env_keys(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return []
    keys = []
    for item in raw.split(b"\0"):
        if b"=" in item:
            keys.append(item.split(b"=", 1)[0].decode("utf-8", "replace"))
    return sorted(set(keys))


class Driver(BaseDriver):
    def __init__(self, args: argparse.Namespace):
        super().__init__(args)
        self.branch = "attach-busy"

    def log(self, message: str) -> None:
        with open(self.capture / "driver-procedure.log", "a", encoding="utf-8") as stream:
            stream.write(f"HELPER_RESTART_ATTACH_BUSY: {time.time():.6f} {message}\n")

    def cleanup(self) -> None:
        super().cleanup()
        for role in ("RA", "C2", "K2", "BUSY"):
            if self.recorded_identities.get(role):
                self.extra_cleanup[role] = self.cleanup_exact_identity(role, self.recorded_identities.get(role))
        self.save("cleanup.json", self.extra_cleanup)

    def scan_session_herdr_processes(self) -> list[int]:
        pids = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            argv = _proc_cmdline(pid)
            if not argv:
                continue
            joined = " ".join(argv)
            if "herdr" in argv[0] or any("herdr" in value for value in argv[:2]):
                if self.primary is not None and self.primary.session_name in joined:
                    pids.append(pid)
        return sorted(set(pids))

    def scan_attach_processes(self, socket_path: str) -> list[dict[str, Any]]:
        matches = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            info = process_info(pid)
            if not info or not info["live"]:
                continue
            argv = info.get("argv") or []
            if len(argv) < 2 or Path(argv[0]).name != "hp" or argv[1:2] != ["attach"]:
                continue
            try:
                raw = Path(f"/proc/{pid}/environ").read_bytes()
            except OSError:
                continue
            values = {}
            for item in raw.split(b"\0"):
                if b"=" in item:
                    k, v = item.split(b"=", 1)
                    values[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
            if values.get("HERDR_SOCKET_PATH") == socket_path:
                matches.append({"pid": pid, "start": info["start"], "argv": argv})
        return sorted(matches, key=lambda x: x["pid"])

    def control_environment_check(self, identities: dict[str, Any], tag: str) -> dict[str, Any]:
        records = []
        for role in ("H", "J", "S", "A", "C", "K"):
            value = identities.get(role)
            if not value or not value.get("pid"):
                records.append({"role": role, "pid": None, "present": [], "available": False})
                continue
            pid = int(value["pid"])
            keys = env_keys(pid)
            records.append({"role": role, "pid": pid, "available": bool(keys),
                            "present": [key for key in CONTROL_KEYS if key in keys]})
        for pid in self.scan_session_herdr_processes():
            keys = env_keys(pid)
            records.append({"role": "herdr", "pid": pid, "available": bool(keys),
                            "present": [key for key in CONTROL_KEYS if key in keys]})
        result = {"time_ns": time.time_ns(), "keys": list(CONTROL_KEYS), "records": records,
                  "all_absent": all(not item["present"] for item in records)}
        self.save(f"control-env-{tag}.json", result)
        return result

    def start_observer(self, runtime: HelperRuntime) -> None:
        observer_dir = Path(runtime.private) / "observer"
        observer_dir.mkdir(mode=0o700, exist_ok=True)
        self.proxy_capture.mkdir(mode=0o700, exist_ok=True)
        proxy_socket = str(observer_dir / "herdr.sock")
        real_socket = Path(runtime.socket_path or "")
        if not real_socket.exists():
            raise SetupError("primary real socket unavailable before observer")
        real_client = (real_socket.with_name(real_socket.name[:-5] + "-client.sock")
                       if real_socket.name.endswith(".sock")
                       else real_socket.with_name(real_socket.name + "-client.sock"))
        client_link = observer_dir / "herdr-client.sock"
        if not real_client.exists():
            candidates = sorted(real_socket.parent.glob("*client*.sock"))
            if candidates:
                real_client = candidates[0]
        if not real_client.exists():
            raise SetupError(f"real Herdr client socket absent for observer: {real_socket}")
        client_link.symlink_to(real_client)
        proxy_script = self.repo / "tests" / "hp" / "helper_restart_not_ready_proxy.py"
        with open(self.proxy_capture / "proxy.stdout", "ab") as out, open(self.proxy_capture / "proxy.stderr", "ab") as err:
            self.proxy = subprocess.Popen(
                [sys.executable, str(proxy_script), "--real-socket", str(real_socket),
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
        self.wait_until("observer listening", ready)
        self.proxy_socket = proxy_socket

    def latest_attempt(self, store: Path) -> tuple[Path | None, dict[str, Any] | None]:
        files = sorted((store / "helper-commands").glob("*/attempt.json"))
        if not files:
            return None, None
        path = files[-1]
        return path, read_json(path)

    def run(self) -> None:
        old_source = self.repo / "tests" / "hp" / "helper_restart_old_hp"
        old_primary = self.capture / "deployment-primary"
        install_tree(old_source, old_primary)
        self.deployments = {"primary_old": manifest(old_primary),
                            "old_source_snapshot": str(old_source)}
        atomic_json(self.capture / "deployment-old.json", self.deployments)
        self.log("old deployment prepared from retained genuine old snapshot")

        primary = HelperRuntime(self.repo, self.primary_capture)
        primary.hp_bin = str(old_primary / ".local" / "bin" / "hp")
        self.primary = primary
        primary.start_server()
        origin = primary.create_origin(f"HelperRestartNotReady{self.run_id}", "Editor")
        primary.start_neovim(origin)
        self.start_observer(primary)
        primary.helper_socket_path = self.proxy_socket
        primary.store_path = socket_store(self.proxy_socket, primary.private / "runtime")
        primary_fixture = self.primary_capture / "fixture"
        primary_fixture.mkdir(exist_ok=True)
        self.export_shell(primary, origin, {
            "HERDR_SOCKET_PATH": self.proxy_socket,
            "XDG_RUNTIME_DIR": str(primary.private / "runtime"),
            "FIXTURE_RECORD_DIR": str(primary_fixture),
        }, "primary-export")
        self.launch_old(primary, origin, old_primary, primary_fixture, "primary", self.primary_capture)
        fixture_start = self.wait_fixture(primary_fixture, "primary-startup")
        self.recorded_identities["A"] = {"pid": fixture_start["startup"]["pid"],
                                         "start": fixture_start["startup"]["start"]}
        primary_ready = primary.hp_state["ready"]
        self.recorded_identities["S"] = primary_ready["supervisor"]
        self.recorded_identities["C"] = primary.hp_state["controller"]["process"]
        control_child = self.find_control_child(int(self.recorded_identities["C"]["pid"]))
        self.recorded_identities["K"] = (
            {"pid": control_child["pid"], "start": control_child["start"]} if control_child else None)

        def expected_old_helper():
            value = self.inspect_helper_state(primary, primary.store_path, f"h-wait-{time.time_ns()}", save=False)
            helper_process = (value["helper"] or {}).get("process") or {}
            argv = (value["process"] or {}).get("argv") or []
            owned = (
                value["helper_live"] and len(value["lifetime_lock"].get("held", [])) == 1
                and not value["lifetime_lock"].get("waiting") and value["fd_has_lock"]
                and value["lifetime_lock"]["held"][0]["pid"] == helper_process.get("pid")
                and len(argv) == 5 and argv[2:5] == [
                    "_helper", self.proxy_socket, str(primary.store_path.parent)]
            )
            return value if owned else None
        h_info = self.wait_until("old primary helper kernel ownership", expected_old_helper)
        h_identity = {"pid": h_info["helper"]["process"]["pid"],
                      "start": h_info["helper"]["process"]["start"]}
        self.recorded_identities["H"] = h_identity
        h_argv = h_info["process"]["argv"]
        pending_files = []
        for run_dir in sorted((primary.store_path / "runs").iterdir()):
            if not run_dir.is_dir():
                continue
            found = [name for name in ("retirement.json", "withdrawn.json", "result.json",
                                       "failure.json", "stop.json", "stop-result.json")
                     if (run_dir / name).exists()]
            if found:
                pending_files.append({"run": run_dir.name, "files": found})
        if pending_files:
            raise SetupError(f"primary established run has unexpected terminal/retirement record: {pending_files}")

        before_nonce = f"before-notready-{self.run_id}"
        before_roundtrip = self.roundtrip(primary, origin, primary_fixture, before_nonce, "roundtrip-before")
        # Managed sibling pane M in the SAME origin tab for busy/explicit attach.
        split = primary.session_command("attach-shell-split", [
            "pane", "split", origin.pane_id, "--direction", "down", "--ratio", "0.35",
            "--cwd", str(self.repo), "--no-focus",
        ], allow_failure=False)
        split_payload = json.loads(split.stdout).get("result", {})
        pane_value = split_payload.get("pane")
        l_pane_id = pane_value.get("pane_id") if isinstance(pane_value, dict) else pane_value
        if not l_pane_id:
            raise SetupError(f"attach sibling pane split returned no pane_id: {split.stdout!r}")
        l_info_payload = json.loads(primary.session_command("attach-shell-pane", ["pane", "get", l_pane_id], allow_failure=False).stdout)
        l_info = (l_info_payload.get("result", {}).get("pane") or l_info_payload.get("result") or l_info_payload)
        l_terminal = l_info.get("terminal_id")
        l_tab = {"tab_id": l_info.get("tab_id")}
        if l_info.get("tab_id") != origin.tab_id or l_info.get("workspace_id") != origin.workspace_id:
            raise SetupError("attach shell sibling pane is not in the origin tab/workspace")
        if l_pane_id == origin.pane_id or l_terminal == origin.terminal_id:
            raise SetupError("attach shell sibling did not get distinct pane/terminal identities")
        l_counter = [0]
        def l_shell_ready():
            l_counter[0] += 1
            return primary._process_info(f"l-shell-{l_counter[0]}", l_pane_id).get("shell_pid")
        l_shell_pid = self.wait_until("attach-shell shell ready", l_shell_ready)
        self.export_shell(primary, SimpleNamespace(pane_id=l_pane_id), {
            "HERDR_SOCKET_PATH": self.proxy_socket,
            "XDG_RUNTIME_DIR": str(primary.private / "runtime"),
            "FIXTURE_RECORD_DIR": str(primary_fixture),
        }, "attach-shell-export")
        primary.session_command("l-ready-text", ["pane", "send-text", l_pane_id, "echo HELPER_ATTACHBUSY_SHELL"], allow_failure=False)
        primary.session_command("l-ready-enter", ["pane", "send-keys", l_pane_id, "enter"], allow_failure=False)
        l_read = [0]
        def l_rendered():
            l_read[0] += 1
            return "HELPER_ATTACHBUSY_SHELL" in primary.pane_read(f"l-ready-read-{l_read[0]}", l_pane_id)[1]
        self.wait_until("attach-shell rendered prompt", l_rendered)
        l_shell_proc = process_info(int(l_shell_pid)) if str(l_shell_pid).isdigit() else None
        attach_shell_identity = ({"pid": int(l_shell_pid), "start": l_shell_proc["start"]} if l_shell_proc else None)
        if not attach_shell_identity:
            raise SetupError(f"attach shell process identity unavailable: {l_shell_pid}")

        # Separate ordinary tab for the restart command; it never uses the origin tab.
        create = primary.session_command("restart-shell-create", [
            "tab", "create", "--workspace", origin.workspace_id, "--cwd", str(self.repo),
            "--label", "RestartShell", "--no-focus",
        ], allow_failure=False)
        created = json.loads(create.stdout).get("result", {})
        m_tab = created["tab"]
        m_root = created["root_pane"]
        m_pane_id = m_root["pane_id"] if isinstance(m_root, dict) else m_root
        m_info = json.loads(primary.session_command("restart-shell-pane", ["pane", "get", m_pane_id], allow_failure=False).stdout)
        m_terminal = (m_info.get("result", {}).get("pane") or m_info.get("result") or m_info)["terminal_id"]
        m_counter = [0]
        def shell_ready():
            m_counter[0] += 1
            return primary._process_info(f"m-shell-{m_counter[0]}", m_pane_id).get("shell_pid")
        self.wait_until("restart-shell shell ready", shell_ready)
        primary.session_command("m-ready-text", ["pane", "send-text", m_pane_id, "echo HELPER_NOTREADY_SHELL"], allow_failure=False)
        primary.session_command("m-ready-enter", ["pane", "send-keys", m_pane_id, "enter"], allow_failure=False)
        read_counter = [0]
        def m_rendered():
            read_counter[0] += 1
            return "HELPER_NOTREADY_SHELL" in primary.pane_read(f"m-ready-read-{read_counter[0]}", m_pane_id)[1]
        self.wait_until("restart-shell rendered prompt", m_rendered)

        primary_pre = self.snapshot_processes(primary, origin, primary.hp_state, primary.store_path, "primary-pre-final")
        if not all(primary_pre[role]["live"] for role in ("helper", "supervisor", "original", "client")):
            raise SetupError("primary pre-restart preserved process set not all live")
        if not primary_pre.get("control_child"):
            raise SetupError("primary established control child missing")
        control_env_pre = self.control_environment_check(self.recorded_identities, "pre")
        preamble = {
            "time_ns": time.time_ns(),
            "h_identity": h_identity, "h_live": proc_alive(h_identity),
            "helper_inspection": h_info,
            "selected_helper_processes": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "helper_start_lock": (lock_owners(primary.store_path / "helper-start.lock")
                                  if (primary.store_path / "helper-start.lock").exists() else {"exists": False, "held": [], "waiting": []}),
            "acquisition_path": str(primary.store_path / "helper-acquisition.json"),
            "acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
            "acquisition": read_json(primary.store_path / "helper-acquisition.json"),
            "helper_record": read_json(primary.store_path / "helper.json"),
            "pending_terminal_or_retirement": pending_files,
            "run_files": {p.name: sorted(x.name for x in p.iterdir()) for p in sorted((primary.store_path / "runs").iterdir()) if p.is_dir()},
            "control_env_pre": control_env_pre,
        }
        if (not preamble["h_live"] or not h_info["helper_live"]
                or not h_info["lifetime_lock"].get("held") or preamble["acquisition"]):
            raise SetupError(f"live-helper precondition not established: {preamble}")
        self.save("not-ready-precondition.json", preamble)

        pre_state = {
            "primary_session": {"name": primary.session_name, "socket_path": primary.socket_path,
                                "session_dir": str(primary.session_dir), "tmux_socket": primary.tmux_socket,
                                "tmux_session": primary.tmux_session, "tmux_session_id": primary.tmux_session_id,
                                "tui_pane_id": primary.tui_pane_id},
            "real_socket_identity": socket_identity(primary.socket_path),
            "observer": {"socket": self.proxy_socket, "socket_identity": socket_identity(self.proxy_socket),
                         "process": self.proxy_identity,
                         "live_process": process_info(int(self.proxy_identity["pid"])),
                         "client_link": str(Path(primary.private) / "observer" / "herdr-client.sock")},
            "state_root": str(primary.store_path),
            "deployment": str(old_primary),
            "helper": h_info, "helper_argv": h_argv, "helper_start_wall": start_wall(h_identity),
            "precondition": preamble,
            "origin": {"workspace_id": origin.workspace_id, "tab_id": origin.tab_id,
                       "pane_id": origin.pane_id, "terminal_id": origin.terminal_id, "label": origin.label},
            "restart_shell": {"tab_id": m_tab["tab_id"], "pane_id": m_pane_id, "terminal_id": m_terminal},
            "attach_shell": {"tab_id": l_tab["tab_id"], "pane_id": l_pane_id, "terminal_id": l_terminal,
                             "process": attach_shell_identity},
            "run_id": primary.hp_state["run"]["id"], "run": primary.hp_state["run"],
            "run_record": primary.hp_state,
            "fixture_startup": fixture_start["startup"],
            "before_roundtrip": before_roundtrip,
            "processes": primary_pre,
            "counter": read_json(primary.store_path / "counter.json"),
            "control_env_pre": control_env_pre,
        }
        self.save("primary-pre.json", pre_state)
        self.save("primary-state-pre.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H")}))

        update_start_wall = time.time()
        update_start_ns = time.time_ns()
        install_candidate(self.repo, old_primary)
        update_end_ns = time.time_ns()
        self.deployments["primary_updated"] = manifest(old_primary)
        atomic_json(self.capture / "deployment-updated.json", self.deployments["primary_updated"])
        if not (old_primary / ".local" / "share" / "hp" / "hp_lib" / "helper.py").is_file():
            raise SetupError("updated deployment lacks helper.py")
        self.log(f"updated deployment {old_primary} start={update_start_wall} end_ns={update_end_ns}")
        self.start_watcher(primary, primary.store_path, h_identity)

        restart_stdout = self.primary_capture / "restart.stdout"
        restart_stderr = self.primary_capture / "restart.stderr"
        restart_status = self.primary_capture / "restart.status"
        for path in (restart_stdout, restart_stderr, restart_status):
            path.unlink(missing_ok=True)
        command = (f"cd {shlex.quote(str(self.repo))} && env "
                   f"XDG_RUNTIME_DIR={shlex.quote(str(primary.private / 'runtime'))} "
                   f"HERDR_SOCKET_PATH={shlex.quote(self.proxy_socket)} "
                   f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
                   f"{shlex.quote(str(old_primary / '.local' / 'bin' / 'hp'))} helper restart "
                   f"> {shlex.quote(str(restart_stdout))} 2> {shlex.quote(str(restart_stderr))} < /dev/null; "
                   f"printf '%s\\n' $? > {shlex.quote(str(restart_status))}")
        self.save("restart-command.txt", command + "\n")
        command_start_ns = time.time_ns()
        primary.session_command("restart-command-text", ["pane", "send-text", m_pane_id, command], allow_failure=False)
        primary.session_command("restart-command-enter", ["pane", "send-keys", m_pane_id, "enter"], allow_failure=False)

        def proxy_holding():
            state = read_json(self.proxy_capture / "proxy-state.json") or {}
            held_list = state.get("held_responses") or []
            active = [x for x in held_list if x.get("status") == "holding"]
            target = state.get("target_helper") or {}
            ack = state.get("subscription_acknowledged") or {}
            if (active and target.get("identity")
                    and ack.get("peer", {}).get("identity") == target.get("identity")):
                return {"state": state, "active": active, "target": target}
            return None
        first_hold = self.wait_until("real J subscription then repeatedly held pane.list response", proxy_holding)
        j_identity = first_hold["target"]["identity"]
        if not proc_alive(j_identity) or j_identity == h_identity:
            raise SetupError("replacement J identity not live/distinct during hold")
        self.recorded_identities["J"] = j_identity

        def attempt_ready():
            path, attempt = self.latest_attempt(primary.store_path)
            if not attempt:
                return None
            value = attempt.get("new") or {}
            if value.get("process") == j_identity and value.get("disposition") == "live":
                return {"path": path, "attempt": attempt}
            return None
        attempt_at_hold = self.wait_until("product attempt records actual J live identity", attempt_ready)
        ready_now = read_json(primary.store_path / "helper-ready.json")
        ready_matches = bool(ready_now and ready_now.get("process") == j_identity
                             and ready_now.get("attempt_id") == attempt_at_hold["attempt"].get("attempt_id")
                             and ready_now.get("initial_pass_completed"))
        if ready_matches:
            raise SetupError("matching replacement readiness observed while pane.list response held")
        held_snapshot = {
            "time_ns": time.time_ns(), "proxy_state": first_hold["state"],
            "held_responses": first_hold["state"].get("held_responses", []),
            "j_identity": j_identity, "j_process": process_info(int(j_identity["pid"])),
            "h_live": proc_alive(h_identity),
            "attempt_path": str(attempt_at_hold["path"]), "attempt": attempt_at_hold["attempt"],
            "attempt_process_info": process_info(int(attempt_at_hold["attempt"]["process"]["pid"])),
            "helper": self.inspect_helper_state(primary, primary.store_path, "held-helper"),
            "command_status_absent": not restart_status.exists(),
            "command_stdout": restart_stdout.read_text(errors="replace") if restart_stdout.exists() else "",
            "command_stderr": restart_stderr.read_text(errors="replace") if restart_stderr.exists() else "",
            "ready": ready_now, "ready_matches_j_attempt": ready_matches,
        }
        self.recorded_identities["RA"] = attempt_at_hold["attempt"].get("process")
        held_roundtrip = self.roundtrip(primary, origin, primary_fixture, f"held-{self.run_id}", "roundtrip-held")
        self.save("held-roundtrip.json", held_roundtrip)
        self.save("held-window.json", held_snapshot)

        # ------------------------------------------------------------------
        # Stage 4-7: ordinary launch during the held handoff, then busy evidence.
        # ------------------------------------------------------------------
        attempt_set_before = set(str(p) for p in sorted((primary.store_path / "helper-commands").glob("*/attempt.json")))

        def run_set():
            return sorted(p.name for p in (primary.store_path / "runs").iterdir() if p.is_dir())

        def topology_now(tag):
            tabs = primary.socket_call(f"{tag}-tabs", "tab.list", {"workspace_id": origin.workspace_id}, timeout=5)
            panes = primary.socket_call(f"{tag}-panes", "pane.list", {"workspace_id": origin.workspace_id}, timeout=5)
            return {"tabs": tabs.get("result", {}), "panes": panes.get("result", {})}

        def state_now(tag):
            return {
                "time_ns": time.time_ns(),
                "helper_state": self.inspect_helper_state(primary, primary.store_path, f"{tag}-helper"),
                "helper_record": read_json(primary.store_path / "helper.json"),
                "helper_ready": read_json(primary.store_path / "helper-ready.json"),
                "controller": read_json(primary.store_path / "runs" / primary.hp_state["run"]["id"] / "controller.json"),
                "acquisition": read_json(primary.store_path / "helper-acquisition.json"),
                "acquisition_exists": (primary.store_path / "helper-acquisition.json").exists(),
                "start_lock": lock_owners(primary.store_path / "helper-start.lock") if (primary.store_path / "helper-start.lock").exists() else {"exists": False, "held": [], "waiting": []},
                "counter": read_json(primary.store_path / "counter.json"),
                "runs": run_set(),
                "run_files": {p.name: sorted(x.name for x in p.iterdir()) for p in sorted((primary.store_path / "runs").iterdir()) if p.is_dir()},
                "attempt_paths": [str(p) for p in sorted((primary.store_path / "helper-commands").glob("*/attempt.json"))],
                "selected_helpers": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
                "topology": topology_now(tag),
                "attach_processes": self.scan_attach_processes(self.proxy_socket),
                "fixture_record_files": sorted(str(p.relative_to(primary_fixture)) for p in primary_fixture.rglob("*") if p.is_file()) if primary_fixture.exists() else [],
            }

        busy_baseline = state_now("busy-baseline")
        self.save("busy-baseline-state.json", busy_baseline)
        self.save("primary-state-busy-baseline.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J")}))

        busy_pidfile = self.capture / "busy.pid"
        busy_stderr = self.capture / "busy.stderr"
        busy_status = self.capture / "busy.status"
        busy_stdout = self.capture / "busy.stdout"
        for path in (busy_pidfile, busy_stderr, busy_status, busy_stdout):
            path.unlink(missing_ok=True)
        busy_wrapper = self.capture / "busy-wrapper.sh"
        busy_wrapper.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$$\" > {shlex.quote(str(busy_pidfile))}\n"
            "exec env "
            f"XDG_RUNTIME_DIR={shlex.quote(str(primary.private / 'runtime'))} "
            f"HERDR_SOCKET_PATH={shlex.quote(self.proxy_socket)} "
            f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
            f"{shlex.quote(str(old_primary / '.local' / 'bin' / 'hp'))} attach "
            f"2> {shlex.quote(str(busy_stderr))}\n", encoding="utf-8")
        busy_wrapper.chmod(0o700)
        # The wrapper uses exec, so the pidfile is the actual hp invocation PID;
        # outer shell records the exit status after foreground return.
        busy_command = (f"/bin/sh {shlex.quote(str(busy_wrapper))}; printf '%s\\n' $? > {shlex.quote(str(busy_status))}")
        self.save("busy-command.txt", busy_command + "\n")
        busy_start_ns = time.time_ns()
        primary.session_command("busy-text", ["pane", "send-text", l_pane_id, busy_command], allow_failure=False)
        primary.session_command("busy-enter", ["pane", "send-keys", l_pane_id, "enter"], allow_failure=False)

        def busy_returned():
            if busy_status.exists() and busy_status.read_text().strip():
                return busy_status.read_text().strip()
            return None
        busy_status_value = self.wait_until("ordinary launch busy return", busy_returned, timeout=8.0)
        busy_return_ns = time.time_ns()
        busy_proc_pid = int(busy_pidfile.read_text().strip()) if busy_pidfile.exists() and busy_pidfile.read_text().strip().isdigit() else None
        busy_proc = process_info(busy_proc_pid) if busy_proc_pid else None
        busy_stderr_text = busy_stderr.read_text(encoding="utf-8", errors="replace") if busy_stderr.exists() else ""
        busy_attempt_paths = [p for p in sorted((primary.store_path / "helper-commands").glob("*/attempt.json")) if str(p) not in attempt_set_before]
        if len(busy_attempt_paths) != 1:
            raise SetupError(f"expected exactly one new ordinary attempt record, got {busy_attempt_paths}")
        busy_attempt_path = busy_attempt_paths[0]
        busy_attempt = read_json(busy_attempt_path)
        info = busy_attempt_path.stat(); dinfo = busy_attempt_path.parent.stat(); cinfo = busy_attempt_path.parent.parent.stat()
        busy_attempt_stat = {
            "path": str(busy_attempt_path), "exists": True, "file_mode": oct(info.st_mode & 0o777),
            "uid": info.st_uid, "dir_mode": oct(dinfo.st_mode & 0o777), "dir_uid": dinfo.st_uid,
            "commands_mode": oct(cinfo.st_mode & 0o777), "commands_uid": cinfo.st_uid,
        }
        busy_path_disclosure = {}
        for key, value in (busy_attempt.get("paths") or {}).items():
            path = Path(value)
            try:
                stat = path.stat()
                busy_path_disclosure[key] = {"path": value, "exists": True, "is_file": path.is_file(),
                                             "mode": oct(stat.st_mode & 0o777), "uid": stat.st_uid, "size": stat.st_size}
            except OSError:
                busy_path_disclosure[key] = {"path": value, "exists": False, "is_file": False,
                                             "mode": None, "uid": None, "size": None}
        busy_after = state_now("busy-return")
        busy_after["start_time_ns"] = busy_start_ns
        busy_after["return_time_ns"] = busy_return_ns
        busy_after["status"] = busy_status_value
        busy_after["status_time_ns"] = busy_return_ns
        busy_after["stderr"] = busy_stderr_text
        busy_after["stdout_file"] = busy_stdout.read_text() if busy_stdout.exists() else ""
        busy_after["attach_pane_rendered"] = primary.pane_read("busy-attach-pane-rendered", l_pane_id)[1]
        busy_after["busy_attempt_path"] = str(busy_attempt_path)
        busy_after["busy_attempt"] = busy_attempt
        busy_after["busy_attempt_hash"] = hashlib.sha256(busy_attempt_path.read_bytes()).hexdigest()
        busy_after["busy_attempt_stat"] = busy_attempt_stat
        busy_after["busy_path_disclosure"] = busy_path_disclosure
        busy_after["busy_proc_pid"] = busy_proc_pid
        busy_after["busy_proc_info"] = busy_proc
        busy_after["busy_proc_identity"] = ({"pid": busy_proc["pid"], "start": busy_proc["start"]}
                                             if busy_proc else busy_attempt.get("process"))
        self.recorded_identities["BUSY"] = busy_attempt.get("process")
        busy_after["proxy_state"] = read_json(self.proxy_capture / "proxy-state.json")
        busy_after["proxy_release_exists"] = (self.proxy_capture / "proxy-release.json").exists()
        self.save("busy-return.json", busy_after)
        self.save("primary-state-busy-after.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J")}))
        busy_after_roundtrip = self.roundtrip(primary, origin, primary_fixture, f"after-busy-{self.run_id}", "roundtrip-after-busy")
        self.save("roundtrip-after-busy.json", busy_after_roundtrip)

        # ------------------------------------------------------------------
        # Stage 5: release real held responses, same J/RA finishes ready.
        # ------------------------------------------------------------------
        ra_pid_path = Path(self.capture / "restart-command-proc.txt")
        # RA is the shell command process currently holding the startup lock; inspect before release.
        pre_release_state = state_now("pre-release")
        pre_release_attempt = read_json(attempt_at_hold["path"])
        pre_release_hash = hashlib.sha256(attempt_at_hold["path"].read_bytes()).hexdigest() if attempt_at_hold["path"].exists() else None
        self.save("pre-release-state.json", pre_release_state)

        release = {"time_ns": time.time_ns(), "reason": "busy return and preservation captured; release real held J responses"}
        atomic_json(self.proxy_capture / "proxy-release.json", release)
        self.save("release.json", release)

        def ready_after_release():
            ready_now = read_json(primary.store_path / "helper-ready.json")
            attempt_now = read_json(attempt_at_hold["path"])
            state_now_val = self.inspect_helper_state(primary, primary.store_path, "post-release-helper", save=False)
            if (ready_now and ready_now.get("process") == j_identity
                    and ready_now.get("attempt_id") == attempt_at_hold["attempt"].get("attempt_id")
                    and ready_now.get("server") == f"{os.path.realpath(self.proxy_socket)}:{socket_identity(self.proxy_socket)['dev']}:{socket_identity(self.proxy_socket)['ino']}"
                    and ready_now.get("subscription_acknowledged") and ready_now.get("initial_pass_completed")
                    and proc_alive(j_identity) and state_now_val["helper_live"]
                    and (state_now_val["helper"] or {}).get("process") == j_identity):
                return {"ready": ready_now, "attempt": attempt_now, "helper_state": state_now_val,
                        "time_ns": time.time_ns()}
            return None
        released_ready = self.wait_until("same J becomes ready after release", ready_after_release, timeout=20.0)
        restart_done = self.wait_until(
            "restart command success after release",
            lambda: restart_status.read_text().strip() if restart_status.exists() and restart_status.read_text().strip() else None,
            timeout=20.0)
        restart_end_ns = time.time_ns()
        restart_stdout_text = restart_stdout.read_text(encoding="utf-8", errors="replace") if restart_stdout.exists() else ""
        restart_stderr_text = restart_stderr.read_text(encoding="utf-8", errors="replace") if restart_stderr.exists() else ""
        attempt_A_path = attempt_at_hold["path"]
        attempt_A_after = read_json(attempt_A_path)
        attempt_A_hash = hashlib.sha256(attempt_A_path.read_bytes()).hexdigest()
        post_release_state = state_now("post-release")
        post_release_state["ready"] = released_ready["ready"]
        post_release_state["restart_status"] = restart_done
        post_release_state["restart_stdout"] = restart_stdout_text
        post_release_state["restart_stderr"] = restart_stderr_text
        post_release_state["restart_end_ns"] = restart_end_ns
        post_release_state["attempt_path"] = str(attempt_A_path)
        post_release_state["attempt"] = attempt_A_after
        post_release_state["attempt_hash"] = attempt_A_hash
        post_release_state["attempt_hash_before_release"] = pre_release_hash
        post_release_state["proxy_state"] = read_json(self.proxy_capture / "proxy-state.json")
        self.save("post-release.json", post_release_state)
        self.save("primary-state-post-release.json", fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J", "RA")}))
        if not busy_after_roundtrip["received"]["nonce"]:
            raise SetupError("after busy A roundtrip absent")

        # ------------------------------------------------------------------
        # Stage 8: bounded quiet window, no queued/automatic launch.
        # ------------------------------------------------------------------
        quiet1 = state_now("quiet-1")
        time.sleep(1.2)
        quiet2 = state_now("quiet-2")
        quiet_roundtrip = self.roundtrip(primary, origin, primary_fixture, f"quiet-{self.run_id}", "roundtrip-quiet")
        busy_attempt_hash_after = hashlib.sha256(busy_attempt_path.read_bytes()).hexdigest()
        self.save("quiet-window.json", {
            "window_ns": quiet2["time_ns"] - quiet1["time_ns"],
            "samples": [quiet1, quiet2], "after_busy_roundtrip": quiet_roundtrip,
            "busy_attempt_hash_before": busy_attempt_hash_after,
            "busy_attempt_hash_after": busy_attempt_hash_after,
            "busy_attempt_hash_initial": busy_after["busy_attempt_hash"],
            "busy_attempt": read_json(busy_attempt_path),
            "busy_attempt_path": str(busy_attempt_path),
        })

        # ------------------------------------------------------------------
        # Stage 5: distinct explicit attach retry after handoff/release.
        # ------------------------------------------------------------------
        retry_shell_marker = f"HELPER_ATTACH_RETRY_READY_{self.run_id}"
        primary.session_command("retry-shell-ready-text", ["pane", "send-text", l_pane_id, f"echo {retry_shell_marker}"], allow_failure=False)
        primary.session_command("retry-shell-ready-enter", ["pane", "send-keys", l_pane_id, "enter"], allow_failure=False)
        retry_shell_reads = [0]
        def retry_shell_rendered():
            retry_shell_reads[0] += 1
            return retry_shell_marker in primary.pane_read(f"retry-shell-ready-read-{retry_shell_reads[0]}", l_pane_id)[1]
        self.wait_until("attach shell prompt after busy return", retry_shell_rendered)

        run_dir = primary.store_path / "runs" / primary.hp_state["run"]["id"]
        old_controller = read_json(run_dir / "controller.json")
        if not old_controller:
            raise SetupError("controller missing before explicit attach retry")
        old_controller_token = old_controller.get("token")
        old_c_identity = self.recorded_identities.get("C")
        old_k_identity = self.recorded_identities.get("K")

        retry_pidfile = self.capture / "retry.pid"
        retry_stderr = self.capture / "retry.stderr"
        for path in (retry_pidfile, retry_stderr):
            path.unlink(missing_ok=True)
        retry_wrapper = self.capture / "retry-wrapper.sh"
        retry_wrapper.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$$\" > {shlex.quote(str(retry_pidfile))}\n"
            "exec env "
            f"XDG_RUNTIME_DIR={shlex.quote(str(primary.private / 'runtime'))} "
            f"HERDR_SOCKET_PATH={shlex.quote(self.proxy_socket)} "
            f"FIXTURE_RECORD_DIR={shlex.quote(str(primary_fixture))} "
            f"{shlex.quote(str(old_primary / '.local' / 'bin' / 'hp'))} attach "
            f"2> {shlex.quote(str(retry_stderr))}\n", encoding="utf-8")
        retry_wrapper.chmod(0o700)
        retry_command = f"/bin/sh {shlex.quote(str(retry_wrapper))}"
        self.save("retry-command.txt", retry_command + "\n")
        retry_start_ns = time.time_ns()
        primary.session_command("retry-text", ["pane", "send-text", l_pane_id, retry_command], allow_failure=False)
        primary.session_command("retry-enter", ["pane", "send-keys", l_pane_id, "enter"], allow_failure=False)

        def retry_pid_ready():
            text = retry_pidfile.read_text().strip() if retry_pidfile.exists() else ""
            return int(text) if text.isdigit() else None
        retry_pid = self.wait_until("explicit attach retry pid", retry_pid_ready, timeout=10.0)
        retry_proc = process_info(retry_pid)
        retry_identity = ({"pid": retry_pid, "start": retry_proc["start"]} if retry_proc else None)
        if not retry_identity:
            raise SetupError(f"retry attach process identity unavailable for pid {retry_pid}")
        self.recorded_identities["C2"] = retry_identity

        def takeover_ready():
            controller_now = read_json(run_dir / "controller.json")
            if not controller_now:
                return None
            proc = controller_now.get("process") or {}
            if (proc.get("pid") == retry_pid and str(proc.get("start")) == str(retry_identity["start"])
                    and controller_now.get("pane_id") == l_pane_id
                    and controller_now.get("terminal_id") == l_terminal
                    and controller_now.get("token") != old_controller_token):
                child = self.find_control_child(retry_pid)
                if not child:
                    return None
                return {"controller": controller_now, "control_child": child}
            return None
        takeover = self.wait_until("explicit attach retry takeover", takeover_ready, timeout=30.0)
        new_controller = takeover["controller"]
        k2_identity = {"pid": takeover["control_child"]["pid"], "start": takeover["control_child"]["start"]}
        self.recorded_identities["K2"] = k2_identity

        def old_client_displaced():
            if old_c_identity and proc_alive(old_c_identity):
                return None
            if old_k_identity and proc_alive(old_k_identity):
                return None
            return True
        self.wait_until("old client and control displaced", old_client_displaced, timeout=30.0)

        retry_roundtrip = self.roundtrip(primary, SimpleNamespace(pane_id=l_pane_id), primary_fixture,
                                         f"retry-m-{self.run_id}", "roundtrip-retry-m")
        final_state = state_now("retry-final")
        final_ready = read_json(primary.store_path / "helper-ready.json")
        final_helper = self.inspect_helper_state(primary, primary.store_path, "final-helper")
        final_fresh_state = fresh_state_capture(
            primary.store_path, primary.hp_state["run"]["id"],
            {role: self.recorded_identities.get(role) for role in ("A", "S", "C", "K", "H", "J", "C2", "K2")})
        final_processes = {
            "public_tabs": primary.session_command("final-tabs", ["tab", "list", "--workspace", origin.workspace_id], allow_failure=False).stdout.decode(),
            "public_panes": primary.session_command("final-panes", ["pane", "list", "--workspace", origin.workspace_id], allow_failure=False).stdout.decode(),
            "public_snapshot": primary.session_command("final-snapshot", ["api", "snapshot"], allow_failure=False).stdout.decode(),
            "attach_shell_identity": attach_shell_identity,
            "attach_shell_live": bool(attach_shell_identity and proc_alive(attach_shell_identity)),
            "processes": {role: {"identity": self.recorded_identities.get(role),
                                  "live": bool(self.recorded_identities.get(role) and proc_alive(self.recorded_identities.get(role))),
                                  "process": process_info(int(self.recorded_identities[role]["pid"])) if self.recorded_identities.get(role) else None}
                          for role in ("A", "S", "C", "K", "H", "J", "C2", "K2")},
            "run_files": final_state["run_files"],
            "time_ns": time.time_ns(),
        }
        self.deployments["primary_after"] = manifest(old_primary)
        atomic_json(self.capture / "deployment-after.json", self.deployments["primary_after"])
        final = {
            "time_ns": time.time_ns(),
            "state": final_state,
            "processes": final_processes,
            "fresh_state": final_fresh_state,
            "takeover": takeover,
            "controller_before": old_controller,
            "controller_after": new_controller,
            "c_roundtrip": retry_roundtrip,
            "retry_pid": retry_pid,
            "retry_proc": process_info(retry_pid),
            "retry_start_ns": retry_start_ns,
            "retry_command": retry_command,
            "retry_identity": retry_identity,
            "retry_stderr": retry_stderr.read_text(encoding="utf-8", errors="replace") if retry_stderr.exists() else "",
            "helper": final_helper,
            "ready": final_ready,
            "helper_record": read_json(primary.store_path / "helper.json"),
            "busy_attempt_path": str(busy_attempt_path),
            "busy_attempt_hash": hashlib.sha256(busy_attempt_path.read_bytes()).hexdigest(),
            "selection": self.scan_selected_helpers(self.proxy_socket, primary.store_path.parent),
            "attach_shell_rendered": primary.pane_read("retry-final-attach-pane", l_pane_id)[1],
            "origin_rendered": primary.pane_read("retry-final-origin-pane", origin.pane_id)[1],
        }
        self.save("retry-final.json", final)
        self.save("primary-state-retry-final.json", final_fresh_state)
        self.save("retry-fixture-startup.json", self.wait_fixture(primary_fixture, "primary-startup"))
        self.save("traces.json", {
            "branch": "attach-busy",
            "attempt_A_path": str(attempt_A_path),
            "busy_attempt_path": str(busy_attempt_path),
            "attempt_A": attempt_A_after,
            "busy_attempt": busy_attempt,
            "held_window": held_snapshot,
            "busy_baseline": busy_baseline,
            "busy_after": busy_after,
            "pre_release": pre_release_state,
            "post_release": post_release_state,
            "quiet": read_json(self.capture / "quiet-window.json"),
            "retry_final": final,
            "proxy_state": read_json(self.proxy_capture / "proxy-state.json"),
        })
        self.stages.update({
            "branch": "attach-busy",
            "busy_status": busy_status_value,
            "busy_return_ns": busy_return_ns,
            "busy_attempt_path": str(busy_attempt_path),
            "restart_status": restart_done,
            "restart_end_ns": restart_end_ns,
            "same_j_ready": released_ready["time_ns"],
            "retry_pid": retry_pid,
            "retry_identity": retry_identity,
            "old_controller_token": old_controller_token,
            "new_controller_token": new_controller.get("token"),
            "attach_shell_identity": attach_shell_identity,
        })
        self.branch = "attach-busy"
        self.save("scenario.json", {
            "ok": True, "branch": "attach-busy", "run_id": self.run_id,
            "deployments": self.deployments, "stages": self.stages,
            "identities": self.recorded_identities,
        })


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
        status.update(driver.stages)
        print(f"HELPER_RESTART_ATTACH_BUSY_ERROR: {driver.error}", file=sys.stderr)
        driver.save("scenario.json", {
            "ok": False, "branch": "attach-busy", "error": driver.error, "run_id": driver.run_id,
            "deployments": driver.deployments, "stages": driver.stages,
            "identities": driver.recorded_identities,
        })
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
