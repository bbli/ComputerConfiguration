"""ENV-CALLER support: caller exported application environment and non-exposure."""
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
    _snapshot_from,
    _json_envelope,
    strip_ansi,
)


ENV_KEYS = ["PATH", "ENVCALLER_PROXY", "ENVCALLER_CUSTOM", "ENVCALLER_CREDENTIAL"]


def _sha(value: str | None) -> str | None:
    if value is None:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _cmdline_bytes(pid: int) -> bytes | None:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None


class EnvCallerRuntimeMixin(CliPiRuntimeMixin):
    def _init_env_caller(self) -> None:
        self._init_cli_pi()
        nonce = secrets.token_hex(10)
        self.caller_proxy = f"http://caller.invalid:{nonce[:4]}/proxy-{nonce}"
        self.caller_custom = f"caller-custom-{nonce}"
        self.caller_credential = f"envcaller-dummy-cred-{secrets.token_hex(16)}"
        self.server_proxy = f"http://server-stale.invalid:{nonce[:4]}/proxy-{nonce}"
        self.server_custom = f"server-stale-custom-{nonce}"
        self.server_credential = f"server-stale-dummy-cred-{nonce}"
        self.server_stale = {
            "ENVCALLER_PROXY": self.server_proxy,
            "ENVCALLER_CUSTOM": self.server_custom,
            "ENVCALLER_CREDENTIAL": self.server_credential,
        }
        self.caller_values = {
            "ENVCALLER_PROXY": self.caller_proxy,
            "ENVCALLER_CUSTOM": self.caller_custom,
            "ENVCALLER_CREDENTIAL": self.caller_credential,
        }
        self.caller_path = str(self.caller_bin) + ":" + self.minimal_path
        # Server/tmux inherits these stale values before the owned server starts.
        self.clean_env.update(self.server_stale)
        self.env_file = self.private / "caller-env.sh"
        lines = [
            f"export PATH={shlex.quote(self.caller_path)}",
            f"export ENVCALLER_PROXY={shlex.quote(self.caller_proxy)}",
            f"export ENVCALLER_CUSTOM={shlex.quote(self.caller_custom)}",
            f"export ENVCALLER_CREDENTIAL={shlex.quote(self.caller_credential)}",
            f"export CLIPI_FIXTURE_TOKEN_FILE={shlex.quote(str(self.token_file))}",
            f"export CLIPI_FIXTURE_RECORD_DIR={shlex.quote(str(self.records))}",
        ]
        self.env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.env_file.chmod(0o600)
        self.env_probe = self.private / "caller-env-probe.txt"
        # Real external executable named pi; it records raw selected values into
        # a private 0600 record, emits no credential, and stays interactive.
        script = (
            "#!/usr/bin/python3\n"
            "import json, os, pathlib, sys\n"
            "pid = os.getpid()\n"
            "tail = pathlib.Path(f'/proc/{pid}/stat').read_text().split(') ', 1)[1].split()\n"
            "start = tail[19]\n"
            "keys = ['PATH','ENVCALLER_PROXY','ENVCALLER_CUSTOM','ENVCALLER_CREDENTIAL']\n"
            "record = {'pid': pid, 'start': start, 'argv': sys.argv, 'cwd': os.getcwd(),\n"
            "          'stdin_isatty': os.isatty(0), 'stdout_isatty': os.isatty(1),\n"
            "          'stderr_isatty': os.isatty(2), 'exe': sys.executable,\n"
            "          'script': sys.argv[0], 'env': {k: os.environ.get(k) for k in keys},\n"
            "          'env_present': {k: (k in os.environ) for k in keys}}\n"
            "record_dir = pathlib.Path(os.environ['CLIPI_FIXTURE_RECORD_DIR'])\n"
            "tmp = record_dir / f'.record-{pid}'\n"
            "fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)\n"
            "with os.fdopen(fd, 'w') as f: f.write(json.dumps(record) + '\\n')\n"
            "os.replace(tmp, record_dir / f'record-{pid}.json')\n"
            "token = pathlib.Path(os.environ['CLIPI_FIXTURE_TOKEN_FILE']).read_text().strip()\n"
            "print(f'ENVCALLER_READY:{token}:PID={pid}:START={start}', flush=True)\n"
            "for line in sys.stdin:\n"
            "    value = line.rstrip('\\r\\n')\n"
            "    if value:\n"
            "        print(f'ENVCALLER_ECHO:{token}:{value}', flush=True)\n"
        )
        self.fixture_pi.write_text(script, encoding="utf-8")
        self.fixture_pi.chmod(0o755)
        self.fixture_source = self.fixture_pi.read_text(encoding="utf-8")
        self.env_file_text = self.env_file.read_text(encoding="utf-8")
        self.hp_error_file = self.private / "hp-client.stderr"
        self.raw_fixture_record: dict[str, Any] | None = None

    def _write_env_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "env_caller_support.py",
            self.repo / "tests" / "hp" / "test_env_caller.py",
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
            "env-caller-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "env_caller_files_sha256": extra,
                    "scenario": "ENV-CALLER",
                },
                indent=2,
            )
            + "\n",
        )

    def save_server_stale_baseline(self) -> dict[str, Any]:
        redacted = {
            "setup_env_source": "clean_env passed to tmux new-session for owned named server",
            "server_stale_keys": {
                key: {"present": True, "sha256": _sha(value), "len": len(value)}
                for key, value in self.server_stale.items()
            },
            "caller_distinct": {
                key: self.server_stale[key] != self.caller_values[key]
                for key in self.server_stale
            },
            "server_path_has_caller_bin": str(self.caller_bin) in self.server_path,
        }
        self.save("stage1-server-stale-env.json", json.dumps(redacted, indent=2) + "\n")
        if not all(redacted["caller_distinct"].values()):
            raise SetupError("caller/server environment contrast is not distinct")
        return redacted

    def observe_owned_server_environment(self) -> dict[str, Any]:
        """Read selected keys from positively owned tmux-pane descendants only."""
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
                        k, v = item.split(b"=", 1)
                        env[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
                try:
                    stat_tail = Path(f"/proc/{pane_pid}/stat").read_text().split(") ", 1)[1].split()
                    start = stat_tail[19]
                except (OSError, IndexError):
                    start = None
                processes.append({
                    "pid": pane_pid,
                    "start": start,
                    "cmdline_sha256": _sha(" ".join(
                        p.decode("utf-8", "replace") for p in cmdline.split(b"\0") if p
                    )),
                    "selected_keys": {
                        key: {
                            "present": key in env,
                            "sha256": _sha(env.get(key)),
                            "matches_setup_stale": env.get(key) == self.server_stale.get(key),
                        }
                        for key in self.server_stale
                    },
                })
        payload = {"pane_pid": pane_pid, "owned_herdr_processes": processes}
        self.save("stage1-owned-server-environ.json", json.dumps(payload, indent=2) + "\n")
        return payload

    def prepare_env_caller_shell(self, origin) -> dict[str, Any]:
        source_line = f". {shlex.quote(str(self.env_file))}"
        probe = (
            f"{source_line} && {{ printf '%s\\n' \"$PATH\"; "
            "printf '%s\\n' \"$ENVCALLER_PROXY\"; "
            "printf '%s\\n' \"$ENVCALLER_CUSTOM\"; "
            "printf '%s\\n' \"$ENVCALLER_CREDENTIAL\"; "
            "command -v pi; pwd; } "
            f"> {shlex.quote(str(self.env_probe))}"
        )
        self.submit_line(origin, probe, "prepare-env-caller-shell")
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            if self.env_probe.is_file() and self.env_probe.read_text(encoding="utf-8").count("\n") >= 6:
                break
            deadline.sleep(0.25)
        else:
            self.tmux_capture("prepare-env-shell-timeout", allow_failure=True)
            raise SetupError("caller shell environment probe did not appear within 30s")
        self.env_probe.chmod(0o600)
        lines = self.env_probe.read_text(encoding="utf-8").splitlines()
        if len(lines) < 6:
            raise SetupError("caller shell environment probe was incomplete")
        observed = {
            "PATH": lines[0],
            "ENVCALLER_PROXY": lines[1],
            "ENVCALLER_CUSTOM": lines[2],
            "ENVCALLER_CREDENTIAL": lines[3],
        }
        resolved_pi = lines[4].strip()
        resolved_cwd = lines[5].strip()
        caller_matches = all(observed[key] == self.caller_values[key] for key in self.caller_values)
        path_matches = observed["PATH"] == self.caller_path
        distinct_from_server = all(
            observed[key] != self.server_stale[key] for key in self.server_stale
        )
        job_pid = (getattr(self, "callback", None) or {}).get("job_pid")
        proc_cwd = None
        if job_pid:
            try:
                proc_cwd = os.readlink(f"/proc/{job_pid}/cwd")
            except OSError:
                proc_cwd = None
        info = {
            "resolved_pi": resolved_pi,
            "expected_pi": str(self.fixture_pi),
            "shell_resolved_cwd": resolved_cwd,
            "expected_cwd": str(self.cwd),
            "job_pid": job_pid,
            "proc_cwd": proc_cwd,
            "caller_values_match": caller_matches,
            "caller_path_matches": path_matches,
            "distinct_from_server": distinct_from_server,
            "observed_hashes": {key: _sha(observed[key]) for key in observed},
            "expected_hashes": {
                **{key: _sha(self.caller_values[key]) for key in self.caller_values},
                "PATH": _sha(self.caller_path),
            },
            "server_stale_hashes": {key: _sha(value) for key, value in self.server_stale.items()},
            "operand_exists": self.operand.is_file(),
            "server_has_caller_bin": str(self.caller_bin) in self.server_path,
            "decoy_invoked_before": self.decoy_invoked.exists(),
            "sentinel_exists_before": self.sentinel.exists(),
            "credential_in_fixture_source": self.caller_credential in self.fixture_source,
            "credential_in_hp_arguments": self.caller_credential in json.dumps(self.argsv),
        }
        self.save("stage1-caller-env-context.json", json.dumps(info, indent=2) + "\n")
        if not all([
            resolved_pi == str(self.fixture_pi),
            resolved_cwd == str(self.cwd),
            info["operand_exists"],
            not info["server_has_caller_bin"],
            not info["decoy_invoked_before"],
            not info["sentinel_exists_before"],
            caller_matches,
            path_matches,
            distinct_from_server,
            not info["credential_in_fixture_source"],
            not info["credential_in_hp_arguments"],
        ]):
            raise SetupError("ENV-CALLER caller shell environment context was not established: "
                             + json.dumps(info, indent=2))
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
                        "env_present": raw.get("env_present"),
                        "env_sha256": {
                            k: _sha((raw.get("env") or {}).get(k)) for k in ENV_KEYS
                        },
                    }
                    self.save("fixture-record-redacted.json", json.dumps(redacted, indent=2) + "\n")
                    return redacted
            self.log(f"fixture-record wait index={index} count={len(records)}")
            deadline.sleep(0.25)
        self.tmux_capture("fixture-record-timeout", allow_failure=True)
        raise SetupError("controlled env-caller fixture startup record did not appear within 30s")

    def observe_env_invocation(self, origin, redacted: dict[str, Any]) -> dict[str, Any]:
        raw = self.raw_fixture_record
        if not isinstance(raw, dict):
            raise SetupError("raw private fixture record unavailable")
        pid = int(raw["pid"])
        start = str(raw["start"])
        proc_live = _live_process(pid, start)
        cmdline_raw = _cmdline_bytes(pid) or b""
        observed_cmdline = [part.decode("utf-8", "replace") for part in cmdline_raw.split(b"\0") if part]
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = None
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            exe = None
        env_values = raw.get("env") or {}
        expected_record_argv = [str(self.fixture_pi), *self.argsv]
        ready = self.hp_state["ready"]
        child = ready.get("child", {})
        selected = {}
        for key in ENV_KEYS:
            expected = self.caller_path if key == "PATH" else self.caller_values[key]
            actual = env_values.get(key)
            selected[key] = {
                "present": key in env_values and actual is not None,
                "caller_match": actual == expected,
                "differs_from_server_stale": (key != "PATH" and actual != self.server_stale[key]),
                "sha256": _sha(actual),
                "expected_sha256": _sha(expected),
            }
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
            "selected_environment": selected,
            "hp_child": child,
            "hp_child_matches": child.get("pid") == pid and str(child.get("start")) == start,
            "expected_cwd": str(self.cwd),
            "expected_fixture_pi": str(self.fixture_pi),
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
            "credential_in_argv": self.caller_credential in json.dumps(raw.get("argv")),
            "credential_in_proc_cmdline": self.caller_credential in " ".join(observed_cmdline),
            "credential_in_fixture_source": self.caller_credential in self.fixture_source,
            "credential_in_hp_arguments": self.caller_credential in json.dumps(self.argsv),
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
            not facts["sentinel_exists"],
            not facts["credential_in_argv"],
            not facts["credential_in_proc_cmdline"],
            not facts["credential_in_fixture_source"],
            not facts["credential_in_hp_arguments"],
            all(item["present"] and item["caller_match"] and item["differs_from_server_stale"]
                for key, item in selected.items() if key != "PATH"),
            selected["PATH"]["present"] and selected["PATH"]["caller_match"],
        ])
        facts["matched"] = ok
        self.save("stage3-env-invocation.json", json.dumps(facts, indent=2) + "\n")
        if not ok:
            raise AssertionError("ENV-CALLER invocation environment differs: "
                                 + json.dumps(facts, indent=2, default=str))
        return facts

    def _layout_leaf(self, final: dict[str, Any], P: str) -> dict[str, Any] | None:
        root = final["layout_export"].get("layout", {}).get("root", {})
        def walk(node: dict[str, Any]) -> dict[str, Any] | None:
            if node.get("type") == "pane":
                return node if node.get("pane_id") == P else None
            return walk(node.get("first", {})) or walk(node.get("second", {}))
        return walk(root)

    def check_nonexposure(self, final: dict[str, Any]) -> dict[str, Any]:
        token = self.caller_credential.encode("utf-8")
        run = self.hp_state["run"]
        ready = self.hp_state["ready"]
        controller = self.hp_state["controller"]
        helper = self._read_json(self.store_path / "helper.json") if self.store_path else None
        P = run["pane_id"]
        boundaries: list[tuple[str, str, bytes | None]] = []
        boundaries.append(("run_command", "hp private run.json command", json.dumps(run.get("command")).encode()))
        leaf = self._layout_leaf(final, P)
        boundaries.append(("layout_backing_command", "public layout.export root command",
                           json.dumps((leaf or {}).get("command")).encode()))
        for name, identity in (
            ("supervisor_cmdline", ready.get("supervisor")),
            ("child_cmdline", ready.get("child")),
            ("controller_cmdline", controller.get("process")),
        ):
            if isinstance(identity, dict) and identity.get("pid"):
                boundaries.append((name, f"/proc/{identity['pid']}/cmdline",
                                   _cmdline_bytes(int(identity["pid"]))))
        if isinstance(helper, dict) and isinstance(helper.get("process"), dict) and helper["process"].get("pid"):
            pid = int(helper["process"]["pid"])
            boundaries.append(("helper_cmdline", f"/proc/{pid}/cmdline", _cmdline_bytes(pid)))
        else:
            boundaries.append(("helper_cmdline", "helper.json process not published", None))
        if isinstance(self.raw_fixture_record, dict):
            boundaries.append(("fixture_argv", "fixture startup record argv",
                               json.dumps(self.raw_fixture_record.get("argv")).encode()))
        diagnostics: list[tuple[str, str, bytes | None]] = []
        diagnostics.append(("hp_client_stderr", str(self.hp_error_file),
                            self.hp_error_file.read_bytes() if self.hp_error_file.is_file() else None))
        if self.store_path:
            for name in ("helper.log", "reconcile-status.json", "focus-status.json"):
                p = self.store_path / name
                diagnostics.append((f"hp_{name}", str(p), p.read_bytes() if p.is_file() else None))
            for run_dir in sorted((self.store_path / "runs").glob("*")):
                if run_dir.is_dir():
                    p = run_dir / "presentation-warning.json"
                    diagnostics.append((f"hp_run_{run_dir.name}_presentation-warning", str(p),
                                        p.read_bytes() if p.is_file() else None))
        argv_results = {}
        for category, path, data in boundaries:
            argv_results[category] = {
                "path": path,
                "available": data is not None,
                "contains_credential": bool(data is not None and token in data),
            }
        diag_results = {}
        for category, path, data in diagnostics:
            diag_results[category] = {
                "path": path,
                "present": data is not None,
                "contains_credential": bool(data is not None and token in data),
            }
        result = {
            "owned_argv_boundaries": argv_results,
            "normal_hp_diagnostic_boundaries": diag_results,
            "excluded_sensitive_locations": [
                "private request.json transport", "caller environment", "child environment",
                "fixture private record",
            ],
            "matched": (
                all(not v["contains_credential"] for v in argv_results.values())
                and all(not v["contains_credential"] for v in diag_results.values())
                and all(v["available"] for v in argv_results.values())
            ),
        }
        self.save("stage4-non-exposure.json", json.dumps(result, indent=2) + "\n")
        if not result["matched"]:
            raise AssertionError("ENV-CALLER credential exposure or missing required boundary: "
                                 + json.dumps(result, indent=2))
        return result

    def evaluate_stage5(self, origin, ready_summary, echo_summary, final) -> dict[str, Any]:
        run, ready = self.hp_state["run"], self.hp_state["ready"]
        P, B, W, O = run["pane_id"], run["tab_id"], origin.workspace_id, origin.tab_id
        C = origin.pane_id
        leaf = self._layout_leaf(final, P)
        backing_tab = final["backing_tab"]
        backing_pane = final["backing_pane"]
        backing_process = final["backing_process"]
        snap = final["snapshot"]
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
            "public_origin_selected": (
                snap.get("focused_workspace_id") == W
                and snap.get("focused_tab_id") == O
                and snap.get("focused_pane_id") == C
            ),
        }
        result = {"checks": checks, "matched": all(checks.values())}
        self.save("stage5-interactive-path.json", json.dumps(result, indent=2, default=str) + "\n")
        if not result["matched"]:
            raise AssertionError("ENV-CALLER normal backing/client path differed: "
                                 + json.dumps(result, indent=2, default=str))
        return result
