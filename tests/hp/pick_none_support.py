"""PICK-NONE support: empty origin association never borrows another tab's agent."""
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

from tests.hp.name_session_support import NameSessionRuntime
from tests.hp.pick_multi_support import PickMultiRuntimeMixin
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _all_stat_rows,
    _json_envelope,
    _live_process,
    _pane_from,
    _proc_cmdline,
    _result,
    _sgr_style,
    _snapshot_from,
    _tab_from,
    strip_ansi,
)


class PickNoneRuntime(PickMultiRuntimeMixin, NameSessionRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_pick_multi()
        self._write_pick_none_identity()

    def _write_pick_none_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "pick_none_support.py",
            self.repo / "tests" / "hp" / "test_pick_none.py",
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
            "pick-none-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "pick_none_files_sha256": extra,
                    "scenario": "PICK-NONE",
                },
                indent=2,
            )
            + "\n",
        )

    def create_second_origin_at_cwd(self, workspace_id: str, label: str) -> Origin:
        created = self.session_command(
            "origin-o2-create",
            [
                "tab",
                "create",
                "--workspace",
                workspace_id,
                "--cwd",
                str(self.cwd),
                "--label",
                label,
                "--focus",
            ],
            allow_failure=False,
        )
        body = _result(_json_envelope(created.stdout))
        tab = body.get("tab")
        root = body.get("root_pane")
        pane_id = root.get("pane_id") if isinstance(root, dict) else (root if isinstance(root, str) else None)
        if not isinstance(tab, dict) or not tab.get("tab_id") or not pane_id:
            raise SetupError(f"second origin tab create response missing tab/root pane: {created.stdout!r}")
        tab_id = tab["tab_id"]
        tab_info = _tab_from(
            _json_envelope(self.session_command("origin-o2-tab-get", ["tab", "get", tab_id], allow_failure=False).stdout)
        )
        pane_info = _pane_from(
            _json_envelope(self.session_command("origin-o2-pane-get", ["pane", "get", pane_id], allow_failure=False).stdout)
        )
        snap = _snapshot_from(
            _json_envelope(self.session_command("origin-o2-baseline-snapshot", ["api", "snapshot"], allow_failure=False).stdout)
        )
        if (
            tab_info.get("label") != label
            or tab_info.get("tab_id") != tab_id
            or tab_info.get("workspace_id") != workspace_id
            or pane_info.get("pane_id") != pane_id
            or pane_info.get("workspace_id") != workspace_id
            or pane_info.get("tab_id") != tab_id
        ):
            raise SetupError("second origin tab/pane read-back does not match created identities")
        if [
            snap.get("focused_workspace_id"),
            snap.get("focused_tab_id"),
            snap.get("focused_pane_id"),
        ] != [workspace_id, tab_id, pane_id]:
            raise SetupError("second origin setup did not focus created workspace/tab/pane")
        origin = Origin(
            workspace_id=workspace_id,
            workspace_label="",
            tab_id=tab_id,
            label=label,
            pane_id=pane_id,
            terminal_id=pane_info["terminal_id"],
        )
        self.origins["o2"] = origin
        self.origin = origin
        self.log(
            f"second origin workspace={workspace_id} tab={tab_id} pane={pane_id} "
            f"terminal={origin.terminal_id} label={label} cwd={self.cwd}"
        )
        return origin

    def prepare_pick_none_shell(self, origin: Origin, tag: str) -> dict[str, Any]:
        probe = self.private / f"pick-none-{tag}-shell-probe.txt"
        if probe.exists():
            probe.unlink()
        env = {
            "PATH": self.pick_caller_path,
            "CLIPI_FIXTURE_TOKEN_FILE": str(self.token_file),
            "CLIPI_FIXTURE_RECORD_DIR": str(self.records),
            "PICK_MULTI_TRIGGER_FILE": str(self.pick_trigger),
        }
        exports = " ".join(f"{key}={shlex.quote(value)}" for key, value in env.items())
        command = (
            f"export {exports} && "
            "printf '%s\\n' \"$(command -v pi)\" \"$PWD\" \"$CLIPI_FIXTURE_RECORD_DIR\" \"$PICK_MULTI_TRIGGER_FILE\" "
            f"> {shlex.quote(str(probe))}"
        )
        self.submit_line(origin, command, f"pick-none-shell-{tag}")
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            if probe.is_file() and probe.read_text(encoding="utf-8", errors="replace").count("\n") >= 4:
                break
            deadline.sleep(0.25)
        else:
            raise SetupError(f"caller shell probe {tag} did not settle within 30s")
        lines = probe.read_text(encoding="utf-8", errors="replace").splitlines()
        callback = self.callbacks.get(tag) or {}
        job_pid = callback.get("job_pid")
        proc_cwd = None
        if job_pid:
            try:
                proc_cwd = os.readlink(f"/proc/{job_pid}/cwd")
            except OSError:
                proc_cwd = None
        info = {
            "tag": tag,
            "origin_tab_id": origin.tab_id,
            "origin_pane_id": origin.pane_id,
            "resolved_pi": lines[0] if len(lines) > 0 else None,
            "expected_pi": str(self.fixture_pi),
            "cwd": lines[1] if len(lines) > 1 else None,
            "expected_cwd": str(self.cwd),
            "record_dir": lines[2] if len(lines) > 2 else None,
            "expected_record_dir": str(self.records),
            "trigger_file": lines[3] if len(lines) > 3 else None,
            "expected_trigger_file": str(self.pick_trigger),
            "trigger_absent_before": not self.pick_trigger.exists(),
            "decoy_invoked_before": self.decoy_invoked.exists(),
            "server_has_caller_bin": str(self.caller_bin) in self.server_path,
            "job_pid": job_pid,
            "proc_cwd": proc_cwd,
        }
        info["matched"] = bool(
            info["resolved_pi"] == info["expected_pi"]
            and Path(str(info["cwd"] or "")).resolve() == self.cwd.resolve()
            and info["record_dir"] == info["expected_record_dir"]
            and info["trigger_file"] == info["expected_trigger_file"]
            and info["trigger_absent_before"]
            and not info["decoy_invoked_before"]
            and not info["server_has_caller_bin"]
        )
        self.save(f"pick-none-shell-{tag}.json", json.dumps(info, indent=2) + "\n")
        if not info["matched"]:
            raise SetupError(f"caller shell context {tag} not established: {json.dumps(info, indent=2)}")
        return info

    def run_associations(self, label: str, origin_o: Origin, origin_o2: Origin) -> list[dict[str, Any]]:
        assert self.store_path is not None
        entries: list[dict[str, Any]] = []
        for run_dir in self._run_dirs():
            run = self._read_json(run_dir / "run.json") or {}
            entries.append(
                {
                    "run_dir": run_dir.name,
                    "run_id": run.get("id"),
                    "name": run.get("name"),
                    "origin_tab_id": run.get("origin_tab_id"),
                    "pane_id": run.get("pane_id"),
                    "tab_id": run.get("tab_id"),
                    "terminal_id": run.get("terminal_id"),
                }
            )
        self.save(
            f"pick-none-{label}-associations.json",
            json.dumps({"entries": entries}, indent=2, default=str) + "\n",
        )
        return entries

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

    def fixture_records_full(self, label: str) -> list[dict[str, Any]]:
        records = []
        for path in sorted(self.records.glob("record-*.json")):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            records.append(value)
        self.save(
            f"pick-none-{label}-fixture-records.json",
            json.dumps(records, indent=2, default=str) + "\n",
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
        records = self.fixture_records_full(label)
        ready = state["ready"]
        child = ready["child"]
        supervisor = ready["supervisor"]
        run = state["run"]
        run_dir = state["path"]
        helper = self._read_json(self.store_path / "helper.json") if self.store_path else None
        helper_identity = (helper or {}).get("process") or {}
        helper_live = _live_process(helper_identity.get("pid"), helper_identity.get("start"))
        _, backing_text = self.pane_read(f"pick-none-{label}-backing-A", run["pane_id"], fmt="text")
        a_record = next(
            (record for record in records if record.get("role") == "A"),
            {},
        )
        observation = {
            "label": label,
            "time": time.time(),
            "public": public,
            "public_projection": self.public_projection(public),
            "stable_private": stable_private,
            "owned_hp_processes": processes,
            "fixture_records": records,
            "fixture_record_A": a_record,
            "helper_identity": helper_identity,
            "helper_live": helper_live,
            "a_child_live": _live_process(child["pid"], child["start"]),
            "a_supervisor_live": _live_process(supervisor["pid"], supervisor["start"]),
            "a_controller_present": (run_dir / "controller.json").is_file(),
            "a_backing_text": backing_text,
            "a_backing_marker_present": self.alpha_marker in backing_text,
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
            "run_dirs_count": len(self._run_dirs()),
            "fixture_record_count": len(records),
        }
        self.save(f"pick-none-{label}-observation.json", json.dumps(observation, indent=2, default=str) + "\n")
        return observation

    @staticmethod
    def normalized(text: str) -> str:
        value = text.replace("│", " ").replace("─", " ")
        return re.sub(r"\s+", " ", strip_ansi(value))

    def wait_attach_none_return(self, origin: Origin, label: str) -> dict[str, Any]:
        marker = f"__HP_PICKNONE_{label}_RC="
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_pane = ""
        last_outer = ""
        while deadline.remaining() > 0:
            index += 1
            _, last_pane = self.pane_read(f"pick-none-{label}-wait-{index:02}-pane", origin.pane_id)
            outer_result = self.tmux_capture(f"pick-none-{label}-wait-{index:02}-outer", allow_failure=True)
            last_outer = outer_result.stdout.decode("utf-8", "replace")
            npane = self.normalized(last_pane)
            nouter = self.normalized(last_outer)
            m_pane = re.search(re.escape(marker) + r"(-?\d+)__", npane)
            m_outer = re.search(re.escape(marker) + r"(-?\d+)__", nouter)
            diag_pane = "no live hp agents" in npane.lower() and "originating herdr tab" in npane.lower()
            diag_outer = "no live hp agents" in nouter.lower() and "originating herdr tab" in nouter.lower()
            no_picker_pane = "select an original live run" not in npane.lower()
            no_picker_outer = "select an original live run" not in nouter.lower()
            self.log(
                f"pick-none {label} wait index={index} marker_pane={bool(m_pane)} "
                f"marker_outer={bool(m_outer)} diag_pane={diag_pane} diag_outer={diag_outer}"
            )
            if m_pane and m_outer and diag_pane and diag_outer and no_picker_pane and no_picker_outer:
                result = {
                    "label": label,
                    "marker": marker,
                    "status": int(m_pane.group(1)),
                    "marker_pane": True,
                    "marker_outer": True,
                    "diagnostic_pane": diag_pane,
                    "diagnostic_outer": diag_outer,
                    "no_picker_ui_pane": no_picker_pane,
                    "no_picker_ui_outer": no_picker_outer,
                    "pane_text": last_pane,
                    "outer": last_outer,
                }
                self.save(
                    f"pick-none-{label}-return.json",
                    json.dumps(result, indent=2, default=str) + "\n",
                )
                return result
            deadline.sleep(0.5)
        self.save(f"pick-none-{label}-timeout-pane.txt", last_pane)
        self.save(f"pick-none-{label}-timeout-outer.txt", last_outer)
        raise SetupError(f"PICK-NONE {label} no-associated diagnostic/return marker did not establish within 30s")

    def invoke_attach_none(
        self,
        origin_o: Origin,
        origin_o2: Origin,
        state: dict[str, Any],
        baseline: dict[str, Any],
        label: str,
    ) -> dict[str, Any]:
        command = (
            f"{shlex.quote(self.hp_bin)} attach; rc=$?; "
            f"printf '__HP_PICKNONE_{label}_RC=%s__\\n' \"$rc\""
        )
        self.save(f"pick-none-{label}-submitted-command.txt", command + "\n")
        self.submit_line(origin_o, command, f"pick-none-{label}")
        returned = self.wait_attach_none_return(origin_o, label)
        post1 = self.capture_observation(f"{label}-post1", origin_o, state)
        time.sleep(1.2)
        post2 = self.capture_observation(f"{label}-post2", origin_o, state)
        associations = self.run_associations(f"{label}-post2", origin_o, origin_o2)
        baseline_entries = json.loads(
            (self.out / "pick-none-baseline-associations.json").read_text(encoding="utf-8")
        )["entries"]
        baseline_record_a = baseline.get("fixture_record_A") or {}
        post1_record_a = post1.get("fixture_record_A") or {}
        post2_record_a = post2.get("fixture_record_A") or {}
        checks = {
            "diagnostic_clear": bool(
                returned["diagnostic_pane"]
                and returned["diagnostic_outer"]
                and returned["marker_pane"]
                and returned["marker_outer"]
            ),
            "nonzero_status": returned["status"] != 0,
            "no_picker_ui_pane": returned["no_picker_ui_pane"],
            "no_picker_ui_outer": returned["no_picker_ui_outer"],
            "public_post1_preserved": post1["public_projection"] == baseline["public_projection"],
            "public_post2_preserved": post2["public_projection"] == baseline["public_projection"],
            "stable_private_post1_preserved": post1["stable_private"] == baseline["stable_private"],
            "stable_private_post2_preserved": post2["stable_private"] == baseline["stable_private"],
            "hp_processes_post1_preserved": post1["owned_hp_processes"] == baseline["owned_hp_processes"],
            "hp_processes_post2_preserved": post2["owned_hp_processes"] == baseline["owned_hp_processes"],
            "helper_identity_preserved_post1": post1["helper_identity"] == baseline["helper_identity"],
            "helper_identity_preserved_post2": post2["helper_identity"] == baseline["helper_identity"],
            "helper_live_post1": post1["helper_live"] is True,
            "helper_live_post2": post2["helper_live"] is True,
            "fixture_records_post1_preserved": post1["fixture_records"] == baseline["fixture_records"],
            "fixture_records_post2_preserved": post2["fixture_records"] == baseline["fixture_records"],
            "a_child_live_post1": post1["a_child_live"] is True,
            "a_child_live_post2": post2["a_child_live"] is True,
            "a_supervisor_live_post1": post1["a_supervisor_live"] is True,
            "a_supervisor_live_post2": post2["a_supervisor_live"] is True,
            "a_controller_still_absent_post1": post1["a_controller_present"] is False,
            "a_controller_still_absent_post2": post2["a_controller_present"] is False,
            "a_input_zero_post1": int(post1_record_a.get("input_count", -1)) == 0 and post1_record_a.get("echoes") == [],
            "a_input_zero_post2": int(post2_record_a.get("input_count", -1)) == 0 and post2_record_a.get("echoes") == [],
            "a_input_baseline_zero": int(baseline_record_a.get("input_count", -1)) == 0 and baseline_record_a.get("echoes") == [],
            "a_backing_marker_post1": post1["a_backing_marker_present"] is True,
            "a_backing_marker_post2": post2["a_backing_marker_present"] is True,
            "no_new_runs_post1": post1["run_dirs_count"] == baseline["run_dirs_count"] == 1,
            "no_new_runs_post2": post2["run_dirs_count"] == baseline["run_dirs_count"] == 1,
            "no_new_fixture_records_post1": post1["fixture_record_count"] == 1,
            "no_new_fixture_records_post2": post2["fixture_record_count"] == 1,
            "o_has_no_association_baseline": baseline.get("o_association_count") == 0,
            "o_has_no_association_post": sum(1 for e in associations if e.get("origin_tab_id") == origin_o.tab_id) == 0,
            "o2_owns_single_A_baseline": baseline.get("o2_association_count") == 1,
            "o2_owns_same_A_post": [e for e in associations if e.get("origin_tab_id") == origin_o2.tab_id]
            == [e for e in baseline_entries if e.get("origin_tab_id") == origin_o2.tab_id],
            "associations_preserved": associations == baseline_entries,
            "origin_focus_post1": [
                post1["public"]["snapshot"].get("focused_workspace_id"),
                post1["public"]["snapshot"].get("focused_tab_id"),
                post1["public"]["snapshot"].get("focused_pane_id"),
            ]
            == [origin_o.workspace_id, origin_o.tab_id, origin_o.pane_id],
            "origin_focus_post2": [
                post2["public"]["snapshot"].get("focused_workspace_id"),
                post2["public"]["snapshot"].get("focused_tab_id"),
                post2["public"]["snapshot"].get("focused_pane_id"),
            ]
            == [origin_o.workspace_id, origin_o.tab_id, origin_o.pane_id],
            "decoy_not_invoked": not post1["decoy_invoked"] and not post2["decoy_invoked"],
            "sentinel_absent": not post1["sentinel_exists"] and not post2["sentinel_exists"],
            "baseline_had_one_fixture_record": len(baseline["fixture_records"]) == 1,
        }
        result = {
            "label": label,
            "returned": {key: value for key, value in returned.items() if key not in ("pane_text", "outer")},
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save(f"pick-none-{label}-outcome.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise AssertionError(
                f"PICK-NONE {label} outcome mismatch: "
                + json.dumps({k: v for k, v in checks.items() if not v}, default=str)
            )
        return result
