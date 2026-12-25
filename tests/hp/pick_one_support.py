"""PICK-ONE support: single associated live run attaches directly without picker."""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

from tests.hp.env_attach_support import (
    EnvAttachRuntimeMixin,
    _env_hashes,
    _sha,
)
from tests.hp.launch_repeat_support import LaunchRepeatRuntime
from tests.hp.place_a_support import (
    Deadline,
    SetupError,
    _json_envelope,
    _live_process,
    _snapshot_from,
)


class PickOneRuntimeMixin(EnvAttachRuntimeMixin):
    def _init_pick_one(self) -> None:
        self._init_env_attach()
        self.fzf_marker = self.private / "fzf-sentinel-invoked"
        self.fzf_probe = self.private / "caller-pick-probe.txt"
        self.fzf_sentinel = self.caller_bin / "fzf"
        self.fzf_sentinel.write_text(
            "#!/bin/sh\n"
            f"printf 'PICK-ONE-FZF-INVOKED\\n' >> {shlex.quote(str(self.fzf_marker))}\n"
            "printf 'PICK-ONE-FZF-INVOKED\\n'\n"
            "exit 94\n",
            encoding="utf-8",
        )
        self.fzf_sentinel.chmod(0o755)
        self.fzf_error = self.private / "fzf-sentinel.stderr"

    def _write_pick_one_identity(self) -> None:
        self._write_env_attach_identity()
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "pick_one_support.py",
            self.repo / "tests" / "hp" / "test_pick_one.py",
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
            "pick-one-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "pick_one_files_sha256": extra,
                    "scenario": "PICK-ONE",
                },
                indent=2,
            )
            + "\n",
        )

    def prepare_pick_shell(self, origin) -> dict[str, Any]:
        if self.fzf_probe.exists():
            self.fzf_probe.unlink()
        command = (
            "printf '%s\\n' \"$(command -v pi)\" \"$(command -v fzf)\" \"$PWD\" "
            f"> {shlex.quote(str(self.fzf_probe))}"
        )
        self.submit_line(origin, command, "pick-shell-resolution")
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            if self.fzf_probe.is_file() and self.fzf_probe.read_text(encoding="utf-8", errors="replace").count("\n") >= 3:
                break
            deadline.sleep(0.25)
        else:
            raise SetupError("caller pi/fzf/cwd probe did not settle within 30s")
        lines = self.fzf_probe.read_text(encoding="utf-8", errors="replace").splitlines()
        if len(lines) < 3:
            raise SetupError("caller pi/fzf/cwd probe missing lines")
        info = {
            "resolved_pi": lines[0],
            "expected_pi": str(self.fixture_pi),
            "resolved_fzf": lines[1],
            "expected_fzf": str(self.fzf_sentinel),
            "cwd": lines[2],
            "expected_cwd": str(self.cwd),
            "fzf_marker_absent_before_attach": not self.fzf_marker.exists(),
            "decoy_invoked": self.decoy_invoked.exists(),
            "shell_eval_sentinel_exists": self.sentinel.exists(),
        }
        info["matched"] = bool(
            info["resolved_pi"] == info["expected_pi"]
            and info["resolved_fzf"] == info["expected_fzf"]
            and Path(info["cwd"]).resolve() == self.cwd.resolve()
            and info["fzf_marker_absent_before_attach"]
            and not info["decoy_invoked"]
            and not info["shell_eval_sentinel_exists"]
        )
        self.save("stage2-picker-sentinel-resolution.json", json.dumps(info, indent=2) + "\n")
        if not info["matched"]:
            raise SetupError("caller pi/fzf/cwd baseline not established: " + json.dumps(info, indent=2))
        return info

    def _agents_from_snapshot(self, label: str) -> dict[str, Any]:
        snap = _snapshot_from(
            _json_envelope(
                self.session_command(label, ["api", "snapshot"], allow_failure=False).stdout
            )
        )
        agents = {}
        for agent in snap.get("agents") or []:
            if isinstance(agent, dict) and agent.get("name"):
                agents[agent["name"]] = {
                    "pane_id": agent.get("pane_id"),
                    "name": agent.get("name"),
                }
        return {"snapshot": snap, "agents": agents}

    def _counter(self) -> Any:
        if not self.store_path:
            return None
        return self._read_json(self.store_path / "counter.json")

    def capture_attach_baseline(self, origin, first_state: dict[str, Any]) -> dict[str, Any]:
        info = {
            "agents": self._agents_from_snapshot("pre-attach-agent-snapshot"),
            "counter": self._counter(),
            "run_dirs": [path.name for path in self._run_dirs()],
            "startup_records": [path.name for path in self.startup_files()],
            "fzf_resolved_probe": json.loads((self.out / "stage2-picker-sentinel-resolution.json").read_text(encoding="utf-8")),
        }
        self.save("stage2-pre-attach-baseline.json", json.dumps(info, indent=2, default=str) + "\n")
        if len(info["run_dirs"]) != 1 or len(info["startup_records"]) != 1:
            raise SetupError("pre-attach baseline is not exactly one associated run")
        return info

    def evaluate_stage3(self, first_state: dict[str, Any], raw: dict[str, Any], baseline: dict[str, Any], ready_summary: dict[str, Any], echo_summary: dict[str, Any], final: dict[str, Any], fence: dict[str, Any]) -> dict[str, Any]:
        run = first_state["run"]
        ready = first_state["ready"]
        Hs = ready["supervisor"]
        child = ready["child"]
        controller = self.hp_state["controller"]
        current_agents = self._agents_from_snapshot("post-attach-agent-snapshot")
        rendered_text = "\n".join([
            final.get("backing_text") or "",
            final.get("origin_text") or "",
            final.get("outer") or "",
        ])
        checks = {
            "same_run_id": (self._read_json(first_state["path"] / "run.json") or {}).get("id") == run["id"],
            "same_run_name": (self._read_json(first_state["path"] / "run.json") or {}).get("name") == run["name"],
            "same_pane": final["backing_pane"].get("pane_id") == run["pane_id"],
            "same_terminal": final["backing_pane"].get("terminal_id") == first_state["config"].get("terminal_id"),
            "same_tab": final["backing_pane"].get("tab_id") == run["tab_id"],
            "same_supervisor_live": _live_process(Hs["pid"], Hs["start"]),
            "same_child_live": _live_process(child["pid"], child["start"]),
            "fixture_same_live": _live_process(raw["pid"], raw["start"]),
            "one_run_dir": len(self._run_dirs()) == 1,
            "one_startup_record": len(self.startup_files()) == 1,
            "counter_unchanged": self._counter() == baseline["counter"],
            "public_agents_unchanged": current_agents["agents"] == baseline["agents"]["agents"],
            "no_result": not (first_state["path"] / "result.json").exists(),
            "no_failure": not (first_state["path"] / "failure.json").exists(),
            "no_withdrawn": not (first_state["path"] / "withdrawn.json").exists(),
            "fzf_sentinel_not_invoked": not self.fzf_marker.exists(),
            "no_picker_marker_rendered": "PICK-ONE-FZF-INVOKED" not in rendered_text,
            "ready_marker_displayed": bool(ready_summary.get("settled")),
            "echo_marker_displayed": bool(echo_summary.get("settled")),
            "controller_new_live": _live_process(controller["process"]["pid"], controller["process"]["start"]),
        }
        info = {"checks": checks, "matched": all(checks.values()), "current_agents": current_agents["agents"], "baseline_agents": baseline["agents"]["agents"]}
        self.save("stage3-direct-attach.json", json.dumps(info, indent=2, default=str) + "\n")
        if not all(checks.values()):
            raise AssertionError("PICK-ONE direct attach outcome contradicted: " + json.dumps(info, indent=2, default=str))
        return info


class PickOneRuntimeBase(PickOneRuntimeMixin, LaunchRepeatRuntime):
    pass
