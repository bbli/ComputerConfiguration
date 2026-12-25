"""MODE-NO-TTY: non-TTY launch/attach requests reject before hp effects.

The retained real harness supplies an owned original-Herdr-TUI session, clean
Neovim Terminal-mode origin, controlled external pi fixture and a live detached
run A. Ordinary POSIX shell pipes/redirections in that real origin establish
non-TTY stdin/stdout for three independent hp requests. Exact stderr and shell
status witnesses come from private files; public/private/process/fixture state
is observed before and in two bounded post-return windows.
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

from tests.hp.mode_print_support import ModePrintRuntime
from tests.hp.place_a_support import Deadline, Origin, SetupError


class ModeNoTtyRuntime(ModePrintRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.non_tty_dir = self.private / "non-tty"
        self.non_tty_dir.mkdir(mode=0o700)
        self._write_mode_no_tty_identity()

    def _write_mode_no_tty_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "mode_no_tty_support.py",
            self.repo / "tests" / "hp" / "test_mode_no_tty.py",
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
            "mode-no-tty-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "mode_no_tty_files_sha256": extra,
                    "scenario": "MODE-NO-TTY",
                },
                indent=2,
            )
            + "\n",
        )

    def capture_observation(
        self, label: str, origin: Origin, state: dict[str, Any]
    ) -> dict[str, Any]:
        public = self.public_state(label, origin)
        stable_private = self.stable_private()
        processes = self.owned_hp_processes()
        records = self.fixture_records()
        ready = state["ready"]
        child = ready["child"]
        supervisor = ready["supervisor"]
        run_dir = state["path"]
        observation = {
            "label": label,
            "time": time.time(),
            "public": public,
            "public_projection": self.public_projection(public),
            "stable_private": stable_private,
            "owned_hp_processes": processes,
            "fixture_records": records,
            "a_child_live": __import__(
                "tests.hp.place_a_support", fromlist=["_live_process"]
            )._live_process(child["pid"], child["start"]),
            "a_supervisor_live": __import__(
                "tests.hp.place_a_support", fromlist=["_live_process"]
            )._live_process(supervisor["pid"], supervisor["start"]),
            "a_controller_present": (run_dir / "controller.json").is_file(),
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
        }
        self.save(
            f"mode-no-tty-{label}-observation.json",
            json.dumps(observation, indent=2, default=str) + "\n",
        )
        return observation

    def establish_shell_tty_context(self, origin: Origin) -> dict[str, Any]:
        probe = self.non_tty_dir / "shell-tty-context.txt"
        # Use a separate fd for the result so checking fd 0/1/2 does not
        # change their TTY character through the probe's own redirection.
        command = (
            f"exec 3> {shlex.quote(str(probe))}; "
            "if [ -t 0 ]; then a=tty; else a=non-tty; fi; "
            "if [ -t 1 ]; then b=tty; else b=non-tty; fi; "
            "if [ -t 2 ]; then c=tty; else c=non-tty; fi; "
            "printf 'stdin=%s stdout=%s stderr=%s\\n' \"$a\" \"$b\" \"$c\" >&3; "
            "exec 3>&-"
        )
        self.submit_line(origin, command, "non-tty-shell-probe")
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            if probe.is_file() and probe.stat().st_size:
                break
            deadline.sleep(0.2)
        else:
            raise SetupError("origin shell TTY context probe did not complete within 30s")
        text = probe.read_text(encoding="utf-8").strip()
        self.save("stage1-shell-tty-context.txt", text + "\n")
        if text != "stdin=tty stdout=tty stderr=tty":
            raise SetupError(f"origin shell is not attached to a TTY: {text}")
        return {"text": text, "stdin": "tty", "stdout": "tty", "stderr": "tty"}

    def _hp_request(self, kind: str, stdout_path: Path | None) -> str:
        hp = shlex.quote(self.hp_bin)
        if kind in ("attach", "pipe_attach"):
            return f"{hp} attach"
        args = " ".join(shlex.quote(value) for value in self.argsv)
        command = f"{hp} {args}"
        if stdout_path is not None:
            command += f" > {shlex.quote(str(stdout_path))}"
        return command

    def wait_non_tty_return(
        self,
        origin: Origin,
        label: str,
        status_path: Path,
        stderr_path: Path,
    ) -> dict[str, Any]:
        marker = f"__HP_MODENOTTY_{label.upper()}_DONE__"
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_pane = ""
        last_outer = ""
        while deadline.remaining() > 0:
            index += 1
            _, last_pane = self.pane_read(
                f"mode-no-tty-{label}-wait-{index:02}-pane", origin.pane_id
            )
            outer_result = self.tmux_capture(
                f"mode-no-tty-{label}-wait-{index:02}-outer", allow_failure=True
            )
            last_outer = outer_result.stdout.decode("utf-8", "replace")
            status_ready = status_path.is_file() and status_path.stat().st_size > 0
            stderr_ready = stderr_path.is_file()
            pane_marker = marker in self.normalized(last_pane)
            outer_marker = marker in self.normalized(last_outer)
            self.log(
                f"mode-no-tty {label} wait index={index} status={status_ready} "
                f"stderr={stderr_ready} pane_marker={pane_marker} outer_marker={outer_marker}"
            )
            if status_ready and stderr_ready and pane_marker and outer_marker:
                status_text = status_path.read_text(encoding="utf-8", errors="replace").strip()
                try:
                    status = int(status_text)
                except ValueError:
                    raise SetupError(
                        f"MODE-NO-TTY {label} status witness is not an integer: {status_text!r}"
                    )
                stderr_bytes = stderr_path.read_bytes()
                self.save(f"mode-no-tty-{label}.stderr", stderr_bytes)
                self.save(f"mode-no-tty-{label}.status.txt", status_text + "\n")
                result = {
                    "label": label,
                    "marker": marker,
                    "status": status,
                    "status_text": status_text,
                    "stderr_text": stderr_bytes.decode("utf-8", "replace"),
                    "stderr_sha256": hashlib.sha256(stderr_bytes).hexdigest(),
                    "marker_pane": pane_marker,
                    "marker_outer": outer_marker,
                    "signal_free_shell_return": True,
                    "pane_text": last_pane,
                    "outer": last_outer,
                }
                self.save(
                    f"mode-no-tty-{label}-return.json",
                    json.dumps(result, indent=2, default=str) + "\n",
                )
                return result
            deadline.sleep(0.5)
        self.save(f"mode-no-tty-{label}-timeout-pane.txt", last_pane)
        self.save(f"mode-no-tty-{label}-timeout-outer.txt", last_outer)
        raise SetupError(
            f"MODE-NO-TTY {label} completion marker/status/diagnostic did not establish within 30s"
        )

    def invoke_non_tty(
        self,
        origin: Origin,
        state: dict[str, Any],
        baseline: dict[str, Any],
        kind: str,
        label: str,
    ) -> dict[str, Any]:
        stderr_path = self.non_tty_dir / f"{label}.stderr"
        status_path = self.non_tty_dir / f"{label}.status"
        stdout_path = self.non_tty_dir / f"{label}.stdout"
        pipe_marker = f"non-tty-pipe-prompt-{self.run_id}-{label}"
        upstream = ""
        if kind in ("pipe_launch", "pipe_attach"):
            upstream = f"printf '%s\\n' {shlex.quote(pipe_marker)} | "
        hp_request = self._hp_request(kind, stdout_path if kind == "redirect_launch" else None)
        done_marker = f"__HP_MODENOTTY_{label.upper()}_DONE__"
        command = (
            f"{upstream}{hp_request} 2> {shlex.quote(str(stderr_path))}; "
            f"rc=$?; printf '%s\\n' \"$rc\" > {shlex.quote(str(status_path))}; "
            f"printf '{done_marker}\\n'"
        )
        self.save(f"mode-no-tty-{label}-submitted-command.txt", command + "\n")
        self.save(
            f"mode-no-tty-{label}-request.json",
            json.dumps(
                {
                    "kind": kind,
                    "label": label,
                    "pipe_marker": pipe_marker if upstream else None,
                    "stdout_path": str(stdout_path) if kind == "redirect_launch" else None,
                    "stderr_path": str(stderr_path),
                    "status_path": str(status_path),
                },
                indent=2,
            )
            + "\n",
        )
        self.submit_line(origin, command, f"mode-no-tty-{label}")
        returned = self.wait_non_tty_return(origin, label, status_path, stderr_path)
        post1 = self.capture_observation(f"{label}-post1", origin, state)
        time.sleep(1.15)
        post2 = self.capture_observation(f"{label}-post2", origin, state)

        diagnostic = returned["stderr_text"].lower()
        terminal_diagnostic = (
            "terminal" in diagnostic
            and ("stdin" in diagnostic or "stdout" in diagnostic or "stream" in diagnostic)
        )
        public_json = json.dumps(baseline["public_projection"], sort_keys=True)
        checks = {
            "diagnostic_terminal_requirement": terminal_diagnostic,
            "nonzero_status": returned["status"] != 0,
            "shell_return_marker_pane_outer": bool(
                returned["marker_pane"] and returned["marker_outer"]
            ),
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
        if upstream:
            checks["pipe_text_not_in_agent_state_or_fixture"] = (
                pipe_marker not in public_json
                and pipe_marker not in json.dumps(baseline["fixture_records"], sort_keys=True)
                and pipe_marker not in returned["stderr_text"]
            )
        result = {
            "label": label,
            "kind": kind,
            "pipe_marker": pipe_marker if upstream else None,
            "returned": {
                key: value
                for key, value in returned.items()
                if key not in ("pane_text", "outer")
            },
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save(
            f"mode-no-tty-{label}-outcome.json",
            json.dumps(result, indent=2, default=str) + "\n",
        )
        if not result["matched"]:
            raise AssertionError(
                f"MODE-NO-TTY {label} outcome mismatch: "
                + json.dumps({k: v for k, v in checks.items() if not v}, default=str)
            )
        return result
