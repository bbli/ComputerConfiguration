"""META-MAINTENANCE: maintenance/export requests reject before native effects.

Builds on the retained real Herdr/Neovim/controlled-pi MODE-PRINT harness. The
origin shell has genuine TTY fds, one live run A is locally detached, and
independently completed default/explicit pi maintenance and export requests
are compared against stable public/private/process/fixture/config state in
bounded post-return windows.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import time
from pathlib import Path
from typing import Any

from tests.hp.mode_print_support import ModePrintRuntime
from tests.hp.place_a_support import Deadline, Origin, SetupError, _live_process, strip_ansi


class MetaMaintenanceRuntime(ModePrintRuntime):
    def __init__(self, repo_root: Path, capture_dir: Path):
        super().__init__(repo_root, capture_dir)
        self.maint_dir = self.private / "meta-maintenance"
        self.maint_dir.mkdir(mode=0o700)
        self.export_dir = self.maint_dir / "exports"
        self.export_dir.mkdir(mode=0o700)
        self.export_targets = {
            "default_export": self.export_dir / "default-export.txt",
            "default_export_after_pair": self.export_dir / "after-pair-export.txt",
            "explicit_export": self.export_dir / "explicit-export.txt",
        }
        for path in self.export_targets.values():
            if path.exists():
                raise SetupError(f"META-MAINTENANCE export target exists before request: {path}")
        self.native_config_roots = [
            self.private / "pi-agent",
            self.private / "home" / ".pi",
            self.private / "xdg_config" / "pi",
        ]
        sentinel = {
            "fixture": "META_MAINTENANCE_CONFIG_SENTINEL",
            "defaultProvider": "fixture-native-provider",
            "defaultModel": "fixture-native-model",
        }
        for root in self.native_config_roots:
            root.mkdir(parents=True, mode=0o700, exist_ok=True)
            root.chmod(0o700)
            settings = root / "settings.json"
            settings.write_text(json.dumps(sentinel, sort_keys=True) + "\n", encoding="utf-8")
            settings.chmod(0o600)
        self._prepare_maintenance_fixture()
        self._write_maintenance_identity()

    def _prepare_maintenance_fixture(self) -> None:
        source = self.fixture_pi.read_text(encoding="utf-8")
        marker = "for line in sys.stdin:\n"
        if marker not in source:
            raise SetupError("controlled pi fixture lacks expected interactive loop")
        insertion = (
            "maint_tokens = {'config', 'install', 'remove', 'update', 'list', '--export'}\n"
            "if any(arg in maint_tokens for arg in sys.argv[1:]):\n"
            "    print(f'CLIPI_UNEXPECTED_MAINTENANCE:{token}', flush=True)\n"
            "    sys.exit(99)\n"
        )
        source = source.replace(marker, insertion + marker, 1)
        self.fixture_pi.write_text(source, encoding="utf-8")
        self.fixture_pi.chmod(0o755)
        self.fixture_source = self.fixture_pi.read_text(encoding="utf-8")

    def _write_maintenance_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "meta_maintenance_support.py",
            self.repo / "tests" / "hp" / "test_meta_maintenance.py",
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
            "meta-maintenance-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "meta_maintenance_files_sha256": extra,
                    "scenario": "META-MAINTENANCE",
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
    def has_maintenance_diagnostic(text: str) -> bool:
        lowered = text.lower()
        return "native pi" in lowered and (
            "maintenance" in lowered or "export" in lowered
        )

    def establish_shell_tty_context(self, origin: Origin) -> dict[str, Any]:
        probe = self.maint_dir / "shell-tty-context.txt"
        command = (
            f"exec 3> {shlex.quote(str(probe))}; "
            "if [ -t 0 ]; then a=tty; else a=non-tty; fi; "
            "if [ -t 1 ]; then b=tty; else b=non-tty; fi; "
            "if [ -t 2 ]; then c=tty; else c=non-tty; fi; "
            "printf 'stdin=%s stdout=%s stderr=%s\\n' \"$a\" \"$b\" \"$c\" >&3; "
            "exec 3>&-"
        )
        self.submit_line(origin, command, "meta-maintenance-shell-tty-probe")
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

    def native_config_snapshot(self) -> dict[str, Any]:
        snapshot: dict[str, Any] = {}
        for root in self.native_config_roots:
            label = str(root.relative_to(self.private))
            if not root.exists():
                snapshot[label] = {"exists": False}
                continue
            entries: dict[str, Any] = {}
            for path in sorted(root.rglob("*")):
                relative = str(path.relative_to(self.private))
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode):
                    entries[relative] = {"symlink": os.readlink(path)}
                elif stat.S_ISDIR(info.st_mode):
                    entries[relative + "/"] = {"mode": stat.S_IMODE(info.st_mode)}
                elif stat.S_ISREG(info.st_mode):
                    entries[relative] = {
                        "mode": stat.S_IMODE(info.st_mode),
                        "size": info.st_size,
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    }
                else:
                    entries[relative] = {"other_mode": stat.S_IMODE(info.st_mode)}
            snapshot[label] = {"exists": True, "entries": entries}
        return snapshot

    def export_target_state(self) -> dict[str, Any]:
        return {
            name: {
                "path": str(path),
                "exists": path.exists(),
            }
            for name, path in self.export_targets.items()
        }

    def maintenance_fixture_records(self) -> list[dict[str, Any]]:
        records = []
        for path in sorted(self.records.glob("record-*.json")):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            records.append(
                {
                    "name": path.name,
                    "pid": value.get("pid"),
                    "start": value.get("start"),
                    "argv": value.get("argv"),
                    "cwd": value.get("cwd"),
                    "stdin_isatty": value.get("stdin_isatty"),
                    "stdout_isatty": value.get("stdout_isatty"),
                    "stderr_isatty": value.get("stderr_isatty"),
                    "script": value.get("script"),
                    "exe": value.get("exe"),
                }
            )
        return records

    def capture_observation(
        self, label: str, origin: Origin, state: dict[str, Any]
    ) -> dict[str, Any]:
        public = self.public_state(label, origin)
        stable_private = self.stable_private()
        processes = self.owned_hp_processes()
        records = self.maintenance_fixture_records()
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
            "native_config": self.native_config_snapshot(),
            "export_targets": self.export_target_state(),
        }
        self.save(
            f"meta-maintenance-{label}-observation.json",
            json.dumps(observation, indent=2, default=str) + "\n",
        )
        return observation

    def _request_paths(self, label: str) -> tuple[Path, Path]:
        return self.maint_dir / f"{label}.stderr", self.maint_dir / f"{label}.status"

    def _request_command(
        self, argv: list[str], label: str, stderr_path: Path, status_path: Path
    ) -> str:
        hp_command = shlex.join([self.hp_bin, *argv])
        return (
            f"{hp_command} 2> {shlex.quote(str(stderr_path))}; rc=$?; "
            f"cat {shlex.quote(str(stderr_path))} >&2; "
            f"printf '%s\\n' \"$rc\" > {shlex.quote(str(status_path))}; "
            "printf '__HP_METAMAINT_SHELL_%s=%s\\n' "
            f"{shlex.quote(label)} 'accepted'; "
            "printf '__HP_METAMAINT_%s_DONE__\\n' "
            f"{shlex.quote(label)}"
        )

    def wait_request_return(
        self,
        origin: Origin,
        label: str,
        status_path: Path,
        stderr_path: Path,
    ) -> dict[str, Any]:
        shell_marker = f"__HP_METAMAINT_SHELL_{label}=accepted"
        done_marker = f"__HP_METAMAINT_{label}_DONE__"
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        last_pane = ""
        last_outer = ""
        while deadline.remaining() > 0:
            index += 1
            _, last_pane = self.pane_read(
                f"meta-maintenance-{label}-wait-{index:02}-pane", origin.pane_id, fmt="text"
            )
            outer_result = self.tmux_capture(
                f"meta-maintenance-{label}-wait-{index:02}-outer", allow_failure=True
            )
            last_outer = outer_result.stdout.decode("utf-8", "replace")
            npane = self.normalized(last_pane)
            nouter = self.normalized(last_outer)
            status_ready = status_path.is_file() and status_path.stat().st_size > 0
            stderr_ready = stderr_path.is_file()
            pane_markers = shell_marker in npane and done_marker in npane
            outer_markers = shell_marker in nouter and done_marker in nouter
            self.log(
                f"meta-maintenance {label} wait index={index} status={status_ready} "
                f"stderr={stderr_ready} pane_markers={pane_markers} outer_markers={outer_markers}"
            )
            if status_ready and stderr_ready and pane_markers and outer_markers:
                status_text = status_path.read_text(encoding="utf-8", errors="replace").strip()
                try:
                    status = int(status_text)
                except ValueError:
                    raise SetupError(
                        f"META-MAINTENANCE {label} status witness is not an integer: {status_text!r}"
                    )
                stderr_bytes = stderr_path.read_bytes()
                stderr_text = stderr_bytes.decode("utf-8", "replace")
                semantic = self.has_maintenance_diagnostic(stderr_text)
                rendered_semantic = self.has_maintenance_diagnostic(npane) and self.has_maintenance_diagnostic(nouter)
                diagnostic_ok = semantic and rendered_semantic and bool(stderr_text.strip())
                self.save(f"meta-maintenance-{label}.stderr", stderr_bytes)
                self.save(f"meta-maintenance-{label}.status.txt", status_text + "\n")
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
                    f"meta-maintenance-{label}-return.json",
                    json.dumps(result, indent=2, default=str) + "\n",
                )
                return result
            deadline.sleep(0.5)
        self.save(f"meta-maintenance-{label}-timeout-pane.txt", last_pane)
        self.save(f"meta-maintenance-{label}-timeout-outer.txt", last_outer)
        raise SetupError(
            f"META-MAINTENANCE {label} return marker/status/diagnostic did not establish within 30s"
        )

    def invoke_maintenance(
        self,
        origin: Origin,
        state: dict[str, Any],
        baseline: dict[str, Any],
        label: str,
        argv: list[str],
    ) -> dict[str, Any]:
        stderr_path, status_path = self._request_paths(label)
        command = self._request_command(argv, label, stderr_path, status_path)
        self.save(f"meta-maintenance-{label}-argv.json", json.dumps(argv, indent=2) + "\n")
        self.save(f"meta-maintenance-{label}-submitted-command.txt", command + "\n")
        self.submit_line(origin, command, f"meta-maintenance-{label}")
        returned = self.wait_request_return(origin, label, status_path, stderr_path)
        post1 = self.capture_observation(f"{label}-post1", origin, state)
        time.sleep(1.15)
        post2 = self.capture_observation(f"{label}-post2", origin, state)
        baseline_exports_absent = all(
            not value["exists"] for value in baseline["export_targets"].values()
        )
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
            "native_config_post1_preserved": post1["native_config"] == baseline["native_config"],
            "native_config_post2_preserved": post2["native_config"] == baseline["native_config"],
            "baseline_export_targets_absent": baseline_exports_absent,
            "export_targets_post1_absent": post1["export_targets"] == baseline["export_targets"],
            "export_targets_post2_absent": post2["export_targets"] == baseline["export_targets"],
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
            f"meta-maintenance-{label}-outcome.json",
            json.dumps(result, indent=2, default=str) + "\n",
        )
        if not result["matched"]:
            raise AssertionError(
                f"META-MAINTENANCE {label} outcome mismatch: "
                + json.dumps({k: v for k, v in checks.items() if not v}, default=str)
            )
        return result
