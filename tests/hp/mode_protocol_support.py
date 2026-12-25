"""MODE-PROTOCOL: json/rpc modes are rejected before hp side effects.

Extends the retained MODE-PRINT real harness. One live hp run A is established
through a controlled external pi fixture and locally detached; three explicit
machine-mode requests are then submitted through the real clean-Neovim origin.
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from tests.hp.mode_print_support import ModePrintRuntime
from tests.hp.place_a_support import Deadline, Origin, SetupError, strip_ansi


class ModeProtocolRuntime(ModePrintRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._write_protocol_identity()

    def _write_protocol_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "mode_protocol_support.py",
            self.repo / "tests" / "hp" / "test_mode_protocol.py",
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
            "mode-protocol-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "mode_protocol_files_sha256": extra,
                    "scenario": "MODE-PROTOCOL",
                },
                indent=2,
            )
            + "\n",
        )

    @staticmethod
    def _has_human_diagnostic(text: str) -> bool:
        low = text.lower()
        return all(
            token in low
            for token in ("json/rpc mode", "not supported", "native pi")
        )

    @staticmethod
    def _looks_like_protocol_stream(text: str) -> bool:
        # Rendered terminal cells are not raw stdout, but a mistaken JSON-RPC
        # output would still expose protocol-shaped lines in the viewport.
        return bool(
            re.search(r'\{\s*"jsonrpc"\s*:', text)
            or re.search(r'"type"\s*:\s*"(?:response|request|event)"', text)
        )

    def wait_protocol_return(self, origin: Origin, label: str) -> dict[str, Any]:
        marker = f"__HP_MODEPROTO_{label}_RC="
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_pane = ""
        last_outer = ""
        while deadline.remaining() > 0:
            index += 1
            _, last_pane = self.pane_read(
                f"mode-protocol-{label}-wait-{index:02}-pane", origin.pane_id
            )
            outer_result = self.tmux_capture(
                f"mode-protocol-{label}-wait-{index:02}-outer", allow_failure=True
            )
            last_outer = outer_result.stdout.decode("utf-8", "replace")
            npane = self.normalized(last_pane)
            nouter = self.normalized(last_outer)
            m_pane = re.search(re.escape(marker) + r"(-?\d+)__", npane)
            m_outer = re.search(re.escape(marker) + r"(-?\d+)__", nouter)
            diag_pane = self._has_human_diagnostic(npane)
            diag_outer = self._has_human_diagnostic(nouter)
            protocol_pane = self._looks_like_protocol_stream(last_pane)
            protocol_outer = self._looks_like_protocol_stream(last_outer)
            self.log(
                f"mode-protocol {label} wait index={index} marker_pane={bool(m_pane)} "
                f"marker_outer={bool(m_outer)} diag_pane={diag_pane} "
                f"diag_outer={diag_outer} protocol_pane={protocol_pane} "
                f"protocol_outer={protocol_outer}"
            )
            if m_pane and m_outer and diag_pane and diag_outer:
                result = {
                    "label": label,
                    "marker": marker,
                    "status": int(m_pane.group(1)),
                    "marker_pane": True,
                    "marker_outer": True,
                    "diagnostic_pane": diag_pane,
                    "diagnostic_outer": diag_outer,
                    "protocol_stream_pane": protocol_pane,
                    "protocol_stream_outer": protocol_outer,
                    "pane_text": last_pane,
                    "outer": last_outer,
                }
                self.save(
                    f"mode-protocol-{label}-return.json",
                    json.dumps(result, indent=2, default=str) + "\n",
                )
                return result
            deadline.sleep(0.5)
        self.save(f"mode-protocol-{label}-timeout-pane.txt", last_pane)
        self.save(f"mode-protocol-{label}-timeout-outer.txt", last_outer)
        raise SetupError(
            f"MODE-PROTOCOL {label} diagnostic/return marker did not establish within 30s"
        )

    def invoke_protocol_rejection(
        self,
        origin: Origin,
        state: dict[str, Any],
        baseline: dict[str, Any],
        hp_args: list[str],
        label: str,
    ) -> dict[str, Any]:
        command_text = " ".join(
            [shlex.quote(self.hp_bin), *[shlex.quote(arg) for arg in hp_args]]
        )
        command = (
            f"{command_text}; rc=$?; "
            f"printf '__HP_MODEPROTO_{label}_RC=%s__\\n' \"$rc\""
        )
        self.save(
            f"mode-protocol-{label}-submitted-command.txt", command + "\n"
        )
        self.save(
            f"mode-protocol-{label}-intended-hp-args.json",
            json.dumps(hp_args, indent=2) + "\n",
        )
        self.submit_line(origin, command, f"mode-protocol-{label}")
        returned = self.wait_protocol_return(origin, label)
        post1 = self.capture_observation(f"protocol-{label}-post1", origin, state)
        time.sleep(1.2)
        post2 = self.capture_observation(f"protocol-{label}-post2", origin, state)
        checks = {
            "diagnostic_clear": bool(
                returned["diagnostic_pane"]
                and returned["diagnostic_outer"]
                and returned["marker_pane"]
                and returned["marker_outer"]
            ),
            "human_not_protocol_stream": not (
                returned["protocol_stream_pane"] or returned["protocol_stream_outer"]
            ),
            "nonzero_status": returned["status"] != 0,
            "public_post1_preserved": post1["public_projection"] == baseline["public_projection"],
            "public_post2_preserved": post2["public_projection"] == baseline["public_projection"],
            "stable_private_post1_preserved": post1["stable_private"] == baseline["stable_private"],
            "stable_private_post2_preserved": post2["stable_private"] == baseline["stable_private"],
            "hp_processes_post1_preserved": post1["owned_hp_processes"] == baseline["owned_hp_processes"],
            "hp_processes_post2_preserved": post2["owned_hp_processes"] == baseline["owned_hp_processes"],
            "fixture_records_post1_preserved": post1["fixture_records"] == baseline["fixture_records"],
            "fixture_records_post2_preserved": post2["fixture_records"] == baseline["fixture_records"],
            "a_child_live_post1": post1["a_child_live"] is True,
            "a_child_live_post2": post2["a_child_live"] is True,
            "a_supervisor_live_post1": post1["a_supervisor_live"] is True,
            "a_supervisor_live_post2": post2["a_supervisor_live"] is True,
            "a_controller_still_absent_post1": post1["a_controller_present"] is False,
            "a_controller_still_absent_post2": post2["a_controller_present"] is False,
            "decoy_not_invoked": not post1["decoy_invoked"] and not post2["decoy_invoked"],
            "sentinel_absent": not post1["sentinel_exists"] and not post2["sentinel_exists"],
            "baseline_had_one_fixture_record": len(baseline["fixture_records"]) == 1,
        }
        result = {
            "label": label,
            "hp_args": hp_args,
            "command_text": command_text,
            "returned": {
                key: value
                for key, value in returned.items()
                if key not in ("pane_text", "outer")
            },
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save(
            f"mode-protocol-{label}-outcome.json",
            json.dumps(result, indent=2, default=str) + "\n",
        )
        if not result["matched"]:
            raise AssertionError(
                f"MODE-PROTOCOL {label} outcome mismatch: "
                + json.dumps(
                    {k: v for k, v in checks.items() if not v}, default=str
                )
            )
        return result
