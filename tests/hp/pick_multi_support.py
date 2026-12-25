"""PICK-MULTI support: real fzf filtering, selective refreshed previews, same-run attach."""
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

from tests.hp.cli_pi_support import CliPiRuntimeMixin
from tests.hp.launch_repeat_support import LaunchRepeatRuntime
from tests.hp.place_a_support import (
    Deadline,
    SetupError,
    _json_envelope,
    _live_process,
    _pane_from,
    _proc_cmdline,
    _result,
    _sgr_style,
    _snapshot_from,
    strip_ansi,
)


class PickMultiRuntimeMixin(CliPiRuntimeMixin):
    def _init_pick_multi(self) -> None:
        self._init_cli_pi()
        self.pick_trigger = self.private / "b-update-trigger"
        self.pick_fzf_probe = self.private / "caller-fzf-resolution.txt"
        self.pick_caller_path = str(self.caller_bin) + ":" + self.minimal_path
        self.alpha_arg = f"pick-alpha-{self.token}"
        self.beta_arg = f"pick-beta-{self.token}"
        self.alpha_marker = f"PICKMULTA{self.token.upper()}Z"
        self.beta_marker = f"PICKMULTIB{self.token.upper()}Z"
        self.beta_update = f"PICKMULTIBUPD{self.token.upper()}Z"
        self.echo_prefix = f"PICKMULTI_ECHO:{self.token}"
        self.fixture_pi.write_text(self._pick_fixture_source(), encoding="utf-8")
        self.fixture_pi.chmod(0o755)
        self.fixture_source = self.fixture_pi.read_text(encoding="utf-8")
        self.argsv = []
        self.current_role_arg: str | None = None

    def _pick_fixture_source(self) -> str:
        # The fixture is the real external pi resolved by hp. It emits styled
        # visible screen tokens and, for B only, watches a private one-shot
        # trigger outside the PTY to emit an autonomous later visible line.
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
            "update_marker = f'PICKMULTIBUPD{token.upper()}Z'\n"
            "color = '32' if role == 'A' else '34'\n"
            "state = {'role': role, 'pid': pid, 'start': start, 'argv': sys.argv, 'cwd': os.getcwd(),\n"
            "         'stdin_isatty': os.isatty(0), 'stdout_isatty': os.isatty(1),\n"
            "         'stderr_isatty': os.isatty(2), 'marker': marker, 'update_marker': update_marker,\n"
            "         'input_count': 0, 'trigger_seen': False, 'update_emitted': False,\n"
            "         'update_time': None, 'echoes': []}\n"
            "def publish():\n"
            "    tmp = record_dir / f'.record-{pid}'\n"
            "    with open(tmp, 'w', encoding='utf-8') as f:\n"
            "        f.write(json.dumps(state) + '\\n')\n"
            "    os.chmod(tmp, 0o600)\n"
            "    os.replace(tmp, record_path)\n"
            "publish()\n"
            "print(f'\\x1b[1;{color}m{marker}\\x1b[0m', flush=True)\n"
            "published_update = False\n"
            "while True:\n"
            "    ready, _, _ = select.select([sys.stdin], [], [], 0.1)\n"
            "    if ready:\n"
            "        line = sys.stdin.readline()\n"
            "        if not line:\n"
            "            break\n"
            "        value = line.rstrip('\\r\\n')\n"
            "        if value:\n"
            "            state['input_count'] += 1\n"
            "            echo = f'PICKMULTI_ECHO:{token}:{role}:{value}'\n"
            "            state['echoes'].append(echo)\n"
            "            publish()\n"
            "            print(echo, flush=True)\n"
            "    if role == 'B' and not state['update_emitted'] and trigger_path.exists():\n"
            "        state['trigger_seen'] = True\n"
            "        state['update_emitted'] = True\n"
            "        state['update_time'] = time.time()\n"
            "        publish()\n"
            "        print(f'\\x1b[1;35m{update_marker}\\x1b[0m', flush=True)\n"
        )

    def _write_pick_multi_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "pick_multi_support.py",
            self.repo / "tests" / "hp" / "test_pick_multi.py",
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
            "pick-multi-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "pick_multi_files_sha256": extra,
                    "scenario": "PICK-MULTI",
                },
                indent=2,
            )
            + "\n",
        )

    def startup_files(self) -> list[Path]:
        return sorted(self.records.glob("record-*.json"))

    def _run_dirs(self) -> list[Path]:
        if not self.store_path or not (self.store_path / "runs").is_dir():
            return []
        return sorted(path for path in (self.store_path / "runs").iterdir() if path.is_dir())

    def submit_attach(self, origin) -> str:
        command = shlex.join([self.hp_bin, "attach"])
        self.save("attach-command.txt", command + "\n")
        self.log(f"attach exact command={command}")
        self.submit_line(origin, command, "attach-command")
        return command

    def prepare_picker_shell(self, origin) -> dict[str, Any]:
        if self.pick_fzf_probe.exists():
            self.pick_fzf_probe.unlink()
        command = (
            f"export PATH={shlex.quote(self.pick_caller_path)} "
            f"CLIPI_FIXTURE_TOKEN_FILE={shlex.quote(str(self.token_file))} "
            f"CLIPI_FIXTURE_RECORD_DIR={shlex.quote(str(self.records))} "
            f"PICK_MULTI_TRIGGER_FILE={shlex.quote(str(self.pick_trigger))} && "
            "printf '%s\\n' \"$(command -v pi)\" \"$(command -v fzf)\" \"$PWD\" \"$CLIPI_FIXTURE_RECORD_DIR\" \"$PICK_MULTI_TRIGGER_FILE\" "
            f"> {shlex.quote(str(self.pick_fzf_probe))}"
        )
        self.submit_line(origin, command, "pick-multi-shell-prepare")
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            if self.pick_fzf_probe.is_file() and self.pick_fzf_probe.read_text(encoding="utf-8", errors="replace").count("\n") >= 5:
                break
            deadline.sleep(0.25)
        else:
            raise SetupError("caller pi/fzf/cwd/trigger probe did not settle within 30s")
        lines = self.pick_fzf_probe.read_text(encoding="utf-8", errors="replace").splitlines()
        expected_fzf = str(Path(self.bins["fzf"]).absolute()) if self.bins.get("fzf") else None
        info = {
            "resolved_pi": lines[0] if len(lines) > 0 else None,
            "expected_pi": str(self.fixture_pi),
            "resolved_fzf": lines[1] if len(lines) > 1 else None,
            "expected_fzf": expected_fzf,
            "cwd": lines[2] if len(lines) > 2 else None,
            "expected_cwd": str(self.cwd),
            "record_dir": lines[3] if len(lines) > 3 else None,
            "trigger_file": lines[4] if len(lines) > 4 else None,
            "expected_trigger": str(self.pick_trigger),
            "trigger_absent_before": not self.pick_trigger.exists(),
            "decoy_invoked": self.decoy_invoked.exists(),
            "server_has_caller_bin": str(self.caller_bin) in self.server_path,
        }
        info["matched"] = bool(
            info["resolved_pi"] == info["expected_pi"]
            and info["resolved_fzf"] == info["expected_fzf"]
            and info["resolved_fzf"] is not None
            and Path(info["cwd"]).resolve() == self.cwd.resolve()
            and info["record_dir"] == str(self.records)
            and info["trigger_file"] == str(self.pick_trigger)
            and info["trigger_absent_before"]
            and not info["decoy_invoked"]
            and not info["server_has_caller_bin"]
        )
        self.save("stage1-picker-resolution.json", json.dumps(info, indent=2) + "\n")
        if not info["matched"]:
            raise SetupError("caller pi/real-fzf/cwd baseline not established: " + json.dumps(info, indent=2))
        return info

    def submit_role_launch(self, origin, phase: str, role_arg: str) -> str:
        self.current_role_arg = role_arg
        command = shlex.join([self.hp_bin, role_arg])
        self.save(f"{phase}-submitted-command.txt", command + "\n")
        self.log(f"{phase} submit candidate command={command}")
        self.session_command(f"{phase}-submit-hp-text", ["pane", "send-text", origin.pane_id, command], allow_failure=False)
        self.session_command(f"{phase}-submit-hp-enter", ["pane", "send-keys", origin.pane_id, "enter"], allow_failure=False)
        return command

    def build_hp_command(self) -> str:
        if not self.current_role_arg:
            raise SetupError("current fixture role argument not set")
        return shlex.join([self.hp_bin, self.current_role_arg])

    def record_files(self) -> list[Path]:
        return sorted(self.records.glob("record-*.json"))

    def read_fixture_records(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for path in self.record_files():
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(value, dict):
                result.append(value)
        return result

    def wait_fixture_records(self, expected: int) -> list[dict[str, Any]]:
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            records = self.read_fixture_records()
            if len(records) == expected and len(self.record_files()) == expected:
                name = f"fixture-records-{expected}.json"
                repeat = 1
                while (self.out / name).exists():
                    name = f"fixture-records-{expected}-repeat-{repeat}.json"
                    repeat += 1
                self.save(name, json.dumps(records, indent=2) + "\n")
                return records
            deadline.sleep(0.25)
        raise SetupError(f"controlled fixture startup records did not settle to {expected}")

    def fixture_record_for(self, role: str) -> dict[str, Any]:
        matches = [record for record in self.read_fixture_records() if record.get("role") == role]
        if len(matches) != 1:
            raise SetupError(f"expected exactly one fixture record for role {role}, got {len(matches)}")
        return matches[0]

    def wait_pane_text(self, label: str, pane_id: str, needle: str) -> str:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = ""
        while deadline.remaining() > 0:
            index += 1
            _, text = self.pane_read(f"{label}-{index:02}", pane_id, fmt="text")
            last = text
            if needle in text:
                self.save(f"{label}-settled.txt", text)
                return text
            deadline.sleep(0.25)
        self.save(f"{label}-timeout.txt", last)
        raise SetupError(f"{label}: pane {pane_id} never showed {needle!r}")

    def wait_origin_text_predicate(self, label: str, predicate, description: str) -> tuple[str, dict[str, Any]]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last = ""
        last_ansi = ""
        while deadline.remaining() > 0:
            index += 1
            read, text = self.pane_read(f"{label}-text-{index:02}", self.origin.pane_id, fmt="text")
            read_ansi, _ = self.pane_read(f"{label}-ansi-{index:02}", self.origin.pane_id, fmt="ansi")
            last = text
            last_ansi = read_ansi.get("text", "")
            if predicate(text):
                self.save(f"{label}-settled.txt", text)
                self.save(f"{label}-settled.ansi.txt", last_ansi)
                return text, {"read": read, "ansi": read_ansi}
            deadline.sleep(0.25)
        self.save(f"{label}-timeout.txt", last)
        self.save(f"{label}-timeout.ansi.txt", last_ansi)
        raise SetupError(f"{description}: origin view did not settle within 30s")

    def picker_item_lines(self, text: str) -> list[str]:
        """Return displayed picker rows, including fzf 0.34's '>' selected row.

        The prompt/query line also begins with '>' but contains only the query; a displayed
        row carries the public status field in addition to the run name.  Excluding the
        prompt by that field keeps the selected row while preventing echoed query text from
        being counted as a run row.
        """
        item_lines = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or "select an original live run" in stripped:
                continue
            body = stripped[1:].strip() if stripped.startswith(">") else stripped
            if not any(name in body for name in ("hp-1", "hp-2")):
                continue
            if not re.search(r"(?:^|\s)(?:unknown|idle|working|blocked|done)(?:\s|$)", body):
                continue
            item_lines.append(line)
        return item_lines

    def _row_names(self, text: str) -> list[str]:
        names = []
        for line in self.picker_item_lines(text):
            stripped = line.strip()
            for name in ("hp-1", "hp-2"):
                if name in stripped and name not in names:
                    names.append(name)
        return names

    def pane_public(self, label: str, pane_id: str) -> dict[str, Any]:
        payload = self.socket_call(label, "pane.get", {"pane_id": pane_id})
        return _pane_from(payload)

    def snapshot_public(self, label: str) -> dict[str, Any]:
        payload = self.socket_call(label, "session.snapshot", {})
        return _snapshot_from(payload)

    def pane_layout_rect(self, label: str, pane_id: str) -> dict[str, Any]:
        payload = self.socket_call(label, "pane.layout", {"pane_id": pane_id})
        result = _result(payload)
        layout = result.get("layout", result)
        for item in layout.get("panes", []):
            if item.get("pane_id") == pane_id and isinstance(item.get("rect"), dict):
                return item["rect"]
        raise SetupError(f"{label}: pane.layout has no rect for {pane_id}")

    def scan_control_procs(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            cmdline = _proc_cmdline(pid)
            if not cmdline:
                continue
            tokens = [Path(part).name for part in cmdline]
            joined = " ".join(cmdline)
            if "terminal" in tokens and "session" in tokens and "control" in tokens:
                found.append({"pid": pid, "cmdline": cmdline, "joined": joined})
        return found

    def detach_client(self, origin, state: dict[str, Any], label: str) -> dict[str, Any]:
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
        shell_marker = f"HpPickShell{label.upper()}{self.run_id.upper()}Z"
        self.session_command(f"{label}-shell-text", ["pane", "send-text", origin.pane_id, f"echo {shell_marker}"], allow_failure=False)
        self.session_command(f"{label}-shell-enter", ["pane", "send-keys", origin.pane_id, "enter"], allow_failure=False)
        self.wait_origin_text_predicate(f"{label}-shell-ready", lambda text: shell_marker in text, f"{label} origin shell")
        result = {
            "detached_client": Hc,
            "shell_marker": shell_marker,
            "controller_absent_after": self._read_json(state["path"] / "controller.json") is None,
            "old_client_dead": not _live_process(Hc["pid"], Hc["start"]),
        }
        self.save(f"{label}-detach-result.json", json.dumps(result, indent=2, default=str) + "\n")
        return result

    def baseline_observation(self, origin, state_a: dict[str, Any], state_b: dict[str, Any], raw_a: dict[str, Any], raw_b: dict[str, Any]) -> dict[str, Any]:
        ansi_cmd = self.tmux_capture("stage1-baseline-outer", color=True, allow_failure=False)
        text_cmd = self.tmux_capture("stage1-baseline-outer-text", color=False, allow_failure=False)
        snap = self.snapshot_public("stage1-baseline-snapshot")
        pa, pb = state_a["run"]["pane_id"], state_b["run"]["pane_id"]
        info = {
            "origin": {"workspace_id": origin.workspace_id, "tab_id": origin.tab_id, "pane_id": origin.pane_id, "label": origin.label},
            "A": {
                "run_id": state_a["run"]["id"], "name": state_a["run"]["name"], "pane_id": pa,
                "tab_id": state_a["run"]["tab_id"], "terminal_id": state_a["run"]["terminal_id"],
                "supervisor": state_a["ready"]["supervisor"], "child": state_a["ready"]["child"], "fixture": raw_a,
            },
            "B": {
                "run_id": state_b["run"]["id"], "name": state_b["run"]["name"], "pane_id": pb,
                "tab_id": state_b["run"]["tab_id"], "terminal_id": state_b["run"]["terminal_id"],
                "supervisor": state_b["ready"]["supervisor"], "child": state_b["ready"]["child"], "fixture": raw_b,
            },
            "controller_A_absent": self._read_json(state_a["path"] / "controller.json") is None,
            "controller_B_absent": self._read_json(state_b["path"] / "controller.json") is None,
            "run_dirs": [path.name for path in self._run_dirs()],
            "startup_records": [path.name for path in self.startup_files()],
            "counter": self._read_json(self.store_path / "counter.json") if self.store_path else None,
            "snapshot_focus": [snap.get("focused_workspace_id"), snap.get("focused_tab_id"), snap.get("focused_pane_id")],
            "layout_A": self.pane_layout_rect("baseline-layout-A", pa),
            "layout_B": self.pane_layout_rect("baseline-layout-B", pb),
            "outer_ansi": ansi_cmd.stdout.decode("utf-8", "replace"),
            "outer_text": strip_ansi(text_cmd.stdout),
            "fixture_input_counts": {"A": raw_a.get("input_count"), "B": raw_b.get("input_count")},
            "trigger_absent": not self.pick_trigger.exists(),
            "update_absent": self.beta_update not in self.wait_pane_text("baseline-B-marker", pb, self.beta_marker),
        }
        self.save("stage1-baseline.json", json.dumps({k: v for k, v in info.items() if k != "outer_ansi"}, indent=2, default=str) + "\n")
        ok = bool(
            info["controller_A_absent"] and info["controller_B_absent"]
            and len(info["run_dirs"]) == 2 and len(info["startup_records"]) == 2
            and info["trigger_absent"] and info["update_absent"]
            and info["fixture_input_counts"] == {"A": 0, "B": 0}
            and state_a["run"]["name"] != state_b["run"]["name"]
            and state_a["run"]["id"] != state_b["run"]["id"]
            and pa != pb and state_a["run"]["terminal_id"] != state_b["run"]["terminal_id"]
            and self.alpha_marker != self.beta_marker
        )
        if not ok:
            raise SetupError("PICK-MULTI two-run detached baseline not established: " + json.dumps(info, indent=2, default=str))
        return info

    def picker_type(self, origin, text: str, label: str) -> None:
        self.save(f"{label}-text.txt", text + "\n")
        self.session_command(f"{label}-type", ["pane", "send-text", origin.pane_id, text], allow_failure=False)

    def picker_key(self, origin, key: str, label: str) -> None:
        self.save(f"{label}-key.txt", key + "\n")
        self.session_command(f"{label}-key", ["pane", "send-keys", origin.pane_id, key], allow_failure=False)

    def wait_picker_rows(self, label: str, expected: set[str], need_marker: str | None = None, exclude_marker: str | None = None) -> str:
        def predicate(text: str) -> bool:
            if set(self._row_names(text)) != expected:
                return False
            if need_marker and need_marker not in text:
                return False
            if exclude_marker and exclude_marker in text:
                return False
            return True
        text, _ = self.wait_origin_text_predicate(label, predicate, f"picker rows {label}")
        return text

    def capture_picker_preview(self, label: str, marker: str, other: str, public_pane: str) -> dict[str, Any]:
        self.wait_origin_text_predicate(
            f"{label}-preview",
            lambda text: marker in text and other not in text,
            f"{label} selective preview",
        )
        outer = self.tmux_capture(f"{label}-outer", color=True, allow_failure=False)
        outer_ansi = outer.stdout.decode("utf-8", "replace")
        _, origin_text = self.pane_read(f"{label}-origin-text", self.origin.pane_id, fmt="text")
        _, source_text = self.pane_read(f"{label}-source-text", public_pane, fmt="text")
        _, source_ansi = self.pane_read(f"{label}-source-ansi", public_pane, fmt="ansi")
        preview_styles = []
        for line in outer_ansi.splitlines():
            preview_styles.extend(_sgr_style(line, marker))
        source_styles = []
        for line in source_ansi.splitlines():
            source_styles.extend(_sgr_style(line, marker))
        pstyle = preview_styles[0]["style"] if preview_styles else None
        sstyle = source_styles[0]["style"] if source_styles else None
        def has_style(style):
            if not style:
                return False
            for cell in style:
                if isinstance(cell, dict):
                    fg, bg, attrs = cell.get("fg"), cell.get("bg"), cell.get("attrs")
                elif isinstance(cell, (tuple, list)) and len(cell) == 3:
                    fg, bg, attrs = cell
                else:
                    continue
                if fg is not None or bg is not None or attrs:
                    return True
            return False
        info = {
            "marker": marker,
            "other": other,
            "origin_has_marker": marker in origin_text,
            "origin_excludes_other": other not in origin_text,
            "source_has_marker": marker in source_text,
            "source_has_style": has_style(sstyle),
            "preview_matches": bool(preview_styles),
            "preview_has_style": has_style(pstyle),
            "source_style": sstyle,
            "preview_style": pstyle,
        }
        self.save(f"{label}-preview.json", json.dumps(info, indent=2, default=str) + "\n")
        info["matched"] = bool(info["origin_has_marker"] and info["origin_excludes_other"] and info["source_has_marker"] and info["source_has_style"] and info["preview_matches"] and info["preview_has_style"])
        return info

    def browse_noninterference(self, label: str, origin, state_a: dict[str, Any], state_b: dict[str, Any], baseline: dict[str, Any], sub_start_seq: int) -> dict[str, Any]:
        records = self.read_fixture_records()
        rec_a = next(r for r in records if r.get("role") == "A")
        rec_b = next(r for r in records if r.get("role") == "B")
        pa, pb = state_a["run"]["pane_id"], state_b["run"]["pane_id"]
        snap = self.snapshot_public(f"{label}-snapshot")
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
        info = {
            "stage": label,
            "A_live": _live_process(state_a["ready"]["child"]["pid"], state_a["ready"]["child"]["start"]) and _live_process(state_a["ready"]["supervisor"]["pid"], state_a["ready"]["supervisor"]["start"]),
            "B_live": _live_process(state_b["ready"]["child"]["pid"], state_b["ready"]["child"]["start"]) and _live_process(state_b["ready"]["supervisor"]["pid"], state_b["ready"]["supervisor"]["start"]),
            "A_controller_absent": self._read_json(state_a["path"] / "controller.json") is None,
            "B_controller_absent": self._read_json(state_b["path"] / "controller.json") is None,
            "A_input_count": rec_a.get("input_count"),
            "B_input_count": rec_b.get("input_count"),
            "input_counts_unchanged": rec_a.get("input_count") == 0 and rec_b.get("input_count") == 0,
            "control_procs": controls,
            "no_terminal_session_control": len(controls) == 0,
            "layout_A_same": self.pane_layout_rect(f"{label}-layout-A", pa) == baseline["layout_A"],
            "layout_B_same": self.pane_layout_rect(f"{label}-layout-B", pb) == baseline["layout_B"],
            "focus_violations": violations,
            "focus_origin": [snap.get("focused_workspace_id"), snap.get("focused_tab_id"), snap.get("focused_pane_id")] == [origin.workspace_id, origin.tab_id, origin.pane_id],
            "run_dirs": len(self._run_dirs()),
            "startup_records": len(self.startup_files()),
            "counter_same": self._read_json(self.store_path / "counter.json") == baseline["counter"],
        }
        self.save(f"{label}-noninterference.json", json.dumps(info, indent=2, default=str) + "\n")
        info["matched"] = bool(
            info["A_live"] and info["B_live"] and info["A_controller_absent"] and info["B_controller_absent"]
            and info["input_counts_unchanged"] and info["no_terminal_session_control"]
            and info["layout_A_same"] and info["layout_B_same"] and not info["focus_violations"]
            and info["focus_origin"] and info["run_dirs"] == 2 and info["startup_records"] == 2 and info["counter_same"]
        )
        return info

    def wait_new_controller(self, state_b: dict[str, Any], old_controller: dict[str, Any]) -> dict[str, Any]:
        old_proc = old_controller["process"]
        path = state_b["path"] / "controller.json"
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            current = self._read_json(path)
            if isinstance(current, dict) and isinstance(current.get("process"), dict):
                proc = current["process"]
                live = _live_process(proc.get("pid"), proc.get("start"))
                new_identity = proc.get("pid") != old_proc.get("pid") or str(proc.get("start")) != str(old_proc.get("start"))
                if live and new_identity:
                    info = {
                        "controller": current,
                        "old_controller": old_controller,
                        "new_client_live": live,
                        "old_client_dead": not _live_process(old_proc["pid"], old_proc["start"]),
                        "new_identity_differs": new_identity,
                        "run_dirs": len(self._run_dirs()),
                        "startup_records": len(self.startup_files()),
                    }
                    self.save("stage6-attach-controller.json", json.dumps(info, indent=2, default=str) + "\n")
                    return current
            deadline.sleep(0.25)
        raise SetupError("picker confirmation did not publish a live new controller within 30s")

    def wait_records_input(self, role: str, minimum: int) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            rec = self.fixture_record_for(role)
            if int(rec.get("input_count", 0)) >= minimum:
                self.save(f"fixture-record-{role}-input-{minimum}.json", json.dumps(rec, indent=2) + "\n")
                return rec
            deadline.sleep(0.25)
        raise SetupError(f"fixture role {role} did not record input count {minimum}")


class PickMultiRuntimeBase(PickMultiRuntimeMixin, LaunchRepeatRuntime):
    pass
