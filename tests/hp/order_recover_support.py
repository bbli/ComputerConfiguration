"""ORDER-RECOVER: incomplete ordering warning during same-server socket unavailability, then fresh recovery.

Extends the retained real original-Herdr-TUI/private-tmux/public-API/procfs/
rendered-screen harness. The test-owned fault renames only the owned listening
socket pathname (same inode/server), creates real ordinary Logs/Tests through
the moved public socket, observes the helper's real reconcile-status, then
restores the same inode for current-tab reconciliation. No product edits,
mocks, fake helper, or synthetic status/ordering are used.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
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
    _pane_from,
    _result,
    _tab_from,
)


class OrderRecoverRuntime(OrderCreateRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.moved_socket = self.private / "fault-herdr-server.sock"
        self.fault_state: dict[str, Any] = {}
        self._write_order_recover_identity()

    def _write_order_recover_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for rel in (
            "tests/hp/order_recover_support.py",
            "tests/hp/test_order_recover.py",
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
            "order-recover-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "order_recover_files_sha256": extra,
                    "scenario": "ORDER-RECOVER",
                },
                indent=2,
            )
            + "\n",
        )

    # ---------- socket inode / raw public JSON through moved path ----------
    def _inode(self, path: Path | str) -> dict[str, Any]:
        info = os.stat(path)
        return {
            "path": str(path),
            "realpath": os.path.realpath(path),
            "dev": info.st_dev,
            "ino": info.st_ino,
            "mode": info.st_mode,
        }

    def socket_call_at(
        self,
        label: str,
        path: str,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        request = {
            "id": f"hp-order-recover:{self.run_id}:{label}",
            "method": method,
            "params": params,
        }
        request_bytes = json.dumps(request, separators=(",", ":")).encode() + b"\n"
        self.save(f"fault-socket-{label}.request.json", request_bytes)
        self.log(f"fault socket {label} path={path} method={method} params={params!r}")
        deadline = Deadline(timeout)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(max(0.2, deadline.remaining()))
        try:
            sock.connect(path)
            sock.sendall(request_bytes)
            data = bytearray()
            while b"\n" not in data and deadline.remaining() > 0:
                sock.settimeout(max(0.2, deadline.remaining()))
                chunk = sock.recv(262144)
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > 32 * 1024 * 1024:
                    raise SetupError(f"{label}: socket response too large")
        except OSError as error:
            raise SetupError(f"{label}: public socket request at moved path failed: {error}") from None
        finally:
            sock.close()
        if b"\n" not in data:
            self.save(f"fault-socket-{label}.response.raw", bytes(data))
            raise SetupError(f"{label}: moved-path public socket returned no complete response")
        line, _, remainder = bytes(data).partition(b"\n")
        if remainder:
            self.save(f"fault-socket-{label}.unexpected-tail", remainder)
        self.save(f"fault-socket-{label}.response.json", line)
        try:
            payload = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise SetupError(f"{label}: invalid socket JSON: {error}") from None
        if payload.get("id") != request["id"]:
            raise SetupError(f"{label}: socket response id mismatch")
        if "error" in payload:
            raise SetupError(f"{label}: public API error {payload['error']}")
        return payload

    def _tab_list_at(self, label: str, path: str, workspace_id: str) -> list[dict[str, Any]]:
        payload = self.socket_call_at(label, path, "tab.list", {"workspace_id": workspace_id})
        tabs = _result(payload).get("tabs")
        if not isinstance(tabs, list):
            raise SetupError(f"{label}: tab.list response missing tabs")
        return tabs

    def _tab_at(self, label: str, path: str, tab_id: str) -> dict[str, Any]:
        payload = self.socket_call_at(label, path, "tab.get", {"tab_id": tab_id})
        tab = _result(payload).get("tab")
        if not isinstance(tab, dict):
            raise SetupError(f"{label}: tab.get returned no tab")
        return tab

    def _pane_at(self, label: str, path: str, pane_id: str) -> dict[str, Any]:
        payload = self.socket_call_at(label, path, "pane.get", {"pane_id": pane_id})
        pane = _result(payload).get("pane")
        if not isinstance(pane, dict):
            raise SetupError(f"{label}: pane.get returned no pane")
        return pane

    def _process_info_at(self, label: str, path: str, pane_id: str) -> dict[str, Any]:
        payload = self.socket_call_at(label, path, "pane.process_info", {"pane_id": pane_id})
        body = _result(payload)
        info = body.get("process_info")
        if not isinstance(info, dict):
            raise SetupError(f"{label}: pane.process_info returned no process_info")
        return info

    def install_socket_fault(self) -> dict[str, Any]:
        assert self.socket_path is not None
        self.moved_socket.parent.mkdir(parents=True, exist_ok=True)
        if self.moved_socket.exists():
            raise SetupError(f"fault moved socket path unexpectedly exists: {self.moved_socket}")
        before = self._inode(self.socket_path)
        self.fault_state.update(
            {
                "original": self.socket_path,
                "moved": str(self.moved_socket),
                "inode": before,
                "restored": False,
                "active": False,
            }
        )
        os.rename(self.socket_path, self.moved_socket)
        moved_after = self._inode(self.moved_socket)
        original_absent = not os.path.lexists(self.socket_path)
        same = (before["dev"], before["ino"]) == (moved_after["dev"], moved_after["ino"])
        info = {
            "original_inode_before": before,
            "moved_inode_after": moved_after,
            "original_path_absent_after_move": original_absent,
            "same_listening_inode": same,
        }
        self.save("fault-socket-moved.json", json.dumps(info, indent=2) + "\n")
        if not (original_absent and same):
            raise SetupError(f"same-server socket fault move did not preserve inode: {info}")
        self.fault_state["active"] = True
        return info

    def restore_socket_fault(self) -> dict[str, Any]:
        assert self.socket_path is not None
        if not self.fault_state.get("active"):
            raise SetupError("socket fault is not active at restoration")
        if os.path.lexists(self.socket_path):
            raise SetupError("cannot restore moved socket: original pathname already exists")
        moved_now = self._inode(self.moved_socket)
        before = self.fault_state["inode"]
        if (moved_now["dev"], moved_now["ino"]) != (before["dev"], before["ino"]):
            raise SetupError("moved socket inode changed before restoration")
        os.rename(self.moved_socket, self.socket_path)
        restored = self._inode(self.socket_path)
        same = (restored["dev"], restored["ino"]) == (before["dev"], before["ino"])
        info = {
            "restored_inode": restored,
            "same_listening_inode": same,
            "moved_path_absent_after_restore": not os.path.lexists(self.moved_socket),
        }
        self.save("fault-socket-restored.json", json.dumps(info, indent=2) + "\n")
        if not (same and info["moved_path_absent_after_restore"]):
            raise SetupError(f"socket restoration did not preserve same inode: {info}")
        self.fault_state["active"] = False
        self.fault_state["restored"] = True
        return info

    # ---------- baseline ----------
    def capture_recover_baseline(
        self,
        origin: Origin,
        state: dict[str, Any],
        record: dict[str, Any],
        marker_e: str,
        baseline_after: float,
    ) -> dict[str, Any]:
        assert self.socket_path is not None
        workspace_id = origin.workspace_id
        helper = self.wait_live_helper("recover-baseline")
        reconcile = self.wait_reconcile_healthy(baseline_after, "recover-baseline")
        focus = self.focus_tab_and_observe(origin, "recover-baseline-focus")
        target = [origin.tab_id, state["run"]["tab_id"]]
        baseline_order = self.wait_order_target(workspace_id, target, "recover-baseline")
        public = self.public_state("recover-baseline", origin)
        e_state = self.targeted_origin("recover-baseline-editor", origin, marker_e)
        a_state = self.capture_side("recover-baseline-a", origin, state, record, self.alpha_marker)
        associations = self.associations_now()
        records = self.read_fixture_records()
        helper_now = self.inspect_helper("recover-baseline-helper")
        socket_inode = self._inode(self.socket_path)
        baseline = {
            "workspace_id": workspace_id,
            "ordered_ids": [t.get("tab_id") for t in baseline_order["tabs"]],
            "tabs": baseline_order["tabs"],
            "Editor": e_state,
            "A": a_state,
            "helper": helper,
            "helper_now": helper_now,
            "reconcile": reconcile,
            "reconcile_time": float(reconcile["time"]),
            "focus": focus,
            "selected_focus": focus["focus"],
            "origin_styles": focus["styles"],
            "associations": associations,
            "fixture_records": records,
            "run_dirs_count": len(self._run_dirs()),
            "startup_records_count": len(self.startup_files()),
            "socket_inode": socket_inode,
            "editor_marker": marker_e,
            "public": public,
            "public_projection": self.public_projection(public),
            "agent_identities": self.agent_identities(public["agents"]),
            "trigger_absent": not self.pick_trigger.exists(),
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
        }
        run_command = state["run"].get("command")
        checks = {
            "baseline_order_editor_then_a": baseline["ordered_ids"] == target,
            "editor_tab_matches": e_state["tab"].get("tab_id") == origin.tab_id and e_state["tab"].get("workspace_id") == workspace_id and e_state["tab"].get("label") == origin.label,
            "editor_marker_present": e_state["marker_present"],
            "a_backing_tab_owned_position": a_state["tab"].get("tab_id") == state["run"]["tab_id"] and a_state["tab"].get("workspace_id") == workspace_id,
            "a_pane_terminal_match": a_state["pane"].get("pane_id") == state["run"]["pane_id"] and a_state["terminal_id"] == state["run"]["terminal_id"],
            "a_layout_dedicated": self._command_key(a_state.get("layout_command")) == self._command_key(run_command),
            "a_association_matches": any(
                e.get("run_id") == state["run"]["id"]
                and e.get("origin_tab_id") == origin.tab_id
                and e.get("tab_id") == state["run"]["tab_id"]
                and e.get("pane_id") == state["run"]["pane_id"]
                for e in associations
            ),
            "one_run_one_startup_one_fixture": baseline["run_dirs_count"] == 1 and baseline["startup_records_count"] == 1 and len(records) == 1,
            "a_live": a_state["child_live"] and a_state["supervisor_live"] and a_state["fixture_live"],
            "a_fixture_identity_matches": a_state["fixture"]["pid"] == record.get("pid") and a_state["fixture"]["start"] == record.get("start"),
            "a_no_result_withdraw_failure": not (a_state["result_exists"] or a_state["withdrawn_exists"] or a_state["failure_exists"]),
            "a_controller_absent": not a_state["controller_present"],
            "helper_owned_live": bool(helper.get("owned_live")) and bool(helper_now.get("owned_live")) and helper_now.get("process") == helper.get("process"),
            "reconcile_healthy_after": reconcile.get("ok") is True and float(reconcile.get("time", 0)) > baseline_after,
            "selected_editor_focus": baseline["selected_focus"] == [workspace_id, origin.tab_id, origin.pane_id],
            "origin_selected_by_render": focus.get("selected_by_render") is True and bool(focus.get("styles")),
            "zero_fixture_input": record.get("input_count") == 0,
            "trigger_absent": baseline["trigger_absent"],
            "decoy_absent": not baseline["decoy_invoked"],
            "sentinel_absent": not baseline["sentinel_exists"],
        }
        baseline["checks"] = checks
        baseline["matched"] = all(checks.values())
        self.save("order-recover-stage1-baseline.json", json.dumps(baseline, indent=2, default=str) + "\n")
        self.save("order-recover-stage1-checks.json", json.dumps(checks, indent=2, default=str) + "\n")
        if not baseline["matched"]:
            raise SetupError(
                "ORDER-RECOVER Stage 1 baseline not established: "
                + json.dumps({k: v for k, v in checks.items() if not v}, default=str)
            )
        return baseline

    # ---------- fault stimulus: real tabs via moved public socket ----------
    def create_tab_during_fault(self, label: str, origin: Origin, tab_label: str) -> dict[str, Any]:
        assert self.fault_state.get("active")
        if os.path.lexists(self.socket_path):
            raise SetupError("original helper-facing socket path exists during fault")
        moved = str(self.moved_socket)
        before = time.time()
        payload = self.socket_call_at(
            label,
            moved,
            "tab.create",
            {
                "workspace_id": origin.workspace_id,
                "cwd": str(self.cwd),
                "label": tab_label,
                "focus": False,
            },
        )
        after = time.time()
        body = _result(payload)
        tab = body.get("tab")
        root = body.get("root_pane")
        pane_id = root.get("pane_id") if isinstance(root, dict) else (root if isinstance(root, str) else None)
        if not isinstance(tab, dict) or not tab.get("tab_id") or not pane_id:
            raise SetupError(f"{label}: moved-path tab.create response missing tab/root pane: {payload!r}")
        tab_id = tab["tab_id"]
        tab_info = self._tab_at(f"{label}-tab-get", moved, tab_id)
        pane_info = self._pane_at(f"{label}-pane-get", moved, pane_id)
        deadline = Deadline(self.MAX_WAIT)
        shell_info: dict[str, Any] | None = None
        index = 0
        while deadline.remaining() > 0:
            index += 1
            shell_info = self._process_info_at(f"{label}-shell-{index:02}", moved, pane_id)
            if shell_info.get("shell_pid") and _live_process(shell_info.get("shell_pid")):
                break
            deadline.sleep(0.5)
        else:
            raise SetupError(f"{label}: ordinary {tab_label} shell did not become live during fault")
        result = {
            "label": tab_label,
            "before_time": before,
            "after_time": after,
            "request": payload,
            "tab_id": tab_id,
            "root_pane_id": pane_id,
            "terminal_id": pane_info.get("terminal_id"),
            "tab": tab_info,
            "pane": pane_info,
            "process": shell_info,
            "used_moved_socket_path": moved,
        }
        checks = {
            "workspace": tab_info.get("tab_id") == tab_id and tab_info.get("workspace_id") == origin.workspace_id,
            "label": tab_info.get("label") == tab_label,
            "pane_identity": pane_info.get("pane_id") == pane_id
            and pane_info.get("tab_id") == tab_id
            and pane_info.get("workspace_id") == origin.workspace_id,
            "distinct_new_tab": tab_id != origin.tab_id,
            "ordinary_shell_live": bool(shell_info.get("shell_pid") and _live_process(shell_info.get("shell_pid"))),
            "original_path_absent": not os.path.lexists(self.socket_path),
        }
        result["checks"] = checks
        self.save(f"order-recover-{label}-{tab_label.lower()}.json", json.dumps(result, indent=2, default=str) + "\n")
        if not all(checks.values()):
            raise SetupError(f"ORDER-RECOVER {tab_label} creation checks failed: {json.dumps(checks)}")
        return result

    def observe_fault_incomplete_status(
        self,
        origin: Origin,
        state: dict[str, Any],
        record: dict[str, Any],
        baseline: dict[str, Any],
        logs: dict[str, Any],
        tests: dict[str, Any],
    ) -> dict[str, Any]:
        assert self.fault_state.get("active")
        moved = str(self.moved_socket)
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        warning = None
        while deadline.remaining() > 0:
            index += 1
            status = self.read_reconcile_status()
            if (
                isinstance(status, dict)
                and status.get("ok") is False
                and isinstance(status.get("time"), (int, float))
                and float(status["time"]) > float(baseline["reconcile_time"])
                and ("incomplete" in str(status.get("message", "")).lower() or "unavailable" in str(status.get("message", "")).lower())
            ):
                warning = status
                self.save(
                    "order-recover-warning-observed.json",
                    json.dumps({"index": index, "status": status, "time": time.time()}, indent=2) + "\n",
                )
                break
            deadline.sleep(0.25)
        if warning is None:
            raise SetupError(f"helper did not publish incomplete/unavailable status during fault: {self.read_reconcile_status()}")

        # Fresh occupied order while the original helper-facing path stays absent.
        tabs = self._tab_list_at("fault-occupied-tabs", moved, origin.workspace_id)
        ids = [t.get("tab_id") for t in tabs]
        target_needing_correction = [
            origin.tab_id,
            logs["tab_id"],
            tests["tab_id"],
            state["run"]["tab_id"],
        ]
        helper_now = self.inspect_helper("fault-helper")
        status2 = self.read_reconcile_status()
        checks = {
            "warning_ok_false": warning.get("ok") is False,
            "warning_timestamp_after_baseline": float(warning.get("time", 0)) > float(baseline["reconcile_time"]),
            "warning_message_incomplete_or_unavailable": ("incomplete" in str(warning.get("message", "")).lower() or "unavailable" in str(warning.get("message", "")).lower()),
            "original_path_still_absent": not os.path.lexists(self.socket_path),
            "same_inode_at_moved_path": (self._inode(self.moved_socket)["dev"], self._inode(self.moved_socket)["ino"]) == (baseline["socket_inode"]["dev"], baseline["socket_inode"]["ino"]),
            "occupied_order_needs_correction": ids == [origin.tab_id, state["run"]["tab_id"], logs["tab_id"], tests["tab_id"]] and ids != target_needing_correction,
            "logs_identity_present": logs["tab_id"] in ids and tests["tab_id"] in ids,
            "a_live_same": _live_process(state["ready"]["supervisor"]["pid"], state["ready"]["supervisor"]["start"]) and _live_process(state["ready"]["child"]["pid"], state["ready"]["child"]["start"]) and _live_process(record["pid"], record["start"]),
            "helper_same_live": bool(helper_now.get("owned_live")) and helper_now.get("process") == baseline["helper"]["process"],
            "no_false_healthy_current": isinstance(status2, dict) and status2.get("ok") is False,
            "one_run_one_fixture": len(self._run_dirs()) == 1 and len(self.read_fixture_records()) == 1,
        }
        info = {
            "warning": warning,
            "status_second_sample": status2,
            "occupied_ids": ids,
            "occupied_tabs": tabs,
            "helper": helper_now,
            "checks": checks,
            "matched": all(checks.values()),
            "lost_successful_move_response_branch": "not exercised by this read/API-unavailable fault control",
        }
        self.save("order-recover-stage2-fault-observations.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            failed = {k: v for k, v in checks.items() if not v}
            raise AssertionError("ORDER-RECOVER Stage 2/3 fault mismatch: " + json.dumps(failed, indent=2, default=str))
        return info

    # ---------- recovery / preservation ----------
    def wait_recovery_order(
        self,
        origin: Origin,
        state: dict[str, Any],
        logs: dict[str, Any],
        tests: dict[str, Any],
        baseline: dict[str, Any],
        failure: dict[str, Any],
        restored_at: float,
    ) -> dict[str, Any]:
        workspace_id = origin.workspace_id
        target = [origin.tab_id, logs["tab_id"], tests["tab_id"], state["run"]["tab_id"]]
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        settled = None
        last_ids: list[str] = []
        helper_identity = baseline["helper"]["process"]
        while deadline.remaining() > 0:
            index += 1
            tabs = self.tab_list(f"recover-settle-{index:03}-tabs", workspace_id)
            ids = [t.get("tab_id") for t in tabs]
            last_ids = ids
            status = self.read_reconcile_status()
            healthy = bool(
                isinstance(status, dict)
                and status.get("ok") is True
                and isinstance(status.get("time"), (int, float))
                and float(status["time"]) > max(float(failure["warning"]["time"]), float(restored_at))
            )
            helper_now = self.inspect_helper(f"recover-settle-{index:03}-helper")
            self.log(f"recover settle poll={index} ids={ids} healthy={healthy} helper_owned={helper_now.get('owned_live')}")
            if ids == target and healthy and helper_now.get("owned_live") and helper_now.get("process") == helper_identity:
                settled = {"index": index, "tabs": tabs, "ids": ids, "reconcile": status, "helper": helper_now}
                self.save("order-recover-settle-reached.json", json.dumps(settled, indent=2, default=str) + "\n")
                break
            deadline.sleep(0.5)
        if settled is None:
            self.save("order-recover-settle-timeout.json", json.dumps(last_ids, indent=2) + "\n")
            raise SetupError(f"ORDER-RECOVER did not converge to current target order {target}; last={last_ids}")

        window_start = time.monotonic()
        reads = []
        stable_index = 0
        while True:
            stable_index += 1
            tabs = self.tab_list(f"recover-stable-{stable_index:02}-tabs", workspace_id)
            ids = [t.get("tab_id") for t in tabs]
            helper_now = self.inspect_helper(f"recover-stable-{stable_index:02}-helper")
            read = {
                "index": stable_index,
                "time": time.time(),
                "ids": ids,
                "tabs": tabs,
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
            "helper_same_live": all(r["helper_owned"] and r["helper_process"] == helper_identity for r in reads),
        }
        window = {"reads": reads, "checks": window_checks, "matched": all(window_checks.values())}
        self.save("order-recover-stage4-settled-window.json", json.dumps(window, indent=2, default=str) + "\n")
        if not window["matched"]:
            raise AssertionError("ORDER-RECOVER settled window mismatch: " + json.dumps({k: v for k, v in window_checks.items() if not v}))
        return {"settled": settled, "window": window, "target_ids": target}

    def _tab_state_at_normal(self, label: str, tab_id: str, pane_id: str, marker: str | None = None) -> dict[str, Any]:
        tab = self.tab_get(f"{label}-tab", tab_id)
        pane = self.pane_get(f"{label}-pane", pane_id)
        process = self._process_info(f"{label}-process", pane_id)
        _, text = self.pane_read(f"{label}-text", pane_id, fmt="text")
        layout = self.layout_export(f"{label}-layout", pane_id)
        leaf = self.layout_leaf(layout, pane_id)
        return {
            "tab": tab,
            "pane": pane,
            "process": process,
            "pane_text": text,
            "marker_present": bool(marker and marker in text),
            "layout": layout,
            "layout_shape": self.layout_shape(layout),
            "layout_command": leaf.get("command") if leaf else None,
        }

    def capture_recover_post(
        self,
        label: str,
        origin: Origin,
        state: dict[str, Any],
        record: dict[str, Any],
        baseline: dict[str, Any],
        logs: dict[str, Any],
        tests: dict[str, Any],
        marker_e: str,
    ) -> dict[str, Any]:
        workspace_id = origin.workspace_id
        tabs = self.tab_list(f"{label}-tabs", workspace_id)
        public = self.public_state(label, origin)
        focus = self.observe_focus_no_mutation(origin, f"{label}-focus")
        e_state = self.targeted_origin(f"{label}-editor", origin, marker_e)
        logs_origin = Origin(
            workspace_id=workspace_id,
            workspace_label="",
            tab_id=logs["tab_id"],
            label="Logs",
            pane_id=logs["root_pane_id"],
            terminal_id=logs["terminal_id"],
        )
        tests_origin = Origin(
            workspace_id=workspace_id,
            workspace_label="",
            tab_id=tests["tab_id"],
            label="Tests",
            pane_id=tests["root_pane_id"],
            terminal_id=tests["terminal_id"],
        )
        logs_state = self.targeted_origin(f"{label}-logs", logs_origin)
        tests_state = self.targeted_origin(f"{label}-tests", tests_origin)
        a_state = self.capture_side(f"{label}-a", origin, state, record, self.alpha_marker)
        helper = self.inspect_helper(f"{label}-helper")
        records = self.read_fixture_records()
        associations = self.associations_now()
        status = self.read_reconcile_status()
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
            "Editor": e_state,
            "Logs": logs_state,
            "Tests": tests_state,
            "A": a_state,
            "helper": helper,
            "reconcile_status": status,
            "stable_private": self.stable_private(),
            "owned_hp_processes": self.owned_hp_processes(),
            "fixture_records": records,
            "associations": associations,
            "run_dirs_count": len(self._run_dirs()),
            "startup_records_count": len(self.startup_files()),
            "result_withdraw_failure_files": [
                str(p)
                for e in self._runs()
                for p in (e["path"] / "result.json", e["path"] / "withdrawn.json", e["path"] / "failure.json")
                if p.is_file()
            ],
            "trigger_absent": not self.pick_trigger.exists(),
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
        }

    def evaluate_recover_outcome(
        self,
        origin: Origin,
        state: dict[str, Any],
        record: dict[str, Any],
        baseline: dict[str, Any],
        logs: dict[str, Any],
        tests: dict[str, Any],
        recovery: dict[str, Any],
        post1: dict[str, Any],
        post2: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        target = recovery["target_ids"]
        workspace_id = origin.workspace_id
        b_helper = baseline["helper"]["process"]
        b_a = baseline["A"]
        b_editor = baseline["Editor"]
        settled = recovery["settled"]
        status = settled["reconcile"]

        def ordinary_preserved(post: dict[str, Any], key: str, base: dict[str, Any], expected_tab: str, expected_pane: str, expected_label: str) -> bool:
            side = post[key]
            return bool(
                side["tab"].get("tab_id") == expected_tab
                and side["tab"].get("workspace_id") == workspace_id
                and side["tab"].get("label") == expected_label
                and side["pane"].get("pane_id") == expected_pane
                and side["pane"].get("tab_id") == expected_tab
                and side["process"].get("shell_pid") == base["process"].get("shell_pid")
                and _live_process(base["process"].get("shell_pid"))
            )

        def a_preserved(post: dict[str, Any]) -> bool:
            side = post["A"]
            return bool(
                side["tab"].get("tab_id") == b_a["tab"].get("tab_id")
                and side["pane"].get("pane_id") == b_a["pane"].get("pane_id")
                and side["terminal_id"] == b_a.get("terminal_id")
                and side["child_live"]
                and side["supervisor_live"]
                and side["fixture_live"]
                and post["fixture_records"] and post["fixture_records"][0].get("pid") == record.get("pid")
                and post["fixture_records"][0].get("start") == record.get("start")
                and post["fixture_records"][0].get("input_count") == 0
                and not side["controller_present"]
                and not (side["result_exists"] or side["withdrawn_exists"] or side["failure_exists"])
                and self._command_key(side.get("layout_command")) == self._command_key(b_a.get("layout_command"))
            )

        checks = {
            "settled_target_current_order": settled["ids"] == target,
            "target_reflects_outage_tests": tests["tab_id"] in target and target[-1] == state["run"]["tab_id"],
            "healthy_after_failure_and_restore": status.get("ok") is True and float(status.get("time", 0)) > max(float(baseline["reconcile_time"]), float(baseline["helper"]["time"])) if isinstance(baseline.get("helper"), dict) and "time" in baseline["helper"] else float(status.get("time", 0)) > float(baseline["reconcile_time"]),
            "post1_order": post1["ordered_ids"] == target,
            "post2_order": post2["ordered_ids"] == target,
            "helper_same_live_settled": settled["helper"].get("owned_live") and settled["helper"].get("process") == b_helper,
            "helper_same_live_post1": post1["helper"].get("owned_live") and post1["helper"].get("process") == b_helper,
            "helper_same_live_post2": post2["helper"].get("owned_live") and post2["helper"].get("process") == b_helper,
            "editor_preserved_post1": ordinary_preserved(post1, "Editor", b_editor, origin.tab_id, origin.pane_id, origin.label) and post1["Editor"]["marker_present"],
            "editor_preserved_post2": ordinary_preserved(post2, "Editor", b_editor, origin.tab_id, origin.pane_id, origin.label) and post2["Editor"]["marker_present"],
            "logs_preserved_post1": ordinary_preserved(post1, "Logs", logs, logs["tab_id"], logs["root_pane_id"], "Logs"),
            "logs_preserved_post2": ordinary_preserved(post2, "Logs", logs, logs["tab_id"], logs["root_pane_id"], "Logs"),
            "tests_preserved_post1": ordinary_preserved(post1, "Tests", tests, tests["tab_id"], tests["root_pane_id"], "Tests"),
            "tests_preserved_post2": ordinary_preserved(post2, "Tests", tests, tests["tab_id"], tests["root_pane_id"], "Tests"),
            "a_preserved_post1": a_preserved(post1),
            "a_preserved_post2": a_preserved(post2),
            "one_run_one_fixture_post1": post1["run_dirs_count"] == 1 and post1["startup_records_count"] == 1 and len(post1["fixture_records"]) == 1,
            "one_run_one_fixture_post2": post2["run_dirs_count"] == 1 and post2["startup_records_count"] == 1 and len(post2["fixture_records"]) == 1,
            "no_result_withdraw_failure": not post1["result_withdraw_failure_files"] and not post2["result_withdraw_failure_files"],
            "same_associations": post1["associations"] == baseline["associations"] == post2["associations"],
            "same_agent_identities_post1": post1["agent_identities"] == baseline["agent_identities"],
            "same_agent_identities_post2": post2["agent_identities"] == post1["agent_identities"],
            "selected_editor_focus_post1": post1["selected_focus"] == [workspace_id, origin.tab_id, origin.pane_id],
            "selected_editor_focus_post2": post2["selected_focus"] == [workspace_id, origin.tab_id, origin.pane_id],
            "origin_selected_by_render_post1": post1["origin_selected_by_render"] is True,
            "origin_selected_by_render_post2": post2["origin_selected_by_render"] is True,
            "origin_styles_retained_post1": post1["origin_styles"] == baseline["origin_styles"],
            "origin_styles_retained_post2": post2["origin_styles"] == baseline["origin_styles"],
            "no_hp_or_fixture_new_trigger": not post1["trigger_absent"] is False and not post2["trigger_absent"] is False,
            "no_decoy_sentinel": not post1["decoy_invoked"] and not post1["sentinel_exists"] and not post2["decoy_invoked"] and not post2["sentinel_exists"],
            "stable_private_preserved": post1["stable_private"] == post2["stable_private"],
        }
        checks["no_hp_or_fixture_new_trigger"] = bool(post1["trigger_absent"] and post2["trigger_absent"])
        checks["healthy_after_failure_and_restore"] = bool(
            isinstance(status, dict)
            and status.get("ok") is True
            and float(status.get("time", 0)) > float(baseline["reconcile_time"])
        )
        # Later healthy status must also be strictly after the Stage 3 warning.
        failure_time = recovery.get("failure_warning_time")
        if failure_time is not None:
            checks["healthy_after_failure_and_restore"] = bool(
                checks["healthy_after_failure_and_restore"]
                and float(status.get("time", 0)) > float(failure_time)
            )
        outcome = {
            "target_ids": target,
            "settled": settled,
            "window": recovery["window"],
            "post1_ordered_ids": post1["ordered_ids"],
            "post2_ordered_ids": post2["ordered_ids"],
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("order-recover-outcome-observations.json", json.dumps(outcome, indent=2, default=str) + "\n")
        return checks, outcome
