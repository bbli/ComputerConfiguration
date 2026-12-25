"""META-INFO: pi information flags reject before launch while wrapper help remains.

Builds on the retained real Herdr/Neovim/controlled-pi MODE-PRINT harness. The
origin shell has genuine TTY fds, one live run A is locally detached, and five
independently completed pi informational flag requests are compared against
stable public/private/process/fixture state in bounded post-return windows.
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

from tests.hp.cli_help_support import HELP_USAGE_TOKENS
from tests.hp.mode_print_support import ModePrintRuntime
from tests.hp.place_a_support import Deadline, Origin, SetupError, _live_process, strip_ansi


class MetaInfoRuntime(ModePrintRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.meta_dir = self.private / "meta-info"
        self.meta_dir.mkdir(mode=0o700)
        self._write_meta_info_identity()

    def _write_meta_info_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "meta_info_support.py",
            self.repo / "tests" / "hp" / "test_meta_info.py",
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
            "meta-info-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "meta_info_files_sha256": extra,
                    "scenario": "META-INFO",
                },
                indent=2,
            )
            + "\n",
        )

    @staticmethod
    def normalized(text: str) -> str:
        value = text.replace("│", " ").replace("─", " ")
        return re.sub(r"\s+", " ", strip_ansi(value))

    @staticmethod
    def has_info_diagnostic(text: str) -> bool:
        lowered = text.lower()
        return "information" in lowered and "native pi" in lowered

    def establish_shell_tty_context(self, origin: Origin) -> dict[str, Any]:
        probe = self.meta_dir / "shell-tty-context.txt"
        command = (
            f"exec 3> {shlex.quote(str(probe))}; "
            "if [ -t 0 ]; then a=tty; else a=non-tty; fi; "
            "if [ -t 1 ]; then b=tty; else b=non-tty; fi; "
            "if [ -t 2 ]; then c=tty; else c=non-tty; fi; "
            "printf 'stdin=%s stdout=%s stderr=%s\\n' \"$a\" \"$b\" \"$c\" >&3; "
            "exec 3>&-"
        )
        self.submit_line(origin, command, "meta-info-shell-tty-probe")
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
            "a_child_live": _live_process(child["pid"], child["start"]),
            "a_supervisor_live": _live_process(supervisor["pid"], supervisor["start"]),
            "a_controller_present": (run_dir / "controller.json").is_file(),
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
        }
        self.save(
            f"meta-info-{label}-observation.json",
            json.dumps(observation, indent=2, default=str) + "\n",
        )
        return observation

    def _request_paths(self, label: str) -> tuple[Path, Path]:
        return self.meta_dir / f"{label}.stderr", self.meta_dir / f"{label}.status"

    def _request_command(self, argv: list[str], label: str, stderr_path: Path, status_path: Path) -> str:
        hp_command = shlex.join([self.hp_bin, *argv])
        return (
            f"{hp_command} 2> {shlex.quote(str(stderr_path))}; rc=$?; "
            f"cat {shlex.quote(str(stderr_path))} >&2; "
            f"printf '%s\\n' \"$rc\" > {shlex.quote(str(status_path))}; "
            "printf '__HP_METAINFO_SHELL_%s=%s\\n' "
            f"{shlex.quote(label)} 'accepted'; "
            "printf '__HP_METAINFO_%s_%s__\\n' "
            f"{shlex.quote(label)} 'DONE'"
        )

    def wait_request_return(
        self,
        origin: Origin,
        label: str,
        status_path: Path,
        stderr_path: Path,
        expect_info: bool,
    ) -> dict[str, Any]:
        shell_marker = f"__HP_METAINFO_SHELL_{label}=accepted"
        done_marker = f"__HP_METAINFO_{label}_DONE__"
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_pane = ""
        last_outer = ""
        while deadline.remaining() > 0:
            index += 1
            _, last_pane = self.pane_read(
                f"meta-info-{label}-wait-{index:02}-pane", origin.pane_id, fmt="text"
            )
            outer_result = self.tmux_capture(
                f"meta-info-{label}-wait-{index:02}-outer", allow_failure=True
            )
            last_outer = outer_result.stdout.decode("utf-8", "replace")
            npane = self.normalized(last_pane)
            nouter = self.normalized(last_outer)
            status_ready = status_path.is_file() and status_path.stat().st_size > 0
            stderr_ready = stderr_path.is_file()
            pane_markers = shell_marker in npane and done_marker in npane
            outer_markers = shell_marker in nouter and done_marker in nouter
            self.log(
                f"meta-info {label} wait index={index} status={status_ready} "
                f"stderr={stderr_ready} pane_markers={pane_markers} outer_markers={outer_markers}"
            )
            if status_ready and stderr_ready and pane_markers and outer_markers:
                status_text = status_path.read_text(encoding="utf-8", errors="replace").strip()
                try:
                    status = int(status_text)
                except ValueError:
                    raise SetupError(
                        f"META-INFO {label} status witness is not an integer: {status_text!r}"
                    )
                stderr_bytes = stderr_path.read_bytes()
                stderr_text = stderr_bytes.decode("utf-8", "replace")
                semantic = self.has_info_diagnostic(stderr_text)
                rendered_semantic = self.has_info_diagnostic(npane) and self.has_info_diagnostic(nouter)
                if expect_info:
                    diagnostic_ok = semantic and rendered_semantic and bool(stderr_text.strip())
                else:
                    # For wrapper help, the isolated current-request stderr is authoritative.
                    # The visible viewport still contains earlier requests' diagnostics in
                    # scrollback, so scanning the whole viewport would misattribute them.
                    diagnostic_ok = not semantic
                self.save(f"meta-info-{label}.stderr", stderr_bytes)
                self.save(f"meta-info-{label}.status.txt", status_text + "\n")
                result = {
                    "label": label,
                    "status": status,
                    "status_text": status_text,
                    "stderr_text": stderr_text,
                    "stderr_sha256": hashlib.sha256(stderr_bytes).hexdigest(),
                    "diagnostic_semantic_stderr": semantic,
                    "diagnostic_semantic_rendered": rendered_semantic,
                    "diagnostic_acceptance": diagnostic_ok,
                    "shell_marker_pane": shell_marker in npane,
                    "shell_marker_outer": shell_marker in nouter,
                    "done_marker_pane": done_marker in npane,
                    "done_marker_outer": done_marker in nouter,
                    "pane_text": last_pane,
                    "outer": last_outer,
                }
                self.save(
                    f"meta-info-{label}-return.json",
                    json.dumps(result, indent=2, default=str) + "\n",
                )
                return result
            deadline.sleep(0.5)
        self.save(f"meta-info-{label}-timeout-pane.txt", last_pane)
        self.save(f"meta-info-{label}-timeout-outer.txt", last_outer)
        raise SetupError(
            f"META-INFO {label} return marker/status/diagnostic did not establish within 30s"
        )

    def invoke_info(
        self,
        origin: Origin,
        state: dict[str, Any],
        baseline: dict[str, Any],
        label: str,
        argv: list[str],
    ) -> dict[str, Any]:
        stderr_path, status_path = self._request_paths(label)
        command = self._request_command(argv, label, stderr_path, status_path)
        self.save(f"meta-info-{label}-argv.json", json.dumps(argv, indent=2) + "\n")
        self.save(f"meta-info-{label}-submitted-command.txt", command + "\n")
        self.submit_line(origin, command, f"meta-info-{label}")
        returned = self.wait_request_return(origin, label, status_path, stderr_path, True)
        post1 = self.capture_observation(f"{label}-post1", origin, state)
        time.sleep(1.15)
        post2 = self.capture_observation(f"{label}-post2", origin, state)
        checks = {
            "diagnostic_clear": bool(returned["diagnostic_acceptance"]),
            "nonzero_status": returned["status"] != 0,
            "shell_usable_followup_pane_outer": bool(
                returned["shell_marker_pane"]
                and returned["shell_marker_outer"]
                and returned["done_marker_pane"]
                and returned["done_marker_outer"]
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
        result = {
            "label": label,
            "argv": argv,
            "returned": {
                key: value
                for key, value in returned.items()
                if key not in ("pane_text", "outer")
            },
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save(
            f"meta-info-{label}-outcome.json",
            json.dumps(result, indent=2, default=str) + "\n",
        )
        if not result["matched"]:
            raise AssertionError(
                f"META-INFO {label} outcome mismatch: "
                + json.dumps({k: v for k, v in checks.items() if not v}, default=str)
            )
        return result

    def invoke_wrapper_help(self, origin: Origin, label: str = "wrapper_help") -> dict[str, Any]:
        stderr_path, status_path = self._request_paths(label)
        command = self._request_command(["help"], label, stderr_path, status_path)
        self.save(f"meta-info-{label}-submitted-command.txt", command + "\n")
        self.submit_line(origin, command, f"meta-info-{label}")
        returned = self.wait_request_return(origin, label, status_path, stderr_path, False)
        pane_norm = self.normalized(returned["pane_text"]).lower()
        outer_norm = self.normalized(returned["outer"]).lower()
        usage = {}
        for role, tokens in HELP_USAGE_TOKENS.items():
            usage[role] = {
                "tokens": list(tokens),
                "pane": all(token.lower() in pane_norm for token in tokens),
                "outer": all(token.lower() in outer_norm for token in tokens),
            }
        all_usage = all(value["pane"] and value["outer"] for value in usage.values())
        checks = {
            "status_zero": returned["status"] == 0,
            "not_info_rejection": bool(returned["diagnostic_acceptance"]),
            "wrapper_usage_all_roles_pane_outer": all_usage,
            "shell_usable_followup_pane_outer": bool(
                returned["shell_marker_pane"]
                and returned["shell_marker_outer"]
                and returned["done_marker_pane"]
                and returned["done_marker_outer"]
            ),
        }
        result = {
            "label": label,
            "argv": ["help"],
            "returned": {
                key: value
                for key, value in returned.items()
                if key not in ("pane_text", "outer")
            },
            "usage": usage,
            "checks": checks,
            "matched": all(checks.values()),
        }
        self.save(
            "meta-info-wrapper-help-outcome.json",
            json.dumps(result, indent=2, default=str) + "\n",
        )
        if not result["matched"]:
            raise AssertionError(
                "META-INFO wrapper help outcome mismatch: "
                + json.dumps({k: v for k, v in checks.items() if not v}, default=str)
            )
        return result
