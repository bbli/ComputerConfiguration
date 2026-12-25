"""Reusable two-run observation support for LAUNCH-REPEAT.

Extends the real Herdr/Neovim harness from place_a_support without modifying
PLACE-A assertions or replacing any Herdr/Neovim/pi boundary.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from tests.hp.label_support import expected_backing_label
from tests.hp.place_a_support import (
    Deadline,
    PlaceARuntime,
    SetupError,
    _all_stat_rows,
    _ancestors,
    _json_envelope,
    _live_process,
    _pane_from,
    _process_record,
    _process_subtree,
    _result,
    _snapshot_from,
    _sgr_style,
    _tab_from,
    strip_ansi,
)


class LaunchRepeatRuntime(PlaceARuntime):
    """The existing real runtime plus phase-labeled, two-run observations."""

    def _write_identity(self) -> None:
        super()._write_identity()
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "launch_repeat_support.py",
            self.repo / "tests" / "hp" / "test_launch_repeat.py",
        ):
            if path.is_file():
                extra[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True
            ).strip()
        except Exception:
            head = None
        repeat_identity = {
            **identity,
            "git_head": head,
            "repeat_files_sha256": extra,
            "scenario": "LAUNCH-REPEAT",
        }
        (self.out / "repeat-source-identity.json").write_text(
            json.dumps(repeat_identity, indent=2) + "\n", encoding="utf-8"
        )

    def _runs(self) -> list[dict[str, Any]]:
        assert self.store_path is not None
        runs: list[dict[str, Any]] = []
        runs_dir = self.store_path / "runs"
        if not runs_dir.is_dir():
            return runs
        for run_dir in sorted(runs_dir.iterdir()):
            if not run_dir.is_dir():
                continue
            runs.append(
                {
                    "path": run_dir,
                    "run": self._read_json(run_dir / "run.json"),
                    "config": self._read_json(run_dir / "config.json"),
                    "ready": self._read_json(run_dir / "ready.json"),
                    "controller": self._read_json(run_dir / "controller.json"),
                }
            )
        return runs

    def submit_hp_phase(self, phase: str, origin) -> str:
        command = self.build_hp_command()
        self.save(f"{phase}-submitted-command.txt", command + "\n")
        self.log(f"{phase} submit candidate command={command}")
        self.session_command(
            f"{phase}-submit-hp-text",
            ["pane", "send-text", origin.pane_id, command],
            allow_failure=False,
        )
        self.log(f"{phase} submit-hp-text disposition status=ok")
        self.session_command(
            f"{phase}-submit-hp-enter",
            ["pane", "send-keys", origin.pane_id, "enter"],
            allow_failure=False,
        )
        self.log(f"{phase} submit-hp-enter disposition status=ok")
        return command

    def wait_for_second_hp_state(self, first_run_id: str) -> dict[str, Any]:
        assert self.store_path is not None and self.origin is not None
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            runs = self._runs()
            first = next(
                (
                    entry
                    for entry in runs
                    if isinstance(entry["run"], dict)
                    and entry["run"].get("id") == first_run_id
                ),
                None,
            )
            others = [
                entry
                for entry in runs
                if isinstance(entry["run"], dict)
                and entry["run"].get("id") != first_run_id
            ]
            self.log(
                f"repeat-wait index={index} run_dirs={len(runs)} first={'yes' if first else 'no'} "
                f"others={len(others)} ready_others={sum(bool(r['ready']) for r in others)} "
                f"controller_others={sum(bool(r['controller']) for r in others)}"
            )
            if len(others) > 1:
                self.archive_hp_state("second-multiple-runs")
                self.save(
                    "repeat-wait-multiple-runs.json",
                    json.dumps(runs, indent=2, default=str) + "\n",
                )
                raise SetupError("second interactive launch produced more than one new run directory")
            if first is None and runs:
                self.archive_hp_state("second-first-missing")
                raise SetupError("first retained run record disappeared before second state settled")
            if others:
                state = others[0]
                run, config, ready, controller = (
                    state["run"],
                    state["config"],
                    state["ready"],
                    state["controller"],
                )
                path = state["path"]
                result_path = path / "result.json"
                failure_path = path / "failure.json"
                withdrawn_path = path / "withdrawn.json"
                if controller is None and any(
                    item.is_file()
                    for item in (result_path, failure_path, withdrawn_path)
                ):
                    self.archive_hp_state("second-early-failure")
                    self.copy_hp_stderr("second-early-failure")
                    self.session_command(
                        "second-early-failure-pane",
                        ["pane", "read", self.origin.pane_id, "--source", "visible", "--format", "text"],
                        allow_failure=True,
                    )
                    details = {
                        "result": self._read_json(result_path),
                        "failure": self._read_json(failure_path),
                        "withdrawn": self._read_json(withdrawn_path),
                    }
                    self.save(
                        "second-early-failure-details.json",
                        json.dumps(details, indent=2, default=str) + "\n",
                    )
                    raise SetupError(
                        "second hp launch ended before controller establishment: "
                        + json.dumps(details, default=str)
                    )
                if (
                    isinstance(run, dict)
                    and isinstance(config, dict)
                    and isinstance(ready, dict)
                    and isinstance(controller, dict)
                    and run.get("id")
                    and run.get("id") == config.get("id") == ready.get("run_id")
                    and run.get("origin_tab_id") == self.origin.tab_id
                    and _live_process(ready["supervisor"]["pid"], ready["supervisor"]["start"])
                    and _live_process(ready["child"]["pid"], ready["child"]["start"])
                    and _live_process(controller["process"]["pid"], controller["process"]["start"])
                ):
                    self.hp_states = {"first": self.hp_state, "second": state}
                    self.archive_hp_state("second-established")
                    self.copy_hp_stderr("second")
                    self.save(
                        "second-hp-wait-established.json",
                        json.dumps({"index": index, "run": run}, indent=2) + "\n",
                    )
                    return state
            deadline.sleep(0.5)
        self.archive_hp_state("second-timeout")
        self.copy_hp_stderr("second-timeout")
        self.session_command(
            "second-timeout-origin-pane",
            ["pane", "read", self.origin.pane_id, "--source", "visible", "--format", "text"],
            allow_failure=True,
        )
        self.tmux_capture("second-timeout-outer", allow_failure=True)
        raise SetupError("second hp run/config/ready/controller state did not establish within 30s")

    def collect_lineage(
        self, state: dict[str, Any], phase: str, *, require_controller: bool = True
    ) -> dict[str, Any]:
        assert self.origin is not None
        run, ready = state["run"], state["ready"]
        controller = state.get("controller") or {}
        A = ready["child"]
        Hs = ready["supervisor"]
        Hc = controller.get("process") if require_controller else None
        N_pid = self.callback["nvim_pid"]
        J_pid = self.callback["job_pid"]
        rows = _all_stat_rows()
        records: dict[int, dict[str, Any]] = {}
        roots = [A["pid"], Hs["pid"], N_pid, J_pid]
        if Hc:
            roots.append(Hc["pid"])
        for root in roots:
            for pid in _process_subtree(rows, root):
                record = _process_record(rows, pid)
                if record:
                    records[pid] = record
        ancestors = _ancestors(rows, Hc["pid"]) if Hc else []
        for pid in ancestors:
            record = _process_record(rows, pid)
            if record:
                records[pid] = record
        subtree_a = _process_subtree(rows, A["pid"])
        subtree_hs = _process_subtree(rows, Hs["pid"])
        subtree_n = _process_subtree(rows, N_pid)
        candidates = []
        for pid in subtree_a:
            record = records.get(pid) or _process_record(rows, pid)
            if not record or record["state"] == "Z":
                continue
            joined = " ".join(record["cmdline"])
            if ("tsx" in joined or "cli.ts" in joined) and (
                "coding-agent" in joined or "cli.ts" in joined
            ):
                candidates.append(record)
        node_present = any(
            "node" in Path(record["cmdline"][0]).name.lower()
            or "node" in " ".join(record["cmdline"]).lower()
            for record in (
                records.get(pid) or _process_record(rows, pid) for pid in subtree_a
            )
            if record
        )
        pi_launcher = any(
            "/home/ir/Software/pi" in " ".join(record["cmdline"])
            or (record["cmdline"] and Path(record["cmdline"][0]).name == "pi")
            for record in (
                records.get(pid) or _process_record(rows, pid) for pid in subtree_a
            )
            if record
        )
        live_candidates = [
            record
            for record in candidates
            if _live_process(record["pid"], record.get("start"))
        ]
        descendant = live_candidates[0] if live_candidates else None
        lineage = {
            "phase": phase,
            "run_id": run["id"],
            "Hs": Hs,
            "child": A,
            "Hc": Hc,
            "N": self.callback,
            "J_pid": J_pid,
            "ancestors_of_Hc": ancestors,
            "subtree_child": subtree_a,
            "subtree_supervisor": subtree_hs,
            "subtree_nvim": subtree_n,
            "records": list(records.values()),
            "tsx_node_candidates": candidates,
            "live_tsx_node_candidates": live_candidates,
            "descendant": (
                {"pid": descendant["pid"], "start": descendant.get("start"), "cmdline": descendant.get("cmdline")}
                if descendant
                else None
            ),
            "node_present": node_present,
            "pi_launcher_present": pi_launcher,
            "controller_host_pane": controller.get("pane_id"),
            "controller_host_terminal": controller.get("terminal_id"),
        }
        self.save(
            f"{phase}-process-lineage.json",
            json.dumps(lineage, indent=2, default=str) + "\n",
        )
        if require_controller:
            if not Hc:
                raise SetupError(f"{phase}: no controller process was retained")
            if J_pid not in ancestors or N_pid not in ancestors:
                raise SetupError(
                    f"{phase}: Hc ancestry does not include real terminal job J={J_pid} and Neovim N={N_pid}"
                )
            if not live_candidates or not node_present or not pi_launcher:
                raise SetupError(
                    f"{phase}: live original pi launcher/tsx Node lineage was not established"
                )
            if controller.get("pane_id") != self.origin.pane_id or controller.get("terminal_id") != self.origin.terminal_id:
                raise SetupError(f"{phase}: hp controller records a different host pane/terminal")
        return lineage

    def wait_native_ui_phase(
        self, origin, P: str, C: str, phase: str
    ) -> tuple[str, str]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        p_text = c_text = ""
        while deadline.remaining() > 0:
            index += 1
            _, p_text = self.pane_read(f"{phase}-native-ui-{index:02}-backing", P)
            _, c_text = self.pane_read(f"{phase}-native-ui-{index:02}-origin", C)
            self.log(
                f"{phase} native-ui poll index={index} backing_ui={self._native_ui(p_text)} "
                f"origin_ui={self._native_ui(c_text)}"
            )
            if self._native_ui(p_text) and self._native_ui(c_text):
                self.tmux_capture(f"{phase}-native-ui-outer", allow_failure=True)
                self.save(f"{phase}-native-ui-settled-backing.txt", p_text)
                self.save(f"{phase}-native-ui-settled-origin.txt", c_text)
                return p_text, c_text
            deadline.sleep(0.5)
        self.tmux_capture(f"{phase}-native-ui-timeout-outer", allow_failure=True)
        self.save(f"{phase}-native-ui-timeout-backing.txt", p_text)
        self.save(f"{phase}-native-ui-timeout-origin.txt", c_text)
        raise SetupError(
            f"{phase}: native pi header/editor did not become visible in both backing and origin within 30s"
        )

    def send_marker_phase(self, origin, marker: str, phase: str) -> str:
        self.save(f"{phase}-typed-marker.txt", marker + "\n")
        self.session_command(
            f"{phase}-marker-text",
            ["pane", "send-text", origin.pane_id, marker],
            allow_failure=False,
        )
        self.log(f"{phase} marker typed without Enter marker={marker}")
        return marker

    def wait_marker_ui_phase(
        self, origin, P: str, C: str, marker: str, phase: str
    ) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        p_text = c_text = o_text = ""
        summary: dict[str, Any] = {"marker": marker, "seen": {}}
        while deadline.remaining() > 0:
            index += 1
            _, p_text = self.pane_read(f"{phase}-marker-{index:02}-backing", P)
            _, c_text = self.pane_read(f"{phase}-marker-{index:02}-origin", C)
            outer = self.tmux_capture(
                f"{phase}-marker-{index:02}-outer", allow_failure=True
            )
            o_text = strip_ansi(outer.stdout)
            seen = {
                "backing": marker in p_text,
                "origin": marker in c_text,
                "outer": marker in o_text,
                "backing_ui": self._native_ui(p_text),
                "origin_ui": self._native_ui(c_text),
            }
            summary["seen"] = seen
            summary["last_index"] = index
            self.log(f"{phase} marker poll index={index} seen={seen}")
            if all(seen.values()):
                summary["settled"] = True
                self.save(f"{phase}-marker-settled-backing.txt", p_text)
                self.save(f"{phase}-marker-settled-origin.txt", c_text)
                self.save(f"{phase}-marker-settled-outer.txt", o_text)
                return summary
            deadline.sleep(0.5)
        summary["settled"] = False
        self.save(f"{phase}-marker-timeout-backing.txt", p_text)
        self.save(f"{phase}-marker-timeout-origin.txt", c_text)
        self.save(f"{phase}-marker-timeout-outer.txt", o_text)
        self.save(
            f"{phase}-marker-summary.json", json.dumps(summary, indent=2) + "\n"
        )
        return summary

    def capture_run_public(self, state: dict[str, Any], label: str) -> dict[str, Any]:
        run = state["run"]
        P = run["pane_id"]
        info = self._process_info(f"{label}-process", P)
        pane_result = self.session_command(
            f"{label}-pane", ["pane", "get", P], allow_failure=False
        )
        tab_result = self.session_command(
            f"{label}-tab", ["tab", "get", run["tab_id"]], allow_failure=False
        )
        read_response, read_text = self.pane_read(f"{label}-text", P)
        return {
            "pane": _pane_from(_json_envelope(pane_result.stdout)),
            "tab": _tab_from(_json_envelope(tab_result.stdout)),
            "process_info": info,
            "read": read_response,
            "text": read_text,
        }

    def detach_first_client(self, origin, first_state: dict[str, Any]) -> dict[str, Any]:
        controller = first_state.get("controller") or {}
        Hc = controller.get("process")
        if not Hc:
            raise SetupError("first setup has no hp client process to detach locally")
        self.session_command(
            "detach-first-ctrl-b",
            ["pane", "send-keys", origin.pane_id, "ctrl+b"],
            allow_failure=False,
        )
        self.session_command(
            "detach-first-q",
            ["pane", "send-text", origin.pane_id, "q"],
            allow_failure=False,
        )
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        detached = False
        while deadline.remaining() > 0:
            index += 1
            client_live = _live_process(Hc["pid"], Hc["start"])
            controller_file = self._read_json(first_state["path"] / "controller.json")
            self.log(
                f"detach-wait index={index} client_live={client_live} "
                f"controller_file={bool(controller_file)}"
            )
            if not client_live and controller_file is None:
                detached = True
                break
            deadline.sleep(0.2)
        if not detached:
            self.archive_hp_state("first-detach-timeout")
            self.session_command(
                "first-detach-timeout-pane",
                ["pane", "read", origin.pane_id, "--source", "visible", "--format", "text"],
                allow_failure=True,
            )
            raise SetupError("first local detachment did not release the hp client and controller")
        shell_marker = f"HpShellReady{self.run_id.upper()}Z"
        self.session_command(
            "shell-ready-text",
            ["pane", "send-text", origin.pane_id, f"echo {shell_marker}"],
            allow_failure=False,
        )
        self.session_command(
            "shell-ready-enter",
            ["pane", "send-keys", origin.pane_id, "enter"],
            allow_failure=False,
        )
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            _, pane_text = self.pane_read(f"shell-ready-pane-{index:02}", origin.pane_id)
            outer = self.tmux_capture(
                f"shell-ready-outer-{index:02}", allow_failure=True
            )
            outer_text = strip_ansi(outer.stdout)
            self.log(
                f"shell-ready index={index} origin={shell_marker in pane_text} "
                f"outer={shell_marker in outer_text}"
            )
            if shell_marker in pane_text and shell_marker in outer_text:
                self.save("shell-ready-settled-origin.txt", pane_text)
                self.save("shell-ready-settled-outer.txt", outer_text)
                result = {
                    "detached_client": Hc,
                    "shell_marker": shell_marker,
                    "origin_pane_marker": True,
                    "outer_marker": True,
                }
                self.save(
                    "first-detach-result.json", json.dumps(result, indent=2) + "\n"
                )
                return result
            deadline.sleep(0.5)
        self.save("shell-ready-timeout-origin.txt", pane_text)
        self.save("shell-ready-timeout-outer.txt", outer_text)
        raise SetupError("returned origin shell did not accept a diagnostic command within 30s")

    def check_continuity(
        self, first_state: dict[str, Any], lineage_first: dict[str, Any], label: str
    ) -> dict[str, Any]:
        Hs = first_state["ready"]["supervisor"]
        child = first_state["ready"]["child"]
        descendant = lineage_first.get("descendant")
        flags = {
            "supervisor_same_live": _live_process(Hs["pid"], Hs["start"]),
            "child_same_live": _live_process(child["pid"], child["start"]),
            "descendant_same_live": bool(
                descendant
                and _live_process(descendant["pid"], descendant.get("start"))
            ),
        }
        result = {
            "label": label,
            "Hs": Hs,
            "child": child,
            "descendant": descendant,
            "flags": flags,
            "all_live": all(flags.values()),
        }
        self.save(
            f"{label}-continuity.json", json.dumps(result, indent=2, default=str) + "\n"
        )
        return result

    def pre_window_fence(self, sub, origin) -> dict[str, Any]:
        start = sub.snapshot_seq()
        self.session_command(
            "pre-window-same-label-rename",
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
                "pre-window-fence-failure.json",
                json.dumps(
                    {
                        "protocol_error": sub.protocol_error,
                        "eof": sub.eof,
                        "acked": sub.acked,
                    },
                    indent=2,
                )
                + "\n",
            )
            raise SetupError("pre-window origin rename fence was not observed")
        self.save(
            "pre-window-fence.json", json.dumps(entry, indent=2) + "\n"
        )
        self.log(f"pre-window fence seq={entry['seq']} tab={origin.tab_id} label={origin.label}")
        return entry

    def post_window_fence(self, sub, origin, label: str):
        start = sub.snapshot_seq()
        self.session_command(
            f"{label}-same-label-rename",
            ["tab", "rename", origin.tab_id, origin.label],
            allow_failure=False,
        )
        predicate = lambda entry: (
            entry["payload"].get("event") == "tab_renamed"
            and entry["payload"].get("data", {}).get("tab_id") == origin.tab_id
            and entry["payload"].get("data", {}).get("label") == origin.label
        )
        entry = sub.wait_for(predicate, start, Deadline(self.MAX_WAIT))
        if entry is not None:
            self.save(f"{label}-fence.json", json.dumps(entry, indent=2) + "\n")
            self.log(f"{label} fence seq={entry['seq']} tab={origin.tab_id} label={origin.label}")
        return entry

    def capture_two_run_final(
        self,
        origin,
        first_state: dict[str, Any],
        second_state: dict[str, Any],
        lineage_first: dict[str, Any],
        lineage_second: dict[str, Any],
    ) -> dict[str, Any]:
        assert self.store_path is not None
        PA = first_state["run"]["pane_id"]
        PB = second_state["run"]["pane_id"]
        T = first_state["run"]["tab_id"]
        C = origin.pane_id
        W = origin.workspace_id
        final: dict[str, Any] = {}
        final["snapshot"] = _snapshot_from(
            _json_envelope(
                self.session_command(
                    "final2-snapshot", ["api", "snapshot"], allow_failure=False
                ).stdout
            )
        )
        final["tabs"] = _result(
            _json_envelope(
                self.session_command(
                    "final2-tabs", ["tab", "list", "--workspace", W], allow_failure=False
                ).stdout
            )
        ).get("tabs", [])
        final["backing_tab"] = _tab_from(
            _json_envelope(
                self.session_command(
                    "final2-backing-tab", ["tab", "get", T], allow_failure=False
                ).stdout
            )
        )
        final["pane_a"] = _pane_from(
            _json_envelope(
                self.session_command(
                    "final2-first-backing-pane", ["pane", "get", PA], allow_failure=False
                ).stdout
            )
        )
        final["pane_b"] = _pane_from(
            _json_envelope(
                self.session_command(
                    "final2-second-backing-pane", ["pane", "get", PB], allow_failure=False
                ).stdout
            )
        )
        final["origin_tab"] = _tab_from(
            _json_envelope(
                self.session_command(
                    "final2-origin-tab",
                    ["tab", "get", origin.tab_id],
                    allow_failure=False,
                ).stdout
            )
        )
        final["origin_pane"] = _pane_from(
            _json_envelope(
                self.session_command(
                    "final2-origin-pane", ["pane", "get", C], allow_failure=False
                ).stdout
            )
        )
        final["process_a"] = self._process_info("final2-first-process", PA)
        final["process_b"] = self._process_info("final2-second-process", PB)
        final["layout_a"] = _result(
            self.socket_call(
                "final2-layout-export-first", "layout.export", {"pane_id": PA}
            )
        )
        final["layout_b"] = _result(
            self.socket_call(
                "final2-layout-export-second", "layout.export", {"pane_id": PB}
            )
        )
        for label, pane in (
            ("first-backing", PA),
            ("second-backing", PB),
            ("origin", C),
        ):
            read_text, text = self.pane_read(
                f"final2-{label}-text", pane, fmt="text"
            )
            read_ansi, _ = self.pane_read(
                f"final2-{label}-ansi", pane, fmt="ansi"
            )
            final[f"{label}_text"] = text
            final[f"{label}_read_text"] = read_text
            final[f"{label}_read_ansi"] = read_ansi
        final["outer"] = self.tmux_capture(
            "final2-outer", allow_failure=False
        ).stdout.decode("utf-8", "replace")
        final["outer_ansi"] = self.tmux_capture(
            "final2-outer", color=True, allow_failure=False
        ).stdout.decode("utf-8", "replace")
        final["continuity_a"] = self.check_continuity(
            first_state, lineage_first, "final2-first"
        )
        # Fresh B lineage at the final observation boundary.
        self.save(
            "final2-second-ready.json",
            json.dumps(second_state["ready"], indent=2) + "\n",
        )
        self.save(
            "final2-second-controller.json",
            json.dumps(second_state.get("controller"), indent=2) + "\n",
        )
        self.save(
            "final2-first-ready.json",
            json.dumps(first_state["ready"], indent=2) + "\n",
        )
        self.save(
            "final2-first-run.json",
            json.dumps(first_state["run"], indent=2) + "\n",
        )
        self.save(
            "final2-second-run.json",
            json.dumps(second_state["run"], indent=2) + "\n",
        )
        self.archive_hp_state("final2")
        self.save("final2-frozen.json", json.dumps({"time": __import__("time").time()}) + "\n")
        self.log("final two-run capture frozen")
        return final

    @staticmethod
    def editor_region(text: str, marker_text: str) -> dict[str, Any]:
        lines = strip_ansi(text).splitlines()

        def border(line: str) -> bool:
            stripped = line.strip()
            return stripped.count("─") >= 8 and stripped.count("─") >= max(
                2, len(stripped) // 2
            )

        for row, line in enumerate(lines):
            if marker_text in line:
                prev = lines[row - 1] if row > 0 else ""
                nxt = lines[row + 1] if row + 1 < len(lines) else ""
                return {
                    "row": row,
                    "line": line,
                    "previous": prev,
                    "next": nxt,
                    "bordered": border(prev) and border(nxt),
                }
        return {"row": None, "bordered": False}

    def evaluate_repeat(
        self,
        origin,
        marker_a: str,
        marker_b: str,
        marker_a_summary: dict[str, Any],
        marker_b_summary: dict[str, Any],
        final: dict[str, Any],
        fence_summary: dict[str, Any],
        lineage_a: dict[str, Any],
        lineage_b: dict[str, Any],
        first_state: dict[str, Any],
        second_state: dict[str, Any],
        pre_second_live: dict[str, Any],
        detach_result: dict[str, Any],
    ) -> dict[str, Any]:
        W = origin.workspace_id
        O = origin.tab_id
        C = origin.pane_id
        T = first_state["run"]["tab_id"]
        PA = first_state["run"]["pane_id"]
        PB = second_state["run"]["pane_id"]
        HsA = first_state["ready"]["supervisor"]
        ChildA = first_state["ready"]["child"]
        HsB = second_state["ready"]["supervisor"]
        ChildB = second_state["ready"]["child"]
        DescA = lineage_a.get("descendant")
        DescB = lineage_b.get("descendant")
        pane_a = final["pane_a"]
        pane_b = final["pane_b"]
        tabs = final["tabs"]
        tab_t = final["backing_tab"]
        layout_a = final["layout_a"].get("layout", {}).get("root", {})
        layout_b = final["layout_b"].get("layout", {}).get("root", {})

        def find_leaf(node: dict[str, Any], target: str):
            if node.get("type") == "pane":
                return node if node.get("pane_id") == target else None
            if node.get("type") == "split":
                return find_leaf(node.get("first", {}), target) or find_leaf(
                    node.get("second", {}), target
                )
            return None

        leaf_a = find_leaf(layout_a, PA)
        leaf_b = find_leaf(layout_b, PB)
        stage1 = {
            "first_hp_state": bool(first_state.get("run") and first_state.get("ready")),
            "first_marker_settled": bool(marker_a_summary.get("settled")),
            "first_descendant": DescA,
            "first_process_lineage_live": bool(
                DescA
                and _live_process(ChildA["pid"], ChildA["start"])
                and _live_process(HsA["pid"], HsA["start"])
                and _live_process(DescA["pid"], DescA.get("start"))
            ),
            "first_backing_tab": T,
            "first_backing_pane": PA,
        }
        stage1["matched"] = bool(
            stage1["first_hp_state"]
            and stage1["first_marker_settled"]
            and stage1["first_process_lineage_live"]
        )
        stage2 = {
            "detached_client": detach_result.get("detached_client"),
            "shell_ready_marker": bool(
                detach_result.get("origin_pane_marker")
                and detach_result.get("outer_marker")
            ),
            "pre_second_a_all_live": bool(pre_second_live.get("all_live")),
            "pre_second_a_flags": pre_second_live.get("flags"),
            "second_submitted": True,
        }
        stage2["matched"] = bool(
            stage2["shell_ready_marker"]
            and stage2["pre_second_a_all_live"]
            and stage2["second_submitted"]
        )
        stage3 = {
            "same_exact_backing_tab": bool(
                pane_a.get("tab_id") == T
                and pane_b.get("tab_id") == T
                and tab_t.get("tab_id") == T
                and T in [tab.get("tab_id") for tab in tabs]
            ),
            "both_in_origin_workspace": bool(
                pane_a.get("workspace_id") == W and pane_b.get("workspace_id") == W
            ),
            "distinct_panes": bool(
                PA != PB
                and pane_a.get("pane_id") == PA
                and pane_b.get("pane_id") == PB
            ),
            "distinct_terminals": bool(
                pane_a.get("terminal_id") != pane_b.get("terminal_id")
            ),
            "distinct_supervisors": bool(
                (HsA["pid"], HsA["start"]) != (HsB["pid"], HsB["start"])
            ),
            "distinct_children": bool(
                (ChildA["pid"], ChildA["start"]) != (ChildB["pid"], ChildB["start"])
            ),
            "distinct_descendants": bool(
                DescA
                and DescB
                and (DescA["pid"], DescA.get("start"))
                != (DescB["pid"], DescB.get("start"))
            ),
            "pane_a_supervisor_matches": bool(
                final["process_a"].get("shell_pid") == HsA["pid"]
            ),
            "pane_b_supervisor_matches": bool(
                final["process_b"].get("shell_pid") == HsB["pid"]
            ),
            "layout_a_command_matches": bool(
                leaf_a and leaf_a.get("command") == first_state["run"].get("command")
            ),
            "layout_b_command_matches": bool(
                leaf_b and leaf_b.get("command") == second_state["run"].get("command")
            ),
            "b_lineage_live": bool(
                DescB
                and _live_process(ChildB["pid"], ChildB["start"])
                and _live_process(HsB["pid"], HsB["start"])
                and _live_process(DescB["pid"], DescB.get("start"))
            ),
            "b_native_ui": self._native_ui(final["second-backing_text"]),
            "backing_tab_label": tab_t.get("label"),
        }
        stage3["matched"] = all(
            stage3[key]
            for key in (
                "same_exact_backing_tab",
                "both_in_origin_workspace",
                "distinct_panes",
                "distinct_terminals",
                "distinct_supervisors",
                "distinct_children",
                "distinct_descendants",
                "pane_a_supervisor_matches",
                "pane_b_supervisor_matches",
                "layout_a_command_matches",
                "layout_b_command_matches",
                "b_lineage_live",
                "b_native_ui",
            )
        )
        a_editor = self.editor_region(final["first-backing_text"], marker_a)
        b_backing_editor = self.editor_region(final["second-backing_text"], marker_b)
        b_origin_editor = self.editor_region(final["origin_text"], marker_b)
        stage4 = {
            "a_continuity": final["continuity_a"],
            "a_marker_editor": a_editor,
            "a_native_ui": self._native_ui(final["first-backing_text"]),
            "a_pane_identity": bool(
                pane_a.get("pane_id") == PA
                and pane_a.get("tab_id") == T
                and pane_a.get("terminal_id") == first_state["run"].get("terminal_id")
                and pane_a.get("workspace_id") == W
            ),
        }
        stage4["matched"] = bool(
            final["continuity_a"].get("all_live")
            and a_editor.get("bordered")
            and stage4["a_native_ui"]
            and stage4["a_pane_identity"]
        )
        stage5 = {
            "origin_native_ui": self._native_ui(final["origin_text"]),
            "origin_contains_marker_b": marker_b in final["origin_text"],
            "outer_contains_marker_b": marker_b in strip_ansi(final["outer"]),
            "second_backing_contains_marker_b": marker_b
            in final["second-backing_text"],
            "backing_editor_region": b_backing_editor,
            "origin_editor_region": b_origin_editor,
            "b_marker_summary": marker_b_summary,
            "b_controller_host_pane": (second_state.get("controller") or {}).get(
                "pane_id"
            ),
            "b_controller_host_terminal": (
                second_state.get("controller") or {}
            ).get("terminal_id"),
            "b_lineage_live": stage3["b_lineage_live"],
            "b_controller_host_matches_origin": bool(
                (second_state.get("controller") or {}).get("pane_id") == origin.pane_id
                and (second_state.get("controller") or {}).get("terminal_id")
                == origin.terminal_id
            ),
        }
        stage5["matched"] = bool(
            stage5["origin_native_ui"]
            and stage5["origin_contains_marker_b"]
            and stage5["outer_contains_marker_b"]
            and stage5["second_backing_contains_marker_b"]
            and b_backing_editor.get("bordered")
            and b_origin_editor.get("bordered")
            and stage5["b_lineage_live"]
            and stage5["b_controller_host_matches_origin"]
        )
        snap = final["snapshot"]
        baseline_ansi_path = self.out / "pre-second-outer-baseline.ansi.txt"
        baseline_ansi = baseline_ansi_path.read_text(
            encoding="utf-8", errors="replace"
        )
        base_matches = []
        for line in baseline_ansi.splitlines():
            base_matches.extend(_sgr_style(line, origin.label))
        final_origin_matches = []
        final_backing_matches = []
        for line in final["outer_ansi"].splitlines():
            final_origin_matches.extend(_sgr_style(line, origin.label))
            final_backing_matches.extend(_sgr_style(line, expected_backing_label(origin.label)))
        base_style = base_matches[0]["style"] if base_matches else None
        final_origin_style = (
            final_origin_matches[0]["style"] if final_origin_matches else None
        )
        final_backing_style = (
            final_backing_matches[0]["style"] if final_backing_matches else None
        )
        style_matches = bool(
            base_style is not None
            and final_origin_style == base_style
            and final_backing_style is not None
            and final_backing_style != final_origin_style
        )
        style_evidence = {
            "baseline_origin_matches": base_matches,
            "final_origin_matches": final_origin_matches,
            "final_backing_matches": final_backing_matches,
            "style_matches": style_matches,
        }
        self.save(
            "repeat-focus-style.json",
            json.dumps(style_evidence, indent=2, default=str) + "\n",
        )
        e0 = fence_summary.get("e0")
        e1 = fence_summary.get("e1")
        e2 = fence_summary.get("e2")
        entries = fence_summary.get("entries", [])
        in_window = []
        if e0 is not None and e1 is not None:
            in_window = [
                entry
                for entry in entries
                if e0 < entry["seq"] < e1
                and entry["payload"].get("event")
                in {"workspace_focused", "tab_focused", "pane_focused"}
            ]
        violations = []
        for entry in in_window:
            event = entry["payload"].get("event")
            data = entry["payload"].get("data", {})
            if event == "workspace_focused":
                wrong = data.get("workspace_id") != W
            elif event == "tab_focused":
                wrong = data.get("tab_id") != O or data.get("workspace_id") != W
            else:
                wrong = data.get("pane_id") != C or data.get("workspace_id") != W
            if wrong:
                violations.append({"seq": entry["seq"], "payload": entry["payload"]})
        valid_stream = bool(
            fence_summary.get("acked")
            and e0 is not None
            and e1 is not None
            and e2 is not None
            and not fence_summary.get("protocol_error")
            and not fence_summary.get("eof")
        )
        public_origin_selected = bool(
            snap.get("focused_workspace_id") == W
            and snap.get("focused_tab_id") == O
            and snap.get("focused_pane_id") == C
        )
        stage6 = {
            "final_public_selected_origin": public_origin_selected,
            "outer_origin_style_retained": style_matches,
            "event_subscription_acked": fence_summary.get("acked"),
            "event_e0_seq": e0,
            "event_e1_seq": e1,
            "event_e2_seq": e2,
            "event_protocol_error": fence_summary.get("protocol_error"),
            "event_eof_before_close": fence_summary.get("eof"),
            "in_window_focus_count": len(in_window),
            "in_window_focus_entries": in_window,
            "in_window_backing_focus_violations": violations,
            "origin_tab_still_selected": final["origin_tab"].get("focused"),
        }
        if not valid_stream:
            stage6["status"] = "UNVERIFIED"
        elif public_origin_selected and style_matches and not violations:
            stage6["status"] = "MATCHED"
        else:
            stage6["status"] = "CONTRADICTED"
        stage6["matched"] = stage6["status"] == "MATCHED"
        observations = {
            "markers": {"A": marker_a, "B": marker_b},
            "stages": {
                "Stage 1": stage1,
                "Stage 2": stage2,
                "Stage 3": stage3,
                "Stage 4": stage4,
                "Stage 5": stage5,
                "Stage 6": stage6,
            },
            "all_preconditions_matched": bool(stage1["matched"] and stage2["matched"]),
            "all_outcomes_matched": bool(
                stage3["matched"]
                and stage4["matched"]
                and stage5["matched"]
                and stage6["matched"]
            ),
        }
        observations["all_stages_matched"] = bool(
            observations["all_preconditions_matched"]
            and observations["all_outcomes_matched"]
        )
        self.save(
            "repeat-outcome-observations.json",
            json.dumps(observations, indent=2, default=str) + "\n",
        )
        return observations
