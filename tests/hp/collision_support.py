"""Real Herdr/Neovim collision fixture support for LAUNCH-NAME-COLLISION.

Uses the retained real Herdr TUI/tmux/clean-Neovim harness and extends it with
one unrelated ordinary same-label user tab and public event preservation checks.
No product instrumentation or mock Herdr backend is used.
"""
from __future__ import annotations

import hashlib
import json
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from tests.hp.label_support import expected_backing_label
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
    _snapshot_from,
    _tab_from,
    strip_ansi,
)
from tests.hp.launch_repeat_support import LaunchRepeatRuntime


COLLISION_EVENT_TYPES = (
    "workspace.focused",
    "tab.focused",
    "pane.focused",
    "tab.renamed",
    "tab.created",
    "tab.closed",
    "pane.created",
    "pane.closed",
    "pane.moved",
)


def _is_hp_command(command: Any) -> bool:
    if not command:
        return False
    joined = " ".join(str(part) for part in command)
    return any(token in joined for token in (".local/bin/hp", "hp_lib", "_supervise"))


def _layout_leaf(layout: dict[str, Any], pane_id: str) -> dict[str, Any] | None:
    root = (layout or {}).get("layout", layout or {}).get("root", {}) if isinstance(layout, dict) else {}

    def find(node: dict[str, Any]) -> dict[str, Any] | None:
        if node.get("type") == "pane":
            return node if node.get("pane_id") == pane_id else None
        if node.get("type") == "split":
            return find(node.get("first", {})) or find(node.get("second", {}))
        return None

    return find(root or {})


