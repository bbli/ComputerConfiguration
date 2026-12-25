"""CLI-OTHER: explicit non-pi executable selection and ordered argv forwarding."""
from __future__ import annotations

import hashlib
import json
import secrets
import shlex
import subprocess
from pathlib import Path
from typing import Any

from tests.hp.cli_pi_support import CliPiRuntimeMixin
from tests.hp.place_a_support import SetupError


class CliOtherRuntimeMixin(CliPiRuntimeMixin):
    """CLI-OTHER fixture and observations reusing the real retained harness."""

    def _init_cli_pi(self) -> None:
        self.cwd = self.private / "caller-cwd"
        self.cwd.mkdir(mode=0o700)
        self.operand_name = "operand file.txt"
        self.operand = self.cwd / self.operand_name
        self.operand.write_text("CLI-OTHER relative file operand\n", encoding="utf-8")
        self.caller_bin = self.private / "caller-bin"
        self.caller_bin.mkdir(mode=0o700)
        self.records = self.private / "records"
        self.records.mkdir(mode=0o700)
        self.decoy_bin = self.private / "decoy-bin"
        self.decoy_bin.mkdir(mode=0o700)
        self.decoy_invoked = self.private / "decoy-invoked"
        self.sentinel = self.private / "sentinel-must-not-exist"
        self.token = secrets.token_hex(6)
        self.token_file = self.private / "codex-token"
        self.token_file.write_text(self.token + "\n", encoding="utf-8")
        self.token_file.chmod(0o600)
        self.fixture_pi = self.caller_bin / "codex"
        self.fixture_pi.write_text(
            "#!/usr/bin/python3\n"
            "import json, os, pathlib, sys\n"
            "pid = os.getpid()\n"
            "tail = pathlib.Path(f'/proc/{pid}/stat').read_text().split(') ', 1)[1].split()\n"
            "start = tail[19]\n"
            "token = pathlib.Path(os.environ['CLIOTHER_FIXTURE_TOKEN_FILE']).read_text().strip()\n"
            "record_dir = pathlib.Path(os.environ['CLIOTHER_FIXTURE_RECORD_DIR'])\n"
            "record = {'pid': pid, 'start': start, 'argv': sys.argv, 'cwd': os.getcwd(),\n"
            "          'stdin_isatty': os.isatty(0), 'stdout_isatty': os.isatty(1),\n"
            "          'stderr_isatty': os.isatty(2), 'exe': sys.executable,\n"
            "          'script': sys.argv[0], 'token_is_argv': token in sys.argv}\n"
            "tmp = record_dir / f'.record-{pid}'\n"
            "tmp.write_text(json.dumps(record) + '\\n')\n"
            "os.replace(tmp, record_dir / f'record-{pid}.json')\n"
            "print(f'CLIOTHER_READY:{token}:PID={pid}:START={start}', flush=True)\n"
            "for line in sys.stdin:\n"
            "    value = line.rstrip('\\r\\n')\n"
            "    if value:\n"
            "        print(f'CLIOTHER_ECHO:{token}:{value}', flush=True)\n",
            encoding="utf-8",
        )
        self.fixture_pi.chmod(0o755)
        self.decoy_pi = self.decoy_bin / "pi"
        self.decoy_pi.write_text(
            "#!/bin/sh\n"
            f"printf 'DECOY-PI-SHOULD-NOT-RUN\\n' > {shlex.quote(str(self.decoy_invoked))}\n"
            "exit 93\n",
            encoding="utf-8",
        )
        self.decoy_pi.chmod(0o755)
        self.server_path = str(self.decoy_bin) + ":" + self.minimal_path
        self.clean_env["PATH"] = self.server_path
        self.argsv = [
            "--profile", "fixture-profile",
            "--",
            "--label", self.operand_name,
            f"prompt with spaces; touch {self.sentinel}",
        ]
        self.fixture_source = self.fixture_pi.read_text(encoding="utf-8")
        self.shell_probe = self.private / "shell-other-resolution"
        self.cwd_probe = self.private / "shell-cwd-resolution"

    def _write_cli_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "cli_other_support.py",
            self.repo / "tests" / "hp" / "test_cli_other.py",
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
            "cli-other-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "cli_other_files_sha256": extra,
                    "scenario": "CLI-OTHER",
                },
                indent=2,
            ) + "\n",
        )

    def prepare_caller_shell(self, origin) -> dict[str, Any]:
        export = (
            f"export PATH={shlex.quote(str(self.caller_bin))}:$PATH "
            f"CLIOTHER_FIXTURE_TOKEN_FILE={shlex.quote(str(self.token_file))} "
            f"CLIOTHER_FIXTURE_RECORD_DIR={shlex.quote(str(self.records))} && "
            f"command -v codex > {shlex.quote(str(self.shell_probe))} && "
            f"pwd > {shlex.quote(str(self.cwd_probe))}"
        )
        self.submit_line(origin, export, "prepare-caller-shell")
        from tests.hp.place_a_support import Deadline
        import os, time
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            if self.shell_probe.is_file() and self.cwd_probe.is_file():
                break
            deadline.sleep(0.25)
        else:
            self.tmux_capture("prepare-shell-timeout", allow_failure=True)
            raise SetupError("caller shell did not resolve codex/cwd probe within 30s")
        resolved = self.shell_probe.read_text(encoding="utf-8").strip()
        resolved_cwd = self.cwd_probe.read_text(encoding="utf-8").strip()
        proc_cwd = None
        job_pid = (getattr(self, "callback", None) or {}).get("job_pid")
        if job_pid:
            try:
                proc_cwd = os.readlink(f"/proc/{job_pid}/cwd")
            except OSError:
                proc_cwd = None
        info = {
            "resolved_other": resolved,
            "expected_other": str(self.fixture_pi),
            "resolved_basename": Path(resolved).name,
            "expected_basename": "codex",
            "shell_resolved_cwd": resolved_cwd,
            "expected_cwd": str(self.cwd),
            "job_pid": job_pid,
            "proc_cwd": proc_cwd,
            "operand_exists": self.operand.is_file(),
            "server_has_caller_bin": str(self.caller_bin) in self.server_path,
            "decoy_invoked_before": self.decoy_invoked.exists(),
            "sentinel_exists_before": self.sentinel.exists(),
            "intended_remaining_argv": self.argsv,
            "intended_internal_separator_index": self.argsv.index("--"),
        }
        self.save("stage1-shell-context.json", json.dumps(info, indent=2) + "\n")
        if (
            resolved != str(self.fixture_pi)
            or Path(resolved).name == "pi"
            or Path(resolved).name != "codex"
            or resolved_cwd != str(self.cwd)
            or not info["operand_exists"]
            or info["server_has_caller_bin"]
            or info["decoy_invoked_before"]
            or info["sentinel_exists_before"]
        ):
            raise SetupError(f"caller shell context not established: {info}")
        return info

    def build_hp_command(self) -> str:
        command = shlex.join([self.hp_bin, "run", "codex", *self.argsv])
        self.save("intended-argv.json", json.dumps(self.argsv, indent=2) + "\n")
        self.save("intended-other.json", json.dumps({"executable_arg": "codex", "args": self.argsv}, indent=2) + "\n")
        return command
