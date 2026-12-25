"""PICK-CANCEL support: browse real picker previews, cancel, preserve live runs."""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from tests.hp.launch_repeat_support import LaunchRepeatRuntime
from tests.hp.pick_multi_support import PickMultiRuntimeMixin
from tests.hp.place_a_support import SetupError, _live_process, strip_ansi


class PickCancelRuntimeMixin(PickMultiRuntimeMixin):
    def _init_pick_cancel(self) -> None:
        self._init_pick_multi()

    def _write_pick_cancel_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "pick_cancel_support.py",
            self.repo / "tests" / "hp" / "test_pick_cancel.py",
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
            "pick-cancel-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "pick_cancel_files_sha256": extra,
                    "scenario": "PICK-CANCEL",
                },
                indent=2,
            )
            + "\n",
        )

    def cancel_picker_and_wait_for_shell(self, origin, label: str) -> dict[str, Any]:
        self.picker_key(origin, "esc", f"{label}-cancel")
        closed_text, _ = self.wait_origin_text_predicate(
            f"{label}-picker-closed",
            lambda text: "hp: select an original live run" not in text,
            "picker closed after Esc",
        )
        shell_marker = f"HPCANCELSHELL{self.token.upper()}Z"
        self.submit_line(origin, f"echo {shell_marker}", f"{label}-shell-marker-input")
        shell_text, _ = self.wait_origin_text_predicate(
            f"{label}-shell-visible",
            lambda text: shell_marker in text,
            "usable origin shell after picker cancel",
        )
        info = {
            "cancel_key": "esc",
            "picker_closed": "hp: select an original live run" not in closed_text,
            "shell_marker": shell_marker,
            "shell_marker_visible": shell_marker in shell_text,
            "origin_text": shell_text,
        }
        info["matched"] = bool(info["picker_closed"] and info["shell_marker_visible"])
        self.save(f"{label}-cancel-result.json", json.dumps(info, indent=2) + "\n")
        return info

    def post_cancel_observation(
        self,
        label: str,
        origin,
        state_a: dict[str, Any],
        state_b: dict[str, Any],
        baseline: dict[str, Any],
        sub_start_seq: int,
    ) -> dict[str, Any]:
        base = self.browse_noninterference(label, origin, state_a, state_b, baseline, sub_start_seq)
        records = self.read_fixture_records()
        rec_a = next((r for r in records if r.get("role") == "A"), {})
        rec_b = next((r for r in records if r.get("role") == "B"), {})
        pa, pb = state_a["run"]["pane_id"], state_b["run"]["pane_id"]
        association = {}
        for role, state, rec in (("A", state_a, rec_a), ("B", state_b, rec_b)):
            run_doc = self._read_json(state["path"] / "run.json") or {}
            ready = self._read_json(state["path"] / "ready.json") or {}
            expected_child = state["ready"]["child"]
            expected_supervisor = state["ready"]["supervisor"]
            association[role] = {
                "run_id_same": run_doc.get("id") == state["run"]["id"],
                "name_same": run_doc.get("name") == state["run"]["name"],
                "pane_same": run_doc.get("pane_id") == state["run"]["pane_id"],
                "tab_same": run_doc.get("tab_id") == state["run"]["tab_id"],
                "terminal_same": run_doc.get("terminal_id") == state["run"]["terminal_id"],
                "origin_tab_same": run_doc.get("origin_tab_id") == origin.tab_id,
                "ready_child_same": ready.get("child") == expected_child,
                "ready_supervisor_same": ready.get("supervisor") == expected_supervisor,
                "no_result": not (state["path"] / "result.json").exists(),
                "no_withdrawn": not (state["path"] / "withdrawn.json").exists(),
                "controller_absent": self._read_json(state["path"] / "controller.json") is None,
                "fixture_live": _live_process(rec.get("pid"), rec.get("start")),
                "fixture_input_count": rec.get("input_count"),
            }
        agents_payload = self.socket_call(f"{label}-agent-list", "agent.list", {})
        from tests.hp.place_a_support import _result
        agents = _result(agents_payload).get("agents", [])
        _, marker_a_text = self.pane_read(f"{label}-backing-A-screen", pa, fmt="text")
        _, marker_b_text = self.pane_read(f"{label}-backing-B-screen", pb, fmt="text")
        extra = {
            "association": association,
            "agents": agents,
            "agent_count_two": len(agents) == 2,
            "agent_panes_are_A_B": sorted(a.get("pane_id") for a in agents) == sorted([pa, pb]),
            "backing_A_marker_present": self.alpha_marker in marker_a_text,
            "backing_B_marker_present": self.beta_marker in marker_b_text,
            "B_update_still_absent": self.beta_update not in marker_b_text,
            "baseline_identity_preserved": all(
                association[role][key]
                for role in ("A", "B")
                for key in (
                    "run_id_same", "name_same", "pane_same", "tab_same", "terminal_same",
                    "origin_tab_same", "ready_child_same", "ready_supervisor_same",
                    "no_result", "no_withdrawn", "controller_absent", "fixture_live",
                )
            ),
        }
        extra["input_counts_zero"] = association["A"]["fixture_input_count"] == 0 and association["B"]["fixture_input_count"] == 0
        extra["matched"] = bool(
            base.get("matched") and extra["baseline_identity_preserved"] and extra["input_counts_zero"]
            and extra["agent_count_two"] and extra["agent_panes_are_A_B"]
            and extra["backing_A_marker_present"] and extra["backing_B_marker_present"]
            and extra["B_update_still_absent"]
        )
        info = {"base": base, **extra}
        self.save(f"{label}-post-cancel.json", json.dumps(info, indent=2, default=str) + "\n")
        return info


class PickCancelRuntimeBase(PickCancelRuntimeMixin, LaunchRepeatRuntime):
    pass
