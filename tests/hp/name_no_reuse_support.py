"""Real support for NAME-NO-REUSE: exit hp-1 while attached, then allocate hp-4.

Extends the retained sequential naming harness.  All observations use the
existing real Herdr/Neovim/pi runtime; this file adds only setup/observation
methods and no product instrumentation or repair.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from tests.hp.label_support import expected_backing_label
from tests.hp.name_session_support import NameSessionRuntime
from tests.hp.place_a_support import (
    Deadline,
    Origin,
    SetupError,
    _json_envelope,
    _live_process,
    _pane_from,
    _result,
    _snapshot_from,
    _tab_from,
    strip_ansi,
)


class NameNoReuseRuntime(NameSessionRuntime):
    """Two origins, attached hp-1, hp-2/hp-3, real hp-1 exit, then hp-4."""

    def _write_identity(self) -> None:
        super()._write_identity()
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "name_no_reuse_support.py",
            self.repo / "tests" / "hp" / "test_name_no_reuse.py",
        ):
            if path.is_file():
                extra[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True
            ).strip()
        except Exception:
            head = None
        (self.out / "name-no-reuse-source-identity.json").write_text(
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "name_no_reuse_files_sha256": extra,
                    "scenario": "NAME-NO-REUSE",
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def attached_client_witness(self, state: dict[str, Any], label: str) -> dict[str, Any]:
        path = state["path"]
        run = state["run"]
        controller = state.get("controller") or {}
        Hc = controller.get("process") or {}
        controller_file = self._read_json(path / "controller.json")
        result = {
            "label": label,
            "run_id": run["id"],
            "child_pane": run["pane_id"],
            "controller_process": Hc,
            "controller_file": controller_file,
            "client_live": bool(
                Hc.get("pid")
                and Hc.get("start")
                and _live_process(Hc["pid"], Hc.get("start"))
            ),
            "controller_registered": bool(controller_file),
            "origin_pane": controller.get("pane_id"),
            "origin_terminal": controller.get("terminal_id"),
        }
        self.save(f"{label}-attached-witness.json", json.dumps(result, indent=2, default=str) + "\n")
        return result

    def _socket_optional(
        self, label: str, method: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            return {"ok": True, "payload": self.socket_call(label, method, params)}
        except SetupError as error:
            return {"ok": False, "error": str(error)}

    def _live_continuity(self, state: dict[str, Any], lineage: dict[str, Any]) -> dict[str, Any]:
        ready = state["ready"]
        Hs, child = ready["supervisor"], ready["child"]
        desc = lineage.get("descendant") or {}
        result = {
            "supervisor": _live_process(Hs["pid"], Hs["start"]),
            "child": _live_process(child["pid"], child["start"]),
            "descendant": bool(desc and _live_process(desc["pid"], desc.get("start"))),
        }
        result["all_live"] = all(result.values())
        return result

    def _current_public(self, label: str, W: str) -> dict[str, Any]:
        agents_payload = self.socket_call(f"{label}-agent-list", "agent.list", {})
        panes_payload = self.socket_call(f"{label}-pane-list", "pane.list", {"workspace_id": W})
        tabs_payload = self.socket_call(f"{label}-tab-list", "tab.list", {"workspace_id": W})
        origin_a_payload = self.socket_call(f"{label}-origin-a-tab", "tab.get", {"tab_id": self.origins["a"].tab_id})
        origin_b_payload = self.socket_call(f"{label}-origin-b-tab", "tab.get", {"tab_id": self.origins["b"].tab_id})
        return {
            "agents": _result(agents_payload).get("agents", []),
            "panes": _result(panes_payload).get("panes", []),
            "tabs": _result(tabs_payload).get("tabs", []),
            "origin_a": _tab_from(origin_a_payload),
            "origin_b": _tab_from(origin_b_payload),
        }

    @staticmethod
    def _hp_names(agents: list[dict[str, Any]]) -> list[str]:
        return sorted(
            str(agent.get("name"))
            for agent in agents
            if re.fullmatch(r"hp-[0-9]+", str(agent.get("name") or ""))
        )

    def _wait_origin_shell(
        self, origin: Origin, label: str, marker: str
    ) -> dict[str, Any]:
        self.session_command(
            f"{label}-origin-focus",
            ["tab", "focus", origin.tab_id],
            allow_failure=False,
        )
        self.session_command(
            f"{label}-shell-text",
            ["pane", "send-text", origin.pane_id, f"echo {marker}"],
            allow_failure=False,
        )
        self.session_command(
            f"{label}-shell-enter",
            ["pane", "send-keys", origin.pane_id, "enter"],
            allow_failure=False,
        )
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        pane_text = outer_text = ""
        while deadline.remaining() > 0:
            index += 1
            _, pane_text = self.pane_read(f"{label}-shell-pane-{index:02}", origin.pane_id)
            outer = self.tmux_capture(f"{label}-shell-outer-{index:02}", allow_failure=True)
            outer_text = strip_ansi(outer.stdout)
            self.log(
                f"{label} shell marker poll={index} pane={marker in pane_text} outer={marker in outer_text}"
            )
            if marker in pane_text and marker in outer_text:
                self.save(f"{label}-shell-settled-origin.txt", pane_text)
                self.save(f"{label}-shell-settled-outer.txt", outer_text)
                return {
                    "settled": True,
                    "marker": marker,
                    "origin_pane_marker": True,
                    "outer_marker": True,
                }
            deadline.sleep(0.5)
        self.save(f"{label}-shell-timeout-origin.txt", pane_text)
        self.save(f"{label}-shell-timeout-outer.txt", outer_text)
        return {
            "settled": False,
            "marker": marker,
            "origin_pane_marker": marker in pane_text,
            "outer_marker": marker in outer_text,
        }

    def trigger_attached_exit_and_release(
        self,
        origin_a: Origin,
        origin_b: Origin,
        state1: dict[str, Any],
        lineage1: dict[str, Any],
        state2: dict[str, Any],
        lineage2: dict[str, Any],
        state3: dict[str, Any],
        lineage3: dict[str, Any],
        phase: str = "hp1-exit",
    ) -> dict[str, Any]:
        """Send pi's real Ctrl+D through attached hp-1 and observe release."""
        assert self.store_path is not None
        W, run1 = origin_a.workspace_id, state1["run"]
        P1, T1, term1 = run1["pane_id"], run1["tab_id"], run1["terminal_id"]
        Hs1, Child1 = state1["ready"]["supervisor"], state1["ready"]["child"]
        Desc1 = lineage1.get("descendant") or {}
        Hc1 = (state1.get("controller") or {}).get("process") or {}

        before_attached = self.attached_client_witness(state1, f"{phase}-before")
        before_public = self._current_public(f"{phase}-before-public", W)
        runs_before = self._runs()
        pre = {
            "attached_before": before_attached,
            "live_hp_names_before": self._hp_names(before_public["agents"]),
            "pane_present_before": any(p.get("pane_id") == P1 for p in before_public["panes"]),
            "hp2_continuity_before": self._live_continuity(state2, lineage2),
            "hp3_continuity_before": self._live_continuity(state3, lineage3),
            "run_count_before_exit": len(runs_before),
            "run_ids_before_exit": sorted(str(r["run"]["id"]) for r in runs_before if isinstance(r.get("run"), dict)),
        }
        self.save(f"{phase}-pre.json", json.dumps(pre, indent=2, default=str) + "\n")

        # Real supported terminal input: empty pi editor Ctrl+D requests normal quit.
        key_result = self.session_command(
            f"{phase}-ctrld",
            ["pane", "send-keys", origin_a.pane_id, "ctrl+d"],
            allow_failure=False,
        )
        self.log(f"{phase} sent Ctrl+D to attached hp-1 origin status={key_result.returncode}")

        deadline = Deadline(self.MAX_WAIT)
        index = 0
        settled = False
        last: dict[str, Any] = {}
        polls: list[int] = []
        while deadline.remaining() > 0:
            index += 1
            polls.append(index)
            result = self._read_json(state1["path"] / "result.json")
            controller_file = self._read_json(state1["path"] / "controller.json")
            public = self._current_public(f"{phase}-poll-{index:02}-public", W)
            agent_names = self._hp_names(public["agents"])
            pane_ids = {p.get("pane_id") for p in public["panes"]}
            live = {
                "supervisor1": _live_process(Hs1["pid"], Hs1["start"]),
                "child1": _live_process(Child1["pid"], Child1["start"]),
                "descendant1": bool(Desc1 and _live_process(Desc1["pid"], Desc1.get("start"))),
                "client1": bool(Hc1 and _live_process(Hc1["pid"], Hc1.get("start"))),
            }
            hp2 = self._live_continuity(state2, lineage2)
            hp3 = self._live_continuity(state3, lineage3)
            result_matches = bool(
                isinstance(result, dict)
                and result.get("run_id") == run1["id"]
                and result.get("drained") is True
                and (result.get("child") or {}).get("pid") == Child1["pid"]
                and (result.get("child") or {}).get("start") == Child1["start"]
            )
            last = {
                "index": index,
                "result": result,
                "result_matches_child_and_drain": result_matches,
                "controller_file_present": bool(controller_file),
                "live": live,
                "hp2_live": hp2,
                "hp3_live": hp3,
                "public_hp_names": agent_names,
                "pane1_in_public_panes": P1 in pane_ids,
                "origin_a_tab": public["origin_a"],
                "origin_b_tab": public["origin_b"],
                "tabs": public["tabs"],
            }
            self.save(
                f"{phase}-poll-{index:02}.json",
                json.dumps(last, indent=2, default=str) + "\n",
            )
            self.log(
                f"{phase} poll={index} result={result_matches} live={live} "
                f"names={agent_names} pane1={P1 in pane_ids} controller_file={bool(controller_file)} "
                f"hp2_live={hp2['all_live']} hp3_live={hp3['all_live']}"
            )
            if (
                result_matches
                and not any(live.values())
                and controller_file is None
                and agent_names == ["hp-2", "hp-3"]
                and P1 not in pane_ids
                and hp2["all_live"]
                and hp3["all_live"]
            ):
                settled = True
                break
            deadline.sleep(0.5)

        shell_marker = f"HpNoReuseShell{self.run_id.upper()}Z"
        shell = self._wait_origin_shell(origin_a, f"{phase}-returned-shell", shell_marker) if settled else {
            "settled": False,
            "reason": "hp-1 release not settled; did not probe origin shell",
        }
        optional_pane1 = self._socket_optional(
            f"{phase}-public-pane1-absent", "pane.get", {"pane_id": P1}
        )
        optional_agent1 = self._socket_optional(
            f"{phase}-public-agent1-absent", "agent.get", {"target": P1}
        )
        post = self._current_public(f"{phase}-post-public", W)
        summary = {
            "settled": settled,
            "poll_indices": polls,
            "last": last,
            "before": pre,
            "after_shell_ready": shell,
            "pane1_get": optional_pane1,
            "agent1_get": optional_agent1,
            "live_hp_names_after": self._hp_names(post["agents"]),
            "pane1_in_public_after": any(p.get("pane_id") == P1 for p in post["panes"]),
            "old_backing_tab_present_after": any(t.get("tab_id") == T1 for t in post["tabs"]),
        }
        self.save(f"{phase}-release.json", json.dumps(summary, indent=2, default=str) + "\n")
        return summary

    def capture_no_reuse_final(
        self,
        origin_a: Origin,
        origin_b: Origin,
        states: dict[str, dict[str, Any]],
        lineages: dict[str, dict[str, Any]],
        expected: dict[str, str],
        release: dict[str, Any],
    ) -> dict[str, Any]:
        W = origin_a.workspace_id
        label = "final-name-no-reuse"
        agents = _result(self.socket_call(f"{label}-agent-list", "agent.list", {})).get("agents", [])
        tabs = _result(self.socket_call(f"{label}-tab-list", "tab.list", {"workspace_id": W})).get("tabs", [])
        panes = _result(self.socket_call(f"{label}-pane-list", "pane.list", {"workspace_id": W})).get("panes", [])
        snapshot = _snapshot_from(self.socket_call(f"{label}-snapshot", "session.snapshot", {}))
        workspace = _result(self.socket_call(f"{label}-workspace-get", "workspace.get", {"workspace_id": W})).get("workspace")
        summary: dict[str, Any] = {
            "workspace_id": W,
            "agent_list": agents,
            "tabs": tabs,
            "panes": panes,
            "snapshot": snapshot,
            "workspace": workspace,
            "origins": {},
            "runs": {},
            "release": release,
        }
        for tag, origin in (("a", origin_a), ("b", origin_b)):
            summary["origins"][tag] = {
                "tab_id": origin.tab_id,
                "pane_id": origin.pane_id,
                "terminal_id": origin.terminal_id,
                "label": origin.label,
                "tab": _tab_from(
                    _json_envelope(
                        self.session_command(
                            f"{label}-origin-{tag}-tab",
                            ["tab", "get", origin.tab_id],
                            allow_failure=False,
                        ).stdout
                    )
                ),
                "pane": _pane_from(
                    _json_envelope(
                        self.session_command(
                            f"{label}-origin-{tag}-pane",
                            ["pane", "get", origin.pane_id],
                            allow_failure=False,
                        ).stdout
                    )
                ),
            }
        for key, origin in (("b2", origin_b), ("b3", origin_b), ("a4", origin_a)):
            state = states[key]
            run = state["run"]
            P, T = run["pane_id"], run["tab_id"]
            agent_get = _result(
                self.socket_call(f"{label}-{key}-agent-get", "agent.get", {"target": P})
            ).get("agent")
            pane = _pane_from(
                self.socket_call(f"{label}-{key}-pane-get", "pane.get", {"pane_id": P})
            )
            tab = _tab_from(
                self.socket_call(f"{label}-{key}-tab-get", "tab.get", {"tab_id": T})
            )
            process_info = self._process_info(f"{label}-{key}-process", P)
            read_response, text = self.pane_read(f"{label}-{key}-pane-text", P)
            lineage = lineages[key]
            live = self._live_continuity(state, lineage)
            controller = state.get("controller") or {}
            Hc = controller.get("process") or {}
            summary["runs"][key] = {
                "expected_name": expected[key],
                "run_id": run["id"],
                "origin_tab_id": run["origin_tab_id"],
                "pane_id": P,
                "tab_id": T,
                "terminal_id": run.get("terminal_id"),
                "agent_get": agent_get,
                "pane": pane,
                "backing_tab": tab,
                "process_info": process_info,
                "pane_text": text,
                "pane_read": read_response,
                "native_ui": self._native_ui(text),
                "live": live,
                "all_live": live["all_live"],
                "controller_pane_id": controller.get("pane_id"),
                "controller_terminal_id": controller.get("terminal_id"),
                "controller_process_live": bool(
                    Hc.get("pid")
                    and Hc.get("start")
                    and _live_process(Hc["pid"], Hc.get("start"))
                ),
                "expected_controller_origin": {
                    "pane_id": origin.pane_id,
                    "terminal_id": origin.terminal_id,
                },
                "expected_backing_label": expected_backing_label(origin.label),
                "expected_origin_tab_id": origin.tab_id,
                "expected_workspace_id": W,
            }
        self.save(
            "name-no-reuse-final.json",
            json.dumps(summary, indent=2, default=str) + "\n",
        )
        self.log("final NAME-NO-REUSE aggregate capture frozen")
        return summary

    def evaluate_no_reuse(
        self,
        origin_a: Origin,
        origin_b: Origin,
        fresh: dict[str, Any],
        origins_summary: dict[str, Any],
        states: dict[str, dict[str, Any]],
        lineages: dict[str, dict[str, Any]],
        maps: dict[str, dict[str, Any]],
        detach_result: dict[str, Any],
        release: dict[str, Any],
        final: dict[str, Any],
        expected: dict[str, str],
        continuity: dict[str, Any],
    ) -> dict[str, Any]:
        W = origin_a.workspace_id
        stage1 = {
            "private_store_absent": fresh.get("store_absent"),
            "no_live_hp_names_before": not fresh.get("live_hp_agents"),
            "fresh_agent_count": fresh.get("agent_list_count"),
            "candidate": self.hp_bin,
            "git_head": json.loads(
                (self.out / "name-no-reuse-source-identity.json").read_text(encoding="utf-8")
            ).get("git_head"),
        }
        stage1["matched"] = bool(stage1["private_store_absent"] and stage1["no_live_hp_names_before"])
        oa, ob = origins_summary["origin_a"], origins_summary["origin_b"]
        stage2 = {
            "distinct_origin_tab_ids": oa["tab_id"] != ob["tab_id"],
            "both_same_workspace": oa["tab"]["workspace_id"] == W and ob["tab"]["workspace_id"] == W,
            "distinct_origin_labels": oa["label"] != ob["label"],
            "labels_exact": oa["tab"]["label"] == origin_a.label and ob["tab"]["label"] == origin_b.label,
            "distinct_panes": oa["pane_id"] != ob["pane_id"],
            "distinct_terminals": oa["terminal_id"] != ob["terminal_id"],
            "origin_a_nvim_terminal_mode": "t" in str((oa.get("callback") or {}).get("mode", "")),
            "origin_b_nvim_terminal_mode": "t" in str((ob.get("callback") or {}).get("mode", "")),
            "distinct_nvim_processes": (
                (oa.get("callback") or {}).get("nvim_pid") != (ob.get("callback") or {}).get("nvim_pid")
                and bool((oa.get("callback") or {}).get("nvim_pid"))
                and bool((ob.get("callback") or {}).get("nvim_pid"))
            ),
            "distinct_terminal_jobs": (
                (oa.get("callback") or {}).get("job_pid") != (ob.get("callback") or {}).get("job_pid")
                and bool((oa.get("callback") or {}).get("job_pid"))
                and bool((ob.get("callback") or {}).get("job_pid"))
            ),
        }
        stage2["matched"] = all(stage2.values())

        run_ids = [states[key]["run"]["id"] for key in ("a1", "b2", "b3")]
        Hs_ids = {
            key: (states[key]["ready"]["supervisor"]["pid"], states[key]["ready"]["supervisor"]["start"])
            for key in ("a1", "b2", "b3")
        }
        Child_ids = {
            key: (states[key]["ready"]["child"]["pid"], states[key]["ready"]["child"]["start"])
            for key in ("a1", "b2", "b3")
        }
        Desc_ids = {
            key: ((lineages[key].get("descendant") or {}).get("pid"), (lineages[key].get("descendant") or {}).get("start"))
            for key in ("a1", "b2", "b3")
        }
        attached_before = release.get("before", {}).get("attached_before", {})
        stage2_launch = {
            "three_distinct_run_ids": len(set(run_ids)) == 3,
            "three_distinct_supervisors": len(set(Hs_ids.values())) == 3,
            "three_distinct_children": len(set(Child_ids.values())) == 3,
            "three_distinct_descendants": len(set(Desc_ids.values())) == 3,
            "a1_origin_correct": states["a1"]["run"]["origin_tab_id"] == origin_a.tab_id,
            "b2_origin_correct": states["b2"]["run"]["origin_tab_id"] == origin_b.tab_id,
            "b3_origin_correct": states["b3"]["run"]["origin_tab_id"] == origin_b.tab_id,
            "a1_attached_after_launch": bool(
                continuity.get("a1_attached_after_launch", {}).get("client_live")
                and continuity.get("a1_attached_after_launch", {}).get("controller_registered")
            ),
            "a1_attached_after_b2": bool(
                continuity.get("a1_attached_after_b2", {}).get("client_live")
                and continuity.get("a1_attached_after_b2", {}).get("controller_registered")
            ),
            "a1_attached_after_b2_detach": bool(
                continuity.get("a1_attached_after_b2_detach", {}).get("client_live")
                and continuity.get("a1_attached_after_b2_detach", {}).get("controller_registered")
            ),
            "a1_attached_before_exit": bool(
                attached_before.get("client_live") and attached_before.get("controller_registered")
            ),
            "a1_live_before_exit": bool(continuity.get("a1_before_exit", {}).get("all_live")),
            "b2_live_before_exit": bool(continuity.get("b2_before_exit", {}).get("all_live")),
            "b3_live_before_exit": bool(continuity.get("b3_before_exit", {}).get("all_live")),
        }
        for key in ("a1", "b2", "b3"):
            # Use the launch-time lineage artifact, not a later liveness probe:
            # hp-1's descendant intentionally exits later in Stage 3.
            desc = lineages[key].get("descendant") or {}
            stage2_launch[f"{key}_live_descendant_at_launch"] = bool(
                desc
                and desc.get("pid")
                and desc.get("start")
                and lineages[key].get("live_tsx_node_candidates")
            )

        per_run: dict[str, Any] = {}
        for key in ("a1", "b2", "b3"):
            mapping = maps[key]
            match = mapping.get("match") or {}
            per_run[key] = {
                "settled": mapping.get("settled"),
                "expected_name": expected[key],
                "matched": bool(mapping.get("settled") and match.get("matched")),
            }
        stage2["launch_evidence"] = stage2_launch
        stage2["per_run_mapping"] = per_run
        stage2["matched"] = bool(
            stage2["matched"]
            and all(stage2_launch.values())
            and all(v["matched"] for v in per_run.values())
        )

        # Stage 3: actual exit and public release while hp-2/hp-3 survive.
        last = release.get("last") or {}
        active_after = self._hp_names(final.get("agent_list", []))
        stage3 = {
            "exit_settled": bool(release.get("settled")),
            "result_matches_child_and_drain": bool(last.get("result_matches_child_and_drain")),
            "original_hp1_processes_absent": bool(
                last.get("live")
                and not any(last["live"].values())
            ),
            "controller_file_released": last.get("controller_file_present") is False,
            "public_hp1_absent": "hp-1" not in active_after,
            "public_hp1_pane_absent": not bool(release.get("pane1_in_public_after")),
            "hp2_survives_release": bool(last.get("hp2_live", {}).get("all_live")),
            "hp3_survives_release": bool(last.get("hp3_live", {}).get("all_live")),
            "origin_shell_returned": bool(release.get("after_shell_ready", {}).get("settled")),
            "public_live_hp_names_after_exit": release.get("live_hp_names_after"),
            "public_pane1_get_failed": release.get("pane1_get", {}).get("ok") is False,
            "public_agent1_get_failed": release.get("agent1_get", {}).get("ok") is False,
        }
        stage3["matched"] = bool(
            stage3["exit_settled"]
            and stage3["result_matches_child_and_drain"]
            and stage3["original_hp1_processes_absent"]
            and stage3["controller_file_released"]
            and stage3["public_hp1_absent"]
            and stage3["public_hp1_pane_absent"]
            and stage3["hp2_survives_release"]
            and stage3["hp3_survives_release"]
            and stage3["origin_shell_returned"]
            and stage3["public_live_hp_names_after_exit"] == ["hp-2", "hp-3"]
        )

        # Stage 4: next sequential launch admitted with no intervening allocation.
        stage4 = {
            "new_run_a4_established": bool(
                states["a4"]["run"]["id"] not in {"a1", "b2", "b3"}
                and states["a4"]["run"]["origin_tab_id"] == origin_a.tab_id
            ),
            "a4_actual_new_processes_distinct": bool(
                len({states[k]["ready"]["child"]["pid"] for k in ("a1", "b2", "b3", "a4")}) == 4
                and len({(states[k]["ready"]["child"]["pid"], states[k]["ready"]["child"]["start"]) for k in ("a1", "b2", "b3", "a4")}) == 4
            ),
            "a4_distinct_run_pane_terminal": bool(
                len({states[k]["run"]["id"] for k in ("a1", "b2", "b3", "a4")}) == 4
                and len({states[k]["run"]["pane_id"] for k in ("a1", "b2", "b3", "a4")}) == 4
                and len({states[k]["run"].get("terminal_id") for k in ("a1", "b2", "b3", "a4")}) == 4
            ),
            "no_intervening_run_before_a4": bool(
                release.get("before", {}).get("run_count_before_exit") == 3
                and len(self._runs()) == 4
            ),
            "a4_live_original_lineage": bool(self._live_continuity(states["a4"], lineages["a4"]).get("all_live")),
        }
        stage4["matched"] = all(stage4.values())

        # Stage 5: settled fresh public/process/UI mapping.
        final_agents = final.get("agent_list", [])
        hp_named = self._hp_names(final_agents)
        final_tabs = final.get("tabs", [])
        final_panes = final.get("panes", [])
        runs_final = final["runs"]
        stage5_checks: dict[str, Any] = {
            "exact_three_live_hp_names": hp_named == ["hp-2", "hp-3", "hp-4"],
            "observed_hp_names": hp_named,
            "origin_a_label_preserved": final["origins"]["a"]["tab"].get("label") == origin_a.label,
            "origin_b_label_preserved": final["origins"]["b"]["tab"].get("label") == origin_b.label,
            "old_hp1_pane_absent_final": all(p.get("pane_id") != states["a1"]["run"]["pane_id"] for p in final_panes),
            "old_hp1_name_absent_final": "hp-1" not in hp_named,
        }
        for key, origin in (("b2", origin_b), ("b3", origin_b), ("a4", origin_a)):
            item = runs_final[key]
            expected_name = expected[key]
            agent_get = item.get("agent_get") if isinstance(item.get("agent_get"), dict) else {}
            list_entry = next((a for a in final_agents if isinstance(a, dict) and a.get("pane_id") == item["pane_id"]), None)
            tab_entry = next((t for t in final_tabs if t.get("tab_id") == item["tab_id"]), None)
            pane_entries = [p for p in final_panes if p.get("tab_id") == item["tab_id"]]
            stage5_checks[f"{key}_agent_list_name"] = bool(list_entry and list_entry.get("name") == expected_name)
            stage5_checks[f"{key}_agent_get_name"] = agent_get.get("name") == expected_name
            stage5_checks[f"{key}_agent_identity"] = bool(
                list_entry
                and agent_get
                and agent_get.get("pane_id") == item["pane_id"]
                and agent_get.get("terminal_id") == item["terminal_id"]
                and agent_get.get("tab_id") == item["tab_id"]
                and agent_get.get("workspace_id") == W
                and list_entry.get("pane_id") == item["pane_id"]
                and list_entry.get("terminal_id") == item["terminal_id"]
                and list_entry.get("tab_id") == item["tab_id"]
                and list_entry.get("workspace_id") == W
            )
            stage5_checks[f"{key}_pane_label"] = item["pane"].get("label") == expected_name
            stage5_checks[f"{key}_pane_identity"] = bool(
                item["pane"].get("pane_id") == item["pane_id"]
                and item["pane"].get("terminal_id") == item["terminal_id"]
                and item["pane"].get("workspace_id") == W
                and item["pane"].get("tab_id") == item["tab_id"]
            )
            stage5_checks[f"{key}_backing_tab_label"] = bool(
                item["backing_tab"].get("label") == expected_backing_label(origin.label)
                and item["backing_tab"].get("tab_id") == item["tab_id"]
                and item["backing_tab"].get("workspace_id") == W
            )
            stage5_checks[f"{key}_tab_list_label"] = bool(
                tab_entry and tab_entry.get("label") == expected_backing_label(origin.label)
            )
            stage5_checks[f"{key}_pane_in_tab"] = any(
                p.get("pane_id") == item["pane_id"] and p.get("terminal_id") == item["terminal_id"]
                for p in pane_entries
            )
            stage5_checks[f"{key}_process_supervisor"] = (
                item["process_info"].get("shell_pid") == states[key]["ready"]["supervisor"]["pid"]
            )
            stage5_checks[f"{key}_native_ui"] = bool(item.get("native_ui"))
            stage5_checks[f"{key}_all_live"] = bool(item.get("all_live"))
            if key in ("b3", "a4"):
                stage5_checks[f"{key}_controller_host_origin"] = bool(
                    item.get("controller_pane_id") == item["expected_controller_origin"]["pane_id"]
                    and item.get("controller_terminal_id") == item["expected_controller_origin"]["terminal_id"]
                    and item.get("controller_process_live")
                    and item.get("origin_tab_id") == origin.tab_id
                    and item.get("expected_workspace_id") == W
                )
        stage5_checks["a4_distinct_from_prior_runs"] = bool(
            runs_final["a4"]["run_id"] not in {states[k]["run"]["id"] for k in ("a1", "b2", "b3")}
            and runs_final["a4"]["pane_id"] not in {states[k]["run"]["pane_id"] for k in ("a1", "b2", "b3")}
            and runs_final["a4"]["terminal_id"] not in {states[k]["run"].get("terminal_id") for k in ("a1", "b2", "b3")}
        )
        stage5 = {"checks": stage5_checks}
        stage5["matched"] = all(
            v for k, v in stage5_checks.items() if k != "observed_hp_names"
        )
        observations = {
            "stages": {
                "Stage 1": stage1,
                "Stage 2": stage2,
                "Stage 3": stage3,
                "Stage 4": stage4,
                "Stage 5": stage5,
            },
            "all_preconditions_matched": bool(
                stage1["matched"] and stage2["matched"] and stage3["matched"] and stage4["matched"]
            ),
            "all_outcomes_matched": bool(stage5["matched"]),
        }
        observations["all_stages_matched"] = bool(
            observations["all_preconditions_matched"] and observations["all_outcomes_matched"]
        )
        self.save(
            "name-no-reuse-outcome-observations.json",
            json.dumps(observations, indent=2, default=str) + "\n",
        )
        return observations
