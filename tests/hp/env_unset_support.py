"""ENV-UNSET: an absent caller application variable is not resurrected."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shlex
import subprocess
from pathlib import Path
from typing import Any

from tests.hp.label_support import expected_backing_label
from tests.hp.cli_pi_support import CliPiRuntimeMixin
from tests.hp.place_a_support import (
    Deadline,
    SetupError,
    _live_process,
    _json_envelope,
    strip_ansi,
)


K = "ENVUNSET_K"


def _sha(value: str | None) -> str | None:
    if value is None:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _cmdline_bytes(pid: int) -> bytes | None:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None


class EnvUnsetRuntimeMixin(CliPiRuntimeMixin):
    def _init_env_unset(self) -> None:
        self._init_cli_pi()
        self.stale_value = f"server-stale-envunset-{secrets.token_hex(12)}"
        self.server_stale = {K: self.stale_value}
        self.clean_env[K] = self.stale_value
        self.server_stub_argv = [
            "--provider", "fixture-provider",
            "--model", "fixture/model-envunset",
            "fixture-operand.txt",
        ]
        self.argsv = list(self.server_stub_argv)
        self.fixture_pi.write_text(
            "#!/usr/bin/python3\n"
            "import hashlib, json, os, pathlib, sys\n"
            "pid = os.getpid()\n"
            "tail = pathlib.Path(f'/proc/{pid}/stat').read_text().split(') ', 1)[1].split()\n"
            "start = tail[19]\n"
            "key = 'ENVUNSET_K'\n"
            "present = key in os.environ\n"
            "raw = os.environ.get(key)\n"
            "record = {'pid': pid, 'start': start, 'argv': sys.argv, 'cwd': os.getcwd(),\n"
            "          'stdin_isatty': os.isatty(0), 'stdout_isatty': os.isatty(1),\n"
            "          'stderr_isatty': os.isatty(2), 'exe': sys.executable,\n"
            "          'script': sys.argv[0], 'k_key': key, 'k_present': present,\n"
            "          'k_empty_string': bool(present and raw == ''),\n"
            "          'k_sha256': (hashlib.sha256(raw.encode()).hexdigest() if present else None)}\n"
            "record_dir = pathlib.Path(os.environ['CLIPI_FIXTURE_RECORD_DIR'])\n"
            "tmp = record_dir / f'.record-{pid}'\n"
            "fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)\n"
            "with os.fdopen(fd, 'w') as f: f.write(json.dumps(record) + '\\n')\n"
            "os.replace(tmp, record_dir / f'record-{pid}.json')\n"
            "token = pathlib.Path(os.environ['CLIPI_FIXTURE_TOKEN_FILE']).read_text().strip()\n"
            "print(f'ENVUNSET_READY:{token}:PID={pid}:START={start}', flush=True)\n"
            "for line in sys.stdin:\n"
            "    value = line.rstrip('\\r\\n')\n"
            "    if value:\n"
            "        print(f'ENVUNSET_ECHO:{token}:{value}', flush=True)\n",
            encoding="utf-8",
        )
        self.fixture_pi.chmod(0o755)
        self.fixture_source = self.fixture_pi.read_text(encoding="utf-8")
        self.probe_file = self.private / "caller-k-probe.txt"
        self.raw_fixture_record: dict[str, Any] | None = None
        self.hp_error_file = self.private / "hp-client.stderr"
        self._ready_marker = ""
        self._echo_marker = ""

    def _write_env_unset_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "env_unset_support.py",
            self.repo / "tests" / "hp" / "test_env_unset.py",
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
            "env-unset-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "env_unset_files_sha256": extra,
                    "scenario": "ENV-UNSET",
                },
                indent=2,
            )
            + "\n",
        )

    def save_server_stale_baseline(self) -> dict[str, Any]:
        redacted = {
            "setup_env_source": "clean_env passed to tmux new-session for owned named server",
            "key": K,
            "server_stale_present": True,
            "server_stale_sha256": _sha(self.stale_value),
            "server_stale_len": len(self.stale_value),
            "caller_absence_setup": "origin shell explicitly unsets K; shell probe distinguishes unset from empty",
            "server_path_has_caller_bin": str(self.caller_bin) in self.server_path,
            "caller_bin": str(self.caller_bin),
        }
        self.save("stage1-server-stale-env.json", json.dumps(redacted, indent=2) + "\n")
        return redacted

    def observe_owned_server_environment(self) -> dict[str, Any]:
        result = self.tmux_command(
            "server-env-pane-pid",
            ["list-panes", "-t", self.tmux_session_id or "", "-F", "#{pane_pid}"],
            allow_failure=True,
        )
        pane_pid = None
        if result.returncode == 0:
            lines = result.stdout.decode("utf-8", "replace").strip().splitlines()
            if lines and lines[0].strip().isdigit():
                pane_pid = int(lines[0].strip())
        processes = []
        if pane_pid:
            cmdline = _cmdline_bytes(pane_pid) or b""
            if b"herdr" in cmdline:
                try:
                    raw = Path(f"/proc/{pane_pid}/environ").read_bytes()
                except OSError:
                    raw = b""
                env = {}
                for item in raw.split(b"\0"):
                    if b"=" in item:
                        key, value = item.split(b"=", 1)
                        env[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
                try:
                    start = Path(f"/proc/{pane_pid}/stat").read_text().split(") ", 1)[1].split()[19]
                except (OSError, IndexError):
                    start = None
                processes.append({
                    "pid": pane_pid,
                    "start": start,
                    "cmdline_sha256": _sha(" ".join(
                        part.decode("utf-8", "replace") for part in cmdline.split(b"\0") if part
                    )),
                    "selected_key": {
                        "present": K in env,
                        "sha256": _sha(env.get(K)),
                        "matches_setup_stale": env.get(K) == self.stale_value,
                    },
                })
        payload = {"pane_pid": pane_pid, "owned_herdr_processes": processes}
        self.save("stage1-owned-server-environ.json", json.dumps(payload, indent=2) + "\n")
        return payload

    def prepare_env_unset_shell(self, origin) -> dict[str, Any]:
        export = (
            f"export PATH={shlex.quote(str(self.caller_bin))}:$PATH "
            f"CLIPI_FIXTURE_TOKEN_FILE={shlex.quote(str(self.token_file))} "
            f"CLIPI_FIXTURE_RECORD_DIR={shlex.quote(str(self.records))}; "
            f"unset {K}; "
            "{ if [ \"${%s+x}\" = x ]; then printf 'PRESENT\\n'; else printf 'ABSENT\\n'; fi; "
            "command -v pi; pwd; } " % K
            + f"> {shlex.quote(str(self.probe_file))}"
        )
        self.submit_line(origin, export, "prepare-env-unset-shell")
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            if self.probe_file.is_file() and self.probe_file.read_text(encoding="utf-8").count("\n") >= 3:
                break
            deadline.sleep(0.25)
        else:
            self.tmux_capture("prepare-env-unset-shell-timeout", allow_failure=True)
            raise SetupError("caller shell K absence probe did not appear within 30s")
        self.probe_file.chmod(0o600)
        lines = self.probe_file.read_text(encoding="utf-8").splitlines()
        if len(lines) < 3:
            raise SetupError("caller shell K absence probe was incomplete")
        k_status, resolved_pi, resolved_cwd = lines[0].strip(), lines[1].strip(), lines[2].strip()
        job_pid = (getattr(self, "callback", None) or {}).get("job_pid")
        proc_cwd = None
        if job_pid:
            try:
                proc_cwd = os.readlink(f"/proc/{job_pid}/cwd")
            except OSError:
                proc_cwd = None
        info = {
            "k_status": k_status,
            "k_genuinely_absent": k_status == "ABSENT",
            "empty_string_distinguished": k_status != "",
            "resolved_pi": resolved_pi,
            "expected_pi": str(self.fixture_pi),
            "shell_resolved_cwd": resolved_cwd,
            "expected_cwd": str(self.cwd),
            "job_pid": job_pid,
            "proc_cwd": proc_cwd,
            "server_has_caller_bin": str(self.caller_bin) in self.server_path,
            "decoy_invoked_before": self.decoy_invoked.exists(),
            "k_in_hp_arguments": K in json.dumps(self.argsv),
            "stale_in_fixture_source": self.stale_value in self.fixture_source,
        }
        self.save("stage1-caller-absent-context.json", json.dumps(info, indent=2) + "\n")
        if not all([
            info["k_genuinely_absent"],
            info["empty_string_distinguished"],
            resolved_pi == str(self.fixture_pi),
            resolved_cwd == str(self.cwd),
            not info["server_has_caller_bin"],
            not info["decoy_invoked_before"],
            not info["k_in_hp_arguments"],
            not info["stale_in_fixture_source"],
        ]):
            raise SetupError("ENV-UNSET caller absence context not established: " + json.dumps(info, indent=2))
        return info

    def build_hp_command(self) -> str:
        command = shlex.join([self.hp_bin, *self.argsv])
        self.save("intended-argv.json", json.dumps(self.argsv, indent=2) + "\n")
        return command + " 2> " + shlex.quote(str(self.hp_error_file))

    def wait_env_fixture_record(self) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            records = sorted(self.records.glob("record-*.json"))
            if len(records) == 1:
                try:
                    raw = json.loads(records[0].read_text(encoding="utf-8"))
                except ValueError:
                    raw = None
                if isinstance(raw, dict):
                    self.raw_fixture_record = raw
                    redacted = {
                        "pid": raw.get("pid"),
                        "start": raw.get("start"),
                        "argv": raw.get("argv"),
                        "cwd": raw.get("cwd"),
                        "script": raw.get("script"),
                        "exe": raw.get("exe"),
                        "stdin_isatty": raw.get("stdin_isatty"),
                        "stdout_isatty": raw.get("stdout_isatty"),
                        "stderr_isatty": raw.get("stderr_isatty"),
                        "k_key": raw.get("k_key"),
                        "k_present": raw.get("k_present"),
                        "k_empty_string": raw.get("k_empty_string"),
                        "k_sha256": raw.get("k_sha256"),
                    }
                    self.save("fixture-record-redacted.json", json.dumps(redacted, indent=2) + "\n")
                    return redacted
            self.log(f"fixture-record wait index={index} count={len(records)}")
            deadline.sleep(0.25)
        self.tmux_capture("fixture-record-timeout", allow_failure=True)
        raise SetupError("controlled env-unset fixture startup record did not appear within 30s")

    def observe_env_invocation(self, origin, redacted: dict[str, Any]) -> dict[str, Any]:
        raw = self.raw_fixture_record
        if not isinstance(raw, dict):
            raise SetupError("raw private fixture record unavailable")
        pid = int(raw["pid"])
        start = str(raw["start"])
        proc_live = _live_process(pid, start)
        observed_cmdline = [
            part.decode("utf-8", "replace")
            for part in (_cmdline_bytes(pid) or b"").split(b"\0") if part
        ]
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = None
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            exe = None
        ready = self.hp_state["ready"]
        child = ready.get("child", {})
        expected_record_argv = [str(self.fixture_pi), *self.argsv]
        k_present = raw.get("k_present") is True
        k_empty = raw.get("k_empty_string") is True
        k_sha = raw.get("k_sha256")
        facts = {
            "pid": pid,
            "start": start,
            "proc_live": proc_live,
            "proc_cwd": cwd,
            "proc_exe": exe,
            "proc_cmdline": observed_cmdline,
            "record_argv": raw.get("argv"),
            "expected_record_argv": expected_record_argv,
            "record_cwd": raw.get("cwd"),
            "record_tty": {
                "stdin": raw.get("stdin_isatty"),
                "stdout": raw.get("stdout_isatty"),
                "stderr": raw.get("stderr_isatty"),
            },
            "k_key": raw.get("k_key"),
            "k_present": k_present,
            "k_empty_string": k_empty,
            "k_sha256": k_sha,
            "k_matches_server_stale": (_sha(self.stale_value) == k_sha),
            "hp_child": child,
            "hp_child_matches": child.get("pid") == pid and str(child.get("start")) == start,
            "expected_cwd": str(self.cwd),
            "expected_fixture_pi": str(self.fixture_pi),
            "decoy_invoked": self.decoy_invoked.exists(),
            "origin_pane": origin.pane_id,
        }
        ok = all([
            proc_live,
            cwd is not None and Path(cwd).resolve() == self.cwd.resolve(),
            observed_cmdline == ["/usr/bin/python3", str(self.fixture_pi), *self.argsv],
            raw.get("argv") == expected_record_argv,
            Path(str(raw.get("cwd"))).resolve() == self.cwd.resolve(),
            raw.get("stdin_isatty") is True,
            raw.get("stdout_isatty") is True,
            raw.get("stderr_isatty") is True,
            raw.get("script") == str(self.fixture_pi),
            facts["hp_child_matches"],
            not facts["decoy_invoked"],
            not k_present,
            not k_empty,
            k_sha is None,
            not facts["k_matches_server_stale"],
        ])
        facts["matched"] = ok
        self.save("stage3-env-invocation.json", json.dumps(facts, indent=2) + "\n")
        if not ok:
            raise AssertionError("ENV-UNSET actual invocation environment differs: "
                                 + json.dumps(facts, indent=2, default=str))
        return facts

    def _layout_leaf(self, final: dict[str, Any], P: str) -> dict[str, Any] | None:
        root = final["layout_export"].get("layout", {}).get("root", {})
        def walk(node: dict[str, Any]) -> dict[str, Any] | None:
            if node.get("type") == "pane":
                return node if node.get("pane_id") == P else None
            return walk(node.get("first", {})) or walk(node.get("second", {}))
        return walk(root)

    def evaluate_stage4(self, origin, ready_summary, echo_summary, final) -> dict[str, Any]:
        run, ready = self.hp_state["run"], self.hp_state["ready"]
        P, B, W = run["pane_id"], run["tab_id"], origin.workspace_id
        leaf = self._layout_leaf(final, P)
        backing_tab = final["backing_tab"]
        backing_pane = final["backing_pane"]
        backing_process = final["backing_process"]
        checks = {
            "pane_belongs_workspace": backing_pane.get("workspace_id") == W,
            "pane_belongs_tab": backing_pane.get("tab_id") == B,
            "pane_terminal_matches": backing_pane.get("terminal_id") == run.get("terminal_id"),
            "tab_workspace_matches": backing_tab.get("workspace_id") == W,
            "tab_label_exact": backing_tab.get("label") == expected_backing_label(origin.label),
            "visible_outer_contains_label": expected_backing_label(origin.label) in strip_ansi(final["outer"]),
            "pane_process_supervisor_matches": backing_process.get("shell_pid") == ready["supervisor"]["pid"],
            "layout_command_matches": bool(leaf and leaf.get("command") == run.get("command")),
            "child_live": _live_process(ready["child"]["pid"], ready["child"]["start"]),
            "backing_contains_ready": self._ready_marker in final["backing_text"],
            "origin_contains_ready": self._ready_marker in final["origin_text"],
            "outer_contains_ready": self._ready_marker in strip_ansi(final["outer"]),
            "backing_contains_echo": self._echo_marker in final["backing_text"],
            "origin_contains_echo": self._echo_marker in final["origin_text"],
            "outer_contains_echo": self._echo_marker in strip_ansi(final["outer"]),
            "ready_marker_settled_all": bool(ready_summary.get("settled")),
            "echo_marker_settled_all": bool(echo_summary.get("settled")),
        }
        result = {"checks": checks, "matched": all(checks.values())}
        self.save("stage4-interactive-path.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise AssertionError("ENV-UNSET normal backing/client path differed: "
                                 + json.dumps(result, indent=2, default=str))
        return result
