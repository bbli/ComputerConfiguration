"""ORDER-DRAG support: manual drag of a positively owned backing is corrected.

Reuses the retained real original-Herdr-TUI/private-tmux/public-API/procfs/
rendered-screen harness. No mock backend, fake helper, fake agent, or product
instrumentation is used.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path
from typing import Any

from tests.hp.order_create_support import OrderCreateRuntime
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _json_envelope,
    _live_process,
    _snapshot_from,
)
from tests.hp.rename_backing_support import BackingEventsSubscription


def _find_tab_id_lists(value: Any) -> list[list[str]]:
    found: list[list[str]] = []
    if isinstance(value, list):
        if value and all(isinstance(item, dict) and item.get("tab_id") and "label" in item for item in value):
            found.append([str(item["tab_id"]) for item in value])
        for item in value:
            found.extend(_find_tab_id_lists(item))
    elif isinstance(value, dict):
        for item in value.values():
            found.extend(_find_tab_id_lists(item))
    return found


class OrderDragRuntime(OrderCreateRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.subscription_closed = False
        self._write_order_drag_identity()

    def _write_order_drag_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for rel in (
            "tests/hp/order_drag_support.py",
            "tests/hp/test_order_drag.py",
        ):
            path = self.repo / rel
            if path.is_file():
                extra[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True
            ).strip()
        except Exception:
            head = None
        self.save(
            "order-drag-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "order_drag_files_sha256": extra,
                    "scenario": "ORDER-DRAG",
                },
                indent=2,
            )
            + "\n",
        )

    def capture_drag_baseline(
        self,
        E: Origin,
        U: Origin,
        state_a: dict[str, Any],
        state_b: dict[str, Any],
        rec_a: dict[str, Any],
        rec_b: dict[str, Any],
        marker_e: str,
        marker_u: str,
        baseline_after: float,
    ) -> dict[str, Any]:
        workspace_id = E.workspace_id
        helper = self.wait_live_helper("order-drag-baseline")
        focus = self.focus_tab_and_observe(E, "order-drag-baseline-focus")
        reconcile = self.wait_reconcile_healthy(baseline_after, "order-drag-baseline")
        target = [E.tab_id, U.tab_id, state_a["run"]["tab_id"], state_b["run"]["tab_id"]]
        baseline_order = self.wait_order_target(workspace_id, target, "order-drag-baseline")
        public = self.public_state("order-drag-baseline", E)
        e_state = self.targeted_origin("order-drag-baseline-e", E, marker_e)
        u_state = self.targeted_origin("order-drag-baseline-u", U, marker_u)
        a_state = self.capture_side("order-drag-baseline-a", E, state_a, rec_a, self.alpha_marker)
        b_state = self.capture_side("order-drag-baseline-b", U, state_b, rec_b, self.beta_marker)
        associations = self.associations_now()
        records = self.read_fixture_records()
        baseline = {
            "workspace_id": workspace_id,
            "ordered_ids": [t.get("tab_id") for t in baseline_order["tabs"]],
            "tabs": baseline_order["tabs"],
            "E": e_state,
            "U": u_state,
            "A": a_state,
            "B": b_state,
            "helper": helper,
            "reconcile": reconcile,
            "public": public,
            "public_projection": self.public_projection(public),
            "agent_identities": self.agent_identities(public["agents"]),
            "stable_private": self.stable_private(),
            "owned_hp_processes": self.owned_hp_processes(),
            "fixture_records": records,
            "fixture_input_counts": {"A": rec_a.get("input_count"), "B": rec_b.get("input_count")},
            "associations": associations,
            "focus": focus,
            "selected_focus": focus["focus"],
            "origin_styles": focus["styles"],
            "run_dirs_count": len(self._run_dirs()),
            "startup_records_count": len(self.startup_files()),
            "trigger_absent": not self.pick_trigger.exists(),
        }
        self.save("order-drag-stage1-baseline.json", json.dumps(baseline, indent=2, default=str) + "\n")
        checks = self._ownership_checks(E, U, a_state, b_state, associations)
        run_commands = {
            self._command_key(a_state["run"].get("command")),
            self._command_key(b_state["run"].get("command")),
        }
        checks.update(
            {
                "u_layout_not_dedicated": self._command_key(u_state["layout_command"]) not in run_commands,
                "e_layout_not_dedicated": self._command_key(e_state["layout_command"]) not in run_commands,
                "u_shell_not_dedicated_supervisor": u_state["process"].get("shell_pid")
                not in {a_state["ready"]["supervisor"]["pid"], b_state["ready"]["supervisor"]["pid"]},
                "e_shell_not_dedicated_supervisor": e_state["process"].get("shell_pid")
                not in {a_state["ready"]["supervisor"]["pid"], b_state["ready"]["supervisor"]["pid"]},
                "baseline_order": baseline["ordered_ids"] == target,
                "helper_owned_live": bool(helper.get("owned_live")),
                "reconcile_healthy": reconcile.get("ok") is True
                and float(reconcile.get("time", 0)) > baseline_after,
                "e_ordinary": E.tab_id not in {a_state["tab"]["tab_id"], b_state["tab"]["tab_id"]},
                "u_ordinary_labelled_logs": U.label == "Logs" and u_state["tab"].get("label") == "Logs",
                "u_marker_present": u_state["marker_present"],
                "e_marker_present": e_state["marker_present"],
                "a_side_live": a_state["child_live"] and a_state["supervisor_live"] and a_state["fixture_live"],
                "b_side_live": b_state["child_live"] and b_state["supervisor_live"] and b_state["fixture_live"],
                "a_controller_absent": not a_state["controller_present"],
                "b_controller_absent": not b_state["controller_present"],
                "exactly_two_runs": baseline["run_dirs_count"] == 2 and baseline["startup_records_count"] == 2,
                "two_fixture_records": len(records) == 2,
                "zero_fixture_input": baseline["fixture_input_counts"] == {"A": 0, "B": 0},
                "trigger_absent": baseline["trigger_absent"],
                "selected_ordinary_focus": baseline["selected_focus"] == [workspace_id, E.tab_id, E.pane_id],
                "origin_style_present": bool(focus["styles"]),
                "origin_selected_by_render": focus.get("selected_by_render") is True,
            }
        )
        baseline["checks"] = checks
        baseline["matched"] = all(checks.values())
        self.save("order-drag-stage1-checks.json", json.dumps(checks, indent=2, default=str) + "\n")
        if not baseline["matched"]:
            raise SetupError(
                "ORDER-DRAG Stage 1 baseline not established: "
                + json.dumps({k: v for k, v in checks.items() if not v}, default=str)
            )
        return baseline

    def start_drag_subscription(self) -> dict[str, Any]:
        sub = BackingEventsSubscription(self)
        self.subscription = sub
        info = {
            "acked": sub.acked,
            "start_seq": sub.snapshot_seq(),
            "subscription_request": "rename-backing-event-subscription-request.json",
            "subscription_ack": "rename-backing-event-subscription-ack.json",
        }
        self.save("order-drag-stage2-subscription.json", json.dumps(info, indent=2) + "\n")
        if not sub.acked:
            raise SetupError("ORDER-DRAG event subscription was not acknowledged")
        return info

    def perform_drag(
        self,
        E: Origin,
        U: Origin,
        state_a: dict[str, Any],
        state_b: dict[str, Any],
        baseline: dict[str, Any],
        subscription_info: dict[str, Any],
    ) -> dict[str, Any]:
        workspace_id = E.workspace_id
        A = state_a["run"]["tab_id"]
        B = state_b["run"]["tab_id"]
        before_tabs = self.tab_list("order-drag-stimulus-before-tabs", workspace_id)
        before_ids = [t.get("tab_id") for t in before_tabs]
        expected_before = [E.tab_id, U.tab_id, A, B]
        if before_ids != expected_before:
            raise SetupError(f"ORDER-DRAG baseline order changed before drag: {before_ids}")
        sub = self.subscription
        assert sub is not None
        start_seq = sub.snapshot_seq()
        before_time = time.time()
        payload = self.socket_call(
            "order-drag-stimulus-move",
            "tab.move",
            {"tab_id": A, "insert_index": 1},
        )
        after_time = time.time()
        immediate_tabs = self.tab_list("order-drag-stimulus-immediate-tabs", workspace_id)
        immediate_ids = [t.get("tab_id") for t in immediate_tabs]

        def moved_a(entry: dict[str, Any]) -> bool:
            body = entry.get("payload", {})
            data = body.get("data", {}) if isinstance(body, dict) else {}
            return body.get("event") == "tab_moved" and data.get("tab_id") == A

        event = sub.wait_for(moved_a, start_seq, Deadline(5.0))
        response_orders = _find_tab_id_lists(payload)
        response_ids = max(response_orders, key=len) if response_orders else None
        event_orders = _find_tab_id_lists(event.get("payload", {})) if event else []
        event_ids = max(event_orders, key=len) if event_orders else None
        misordered = [E.tab_id, A, U.tab_id, B]
        checks = {
            "move_targeted_owned_a_before_logs": True,
            "move_response_ok": isinstance(payload, dict) and "error" not in payload,
            "response_misordered_or_event_committed": bool(
                response_ids == misordered
                or immediate_ids == misordered
                or event is not None
                or event_ids == misordered
            ),
            "immediate_read_fresh": bool(immediate_ids),
            "no_failed_or_noop": not (
                immediate_ids == before_ids and response_ids == before_ids and event is None
            ),
        }
        drag = {
            "before_time": before_time,
            "after_time": after_time,
            "subscription_start_seq": start_seq,
            "target_tab_id": A,
            "insert_index": 1,
            "request": {"method": "tab.move", "params": {"tab_id": A, "insert_index": 1}},
            "response": payload,
            "response_tab_orders": response_orders,
            "response_ids": response_ids,
            "before_ids": before_ids,
            "immediate_ids": immediate_ids,
            "immediate_tabs": immediate_tabs,
            "event": event,
            "event_ids": event_ids,
            "committed_misordered_ids": misordered,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("order-drag-stage2-drag.json", json.dumps(drag, indent=2, default=str) + "\n")
        self.save("order-drag-stage2-checks.json", json.dumps(checks, indent=2) + "\n")
        if not drag["matched"]:
            raise AssertionError("ORDER-DRAG Stage 2 committed drag not established: " + json.dumps(checks))
        return drag

    def _capture_drag_post(
        self,
        label: str,
        E: Origin,
        U: Origin,
        state_a: dict[str, Any],
        state_b: dict[str, Any],
        rec_a: dict[str, Any],
        rec_b: dict[str, Any],
        marker_e: str,
        marker_u: str,
        baseline: dict[str, Any],
        drag: dict[str, Any],
    ) -> dict[str, Any]:
        workspace_id = E.workspace_id
        tabs = self.tab_list(f"{label}-tabs", workspace_id)
        public = self.public_state(label, E)
        focus = self.observe_focus_no_mutation(E, f"{label}-focus")
        e_state = self.targeted_origin(f"{label}-e", E, marker_e)
        u_state = self.targeted_origin(f"{label}-u", U, marker_u)
        a_state = self.capture_side(f"{label}-a", E, state_a, rec_a, self.alpha_marker)
        b_state = self.capture_side(f"{label}-b", U, state_b, rec_b, self.beta_marker)
        helper = self.inspect_helper(f"{label}-helper")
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
            "U": u_state,
            "A": a_state,
            "B": b_state,
            "helper": helper,
            "stable_private": self.stable_private(),
            "owned_hp_processes": self.owned_hp_processes(),
            "fixture_records": self.read_fixture_records(),
            "associations": self.associations_now(),
            "run_dirs_count": len(self._run_dirs()),
            "startup_records_count": len(self.startup_files()),
            "result_files_absent": not any(
                p.is_file()
                for e in self._runs()
                for p in (e["path"] / "result.json", e["path"] / "withdrawn.json", e["path"] / "failure.json")
            ),
            "trigger_absent": not self.pick_trigger.exists(),
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
        }

    def settle_drag_and_observe(
        self,
        E: Origin,
        U: Origin,
        state_a: dict[str, Any],
        state_b: dict[str, Any],
        rec_a: dict[str, Any],
        rec_b: dict[str, Any],
        marker_e: str,
        marker_u: str,
        baseline: dict[str, Any],
        drag: dict[str, Any],
    ) -> dict[str, Any]:
        workspace_id = E.workspace_id
        target = [E.tab_id, U.tab_id, state_a["run"]["tab_id"], state_b["run"]["tab_id"]]
        helper_identity_before = (self.helper_record or baseline["helper"]).get("process")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        settled: dict[str, Any] | None = None
        last_ids: list[str] = []
        while deadline.remaining() > 0:
            index += 1
            tabs = self.tab_list(f"order-drag-settle-{index:03}-tabs", workspace_id)
            ids = [t.get("tab_id") for t in tabs]
            last_ids = ids
            status = self.read_reconcile_status()
            healthy = bool(
                isinstance(status, dict)
                and status.get("ok") is True
                and isinstance(status.get("time"), (int, float))
                and float(status["time"]) > max(float(baseline["reconcile"]["time"]), float(drag["after_time"]))
            )
            helper_now = self.inspect_helper(f"order-drag-settle-{index:03}-helper")
            snap = _snapshot_from(
                _json_envelope(
                    self.session_command(
                        f"order-drag-settle-{index:03}-snapshot", ["api", "snapshot"], allow_failure=False
                    ).stdout
                )
            )
            focus_now = [snap.get("focused_workspace_id"), snap.get("focused_tab_id"), snap.get("focused_pane_id")]
            self.log(
                f"order-drag settle poll={index} ids={ids} healthy={healthy} focus={focus_now} helper_owned={helper_now.get('owned_live')}"
            )
            if ids == target and healthy and helper_now.get("owned_live") and helper_now.get("process") == helper_identity_before:
                settled = {
                    "index": index,
                    "tabs": tabs,
                    "ids": ids,
                    "reconcile": status,
                    "helper": helper_now,
                    "focus": focus_now,
                }
                self.save("order-drag-settle-reached.json", json.dumps(settled, indent=2, default=str) + "\n")
                break
            deadline.sleep(0.5)
        if settled is None:
            self.save("order-drag-settle-timeout-last-ids.json", json.dumps(last_ids, indent=2) + "\n")
            raise AssertionError(f"ORDER-DRAG did not settle to target order {target}; last={last_ids}")

        window_start = time.monotonic()
        reads: list[dict[str, Any]] = []
        stable_index = 0
        while True:
            stable_index += 1
            tabs = self.tab_list(f"order-drag-stable-{stable_index:02}-tabs", workspace_id)
            ids = [t.get("tab_id") for t in tabs]
            helper_now = self.inspect_helper(f"order-drag-stable-{stable_index:02}-helper")
            snap = _snapshot_from(
                _json_envelope(
                    self.session_command(
                        f"order-drag-stable-{stable_index:02}-snapshot", ["api", "snapshot"], allow_failure=False
                    ).stdout
                )
            )
            focus_now = [snap.get("focused_workspace_id"), snap.get("focused_tab_id"), snap.get("focused_pane_id")]
            read = {
                "index": stable_index,
                "time": time.time(),
                "ids": ids,
                "tabs": tabs,
                "focus": focus_now,
                "helper_owned": helper_now.get("owned_live"),
                "helper_process": helper_now.get("process"),
                "orders_match": ids == target,
            }
            reads.append(read)
            if (time.monotonic() - window_start) >= 2.5 and stable_index >= 3:
                break
            time.sleep(0.6)
        window_checks = {
            "all_target_order": all(r["orders_match"] for r in reads),
            "at_least_three": len(reads) >= 3,
            "span_at_least_2_5s": (reads[-1]["time"] - reads[0]["time"]) >= 2.5,
            "helper_same_live": all(
                r["helper_owned"] and r["helper_process"] == helper_identity_before for r in reads
            ),
            "focus_origin_in_window": all(r["focus"] == [workspace_id, E.tab_id, E.pane_id] for r in reads),
        }
        window = {"reads": reads, "checks": window_checks, "matched": all(window_checks.values())}
        self.save("order-drag-stage3-settled-window.json", json.dumps(window, indent=2, default=str) + "\n")
        if not window["matched"]:
            raise AssertionError(
                "ORDER-DRAG settled window mismatch: "
                + json.dumps({k: v for k, v in window_checks.items() if not v})
            )

        post1 = self._capture_drag_post(
            "order-drag-post1", E, U, state_a, state_b, rec_a, rec_b, marker_e, marker_u, baseline, drag
        )
        time.sleep(1.2)
        post2 = self._capture_drag_post(
            "order-drag-post2", E, U, state_a, state_b, rec_a, rec_b, marker_e, marker_u, baseline, drag
        )
        events = self.assess_drag_events(E, drag)
        checks, outcome = self.evaluate_drag_outcome(
            E, U, state_a, state_b, rec_a, rec_b, drag, settled, window, baseline, post1, post2, events
        )
        self.save("order-drag-outcome-observations.json", json.dumps(outcome, indent=2, default=str) + "\n")
        if not outcome["matched"]:
            raise AssertionError(
                "ORDER-DRAG Stage 3/4 outcome mismatch: "
                + json.dumps({k: v for k, v in checks.items() if not v}, default=str)
            )
        return outcome

    def assess_drag_events(self, E: Origin, drag: dict[str, Any]) -> dict[str, Any]:
        sub = self.subscription
        assert sub is not None
        start_seq = int(drag["subscription_start_seq"])
        entries = sub.entries()
        after = [e for e in entries if e["seq"] > start_seq]
        moved_events = []
        focus_events = []
        focus_violations = []
        for entry in after:
            payload = entry.get("payload", {})
            event = payload.get("event") if isinstance(payload, dict) else None
            data = payload.get("data", {}) if isinstance(payload, dict) else {}
            data = data if isinstance(data, dict) else {}
            if event == "tab_moved":
                moved_events.append({"seq": entry["seq"], "data": data})
            if event in {"workspace_focused", "tab_focused", "pane_focused"}:
                focus_events.append({"seq": entry["seq"], "event": event, "data": data})
                if event == "workspace_focused" and data.get("workspace_id") != E.workspace_id:
                    focus_violations.append({"seq": entry["seq"], "event": event, "data": data})
                elif event == "tab_focused" and (
                    data.get("tab_id") != E.tab_id or data.get("workspace_id") not in {None, E.workspace_id}
                ):
                    focus_violations.append({"seq": entry["seq"], "event": event, "data": data})
                elif event == "pane_focused" and (
                    data.get("pane_id") != E.pane_id or data.get("workspace_id") not in {None, E.workspace_id}
                ):
                    focus_violations.append({"seq": entry["seq"], "event": event, "data": data})
        protocol_error = sub.protocol_error
        eof = sub.eof
        sub.close()
        self.subscription_closed = True
        checks = {
            "subscription_valid": bool(sub.acked and not protocol_error and not eof),
            "drag_tab_moved_event_observed": bool(moved_events),
            "no_non_origin_focus_event": not focus_violations,
        }
        result = {
            "start_seq": start_seq,
            "total_entries": len(entries),
            "after_entries": len(after),
            "moved_events": moved_events,
            "focus_events": focus_events,
            "focus_violations": focus_violations,
            "protocol_error": protocol_error,
            "eof_before_close": eof,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("order-drag-events-summary.json", json.dumps(result, indent=2, default=str) + "\n")
        self.save(
            "order-drag-event-subscription.raw.jsonl",
            "".join(e["raw"] + "\n" for e in entries),
        )
        return result

    def evaluate_drag_outcome(
        self,
        E: Origin,
        U: Origin,
        state_a: dict[str, Any],
        state_b: dict[str, Any],
        rec_a: dict[str, Any],
        rec_b: dict[str, Any],
        drag: dict[str, Any],
        settled: dict[str, Any],
        window: dict[str, Any],
        baseline: dict[str, Any],
        post1: dict[str, Any],
        post2: dict[str, Any],
        events: dict[str, Any],
    ) -> tuple[dict[str, bool], dict[str, Any]]:
        workspace_id = E.workspace_id
        target = [E.tab_id, U.tab_id, state_a["run"]["tab_id"], state_b["run"]["tab_id"]]
        backing_ids = {state_a["run"]["tab_id"], state_b["run"]["tab_id"]}
        run_commands = {
            self._command_key(state_a["run"].get("command")),
            self._command_key(state_b["run"].get("command")),
        }
        checks: dict[str, bool] = {
            "stage2_committed_drag": drag["matched"] is True,
            "stage2_response_or_event_committed": drag["checks"].get("response_misordered_or_event_committed") is True,
            "stage3_target_order_settled": settled["ids"] == target,
            "stage3_later_healthy_reconcile": (
                settled["reconcile"].get("ok") is True
                and float(settled["reconcile"].get("time", 0))
                > max(float(baseline["reconcile"]["time"]), float(drag["after_time"]))
            ),
            "stage3_stable_window_matched": window["matched"] is True,
            "stage3_helper_same_live": settled["helper"].get("owned_live") is True
            and settled["helper"].get("process") == baseline["helper"].get("process"),
            "stage4_events_valid_no_focus_violation": events["matched"] is True,
        }
        for label, post in (("post1", post1), ("post2", post2)):
            checks[f"{label}_order_exact"] = post["ordered_ids"] == target
            checks[f"{label}_e_identity"] = (
                post["E"]["tab"].get("tab_id") == baseline["E"]["tab"].get("tab_id")
                and post["E"]["tab"].get("workspace_id") == baseline["E"]["tab"].get("workspace_id")
                and post["E"]["tab"].get("label") == "Editor"
                and post["E"]["pane"].get("pane_id") == baseline["E"]["pane"].get("pane_id")
                and post["E"]["pane"].get("tab_id") == baseline["E"]["pane"].get("tab_id")
                and post["E"]["pane"].get("terminal_id") == baseline["E"]["pane"].get("terminal_id")
                and post["E"]["process"].get("shell_pid") == baseline["E"]["process"].get("shell_pid")
                and post["E"]["marker_present"] is True
                and post["E"]["layout_shape"] == baseline["E"]["layout_shape"]
                and self._command_key(post["E"]["layout_command"]) not in run_commands
            )
            checks[f"{label}_u_logs_identity"] = (
                post["U"]["tab"].get("tab_id") == baseline["U"]["tab"].get("tab_id")
                and post["U"]["tab"].get("workspace_id") == baseline["U"]["tab"].get("workspace_id")
                and post["U"]["tab"].get("label") == "Logs"
                and post["U"]["pane"].get("pane_id") == baseline["U"]["pane"].get("pane_id")
                and post["U"]["pane"].get("tab_id") == baseline["U"]["pane"].get("tab_id")
                and post["U"]["pane"].get("terminal_id") == baseline["U"]["pane"].get("terminal_id")
                and post["U"]["process"].get("shell_pid") == baseline["U"]["process"].get("shell_pid")
                and post["U"]["marker_present"] is True
                and post["U"]["layout_shape"] == baseline["U"]["layout_shape"]
                and self._command_key(post["U"]["layout_command"]) not in run_commands
            )
            checks[f"{label}_a_identity_live"] = (
                post["A"]["tab"].get("tab_id") == baseline["A"]["tab"].get("tab_id")
                and post["A"]["pane"].get("pane_id") == baseline["A"]["pane"].get("pane_id")
                and post["A"]["pane"].get("terminal_id") == baseline["A"]["pane"].get("terminal_id")
                and post["A"]["tab"].get("workspace_id") == baseline["A"]["tab"].get("workspace_id")
                and post["A"]["tab"].get("label") == "Editor-Agents"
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
            checks[f"{label}_b_identity_live"] = (
                post["B"]["tab"].get("tab_id") == baseline["B"]["tab"].get("tab_id")
                and post["B"]["pane"].get("pane_id") == baseline["B"]["pane"].get("pane_id")
                and post["B"]["pane"].get("terminal_id") == baseline["B"]["pane"].get("terminal_id")
                and post["B"]["tab"].get("workspace_id") == baseline["B"]["tab"].get("workspace_id")
                and post["B"]["tab"].get("label") == "Logs-Agents"
                and post["B"]["layout_command"] == baseline["B"]["layout_command"]
                and post["B"]["layout_shape"] == baseline["B"]["layout_shape"]
                and post["B"]["marker_present"] is True
                and post["B"]["child_live"] is True
                and post["B"]["supervisor_live"] is True
                and post["B"]["fixture_live"] is True
                and post["B"]["ready"]["child"] == baseline["B"]["ready"]["child"]
                and post["B"]["ready"]["supervisor"] == baseline["B"]["ready"]["supervisor"]
                and post["B"]["fixture"] == baseline["B"]["fixture"]
                and post["B"]["controller_present"] is False
                and not (post["B"]["result_exists"] or post["B"]["withdrawn_exists"] or post["B"]["failure_exists"])
            )
            checks[f"{label}_two_backings_unchanged"] = (
                post["A"]["tab"].get("tab_id") in backing_ids
                and post["B"]["tab"].get("tab_id") in backing_ids
                and len(backing_ids) == 2
                and post["E"]["tab"].get("tab_id") not in backing_ids
                and post["U"]["tab"].get("tab_id") not in backing_ids
            )
            checks[f"{label}_associations_preserved"] = post["associations"] == baseline["associations"]
            checks[f"{label}_stable_private_preserved"] = post["stable_private"] == baseline["stable_private"]
            checks[f"{label}_owned_hp_processes_preserved"] = post["owned_hp_processes"] == baseline["owned_hp_processes"]
            checks[f"{label}_fixture_records_preserved"] = (
                post["fixture_records"] == baseline["fixture_records"] and len(post["fixture_records"]) == 2
            )
            checks[f"{label}_fixture_zero_input"] = all(
                int(r.get("input_count", -1)) == 0 and r.get("echoes") == [] for r in post["fixture_records"]
            )
            checks[f"{label}_helper_same_live"] = (
                post["helper"].get("owned_live") is True
                and post["helper"].get("process") == baseline["helper"].get("process")
            )
            checks[f"{label}_counts_preserved"] = post["run_dirs_count"] == 2 and post["startup_records_count"] == 2
            checks[f"{label}_no_result_withdrawn_failure"] = post["result_files_absent"] is True
            checks[f"{label}_focus_retained"] = (
                post["selected_focus"] == baseline["selected_focus"] == [workspace_id, E.tab_id, E.pane_id]
            )
            checks[f"{label}_origin_style_retained"] = (
                post["origin_styles"] == baseline["origin_styles"]
                and bool(post["origin_styles"])
                and post.get("origin_selected_by_render") is True
            )
            checks[f"{label}_agent_identities_preserved"] = post["agent_identities"] == baseline["agent_identities"]
            checks[f"{label}_trigger_absent_decoy_sentinel_absent"] = (
                (not post["trigger_absent"]) is False
                and not post["decoy_invoked"]
                and not post["sentinel_exists"]
            )
            checks[f"{label}_public_stable_without_order"] = (
                self._stable_public_without_styles(post["public"])
                == self._stable_public_without_styles(post1["public"])
            )
        outcome = {
            "checks": checks,
            "matched": all(checks.values()),
            "target_ids": target,
            "baseline_order": baseline["ordered_ids"],
            "committed_drag_order": drag.get("response_ids")
            or drag.get("immediate_ids")
            or drag.get("event_ids"),
            "settled_order": settled["ids"],
            "stable_reads": [r["ids"] for r in window["reads"]],
            "post1_order": post1["ordered_ids"],
            "post2_order": post2["ordered_ids"],
            "baseline_selected_focus": baseline["selected_focus"],
            "post1_selected_focus": post1["selected_focus"],
            "post2_selected_focus": post2["selected_focus"],
            "events": events,
        }
        return checks, outcome
