"""PICK-STALE support: selected A exits in real picker; stale confirmation rejects."""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path
from typing import Any

from tests.hp.launch_repeat_support import LaunchRepeatRuntime
from tests.hp.pick_cancel_support import PickCancelRuntimeMixin
from tests.hp.place_a_support import Deadline, SetupError, _live_process, _result, strip_ansi


class PickStaleRuntimeMixin(PickCancelRuntimeMixin):
    def _init_pick_stale(self) -> None:
        self._init_pick_cancel()
        # Reuse the existing private B-update trigger path as the test-only A exit
        # trigger.  The PICK-STALE fixture watches it for A only; B never updates.
        self.fixture_pi.write_text(self._stale_fixture_source(), encoding="utf-8")
        self.fixture_pi.chmod(0o755)
        self.fixture_source = self.fixture_pi.read_text(encoding="utf-8")

    def _stale_fixture_source(self) -> str:
        return (
            "#!/usr/bin/python3\n"
            "import json, os, pathlib, select, sys, time\n"
            "pid = os.getpid()\n"
            "tail = pathlib.Path(f'/proc/{pid}/stat').read_text().split(') ', 1)[1].split()\n"
            "start = tail[19]\n"
            "role_arg = next((a for a in sys.argv[1:] if 'pick-alpha-' in a or 'pick-beta-' in a), '')\n"
            "role = 'A' if 'pick-alpha-' in role_arg else 'B' if 'pick-beta-' in role_arg else 'UNKNOWN'\n"
            "token = pathlib.Path(os.environ['CLIPI_FIXTURE_TOKEN_FILE']).read_text().strip()\n"
            "record_dir = pathlib.Path(os.environ['CLIPI_FIXTURE_RECORD_DIR'])\n"
            "record_path = record_dir / f'record-{pid}.json'\n"
            "trigger_path = pathlib.Path(os.environ['PICK_MULTI_TRIGGER_FILE'])\n"
            "marker = f'PICKMULTA{token.upper()}Z' if role == 'A' else f'PICKMULTIB{token.upper()}Z'\n"
            "color = '32' if role == 'A' else '34'\n"
            "state = {'role': role, 'pid': pid, 'start': start, 'argv': sys.argv, 'cwd': os.getcwd(),\n"
            "         'stdin_isatty': os.isatty(0), 'stdout_isatty': os.isatty(1),\n"
            "         'stderr_isatty': os.isatty(2), 'marker': marker,\n"
            "         'input_count': 0, 'exit_trigger_seen': False, 'exit_time': None, 'echoes': []}\n"
            "def publish():\n"
            "    tmp = record_dir / f'.record-{pid}'\n"
            "    with open(tmp, 'w', encoding='utf-8') as f:\n"
            "        f.write(json.dumps(state) + '\\n')\n"
            "    os.chmod(tmp, 0o600)\n"
            "    os.replace(tmp, record_path)\n"
            "publish()\n"
            "print(f'\\x1b[1;{color}m{marker}\\x1b[0m', flush=True)\n"
            "while True:\n"
            "    if role == 'A' and not state['exit_trigger_seen'] and trigger_path.exists():\n"
            "        state['exit_trigger_seen'] = True\n"
            "        state['exit_time'] = time.time()\n"
            "        publish()\n"
            "        break\n"
            "    ready, _, _ = select.select([sys.stdin], [], [], 0.1)\n"
            "    if ready:\n"
            "        line = sys.stdin.readline()\n"
            "        if not line:\n"
            "            break\n"
            "        value = line.rstrip('\\r\\n')\n"
            "        if value:\n"
            "            state['input_count'] += 1\n"
            "            echo = f'PICKSTALE_ECHO:{token}:{role}:{value}'\n"
            "            state['echoes'].append(echo)\n"
            "            publish()\n"
            "            print(echo, flush=True)\n"
        )

    def _write_pick_stale_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "pick_stale_support.py",
            self.repo / "tests" / "hp" / "test_pick_stale.py",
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
            "pick-stale-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "pick_stale_files_sha256": extra,
                    "scenario": "PICK-STALE",
                },
                indent=2,
            )
            + "\n",
        )

    def pre_exit_browser_check(self, label: str, origin, state_a, state_b, sub_start_seq: int) -> dict[str, Any]:
        """Confirm B/inputs/controllers/focus stay clean while A preview is selected."""
        records = self.read_fixture_records()
        rec_a = next(r for r in records if r.get("role") == "A")
        rec_b = next(r for r in records if r.get("role") == "B")
        info = {
            "A_live": _live_process(state_a["ready"]["child"]["pid"], state_a["ready"]["child"]["start"]),
            "B_live": _live_process(state_b["ready"]["child"]["pid"], state_b["ready"]["child"]["start"])
            and _live_process(state_b["ready"]["supervisor"]["pid"], state_b["ready"]["supervisor"]["start"]),
            "A_controller_absent": self._read_json(state_a["path"] / "controller.json") is None,
            "B_controller_absent": self._read_json(state_b["path"] / "controller.json") is None,
            "A_input_count": rec_a.get("input_count"),
            "B_input_count": rec_b.get("input_count"),
            "control_procs": self.scan_control_procs(),
            "exit_trigger_absent_before": not self.pick_trigger.exists(),
        }
        info["matched"] = bool(
            info["A_live"] and info["B_live"] and info["A_controller_absent"]
            and info["B_controller_absent"] and info["A_input_count"] == 0
            and info["B_input_count"] == 0 and not info["control_procs"]
            and info["exit_trigger_absent_before"]
        )
        self.save(f"{label}-pre-exit-browse.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def trigger_A_exit(self, label: str, state_a: dict[str, Any]) -> dict[str, Any]:
        child = state_a["ready"]["child"]
        self.pick_trigger.write_text("exit\n", encoding="utf-8")
        self.save("stage3-trigger-written.txt", "private fixture exit trigger written\n")
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last: dict[str, Any] = {}
        while deadline.remaining() > 0:
            index += 1
            rec = self.fixture_record_for("A")
            result = self._read_json(state_a["path"] / "result.json")
            live = _live_process(child["pid"], child["start"])
            result_matches = bool(
                isinstance(result, dict)
                and result.get("run_id") == state_a["run"]["id"]
                and result.get("drained") is True
                and (result.get("child") or {}).get("pid") == child["pid"]
                and (result.get("child") or {}).get("start") == child["start"]
            )
            last = {
                "index": index,
                "fixture": rec,
                "fixture_exit_trigger_seen": rec.get("exit_trigger_seen") is True,
                "A_child_live": live,
                "result": result,
                "result_matches_run_child_drained": result_matches,
            }
            self.save(f"{label}-poll-{index:02}.json", json.dumps(last, indent=2, default=str) + "\n")
            if last["fixture_exit_trigger_seen"] and not live and result_matches:
                break
            deadline.sleep(0.25)
        else:
            raise SetupError(f"{label}: original A did not exit/result with matching identity: {json.dumps(last, default=str)}")
        # The real picker must still be open with the retained A candidate; no Enter yet.
        text, _ = self.wait_origin_text_predicate(
            f"{label}-picker-still-open",
            lambda t: "hp: select an original live run" in t and "hp-1" in t,
            "picker retained A after A exit",
        )
        info = {
            **last,
            "picker_still_open": "hp: select an original live run" in text,
            "retained_A_row": "hp-1" in text,
            "no_enter_sent": True,
        }
        self.save(f"{label}-after-exit.json", json.dumps({k: v for k, v in info.items() if k != "fixture"}, indent=2, default=str) + "\n")
        return info

    def confirm_stale_and_observe_error(self, origin) -> dict[str, Any]:
        self.picker_key(origin, "enter", "stage4-confirm-stale-A")
        text, _ = self.wait_origin_text_predicate(
            "stage4-stale-diagnostic",
            lambda t: "unavailable" in t.lower() and "hp-1" in t,
            "stale A unavailable diagnostic",
        )
        # The next shell command's $? records hp's own exit status.  Sending this
        # after the diagnostic proves a usable prompt and captures the exact status.
        status_cmd = "printf 'HPPICKSTALE_STATUS=%s\\n' \"$?\""
        self.submit_line(origin, status_cmd, "stage4-status-input")
        status_text, _ = self.wait_origin_text_predicate(
            "stage4-status-and-shell",
            lambda t: "HPPICKSTALE_STATUS=" in t,
            "usable shell and exact hp exit status after stale selection",
        )
        import re
        match = re.search(r"HPPICKSTALE_STATUS=(\d+)", status_text)
        status = int(match.group(1)) if match else None
        info = {
            "diagnostic_text": text,
            "diagnostic_mentions_unavailable": "unavailable" in text.lower(),
            "status_command": status_cmd,
            "status_text": status_text,
            "exit_status": status,
            "nonzero": status is not None and status != 0,
            "usable_shell": status is not None,
            "picker_closed": "hp: select an original live run" not in status_text,
        }
        info["matched"] = bool(
            info["diagnostic_mentions_unavailable"] and info["nonzero"]
            and info["usable_shell"] and info["picker_closed"]
        )
        self.save("stage4-stale-selection.json", json.dumps(info, indent=2, default=str) + "\n")
        return info

    def post_stale_observation(
        self,
        label: str,
        origin,
        state_a: dict[str, Any],
        state_b: dict[str, Any],
        baseline: dict[str, Any],
        sub_start_seq: int,
    ) -> dict[str, Any]:
        records = self.read_fixture_records()
        rec_a = next((r for r in records if r.get("role") == "A"), {})
        rec_b = next((r for r in records if r.get("role") == "B"), {})
        pa, pb = state_a["run"]["pane_id"], state_b["run"]["pane_id"]
        snap = self.snapshot_public(f"{label}-snapshot")
        agents = _result(self.socket_call(f"{label}-agent-list", "agent.list", {})).get("agents", [])
        entries = self.subscription.entries() if self.subscription else []
        violations = []
        for entry in entries:
            if entry["seq"] <= sub_start_seq:
                continue
            if entry["payload"].get("event") in {"workspace_focused", "tab_focused", "pane_focused"}:
                event = entry["payload"].get("event")
                data = entry["payload"].get("data", {})
                if event == "workspace_focused":
                    wrong = data.get("workspace_id") != origin.workspace_id
                elif event == "tab_focused":
                    wrong = data.get("tab_id") != origin.tab_id or data.get("workspace_id") != origin.workspace_id
                else:
                    wrong = data.get("pane_id") != origin.pane_id or data.get("workspace_id") != origin.workspace_id
                if wrong:
                    violations.append({"seq": entry["seq"], "payload": entry["payload"]})
        controls = self.scan_control_procs()
        result_a = self._read_json(state_a["path"] / "result.json")
        association = {}
        for role, state, rec in (("A", state_a, rec_a), ("B", state_b, rec_b)):
            run_doc = self._read_json(state["path"] / "run.json") or {}
            ready = self._read_json(state["path"] / "ready.json") or {}
            association[role] = {
                "run_id_same": run_doc.get("id") == state["run"]["id"],
                "name_same": run_doc.get("name") == state["run"]["name"],
                "pane_same": run_doc.get("pane_id") == state["run"]["pane_id"],
                "tab_same": run_doc.get("tab_id") == state["run"]["tab_id"],
                "terminal_same": run_doc.get("terminal_id") == state["run"]["terminal_id"],
                "origin_tab_same": run_doc.get("origin_tab_id") == origin.tab_id,
                "ready_child_same": ready.get("child") == state["ready"]["child"],
                "ready_supervisor_same": ready.get("supervisor") == state["ready"]["supervisor"],
                "controller_absent": self._read_json(state["path"] / "controller.json") is None,
                "no_withdrawn": not (state["path"] / "withdrawn.json").exists(),
                "fixture_live": _live_process(rec.get("pid"), rec.get("start")),
                "fixture_input_count": rec.get("input_count"),
            }
        _, marker_b_text = self.pane_read(f"{label}-backing-B-screen", pb, fmt="text")
        result_matches = bool(
            isinstance(result_a, dict)
            and result_a.get("run_id") == state_a["run"]["id"]
            and result_a.get("drained") is True
            and (result_a.get("child") or {}).get("pid") == state_a["ready"]["child"]["pid"]
            and (result_a.get("child") or {}).get("start") == state_a["ready"]["child"]["start"]
        )
        info = {
            "A_result_matches_run_child_drained": result_matches,
            "A_original_child_dead": not _live_process(state_a["ready"]["child"]["pid"], state_a["ready"]["child"]["start"]),
            "A_supervisor_live": _live_process(state_a["ready"]["supervisor"]["pid"], state_a["ready"]["supervisor"]["start"]),
            "B_child_live": _live_process(state_b["ready"]["child"]["pid"], state_b["ready"]["child"]["start"]),
            "B_supervisor_live": _live_process(state_b["ready"]["supervisor"]["pid"], state_b["ready"]["supervisor"]["start"]),
            "B_result_absent": not (state_b["path"] / "result.json").exists(),
            "B_withdrawn_absent": not (state_b["path"] / "withdrawn.json").exists(),
            "association": association,
            "A_exit_trigger_seen": rec_a.get("exit_trigger_seen") is True,
            "B_exit_trigger_seen_absent": rec_b.get("exit_trigger_seen") is not True,
            "agents": agents,
            "agent_panes_subset_A_B": all(a.get("pane_id") in {pa, pb} for a in agents),
            "B_agent_present": any(a.get("pane_id") == pb for a in agents),
            "control_procs": controls,
            "no_terminal_session_control": len(controls) == 0,
            "layout_A_same": self.pane_layout_rect(f"{label}-layout-A", pa) == baseline["layout_A"],
            "layout_B_same": self.pane_layout_rect(f"{label}-layout-B", pb) == baseline["layout_B"],
            "focus_violations": violations,
            "focus_origin": [snap.get("focused_workspace_id"), snap.get("focused_tab_id"), snap.get("focused_pane_id")]
            == [origin.workspace_id, origin.tab_id, origin.pane_id],
            "run_dirs": [path.name for path in self._run_dirs()],
            "startup_records": [path.name for path in self.startup_files()],
            "counter_same": self._read_json(self.store_path / "counter.json") == baseline["counter"],
            "backing_B_marker_present": self.beta_marker in marker_b_text,
            "B_update_absent": self.beta_update not in marker_b_text,
            "pick_trigger_was_used_for_A_only": self.pick_trigger.exists(),
        }
        association_ok = all(
            association[role][key]
            for role in ("A", "B")
            for key in (
                "run_id_same", "name_same", "pane_same", "tab_same", "terminal_same",
                "origin_tab_same", "ready_child_same", "ready_supervisor_same",
                "controller_absent", "no_withdrawn",
            )
        )
        info["association_preserved"] = association_ok
        info["matched"] = bool(
            result_matches and info["A_original_child_dead"]
            and info["B_child_live"] and info["B_supervisor_live"]
            and info["B_result_absent"] and info["B_withdrawn_absent"]
            and association_ok and info["A_exit_trigger_seen"]
            and info["B_exit_trigger_seen_absent"]
            and info["agent_panes_subset_A_B"] and info["B_agent_present"]
            and info["no_terminal_session_control"]
            and info["layout_A_same"] and info["layout_B_same"]
            and not violations and info["focus_origin"]
            and len(info["run_dirs"]) == 2 and len(info["startup_records"]) == 2
            and info["counter_same"]
            and info["backing_B_marker_present"] and info["B_update_absent"]
            and association["A"]["fixture_input_count"] == 0
            and association["B"]["fixture_input_count"] == 0
            and not association["A"]["fixture_live"]
            and association["B"]["fixture_live"]
        )
        self.save(f"{label}-post-stale.json", json.dumps(info, indent=2, default=str) + "\n")
        return info


class PickStaleRuntimeBase(PickStaleRuntimeMixin, LaunchRepeatRuntime):
    pass