class CollisionEventsSubscription(EventsSubscription):
    """The retained public event stream, extended with tab/pane lifecycle types."""

    def _start(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(10)
        sock.connect(self.rt.socket_path)
        request = {
            "id": f"hp-collision-events-{self.rt.run_id}",
            "method": "events.subscribe",
            "params": {
                "subscriptions": [{"type": name} for name in COLLISION_EVENT_TYPES]
            },
        }
        raw_request = json.dumps(request, separators=(",", ":")).encode() + b"\n"
        self.rt.save("collision-event-subscription-request.json", raw_request)
        self.rt.log(
            "collision event-subscription request id="
            f"{request['id']} order={','.join(COLLISION_EVENT_TYPES)}"
        )
        sock.sendall(raw_request)
        data = bytearray()
        while b"\n" not in data:
            chunk = sock.recv(65536)
            if not chunk:
                sock.close()
                raise SetupError("collision event subscription closed before acknowledgment")
            data.extend(chunk)
        line, _, remainder = data.partition(b"\n")
        self.ack_raw = bytes(line)
        self.rt.save("collision-event-subscription-ack.json", self.ack_raw)
        ack = _json_envelope(self.ack_raw)
        self.acked = ack.get("result", {}).get("type") == "subscription_started"
        if not self.acked:
            sock.close()
            raise SetupError(f"collision event subscription not acknowledged: {ack}")
        self.rt.log("collision event-subscription acknowledged result.type=subscription_started")
        self.sock = sock
        self.sock.settimeout(0.2)
        if remainder:
            self._handle_chunk(remainder)
        self.thread = threading.Thread(
            target=self._reader, name="hp-collision-event-reader", daemon=True
        )
        self.thread.start()


class CollisionRuntime(LaunchRepeatRuntime):
    """The real retained harness plus collision fixture and preservation evidence."""

    def _write_identity(self) -> None:
        PlaceARuntime._write_identity(self)
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for rel in (
            "tests/hp/collision_support.py",
            "tests/hp/test_launch_name_collision.py",
        ):
            path = self.repo / rel
            if path.is_file():
                extra[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True
            ).strip()
        except Exception:
            head = None
        collision_identity = {
            **identity,
            "git_head": head,
            "collision_files_sha256": extra,
            "scenario": "LAUNCH-NAME-COLLISION",
            "event_types": list(COLLISION_EVENT_TYPES),
        }
        (self.out / "collision-source-identity.json").write_text(
            json.dumps(collision_identity, indent=2) + "\n", encoding="utf-8"
        )

    def _tabs_for_workspace(self, label: str, workspace_id: str) -> list[dict[str, Any]]:
        result = self.session_command(
            label, ["tab", "list", "--workspace", workspace_id], allow_failure=False
        )
        return _result(_json_envelope(result.stdout)).get("tabs", [])

    def _panes_for_workspace(self, label: str, workspace_id: str) -> list[dict[str, Any]]:
        result = self.session_command(
            label, ["pane", "list", "--workspace", workspace_id], allow_failure=False
        )
        return _result(_json_envelope(result.stdout)).get("panes", [])

    def _snapshot(self, label: str) -> dict[str, Any]:
        result = self.session_command(label, ["api", "snapshot"], allow_failure=False)
        return _snapshot_from(_json_envelope(result.stdout))

    def _tab_get(self, label: str, tab_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["tab", "get", tab_id], allow_failure=False)
        return _tab_from(_json_envelope(result.stdout))

    def _pane_get(self, label: str, pane_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["pane", "get", pane_id], allow_failure=False)
        return _pane_from(_json_envelope(result.stdout))

    def _layout_export(self, label: str, pane_id: str) -> dict[str, Any]:
        payload = self.socket_call(label, "layout.export", {"pane_id": pane_id})
        body = _result(payload)
        layout = body.get("layout")
        if not isinstance(layout, dict):
            raise SetupError(f"{label}: layout.export response has no layout")
        return layout

    def capture_origin_baseline(self, origin) -> str:
        _, text = self.pane_read("collision-origin-baseline", origin.pane_id)
        self.origin_baseline_text = text
        self.save("collision-origin-baseline.txt", text)
        self.tmux_capture("collision-origin-baseline-outer", allow_failure=False)
        return text

    def ensure_origin_selected(self, origin) -> dict[str, Any]:
        snap = self._snapshot("collision-baseline-snapshot")
        focused = (
            snap.get("focused_workspace_id") == origin.workspace_id
            and snap.get("focused_tab_id") == origin.tab_id
            and snap.get("focused_pane_id") == origin.pane_id
        )
        if not focused:
            self.session_command(
                "collision-focus-origin",
                ["tab", "focus", origin.tab_id],
                allow_failure=False,
            )
            snap = self._snapshot("collision-baseline-snapshot-after-focus")
            focused = (
                snap.get("focused_workspace_id") == origin.workspace_id
                and snap.get("focused_tab_id") == origin.tab_id
                and snap.get("focused_pane_id") == origin.pane_id
            )
        if not focused:
            raise SetupError("origin O is not selected before collision launch")
        return snap

    def create_unrelated_user_tab(self, origin) -> dict[str, Any]:
        label = expected_backing_label(origin.label)
        created = self.session_command(
            "collision-u-create",
            [
                "tab",
                "create",
                "--workspace",
                origin.workspace_id,
                "--cwd",
                str(self.repo),
                "--label",
                label,
                "--no-focus",
            ],
            allow_failure=False,
        )
        body = _result(_json_envelope(created.stdout))
        tab = body.get("tab")
        root = body.get("root_pane")
        if isinstance(root, dict):
            pane_id = root.get("pane_id")
        elif isinstance(root, str):
            pane_id = root
        else:
            pane_id = None
        if not isinstance(tab, dict) or not tab.get("tab_id") or not pane_id:
            raise SetupError(
                f"collision tab create response missing tab/root pane: {created.stdout!r}"
            )
        tab_id = tab["tab_id"]
        tab_info = self._tab_get("collision-u-baseline-tab", tab_id)
        pane_info = self._pane_get("collision-u-baseline-pane", pane_id)
        if (
            tab_info.get("tab_id") != tab_id
            or tab_info.get("workspace_id") != origin.workspace_id
            or tab_info.get("label") != label
            or tab_info.get("tab_id") == origin.tab_id
        ):
            raise SetupError(f"unrelated U read-back invalid: {tab_info}")
        if (
            pane_info.get("pane_id") != pane_id
            or pane_info.get("tab_id") != tab_id
            or pane_info.get("workspace_id") != origin.workspace_id
        ):
            raise SetupError(f"unrelated U pane read-back invalid: {pane_info}")

        deadline = Deadline(self.MAX_WAIT)
        index = 0
        shell_pid = None
        shell_start = None
        shell_info: dict[str, Any] | None = None
        while deadline.remaining() > 0:
            index += 1
            shell_info = self._process_info(
                f"collision-u-shell-{index:02}", pane_id
            )
            candidate = shell_info.get("shell_pid")
            if candidate and _live_process(candidate):
                stat = _process_stat(candidate)
                if stat:
                    shell_pid = candidate
                    shell_start = stat["start"]
                    break
            deadline.sleep(0.5)
        if shell_pid is None or shell_start is None:
            raise SetupError("unrelated U ordinary shell did not become live")

        marker_u = f"HpCollisionUser{self.run_id.upper()}Z"
        self.session_command(
            "collision-u-marker-text",
            ["pane", "send-text", pane_id, f"echo {marker_u}"],
            allow_failure=False,
        )
        self.session_command(
            "collision-u-marker-enter",
            ["pane", "send-keys", pane_id, "enter"],
            allow_failure=False,
        )
        marker_deadline = Deadline(self.MAX_WAIT)
        marker_index = 0
        marker_text = ""
        while marker_deadline.remaining() > 0:
            marker_index += 1
            _, marker_text = self.pane_read(
                f"collision-u-marker-{marker_index:02}", pane_id
            )
            if marker_u in marker_text:
                break
            marker_deadline.sleep(0.5)
        if marker_u not in marker_text:
            raise SetupError("unrelated U shell content marker M_U was not rendered")
        self.save("collision-u-baseline-text.txt", marker_text)

        panes = self._panes_for_workspace(
            "collision-u-baseline-panes", origin.workspace_id
        )
        u_panes = [pane for pane in panes if pane.get("tab_id") == tab_id]
        if not any(
            pane.get("pane_id") == pane_id
            and pane.get("terminal_id") == pane_info.get("terminal_id")
            for pane in u_panes
        ):
            raise SetupError("baseline U pane list does not contain returned root pane")
        layout = self._layout_export("collision-u-layout-baseline", pane_id)
        leaf = _layout_leaf(layout, pane_id)
        if not leaf:
            raise SetupError("baseline U layout leaf not found")
        layout_command = leaf.get("command")
        if _is_hp_command(layout_command):
            raise SetupError("baseline U layout unexpectedly looks hp-owned")
        snap = self.ensure_origin_selected(origin)
        self.tmux_capture("collision-u-baseline-outer", allow_failure=False)
        self.log(
            f"unrelated U created tab={tab_id} pane={pane_id} terminal={pane_info.get('terminal_id')} "
            f"shell_pid={shell_pid} shell_start={shell_start} marker={marker_u}"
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
            "layout_command": layout_command,
            "process_info": shell_info,
            "shell_u": {"pid": shell_pid, "start": shell_start},
            "marker_u": marker_u,
            "screen_text": marker_text,
            "baseline_snapshot": snap,
        }

    def start_collision_subscription(self) -> CollisionEventsSubscription:
        sub = CollisionEventsSubscription(self)
        self.subscription = sub
        self.save(
            "collision-event-subscription.started.json",
            json.dumps(
                {
                    "run_id": self.run_id,
                    "event_types": list(COLLISION_EVENT_TYPES),
                    "time": time.time(),
                },
                indent=2,
            )
            + "\n",
        )
        return sub

    def wait_settled(
        self,
        origin,
        phase: str,
        *,
        stable_seconds: float = 2.5,
        max_seconds: float = 30.0,
    ) -> dict[str, Any]:
        deadline = Deadline(max_seconds)
        index = 0
        last_key = None
        stable_since = None
        last_snapshot: dict[str, Any] = {}
        while deadline.remaining() > 0:
            index += 1
            snap = self._snapshot(f"collision-settle-{phase}-{index:02}-snapshot")
            tabs = self._tabs_for_workspace(
                f"collision-settle-{phase}-{index:02}-tabs", origin.workspace_id
            )
            panes = self._panes_for_workspace(
                f"collision-settle-{phase}-{index:02}-panes", origin.workspace_id
            )
            key = json.dumps(
                {
                    "tabs": [
                        (tab.get("tab_id"), tab.get("label"), tab.get("focused"))
                        for tab in tabs
                    ],
                    "panes": [
                        (pane.get("pane_id"), pane.get("tab_id"), pane.get("terminal_id"))
                        for pane in panes
                    ],
                    "focus": (
                        snap.get("focused_workspace_id"),
                        snap.get("focused_tab_id"),
                        snap.get("focused_pane_id"),
                    ),
                },
                sort_keys=True,
            )
            last_snapshot = {"snapshot": snap, "tabs": tabs, "panes": panes}
            if key == last_key:
                if stable_since is not None and time.monotonic() - stable_since >= stable_seconds:
                    self.save(
                        "collision-settle-stable.json",
                        json.dumps(
                            {
                                "phase": phase,
                                "index": index,
                                "stable_seconds": stable_seconds,
                            },
                            indent=2,
                        )
                        + "\n",
                    )
                    return last_snapshot
            else:
                last_key = key
                stable_since = time.monotonic()
            deadline.sleep(0.5)
        raise SetupError(
            f"public topology did not remain stable for {stable_seconds}s within {max_seconds}s"
        )

    def capture_collision_final(
        self,
        origin,
        u: dict[str, Any],
        state: dict[str, Any],
        marker_b: str,
        lineage_b: dict[str, Any],
    ) -> dict[str, Any]:
        W = origin.workspace_id
        PB = state["run"]["pane_id"]
        TB = state["run"]["tab_id"]
        U = u["tab_id"]
        PU = u["pane_id"]
        final: dict[str, Any] = {}
        final["snapshot"] = self._snapshot("collision-final-snapshot")
        final["tabs"] = self._tabs_for_workspace("collision-final-tabs", W)
        final["panes"] = self._panes_for_workspace("collision-final-panes", W)
        final["origin_tab"] = self._tab_get("collision-final-origin-tab", origin.tab_id)
        final["origin_pane"] = self._pane_get("collision-final-origin-pane", origin.pane_id)
        final["u_tab"] = self._tab_get("collision-final-u-tab", U)
        final["u_pane"] = self._pane_get("collision-final-u-pane", PU)
        final["backing_tab"] = self._tab_get("collision-final-backing-tab", TB)
        final["backing_pane"] = self._pane_get("collision-final-backing-pane", PB)
        final["layout_b"] = self._layout_export("collision-final-layout-b", PB)
        final["layout_u"] = self._layout_export("collision-final-layout-u", PU)
        final["process_b"] = self._process_info("collision-final-process-b", PB)
        final["process_u"] = self._process_info("collision-final-process-u", PU)
        final["process_origin"] = self._process_info(
            "collision-final-process-origin", origin.pane_id
        )
        for label, pane_id in (
            ("backing", PB),
            ("origin", origin.pane_id),
            ("u", PU),
        ):
            read_text, text = self.pane_read(
                f"collision-final-{label}-text", pane_id, fmt="text"
            )
            read_ansi, _ = self.pane_read(
                f"collision-final-{label}-ansi", pane_id, fmt="ansi"
            )
            final[f"{label}_text"] = text
            final[f"{label}_read_text"] = read_text
            final[f"{label}_read_ansi"] = read_ansi
        final["outer"] = self.tmux_capture(
            "collision-final-outer", allow_failure=False
        ).stdout.decode("utf-8", "replace")
        final["outer_ansi"] = self.tmux_capture(
            "collision-final-outer", color=True, allow_failure=False
        ).stdout.decode("utf-8", "replace")
        final["shell_u_process"] = _process_stat(u["shell_u"]["pid"])
        final["b_descendant"] = lineage_b.get("descendant")
        self.archive_hp_state("collision-final")
        self.copy_hp_stderr("collision-final")
        self.save(
            "collision-final-state.json",
            json.dumps(
                {
                    "origin": {
                        "workspace_id": W,
                        "tab_id": origin.tab_id,
                        "pane_id": origin.pane_id,
                        "terminal_id": origin.terminal_id,
                    },
                    "u": {
                        "tab_id": U,
                        "pane_id": PU,
                        "terminal_id": u["terminal_id"],
                    },
                    "backing": {
                        "tab_id": TB,
                        "pane_id": PB,
                        "terminal_id": state["run"].get("terminal_id"),
                    },
                    "marker_b": marker_b,
                },
                indent=2,
            )
            + "\n",
        )
        self.log("collision final state frozen")
        return final

    def fence_collision_subscription(self, sub, origin) -> dict[str, Any]:
        start = sub.snapshot_seq()
        self.session_command(
            "collision-fence-origin-rename",
            ["tab", "rename", origin.tab_id, origin.label],
            allow_failure=False,
        )
        predicate = lambda entry: (
            entry["payload"].get("event") == "tab_renamed"
            and entry["payload"].get("data", {}).get("tab_id") == origin.tab_id
            and entry["payload"].get("data", {}).get("label") == origin.label
        )
        entry = sub.wait_for(predicate, start, Deadline(self.MAX_WAIT))
        if entry is None:
            self.save(
                "collision-fence-failure.json",
                json.dumps(
                    {
                        "acked": sub.acked,
                        "protocol_error": sub.protocol_error,
                        "eof": sub.eof,
                        "start_seq": start,
                    },
                    indent=2,
                )
                + "\n",
            )
            raise SetupError("collision post-window origin rename fence was not observed")
        self.save("collision-fence.json", json.dumps(entry, indent=2) + "\n")
        self.log(
            f"collision fence seq={entry['seq']} tab={origin.tab_id} label={origin.label}"
        )
        return entry

    def collision_events_summary(
        self, sub, window_start_seq: int, fence_entry: dict[str, Any]
    ) -> dict[str, Any]:
        entries = sub.entries()
        summary = {
            "acked": bool(sub.acked),
            "window_start_seq": window_start_seq,
            "fence_seq": fence_entry.get("seq"),
            "fence": fence_entry,
            "protocol_error": sub.protocol_error,
            "eof_before_close": sub.eof,
            "total_entries": len(entries),
            "entries": entries,
        }
        self.save(
            "collision-events-summary.json",
            json.dumps(summary, indent=2, default=str) + "\n",
        )
        return summary

    @staticmethod
    def _u_prohibited_events(
        summary: dict[str, Any], u_tab_id: str, baseline_panes: set[str]
    ) -> list[dict[str, Any]]:
        start = summary.get("window_start_seq")
        fence_seq = summary.get("fence_seq")
        if start is None or fence_seq is None:
            return []
        violations = []
        for entry in summary.get("entries", []):
            seq = entry.get("seq")
            if seq is None or not (start < seq <= fence_seq):
                continue
            payload = entry.get("payload", {})
            event = payload.get("event")
            data = payload.get("data", {}) or {}
            bad = False
            if event == "tab_renamed" and data.get("tab_id") == u_tab_id:
                bad = True
            elif event == "tab_closed" and data.get("tab_id") == u_tab_id:
                bad = True
            elif event == "pane_created":
                pane = data.get("pane", {}) or {}
                if pane.get("tab_id") == u_tab_id:
                    bad = True
            elif event == "pane_closed" and data.get("pane_id") in baseline_panes:
                bad = True
            elif event == "pane_moved":
                pane = data.get("pane", {}) or {}
                if (
                    data.get("previous_tab_id") == u_tab_id
                    or pane.get("tab_id") == u_tab_id
                    or data.get("previous_pane_id") in baseline_panes
                ):
                    bad = True
            if bad:
                violations.append(
                    {"seq": seq, "event": event, "payload": payload}
                )
        return violations

    def evaluate_collision(
        self,
        origin,
        u: dict[str, Any],
        state: dict[str, Any],
        final: dict[str, Any],
        lineage_b: dict[str, Any],
        marker_summary_b: dict[str, Any],
        events_summary: dict[str, Any],
        marker_b: str,
    ) -> dict[str, Any]:
        W = origin.workspace_id
        O = origin.tab_id
        C = origin.pane_id
        U = u["tab_id"]
        PU = u["pane_id"]
        TB = state["run"]["tab_id"]
        PB = state["run"]["pane_id"]
        HsB = state["ready"]["supervisor"]
        ChildB = state["ready"]["child"]
        DescB = lineage_b.get("descendant")
        controller = state.get("controller") or {}
        marker_u = u["marker_u"]
        baseline_snap = u.get("baseline_snapshot") or {}
        baseline_panes = {
            (pane.get("pane_id"), pane.get("terminal_id")) for pane in u["panes"]
        }
        baseline_pane_ids = {pane.get("pane_id") for pane in u["panes"]}
        final_u_panes = {
            (pane.get("pane_id"), pane.get("terminal_id"))
            for pane in final["panes"]
            if pane.get("tab_id") == U
        }
        final_tabs = final["tabs"]
        final_u_tab = final["u_tab"]
        final_u_pane = final["u_pane"]
        final_tb = final["backing_tab"]
        final_pb = final["backing_pane"]
        layout_b_leaf = _layout_leaf(final["layout_b"], PB)
        layout_u_leaf = _layout_leaf(final["layout_u"], PU)
        layout_b_command = layout_b_leaf.get("command") if layout_b_leaf else None
        layout_u_command = layout_u_leaf.get("command") if layout_u_leaf else None
        shell_u = u["shell_u"]
        shell_u_final = final.get("shell_u_process")
        origin_text = final["origin_text"]
        backing_text = final["backing_text"]
        u_text = final["u_text"]

        b_live = bool(
            DescB
            and _live_process(HsB["pid"], HsB["start"])
            and _live_process(ChildB["pid"], ChildB["start"])
            and _live_process(DescB["pid"], DescB.get("start"))
        )
        b_distinct_u = bool(
            DescB
            and (ChildB["pid"], ChildB["start"]) != (shell_u["pid"], shell_u["start"])
            and (DescB["pid"], DescB.get("start")) != (shell_u["pid"], shell_u["start"])
        )
        origin_focus_ok = bool(
            baseline_snap.get("focused_workspace_id") == W
            and baseline_snap.get("focused_tab_id") == O
            and baseline_snap.get("focused_pane_id") == C
        )

        stage1 = {
            "origin_identity": bool(
                origin.tab_id == O
                and origin.pane_id == C
                and origin.workspace_id == W
                and origin.terminal_id
            ),
            "origin_neovim_terminal_mode": bool(
                self.callback and "t" in str(self.callback.get("mode", ""))
            ),
            "origin_rendered_terminal": "TERMINAL"
            in strip_ansi(getattr(self, "origin_baseline_text", "")),
            "origin_baseline_selected": origin_focus_ok,
            "hp_state_absent_before_launch": bool(
                getattr(self, "hp_state_absent_before_launch", False)
            ),
            "u_distinct_tab": U != O,
            "u_same_workspace": final_u_tab.get("workspace_id") == W,
            "u_exact_label": final_u_tab.get("label") == expected_backing_label(origin.label),
            "u_pane_identity": bool(
                u.get("pane_id") == PU
                and u.get("terminal_id")
                and final_u_pane.get("pane_id") == PU
                and final_u_pane.get("terminal_id") == u.get("terminal_id")
                and final_u_pane.get("tab_id") == U
                and final_u_pane.get("workspace_id") == W
            ),
            "u_shell_live": _live_process(shell_u["pid"], shell_u["start"]),
            "u_marker_visible": marker_u in u["screen_text"],
            "u_layout_baseline_ordinary": not _is_hp_command(u.get("layout_command")),
            "u_baseline_panes_present": bool(u["panes"]),
        }
        stage1["matched"] = all(stage1.values())

        stage2 = {
            "hp_state_origin": state["run"].get("origin_tab_id") == O,
            "b_descendant_present": bool(DescB),
            "b_process_lineage_live": b_live,
            "b_process_distinct_from_u": b_distinct_u,
            "b_client_ancestry": bool(
                lineage_b.get("Hc")
                and lineage_b.get("J_pid") in lineage_b.get("ancestors_of_Hc", [])
                and lineage_b.get("N", {}).get("nvim_pid")
                in lineage_b.get("ancestors_of_Hc", [])
            ),
            "b_controller_origin": bool(
                controller.get("pane_id") == C
                and controller.get("terminal_id") == origin.terminal_id
            ),
            "b_native_ui": self._native_ui(backing_text),
        }
        stage2["matched"] = all(stage2.values())

        stage3 = {
            "tb_distinct_from_u": TB != U,
            "tb_workspace": final_tb.get("workspace_id") == W,
            "tb_exact_label": final_tb.get("label") == expected_backing_label(origin.label),
            "tb_in_tab_list": TB in [tab.get("tab_id") for tab in final_tabs],
            "pb_belongs_tb_w": bool(
                final_pb.get("pane_id") == PB
                and final_pb.get("tab_id") == TB
                and final_pb.get("workspace_id") == W
                and final_pb.get("terminal_id") == state["run"].get("terminal_id")
            ),
            "pb_distinct_from_u": bool(
                PB != PU
                and final_pb.get("tab_id") != U
                and final_pb.get("terminal_id") not in {term for _, term in baseline_panes}
                and (final_pb.get("pane_id"), final_pb.get("terminal_id"))
                not in baseline_panes
            ),
            "pb_supervisor_matches": bool(
                final["process_b"].get("shell_pid") == HsB["pid"]
            ),
            "pb_layout_command_matches": bool(
                layout_b_command == state["run"].get("command")
            ),
            "b_lineage_live": b_live,
            "b_native_ui": self._native_ui(backing_text),
        }
        stage3["matched"] = all(stage3.values())

        event_window_valid = bool(
            events_summary.get("acked")
            and events_summary.get("fence")
            and events_summary.get("fence_seq") is not None
            and not events_summary.get("protocol_error")
            and not events_summary.get("eof_before_close")
        )
        prohibited_events = self._u_prohibited_events(
            events_summary, U, baseline_pane_ids
        )
        stage4 = {
            "u_tab_same": bool(
                final_u_tab.get("tab_id") == U
                and final_u_tab.get("workspace_id") == W
                and final_u_tab.get("label") == expected_backing_label(origin.label)
                and U in [tab.get("tab_id") for tab in final_tabs]
            ),
            "u_panes_exact": final_u_panes == baseline_panes,
            "u_pane_identity": bool(
                final_u_pane.get("pane_id") == PU
                and final_u_pane.get("terminal_id") == u.get("terminal_id")
                and final_u_pane.get("tab_id") == U
                and final_u_pane.get("workspace_id") == W
            ),
            "u_shell_same_live": bool(
                shell_u_final
                and shell_u_final.get("state") != "Z"
                and shell_u_final.get("start") == shell_u["start"]
                and final["process_u"].get("shell_pid") == shell_u["pid"]
            ),
            "u_layout_ordinary_same": bool(
                layout_u_command == u.get("layout_command")
                and not _is_hp_command(layout_u_command)
            ),
            "u_marker_preserved": marker_u in u_text,
            "u_no_b_marker": marker_b not in u_text,
            "u_no_native_pi": not self._native_ui(u_text),
            "u_no_b_input": marker_b not in u_text,
            "event_window_valid": event_window_valid,
            "event_window_no_u_mutation": not prohibited_events,
            "event_prohibited_events": prohibited_events,
        }
        stage4["matched"] = all(
            stage4[key]
            for key in (
                "u_tab_same",
                "u_panes_exact",
                "u_pane_identity",
                "u_shell_same_live",
                "u_layout_ordinary_same",
                "u_marker_preserved",
                "u_no_b_marker",
                "u_no_native_pi",
                "u_no_b_input",
                "event_window_valid",
                "event_window_no_u_mutation",
            )
        )

        backing_editor = self.editor_region(backing_text, marker_b)
        origin_editor = self.editor_region(origin_text, marker_b)
        stage5 = {
            "origin_native_ui": self._native_ui(origin_text),
            "backing_native_ui": self._native_ui(backing_text),
            "marker_b_in_backing": marker_b in backing_text,
            "marker_b_in_origin": marker_b in origin_text,
            "marker_b_in_outer": marker_b in strip_ansi(final["outer"]),
            "backing_editor_bordered": bool(backing_editor.get("bordered")),
            "origin_editor_bordered": bool(origin_editor.get("bordered")),
            "marker_summary_b_settled": bool(marker_summary_b.get("settled")),
            "b_controller_host_origin": bool(
                controller.get("pane_id") == C
                and controller.get("terminal_id") == origin.terminal_id
            ),
            "b_controller_pane_terminal": {
                "pane_id": controller.get("pane_id"),
                "terminal_id": controller.get("terminal_id"),
            },
            "b_lineage_live": b_live,
            "u_distinct_from_b": bool(PB != PU and TB != U),
            "final_focus": {
                "workspace_id": final["snapshot"].get("focused_workspace_id"),
                "tab_id": final["snapshot"].get("focused_tab_id"),
                "pane_id": final["snapshot"].get("focused_pane_id"),
            },
        }
        stage5["matched"] = bool(
            stage5["origin_native_ui"]
            and stage5["backing_native_ui"]
            and stage5["marker_b_in_backing"]
            and stage5["marker_b_in_origin"]
            and stage5["marker_b_in_outer"]
            and stage5["backing_editor_bordered"]
            and stage5["origin_editor_bordered"]
            and stage5["marker_summary_b_settled"]
            and stage5["b_controller_host_origin"]
            and stage5["b_lineage_live"]
            and stage5["u_distinct_from_b"]
        )

        observations = {
            "markers": {"M_U": marker_u, "M_B": marker_b},
            "stages": {
                "Stage 1": stage1,
                "Stage 2": stage2,
                "Stage 3": stage3,
                "Stage 4": stage4,
                "Stage 5": stage5,
            },
            "all_preconditions_matched": bool(stage1["matched"] and stage2["matched"]),
            "all_outcomes_matched": bool(
                stage3["matched"] and stage4["matched"] and stage5["matched"]
            ),
            "event_window": {
                "acked": events_summary.get("acked"),
                "window_start_seq": events_summary.get("window_start_seq"),
                "fence_seq": events_summary.get("fence_seq"),
                "protocol_error": events_summary.get("protocol_error"),
                "eof_before_close": events_summary.get("eof_before_close"),
                "total_entries": events_summary.get("total_entries"),
                "prohibited_events": prohibited_events,
            },
        }
        self.save(
            "collision-outcome-observations.json",
            json.dumps(observations, indent=2, default=str) + "\n",
        )
        return observations
