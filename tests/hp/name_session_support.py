"""Real two-origin support for the sequential NAME-SESSION acceptance case.

Extends the retained Herdr/Neovim/pi harness with a second origin tab and
explicit per-origin Neovim callbacks. It adds observations only; prior case
assertions and product behavior are untouched.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from tests.hp.label_support import expected_backing_label
from tests.hp.launch_repeat_support import LaunchRepeatRuntime
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _all_stat_rows,
    _json_envelope,
    _live_process,
    _pane_from,
    _process_record,
    _result,
    _snapshot_from,
    _tab_from,
    _vim_quote,
    strip_ansi,
)


class NameSessionRuntime(LaunchRepeatRuntime):
    """Two real origins and three real sequential runs in one owned server."""

    def __init__(self, repo_root: Path, capture_dir: Path):
        self.callbacks: dict[str, dict[str, Any]] = {}
        self.origins: dict[str, Origin] = {}
        self.hp_states: dict[str, dict[str, Any]] = {}
        super().__init__(repo_root, capture_dir)

    def _write_identity(self) -> None:
        super()._write_identity()
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "name_session_support.py",
            self.repo / "tests" / "hp" / "test_name_session.py",
        ):
            if path.is_file():
                extra[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True
            ).strip()
        except Exception:
            head = None
        (self.out / "name-session-source-identity.json").write_text(
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "name_session_files_sha256": extra,
                    "scenario": "NAME-SESSION",
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def assert_fresh_no_hp(self) -> dict[str, Any]:
        """Assert fresh private state and no live hp-N public agent before launches."""
        assert self.socket_path is not None
        self.store_path = self._store_for_socket()
        state_absent = not self.store_path.exists()
        if not state_absent:
            raise SetupError(f"fresh private hp state unexpectedly exists: {self.store_path}")
        payload = self.socket_call(
            "fresh-agent-list-before-launch", "agent.list", {}
        )
        agents = _result(payload).get("agents", [])
        live_hp = [
            agent
            for agent in agents
            if re.fullmatch(r"hp-[0-9]+", str(agent.get("name") or ""))
        ]
        result = {
            "store_absent": state_absent,
            "private_store": str(self.store_path),
            "live_hp_agents": live_hp,
            "agent_list_count": len(agents),
        }
        self.save(
            "fresh-before-launch.json", json.dumps(result, indent=2) + "\n"
        )
        if live_hp:
            raise SetupError(f"fresh session unexpectedly has hp-named agents: {live_hp}")
        self.log(
            f"fresh pre-launch store_absent={state_absent} live_hp={len(live_hp)}"
        )
        return result

    def create_second_origin(self, workspace_id: str, label: str) -> Origin:
        created = self.session_command(
            "origin-b-create",
            [
                "tab",
                "create",
                "--workspace",
                workspace_id,
                "--cwd",
                str(self.repo),
                "--label",
                label,
                "--focus",
            ],
            allow_failure=False,
        )
        body = _result(_json_envelope(created.stdout))
        tab = body.get("tab")
        root = body.get("root_pane")
        if isinstance(root, dict):
            pane_id = root.get("pane_id")
        elif isinstance(root, str):
            pane_id = root
        else:
            pane_id = None
        if not isinstance(tab, dict) or not tab.get("tab_id") or not pane_id:
            raise SetupError(
                f"origin B tab create response missing tab/root pane: {created.stdout!r}"
            )
        tab_id = tab["tab_id"]
        tab_info = _tab_from(
            _json_envelope(
                self.session_command(
                    "origin-b-tab-get", ["tab", "get", tab_id], allow_failure=False
                ).stdout
            )
        )
        pane_info = _pane_from(
            _json_envelope(
                self.session_command(
                    "origin-b-pane-get", ["pane", "get", pane_id], allow_failure=False
                ).stdout
            )
        )
        snap = _snapshot_from(
            _json_envelope(
                self.session_command(
                    "origin-b-baseline-snapshot", ["api", "snapshot"], allow_failure=False
                ).stdout
            )
        )
        if (
            tab_info.get("label") != label
            or tab_info.get("tab_id") != tab_id
            or tab_info.get("workspace_id") != workspace_id
            or pane_info.get("pane_id") != pane_id
            or pane_info.get("workspace_id") != workspace_id
            or pane_info.get("tab_id") != tab_id
        ):
            raise SetupError("fresh origin B tab/pane read-back does not match created identities")
        if (
            snap.get("focused_workspace_id") != workspace_id
            or snap.get("focused_tab_id") != tab_id
            or snap.get("focused_pane_id") != pane_id
        ):
            raise SetupError("origin B setup did not focus the created workspace/tab/pane")
        origin = Origin(
            workspace_id=workspace_id,
            workspace_label="",
            tab_id=tab_id,
            label=label,
            pane_id=pane_id,
            terminal_id=pane_info["terminal_id"],
        )
        self.origins["b"] = origin
        self.origin = origin
        self.session_command(
            "origin-b-tab-list",
            ["tab", "list", "--workspace", workspace_id],
            allow_failure=False,
        )
        self.pane_read("origin-b-pane-baseline", pane_id)
        self.tmux_capture("origin-b-created-outer", allow_failure=True)
        self.tmux_capture("origin-b-created-outer", color=True, allow_failure=True)
        self.log(
            f"origin B workspace={workspace_id} tab={tab_id} pane={pane_id} "
            f"terminal={origin.terminal_id} label={label}"
        )
        return origin

    def _write_nvim_capture_script_tag(self, tag: str) -> Path:
        output = (self.out / f"nvim-term-enter-{tag}.jsonl").as_posix()
        script = self.private / f"nvim-place-a-capture-{tag}.vim"
        content = (
            "let &shell='/bin/sh'\n"
            "function! HpPlaceACaptureTermEnter() abort\n"
            "  let l:channel = getbufvar(bufnr('%'), '&channel')\n"
            "  if empty(l:channel) || l:channel <= 0\n"
            "    let l:channel = get(b:, 'terminal_job_id', 0)\n"
            "  endif\n"
            "  let l:pid = jobpid(l:channel)\n"
            "  if empty(l:pid) || l:pid <= 0\n"
            "    let l:pid = get(b:, 'terminal_job_pid', 0)\n"
            "  endif\n"
            "  let l:data = {'nvim_pid': getpid(), 'buffer': bufnr('%'), "
            "'channel': l:channel, 'job_pid': l:pid, 'mode': mode(1), "
            "'terminal_job_id': get(b:, 'terminal_job_id', v:null), "
            "'terminal_job_pid': get(b:, 'terminal_job_pid', v:null)}\n"
            f"  call writefile([json_encode(l:data)], '{_vim_quote(output)}', 'a')\n"
            "endfunction\n"
            "autocmd TermEnter * call HpPlaceACaptureTermEnter()\n"
        )
        with open(script, "x", encoding="utf-8") as stream:
            stream.write(content)
        script.chmod(0o600)
        self.save(f"nvim-capture-script-{tag}.vim", content)
        return script

    def start_neovim_tagged(self, origin: Origin, tag: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            info = self._process_info(f"{tag}-origin-shell-info-{index:02}", origin.pane_id)
            if info.get("shell_pid") and info.get("foreground_processes"):
                break
            deadline.sleep(0.5)
        else:
            raise SetupError(f"{tag}: origin managed shell did not present a foreground process")
        script = self._write_nvim_capture_script_tag(tag)
        argv = [
            self.nvim_bin,
            "--clean",
            "--cmd",
            f"source {script.as_posix()}",
            "-c",
            "terminal",
            "-c",
            "startinsert",
        ]
        import shlex

        command = shlex.join(argv)
        self.save(f"{tag}-neovim-launch-command.txt", command + "\n")
        # The real outer tmux viewport renders only the focused tab. Select
        # this owned origin before launching its Neovim so the rendered
        # terminal-mode witness is causally the origin being established.
        self.session_command(
            f"{tag}-origin-focus-before-nvim",
            ["tab", "focus", origin.tab_id],
            allow_failure=False,
        )
        self.session_command(f"{tag}-origin-nvim-run", ["pane", "run", origin.pane_id, command], allow_failure=False)
        callback_path = self.out / f"nvim-term-enter-{tag}.jsonl"
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        callback = None
        pane_text = ""
        outer_text = ""
        while deadline.remaining() > 0:
            index += 1
            info = self._process_info(f"{tag}-origin-nvim-process-{index:02}", origin.pane_id)
            try:
                lines = callback_path.read_text(encoding="utf-8").splitlines()
                for line in reversed(lines):
                    parsed = json.loads(line)
                    if isinstance(parsed, dict) and parsed.get("nvim_pid") and parsed.get("job_pid"):
                        callback = parsed
                        break
            except (OSError, ValueError):
                callback = None
            _, pane_text = self.pane_read(f"{tag}-origin-nvim-pane-{index:02}", origin.pane_id)
            outer = self.tmux_capture(f"{tag}-origin-nvim-outer-{index:02}", allow_failure=True)
            outer_text = strip_ansi(outer.stdout)
            foreground = info.get("foreground_processes", [])
            fg_match = any(
                process.get("pid") == (callback or {}).get("nvim_pid")
                or "nvim" in str(process.get("name", "")).lower()
                or any("nvim" in part for part in (process.get("argv") or []))
                for process in foreground
            )
            if (
                callback
                and "t" in str(callback.get("mode", ""))
                and "TERMINAL" in pane_text
                and "TERMINAL" in outer_text
                and fg_match
            ):
                self.save(
                    f"{tag}-nvim-term-enter.selected.json",
                    json.dumps(callback, indent=2) + "\n",
                )
                self.save(f"{tag}-origin-nvim-mode-before.txt", pane_text)
                self.log(
                    f"{tag} neovim terminal-mode nvim_pid={callback['nvim_pid']} "
                    f"job_pid={callback['job_pid']} channel={callback.get('channel')} "
                    f"mode={callback.get('mode')!r}"
                )
                break
            deadline.sleep(0.5)
        else:
            self.save(f"{tag}-origin-nvim-mode-timeout.txt", pane_text)
            self.save(f"{tag}-origin-nvim-outer-timeout.txt", outer_text)
            raise SetupError(f"{tag}: real clean Neovim input-active terminal was not established/rendered")
        self.tmux_capture(f"{tag}-origin-nvim-baseline-outer", allow_failure=False)
        self.tmux_capture(f"{tag}-origin-nvim-baseline-outer", color=True, allow_failure=False)
        self.pane_read(f"{tag}-origin-nvim-baseline-pane", origin.pane_id)
        self.callbacks[tag] = callback
        if tag == "a":
            self.callback = callback
        return callback

    def capture_origins_summary(self, origin_a: Origin, origin_b: Origin) -> dict[str, Any]:
        W = origin_a.workspace_id
        tab_a = _tab_from(
            _json_envelope(
                self.session_command("origins-a-tab", ["tab", "get", origin_a.tab_id], allow_failure=False).stdout
            )
        )
        tab_b = _tab_from(
            _json_envelope(
                self.session_command("origins-b-tab", ["tab", "get", origin_b.tab_id], allow_failure=False).stdout
            )
        )
        pane_a = _pane_from(
            _json_envelope(
                self.session_command("origins-a-pane", ["pane", "get", origin_a.pane_id], allow_failure=False).stdout
            )
        )
        pane_b = _pane_from(
            _json_envelope(
                self.session_command("origins-b-pane", ["pane", "get", origin_b.pane_id], allow_failure=False).stdout
            )
        )
        tabs = _result(
            _json_envelope(
                self.session_command("origins-tabs", ["tab", "list", "--workspace", W], allow_failure=False).stdout
            )
        ).get("tabs", [])
        summary = {
            "workspace_id": W,
            "origin_a": {
                "tab_id": origin_a.tab_id,
                "pane_id": origin_a.pane_id,
                "terminal_id": origin_a.terminal_id,
                "label": origin_a.label,
                "tab": tab_a,
                "pane": pane_a,
                "callback": self.callbacks.get("a"),
            },
            "origin_b": {
                "tab_id": origin_b.tab_id,
                "pane_id": origin_b.pane_id,
                "terminal_id": origin_b.terminal_id,
                "label": origin_b.label,
                "tab": tab_b,
                "pane": pane_b,
                "callback": self.callbacks.get("b"),
            },
            "tabs": tabs,
        }
        self.save("origins-summary.json", json.dumps(summary, indent=2, default=str) + "\n")
        return summary

    def submit_hp_to(self, origin: Origin, phase: str) -> str:
        command = self.build_hp_command()
        self.save(f"{phase}-submitted-command.txt", command + "\n")
        self.log(
            f"{phase} submit candidate command through origin={origin.tab_id}/{origin.pane_id} command={command}"
        )
        self.session_command(
            f"{phase}-submit-hp-text",
            ["pane", "send-text", origin.pane_id, command],
            allow_failure=False,
        )
        self.log(f"{phase} submit-hp-text disposition status=ok")
        self.session_command(
            f"{phase}-submit-hp-enter",
            ["pane", "send-keys", origin.pane_id, "enter"],
            allow_failure=False,
        )
        self.log(f"{phase} submit-hp-enter disposition status=ok")
        return command

    def detach_first_client(self, origin: Origin, first_state: dict[str, Any]) -> dict[str, Any]:
        # Reused detach-readiness checks require the outer viewport to show
        # the origin being prepared. With two origins, select origin A first
        # so its local shell marker is observable in that same outer view.
        self.session_command(
            "origin-focus-before-detach",
            ["tab", "focus", origin.tab_id],
            allow_failure=False,
        )
        return LaunchRepeatRuntime.detach_first_client(self, origin, first_state)

    def wait_new_run_state(
        self, origin: Origin, phase: str, excluded_run_ids: set[str]
    ) -> dict[str, Any]:
        assert self.store_path is not None
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            runs = self._runs()
            matching = [
                entry
                for entry in runs
                if isinstance(entry["run"], dict)
                and entry["run"].get("id") not in excluded_run_ids
                and entry["run"].get("origin_tab_id") == origin.tab_id
            ]
            others = [
                entry
                for entry in runs
                if isinstance(entry["run"], dict)
                and entry["run"].get("id") not in excluded_run_ids
                and entry["run"].get("origin_tab_id") != origin.tab_id
            ]
            self.log(
                f"{phase}-wait index={index} runs={len(runs)} matching={len(matching)} "
                f"other_origin={len(others)} ready={sum(bool(r['ready']) for r in matching)} "
                f"controller={sum(bool(r['controller']) for r in matching)}"
            )
            if others or len(matching) > 1:
                self.archive_hp_state(f"{phase}-ambiguous-runs")
                self.save(
                    f"{phase}-ambiguous-runs.json",
                    json.dumps(runs, indent=2, default=str) + "\n",
                )
                raise SetupError(f"{phase}: launch produced ambiguous/unexpected new run directories")
            if matching:
                state = matching[0]
                run, config, ready, controller = (
                    state["run"],
                    state["config"],
                    state["ready"],
                    state["controller"],
                )
                path = state["path"]
                if controller is None and any(
                    item.is_file()
                    for item in (path / "result.json", path / "failure.json", path / "withdrawn.json")
                ):
                    self.archive_hp_state(f"{phase}-early-failure")
                    self.copy_hp_stderr(f"{phase}-early-failure")
                    details = {
                        "result": self._read_json(path / "result.json"),
                        "failure": self._read_json(path / "failure.json"),
                        "withdrawn": self._read_json(path / "withdrawn.json"),
                    }
                    self.save(
                        f"{phase}-early-failure-details.json",
                        json.dumps(details, indent=2, default=str) + "\n",
                    )
                    raise SetupError(
                        f"{phase}: hp launch ended before controller establishment: "
                        + json.dumps(details, default=str)
                    )
                if (
                    isinstance(run, dict)
                    and isinstance(config, dict)
                    and isinstance(ready, dict)
                    and isinstance(controller, dict)
                    and run.get("id")
                    and run.get("id") == config.get("id") == ready.get("run_id")
                    and run.get("origin_tab_id") == origin.tab_id
                    and _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"])
                    and _live_process(ready["child"]["pid"], ready["child"]["start"])
                    and _live_process(controller["process"]["pid"], controller["process"]["start"])
                ):
                    self.hp_states[phase] = state
                    self.archive_hp_state(f"{phase}-established")
                    self.copy_hp_stderr(phase)
                    self.save(
                        f"{phase}-hp-wait-established.json",
                        json.dumps({"index": index, "run": run}, indent=2) + "\n",
                    )
                    return state
            deadline.sleep(0.5)
        self.archive_hp_state(f"{phase}-timeout")
        self.copy_hp_stderr(f"{phase}-timeout")
        self.session_command(
            f"{phase}-timeout-origin-pane",
            ["pane", "read", origin.pane_id, "--source", "visible", "--format", "text"],
            allow_failure=True,
        )
        self.tmux_capture(f"{phase}-timeout-outer", allow_failure=True)
        raise SetupError(f"{phase}: hp run/config/ready/controller state did not establish within 30s")

    def collect_lineage_for(
        self, origin: Origin, state: dict[str, Any], phase: str, callback: dict[str, Any]
    ) -> dict[str, Any]:
        self.origin = origin
        self.callback = callback
        return LaunchRepeatRuntime.collect_lineage(
            self, state, phase, require_controller=True
        )

    @staticmethod
    def _public_agent(bodies: dict[str, Any], target_pane: str) -> dict[str, Any] | None:
        agent_get = bodies.get("agent_get")
        if isinstance(agent_get, dict) and agent_get.get("pane_id") == target_pane:
            return agent_get
        for agent in bodies.get("agent_list", []):
            if isinstance(agent, dict) and agent.get("pane_id") == target_pane:
                return agent
        return None

    def _sample_public_map(
        self,
        origin: Origin,
        state: dict[str, Any],
        phase: str,
        index: int,
    ) -> dict[str, Any]:
        run = state["run"]
        P, T, W = run["pane_id"], run["tab_id"], origin.workspace_id
        label = f"{phase}-public-{index:02}"
        list_payload = self.socket_call(f"{label}-agent-list", "agent.list", {})
        try:
            get_payload = self.socket_call(
                f"{label}-agent-get", "agent.get", {"target": P}
            )
            agent_get = _result(get_payload).get("agent")
        except SetupError as error:
            # A not-yet-presented live agent may briefly make agent.get fail;
            # retain the response and continue bounded presentation polling.
            self.log(f"{phase} public poll={index} agent.get transient: {error}")
            agent_get = None
        pane_payload = self.socket_call(
            f"{label}-pane-get", "pane.get", {"pane_id": P}
        )
        tab_payload = self.socket_call(
            f"{label}-tab-get", "tab.get", {"tab_id": T}
        )
        origin_tab_payload = self.socket_call(
            f"{label}-origin-tab-get", "tab.get", {"tab_id": origin.tab_id}
        )
        tabs_payload = self.socket_call(
            f"{label}-tab-list", "tab.list", {"workspace_id": W}
        )
        panes_payload = self.socket_call(
            f"{label}-pane-list", "pane.list", {"workspace_id": W}
        )
        snapshot_payload = self.socket_call(
            f"{label}-snapshot", "session.snapshot", {}
        )
        workspace_payload = self.socket_call(
            f"{label}-workspace-get", "workspace.get", {"workspace_id": W}
        )
        process_info = self._process_info(f"{label}-process", P)
        read_response, text = self.pane_read(f"{label}-pane-text", P)
        sample = {
            "index": index,
            "phase": phase,
            "run_id": run["id"],
            "pane_id": P,
            "tab_id": T,
            "workspace_id": W,
            "terminal_id": run.get("terminal_id"),
            "agent_list": _result(list_payload).get("agents", []),
            "agent_get": agent_get,
            "pane": _pane_from(pane_payload),
            "backing_tab": _tab_from(tab_payload),
            "origin_tab": _tab_from(origin_tab_payload),
            "tabs": _result(tabs_payload).get("tabs", []),
            "panes": _result(panes_payload).get("panes", []),
            "snapshot": _snapshot_from(snapshot_payload),
            "workspace": _result(workspace_payload).get("workspace"),
            "process_info": process_info,
            "pane_text": text,
            "pane_read": read_response,
            "native_ui": self._native_ui(text),
        }
        self.log(
            f"{phase} public poll={index} pane={P} tab={T} "
            f"agent_get_name={(agent_get or {}).get('name')!r} "
            f"pane_label={(sample['pane'] or {}).get('label')!r} "
            f"native_ui={sample['native_ui']}"
        )
        return sample

    def _public_match(
        self,
        sample: dict[str, Any],
        origin: Origin,
        state: dict[str, Any],
        expected: str,
    ) -> dict[str, Any]:
        run = state["run"]
        ready = state["ready"]
        P, T = run["pane_id"], run["tab_id"]
        W = origin.workspace_id
        agent_get = sample.get("agent_get") if isinstance(sample.get("agent_get"), dict) else {}
        list_entry = next(
            (
                agent
                for agent in sample.get("agent_list", [])
                if isinstance(agent, dict) and agent.get("pane_id") == P
            ),
            None,
        )
        pane = sample.get("pane") if isinstance(sample.get("pane"), dict) else {}
        tab = sample.get("backing_tab") if isinstance(sample.get("backing_tab"), dict) else {}
        origin_tab = sample.get("origin_tab") if isinstance(sample.get("origin_tab"), dict) else {}
        tabs = sample.get("tabs", [])
        panes = sample.get("panes", [])
        tab_match = next((item for item in tabs if item.get("tab_id") == T), None)
        origin_tab_match = next(
            (item for item in tabs if item.get("tab_id") == origin.tab_id), None
        )
        pane_tab_members = [item.get("pane_id") for item in panes if item.get("tab_id") == T]
        checks = {
            "agent_list_entry_present": bool(list_entry),
            "agent_list_name_matches": bool(list_entry and list_entry.get("name") == expected),
            "agent_list_pane_matches": bool(list_entry and list_entry.get("pane_id") == P),
            "agent_list_terminal_matches": bool(
                list_entry and list_entry.get("terminal_id") == run.get("terminal_id")
            ),
            "agent_list_tab_matches": bool(list_entry and list_entry.get("tab_id") == T),
            "agent_list_workspace_matches": bool(list_entry and list_entry.get("workspace_id") == W),
            "agent_get_present": bool(agent_get),
            "agent_get_name_matches": agent_get.get("name") == expected,
            "agent_get_pane_matches": agent_get.get("pane_id") == P,
            "agent_get_terminal_matches": agent_get.get("terminal_id") == run.get("terminal_id"),
            "agent_get_tab_matches": agent_get.get("tab_id") == T,
            "agent_get_workspace_matches": agent_get.get("workspace_id") == W,
            "pane_get_present": bool(pane),
            "pane_label_matches": pane.get("label") == expected,
            "pane_id_matches": pane.get("pane_id") == P,
            "pane_terminal_matches": pane.get("terminal_id") == run.get("terminal_id"),
            "pane_tab_matches": pane.get("tab_id") == T,
            "pane_workspace_matches": pane.get("workspace_id") == W,
            "backing_tab_label_matches": tab.get("label") == expected_backing_label(origin.label),
            "backing_tab_identity_matches": tab.get("tab_id") == T and tab.get("workspace_id") == W,
            "origin_tab_label_preserved": origin_tab.get("label") == origin.label,
            "origin_tab_identity_matches": (
                origin_tab.get("tab_id") == origin.tab_id
                and origin_tab.get("workspace_id") == W
            ),
            "tab_list_backing_matches": bool(
                tab_match
                and tab_match.get("label") == expected_backing_label(origin.label)
                and tab_match.get("workspace_id") == W
            ),
            "tab_list_origin_matches": bool(
                origin_tab_match
                and origin_tab_match.get("label") == origin.label
                and origin_tab_match.get("workspace_id") == W
            ),
            "pane_membership_matches": P in pane_tab_members,
            "process_info_supervisor_matches": (
                sample.get("process_info", {}).get("shell_pid")
                == ready["supervisor"]["pid"]
            ),
            "native_ui_visible": bool(sample.get("native_ui")),
            "snapshot_workspace_focused_exists": bool(sample.get("snapshot")),
        }
        return {"matched": all(checks.values()), "checks": checks}

    def observe_public_map(
        self,
        origin: Origin,
        state: dict[str, Any],
        phase: str,
        expected_name: str,
        *,
        stable_reads: int = 2,
    ) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        stable = 0
        latest: dict[str, Any] | None = None
        latest_match: dict[str, Any] | None = None
        samples: list[int] = []
        while deadline.remaining() > 0:
            index += 1
            latest = self._sample_public_map(origin, state, phase, index)
            latest_match = self._public_match(latest, origin, state, expected_name)
            samples.append(index)
            if latest_match["matched"]:
                stable += 1
                if stable >= stable_reads:
                    summary = {
                        "settled": True,
                        "index": index,
                        "expected_name": expected_name,
                        "matching_reads": stable,
                        "sample_indices": samples,
                        "match": latest_match,
                        "final_sample": latest,
                    }
                    self.save(
                        f"{phase}-public-mapping.json",
                        json.dumps(summary, indent=2, default=str) + "\n",
                    )
                    self.log(
                        f"{phase} public mapping settled expected={expected_name!r} reads={stable}"
                    )
                    return summary
            else:
                stable = 0
            deadline.sleep(0.5)
        summary = {
            "settled": False,
            "index": index,
            "expected_name": expected_name,
            "matching_reads": stable,
            "sample_indices": samples,
            "match": latest_match,
            "final_sample": latest,
        }
        self.save(
            f"{phase}-public-mapping.json",
            json.dumps(summary, indent=2, default=str) + "\n",
        )
        self.log(
            f"{phase} public mapping timeout expected={expected_name!r} match={latest_match}"
        )
        return summary

    def capture_final_aggregate(
        self,
        origin_a: Origin,
        origin_b: Origin,
        states: dict[str, dict[str, Any]],
        lineages: dict[str, dict[str, Any]],
        expected: dict[str, str],
    ) -> dict[str, Any]:
        W = origin_a.workspace_id
        label = "final-name-session"
        agent_list_payload = self.socket_call(
            f"{label}-agent-list", "agent.list", {}
        )
        agents = _result(agent_list_payload).get("agents", [])
        tabs_payload = self.socket_call(
            f"{label}-tab-list", "tab.list", {"workspace_id": W}
        )
        panes_payload = self.socket_call(
            f"{label}-pane-list", "pane.list", {"workspace_id": W}
        )
        snapshot_payload = self.socket_call(
            f"{label}-snapshot", "session.snapshot", {}
        )
        workspace_payload = self.socket_call(
            f"{label}-workspace-get", "workspace.get", {"workspace_id": W}
        )
        summary: dict[str, Any] = {
            "workspace_id": W,
            "agent_list": agents,
            "tabs": _result(tabs_payload).get("tabs", []),
            "panes": _result(panes_payload).get("panes", []),
            "snapshot": _snapshot_from(snapshot_payload),
            "workspace": _result(workspace_payload).get("workspace"),
            "origins": {},
            "runs": {},
        }
        for tag, origin in (("a", origin_a), ("b", origin_b)):
            summary["origins"][tag] = {
                "tab_id": origin.tab_id,
                "pane_id": origin.pane_id,
                "terminal_id": origin.terminal_id,
                "label": origin.label,
                "tab": _tab_from(
                    _json_envelope(
                        self.session_command(
                            f"{label}-origin-{tag}-tab",
                            ["tab", "get", origin.tab_id],
                            allow_failure=False,
                        ).stdout
                    )
                ),
                "pane": _pane_from(
                    _json_envelope(
                        self.session_command(
                            f"{label}-origin-{tag}-pane",
                            ["pane", "get", origin.pane_id],
                            allow_failure=False,
                        ).stdout
                    )
                ),
            }
        for phase, origin in (("a1", origin_a), ("a2", origin_a), ("b1", origin_b)):
            state = states[phase]
            run = state["run"]
            P, T = run["pane_id"], run["tab_id"]
            agent_get = _result(
                self.socket_call(
                    f"{label}-{phase}-agent-get", "agent.get", {"target": P}
                )
            ).get("agent")
            pane = _pane_from(
                self.socket_call(
                    f"{label}-{phase}-pane-get", "pane.get", {"pane_id": P}
                )
            )
            tab = _tab_from(
                self.socket_call(
                    f"{label}-{phase}-tab-get", "tab.get", {"tab_id": T}
                )
            )
            process_info = self._process_info(f"{label}-{phase}-process", P)
            read_response, text = self.pane_read(f"{label}-{phase}-pane-text", P)
            lineage = lineages[phase]
            Hs = state["ready"]["supervisor"]
            Child = state["ready"]["child"]
            Desc = lineage.get("descendant")
            live = {
                "supervisor": _live_process(Hs["pid"], Hs["start"]),
                "child": _live_process(Child["pid"], Child["start"]),
                "descendant": bool(
                    Desc and _live_process(Desc["pid"], Desc.get("start"))
                ),
            }
            summary["runs"][phase] = {
                "expected_name": expected[phase],
                "run_id": run["id"],
                "origin_tab_id": run["origin_tab_id"],
                "pane_id": P,
                "tab_id": T,
                "terminal_id": run.get("terminal_id"),
                "agent_get": agent_get,
                "pane": pane,
                "backing_tab": tab,
                "process_info": process_info,
                "pane_text": text,
                "pane_read": read_response,
                "native_ui": self._native_ui(text),
                "live": live,
                "all_live": all(live.values()),
                "controller_pane_id": (state.get("controller") or {}).get("pane_id"),
                "controller_terminal_id": (state.get("controller") or {}).get("terminal_id"),
                "expected_controller_origin": {
                    "pane_id": origin.pane_id,
                    "terminal_id": origin.terminal_id,
                },
                "expected_backing_label": expected_backing_label(origin.label),
                "expected_origin_tab_id": origin.tab_id,
                "expected_workspace_id": W,
            }
        self.save(
            "name-session-final.json",
            json.dumps(summary, indent=2, default=str) + "\n",
        )
        self.log("final NAME-SESSION aggregate capture frozen")
        return summary

    def evaluate_name_session(
        self,
        origin_a: Origin,
        origin_b: Origin,
        fresh: dict[str, Any],
        origins_summary: dict[str, Any],
        states: dict[str, dict[str, Any]],
        lineages: dict[str, dict[str, Any]],
        maps: dict[str, dict[str, Any]],
        final: dict[str, Any],
        expected: dict[str, str],
        continuity: dict[str, Any],
        detach_result: dict[str, Any],
    ) -> dict[str, Any]:
        W = origin_a.workspace_id
        stage1 = {
            "private_store_absent": fresh.get("store_absent"),
            "no_live_hp_names_before": not fresh.get("live_hp_agents"),
            "fresh_agent_count": fresh.get("agent_list_count"),
            "candidate": self.hp_bin,
            "git_head": json.loads(
                (self.out / "name-session-source-identity.json").read_text(encoding="utf-8")
            ).get("git_head"),
        }
        stage1["matched"] = bool(
            stage1["private_store_absent"] and stage1["no_live_hp_names_before"]
        )
        oa, ob = origins_summary["origin_a"], origins_summary["origin_b"]
        stage2 = {
            "distinct_origin_tab_ids": oa["tab_id"] != ob["tab_id"],
            "both_same_workspace": (
                oa["tab"]["workspace_id"] == W and ob["tab"]["workspace_id"] == W
            ),
            "distinct_origin_labels": oa["label"] != ob["label"],
            "labels_exact": (
                oa["tab"]["label"] == origin_a.label and ob["tab"]["label"] == origin_b.label
            ),
            "distinct_panes": oa["pane_id"] != ob["pane_id"],
            "distinct_terminals": oa["terminal_id"] != ob["terminal_id"],
            "origin_a_nvim_terminal_mode": (
                "t" in str((oa.get("callback") or {}).get("mode", ""))
            ),
            "origin_b_nvim_terminal_mode": (
                "t" in str((ob.get("callback") or {}).get("mode", ""))
            ),
            "distinct_nvim_processes": (
                (oa.get("callback") or {}).get("nvim_pid")
                != (ob.get("callback") or {}).get("nvim_pid")
                and bool((oa.get("callback") or {}).get("nvim_pid"))
                and bool((ob.get("callback") or {}).get("nvim_pid"))
            ),
            "distinct_terminal_jobs": (
                (oa.get("callback") or {}).get("job_pid")
                != (ob.get("callback") or {}).get("job_pid")
                and bool((oa.get("callback") or {}).get("job_pid"))
                and bool((ob.get("callback") or {}).get("job_pid"))
            ),
        }
        stage2["matched"] = all(stage2.values())
        run_ids = [states[key]["run"]["id"] for key in ("a1", "a2", "b1")]
        Hs_ids = {
            key: (
                states[key]["ready"]["supervisor"]["pid"],
                states[key]["ready"]["supervisor"]["start"],
            )
            for key in ("a1", "a2", "b1")
        }
        Child_ids = {
            key: (
                states[key]["ready"]["child"]["pid"],
                states[key]["ready"]["child"]["start"],
            )
            for key in ("a1", "a2", "b1")
        }
        Desc_ids = {
            key: (
                (lineages[key].get("descendant") or {}).get("pid"),
                (lineages[key].get("descendant") or {}).get("start"),
            )
            for key in ("a1", "a2", "b1")
        }
        stage3 = {
            "three_distinct_run_ids": len(set(run_ids)) == 3,
            "three_distinct_supervisors": len(set(Hs_ids.values())) == 3,
            "three_distinct_children": len(set(Child_ids.values())) == 3,
            "three_distinct_descendants": len(set(Desc_ids.values())) == 3,
            "a1_origin_correct": states["a1"]["run"]["origin_tab_id"] == origin_a.tab_id,
            "a2_origin_correct": states["a2"]["run"]["origin_tab_id"] == origin_a.tab_id,
            "b1_origin_correct": states["b1"]["run"]["origin_tab_id"] == origin_b.tab_id,
            "a1_pre_detach_continuity": continuity.get("a1_before_a2", {}).get("all_live"),
            "a1_after_a2_continuity": continuity.get("a1_after_a2", {}).get("all_live"),
            "a1_final_continuity": continuity.get("a1_final", {}).get("all_live"),
            "a2_final_continuity": continuity.get("a2_final", {}).get("all_live"),
            "b1_final_continuity": continuity.get("b1_final", {}).get("all_live"),
            "detach_shell_ready": bool(
                detach_result.get("origin_pane_marker") and detach_result.get("outer_marker")
            ),
        }
        # Explicit per-run process witnesses from the lineage descendants.
        for key in ("a1", "a2", "b1"):
            descendant = lineages[key].get("descendant") or {}
            stage3[f"{key}_live_descendant_at_launch"] = bool(
                descendant
                and _live_process(descendant["pid"], descendant.get("start"))
            )
        stage3["matched"] = all(stage3.values())

        per_run_matches: dict[str, bool] = {}
        per_run_diagnostics: dict[str, Any] = {}
        for key in ("a1", "a2", "b1"):
            mapping = maps[key]
            match = mapping.get("match") or {}
            per_run_matches[key] = bool(mapping.get("settled") and match.get("matched"))
            per_run_diagnostics[key] = {
                "settled": mapping.get("settled"),
                "expected_name": expected[key],
                "match": match,
                "sample_indices": mapping.get("sample_indices"),
            }

        final_agents = final.get("agent_list", [])
        hp_named = sorted(
            str(agent.get("name"))
            for agent in final_agents
            if re.fullmatch(r"hp-[0-9]+", str(agent.get("name") or ""))
        )
        tabs_final = final.get("tabs", [])
        panes_final = final.get("panes", [])
        run_final = final["runs"]
        T_a1 = run_final["a1"]["tab_id"]
        T_a2 = run_final["a2"]["tab_id"]
        T_b1 = run_final["b1"]["tab_id"]
        final_checks: dict[str, Any] = {
            "exact_three_live_hp_names": hp_named == ["hp-1", "hp-2", "hp-3"],
            "observed_hp_names": hp_named,
            "a1_a2_share_backing_tab": T_a1 == T_a2,
            "b1_distinct_backing_tab": T_b1 != T_a1,
            "origin_a_tab_label_preserved": (
                final["origins"]["a"]["tab"].get("label") == origin_a.label
            ),
            "origin_b_tab_label_preserved": (
                final["origins"]["b"]["tab"].get("label") == origin_b.label
            ),
        }
        for key, origin in (("a1", origin_a), ("a2", origin_a), ("b1", origin_b)):
            item = run_final[key]
            expected_name = expected[key]
            agent_get = item.get("agent_get") if isinstance(item.get("agent_get"), dict) else {}
            list_entry = next(
                (
                    agent
                    for agent in final_agents
                    if isinstance(agent, dict) and agent.get("pane_id") == item["pane_id"]
                ),
                None,
            )
            tab_entry = next(
                (tab for tab in tabs_final if tab.get("tab_id") == item["tab_id"]), None
            )
            pane_entries = [
                pane for pane in panes_final if pane.get("tab_id") == item["tab_id"]
            ]
            final_checks[f"{key}_agent_list_name"] = bool(
                list_entry and list_entry.get("name") == expected_name
            )
            final_checks[f"{key}_agent_get_name"] = agent_get.get("name") == expected_name
            final_checks[f"{key}_agent_identity"] = bool(
                list_entry
                and agent_get
                and agent_get.get("pane_id") == item["pane_id"]
                and agent_get.get("terminal_id") == item["terminal_id"]
                and agent_get.get("tab_id") == item["tab_id"]
                and agent_get.get("workspace_id") == W
                and list_entry.get("pane_id") == item["pane_id"]
                and list_entry.get("terminal_id") == item["terminal_id"]
                and list_entry.get("tab_id") == item["tab_id"]
                and list_entry.get("workspace_id") == W
            )
            final_checks[f"{key}_pane_label"] = (
                item["pane"].get("label") == expected_name
            )
            final_checks[f"{key}_pane_identity"] = (
                item["pane"].get("pane_id") == item["pane_id"]
                and item["pane"].get("terminal_id") == item["terminal_id"]
                and item["pane"].get("workspace_id") == W
                and item["pane"].get("tab_id") == item["tab_id"]
            )
            final_checks[f"{key}_backing_tab_label"] = (
                item["backing_tab"].get("label") == expected_backing_label(origin.label)
                and item["backing_tab"].get("tab_id") == item["tab_id"]
                and item["backing_tab"].get("workspace_id") == W
            )
            final_checks[f"{key}_tab_list_label"] = bool(
                tab_entry and tab_entry.get("label") == expected_backing_label(origin.label)
            )
            final_checks[f"{key}_pane_in_tab"] = any(
                pane.get("pane_id") == item["pane_id"]
                and pane.get("terminal_id") == item["terminal_id"]
                for pane in pane_entries
            )
            final_checks[f"{key}_process_supervisor"] = (
                item["process_info"].get("shell_pid")
                == states[key]["ready"]["supervisor"]["pid"]
            )
            final_checks[f"{key}_native_ui"] = bool(item.get("native_ui"))
            final_checks[f"{key}_all_live"] = bool(item.get("all_live"))
            final_checks[f"{key}_controller_host"] = bool(
                item.get("controller_pane_id") == item["expected_controller_origin"]["pane_id"]
                and item.get("controller_terminal_id")
                == item["expected_controller_origin"]["terminal_id"]
                and item.get("origin_tab_id") == origin.tab_id
                and item.get("expected_origin_tab_id") == origin.tab_id
                and item.get("expected_workspace_id") == W
            )
        stage4 = {
            "per_run": per_run_diagnostics,
            "final_checks": final_checks,
        }
        stage4["matched"] = bool(
            all(per_run_matches.values())
            and all(
                value
                for key, value in final_checks.items()
                if key != "observed_hp_names"
            )
        )
        observations = {
            "stages": {
                "Stage 1": stage1,
                "Stage 2": stage2,
                "Stage 3": stage3,
                "Stage 4": stage4,
            },
            "all_preconditions_matched": bool(
                stage1["matched"] and stage2["matched"] and stage3["matched"]
            ),
            "all_outcomes_matched": bool(stage4["matched"]),
        }
        observations["all_stages_matched"] = bool(
            observations["all_preconditions_matched"]
            and observations["all_outcomes_matched"]
        )
        self.save(
            "name-session-outcome-observations.json",
            json.dumps(observations, indent=2, default=str) + "\n",
        )
        return observations
