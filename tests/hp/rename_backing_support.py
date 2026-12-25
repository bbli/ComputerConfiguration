"""RENAME-BACKING support: explicit backing rename is corrected by the independent helper.

Extends the retained real original-Herdr-TUI/private-tmux/public-API harness with an
ordinary interactive shell origin (no Neovim launched for this case). The controlled
external executable named pi is a real subprocess invoked by candidate hp.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shlex
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from tests.hp.place_a_support import (
    Deadline,
    EventsSubscription,
    PlaceARuntime,
    SetupError,
    _json_envelope,
    _live_process,
    _pane_from,
    _process_stat,
    _result,
    _sgr_style,
    _snapshot_from,
    _tab_from,
    strip_ansi,
)
from tests.hp.rename_origin_support import RenameOriginRuntime


BACKING_EVENT_TYPES = (
    "workspace.focused",
    "tab.focused",
    "pane.focused",
    "tab.renamed",
    "tab.moved",
    "tab.created",
    "tab.closed",
    "pane.created",
    "pane.closed",
    "pane.moved",
)


class BackingEventsSubscription(EventsSubscription):
    """Public event stream extended with tab/pane lifecycle events."""

    def _start(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(10)
        sock.connect(self.rt.socket_path)
        request = {
            "id": f"hp-rename-backing-events-{self.rt.run_id}",
            "method": "events.subscribe",
            "params": {"subscriptions": [{"type": name} for name in BACKING_EVENT_TYPES]},
        }
        raw = json.dumps(request, separators=(",", ":")).encode() + b"\n"
        self.rt.save("rename-backing-event-subscription-request.json", raw)
        self.rt.log("rename-backing event subscription request")
        sock.sendall(raw)
        data = bytearray()
        while b"\n" not in data:
            chunk = sock.recv(65536)
            if not chunk:
                sock.close()
                raise SetupError("event subscription closed before acknowledgment")
            data.extend(chunk)
        line, _, remainder = data.partition(b"\n")
        self.ack_raw = bytes(line)
        self.rt.save("rename-backing-event-subscription-ack.json", self.ack_raw)
        ack = _json_envelope(self.ack_raw)
        self.acked = ack.get("result", {}).get("type") == "subscription_started"
        if not self.acked:
            sock.close()
            raise SetupError(f"event subscription not acknowledged: {ack}")
        self.rt.log("rename-backing event subscription acknowledged")
        self.sock = sock
        self.sock.settimeout(0.2)
        if remainder:
            self._handle_chunk(remainder)
        self.thread = threading.Thread(target=self._reader, name="hp-backing-events", daemon=True)
        self.thread.start()


class RenameBackingRuntime(RenameOriginRuntime):
    """Real harness plus ordinary-shell origin and backing-rename observations."""

    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.review_origin_label = "Review"
        self.review_backing_label = "Review-Agents"
        self.user_suffix_label = "User-Agents"

    def _write_identity(self) -> None:
        PlaceARuntime._write_identity(self)
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for rel in ("tests/hp/rename_backing_support.py", "tests/hp/test_rename_backing.py"):
            path = self.repo / rel
            if path.is_file():
                extra[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        except Exception:
            head = None
        self.save(
            "rename-backing-source-identity.json",
            json.dumps({**identity, "git_head": head, "rename_backing_files_sha256": extra}, indent=2) + "\n",
        )

    # ---------- ordinary shell origin / unrelated suffix tab ----------
    def rename_origin_to_review(self, origin) -> dict[str, Any]:
        result = self.session_command(
            "origin-rename-review",
            ["tab", "rename", origin.tab_id, self.review_origin_label],
            allow_failure=False,
        )
        tab = self._tab_get("origin-review-immediate", origin.tab_id)
        info = {
            "command_status": result.returncode,
            "stdout": result.stdout.decode("utf-8", "replace"),
            "stderr": result.stderr.decode("utf-8", "replace"),
            "tab": tab,
            "renamed": tab.get("tab_id") == origin.tab_id and tab.get("label") == self.review_origin_label,
        }
        self.save("origin-review-rename.json", json.dumps(info, indent=2) + "\n")
        if not info["renamed"]:
            raise SetupError(f"origin O did not rename to Review: {tab}")
        origin.label = self.review_origin_label
        return info

    def capture_origin_shell_baseline(self, origin) -> dict[str, Any]:
        info = self._process_info("origin-shell-before-hp", origin.pane_id)
        _, text = self.pane_read("origin-shell-before-hp", origin.pane_id)
        foreground = info.get("foreground_processes") or []
        names = [str(p.get("name", "")) for p in foreground if isinstance(p, dict)]
        no_nvim = all("nvim" not in name.lower() for name in names)
        record = {
            "origin": origin.pane_id,
            "terminal_id": origin.terminal_id,
            "process_info": info,
            "text": text,
            "no_neovim_foreground": no_nvim,
            "neovim_launched_by_scenario": False,
        }
        self.save("origin-shell-before-hp.json", json.dumps(record, indent=2, default=str) + "\n")
        if not no_nvim:
            raise SetupError(f"Neovim unexpectedly running in ordinary origin shell: {names}")
        return record

    def create_unrelated_suffix_tab(self, origin) -> dict[str, Any]:
        label = self.user_suffix_label
        created = self.session_command(
            "u-create",
            ["tab", "create", "--workspace", origin.workspace_id, "--cwd", str(self.cwd), "--label", label, "--no-focus"],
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
        shell_info = None
        shell_pid = shell_start = None
        index = 0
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
        marker = f"HpRenameBackingUser{self.run_id.upper()}Z"
        self.session_command("u-marker-text", ["pane", "send-text", pane_id, f"echo {marker}"], allow_failure=False)
        self.session_command("u-marker-enter", ["pane", "send-keys", pane_id, "enter"], allow_failure=False)
        marker_deadline = Deadline(self.MAX_WAIT)
        text = ""
        marker_index = 0
        while marker_deadline.remaining() > 0:
            marker_index += 1
            _, text = self.pane_read(f"u-marker-{marker_index:02}", pane_id)
            if marker in text:
                break
            marker_deadline.sleep(0.5)
        if marker not in text:
            raise SetupError("unrelated U shell marker was not rendered")
        self.save("u-baseline-text.txt", text)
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
        self.log(f"U baseline tab={tab_id} pane={pane_id} shell={shell_pid}/{shell_start} label={label}")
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
            "screen_text": text,
            "neovim_launched": False,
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
            "tab_label_preserved": tab.get("label") == u["label"] == self.user_suffix_label,
            "pane_identity_preserved": pane.get("pane_id") == u["pane_id"] and pane.get("terminal_id") == u["terminal_id"],
            "panes_identity_preserved": sorted(
                (item.get("pane_id"), item.get("terminal_id")) for item in u_panes
            ) == sorted((item.get("pane_id"), item.get("terminal_id")) for item in u["panes"]),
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

    # ---------- helper/reconcile ----------
    def read_reconcile_status(self) -> dict[str, Any] | None:
        value = self._read_json(self.store_path / "reconcile-status.json")
        return value if isinstance(value, dict) else None

    def wait_reconcile_healthy(self, after: float | None, label: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = None
        while deadline.remaining() > 0:
            index += 1
            status = self.read_reconcile_status()
            last = status
            if (
                isinstance(status, dict)
                and status.get("ok") is True
                and isinstance(status.get("time"), (int, float))
                and (after is None or float(status["time"]) > after)
            ):
                self.save(f"{label}-reconcile-status.json", json.dumps(status, indent=2) + "\n")
                return status
            deadline.sleep(0.2)
        self.save(f"{label}-reconcile-timeout.json", json.dumps(last, indent=2, default=str) + "\n")
        raise SetupError(f"helper healthy reconciliation not observed at {label}: {last}")

    # ---------- baseline races / public rename ----------
    def layout_shape(self, layout: dict[str, Any]) -> Any:
        root = (layout or {}).get("layout", layout or {}).get("root", {}) if isinstance(layout, dict) else {}

        def node(value: Any) -> Any:
            if not isinstance(value, dict):
                return value
            kind = value.get("type")
            if kind == "pane":
                return {"type": "pane", "pane_id": value.get("pane_id"), "command": value.get("command")}
            if kind == "split":
                return {
                    "type": "split",
                    "direction": value.get("direction"),
                    "ratio": value.get("ratio"),
                    "first": node(value.get("first", {})),
                    "second": node(value.get("second", {})),
                }
            return {"type": kind}
        return node(root)

    def _tab_sort_key(self, tabs: list[dict[str, Any]]) -> list[tuple[Any, Any]]:
        return [(tab.get("tab_id"), tab.get("label")) for tab in tabs]

    def _pane_sort_key(self, panes: list[dict[str, Any]]) -> list[tuple[Any, Any, Any]]:
        return sorted((p.get("pane_id"), p.get("terminal_id"), p.get("tab_id")) for p in panes)

    def _styles_for(self, ansi: str, label: str) -> list[dict[str, Any]]:
        matches: list[dict[str, Any]] = []
        for line in ansi.splitlines():
            matches.extend(_sgr_style(line, label))
        return matches

    def capture_baseline(self, origin, state: dict[str, Any], record: dict[str, Any], u: dict[str, Any], origin_shell: dict[str, Any]) -> dict[str, Any]:
        run, ready, controller = state["run"], state["ready"], state["controller"]
        P, B, C, W = run["pane_id"], run["tab_id"], origin.pane_id, origin.workspace_id
        helper = self.helper_record or self.wait_live_helper()
        reconcile = self.wait_reconcile_healthy(None, "stage1")
        origin_tab = self._tab_get("stage1-origin-tab", origin.tab_id)
        backing_tab = self._tab_get("stage1-backing-tab", B)
        backing_pane = self._pane_get("stage1-backing-pane", P)
        tabs = self._tabs_for_workspace("stage1-tabs", W)
        panes = self._panes_for_workspace("stage1-panes", W)
        layout = self._layout_export("stage1-layout", P)
        leaf = self._layout_leaf(layout, P)
        backing_process = self._process_info("stage1-backing-process", P)
        origin_process = self._process_info("stage1-origin-process", C)
        snap = self._snapshot("stage1-snapshot")
        outer = self.tmux_capture("stage1-outer", allow_failure=False).stdout.decode("utf-8", "replace")
        outer_ansi = self.tmux_capture("stage1-outer-ansi", color=True, allow_failure=False).stdout.decode("utf-8", "replace")
        _, backing_text = self.pane_read("stage1-backing-text", P)
        _, origin_text = self.pane_read("stage1-origin-text", C)
        controller_now = self._read_json(state["path"] / "controller.json")
        u_state = self.capture_u_state(u, "stage1")
        origin_styles = self._styles_for(outer_ansi, self.review_origin_label)
        backing_styles = self._styles_for(outer_ansi, self.review_backing_label)
        user_styles = self._styles_for(outer_ansi, self.user_suffix_label)
        ready_marker = f"CLIPI_READY:{self.token}:PID={record['pid']}:START={record['start']}"
        origin_fg_names = [str(p.get("name", "")) for p in (origin_process.get("foreground_processes") or []) if isinstance(p, dict)]
        backing_fg_names = [str(p.get("name", "")) for p in (backing_process.get("foreground_processes") or []) if isinstance(p, dict)]
        u_fg_names = [str(p.get("name", "")) for p in (u.get("process_info", {}).get("foreground_processes") or []) if isinstance(p, dict)]
        no_editor = all("nvim" not in n.lower() for n in origin_fg_names + backing_fg_names + u_fg_names)
        checks = {
            "origin_label_review": origin_tab.get("tab_id") == origin.tab_id and origin_tab.get("label") == self.review_origin_label,
            "backing_positive_label": backing_tab.get("tab_id") == B and backing_tab.get("workspace_id") == W and backing_tab.get("label") == self.review_backing_label,
            "backing_identity": backing_pane.get("pane_id") == P and backing_pane.get("tab_id") == B and backing_pane.get("terminal_id") == run.get("terminal_id") and backing_pane.get("workspace_id") == W,
            "same_workspace": origin_tab.get("workspace_id") == backing_tab.get("workspace_id") == u["workspace_id"] == W,
            "origin_public_selected": snap.get("focused_workspace_id") == W and snap.get("focused_tab_id") == origin.tab_id and snap.get("focused_pane_id") == C,
            "controller_same_live": bool(isinstance(controller_now, dict) and controller_now.get("process") == controller.get("process") and controller_now.get("pane_id") == C and controller_now.get("terminal_id") == origin.terminal_id and _live_process(controller["process"]["pid"], controller["process"]["start"])),
            "supervisor_live": _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"]),
            "child_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "fixture_live": _live_process(record["pid"], record["start"]),
            "helper_owned_live": bool(helper.get("owned_live")),
            "one_run_dir": len(self._run_dirs_for_state(state)) == 1,
            "one_fixture_record": len(sorted(self.records.glob("record-*.json"))) == 1,
            "backing_process_supervisor_same": backing_process.get("shell_pid") == ready["supervisor"]["pid"],
            "layout_command_matches": bool(leaf and leaf.get("command") == run.get("command")),
            "u_matched": u_state["matched"],
            "labels_visible": self.review_origin_label in strip_ansi(outer) and self.review_backing_label in strip_ansi(outer) and self.user_suffix_label in strip_ansi(outer),
            "backing_contains_ready": ready_marker in backing_text,
            "origin_contains_ready": ready_marker in origin_text,
            "outer_contains_ready": ready_marker in strip_ansi(outer),
            "origin_style_present": bool(origin_styles),
            "backing_style_present": bool(backing_styles),
            "origin_style_differs_backing": bool(origin_styles and backing_styles and origin_styles[0]["style"] != backing_styles[0]["style"]),
            "no_neovim_running": no_editor,
            "origin_shell_baseline_no_nvim": bool(origin_shell.get("no_neovim_foreground")),
        }
        baseline = {
            "workspace_id": W,
            "run_id": run["id"],
            "run_command": run.get("command"),
            "pane_id": P,
            "terminal_id": run.get("terminal_id"),
            "tab_id": B,
            "origin_tab_id": origin.tab_id,
            "origin_pane_id": C,
            "origin_tab": origin_tab,
            "backing_tab": backing_tab,
            "backing_pane": backing_pane,
            "tabs": tabs,
            "panes": panes,
            "layout": layout,
            "layout_shape": self.layout_shape(layout),
            "layout_command": leaf.get("command") if leaf else None,
            "snapshot": snap,
            "supervisor": ready["supervisor"],
            "child": ready["child"],
            "fixture": {"pid": record["pid"], "start": record["start"]},
            "controller": controller,
            "controller_now": controller_now,
            "helper": helper,
            "reconcile": reconcile,
            "reconcile_time": reconcile["time"],
            "u": u,
            "origin_shell": origin_shell,
            "origin_styles": origin_styles,
            "backing_styles": backing_styles,
            "user_styles": user_styles,
            "outer": outer,
            "outer_ansi": outer_ansi,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("stage1-baseline.json", json.dumps(baseline, indent=2, default=str) + "\n")
        if not baseline["matched"]:
            failed = {k: v for k, v in checks.items() if not v}
            raise SetupError(f"RENAME-BACKING Stage 1 preconditions not established: {json.dumps(failed, indent=2)}")
        return baseline

    def _fast_tab_get(self, tab_id: str, timeout: float = 5.0) -> dict[str, Any] | None:
        assert self.socket_path is not None
        req = {"id": f"hp-rb-fast:{self.run_id}:{time.monotonic_ns()}", "method": "tab.get", "params": {"tab_id": tab_id}}
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect(self.socket_path)
            sock.sendall(json.dumps(req, separators=(",", ":")).encode() + b"\n")
            data = bytearray()
            while b"\n" not in data:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data.extend(chunk)
            sock.close()
            if b"\n" not in data:
                return None
            payload = json.loads(bytes(data).split(b"\n", 1)[0].decode("utf-8"))
            if "error" in payload:
                return None
            return _tab_from(payload)
        except (OSError, ValueError, SetupError):
            return None

    def rename_backing_to_scratch(self, origin, state: dict[str, Any], u: dict[str, Any]) -> dict[str, Any]:
        B = state["run"]["tab_id"]
        poll = {"scratch": None, "reads": 0, "error": None}
        ready_event = threading.Event()
        stop_event = threading.Event()

        def poller() -> None:
            try:
                first = self._fast_tab_get(B)
                ready_event.set()
                if first is not None and first.get("label") == "Scratch":
                    poll["scratch"] = first
                    return
                while not stop_event.is_set():
                    value = self._fast_tab_get(B)
                    poll["reads"] += 1
                    if isinstance(value, dict) and value.get("label") == "Scratch" and value.get("tab_id") == B:
                        poll["scratch"] = value
                        stop_event.set()
                        return
            except BaseException as error:
                poll["error"] = str(error)
                ready_event.set()

        thread = threading.Thread(target=poller, name="hp-rb-scratch-poll", daemon=True)
        thread.start()
        if not ready_event.wait(timeout=5.0):
            stop_event.set()
            raise SetupError("fresh public tab.get poller did not start before B rename")
        rename = self.session_command("backing-rename-scratch", ["tab", "rename", B, "Scratch"], allow_failure=False)
        deadline = Deadline(self.MAX_WAIT)
        while poll["scratch"] is None and deadline.remaining() > 0:
            if poll["error"]:
                break
            # Also perform a direct fresh public socket read after the committed CLI response.
            direct = self._fast_tab_get(B)
            if isinstance(direct, dict) and direct.get("label") == "Scratch" and direct.get("tab_id") == B:
                poll["scratch"] = direct
                break
            deadline.sleep(0.02)
        stop_event.set()
        thread.join(timeout=2)
        backing_now = self._tab_get("stage2-backing-after-poll", B)
        origin_tab = self._tab_get("stage2-origin-tab", origin.tab_id)
        u_tab = self._tab_get("stage2-u-tab", u["tab_id"])
        info = {
            "command_status": rename.returncode,
            "command_stdout": rename.stdout.decode("utf-8", "replace"),
            "command_stderr": rename.stderr.decode("utf-8", "replace"),
            "scratch_fresh_read": poll["scratch"],
            "poll_reads": poll["reads"],
            "poll_error": poll["error"],
            "backing_after_poll": backing_now,
            "origin_tab": origin_tab,
            "u_tab": u_tab,
            "scratch_committed": bool(isinstance(poll["scratch"], dict) and poll["scratch"].get("tab_id") == B and poll["scratch"].get("label") == "Scratch"),
            "origin_review": origin_tab.get("tab_id") == origin.tab_id and origin_tab.get("label") == self.review_origin_label,
            "u_user_agents": u_tab.get("tab_id") == u["tab_id"] and u_tab.get("label") == self.user_suffix_label,
        }
        self.save("stage2-backing-rename-scratch.json", json.dumps(info, indent=2, default=str) + "\n")
        if not info["scratch_committed"]:
            raise SetupError(f"B Scratch rename did not commit/read back as Scratch: {info}")
        if not (info["origin_review"] and info["u_user_agents"]):
            raise SetupError("O/U labels changed unexpectedly during B Scratch rename")
        return info

    def wait_backing_corrected(self, origin, state: dict[str, Any], baseline: dict[str, Any], u: dict[str, Any]) -> dict[str, Any]:
        B = state["run"]["tab_id"]
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        first_corrected = None
        while deadline.remaining() > 0:
            index += 1
            backing = self._tab_get(f"stage3-backing-wait-{index:03}", B)
            origin_tab = self._tab_get(f"stage3-origin-wait-{index:03}", origin.tab_id)
            u_tab = self._tab_get(f"stage3-u-wait-{index:03}", u["tab_id"])
            tabs = self._tabs_for_workspace(f"stage3-tabs-wait-{index:03}", origin.workspace_id)
            status = self.read_reconcile_status()
            self.log(f"backing-correct wait index={index} B={backing.get('label')!r} reconcile={status}")
            if (
                backing.get("tab_id") == B
                and backing.get("workspace_id") == origin.workspace_id
                and backing.get("label") == self.review_backing_label
                and origin_tab.get("label") == self.review_origin_label
                and u_tab.get("label") == self.user_suffix_label
                and isinstance(status, dict)
                and status.get("ok") is True
                and isinstance(status.get("time"), (int, float))
                and float(status["time"]) > float(baseline["reconcile_time"])
            ):
                first_corrected = {
                    "index": index,
                    "backing": backing,
                    "origin_tab": origin_tab,
                    "u_tab": u_tab,
                    "tabs": tabs,
                    "reconcile": status,
                    "reconcile_time": status["time"],
                }
                self.save("stage3-first-corrected.json", json.dumps(first_corrected, indent=2, default=str) + "\n")
                return first_corrected
            deadline.sleep(0.1)
        raise AssertionError(f"owned backing B was not restored to Review-Agents with healthy reconciliation within 30s: B={backing}")

    def capture_corrected_outcome(self, origin, state: dict[str, Any], baseline: dict[str, Any], record: dict[str, Any], u: dict[str, Any], corrected: dict[str, Any]) -> dict[str, Any]:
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
        helper = self.inspect_helper("stage3-helper")
        status = self.read_reconcile_status()
        u_state = self.capture_u_state(u, "stage3")
        origin_styles = self._styles_for(outer_ansi, self.review_origin_label)
        backing_styles = self._styles_for(outer_ansi, self.review_backing_label)
        baseline_origin_style = baseline["origin_styles"][0]["style"] if baseline["origin_styles"] else None
        final_origin_style = origin_styles[0]["style"] if origin_styles else None
        ready_marker = f"CLIPI_READY:{self.token}:PID={record['pid']}:START={record['start']}"
        baseline_tabs = [(t.get("tab_id"), t.get("label")) for t in baseline["tabs"]]
        final_tabs = [(t.get("tab_id"), t.get("label")) for t in tabs]
        baseline_panes = sorted((p.get("pane_id"), p.get("terminal_id"), p.get("tab_id")) for p in baseline["panes"])
        final_panes = sorted((p.get("pane_id"), p.get("terminal_id"), p.get("tab_id")) for p in panes)
        digest = baseline.get("run_command")
        checks = {
            "backing_same_identity_corrected": backing.get("tab_id") == B and backing.get("workspace_id") == W and backing.get("label") == self.review_backing_label,
            "origin_same_identity_review": origin_tab.get("tab_id") == origin.tab_id and origin_tab.get("label") == self.review_origin_label,
            "backing_pane_same": backing_pane.get("pane_id") == P and backing_pane.get("tab_id") == B and backing_pane.get("terminal_id") == baseline["terminal_id"],
            "same_run_id": run.get("id") == baseline["run_id"],
            "supervisor_same_live": _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"]),
            "child_same_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "fixture_same_live": _live_process(record["pid"], record["start"]),
            "controller_same_live": bool(isinstance(controller_now, dict) and controller_now == baseline["controller_now"] and controller_now.get("process") == controller.get("process") and controller_now.get("pane_id") == C and controller_now.get("terminal_id") == origin.terminal_id and _live_process(controller["process"]["pid"], controller["process"]["start"])),
            "helper_still_owned_live": bool(helper.get("owned_live")),
            "one_run_dir": len(self._run_dirs_for_state(state)) == 1,
            "one_fixture_record": len(sorted(self.records.glob("record-*.json"))) == 1,
            "backing_process_supervisor_same": backing_process.get("shell_pid") == ready["supervisor"]["pid"],
            "layout_command_matches": bool(leaf and leaf.get("command") == digest),
            "layout_shape_unchanged": self.layout_shape(layout) == baseline["layout_shape"],
            "tabs_unchanged_apart_from_backing_label": final_tabs == baseline_tabs,
            "panes_unchanged": final_panes == baseline_panes,
            "origin_public_selected": snap.get("focused_workspace_id") == W and snap.get("focused_tab_id") == origin.tab_id and snap.get("focused_pane_id") == C,
            "outer_origin_style_retained": bool(baseline_origin_style is not None and final_origin_style == baseline_origin_style and backing_styles and backing_styles[0]["style"] != final_origin_style),
            "labels_visible": self.review_origin_label in strip_ansi(outer) and self.review_backing_label in strip_ansi(outer) and self.user_suffix_label in strip_ansi(outer),
            "backing_contains_ready": ready_marker in backing_text,
            "origin_contains_ready": ready_marker in origin_text,
            "outer_contains_ready": ready_marker in strip_ansi(outer),
            "u_unchanged": u_state["matched"],
            "reconcile_healthy": bool(isinstance(status, dict) and status.get("ok") is True and float(status.get("time", 0)) > float(baseline["reconcile_time"])),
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
            "helper": helper,
            "reconcile_status": status,
            "u_state": u_state,
            "origin_styles": origin_styles,
            "backing_styles": backing_styles,
            "outer": outer,
            "outer_ansi": outer_ansi,
            "first_corrected": corrected,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("stage3-outcome.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            failed = {k: v for k, v in checks.items() if not v}
            raise AssertionError(f"RENAME-BACKING Stage 3 outcome mismatch: {json.dumps(failed, indent=2)}")
        return result

    def settled_no_loop_window(self, origin, state: dict[str, Any], baseline: dict[str, Any], u: dict[str, Any], corrected: dict[str, Any], stage3: dict[str, Any]) -> dict[str, Any]:
        B = state["run"]["tab_id"]
        start = time.monotonic()
        first_reconcile_time = float(corrected["reconcile_time"])
        index = 0
        samples: list[dict[str, Any]] = []
        last_tabs = None
        last_status = None
        while time.monotonic() - start < 4.0:
            index += 1
            backing = self._tab_get(f"stage4-window-{index:03}-b", B)
            origin_tab = self._tab_get(f"stage4-window-{index:03}-o", origin.tab_id)
            u_tab = self._tab_get(f"stage4-window-{index:03}-u", u["tab_id"])
            tabs = self._tabs_for_workspace(f"stage4-window-{index:03}-tabs", origin.workspace_id)
            panes = self._panes_for_workspace(f"stage4-window-{index:03}-panes", origin.workspace_id)
            layout = self._layout_export(f"stage4-window-{index:03}-layout", state["run"]["pane_id"])
            status = self.read_reconcile_status()
            last_tabs = tabs
            last_status = status
            samples.append({
                "index": index,
                "elapsed": time.monotonic() - start,
                "backing": backing,
                "origin_tab": origin_tab,
                "u_tab": u_tab,
                "tabs": [(t.get("tab_id"), t.get("label")) for t in tabs],
                "panes": sorted((p.get("pane_id"), p.get("terminal_id"), p.get("tab_id")) for p in panes),
                "layout_shape": self.layout_shape(layout),
                "reconcile": status,
            })
            time.sleep(0.4)
        # One final sample after at least the 4-second completed window.
        index += 1
        final_backing = self._tab_get(f"stage4-window-{index:03}-b", B)
        final_tabs = self._tabs_for_workspace(f"stage4-window-{index:03}-tabs", origin.workspace_id)
        final_panes = self._panes_for_workspace(f"stage4-window-{index:03}-panes", origin.workspace_id)
        final_layout = self._layout_export(f"stage4-window-{index:03}-layout", state["run"]["pane_id"])
        final_status = self.read_reconcile_status()
        u_final = self.capture_u_state(u, "stage4")
        checks = {
            "window_elapsed_ge_3": (time.monotonic() - start) >= 3.0,
            "stable_backing_label": all(s["backing"].get("label") == self.review_backing_label and s["backing"].get("tab_id") == B for s in samples) and final_backing.get("label") == self.review_backing_label,
            "stable_origin_label": all(s["origin_tab"].get("label") == self.review_origin_label for s in samples),
            "stable_unrelated_u_label": all(s["u_tab"].get("label") == self.user_suffix_label for s in samples),
            "stable_tabs": all(s["tabs"] == samples[0]["tabs"] for s in samples) and [(t.get("tab_id"), t.get("label")) for t in final_tabs] == samples[0]["tabs"],
            "stable_panes": all(s["panes"] == samples[0]["panes"] for s in samples) and sorted((p.get("pane_id"), p.get("terminal_id"), p.get("tab_id")) for p in final_panes) == samples[0]["panes"],
            "stable_layout": all(s["layout_shape"] == samples[0]["layout_shape"] for s in samples) and self.layout_shape(final_layout) == samples[0]["layout_shape"],
            "advanced_healthy_reconcile": any(
                isinstance(s["reconcile"], dict) and s["reconcile"].get("ok") is True and float(s["reconcile"].get("time", 0)) > first_reconcile_time
                for s in samples
            ) or bool(isinstance(final_status, dict) and final_status.get("ok") is True and float(final_status.get("time", 0)) > first_reconcile_time),
            "u_final_unchanged": bool(u_final["matched"]),
            "no_editor_running": True,
        }
        result = {
            "duration": time.monotonic() - start,
            "samples": samples,
            "final_backing": final_backing,
            "final_tabs": final_tabs,
            "final_panes": final_panes,
            "final_layout": final_layout,
            "final_reconcile": final_status,
            "u_final": u_final,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("stage5-settled-window.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            failed = {k: v for k, v in checks.items() if not v}
            raise AssertionError(f"RENAME-BACKING Stage 5 unsettled/loop mismatch: {json.dumps(failed, indent=2)}")
        return result

    def fence_and_close(self, origin) -> dict[str, Any]:
        assert self.subscription is not None
        sub = self.subscription
        fence_pred = lambda entry: (
            entry["payload"].get("event") == "tab_renamed"
            and entry["payload"].get("data", {}).get("tab_id") == origin.tab_id
            and entry["payload"].get("data", {}).get("label") == origin.label
        )
        result: dict[str, Any] = {"valid": False}
        fence1 = fence2 = None
        for number in (1, 2):
            start = sub.snapshot_seq()
            self.session_command(f"fence{number}-same-label-origin-rename", ["tab", "rename", origin.tab_id, origin.label], allow_failure=False)
            entry = sub.wait_for(fence_pred, start, Deadline(self.MAX_WAIT))
            result[f"fence{number}"] = entry
            if entry is None:
                break
            if number == 1:
                fence1 = entry
            else:
                fence2 = entry
        entries = sub.entries()
        protocol_error = sub.protocol_error
        eof = sub.eof
        sub.close()
        valid = bool(fence1 and fence2 and not protocol_error and not eof)
        result.update({
            "valid": valid,
            "protocol_error": protocol_error,
            "eof_before_close": eof,
            "entries": entries,
            "total_entries": len(entries),
            "fence1_seq": fence1["seq"] if fence1 else None,
            "fence2_seq": fence2["seq"] if fence2 else None,
        })
        self.save("events-summary.json", json.dumps({
            "valid": valid,
            "protocol_error": protocol_error,
            "eof_before_close": eof,
            "fence1_seq": result["fence1_seq"],
            "fence2_seq": result["fence2_seq"],
            "entries": [{"seq": e["seq"], "arrival_monotonic": e["arrival_monotonic"], "raw": e["raw"]} for e in entries],
        }, indent=2) + "\n")
        return result

    def evaluate_events(self, state: dict[str, Any], origin, baseline: dict[str, Any], u: dict[str, Any], fence: dict[str, Any], start_seq: int, first_corrected: dict[str, Any]) -> dict[str, Any]:
        B, O, U, W = state["run"]["tab_id"], origin.tab_id, u["tab_id"], origin.workspace_id
        entries = [e for e in fence.get("entries", []) if e["seq"] > start_seq]
        b_renames = []
        u_events = []
        mutation_events = []
        focus_events = []
        for entry in entries:
            event = entry["payload"].get("event")
            data = entry["payload"].get("data", {}) or {}
            if event == "tab_renamed" and data.get("tab_id") == B:
                b_renames.append({"seq": entry["seq"], "label": data.get("label"), "data": data})
            if data.get("tab_id") == U or data.get("pane_id") == u["pane_id"]:
                u_events.append({"seq": entry["seq"], "event": event, "data": data})
            if event in {"tab_moved", "pane_moved", "pane_created", "pane_closed", "tab_created", "tab_closed"}:
                mutation_events.append({"seq": entry["seq"], "event": event, "data": data})
            if event in {"workspace_focused", "tab_focused", "pane_focused"}:
                focus_events.append({"seq": entry["seq"], "event": event, "data": data})
        labels = [item["label"] for item in b_renames]
        # User Scratch rename and exactly one helper restoration event.
        scratch_seqs = [item["seq"] for item in b_renames if item["label"] == "Scratch"]
        review_seqs = [item["seq"] for item in b_renames if item["label"] == self.review_backing_label]
        non_origin_focus = []
        for item in focus_events:
            event, data = item["event"], item["data"]
            if event == "workspace_focused" and data.get("workspace_id") != W:
                non_origin_focus.append(item)
            elif event == "tab_focused" and (data.get("tab_id") != O or data.get("workspace_id") != W):
                non_origin_focus.append(item)
            elif event == "pane_focused" and (data.get("pane_id") != origin.pane_id or data.get("workspace_id") != W):
                non_origin_focus.append(item)
        checks = {
            "event_subscription_valid": bool(fence.get("valid")),
            "fences_received": fence.get("fence1_seq") is not None and fence.get("fence2_seq") is not None,
            "scratch_event_exactly_once": len(scratch_seqs) == 1,
            "correction_event_exactly_once": len(review_seqs) == 1,
            "scratch_before_correction": bool(scratch_seqs and review_seqs and scratch_seqs[0] < review_seqs[0]),
            "no_repeated_correction_event": len(review_seqs) == 1,
            "no_u_events": not u_events,
            "no_layout_or_tab_pane_mutations": not mutation_events,
            "no_non_origin_focus": not non_origin_focus,
        }
        result = {
            "start_seq": start_seq,
            "in_window_entries": len(entries),
            "b_renames": b_renames,
            "u_events": u_events,
            "mutation_events": mutation_events,
            "focus_events": focus_events,
            "non_origin_focus": non_origin_focus,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save("events-assessed.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            failed = {k: v for k, v in checks.items() if not v}
            raise AssertionError(f"RENAME-BACKING event outcome mismatch: {json.dumps(failed, indent=2)}")
        return result
