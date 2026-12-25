"""ORDER-EDITOR-GONE support: ordering helper survives owning editor exit.

Extends the retained real original-Herdr-TUI/private-tmux/public-API/procfs/
rendered-screen harness with a real clean Neovim Terminal-mode origin, one
positively owned backing agent launched from that editor, a real Neovim exit,
and a later ordinary Logs tab creation. No mock backend, fake helper, product
instrumentation, or synthetic ordering/health is used.
"""
from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from tests.hp.label_support import expected_backing_label
from tests.hp.order_create_support import OrderCreateRuntime
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _json_envelope,
    _live_process,
    _process_stat,
    _result,
    _tab_from,
    _pane_from,
)


class OrderEditorGoneRuntime(OrderCreateRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.nvim_record: dict[str, Any] | None = None
        self._write_order_editor_gone_identity()

    def _write_order_editor_gone_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "order_editor_gone_support.py",
            self.repo / "tests" / "hp" / "test_order_editor_gone.py",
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
            "order-editor-gone-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "order_editor_gone_files_sha256": extra,
                    "scenario": "ORDER-EDITOR-GONE",
                },
                indent=2,
            )
            + "\n",
        )

    def record_neovim_before_exit(self, label: str) -> dict[str, Any]:
        callback = self.callback or {}
        pid = int(callback["nvim_pid"])
        job_pid = int(callback.get("job_pid") or 0)
        stat = _process_stat(pid)
        job_stat = _process_stat(job_pid) if job_pid else None
        if not stat:
            raise SetupError(f"{label}: recorded Neovim PID {pid} not live")
        record = {
            "nvim_pid": pid,
            "nvim_start": stat["start"],
            "nvim_comm": stat.get("comm"),
            "nvim_live_before": _live_process(pid, stat["start"]),
            "job_pid": job_pid,
            "job_start": job_stat.get("start") if job_stat else None,
            "job_live_before": _live_process(job_pid, job_stat.get("start")) if job_stat else False,
            "callback": callback,
        }
        self.nvim_record = record
        self.save(f"{label}-nvim-before-exit.json", json.dumps(record, indent=2, default=str) + "\n")
        if not record["nvim_live_before"] or not record["job_live_before"]:
            raise SetupError(f"{label}: recorded Neovim/job identity not live before exit")
        return record

    def exit_owning_neovim(self, origin: Origin, label: str) -> dict[str, Any]:
        if self.nvim_record is None:
            raise SetupError(f"{label}: Neovim identity not recorded before exit")
        rec = self.nvim_record
        pid = int(rec["nvim_pid"])
        start = rec["nvim_start"]
        os.kill(pid, signal.SIGTERM)
        deadline = Deadline(self.MAX_WAIT)
        gone = False
        while deadline.remaining() > 0:
            if not _live_process(pid, start):
                gone = True
                break
            deadline.sleep(0.2)
        if not gone:
            raise SetupError(f"{label}: owning Neovim PID {pid} did not exit after SIGTERM")
        # Confirm origin pane returned to an ordinary usable outer shell and
        # bind that marker for later preservation comparison.
        marker = f"HpOegShell{self.run_id.upper()}Z"
        self.submit_line(origin, f"echo {marker}", f"{label}-shell-echo")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_text = ""
        marker_present = False
        while deadline.remaining() > 0:
            index += 1
            _, last_text = self.pane_read(f"{label}-pane-{index:02}", origin.pane_id, fmt="text")
            outer = self.tmux_capture(f"{label}-outer-{index:02}", allow_failure=True)
            outer_text = __import__("tests.hp.place_a_support", fromlist=["strip_ansi"]).strip_ansi(outer.stdout)
            if marker in last_text and marker in outer_text:
                marker_present = True
                break
            deadline.sleep(0.25)
        if not marker_present:
            raise SetupError(f"{label}: origin shell did not return/use after Neovim exit")
        info = self._process_info(f"{label}-process", origin.pane_id)
        foreground = info.get("foreground_processes") or []
        nvim_foreground = any(
            str(proc.get("pid")) == str(pid)
            or "nvim" in str(proc.get("name", "")).lower()
            or any("nvim" in part for part in (proc.get("argv") or []))
            for proc in foreground
        )
        result = {
            "nvim_pid": pid,
            "nvim_start": start,
            "nvim_absent": not _live_process(pid, start),
            "job_pid": rec.get("job_pid"),
            "job_start": rec.get("job_start"),
            "job_absent": not _live_process(rec.get("job_pid"), rec.get("job_start")) if rec.get("job_pid") else True,
            "shell_marker": marker,
            "shell_marker_pane": marker in last_text,
            "shell_marker_outer": marker in outer_text,
            "origin_process_after": info,
            "nvim_not_foreground": not nvim_foreground,
            "origin_shell_pid": info.get("shell_pid"),
            "origin_shell_live": bool(info.get("shell_pid") and _live_process(info.get("shell_pid"))),
            "time": time.time(),
        }
        result["matched"] = bool(
            result["nvim_absent"]
            and result["job_absent"]
            and result["shell_marker_pane"]
            and result["shell_marker_outer"]
            and result["nvim_not_foreground"]
            and result["origin_shell_live"]
        )
        self.save(f"{label}-neovim-exit.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise SetupError(f"{label}: Neovim exit/origin shell return not established: {json.dumps({k:v for k,v in result.items() if k in ('nvim_absent','job_absent','shell_marker_pane','shell_marker_outer','nvim_not_foreground','origin_shell_live')})}")
        self.editor_shell_marker = marker
        return result

    def capture_baseline_single(
        self,
        E: Origin,
        state_a: dict[str, Any],
        rec_a: dict[str, Any],
        marker_e: str,
        baseline_after: float,
        nvim_exit: dict[str, Any],
    ) -> dict[str, Any]:
        workspace_id = E.workspace_id
        helper = self.wait_live_helper("order-editor-gone-baseline")
        focus = self.focus_tab_and_observe(E, "order-editor-gone-baseline-focus")
        reconcile = self.wait_reconcile_healthy(baseline_after, "order-editor-gone-baseline")
        target = [E.tab_id, state_a["run"]["tab_id"]]
        baseline_order = self.wait_order_target(workspace_id, target, "order-editor-gone-baseline")
        public = self.public_state("order-editor-gone-baseline", E)
        e_state = self.targeted_origin("order-editor-gone-baseline-e", E, marker_e)
        a_state = self.capture_side("order-editor-gone-baseline-a", E, state_a, rec_a, self.alpha_marker)
        associations = self.associations_now()
        records = self.read_fixture_records()
        baseline = {
            "workspace_id": workspace_id,
            "ordered_ids": [t.get("tab_id") for t in baseline_order["tabs"]],
            "tabs": baseline_order["tabs"],
            "E": e_state,
            "A": a_state,
            "helper": helper,
            "reconcile": reconcile,
            "public": public,
            "public_projection": self.public_projection(public),
            "agent_identities": self.agent_identities(public["agents"]),
            "stable_private": self.stable_private(),
            "owned_hp_processes": self.owned_hp_processes(),
            "fixture_records": records,
            "fixture_input_counts": {"A": rec_a.get("input_count")},
            "associations": associations,
            "focus": focus,
            "selected_focus": focus["focus"],
            "origin_styles": focus["styles"],
            "run_dirs_count": len(self._run_dirs()),
            "startup_records_count": len(self.startup_files()),
            "trigger_absent": not self.pick_trigger.exists(),
            "nvim_exit": nvim_exit,
        }
        self.save("order-editor-gone-stage1-baseline.json", json.dumps(baseline, indent=2, default=str) + "\n")
        run_cmd = state_a["run"].get("command")
        e_not_dedicated = self._command_key(e_state["layout_command"]) != self._command_key(run_cmd)
        checks = {
            "e_ordinary": E.tab_id != state_a["run"]["tab_id"],
            "e_layout_not_dedicated": e_not_dedicated,
            "e_shell_not_supervisor": e_state["process"].get("shell_pid") != state_a["ready"]["supervisor"].get("pid"),
            "e_marker_present": e_state["marker_present"] is True,
            "a_positive_ownership": (
                a_state["tab"].get("tab_id") == a_state["run"].get("tab_id")
                and a_state["tab"].get("workspace_id") == workspace_id
                and a_state["pane"].get("pane_id") == a_state["run"].get("pane_id")
                and a_state["pane"].get("tab_id") == a_state["run"].get("tab_id")
                and a_state["pane"].get("terminal_id") == a_state["run"].get("terminal_id")
                and a_state["layout_command"] == run_cmd
                and a_state["ready"]["supervisor"]["pid"] == a_state["process"].get("shell_pid")
                and a_state["child_live"] and a_state["supervisor_live"] and a_state["fixture_live"]
                and len([e for e in associations if e.get("run_id") == a_state["run"].get("id") and e.get("origin_tab_id") == E.tab_id]) == 1
            ),
            "a_backing_label_exact": a_state["tab"].get("label") == expected_backing_label(E.label),
            "baseline_order": baseline["ordered_ids"] == target,
            "helper_owned_live": bool(helper.get("owned_live")),
            "reconcile_healthy": reconcile.get("ok") is True and float(reconcile.get("time", 0)) > baseline_after,
            "a_side_live": a_state["child_live"] and a_state["supervisor_live"] and a_state["fixture_live"],
            "a_controller_absent": not a_state["controller_present"],
            "exactly_one_run": baseline["run_dirs_count"] == 1 and baseline["startup_records_count"] == 1,
            "one_fixture_record": len(records) == 1,
            "zero_fixture_input": baseline["fixture_input_counts"] == {"A": 0},
            "trigger_absent": baseline["trigger_absent"],
            "selected_ordinary_focus": baseline["selected_focus"] == [workspace_id, E.tab_id, E.pane_id],
            "origin_style_present": bool(focus["styles"]),
            "origin_selected_by_render": focus.get("selected_by_render") is True,
            "nvim_gone": nvim_exit.get("nvim_absent") is True and nvim_exit.get("nvim_not_foreground") is True,
        }
        baseline["checks"] = checks
        baseline["matched"] = all(checks.values())
        self.save("order-editor-gone-stage1-checks.json", json.dumps(checks, indent=2, default=str) + "\n")
        if not baseline["matched"]:
            raise SetupError("ORDER-EDITOR-GONE baseline not established: " + json.dumps({k: v for k, v in checks.items() if not v}, default=str))
        return baseline

    def capture_post_single(self, label: str, E: Origin, state_a: dict[str, Any], rec_a: dict[str, Any], marker_e: str, logs: dict[str, Any]) -> dict[str, Any]:
        workspace_id = E.workspace_id
        tabs = self.tab_list(f"{label}-tabs", workspace_id)
        public = self.public_state(label, E)
        focus = self.observe_focus_no_mutation(E, f"{label}-focus")
        e_state = self.targeted_origin(f"{label}-e", E, marker_e)
        logs_origin = Origin(workspace_id=workspace_id, workspace_label="", tab_id=logs["tab_id"], label="Logs", pane_id=logs["root_pane_id"], terminal_id=logs["terminal_id"])
        logs_state = self.targeted_origin(f"{label}-logs", logs_origin)
        a_state = self.capture_side(f"{label}-a", E, state_a, rec_a, self.alpha_marker)
        helper = self.inspect_helper(f"{label}-helper")
        records = self.read_fixture_records()
        associations = self.associations_now()
        nvim = self.nvim_record or {}
        return {
            "label": label,
            "time": time.time(),
            "ordered_ids": [t.get("tab_id") for t in tabs],
            "tabs": tabs,
            "public": public,
            "public_projection": self.public_projection(public),
            "agent_identities": self.agent_identities(public["agents"]),
            "selected_focus": focus["focus"],
            "origin_styles": focus["styles"],
            "origin_selected_by_render": focus.get("selected_by_render"),
            "E": e_state,
            "Logs": logs_state,
            "A": a_state,
            "helper": helper,
            "stable_private": self.stable_private(),
            "owned_hp_processes": self.owned_hp_processes(),
            "fixture_records": records,
            "associations": associations,
            "run_dirs_count": len(self._run_dirs()),
            "startup_records_count": len(self.startup_files()),
            "result_files_absent": not any(p.is_file() for e in self._runs() for p in (e["path"] / "result.json", e["path"] / "withdrawn.json", e["path"] / "failure.json")),
            "trigger_absent": not self.pick_trigger.exists(),
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
            "nvim_absent": not _live_process(nvim.get("nvim_pid"), nvim.get("nvim_start")) if nvim.get("nvim_pid") else False,
            "nvim_foreground": any(
                str(proc.get("pid")) == str(nvim.get("nvim_pid")) or "nvim" in str(proc.get("name", "")).lower() or any("nvim" in part for part in (proc.get("argv") or []))
                for proc in (e_state["process"].get("foreground_processes") or [])
            ),
        }

    @staticmethod
    def _stable_public(state: dict[str, Any]) -> dict[str, Any]:
        snap = state["snapshot"]
        return {
            "focused_workspace_id": snap.get("focused_workspace_id"),
            "focused_tab_id": snap.get("focused_tab_id"),
            "focused_pane_id": snap.get("focused_pane_id"),
            "tabs": sorted([{k: t.get(k) for k in ("tab_id", "workspace_id", "label", "number", "pane_count", "focused")} for t in state["tabs"]], key=lambda x: str(x.get("tab_id"))),
            "panes": sorted([{k: p.get(k) for k in ("pane_id", "workspace_id", "tab_id", "terminal_id", "cwd", "foreground_cwd", "focused")} for p in state["panes"]], key=lambda x: str(x.get("pane_id"))),
            "workspaces": sorted([{k: w.get(k) for k in ("workspace_id", "label", "number", "active_tab_id", "tab_count", "pane_count")} for w in state["workspaces"]], key=lambda x: str(x.get("workspace_id"))),
        }

    def settle_and_observe_single(self, E: Origin, state_a: dict[str, Any], rec_a: dict[str, Any], marker_e: str, logs: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
        workspace_id = E.workspace_id
        target = [E.tab_id, logs["tab_id"], state_a["run"]["tab_id"]]
        helper_before = self.helper_record or baseline["helper"]
        helper_identity_before = helper_before.get("process")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        settled = None
        last_ids: list[str] = []
        while deadline.remaining() > 0:
            index += 1
            tabs = self.tab_list(f"order-editor-gone-settle-{index:03}-tabs", workspace_id)
            ids = [t.get("tab_id") for t in tabs]
            last_ids = ids
            status = self.read_reconcile_status()
            healthy = bool(isinstance(status, dict) and status.get("ok") is True and isinstance(status.get("time"), (int, float)) and float(status["time"]) > max(float(baseline["reconcile"]["time"]), float(logs["before_time"])))
            helper_now = self.inspect_helper(f"order-editor-gone-settle-{index:03}-helper")
            self.log(f"order-editor-gone settle poll={index} ids={ids} healthy={healthy} helper_owned={helper_now.get('owned_live')}")
            if ids == target and healthy and helper_now.get("owned_live") and helper_now.get("process") == helper_identity_before:
                settled = {"index": index, "tabs": tabs, "ids": ids, "reconcile": status, "helper": helper_now}
                self.save("order-editor-gone-settle-reached.json", json.dumps(settled, indent=2, default=str) + "\n")
                break
            deadline.sleep(0.5)
        if settled is None:
            self.save("order-editor-gone-settle-timeout-last-ids.json", json.dumps(last_ids, indent=2) + "\n")
            raise SetupError(f"ORDER-EDITOR-GONE did not settle to {target}; last={last_ids}")
        window_start = time.monotonic()
        reads = []
        stable_index = 0
        while True:
            stable_index += 1
            tabs = self.tab_list(f"order-editor-gone-stable-{stable_index:02}-tabs", workspace_id)
            ids = [t.get("tab_id") for t in tabs]
            helper_now = self.inspect_helper(f"order-editor-gone-stable-{stable_index:02}-helper")
            read = {"index": stable_index, "time": time.time(), "ids": ids, "tabs": tabs, "helper_owned": helper_now.get("owned_live"), "helper_process": helper_now.get("process"), "orders_match": ids == target}
            reads.append(read)
            if (time.monotonic() - window_start) >= 2.5 and stable_index >= 3:
                break
            time.sleep(0.6)
        window_checks = {"all_target_order": all(r["orders_match"] for r in reads), "at_least_three": len(reads) >= 3, "span_at_least_2_5s": (reads[-1]["time"] - reads[0]["time"]) >= 2.5, "helper_same_live": all(r["helper_owned"] and r["helper_process"] == helper_identity_before for r in reads)}
        window = {"reads": reads, "checks": window_checks, "matched": all(window_checks.values())}
        self.save("order-editor-gone-stage3-settled-window.json", json.dumps(window, indent=2, default=str) + "\n")
        if not window["matched"]:
            raise AssertionError("ORDER-EDITOR-GONE settled window mismatch: " + json.dumps({k: v for k, v in window_checks.items() if not v}))
        post1 = self.capture_post_single("order-editor-gone-post1", E, state_a, rec_a, marker_e, logs)
        time.sleep(1.2)
        post2 = self.capture_post_single("order-editor-gone-post2", E, state_a, rec_a, marker_e, logs)
        checks, outcome = self.evaluate_single(E, state_a, rec_a, logs, settled, window, baseline, post1, post2)
        self.save("order-editor-gone-outcome-observations.json", json.dumps(outcome, indent=2, default=str) + "\n")
        if not outcome["matched"]:
            raise AssertionError("ORDER-EDITOR-GONE outcome mismatch: " + json.dumps({k: v for k, v in checks.items() if not v}, default=str))
        return outcome

    def evaluate_single(self, E: Origin, state_a: dict[str, Any], rec_a: dict[str, Any], logs: dict[str, Any], settled: dict[str, Any], window: dict[str, Any], baseline: dict[str, Any], post1: dict[str, Any], post2: dict[str, Any]) -> tuple[dict[str, bool], dict[str, Any]]:
        workspace_id = E.workspace_id
        target = [E.tab_id, logs["tab_id"], state_a["run"]["tab_id"]]
        checks: dict[str, bool] = {
            "stage4_target_order_settled": settled["ids"] == target,
            "stage4_later_healthy_reconcile": settled["reconcile"].get("ok") is True and float(settled["reconcile"].get("time", 0)) > max(float(baseline["reconcile"]["time"]), float(logs["before_time"])),
            "stage4_stable_window_matched": window["matched"],
            "stage4_helper_same_live": settled["helper"].get("owned_live") is True and settled["helper"].get("process") == baseline["helper"].get("process"),
            "stage3_logs_created_after_editor_exit": logs["before_time"] > baseline["nvim_exit"].get("time", 0),
            "stage3_immediate_order_has_new_logs": logs["immediate_order"] == [E.tab_id, state_a["run"]["tab_id"], logs["tab_id"]],
        }
        for label, post in (("post1", post1), ("post2", post2)):
            checks[f"{label}_order_exact"] = post["ordered_ids"] == target
            checks[f"{label}_e_identity"] = (
                post["E"]["tab"].get("tab_id") == baseline["E"]["tab"].get("tab_id")
                and post["E"]["tab"].get("workspace_id") == baseline["E"]["tab"].get("workspace_id")
                and post["E"]["tab"].get("label") == baseline["E"]["tab"].get("label")
                and post["E"]["pane"].get("pane_id") == baseline["E"]["pane"].get("pane_id")
                and post["E"]["pane"].get("tab_id") == baseline["E"]["pane"].get("tab_id")
                and post["E"]["pane"].get("terminal_id") == baseline["E"]["pane"].get("terminal_id")
                and post["E"]["process"].get("shell_pid") == baseline["E"]["process"].get("shell_pid")
                and post["E"]["marker_present"] is True
                and post["E"]["layout_shape"] == baseline["E"]["layout_shape"]
            )
            checks[f"{label}_logs_identity"] = (
                post["Logs"]["tab"].get("tab_id") == logs["tab_id"]
                and post["Logs"]["tab"].get("workspace_id") == workspace_id
                and post["Logs"]["tab"].get("label") == "Logs"
                and post["Logs"]["pane"].get("pane_id") == logs["root_pane_id"]
                and post["Logs"]["pane"].get("tab_id") == logs["tab_id"]
                and post["Logs"]["pane"].get("terminal_id") == logs["terminal_id"]
                and post["Logs"]["process"].get("shell_pid") == logs["process"].get("shell_pid")
                and self._command_key(post["Logs"]["layout_command"]) != self._command_key(state_a["run"].get("command"))
                and not any(e.get("tab_id") == logs["tab_id"] for e in post["associations"])
            )
            checks[f"{label}_a_identity_live"] = (
                post["A"]["tab"].get("tab_id") == baseline["A"]["tab"].get("tab_id")
                and post["A"]["pane"].get("pane_id") == baseline["A"]["pane"].get("pane_id")
                and post["A"]["pane"].get("terminal_id") == baseline["A"]["pane"].get("terminal_id")
                and post["A"]["tab"].get("workspace_id") == baseline["A"]["tab"].get("workspace_id")
                and post["A"]["tab"].get("label") == baseline["A"]["tab"].get("label")
                and post["A"]["layout_command"] == baseline["A"]["layout_command"]
                and post["A"]["layout_shape"] == baseline["A"]["layout_shape"]
                and post["A"]["marker_present"] is True
                and post["A"]["child_live"] is True
                and post["A"]["supervisor_live"] is True
                and post["A"]["fixture_live"] is True
                and post["A"]["ready"]["child"] == baseline["A"]["ready"]["child"]
                and post["A"]["ready"]["supervisor"] == baseline["A"]["ready"]["supervisor"]
                and post["A"]["fixture"] == baseline["A"]["fixture"]
                and post["A"]["controller_present"] is False
                and not (post["A"]["result_exists"] or post["A"]["withdrawn_exists"] or post["A"]["failure_exists"])
            )
            checks[f"{label}_associations_preserved"] = post["associations"] == baseline["associations"]
            checks[f"{label}_stable_private_preserved"] = post["stable_private"] == baseline["stable_private"]
            checks[f"{label}_owned_hp_processes_preserved"] = post["owned_hp_processes"] == baseline["owned_hp_processes"]
            checks[f"{label}_fixture_records_preserved"] = post["fixture_records"] == baseline["fixture_records"] and len(post["fixture_records"]) == 1
            checks[f"{label}_fixture_zero_input"] = all(int(r.get("input_count", -1)) == 0 and r.get("echoes") == [] for r in post["fixture_records"])
            checks[f"{label}_helper_same_live"] = post["helper"].get("owned_live") is True and post["helper"].get("process") == baseline["helper"].get("process")
            checks[f"{label}_counts_preserved"] = post["run_dirs_count"] == 1 and post["startup_records_count"] == 1
            checks[f"{label}_no_result_withdrawn_failure"] = post["result_files_absent"] is True
            checks[f"{label}_focus_retained"] = post["selected_focus"] == baseline["selected_focus"] == [workspace_id, E.tab_id, E.pane_id]
            checks[f"{label}_origin_style_retained"] = post["origin_styles"] == baseline["origin_styles"] and bool(post["origin_styles"]) and post.get("origin_selected_by_render") is True
            checks[f"{label}_agent_identities_preserved"] = post["agent_identities"] == baseline["agent_identities"]
            checks[f"{label}_trigger_decoy_sentinel_absent"] = post["trigger_absent"] and not post["decoy_invoked"] and not post["sentinel_exists"]
            checks[f"{label}_nvim_absent"] = post["nvim_absent"] is True and post["nvim_foreground"] is False
            checks[f"{label}_public_stable_without_order"] = self._stable_public(post["public"]) == self._stable_public(post1["public"])
        outcome = {
            "checks": checks,
            "matched": all(checks.values()),
            "target_ids": target,
            "baseline_order": baseline["ordered_ids"],
            "initial_logs_order": logs["immediate_order"],
            "settled_order": settled["ids"],
            "stable_reads": [r["ids"] for r in window["reads"]],
            "post1_order": post1["ordered_ids"],
            "post2_order": post2["ordered_ids"],
            "baseline_selected_focus": baseline["selected_focus"],
            "post1_selected_focus": post1["selected_focus"],
            "post2_selected_focus": post2["selected_focus"],
            "baseline_origin_styles": baseline["origin_styles"],
            "post1_origin_styles": post1["origin_styles"],
            "post2_origin_styles": post2["origin_styles"],
            "helper_identity": baseline["helper"].get("process"),
            "baseline_reconcile_time": baseline["reconcile"].get("time"),
            "creation_time": logs["before_time"],
            "settled_reconcile_time": settled["reconcile"].get("time"),
            "nvim_exit": baseline.get("nvim_exit"),
        }
        return checks, outcome
