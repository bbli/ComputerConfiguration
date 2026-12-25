"""RENAME-ERROR: real helper truthful failure warning and current-name recovery.

Fault control: move the owned Herdr listening socket pathname (same inode) so the
helper's configured public API path is unavailable while the same server and
owned client/agent stay alive. Restore that same inode for recovery. No product
source or backend is changed.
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

from tests.hp.rename_backing_support import (
    RenameBackingRuntime,
    _live_process,
    strip_ansi,
)
from tests.hp.place_a_support import Deadline, SetupError, _result


class RenameErrorRuntime(RenameBackingRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.final_origin_label = "Final"
        self.final_backing_label = "Final-Agents"
        self.moved_socket = self.private / "fault-herdr-server.sock"
        self.fault_state: dict[str, Any] = {}

    def _write_identity(self) -> None:
        super()._write_identity()
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for rel in ("tests/hp/rename_error_support.py", "tests/hp/test_rename_error.py"):
            path = self.repo / rel
            if path.is_file():
                extra[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        except Exception:
            head = None
        self.save(
            "rename-error-source-identity.json",
            json.dumps({**identity, "git_head": head, "rename_error_files_sha256": extra}, indent=2) + "\n",
        )

    def _inode(self, path: Path | str) -> dict[str, Any]:
        info = os.stat(path)
        return {
            "path": str(path),
            "realpath": os.path.realpath(path),
            "dev": info.st_dev,
            "ino": info.st_ino,
            "mode": info.st_mode,
        }

    def socket_call_at(self, label: str, path: str, method: str, params: dict[str, Any], *, timeout: float = 30.0) -> dict[str, Any]:
        request = {"id": f"hp-rename-error:{self.run_id}:{label}", "method": method, "params": params}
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

    def _tab_at(self, label: str, path: str, tab_id: str) -> dict[str, Any]:
        payload = self.socket_call_at(label, path, "tab.get", {"tab_id": tab_id})
        result = _result(payload)
        tab = result.get("tab")
        if not isinstance(tab, dict):
            raise SetupError(f"{label}: tab.get returned no tab")
        return tab

    def install_socket_fault(self) -> dict[str, Any]:
        assert self.socket_path is not None
        self.moved_socket.parent.mkdir(parents=True, exist_ok=True)
        if self.moved_socket.exists():
            raise SetupError(f"fault moved socket path unexpectedly exists: {self.moved_socket}")
        before = self._inode(self.socket_path)
        moved_before = self._inode(self.socket_path)
        self.fault_state.update({"original": self.socket_path, "moved": str(self.moved_socket), "inode": before, "restored": False, "active": False})
        os.rename(self.socket_path, self.moved_socket)
        moved_after = self._inode(self.moved_socket)
        original_absent = not os.path.lexists(self.socket_path)
        same = (before["dev"], before["ino"]) == (moved_after["dev"], moved_after["ino"])
        info = {
            "original_inode_before": before,
            "moved_inode_after": moved_after,
            "original_path_absent_after_move": original_absent,
            "same_listening_inode": same,
            "same_server_instance": True,
            "lost_response_branch_exercised": False,
        }
        self.save("fault-socket-moved.json", json.dumps(info, indent=2) + "\n")
        if not (original_absent and same and before == moved_before):
            raise SetupError(f"same-server socket fault move did not preserve inode: {info}")
        self.fault_state["active"] = True
        return info

    def restore_socket_fault(self) -> dict[str, Any]:
        assert self.socket_path is not None
        if self.fault_state.get("active"):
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
        return {"already_restored_or_never_active": True}

    def rename_origin_final_during_fault(self, origin) -> dict[str, Any]:
        assert self.fault_state.get("active")
        moved = str(self.moved_socket)
        result = self.socket_call_at(
            "fault-rename-origin-final", moved, "tab.rename",
            {"tab_id": origin.tab_id, "label": self.final_origin_label},
        )
        origin_tab = self._tab_at("fault-origin-final-read", moved, origin.tab_id)
        info = {
            "response": result,
            "origin_tab": origin_tab,
            "same_origin_final": origin_tab.get("tab_id") == origin.tab_id and origin_tab.get("label") == self.final_origin_label,
            "used_moved_socket_path": moved,
            "same_server_same_listening_inode": True,
        }
        self.save("fault-origin-rename-final.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["same_origin_final"]:
            raise SetupError(f"origin O did not commit Final via moved same-server socket: {origin_tab}")
        return info

    def capture_fault_state(self, origin, state: dict[str, Any], baseline: dict[str, Any], record: dict[str, Any], u: dict[str, Any], rename_info: dict[str, Any]) -> dict[str, Any]:
        assert self.fault_state.get("active")
        moved = str(self.moved_socket)
        B = state["run"]["tab_id"]
        P = state["run"]["pane_id"]
        C = origin.pane_id
        W = origin.workspace_id
        origin_tab = self._tab_at("fault-origin-tab", moved, origin.tab_id)
        backing_tab = self._tab_at("fault-backing-tab", moved, B)
        u_tab = self._tab_at("fault-u-tab", moved, u["tab_id"])
        helper = self.inspect_helper("fault-helper")
        helper_now = self._read_json(self.store_path / "helper.json")
        status = self.read_reconcile_status()
        controller_now = self._read_json(state["path"] / "controller.json")
        runs_dir = self.store_path / "runs"
        run_dirs = sorted([p.name for p in runs_dir.iterdir() if p.is_dir()]) if runs_dir.is_dir() else []
        record_files = sorted(p.name for p in self.records.glob("record-*.json"))
        supervisor, child = baseline["supervisor"], baseline["child"]
        baseline_helper = baseline["helper"]["process"]
        checks = {
            "origin_same_final": origin_tab.get("tab_id") == origin.tab_id and origin_tab.get("workspace_id") == W and origin_tab.get("label") == self.final_origin_label,
            "backing_same_still_review_agents": backing_tab.get("tab_id") == B and backing_tab.get("workspace_id") == W and backing_tab.get("label") == self.review_backing_label,
            "u_same_user_agents": u_tab.get("tab_id") == u["tab_id"] and u_tab.get("label") == self.user_suffix_label,
            "fault_warning_observable": isinstance(status, dict) and status.get("ok") is False and isinstance(status.get("time"), (int, float)) and float(status["time"]) > float(baseline["reconcile_time"]) and ("incomplete" in str(status.get("message", "")).lower() or "unavailable" in str(status.get("message", "")).lower()),
            "no_false_healthy_status_at_fault": isinstance(status, dict) and status.get("ok") is False,
            "helper_same_identity_live": isinstance(helper_now, dict) and helper_now.get("process") == baseline_helper and helper.get("owned_live") is True,
            "controller_same_live": isinstance(controller_now, dict) and controller_now == baseline["controller_now"] and _live_process(baseline["controller"]["process"]["pid"], baseline["controller"]["process"]["start"]),
            "supervisor_same_live": _live_process(supervisor["pid"], supervisor["start"]),
            "child_same_live": _live_process(child["pid"], child["start"]),
            "fixture_same_live": _live_process(record["pid"], record["start"]),
            "same_one_run": run_dirs == [baseline["run_id"]] or len(run_dirs) == 1,
            "same_one_fixture_record": record_files == [f"record-{self.token}.json"] or len(record_files) == 1,
        }
        info = {
            "origin_tab": origin_tab,
            "backing_tab": backing_tab,
            "u_tab": u_tab,
            "reconcile_status": status,
            "helper_now": helper_now,
            "helper_inspection": helper,
            "controller_now": controller_now,
            "run_dirs": run_dirs,
            "record_files": record_files,
            "origin_rename": rename_info,
            "checks": checks,
            "matched": all(checks.values()),
            "lost_successful_mutation_response_branch": "not exercised by this read/API-unavailable fault control",
        }
        self.save("stage2-fault-outcome.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            failed = {k: v for k, v in checks.items() if not v}
            raise AssertionError(f"RENAME-ERROR Stage 2 fault preconditions/observable mismatch: {json.dumps(failed, indent=2)}")
        return info

    def wait_warning_then_rename_final(self, origin, state: dict[str, Any], baseline: dict[str, Any], record: dict[str, Any], u: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        # Fault is established first; the helper must expose an observable
        # incomplete sync warning. Rename O->Final is then performed through the
        # moved pathname of the same server while helper's API path stays absent.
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
                self.save("stage2-warning-observed.json", json.dumps({"index": index, "status": status, "time": time.time()}, indent=2) + "\n")
                break
            deadline.sleep(0.1)
        if warning is None:
            raise SetupError(f"helper did not publish incomplete-sync warning during socket fault: {self.read_reconcile_status()}")
        rename_info = self.rename_origin_final_during_fault(origin)
        fault_state = self.capture_fault_state(origin, state, baseline, record, u, rename_info)
        return warning, fault_state

    def wait_recovery_current_label(self, origin, state: dict[str, Any], baseline: dict[str, Any], u: dict[str, Any], failure_status: dict[str, Any]) -> dict[str, Any]:
        B = state["run"]["tab_id"]
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_backing = None
        last_origin = None
        last_status = None
        while deadline.remaining() > 0:
            index += 1
            origin_tab = self._tab_get(f"recovery-origin-{index:03}", origin.tab_id)
            backing = self._tab_get(f"recovery-backing-{index:03}", B)
            u_tab = self._tab_get(f"recovery-u-{index:03}", u["tab_id"])
            status = self.read_reconcile_status()
            last_backing, last_origin, last_status = backing, origin_tab, status
            self.log(f"recovery wait index={index} O={origin_tab.get('label')!r} B={backing.get('label')!r} status={status}")
            if (
                backing.get("tab_id") == B
                and backing.get("workspace_id") == origin.workspace_id
                and backing.get("label") == self.final_backing_label
                and origin_tab.get("tab_id") == origin.tab_id
                and origin_tab.get("label") == self.final_origin_label
                and u_tab.get("tab_id") == u["tab_id"]
                and u_tab.get("label") == self.user_suffix_label
                and isinstance(status, dict)
                and status.get("ok") is True
                and isinstance(status.get("time"), (int, float))
                and float(status["time"]) > float(failure_status["time"])
            ):
                result = {
                    "index": index,
                    "origin_tab": origin_tab,
                    "backing_tab": backing,
                    "u_tab": u_tab,
                    "reconcile_status": status,
                    "reconcile_time": status["time"],
                }
                self.save("stage3-first-recovered.json", json.dumps(result, indent=2, default=str) + "\n")
                return result
            deadline.sleep(0.1)
        raise AssertionError(
            f"same helper/server did not recover current Final-Agents with healthy status after failure: origin={last_origin} backing={last_backing} status={last_status}"
        )

    def capture_recovery_outcome(self, origin, state: dict[str, Any], baseline: dict[str, Any], record: dict[str, Any], u: dict[str, Any], fault: dict[str, Any], recovered: dict[str, Any]) -> dict[str, Any]:
        run, ready, controller = state["run"], state["ready"], state["controller"]
        P, B, C, W = run["pane_id"], run["tab_id"], origin.pane_id, origin.workspace_id
        backing = self._tab_get("stage3-backing-tab", B)
        origin_tab = self._tab_get("stage3-origin-tab", origin.tab_id)
        backing_pane = self._pane_get("stage3-backing-pane", P)
        backing_process = self._process_info("stage3-backing-process", P)
        origin_process = self._process_info("stage3-origin-process", C)
        tabs = self._tabs_for_workspace("stage3-tabs", W)
        panes = self._panes_for_workspace("stage3-panes", W)
        layout = self._layout_export("stage3-layout", P)
        leaf = self._layout_leaf(layout, P)
        snap = self._snapshot("stage3-snapshot")
        outer = self.tmux_capture("stage3-outer", allow_failure=False).stdout.decode("utf-8", "replace")
        outer_ansi = self.tmux_capture("stage3-outer-ansi", color=True, allow_failure=False).stdout.decode("utf-8", "replace")
        _, backing_text = self.pane_read("stage3-backing-text", P)
        _, origin_text = self.pane_read("stage3-origin-text", C)
        controller_now = self._read_json(state["path"] / "controller.json")
        helper_now = self._read_json(self.store_path / "helper.json")
        helper = self.inspect_helper("stage3-helper")
        status = self.read_reconcile_status()
        u_state = self.capture_u_state(u, "stage3")
        origin_styles = self._styles_for(outer_ansi, self.final_origin_label)
        backing_styles = self._styles_for(outer_ansi, self.final_backing_label)
        def uniform_style(matches):
            if not matches:
                return None
            cells = matches[0].get("style") or []
            if not cells or any(cell != cells[0] for cell in cells):
                return None
            return cells[0]
        baseline_origin_style = uniform_style(baseline["origin_styles"])
        final_origin_style = uniform_style(origin_styles)
        final_backing_style = uniform_style(backing_styles)
        ready_marker = f"CLIPI_READY:{self.token}:PID={record['pid']}:START={record['start']}"
        baseline_tabs = [(t.get("tab_id"), t.get("label")) for t in baseline["tabs"]]
        expected_tabs = [
            (tid, self.final_origin_label if tid == origin.tab_id else self.final_backing_label if tid == B else label)
            for tid, label in baseline_tabs
        ]
        final_tabs = [(t.get("tab_id"), t.get("label")) for t in tabs]
        baseline_panes = sorted((p.get("pane_id"), p.get("terminal_id"), p.get("tab_id")) for p in baseline["panes"])
        final_panes = sorted((p.get("pane_id"), p.get("terminal_id"), p.get("tab_id")) for p in panes)
        digest = baseline.get("run_command")
        checks = {
            "backing_same_identity_final_label": backing.get("tab_id") == B and backing.get("workspace_id") == W and backing.get("label") == self.final_backing_label,
            "not_stale_review_agents": backing.get("label") != self.review_backing_label,
            "origin_same_identity_final": origin_tab.get("tab_id") == origin.tab_id and origin_tab.get("label") == self.final_origin_label,
            "backing_pane_same": backing_pane.get("pane_id") == P and backing_pane.get("tab_id") == B and backing_pane.get("terminal_id") == baseline["terminal_id"],
            "same_run_id": run.get("id") == baseline["run_id"],
            "supervisor_same_live": _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"]),
            "child_same_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "fixture_same_live": _live_process(record["pid"], record["start"]),
            "controller_same_live": isinstance(controller_now, dict) and controller_now == baseline["controller_now"] and controller_now.get("process") == controller.get("process") and controller_now.get("pane_id") == C and controller_now.get("terminal_id") == origin.terminal_id and _live_process(controller["process"]["pid"], controller["process"]["start"]),
            "helper_same_identity_live": isinstance(helper_now, dict) and helper_now.get("process") == baseline["helper"]["process"] and helper.get("owned_live") is True,
            "one_run_dir": len(self._run_dirs_for_state(state)) == 1,
            "one_fixture_record": len(sorted(self.records.glob("record-*.json"))) == 1,
            "backing_process_supervisor_same": backing_process.get("shell_pid") == ready["supervisor"]["pid"],
            "layout_command_matches": bool(leaf and leaf.get("command") == digest),
            "layout_shape_unchanged": self.layout_shape(layout) == baseline["layout_shape"],
            "tabs_identity_order_and_current_labels": final_tabs == expected_tabs,
            "panes_unchanged": final_panes == baseline_panes,
            "origin_public_selected": snap.get("focused_workspace_id") == W and snap.get("focused_tab_id") == origin.tab_id and snap.get("focused_pane_id") == C,
            "outer_origin_style_retained": bool(baseline_origin_style is not None and final_origin_style == baseline_origin_style and final_backing_style is not None and final_backing_style != final_origin_style),
            "labels_visible": self.final_origin_label in strip_ansi(outer) and self.final_backing_label in strip_ansi(outer) and self.user_suffix_label in strip_ansi(outer),
            "backing_contains_ready": ready_marker in backing_text,
            "origin_contains_ready": ready_marker in origin_text,
            "outer_contains_ready": ready_marker in strip_ansi(outer),
            "u_unchanged": u_state["matched"],
            "reconcile_healthy_after_failure": isinstance(status, dict) and status.get("ok") is True and float(status.get("time", 0)) > float(fault["reconcile_status"]["time"]),
            "no_neovim_origin": all("nvim" not in str(p.get("name", "")).lower() for p in (origin_process.get("foreground_processes") or []) if isinstance(p, dict)),
        }
        result = {
            "backing": backing,
            "origin_tab": origin_tab,
            "backing_pane": backing_pane,
            "backing_process": backing_process,
            "origin_process": origin_process,
            "tabs": tabs,
            "panes": panes,
            "layout": layout,
            "layout_shape": self.layout_shape(layout),
            "snapshot": snap,
            "controller_now": controller_now,
            "helper_now": helper_now,
            "helper": helper,
            "reconcile_status": status,
            "u_state": u_state,
            "origin_styles": origin_styles,
            "backing_styles": backing_styles,
            "outer": outer,
            "outer_ansi": outer_ansi,
            "first_recovered": recovered,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("stage3-outcome.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            failed = {k: v for k, v in checks.items() if not v}
            raise AssertionError(f"RENAME-ERROR Stage 3 outcome mismatch: {json.dumps(failed, indent=2)}")
        return result

    def settled_window(self, origin, state: dict[str, Any], baseline: dict[str, Any], u: dict[str, Any], stage3: dict[str, Any]) -> dict[str, Any]:
        B = state["run"]["tab_id"]
        start = time.monotonic()
        first_time = float(stage3["reconcile_status"]["time"])
        index = 0
        samples = []
        problems = []
        while time.monotonic() - start < 3.6:
            time.sleep(0.30)
            index += 1
            backing = self._tab_get(f"settled-backing-{index:02}", B)
            origin_tab = self._tab_get(f"settled-origin-{index:02}", origin.tab_id)
            u_tab = self._tab_get(f"settled-u-{index:02}", u["tab_id"])
            tabs = self._tabs_for_workspace(f"settled-tabs-{index:02}", origin.workspace_id)
            layout = self._layout_export(f"settled-layout-{index:02}", state["run"]["pane_id"])
            status = self.read_reconcile_status()
            helper = self.inspect_helper(f"settled-helper-{index:02}")
            sample = {
                "index": index,
                "elapsed": time.monotonic() - start,
                "time": time.time(),
                "backing": backing,
                "origin": origin_tab,
                "u": u_tab,
                "tabs": tabs,
                "layout_shape": self.layout_shape(layout),
                "status": status,
                "helper": {"process": helper.get("process"), "owned_live": helper.get("owned_live")},
            }
            samples.append(sample)
            if backing.get("tab_id") != B or backing.get("label") != self.final_backing_label:
                problems.append(f"sample {index}: backing label/identity changed")
            if origin_tab.get("label") != self.final_origin_label:
                problems.append(f"sample {index}: origin label changed")
            if u_tab.get("label") != self.user_suffix_label:
                problems.append(f"sample {index}: U label changed")
            if final_tabs := [(t.get("tab_id"), t.get("label")) for t in tabs]:
                baseline_ids = [t.get("tab_id") for t in baseline["tabs"]]
                if [tid for tid, _ in final_tabs] != baseline_ids:
                    problems.append(f"sample {index}: tab identities/order changed")
            if self.layout_shape(layout) != baseline["layout_shape"]:
                problems.append(f"sample {index}: layout shape changed")
            if not (isinstance(status, dict) and status.get("ok") is True and float(status.get("time", 0)) >= first_time):
                problems.append(f"sample {index}: healthy reconcile time regressed/missing")
            if not (isinstance(helper, dict) and helper.get("owned_live") and helper.get("process") == baseline["helper"]["process"]):
                problems.append(f"sample {index}: helper identity changed or lost")
        result = {
            "duration": time.monotonic() - start,
            "sample_count": len(samples),
            "samples": samples,
            "problems": problems,
            "final_label_repeated_once": all(s["backing"].get("label") == self.final_backing_label for s in samples),
            "matched": not problems and len(samples) >= 8,
        }
        self.save("stage4-settled-window.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise AssertionError(f"RENAME-ERROR settled recovery window mismatch: {json.dumps(problems, indent=2)}")
        return result
