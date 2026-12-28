"""RENAME-ORIGIN support: explicit origin rename keeps identity and updates backing label.

Extends the retained real original-Herdr-TUI/private-tmux/clean-Neovim harness.
The controlled external pi executable is the real subprocess invoked by hp, not
product instrumentation; no Herdr backend is mocked.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

from tests.hp.cli_pi_support import CliPiRuntimeMixin
from tests.hp.launch_repeat_support import LaunchRepeatRuntime
from tests.hp.place_a_support import (
    Deadline,
    PlaceARuntime,
    SetupError,
    _json_envelope,
    _live_process,
    _pane_from,
    _proc_cmdline,
    _process_stat,
    _result,
    _sgr_style,
    _snapshot_from,
    _tab_from,
    strip_ansi,
)


class RenameOriginRuntime(CliPiRuntimeMixin, LaunchRepeatRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_cli_pi()
        self.helper_record: dict[str, Any] | None = None
        self.review_origin_label = "Review"
        self.review_backing_label = "[Review]"

    def _write_identity(self) -> None:
        PlaceARuntime._write_identity(self)

    # ---------- public reads ----------
    def _snapshot(self, label: str) -> dict[str, Any]:
        result = self.session_command(label, ["api", "snapshot"], allow_failure=False)
        return _snapshot_from(_json_envelope(result.stdout))

    def _tab_get(self, label: str, tab_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["tab", "get", tab_id], allow_failure=False)
        return _tab_from(_json_envelope(result.stdout))

    def _pane_get(self, label: str, pane_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["pane", "get", pane_id], allow_failure=False)
        return _pane_from(_json_envelope(result.stdout))

    def _tabs_for_workspace(self, label: str, workspace_id: str) -> list[dict[str, Any]]:
        result = self.session_command(label, ["tab", "list", "--workspace", workspace_id], allow_failure=False)
        return _result(_json_envelope(result.stdout)).get("tabs", [])

    def _panes_for_workspace(self, label: str, workspace_id: str) -> list[dict[str, Any]]:
        result = self.session_command(label, ["pane", "list", "--workspace", workspace_id], allow_failure=False)
        return _result(_json_envelope(result.stdout)).get("panes", [])

    def _layout_export(self, label: str, pane_id: str) -> dict[str, Any]:
        payload = self.socket_call(label, "layout.export", {"pane_id": pane_id})
        body = _result(payload)
        layout = body.get("layout")
        if not isinstance(layout, dict):
            raise SetupError(f"{label}: layout.export response has no layout")
        return layout

    def _layout_leaf(self, layout: dict[str, Any], pane_id: str) -> dict[str, Any] | None:
        root = (layout or {}).get("layout", layout or {}).get("root", {}) if isinstance(layout, dict) else {}

        def find(node: dict[str, Any]) -> dict[str, Any] | None:
            if node.get("type") == "pane":
                return node if node.get("pane_id") == pane_id else None
            if node.get("type") == "split":
                return find(node.get("first", {})) or find(node.get("second", {}))
            return None

        return find(root or {})

    # ---------- Stage 1 setup ----------
    def inspect_helper(self, label: str) -> dict[str, Any]:
        helper = self._read_json(self.store_path / "helper.json")
        if not isinstance(helper, dict):
            raise SetupError(f"{label}: helper.json not published")
        identity = helper.get("process") or {}
        pid, start = identity.get("pid"), identity.get("start")
        live = bool(pid and start and _live_process(pid, start))
        argv = _proc_cmdline(int(pid)) if live else []
        expected_tail = ["_helper", self.socket_path, str(self.store_path.parent)]
        owned = bool(
            live
            and helper.get("socket") == self.socket_path
            and argv
            and argv[-3:] == expected_tail
            and self.hp_bin in argv
        )
        info = {
            "helper": helper,
            "process": identity,
            "live": live,
            "argv": argv,
            "expected_argv_tail": expected_tail,
            "socket_matches_owned": helper.get("socket") == self.socket_path,
            "owned_live": owned,
        }
        self.save(f"{label}-helper.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def wait_live_helper(self) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last: dict[str, Any] | None = None
        while deadline.remaining() > 0:
            index += 1
            helper = self._read_json(self.store_path / "helper.json")
            if isinstance(helper, dict):
                try:
                    last = self.inspect_helper(f"helper-wait-{index:02}")
                except SetupError:
                    last = None
                if last and last.get("owned_live"):
                    self.helper_record = last
                    self.save("stage1-helper.json", json.dumps(last, indent=2, default=str) + "\n")
                    return last
            self.log(f"helper-wait index={index} present={bool(helper)}")
            deadline.sleep(0.5)
        raise SetupError(f"owned helper did not become live within 30s: {last}")

    def create_review_user_tab(self, origin) -> dict[str, Any]:
        label = self.review_backing_label
        created = self.session_command(
            "u-create",
            [
                "tab", "create", "--workspace", origin.workspace_id,
                "--cwd", str(self.repo), "--label", label, "--no-focus",
            ],
            allow_failure=False,
        )
        body = _result(_json_envelope(created.stdout))
        tab, root = body.get("tab"), body.get("root_pane")
        pane_id = root.get("pane_id") if isinstance(root, dict) else (str(root) if root else None)
        if not isinstance(tab, dict) or not tab.get("tab_id") or not pane_id:
            raise SetupError(f"U tab create response missing tab/root pane: {created.stdout!r}")
        tab_id = tab["tab_id"]
        tab_info = self._tab_get("u-baseline-tab", tab_id)
        pane_info = self._pane_get("u-baseline-pane", pane_id)
        if (
            tab_info.get("tab_id") != tab_id
            or tab_info.get("workspace_id") != origin.workspace_id
            or tab_info.get("label") != label
            or tab_id == origin.tab_id
            or pane_info.get("pane_id") != pane_id
            or pane_info.get("tab_id") != tab_id
            or pane_info.get("workspace_id") != origin.workspace_id
        ):
            raise SetupError("unrelated U baseline public read-back invalid")

        deadline = Deadline(self.MAX_WAIT)
        index = 0
        shell_pid = None
        shell_start = None
        shell_info: dict[str, Any] | None = None
        while deadline.remaining() > 0:
            index += 1
            shell_info = self._process_info(f"u-shell-{index:02}", pane_id)
            candidate = shell_info.get("shell_pid")
            if candidate and _live_process(candidate):
                stat = _process_stat(candidate)
                if stat:
                    shell_pid, shell_start = candidate, stat["start"]
                    break
            deadline.sleep(0.5)
        if shell_pid is None or shell_start is None:
            raise SetupError("unrelated U ordinary shell did not become live")

        marker = f"HpRenameUser{self.run_id.upper()}Z"
        self.session_command("u-marker-text", ["pane", "send-text", pane_id, f"echo {marker}"], allow_failure=False)
        self.session_command("u-marker-enter", ["pane", "send-keys", pane_id, "enter"], allow_failure=False)
        marker_deadline = Deadline(self.MAX_WAIT)
        marker_text = ""
        marker_index = 0
        while marker_deadline.remaining() > 0:
            marker_index += 1
            _, marker_text = self.pane_read(f"u-marker-{marker_index:02}", pane_id)
            if marker in marker_text:
                break
            marker_deadline.sleep(0.5)
        if marker not in marker_text:
            raise SetupError("unrelated U shell marker was not rendered")
        self.save("u-baseline-text.txt", marker_text)

        panes = self._panes_for_workspace("u-baseline-panes", origin.workspace_id)
        u_panes = [pane for pane in panes if pane.get("tab_id") == tab_id]
        if not any(
            pane.get("pane_id") == pane_id and pane.get("terminal_id") == pane_info.get("terminal_id")
            for pane in u_panes
        ):
            raise SetupError("baseline U pane list does not contain returned root pane")
        layout = self._layout_export("u-baseline-layout", pane_id)
        leaf = self._layout_leaf(layout, pane_id)
        if not leaf:
            raise SetupError("baseline U layout leaf not found")
        snap = self._snapshot("u-baseline-snapshot")
        if not (
            snap.get("focused_workspace_id") == origin.workspace_id
            and snap.get("focused_tab_id") == origin.tab_id
            and snap.get("focused_pane_id") == origin.pane_id
        ):
            raise SetupError("origin O not selected after creating unrelated U")
        self.log(
            f"U baseline tab={tab_id} pane={pane_id} terminal={pane_info.get('terminal_id')} "
            f"shell={shell_pid}/{shell_start} marker={marker}"
        )
        return {
            "tab_id": tab_id,
            "pane_id": pane_id,
            "terminal_id": pane_info.get("terminal_id"),
            "label": label,
            "workspace_id": origin.workspace_id,
            "tab": tab_info,
            "pane": pane_info,
            "panes": u_panes,
            "layout": layout,
            "layout_command": leaf.get("command"),
            "process_info": shell_info,
            "shell_u": {"pid": shell_pid, "start": shell_start},
            "marker_u": marker,
            "screen_text": marker_text,
        }

    def capture_u_state(self, u: dict[str, Any], label: str) -> dict[str, Any]:
        tab = self._tab_get(f"{label}-u-tab", u["tab_id"])
        pane = self._pane_get(f"{label}-u-pane", u["pane_id"])
        process = self._process_info(f"{label}-u-process", u["pane_id"])
        _, text = self.pane_read(f"{label}-u-text", u["pane_id"])
        layout = self._layout_export(f"{label}-u-layout", u["pane_id"])
        leaf = self._layout_leaf(layout, u["pane_id"])
        panes = self._panes_for_workspace(f"{label}-u-panes", u["workspace_id"])
        u_panes = [item for item in panes if item.get("tab_id") == u["tab_id"]]
        shell = u["shell_u"]
        checks = {
            "tab_identity_preserved": tab.get("tab_id") == u["tab_id"],
            "tab_workspace_preserved": tab.get("workspace_id") == u["workspace_id"],
            "tab_label_preserved": tab.get("label") == u["label"] == self.review_backing_label,
            "pane_identity_preserved": pane.get("pane_id") == u["pane_id"] and pane.get("terminal_id") == u["terminal_id"],
            "panes_identity_preserved": sorted(
                (item.get("pane_id"), item.get("terminal_id")) for item in u_panes
            ) == sorted(
                (item.get("pane_id"), item.get("terminal_id")) for item in u["panes"]
            ),
            "shell_same_live": _live_process(shell["pid"], shell["start"]),
            "shell_marker_present": u["marker_u"] in text,
            "layout_command_preserved": bool(leaf and leaf.get("command") == u["layout_command"]),
        }
        result = {
            "tab": tab,
            "pane": pane,
            "panes": u_panes,
            "process_info": process,
            "text": text,
            "layout": layout,
            "layout_command": leaf.get("command") if leaf else None,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save(f"{label}-u-state.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise AssertionError(f"unrelated U changed at {label}: {json.dumps(checks, indent=2)}")
        return result

    def capture_stage1_baseline(self, origin, state: dict[str, Any], record: dict[str, Any], u: dict[str, Any]) -> dict[str, Any]:
        run, ready, controller = state["run"], state["ready"], state["controller"]
        P, B, C = run["pane_id"], run["tab_id"], origin.pane_id
        helper = self.helper_record or self.wait_live_helper()
        origin_tab = self._tab_get("stage1-origin-tab", origin.tab_id)
        backing_tab = self._tab_get("stage1-backing-tab", B)
        backing_pane = self._pane_get("stage1-backing-pane", P)
        backing_process = self._process_info("stage1-backing-process", P)
        backing_layout = self._layout_export("stage1-backing-layout", P)
        backing_leaf = self._layout_leaf(backing_layout, P)
        origin_pane = self._pane_get("stage1-origin-pane", C)
        snap = self._snapshot("stage1-snapshot")
        outer = self.tmux_capture("stage1-outer", allow_failure=False).stdout.decode("utf-8", "replace")
        outer_ansi = self.tmux_capture("stage1-outer-ansi", color=True, allow_failure=False).stdout.decode("utf-8", "replace")
        _, backing_text = self.pane_read("stage1-backing-text", P)
        _, origin_text = self.pane_read("stage1-origin-text", C)
        controller_now = self._read_json(state["path"] / "controller.json")
        u_state = self.capture_u_state(u, "stage1")
        checks = {
            "origin_label_before": origin_tab.get("label") == origin.label == "Editor",
            "backing_label_before": backing_tab.get("label") == "[Editor]",
            "backing_identity": backing_tab.get("tab_id") == B and backing_tab.get("workspace_id") == origin.workspace_id,
            "backing_pane_identity": backing_pane.get("pane_id") == P and backing_pane.get("tab_id") == B,
            "backing_terminal_dedicated": backing_pane.get("terminal_id") == run.get("terminal_id")
            and backing_pane.get("workspace_id") == origin.workspace_id,
            "backing_process_supervisor_same": backing_process.get("shell_pid") == ready["supervisor"]["pid"],
            "backing_layout_command_same": bool(
                backing_leaf and backing_leaf.get("command") == run.get("command")
            ),
            "origin_pane_identity": origin_pane.get("pane_id") == C
            and origin_pane.get("tab_id") == origin.tab_id
            and origin_pane.get("workspace_id") == origin.workspace_id,
            "origin_terminal_matches": origin_pane.get("terminal_id") == origin.terminal_id,
            "same_workspace": origin_tab.get("workspace_id") == backing_tab.get("workspace_id") == origin.workspace_id,
            "origin_selected": snap.get("focused_workspace_id") == origin.workspace_id
            and snap.get("focused_tab_id") == origin.tab_id
            and snap.get("focused_pane_id") == C,
            "controller_same_live": bool(
                isinstance(controller_now, dict)
                and controller_now.get("process") == controller.get("process")
                and _live_process(controller["process"]["pid"], controller["process"]["start"])
            ),
            "supervisor_live": _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"]),
            "child_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "fixture_live": _live_process(record["pid"], record["start"]),
            "helper_owned_live": bool(helper.get("owned_live")),
            "one_run_dir": len(self._run_dirs_for_state(state)) == 1,
            "one_fixture_record": len(sorted(self.records.glob("record-*.json"))) == 1,
            "u_matched": u_state["matched"],
            "labels_visible": origin.label in strip_ansi(outer) and "[Editor]" in strip_ansi(outer),
            "backing_contains_ready": f"CLIPI_READY:{self.token}:PID={record['pid']}:START={record['start']}" in backing_text,
            "origin_contains_ready": f"CLIPI_READY:{self.token}:PID={record['pid']}:START={record['start']}" in origin_text,
        }
        baseline = {
            "run_id": run["id"],
            "pane_id": P,
            "tab_id": B,
            "origin_tab_id": origin.tab_id,
            "origin_pane_id": C,
            "origin_terminal_id": origin.terminal_id,
            "terminal_id": run.get("terminal_id"),
            "origin_tab": origin_tab,
            "origin_pane": origin_pane,
            "backing_tab": backing_tab,
            "backing_pane": backing_pane,
            "backing_process": backing_process,
            "backing_layout": backing_layout,
            "backing_layout_command": backing_leaf.get("command") if backing_leaf else None,
            "snapshot": snap,
            "supervisor": ready["supervisor"],
            "child": ready["child"],
            "fixture": {"pid": record["pid"], "start": record["start"]},
            "controller": controller,
            "controller_now": controller_now,
            "helper": helper,
            "u": u,
            "outer": outer,
            "outer_ansi": outer_ansi,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("stage1-baseline.json", json.dumps(baseline, indent=2, default=str) + "\n")
        if not baseline["matched"]:
            raise SetupError(f"RENAME-ORIGIN Stage 1 preconditions not established: {json.dumps(checks, indent=2)}")
        return baseline

    def _run_dirs_for_state(self, state: dict[str, Any]) -> list[Path]:
        runs_root = state["path"].parent
        return sorted(p for p in runs_root.iterdir() if p.is_dir())

    # ---------- Stage 2: rename origin and await helper correction ----------
    def rename_origin_to_review(self, origin) -> dict[str, Any]:
        result = self.session_command(
            "origin-rename-review",
            ["tab", "rename", origin.tab_id, self.review_origin_label],
            allow_failure=False,
        )
        tab = self._tab_get("stage2-origin-tab-immediate", origin.tab_id)
        info = {
            "command_status": result.returncode,
            "command_stdout": result.stdout.decode("utf-8", "replace"),
            "command_stderr": result.stderr.decode("utf-8", "replace"),
            "origin_tab": tab,
            "origin_renamed": tab.get("label") == self.review_origin_label and tab.get("tab_id") == origin.tab_id,
        }
        self.save("stage2-origin-rename.json", json.dumps(info, indent=2) + "\n")
        if not info["origin_renamed"]:
            raise SetupError(f"origin rename did not commit Review: {tab}")
        origin.label = self.review_origin_label
        return info

    def wait_backing_relabel(self, origin, state: dict[str, Any], u: dict[str, Any]) -> dict[str, Any]:
        B = state["run"]["tab_id"]
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last: dict[str, Any] = {}
        while deadline.remaining() > 0:
            index += 1
            backing = self._tab_get(f"stage2-backing-wait-{index:02}", B)
            origin_tab = self._tab_get(f"stage2-origin-wait-{index:02}", origin.tab_id)
            u_tab = self._tab_get(f"stage2-u-wait-{index:02}", u["tab_id"])
            tabs = self._tabs_for_workspace(f"stage2-tabs-wait-{index:02}", origin.workspace_id)
            last = {
                "index": index,
                "backing": backing,
                "origin_tab": origin_tab,
                "u_tab": u_tab,
                "tabs": tabs,
            }
            ok = (
                backing.get("tab_id") == B
                and backing.get("label") == self.review_backing_label
                and origin_tab.get("tab_id") == origin.tab_id
                and origin_tab.get("label") == self.review_origin_label
                and u_tab.get("tab_id") == u["tab_id"]
                and u_tab.get("label") == self.review_backing_label
            )
            self.log(
                f"rename-wait index={index} B={backing.get('label')!r} "
                f"O={origin_tab.get('label')!r} U={u_tab.get('label')!r}"
            )
            if ok:
                last["settled"] = True
                self.save("stage2-relabel-settled.json", json.dumps(last, indent=2, default=str) + "\n")
                return last
            deadline.sleep(0.5)
        last["settled"] = False
        self.save("stage2-relabel-timeout.json", json.dumps(last, indent=2, default=str) + "\n")
        raise AssertionError(f"owned backing tab B did not acquire [Review] within 30s: {last['backing']}")

    def capture_stage2_outcome(
        self, origin, state: dict[str, Any], baseline: dict[str, Any], record: dict[str, Any],
        u: dict[str, Any], relabel: dict[str, Any],
    ) -> dict[str, Any]:
        run, ready, controller = state["run"], state["ready"], state["controller"]
        P, B, C = run["pane_id"], run["tab_id"], origin.pane_id
        backing = self._tab_get("stage2-backing-tab", B)
        origin_tab = self._tab_get("stage2-origin-tab", origin.tab_id)
        backing_pane = self._pane_get("stage2-backing-pane", P)
        backing_process = self._process_info("stage2-backing-process", P)
        snap = self._snapshot("stage2-snapshot")
        outer = self.tmux_capture("stage2-outer", allow_failure=False).stdout.decode("utf-8", "replace")
        outer_ansi = self.tmux_capture("stage2-outer-ansi", color=True, allow_failure=False).stdout.decode("utf-8", "replace")
        _, backing_text = self.pane_read("stage2-backing-text", P)
        _, origin_text = self.pane_read("stage2-origin-text", C)
        controller_now = self._read_json(state["path"] / "controller.json")
        helper = self.inspect_helper("stage2-helper")
        reconcile = self._read_json(self.store_path / "reconcile-status.json")
        u_state = self.capture_u_state(u, "stage2")
        style_origin: list[dict[str, Any]] = []
        style_backing: list[dict[str, Any]] = []
        for line in outer_ansi.splitlines():
            style_origin.extend(_sgr_style(line, self.review_origin_label))
            style_backing.extend(_sgr_style(line, self.review_backing_label))
        origin_style = style_origin[0]["style"] if style_origin else None
        backing_style = style_backing[0]["style"] if style_backing else None
        ready_marker = f"CLIPI_READY:{self.token}:PID={record['pid']}:START={record['start']}"
        checks = {
            "backing_same_identity_relabelled": backing.get("tab_id") == B
            and backing.get("label") == self.review_backing_label
            and backing.get("workspace_id") == origin.workspace_id,
            "origin_same_identity_renamed": origin_tab.get("tab_id") == origin.tab_id
            and origin_tab.get("label") == self.review_origin_label,
            "backing_pane_same": backing_pane.get("pane_id") == P
            and backing_pane.get("tab_id") == B
            and backing_pane.get("terminal_id") == run.get("terminal_id"),
            "supervisor_same_live": _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"]),
            "child_same_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "fixture_same_live": _live_process(record["pid"], record["start"]),
            "controller_same_live": bool(
                isinstance(controller_now, dict)
                and controller_now.get("process") == controller.get("process")
                and _live_process(controller["process"]["pid"], controller["process"]["start"])
            ),
            "helper_still_owned_live": bool(helper.get("owned_live")),
            "one_run_dir": len(self._run_dirs_for_state(state)) == 1,
            "one_fixture_record": len(sorted(self.records.glob("record-*.json"))) == 1,
            "u_matched": u_state["matched"],
            "origin_public_selected": snap.get("focused_workspace_id") == origin.workspace_id
            and snap.get("focused_tab_id") == origin.tab_id
            and snap.get("focused_pane_id") == C,
            "origin_outer_style_present": origin_style is not None,
            "backing_outer_style_present": backing_style is not None,
            "origin_style_differs_from_backing": origin_style is not None
            and backing_style is not None and origin_style != backing_style,
            "backing_process_supervisor_same": backing_process.get("shell_pid") == ready["supervisor"]["pid"],
            "duplicate_label_visible_both_occurrences": len(style_backing) >= 2,
            "backing_contains_ready": ready_marker in backing_text,
            "origin_contains_ready": ready_marker in origin_text,
            "outer_contains_ready": ready_marker in strip_ansi(outer),
            "helper_reconcile_status_present_or_optional": True,
        }
        result = {
            "backing_tab": backing,
            "origin_tab": origin_tab,
            "backing_pane": backing_pane,
            "backing_process": backing_process,
            "snapshot": snap,
            "controller_now": controller_now,
            "helper": helper,
            "reconcile_status": reconcile,
            "u_state": u_state,
            "outer": outer,
            "outer_ansi": outer_ansi,
            "outer_origin_styles": style_origin,
            "outer_backing_agent_styles": style_backing,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("stage2-outcome.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            failed = {k: v for k, v in checks.items() if not v}
            raise AssertionError(f"RENAME-ORIGIN Stage 2 outcome mismatch: {json.dumps(failed, indent=2)}")
        return result

    # ---------- Stage 3: detach, explicit attach by origin identity ----------
    def verify_after_detach(self, state: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
        old = state.get("controller") or {}
        Hs, child = state["ready"]["supervisor"], state["ready"]["child"]
        checks = {
            "old_client_dead": not _live_process(old["process"]["pid"], old["process"]["start"]),
            "controller_file_absent": self._read_json(state["path"] / "controller.json") is None,
            "supervisor_live": _live_process(Hs["pid"], Hs["start"]),
            "child_live": _live_process(child["pid"], child["start"]),
            "fixture_live": _live_process(record["pid"], record["start"]),
            "one_run_dir": len(self._run_dirs_for_state(state)) == 1,
            "one_fixture_record": len(sorted(self.records.glob("record-*.json"))) == 1,
        }
        info = {"checks": checks, "matched": all(checks.values()), "old_controller": old}
        self.save("stage3-after-detach.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["matched"]:
            raise SetupError(f"original run not retained after detach: {json.dumps(checks, indent=2)}")
        return info

    def submit_attach(self, origin) -> str:
        command = shlex.join([self.hp_bin, "attach"])
        self.save("stage3-attach-command.txt", command + "\n")
        self.submit_line(origin, command, "stage3-attach")
        return command

    def wait_attach_controller(self, state: dict[str, Any], old_controller: dict[str, Any]) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        old_proc = old_controller["process"]
        path = state["path"] / "controller.json"
        while deadline.remaining() > 0:
            index += 1
            current = self._read_json(path)
            live = new_identity = False
            if isinstance(current, dict) and isinstance(current.get("process"), dict):
                proc = current["process"]
                live = _live_process(proc.get("pid"), proc.get("start"))
                new_identity = proc.get("pid") != old_proc.get("pid") or str(proc.get("start")) != str(old_proc.get("start"))
            self.log(f"attach-controller wait index={index} present={bool(current)} live={live} new={new_identity}")
            if live and new_identity:
                info = {
                    "controller": current,
                    "old_controller": old_controller,
                    "new_client_live": live,
                    "old_client_dead": not _live_process(old_proc["pid"], old_proc["start"]),
                    "new_identity_differs": new_identity,
                    "one_run_dir": len(self._run_dirs_for_state(state)) == 1,
                    "one_fixture_record": len(sorted(self.records.glob("record-*.json"))) == 1,
                }
                self.save("stage3-attach-controller.json", json.dumps(info, indent=2, default=str) + "\n")
                if not all(info[k] for k in ("new_client_live", "old_client_dead", "new_identity_differs", "one_run_dir", "one_fixture_record")):
                    raise AssertionError(f"attach controller continuity invalid: {info}")
                self.hp_state = {**state, "controller": current}
                return current
            deadline.sleep(0.25)
        self.archive_hp_state("attach-controller-timeout")
        raise SetupError("explicit hp attach did not publish new live controller within 30s")

    def evaluate_stage3_final(
        self, origin, state: dict[str, Any], baseline: dict[str, Any], stage2: dict[str, Any],
        record: dict[str, Any], u: dict[str, Any], attachment: dict[str, Any],
        ready_marker: str, echo_marker: str, echo_summary: dict[str, Any],
        final: dict[str, Any], fence: dict[str, Any], start_seq: int,
    ) -> dict[str, Any]:
        run, ready, controller = self.hp_state["run"], self.hp_state["ready"], self.hp_state["controller"]
        P, B, C, O, W = run["pane_id"], run["tab_id"], origin.pane_id, origin.tab_id, origin.workspace_id
        layout_root = final["layout_export"].get("layout", {}).get("root", {})
        def find_leaf(node: dict[str, Any]) -> dict[str, Any] | None:
            if node.get("type") == "pane":
                return node if node.get("pane_id") == P else None
            return find_leaf(node.get("first", {})) or find_leaf(node.get("second", {}))

        leaf = find_leaf(layout_root)
        tabs = final["tabs"]
        backing_tab = final["backing_tab"]
        backing_pane = final["backing_pane"]
        backing_process = final["backing_process"]
        snap = final["snapshot"]
        base_styles = stage2["outer_origin_styles"]
        final_origin_styles, final_backing_styles = [], []
        for line in final["outer_ansi"].splitlines():
            final_origin_styles.extend(_sgr_style(line, self.review_origin_label))
            final_backing_styles.extend(_sgr_style(line, self.review_backing_label))
        base_style = base_styles[0]["style"] if base_styles else None
        final_style = final_origin_styles[0]["style"] if final_origin_styles else None
        final_backing_style = final_backing_styles[0]["style"] if final_backing_styles else None
        style_matches = bool(
            base_style is not None and final_style == base_style
            and final_backing_style is not None and final_backing_style != final_style
        )
        entries = fence.get("entries", [])
        fence1_seq = fence.get("fence1_seq")
        in_window = [
            entry for entry in entries
            if start_seq < entry["seq"] < (fence1_seq or 0)
            and entry["payload"].get("event") in {"workspace_focused", "tab_focused", "pane_focused"}
        ]
        violations = []
        for entry in in_window:
            event, data = entry["payload"].get("event"), entry["payload"].get("data", {})
            if event == "workspace_focused":
                wrong = data.get("workspace_id") != W
            elif event == "tab_focused":
                wrong = data.get("tab_id") != O or data.get("workspace_id") != W
            else:
                wrong = data.get("pane_id") != C or data.get("workspace_id") != W
            if wrong:
                violations.append({"seq": entry["seq"], "payload": entry["payload"]})
        u_state = self.capture_u_state(u, "stage3")
        controller_now = self._read_json(state["path"] / "controller.json")
        checks = {
            "same_run_id": run.get("id") == baseline["run_id"],
            "same_pane_tab_origin": P == baseline["pane_id"] and B == baseline["tab_id"]
            and origin.tab_id == baseline["origin_tab_id"] and C == baseline["origin_pane_id"],
            "backing_label_review_agents": backing_tab.get("tab_id") == B
            and backing_tab.get("label") == self.review_backing_label
            and backing_tab.get("workspace_id") == W,
            "backing_pane_same_workspace_tab_terminal": backing_pane.get("workspace_id") == W
            and backing_pane.get("tab_id") == B and backing_pane.get("terminal_id") == baseline["terminal_id"],
            "supervisor_same_live": _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"]),
            "child_same_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "fixture_same_live": _live_process(record["pid"], record["start"]),
            "controller_new_live": bool(
                isinstance(controller_now, dict)
                and controller_now.get("process") == controller.get("process")
                and controller_now.get("process") != baseline["controller"].get("process")
                and _live_process(controller["process"]["pid"], controller["process"]["start"])
            ),
            "old_client_dead": not _live_process(
                baseline["controller"]["process"]["pid"], baseline["controller"]["process"]["start"]
            ),
            "controller_host_origin": controller.get("pane_id") == C
            and controller.get("terminal_id") == origin.terminal_id,
            "one_run_dir": len(self._run_dirs_for_state(state)) == 1,
            "one_fixture_record": len(sorted(self.records.glob("record-*.json"))) == 1,
            "backing_process_supervisor_same": backing_process.get("shell_pid") == ready["supervisor"]["pid"],
            "layout_command_matches": bool(leaf and leaf.get("command") == run.get("command")),
            "backing_contains_ready": ready_marker in final["backing_text"],
            "origin_contains_ready": ready_marker in final["origin_text"],
            "outer_contains_ready": ready_marker in strip_ansi(final["outer"]),
            "backing_contains_echo": echo_marker in final["backing_text"],
            "origin_contains_echo": echo_marker in final["origin_text"],
            "outer_contains_echo": echo_marker in strip_ansi(final["outer"]),
            "echo_marker_settled_all": bool(echo_summary.get("settled")),
            "final_public_selected_origin": snap.get("focused_workspace_id") == W
            and snap.get("focused_tab_id") == O and snap.get("focused_pane_id") == C,
            "outer_origin_style_retained": style_matches,
            "event_subscription_valid": bool(fence.get("valid")),
            "event_fence1_received": fence1_seq is not None,
            "event_fence2_received": fence.get("fence2_seq") is not None,
            "no_non_origin_focus": not violations,
            "u_unchanged": u_state["matched"],
            "duplicate_label_preserved": sum(
                1 for tab in tabs if tab.get("label") == self.review_backing_label
            ) >= 2,
        }
        result = {
            "checks": checks,
            "in_window_focus_count": len(in_window),
            "focus_violations": violations,
            "style_evidence": {
                "stage2_origin_styles": base_styles,
                "final_origin_styles": final_origin_styles,
                "final_backing_styles": final_backing_styles,
            },
            "u_state": u_state,
            "controller_now": controller_now,
            "attachment": attachment,
            "matched": all(checks.values()),
        }
        self.save("stage3-outcome.json", json.dumps(result, indent=2, default=str) + "\n")
        self.save("stage3-outer-focus-style.json", json.dumps(result["style_evidence"], indent=2, default=str) + "\n")
        if not result["matched"]:
            failed = {k: v for k, v in checks.items() if not v}
            raise AssertionError(f"RENAME-ORIGIN Stage 3 outcome mismatch: {json.dumps(failed, indent=2)}")
        return result
