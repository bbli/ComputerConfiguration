"""ORDER-CREATE support: ordinary new tabs precede positively owned backings.

Extends the retained real original-Herdr-TUI/private-tmux/public-API/procfs/
rendered-screen harness with two ordinary shell origins E and U (U labelled
User-Agents), two real positively owned backing tabs established by actual
candidate launches, and a real public ordinary Logs tab creation. No mocks,
product instrumentation, or synthetic ordering/health are used.
"""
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

from tests.hp.label_support import expected_backing_label
from tests.hp.pick_none_support import PickNoneRuntime
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _all_stat_rows,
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


class OrderCreateRuntime(PickNoneRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.helper_record: dict[str, Any] | None = None
        self._write_order_create_identity()

    def _write_order_create_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "order_create_support.py",
            self.repo / "tests" / "hp" / "test_order_create.py",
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
            "order-create-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "order_create_files_sha256": extra,
                    "scenario": "ORDER-CREATE",
                },
                indent=2,
            )
            + "\n",
        )

    # ---------- setup ----------
    def prepare_order_shell(self, origin: Origin, tag: str) -> dict[str, Any]:
        probe = self.private / f"order-create-{tag}-shell-probe.txt"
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
        self.submit_line(origin, command, f"order-shell-{tag}")
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            if probe.is_file() and probe.read_text(encoding="utf-8", errors="replace").count("\n") >= 4:
                break
            deadline.sleep(0.25)
        else:
            raise SetupError(f"order caller shell probe {tag} did not settle within 30s")
        lines = probe.read_text(encoding="utf-8", errors="replace").splitlines()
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
        self.save(f"order-shell-{tag}.json", json.dumps(info, indent=2) + "\n")
        if not info["matched"]:
            raise SetupError(f"order caller shell context {tag} not established: {json.dumps(info, indent=2)}")
        return info

    def wait_fixture_role_record(self, role: str, state: dict[str, Any]) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            records = [r for r in self.read_fixture_records() if r.get("role") == role]
            if len(records) == 1:
                record = records[0]
                ready = state["ready"]
                if (
                    record.get("pid") == ready["child"]["pid"]
                    and record.get("start") == ready["child"]["start"]
                    and record.get("cwd") == str(self.cwd)
                    and record.get("stdin_isatty") is True
                    and record.get("stdout_isatty") is True
                    and record.get("stderr_isatty") is True
                ):
                    self.save(f"order-{role}-fixture-record.json", json.dumps(record, indent=2) + "\n")
                    return record
            deadline.sleep(0.25)
        raise SetupError(f"controlled fixture startup record for role {role} did not match hp child within 30s")

    def detach_order_client(self, origin: Origin, state: dict[str, Any], label: str) -> dict[str, Any]:
        controller = state.get("controller") or {}
        Hc = controller.get("process")
        if not Hc:
            raise SetupError(f"{label}: setup has no hp client process to detach locally")
        self.session_command(f"{label}-ctrl-b", ["pane", "send-keys", origin.pane_id, "ctrl+b"], allow_failure=False)
        self.session_command(f"{label}-q", ["pane", "send-text", origin.pane_id, "q"], allow_failure=False)
        deadline = Deadline(self.MAX_WAIT)
        detached = False
        while deadline.remaining() > 0:
            if not _live_process(Hc["pid"], Hc["start"]) and self._read_json(state["path"] / "controller.json") is None:
                detached = True
                break
            deadline.sleep(0.2)
        if not detached:
            raise SetupError(f"{label}: local detachment did not release hp client/controller")
        shell_marker = f"HpOrderShell{label.upper()}{self.run_id.upper()}Z"
        self.session_command(f"{label}-shell-text", ["pane", "send-text", origin.pane_id, f"echo {shell_marker}"], allow_failure=False)
        self.session_command(f"{label}-shell-enter", ["pane", "send-keys", origin.pane_id, "enter"], allow_failure=False)
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = ""
        while deadline.remaining() > 0:
            index += 1
            _, last = self.pane_read(f"{label}-shell-read-{index:02}", origin.pane_id, fmt="text")
            if shell_marker in last:
                self.save(f"{label}-shell-ready.txt", last)
                result = {
                    "detached_client": Hc,
                    "shell_marker": shell_marker,
                    "shell_marker_pane": True,
                    "controller_absent_after": self._read_json(state["path"] / "controller.json") is None,
                    "old_client_dead": not _live_process(Hc["pid"], Hc["start"]),
                }
                self.save(f"{label}-detach-result.json", json.dumps(result, indent=2, default=str) + "\n")
                return result
            deadline.sleep(0.25)
        self.save(f"{label}-shell-timeout.txt", last)
        raise SetupError(f"{label}: returned origin shell marker did not render within 30s")

    # ---------- helper / reconcile ----------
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

    def wait_live_helper(self, label: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = None
        while deadline.remaining() > 0:
            index += 1
            if (self.store_path / "helper.json").is_file():
                try:
                    last = self.inspect_helper(f"{label}-wait-{index:02}")
                except SetupError:
                    last = None
                if last and last.get("owned_live"):
                    self.helper_record = last
                    self.save(f"{label}-helper-selected.json", json.dumps(last, indent=2, default=str) + "\n")
                    return last
            deadline.sleep(0.5)
        raise SetupError(f"{label}: owned helper did not become live within 30s: {last}")

    def read_reconcile_status(self) -> dict[str, Any] | None:
        value = self._read_json(self.store_path / "reconcile-status.json")
        return value if isinstance(value, dict) else None

    def wait_reconcile_healthy(self, after: float, label: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        last = None
        while deadline.remaining() > 0:
            status = self.read_reconcile_status()
            last = status
            if (
                isinstance(status, dict)
                and status.get("ok") is True
                and isinstance(status.get("time"), (int, float))
                and float(status["time"]) > after
            ):
                self.save(f"{label}-reconcile-status.json", json.dumps(status, indent=2) + "\n")
                return status
            deadline.sleep(0.2)
        self.save(f"{label}-reconcile-timeout.json", json.dumps(last, indent=2, default=str) + "\n")
        raise SetupError(f"helper healthy reconciliation not observed at {label}: {last}")

    # ---------- public reads ----------
    def tab_list(self, label: str, workspace_id: str) -> list[dict[str, Any]]:
        result = self.session_command(
            label, ["tab", "list", "--workspace", workspace_id], allow_failure=False
        )
        return _result(_json_envelope(result.stdout)).get("tabs", [])

    def tab_get(self, label: str, tab_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["tab", "get", tab_id], allow_failure=False)
        return _tab_from(_json_envelope(result.stdout))

    def pane_get(self, label: str, pane_id: str) -> dict[str, Any]:
        result = self.session_command(label, ["pane", "get", pane_id], allow_failure=False)
        return _pane_from(_json_envelope(result.stdout))

    def layout_export(self, label: str, pane_id: str) -> dict[str, Any]:
        payload = self.socket_call(label, "layout.export", {"pane_id": pane_id})
        body = _result(payload)
        layout = body.get("layout")
        if not isinstance(layout, dict):
            raise SetupError(f"{label}: layout.export response has no layout")
        return layout

    @staticmethod
    def layout_root(layout: dict[str, Any]) -> dict[str, Any]:
        return (layout or {}).get("layout", layout or {}).get("root", {}) if isinstance(layout, dict) else {}

    def layout_leaf(self, layout: dict[str, Any], pane_id: str) -> dict[str, Any] | None:
        def find(node: Any) -> dict[str, Any] | None:
            if not isinstance(node, dict):
                return None
            if node.get("type") == "pane":
                return node if node.get("pane_id") == pane_id else None
            if node.get("type") == "split":
                return find(node.get("first")) or find(node.get("second"))
            return None
        return find(self.layout_root(layout))

    def layout_shape(self, layout: dict[str, Any]) -> Any:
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
        return node(self.layout_root(layout))

    def wait_order_target(self, workspace_id: str, target_ids: list[str], label: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_ids: list[str] = []
        while deadline.remaining() > 0:
            index += 1
            tabs = self.tab_list(f"{label}-poll-{index:03}", workspace_id)
            ids = [tab.get("tab_id") for tab in tabs]
            last_ids = ids
            self.log(f"{label} poll={index} ids={ids}")
            if ids == target_ids:
                return {"index": index, "tabs": tabs, "ids": ids}
            deadline.sleep(0.5)
        raise SetupError(f"{label}: tab order never reached {target_ids}; last={last_ids}")

    @staticmethod
    def _style_signature(outer_ansi: str, label: str) -> list[Any] | None:
        matches = _sgr_style(outer_ansi, label)
        if len(matches) != 1:
            return None
        return sorted(
            [[cell[0], cell[1], list(cell[2])] for cell in set(matches[0]["style"])],
            key=str,
        )

    def _focus_observation_once(self, origin: Origin, label: str, index: int) -> dict[str, Any]:
        snap = _snapshot_from(
            _json_envelope(
                self.session_command(f"{label}-snapshot-{index:02}", ["api", "snapshot"], allow_failure=False).stdout
            )
        )
        tabs = self.tab_list(f"{label}-tabs-{index:02}", origin.workspace_id)
        outer = self.tmux_capture(f"{label}-outer-{index:02}", allow_failure=False)
        outer_ansi = self.tmux_capture(f"{label}-outer-ansi-{index:02}", color=True, allow_failure=False)
        ansi_text = outer_ansi.stdout.decode("utf-8", "replace")
        text = strip_ansi(outer.stdout)
        e_signature = self._style_signature(ansi_text, origin.label)
        other_signatures = []
        seen = set()
        for tab in tabs:
            lab = tab.get("label")
            if not isinstance(lab, str) or not lab or lab == origin.label or lab in seen:
                continue
            seen.add(lab)
            sig = self._style_signature(ansi_text, lab)
            if sig is not None:
                other_signatures.append(sig)
        selected_by_render = bool(
            e_signature is not None
            and other_signatures
            and all(e_signature != sig for sig in other_signatures)
            and origin.label in text
        )
        current = [
            snap.get("focused_workspace_id"),
            snap.get("focused_tab_id"),
            snap.get("focused_pane_id"),
        ]
        return {
            "focus": current,
            "outer_text": text,
            "styles": e_signature,
            "styles_present": e_signature is not None,
            "selected_by_render": selected_by_render,
            "other_style_signatures": other_signatures,
            "focus_matches": current == [origin.workspace_id, origin.tab_id, origin.pane_id],
        }

    def observe_focus_no_mutation(self, origin: Origin, label: str) -> dict[str, Any]:
        deadline = Deadline(3.0)
        index = 0
        last = None
        while deadline.remaining() > 0:
            index += 1
            last = self._focus_observation_once(origin, label, index)
            if last["focus_matches"] and last["selected_by_render"]:
                self.save(f"{label}-focus-observation.json", json.dumps(last, indent=2) + "\n")
                return last
            deadline.sleep(0.5)
        self.save(f"{label}-focus-observation.json", json.dumps(last, indent=2, default=str) + "\n")
        return last

    def focus_tab_and_observe(self, origin: Origin, label: str) -> dict[str, Any]:
        self.session_command(f"{label}-focus-command", ["tab", "focus", origin.tab_id], allow_failure=False)
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            info = self._focus_observation_once(origin, label, index)
            if info["focus_matches"] and info["selected_by_render"]:
                self.save(f"{label}-focus-observation.json", json.dumps(info, indent=2) + "\n")
                return info
            deadline.sleep(0.5)
        raise SetupError(f"{label}: focus/outer selected tab style did not settle within 30s")

    # ---------- capture helpers ----------
    def targeted_origin(self, label: str, origin: Origin, marker: str | None = None) -> dict[str, Any]:
        tab = self.tab_get(f"{label}-tab", origin.tab_id)
        pane = self.pane_get(f"{label}-pane", origin.pane_id)
        process = self._process_info(f"{label}-process", origin.pane_id)
        _, text = self.pane_read(f"{label}-text", origin.pane_id, fmt="text")
        layout = self.layout_export(f"{label}-layout", origin.pane_id)
        leaf = self.layout_leaf(layout, origin.pane_id)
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

    def capture_side(self, label: str, origin: Origin, state: dict[str, Any], record: dict[str, Any], marker: str) -> dict[str, Any]:
        run = state["run"]
        ready = state["ready"]
        backing_pane_id = run["pane_id"]
        tab = self.tab_get(f"{label}-tab", run["tab_id"])
        pane = self.pane_get(f"{label}-pane", backing_pane_id)
        process = self._process_info(f"{label}-process", backing_pane_id)
        _, text = self.pane_read(f"{label}-text", backing_pane_id, fmt="text")
        layout = self.layout_export(f"{label}-layout", backing_pane_id)
        leaf = self.layout_leaf(layout, backing_pane_id)
        return {
            "run": run,
            "ready": ready,
            "fixture": {"pid": record.get("pid"), "start": record.get("start")},
            "tab": tab,
            "pane": pane,
            "terminal_id": run.get("terminal_id"),
            "process": process,
            "layout": layout,
            "layout_shape": self.layout_shape(layout),
            "layout_command": leaf.get("command") if leaf else None,
            "marker": marker,
            "marker_present": marker in text,
            "pane_text": text,
            "child_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "supervisor_live": _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"]),
            "fixture_live": _live_process(record.get("pid"), record.get("start")),
            "controller_present": (state["path"] / "controller.json").is_file(),
            "result_exists": (state["path"] / "result.json").is_file(),
            "withdrawn_exists": (state["path"] / "withdrawn.json").is_file(),
            "failure_exists": (state["path"] / "failure.json").is_file(),
        }

    def associations_now(self) -> list[dict[str, Any]]:
        entries = []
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
                    "command": run.get("command"),
                }
            )
        return sorted(entries, key=lambda e: str(e.get("run_id")))

    @staticmethod
    def agent_identities(agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result = []
        for agent in agents:
            result.append({
                key: agent.get(key)
                for key in ("name", "kind", "pane_id", "pane", "tab_id", "workspace_id", "terminal_id")
                if key in agent
            })
        return sorted(result, key=lambda item: str(item))

    def establish_baseline_order(
        self,
        E: Origin,
        U: Origin,
        state_a: dict[str, Any],
        state_b: dict[str, Any],
        label: str,
    ) -> dict[str, Any]:
        # Baseline placement setup only: arrange the real ordinary origins
        # E/U followed by the two positively owned backing tabs A/B. This is
        # a supported public tab.move setup operation before the Logs
        # stimulus; no product behavior or helper state is faked.
        workspace_id = E.workspace_id
        target = [
            E.tab_id,
            U.tab_id,
            state_a["run"]["tab_id"],
            state_b["run"]["tab_id"],
        ]
        before = self.tab_list(f"{label}-initial-tabs", workspace_id)
        before_ids = [t.get("tab_id") for t in before]
        steps = []
        for index, item in enumerate(target):
            current = self.tab_list(f"{label}-step-{index}-before-tabs", workspace_id)
            current_ids = [t.get("tab_id") for t in current]
            moved = False
            if index >= len(current_ids) or current_ids[index] != item:
                payload = self.socket_call(
                    f"{label}-step-{index}-move",
                    "tab.move",
                    {"tab_id": item, "insert_index": index},
                )
                moved = True
                steps.append({"index": index, "item": item, "before": current_ids, "response": payload})
            else:
                steps.append({"index": index, "item": item, "before": current_ids, "moved": False})
            after = self.tab_list(f"{label}-step-{index}-after-tabs", workspace_id)
            after_ids = [t.get("tab_id") for t in after]
            if index < len(after_ids) and after_ids[index] != item:
                raise SetupError(f"{label}: baseline setup tab.move did not place {item} at index {index}: {after_ids}")
        final_tabs = self.tab_list(f"{label}-final-tabs", workspace_id)
        final_ids = [t.get("tab_id") for t in final_tabs]
        result = {
            "workspace_id": workspace_id,
            "target": target,
            "initial_ids": before_ids,
            "steps": steps,
            "final_ids": final_ids,
            "matched": final_ids == target,
        }
        self.save(f"{label}-setup-order.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise SetupError(f"{label}: baseline setup order did not establish {target}: {final_ids}")
        return result

    def capture_baseline(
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
        helper = self.wait_live_helper("order-baseline")
        focus = self.focus_tab_and_observe(E, "order-baseline-focus")
        reconcile = self.wait_reconcile_healthy(baseline_after, "order-baseline")
        target = [E.tab_id, U.tab_id, state_a["run"]["tab_id"], state_b["run"]["tab_id"]]
        baseline_order = self.wait_order_target(workspace_id, target, "order-baseline")
        public = self.public_state("order-baseline", E)
        e_state = self.targeted_origin("order-baseline-e", E, marker_e)
        u_state = self.targeted_origin("order-baseline-u", U, marker_u)
        a_state = self.capture_side("order-baseline-a", E, state_a, rec_a, self.alpha_marker)
        b_state = self.capture_side("order-baseline-b", U, state_b, rec_b, self.beta_marker)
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
        self.save("order-create-stage1-baseline.json", json.dumps(baseline, indent=2, default=str) + "\n")
        checks = self._ownership_checks(E, U, a_state, b_state, associations)
        checks.update({
            "u_layout_not_dedicated": self._command_key(u_state["layout_command"]) not in {self._command_key(a_state["run"].get("command")), self._command_key(b_state["run"].get("command"))},
            "e_layout_not_dedicated": self._command_key(e_state["layout_command"]) not in {self._command_key(a_state["run"].get("command")), self._command_key(b_state["run"].get("command"))},
            "u_shell_not_dedicated_supervisor": u_state["process"].get("shell_pid") not in {a_state["ready"]["supervisor"]["pid"], b_state["ready"]["supervisor"]["pid"]},
            "e_shell_not_dedicated_supervisor": e_state["process"].get("shell_pid") not in {a_state["ready"]["supervisor"]["pid"], b_state["ready"]["supervisor"]["pid"]},
            "baseline_order": baseline["ordered_ids"] == target,
            "helper_owned_live": bool(helper.get("owned_live")),
            "reconcile_healthy": reconcile.get("ok") is True and float(reconcile.get("time", 0)) > baseline_after,
            "e_ordinary": E.tab_id not in {a_state["tab"]["tab_id"], b_state["tab"]["tab_id"]},
            "u_ordinary_labelled": U.label == "User-Agents" and u_state["tab"].get("label") == "User-Agents",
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
        })
        baseline["checks"] = checks
        baseline["matched"] = all(checks.values())
        self.save("order-create-stage1-checks.json", json.dumps(checks, indent=2, default=str) + "\n")
        if not baseline["matched"]:
            raise SetupError("ORDER-CREATE Stage 1 baseline not established: " + json.dumps({k: v for k, v in checks.items() if not v}, default=str))
        return baseline

    def _ownership_checks(
        self,
        E: Origin,
        U: Origin,
        a_state: dict[str, Any],
        b_state: dict[str, Any],
        associations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        A = a_state
        B = b_state
        run_command_a = A["run"].get("command")
        run_command_b = B["run"].get("command")
        e_cmd = None
        u_cmd = U and None
        u_layout_cmd = None
        # Origin root pane commands are checked outside if needed.
        a_backing_ok = bool(
            A["tab"].get("tab_id") == A["run"].get("tab_id")
            and A["tab"].get("workspace_id") == E.workspace_id
            and A["pane"].get("pane_id") == A["run"].get("pane_id")
            and A["pane"].get("tab_id") == A["run"].get("tab_id")
            and A["pane"].get("terminal_id") == A["run"].get("terminal_id")
            and A["layout_command"] == run_command_a
            and A["ready"]["supervisor"]["pid"] == A["process"].get("shell_pid")
            and A["child_live"] and A["supervisor_live"] and A["fixture_live"]
        )
        b_backing_ok = bool(
            B["tab"].get("tab_id") == B["run"].get("tab_id")
            and B["tab"].get("workspace_id") == E.workspace_id
            and B["pane"].get("pane_id") == B["run"].get("pane_id")
            and B["pane"].get("tab_id") == B["run"].get("tab_id")
            and B["pane"].get("terminal_id") == B["run"].get("terminal_id")
            and B["layout_command"] == run_command_b
            and B["ready"]["supervisor"]["pid"] == B["process"].get("shell_pid")
            and B["child_live"] and B["supervisor_live"] and B["fixture_live"]
        )
        a_origin_assoc = [e for e in associations if e.get("run_id") == A["run"].get("id") and e.get("origin_tab_id") == E.tab_id]
        b_origin_assoc = [e for e in associations if e.get("run_id") == B["run"].get("id") and e.get("origin_tab_id") == U.tab_id]
        backing_tabs = {A["run"].get("tab_id"), B["run"].get("tab_id")}
        return {
            "a_positive_ownership": a_backing_ok and len(a_origin_assoc) == 1,
            "b_positive_ownership": b_backing_ok and len(b_origin_assoc) == 1,
            "two_distinct_backing_tabs": A["run"].get("tab_id") != B["run"].get("tab_id") and len(backing_tabs) == 2,
            "backings_distinct_from_origins": not ({E.tab_id, U.tab_id} & backing_tabs),
            "u_not_backing": U.tab_id not in backing_tabs and U.pane_id not in {A["run"].get("pane_id"), B["run"].get("pane_id")},
            "a_backing_label_exact": A["tab"].get("label") == expected_backing_label(E.label),
            "b_backing_label_exact": B["tab"].get("label") == expected_backing_label(U.label),
        }

    def create_logs(self, origin: Origin, label: str) -> dict[str, Any]:
        before = time.time()
        created = self.session_command(
            label,
            [
                "tab", "create", "--workspace", origin.workspace_id,
                "--cwd", str(self.cwd), "--label", "Logs", "--no-focus",
            ],
            allow_failure=False,
        )
        after = time.time()
        body = _result(_json_envelope(created.stdout))
        tab, root = body.get("tab"), body.get("root_pane")
        pane_id = root.get("pane_id") if isinstance(root, dict) else (root if isinstance(root, str) else None)
        if not isinstance(tab, dict) or not tab.get("tab_id") or not pane_id:
            raise SetupError(f"Logs tab create response missing tab/root pane: {created.stdout!r}")
        tab_id = tab["tab_id"]
        tab_info = self.tab_get(f"{label}-tab-get", tab_id)
        pane_info = self.pane_get(f"{label}-pane-get", pane_id)
        immediate_tabs = self.tab_list(f"{label}-immediate-tabs", origin.workspace_id)
        deadline = Deadline(self.MAX_WAIT)
        shell_info: dict[str, Any] | None = None
        index = 0
        while deadline.remaining() > 0:
            index += 1
            shell_info = self._process_info(f"{label}-shell-{index:02}", pane_id)
            if shell_info.get("shell_pid") and _live_process(shell_info.get("shell_pid")):
                break
            deadline.sleep(0.5)
        else:
            raise SetupError("Logs ordinary shell did not become live")
        result = {
            "before_time": before,
            "after_time": after,
            "tab_id": tab_id,
            "root_pane_id": pane_id,
            "terminal_id": pane_info.get("terminal_id"),
            "tab": tab_info,
            "pane": pane_info,
            "process": shell_info,
            "immediate_order": [t.get("tab_id") for t in immediate_tabs],
            "immediate_tabs": immediate_tabs,
        }
        result["checks"] = {
            "tab_workspace": tab_info.get("tab_id") == tab_id and tab_info.get("workspace_id") == origin.workspace_id,
            "tab_label_logs": tab_info.get("label") == "Logs",
            "pane_identity": pane_info.get("pane_id") == pane_id and pane_info.get("tab_id") == tab_id and pane_info.get("workspace_id") == origin.workspace_id,
            "distinct_new_tab": tab_id != origin.tab_id,
            "ordinary_shell_live": bool(shell_info.get("shell_pid") and _live_process(shell_info.get("shell_pid"))),
        }
        self.save("order-create-stage2-logs.json", json.dumps(result, indent=2, default=str) + "\n")
        self.save("order-create-stage2-checks.json", json.dumps(result["checks"], indent=2) + "\n")
        if not all(result["checks"].values()):
            raise SetupError("ORDER-CREATE Stage 2 Logs creation checks failed: " + json.dumps(result["checks"]))
        return result

    def settle_and_observe(
        self,
        E: Origin,
        U: Origin,
        state_a: dict[str, Any],
        state_b: dict[str, Any],
        rec_a: dict[str, Any],
        rec_b: dict[str, Any],
        marker_e: str,
        marker_u: str,
        logs: dict[str, Any],
        baseline: dict[str, Any],
    ) -> dict[str, Any]:
        assert self.store_path is not None
        workspace_id = E.workspace_id
        target = [E.tab_id, U.tab_id, logs["tab_id"], state_a["run"]["tab_id"], state_b["run"]["tab_id"]]
        helper_before = self.helper_record or baseline["helper"]
        helper_identity_before = helper_before.get("process")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        settled = None
        last_ids: list[str] = []
        while deadline.remaining() > 0:
            index += 1
            tabs = self.tab_list(f"order-settle-{index:03}-tabs", workspace_id)
            ids = [t.get("tab_id") for t in tabs]
            last_ids = ids
            status = self.read_reconcile_status()
            healthy = bool(
                isinstance(status, dict)
                and status.get("ok") is True
                and isinstance(status.get("time"), (int, float))
                and float(status["time"]) > max(float(baseline["reconcile"]["time"]), float(logs["before_time"]))
            )
            helper_now = self.inspect_helper(f"order-settle-{index:03}-helper")
            self.log(f"order settle poll={index} ids={ids} healthy={healthy} helper_owned={helper_now.get('owned_live')}")
            if ids == target and healthy and helper_now.get("owned_live") and helper_now.get("process") == helper_identity_before:
                settled = {"index": index, "tabs": tabs, "ids": ids, "reconcile": status, "helper": helper_now}
                self.save("order-settle-reached.json", json.dumps(settled, indent=2, default=str) + "\n")
                break
            deadline.sleep(0.5)
        if settled is None:
            self.save("order-settle-timeout-last-ids.json", json.dumps(last_ids, indent=2) + "\n")
            raise SetupError(f"ORDER-CREATE did not settle to target order {target}; last={last_ids}")

        # Completed settled window: at least three fresh reads over >= 2.5 seconds,
        # all equal target and same live helper.
        window_start = time.monotonic()
        reads = []
        stable_index = 0
        while True:
            stable_index += 1
            tabs = self.tab_list(f"order-stable-{stable_index:02}-tabs", workspace_id)
            ids = [t.get("tab_id") for t in tabs]
            helper_now = self.inspect_helper(f"order-stable-{stable_index:02}-helper")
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
            "helper_same_live": all(r["helper_owned"] and r["helper_process"] == helper_identity_before for r in reads),
        }
        window = {"reads": reads, "checks": window_checks, "matched": all(window_checks.values())}
        self.save("order-create-stage3-settled-window.json", json.dumps(window, indent=2, default=str) + "\n")
        if not window["matched"]:
            raise AssertionError("ORDER-CREATE settled window mismatch: " + json.dumps({k: v for k, v in window_checks.items() if not v}))

        post1 = self.capture_post("order-post1", E, U, state_a, state_b, rec_a, rec_b, marker_e, marker_u, logs)
        time.sleep(1.2)
        post2 = self.capture_post("order-post2", E, U, state_a, state_b, rec_a, rec_b, marker_e, marker_u, logs)
        checks, outcome = self.evaluate_outcome(E, U, state_a, state_b, rec_a, rec_b, logs, settled, window, baseline, post1, post2)
        self.save("order-create-outcome-observations.json", json.dumps(outcome, indent=2, default=str) + "\n")
        if not outcome["matched"]:
            raise AssertionError("ORDER-CREATE Stage 3/4 outcome mismatch: " + json.dumps({k: v for k, v in checks.items() if not v}, default=str))
        return outcome

    def capture_post(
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
        logs: dict[str, Any],
    ) -> dict[str, Any]:
        workspace_id = E.workspace_id
        tabs = self.tab_list(f"{label}-tabs", workspace_id)
        public = self.public_state(label, E)
        focus = self.observe_focus_no_mutation(E, f"{label}-focus")
        e_state = self.targeted_origin(f"{label}-e", E, marker_e)
        u_state = self.targeted_origin(f"{label}-u", U, marker_u)
        logs_origin = Origin(
            workspace_id=workspace_id,
            workspace_label="",
            tab_id=logs["tab_id"],
            label="Logs",
            pane_id=logs["root_pane_id"],
            terminal_id=logs["terminal_id"],
        )
        logs_state = self.targeted_origin(f"{label}-logs", logs_origin)
        a_state = self.capture_side(f"{label}-a", E, state_a, rec_a, self.alpha_marker)
        b_state = self.capture_side(f"{label}-b", U, state_b, rec_b, self.beta_marker)
        helper = self.inspect_helper(f"{label}-helper")
        records = self.read_fixture_records()
        associations = self.associations_now()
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
            "Logs": logs_state,
            "A": a_state,
            "B": b_state,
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
        }

    @staticmethod
    def _command_key(value: Any) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _stable_public_without_styles(public: dict[str, Any]) -> dict[str, Any]:
        return {
            "focused_workspace_id": public["snapshot"].get("focused_workspace_id"),
            "focused_tab_id": public["snapshot"].get("focused_tab_id"),
            "focused_pane_id": public["snapshot"].get("focused_pane_id"),
            "tabs": sorted(
                [{k: t.get(k) for k in ("tab_id", "workspace_id", "label", "number", "pane_count", "focused")} for t in public["tabs"]],
                key=lambda x: str(x.get("tab_id")),
            ),
            "panes": sorted(
                [{k: p.get(k) for k in ("pane_id", "workspace_id", "tab_id", "terminal_id", "cwd", "foreground_cwd", "focused")} for p in public["panes"]],
                key=lambda x: str(x.get("pane_id")),
            ),
            "workspaces": sorted(
                [{k: w.get(k) for k in ("workspace_id", "label", "number", "active_tab_id", "tab_count", "pane_count")} for w in public["workspaces"]],
                key=lambda x: str(x.get("workspace_id")),
            ),
        }

    def evaluate_outcome(
        self,
        E: Origin,
        U: Origin,
        state_a: dict[str, Any],
        state_b: dict[str, Any],
        rec_a: dict[str, Any],
        rec_b: dict[str, Any],
        logs: dict[str, Any],
        settled: dict[str, Any],
        window: dict[str, Any],
        baseline: dict[str, Any],
        post1: dict[str, Any],
        post2: dict[str, Any],
    ) -> tuple[dict[str, bool], dict[str, Any]]:
        workspace_id = E.workspace_id
        target = [E.tab_id, U.tab_id, logs["tab_id"], state_a["run"]["tab_id"], state_b["run"]["tab_id"]]
        backing_ids = {state_a["run"]["tab_id"], state_b["run"]["tab_id"]}
        checks: dict[str, bool] = {
            "stage3_target_order_settled": settled["ids"] == target,
            "stage3_later_healthy_reconcile": (
                settled["reconcile"].get("ok") is True
                and float(settled["reconcile"].get("time", 0)) > max(float(baseline["reconcile"]["time"]), float(logs["before_time"]))
            ),
            "stage3_stable_window_matched": window["matched"],
            "stage3_helper_same_live": settled["helper"].get("owned_live") is True
            and settled["helper"].get("process") == baseline["helper"].get("process"),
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
            checks[f"{label}_u_identity"] = (
                post["U"]["tab"].get("tab_id") == baseline["U"]["tab"].get("tab_id")
                and post["U"]["tab"].get("workspace_id") == baseline["U"]["tab"].get("workspace_id")
                and post["U"]["tab"].get("label") == "User-Agents"
                and post["U"]["pane"].get("pane_id") == baseline["U"]["pane"].get("pane_id")
                and post["U"]["pane"].get("tab_id") == baseline["U"]["pane"].get("tab_id")
                and post["U"]["pane"].get("terminal_id") == baseline["U"]["pane"].get("terminal_id")
                and post["U"]["process"].get("shell_pid") == baseline["U"]["process"].get("shell_pid")
                and post["U"]["marker_present"] is True
                and post["U"]["layout_shape"] == baseline["U"]["layout_shape"]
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
            checks[f"{label}_b_identity_live"] = (
                post["B"]["tab"].get("tab_id") == baseline["B"]["tab"].get("tab_id")
                and post["B"]["pane"].get("pane_id") == baseline["B"]["pane"].get("pane_id")
                and post["B"]["pane"].get("terminal_id") == baseline["B"]["pane"].get("terminal_id")
                and post["B"]["tab"].get("workspace_id") == baseline["B"]["tab"].get("workspace_id")
                and post["B"]["tab"].get("label") == baseline["B"]["tab"].get("label")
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
            run_commands = {self._command_key(state_a["run"].get("command")), self._command_key(state_b["run"].get("command"))}
            checks[f"{label}_logs_ordinary_preserved"] = (
                post["tabs"] is not None
                and any(
                    t.get("tab_id") == logs["tab_id"]
                    and t.get("workspace_id") == workspace_id
                    and t.get("label") == "Logs"
                    for t in post["tabs"]
                )
                and post["Logs"]["tab"].get("tab_id") == logs["tab_id"]
                and post["Logs"]["tab"].get("workspace_id") == workspace_id
                and post["Logs"]["tab"].get("label") == "Logs"
                and post["Logs"]["pane"].get("pane_id") == logs["root_pane_id"]
                and post["Logs"]["pane"].get("tab_id") == logs["tab_id"]
                and post["Logs"]["pane"].get("terminal_id") == logs["terminal_id"]
                and post["Logs"]["process"].get("shell_pid") == logs["process"].get("shell_pid")
                and self._command_key(post["Logs"]["layout_command"]) not in run_commands
                and logs["tab_id"] not in backing_ids
                and logs["tab_id"] not in {E.tab_id, U.tab_id}
                and not any(e.get("tab_id") == logs["tab_id"] for e in post["associations"])
            )
            checks[f"{label}_exactly_two_backings_unchanged"] = (
                post["A"]["tab"].get("tab_id") in backing_ids
                and post["B"]["tab"].get("tab_id") in backing_ids
                and len(backing_ids) == 2
                and post["U"]["tab"].get("tab_id") not in backing_ids
            )
            checks[f"{label}_associations_preserved"] = post["associations"] == baseline["associations"]
            checks[f"{label}_stable_private_preserved"] = post["stable_private"] == baseline["stable_private"]
            checks[f"{label}_owned_hp_processes_preserved"] = post["owned_hp_processes"] == baseline["owned_hp_processes"]
            checks[f"{label}_fixture_records_preserved"] = post["fixture_records"] == baseline["fixture_records"] and len(post["fixture_records"]) == 2
            checks[f"{label}_fixture_zero_input"] = all(int(r.get("input_count", -1)) == 0 and r.get("echoes") == [] for r in post["fixture_records"])
            checks[f"{label}_helper_same_live"] = (
                post["helper"].get("owned_live") is True
                and post["helper"].get("process") == baseline["helper"].get("process")
            )
            checks[f"{label}_counts_preserved"] = post["run_dirs_count"] == 2 and post["startup_records_count"] == 2
            checks[f"{label}_no_result_withdrawn_failure"] = post["result_files_absent"] is True
            checks[f"{label}_focus_retained"] = post["selected_focus"] == baseline["selected_focus"] == [workspace_id, E.tab_id, E.pane_id]
            checks[f"{label}_origin_style_retained"] = (
                post["origin_styles"] == baseline["origin_styles"]
                and bool(post["origin_styles"])
                and post.get("origin_selected_by_render") is True
            )
            checks[f"{label}_agent_identities_preserved"] = post["agent_identities"] == baseline["agent_identities"]
            checks[f"{label}_trigger_absent_decoy_sentinel_absent"] = (not post["trigger_absent"]) is False and not post["decoy_invoked"] and not post["sentinel_exists"]
            checks[f"{label}_public_stable_without_order"] = self._stable_public_without_styles(post["public"]) == self._stable_public_without_styles(post1["public"])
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
        }
        return checks, outcome
