"""META-DATA: maintenance-looking option data is preserved as interactive argv.

An eligible interactive request starts a controlled real external executable
named pi from the caller PATH.  The option value ``--help`` and the later
positional value ``update`` must remain data, not a native pi informational or
maintenance request.  The fixture records its actual startup facts and stays
interactive; it is external to and not instrumentation of hp.
"""
from __future__ import annotations

import hashlib
import json
import shlex
import subprocess
from pathlib import Path
from typing import Any

from tests.hp.cli_pi_support import CliPiRuntimeMixin
from tests.hp.place_a_support import Deadline, Origin, PlaceARuntime, SetupError, strip_ansi


META_DATA_ARGV = [
    "--append-system-prompt",
    "--help",
    "update",
]


class MetaDataRuntime(CliPiRuntimeMixin, PlaceARuntime):
    """Controlled pi fixture and observations for the fixed META-DATA request."""

    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self._init_cli_pi()
        self.argsv = list(META_DATA_ARGV)
        self._write_meta_data_identity()

    def _write_meta_data_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "meta_data_support.py",
            self.repo / "tests" / "hp" / "test_meta_data.py",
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
            "meta-data-source-identity.json",
            json.dumps(
                {
                    "scenario": "META-DATA",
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
        # Preserve the fixed single-line shell request.  The consumed value and
        # later positional word remain literal data after shell parsing.
        command = (
            f"{shlex.quote(self.hp_bin)} --append-system-prompt '--help' "
            "'update'"
        )
        self.save("intended-argv.json", json.dumps(self.argsv, indent=2) + "\n")
        self.save("intended-shell-command.txt", command + "\n")
        return command

    def wait_launch_outcome(self, origin: Origin) -> dict[str, Any]:
        """Return actual fixture startup, or expose a mistaken rejection."""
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
                "informational requests are not hp launch" in combined
                or "maintenance is not interactive hp launch" in combined
                or "export is not hp launch" in combined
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
                    "hp misclassified maintenance-looking option data as a native request: "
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
