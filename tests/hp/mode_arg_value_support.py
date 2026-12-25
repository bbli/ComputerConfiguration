"""MODE-ARG-VALUE: consumed '--print' option value stays a value.

Real clean Neovim runs in an owned original-Herdr-TUI origin. The caller PATH
resolves a private controlled executable named pi; it records its actual
startup facts and stays interactive. This is an external fixture, not hp
instrumentation.
"""
from __future__ import annotations

import hashlib
import json
import shlex
import subprocess
from pathlib import Path
from typing import Any

from tests.hp.cli_pi_support import CliPiRuntimeMixin
from tests.hp.place_a_support import Deadline, Origin, PlaceARuntime, SetupError, _live_process, strip_ansi


MODE_ARG_VALUE_ARGV = [
    "--append-system-prompt",
    "--print",
    "--mode",
    "text",
]


class ModeArgValueRuntime(CliPiRuntimeMixin, PlaceARuntime):
    """Prepared controlled pi fixture for the fixed MODE-ARG-VALUE request."""

    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_cli_pi()
        self.argsv = list(MODE_ARG_VALUE_ARGV)
        self._write_mode_arg_value_identity()

    def _write_mode_arg_value_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "mode_arg_value_support.py",
            self.repo / "tests" / "hp" / "test_mode_arg_value.py",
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
            "mode-arg-value-source-identity.json",
            json.dumps(
                {
                    "scenario": "MODE-ARG-VALUE",
                    "checkout": str(self.repo),
                    "git_head": head,
                    "candidate_files_sha256": identity.get("files_sha256", {}),
                    "scenario_files_sha256": extra,
                    "intended_argv": list(self.argsv),
                },
                indent=2,
            )
            + "\n",
        )

    def build_hp_command(self) -> str:
        # Preserve the fixed single-line shell request; quoting removes the
        # shell's special meaning but leaves the consumed value as one argv.
        command = (
            f"{shlex.quote(self.hp_bin)} --append-system-prompt '--print' "
            "--mode text"
        )
        self.save("intended-argv.json", json.dumps(self.argsv, indent=2) + "\n")
        self.save("intended-shell-command.txt", command + "\n")
        return command

    def wait_launch_outcome(self, origin: Origin) -> dict[str, Any]:
        """Return actual fixture startup, or expose clear rejection evidence."""
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        pane_text = ""
        outer_text = ""
        while deadline.remaining() > 0:
            index += 1
            records = sorted(self.records.glob("record-*.json"))
            if len(records) == 1:
                try:
                    record = json.loads(records[0].read_text(encoding="utf-8"))
                except ValueError:
                    record = None
                if isinstance(record, dict):
                    self.save("fixture-record.json", json.dumps(record, indent=2) + "\n")
                    self.save(
                        "launch-outcome.json",
                        json.dumps(
                            {
                                "outcome": "fixture_started",
                                "record_count": 1,
                                "index": index,
                            },
                            indent=2,
                        )
                        + "\n",
                    )
                    return record
            _, pane_text = self.pane_read(f"launch-outcome-pane-{index:02}", origin.pane_id)
            outer = self.tmux_capture(f"launch-outcome-outer-{index:02}", allow_failure=True)
            outer_text = strip_ansi(outer.stdout)
            combined = pane_text + "\n" + outer_text
            if (
                "print mode is not supported by hp" in combined
                or "json/rpc mode is not supported by hp" in combined
                or "use native pi" in combined
            ):
                self.save("unexpected-rejection-pane.txt", pane_text)
                self.save("unexpected-rejection-outer.txt", outer_text)
                self.save(
                    "launch-outcome.json",
                    json.dumps(
                        {
                            "outcome": "unexpected_rejection",
                            "record_count": len(records),
                            "index": index,
                        },
                        indent=2,
                    )
                    + "\n",
                )
                raise AssertionError(
                    "hp rejected the consumed --print option value as a mode request: "
                    + combined
                )
            self.log(
                f"launch outcome wait index={index} record_count={len(records)}"
            )
            deadline.sleep(0.25)
        self.save("launch-outcome-timeout-pane.txt", pane_text)
        self.save("launch-outcome-timeout-outer.txt", outer_text)
        self.save(
            "launch-outcome.json",
            json.dumps(
                {
                    "outcome": "timeout_unverified",
                    "record_count": len(sorted(self.records.glob("record-*.json"))),
                    "index": index,
                },
                indent=2,
            )
            + "\n",
        )
        raise SetupError(
            "neither controlled pi startup nor a clear hp rejection appeared within 30s"
        )
