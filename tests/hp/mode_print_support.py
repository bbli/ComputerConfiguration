"""MODE-PRINT: print aliases are rejected before hp side effects.

Real clean Neovim runs in an owned original-Herdr-TUI origin. The caller PATH
selects a controlled offline executable named pi so any mistaken invocation is
observable. One real live hp run A is established and locally detached before
the --print and -p requests; post-return observations compare stable public,
private-state, process and fixture identities without treating helper health
timestamp refreshes as effects.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from tests.hp.cli_pi_support import CliPiRuntimeMixin
from tests.hp.launch_repeat_support import LaunchRepeatRuntime
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _all_stat_rows,
    _json_envelope,
    _live_process,
    _pane_from,
    _proc_cmdline,
    _process_record,
    _result,
    _sgr_style,
    _snapshot_from,
    _tab_from,
    strip_ansi,
)


class ModePrintRuntime(CliPiRuntimeMixin, LaunchRepeatRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_cli_pi()
        self._write_mode_print_identity()

    def _write_mode_print_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "mode_print_support.py",
            self.repo / "tests" / "hp" / "test_mode_print.py",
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
            "mode-print-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "mode_print_files_sha256": extra,
                    "scenario": "MODE-PRINT",
                },
                indent=2,
            )
            + "\n",
        )

    @staticmethod
    def _sha(path: Path) -> str | None:
        if not path.is_file():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def stable_private(self) -> dict[str, Any]:
        assert self.store_path is not None and self.store_path.exists()
        result: dict[str, Any] = {}
        for name in ("counter.json", "associations.json", "helper.json"):
            result[name] = self._sha(self.store_path / name)
        runs: dict[str, Any] = {}
        runs_dir = self.store_path / "runs"
        if runs_dir.is_dir():
            for run_dir in sorted(runs_dir.iterdir()):
                if not run_dir.is_dir():
                    continue
                files = {}
                for name in (
                    "run.json",
                    "config.json",
                    "supervisor.json",
                    "ready.json",
                    "withdrawn.json",
                    "failure.json",
                    "result.json",
                    "presentation-warning.json",
                ):
                    files[name] = self._sha(run_dir / name)
                runs[run_dir.name] = {
                    "files": files,
                    "controller_present": (run_dir / "controller.json").is_file(),
                }
        result["runs"] = runs
        return result

    def owned_hp_processes(self) -> list[dict[str, Any]]:
        assert self.store_path is not None and self.socket_path is not None
        matches = []
        for pid, row in _all_stat_rows().items():
            cmd = _proc_cmdline(pid)
            joined = " ".join(cmd)
            attributable = (
                (self.socket_path and self.socket_path in joined)
                or str(self.store_path) in joined
            )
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

    def fixture_records(self) -> list[dict[str, Any]]:
        records = []
        for path in sorted(self.records.glob("record-*.json")):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            records.append(
                {
                    "name": path.name,
                    "pid": value.get("pid"),
                    "start": value.get("start"),
                    "argv": value.get("argv"),
                    "cwd": value.get("cwd"),
                }
            )
        return records

    def public_state(self, label: str, origin: Origin) -> dict[str, Any]:
        snapshot = _snapshot_from(
            _json_envelope(
                self.session_command(f"{label}-snapshot", ["api", "snapshot"], allow_failure=False).stdout
            )
        )
        agents_payload = self.socket_call(f"{label}-agent-list", "agent.list", {})
        tabs_payload = self.socket_call(
            f"{label}-tab-list", "tab.list", {"workspace_id": origin.workspace_id}
        )
        panes_payload = self.socket_call(
            f"{label}-pane-list", "pane.list", {"workspace_id": origin.workspace_id}
        )
        workspaces_payload = self.socket_call(f"{label}-workspace-list", "workspace.list", {})
        tab = _tab_from(
            _json_envelope(
                self.session_command(f"{label}-origin-tab", ["tab", "get", origin.tab_id], allow_failure=False).stdout
            )
        )
        pane = _pane_from(
            _json_envelope(
                self.session_command(f"{label}-origin-pane", ["pane", "get", origin.pane_id], allow_failure=False).stdout
            )
        )
        process = self._process_info(f"{label}-origin-process", origin.pane_id)
        read_text, text = self.pane_read(f"{label}-pane-text", origin.pane_id, fmt="text")
        read_ansi, _ = self.pane_read(f"{label}-pane-ansi", origin.pane_id, fmt="ansi")
        outer = self.tmux_capture(f"{label}-outer", allow_failure=False).stdout.decode("utf-8", "replace")
        outer_ansi = self.tmux_capture(f"{label}-outer-ansi", color=True, allow_failure=False).stdout.decode(
            "utf-8", "replace"
        )
        styles = [match["style"] for match in _sgr_style(outer_ansi, origin.label)]
        return {
            "snapshot": snapshot,
            "agents": _result(agents_payload).get("agents", []),
            "tabs": _result(tabs_payload).get("tabs", []),
            "panes": _result(panes_payload).get("panes", []),
            "workspaces": _result(workspaces_payload).get("workspaces", []),
            "origin_tab": tab,
            "origin_pane": pane,
            "origin_process": process,
            "pane_text": text,
            "pane_ansi": read_ansi.get("text"),
            "outer": outer,
            "outer_ansi": outer_ansi,
            "origin_label_styles": styles,
        }

    def public_projection(self, state: dict[str, Any]) -> dict[str, Any]:
        snap = state["snapshot"]

        def pick(item: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
            return {key: item.get(key) for key in keys}

        return {
            "focused_workspace_id": snap.get("focused_workspace_id"),
            "focused_tab_id": snap.get("focused_tab_id"),
            "focused_pane_id": snap.get("focused_pane_id"),
            "workspaces": [
                pick(item, ("workspace_id", "label", "number", "active_tab_id", "tab_count", "pane_count"))
                for item in sorted(state["workspaces"], key=lambda item: str(item.get("workspace_id")))
            ],
            "tabs": [
                pick(item, ("tab_id", "workspace_id", "label", "number", "pane_count", "focused", "agent_status"))
                for item in sorted(state["tabs"], key=lambda item: str(item.get("tab_id")))
            ],
            "panes": [
                pick(
                    item,
                    (
                        "pane_id",
                        "workspace_id",
                        "tab_id",
                        "terminal_id",
                        "cwd",
                        "foreground_cwd",
                        "focused",
                        "agent_status",
                    ),
                )
                for item in sorted(state["panes"], key=lambda item: str(item.get("pane_id")))
            ],
            "agents": state["agents"],
            "workspace_layouts": snap.get("layouts", []),
            "origin_labelled_styles": state["origin_label_styles"],
        }

    def capture_observation(
        self, label: str, origin: Origin, state: dict[str, Any]
    ) -> dict[str, Any]:
        public = self.public_state(label, origin)
        stable_private = self.stable_private()
        processes = self.owned_hp_processes()
        records = self.fixture_records()
        ready = state["ready"]
        child = ready["child"]
        supervisor = ready["supervisor"]
        run_dir = state["path"]
        observation = {
            "label": label,
            "time": time.time(),
            "public": public,
            "public_projection": self.public_projection(public),
            "stable_private": stable_private,
            "owned_hp_processes": processes,
            "fixture_records": records,
            "a_child_live": _live_process(child["pid"], child["start"]),
            "a_supervisor_live": _live_process(supervisor["pid"], supervisor["start"]),
            "a_controller_present": (run_dir / "controller.json").is_file(),
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
        }
        self.save(f"mode-print-{label}-observation.json", json.dumps(observation, indent=2, default=str) + "\n")
        return observation

    @staticmethod
    def normalized(text: str) -> str:
        value = text.replace("│", " ").replace("─", " ")
        return re.sub(r"\s+", " ", strip_ansi(value))

    def wait_return(
        self, origin: Origin, label: str, stdout: str, stderr: str
    ) -> dict[str, Any]:
        marker = f"__HP_MODEPRINT_{label}_RC="
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_pane = ""
        last_outer = ""
        while deadline.remaining() > 0:
            index += 1
            _, last_pane = self.pane_read(f"mode-print-{label}-wait-{index:02}-pane", origin.pane_id)
            outer_result = self.tmux_capture(f"mode-print-{label}-wait-{index:02}-outer", allow_failure=True)
            last_outer = outer_result.stdout.decode("utf-8", "replace")
            npane = self.normalized(last_pane)
            nouter = self.normalized(last_outer)
            m_pane = re.search(re.escape(marker) + r"(-?\d+)__", npane)
            m_outer = re.search(re.escape(marker) + r"(-?\d+)__", nouter)
            diag_pane = all(
                token in npane.lower()
                for token in ("print mode", "not supported", "native pi")
            )
            diag_outer = all(
                token in nouter.lower()
                for token in ("print mode", "not supported", "native pi")
            )
            self.log(
                f"mode-print {label} wait index={index} marker_pane={bool(m_pane)} "
                f"marker_outer={bool(m_outer)} diag_pane={diag_pane} diag_outer={diag_outer}"
            )
            if m_pane and m_outer and diag_pane and diag_outer:
                result = {
                    "label": label,
                    "marker": marker,
                    "status": int(m_pane.group(1)),
                    "marker_pane": True,
                    "marker_outer": True,
                    "diagnostic_pane": diag_pane,
                    "diagnostic_outer": diag_outer,
                    "pane_text": last_pane,
                    "outer": last_outer,
                }
                self.save(
                    f"mode-print-{label}-return.json",
                    json.dumps(result, indent=2, default=str) + "\n",
                )
                return result
            deadline.sleep(0.5)
        self.save(f"mode-print-{label}-timeout-pane.txt", last_pane)
        self.save(f"mode-print-{label}-timeout-outer.txt", last_outer)
        raise SetupError(f"MODE-PRINT {label} diagnostic/return marker did not establish within 30s")

    def invoke_rejection(
        self,
        origin: Origin,
        state: dict[str, Any],
        baseline: dict[str, Any],
        option: str,
        prompt: str,
        label: str,
    ) -> dict[str, Any]:
        command = (
            f"{shlex.quote(self.hp_bin)} {option} {shlex.quote(prompt)}; "
            f"rc=$?; printf '__HP_MODEPRINT_{label}_RC=%s__\\n' \"$rc\""
        )
        self.save(f"mode-print-{label}-submitted-command.txt", command + "\n")
        self.submit_line(origin, command, f"mode-print-{label}")
        returned = self.wait_return(origin, label, "", "")
        post1 = self.capture_observation(f"{label}-post1", origin, state)
        time.sleep(1.2)
        post2 = self.capture_observation(f"{label}-post2", origin, state)
        checks = {
            "diagnostic_clear": bool(
                returned["diagnostic_pane"]
                and returned["diagnostic_outer"]
                and returned["marker_pane"]
                and returned["marker_outer"]
            ),
            "nonzero_status": returned["status"] != 0,
            "public_post1_preserved": post1["public_projection"] == baseline["public_projection"],
            "public_post2_preserved": post2["public_projection"] == baseline["public_projection"],
            "stable_private_post1_preserved": post1["stable_private"] == baseline["stable_private"],
            "stable_private_post2_preserved": post2["stable_private"] == baseline["stable_private"],
            "hp_processes_post1_preserved": post1["owned_hp_processes"] == baseline["owned_hp_processes"],
            "hp_processes_post2_preserved": post2["owned_hp_processes"] == baseline["owned_hp_processes"],
            "fixture_records_post1_preserved": post1["fixture_records"] == baseline["fixture_records"],
            "fixture_records_post2_preserved": post2["fixture_records"] == baseline["fixture_records"],
            "a_child_live_post1": post1["a_child_live"] is True,
            "a_child_live_post2": post2["a_child_live"] is True,
            "a_supervisor_live_post1": post1["a_supervisor_live"] is True,
            "a_supervisor_live_post2": post2["a_supervisor_live"] is True,
            "a_controller_still_absent_post1": post1["a_controller_present"] is False,
            "a_controller_still_absent_post2": post2["a_controller_present"] is False,
            "decoy_not_invoked": not post1["decoy_invoked"] and not post2["decoy_invoked"],
            "sentinel_absent": not post1["sentinel_exists"] and not post2["sentinel_exists"],
            "baseline_had_one_fixture_record": len(baseline["fixture_records"]) == 1,
        }
        result = {
            "label": label,
            "option": option,
            "prompt": prompt,
            "returned": {
                key: value
                for key, value in returned.items()
                if key not in ("pane_text", "outer")
            },
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save(f"mode-print-{label}-outcome.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise AssertionError(
                f"MODE-PRINT {label} outcome mismatch: "
                + json.dumps({k: v for k, v in checks.items() if not v}, default=str)
            )
        return result
