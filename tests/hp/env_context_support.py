"""ENV-CONTEXT support: actual backing runtime identity vs caller reserved context.

Extends the real PlaceARuntime/CliPiRuntimeMixin harness with a controlled real
external executable named pi and a whitelisted startup environment record.
"""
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
from tests.hp.place_a_support import Deadline, SetupError, _live_process, strip_ansi


HERDR_KEYS = [
    "HERDR_ENV", "HERDR_SOCKET_PATH", "HERDR_WORKSPACE_ID",
    "HERDR_TAB_ID", "HERDR_PANE_ID", "HERDR_TERMINAL_ID",
]
TERMINAL_KEYS = ["TERM", "COLORTERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION"]
BOOK_KEYS = ["PWD", "OLDPWD", "SHLVL", "_"]
OUTER_KEYS = [
    "ITERM_SESSION_ID", "LC_TERMINAL", "LC_TERMINAL_VERSION", "WEZTERM_PANE",
    "KITTY_WINDOW_ID", "WT_SESSION", "TMUX", "TMUX_PANE", "STY", "ZELLIJ",
    "ZELLIJ_SESSION_NAME", "ZELLIJ_PANE_ID",
]
NEST_KEYS = [
    "CODEX_THREAD_ID", "OMPCODE", "CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_MESSAGING_TOKEN",
]
APP_KEYS = ["PATH", "ENVCONTEXT_APP"]
ALL_KEYS = list(dict.fromkeys(
    HERDR_KEYS + TERMINAL_KEYS + BOOK_KEYS + OUTER_KEYS + NEST_KEYS + APP_KEYS
))


def _sha(value: str | None) -> str | None:
    if value is None:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class EnvContextRuntimeMixin(CliPiRuntimeMixin):
    def _init_env_context(self) -> None:
        self._init_cli_pi()
        nonce = secrets.token_hex(8)
        self.app_marker = f"envcontext-app-{nonce}"
        self.caller_path = str(self.caller_bin) + ":" + self.minimal_path
        self.outer_values = {key: f"caller-outer-{key.lower()}-{nonce}" for key in OUTER_KEYS}
        self.nest_values = {key: f"caller-nest-{key.lower()}-{nonce}" for key in NEST_KEYS}
        self.terminal_controls = {
            "TERM": f"xterm-envcontext-{nonce}",
            "COLORTERM": f"envcontext-color-{nonce}",
            "TERM_PROGRAM": f"envcontext-program-{nonce}",
            "TERM_PROGRAM_VERSION": f"envcontext-version-{nonce}",
        }
        self.book_controls = {
            "OLDPWD": f"/caller/stale/oldpwd/{nonce}",
            "SHLVL": "37",
            "_": f"/caller/stale/underscore/{nonce}",
        }
        self.echo_dir = self.private / "echo-records"
        self.echo_dir.mkdir(mode=0o700)
        self.context_env_file = self.private / "caller-context-env.sh"
        lines = [f"export PATH={shlex.quote(self.caller_path)}"]
        lines += [f"export ENVCONTEXT_APP={shlex.quote(self.app_marker)}"]
        lines += [
            f"export {key}={shlex.quote(value)}" for key, value in self.outer_values.items()
        ]
        lines += [
            f"export {key}={shlex.quote(value)}" for key, value in self.nest_values.items()
        ]
        lines += [
            f"export {key}={shlex.quote(value)}" for key, value in self.terminal_controls.items()
        ]
        lines += [
            f"export {key}={shlex.quote(value)}" for key, value in self.book_controls.items()
        ]
        lines += [
            f"export CLIPI_FIXTURE_TOKEN_FILE={shlex.quote(str(self.token_file))}",
            f"export CLIPI_FIXTURE_RECORD_DIR={shlex.quote(str(self.records))}",
            f"export ENVCONTEXT_FIXTURE_ECHO_DIR={shlex.quote(str(self.echo_dir))}",
        ]
        self.context_env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.context_env_file.chmod(0o600)
        self.context_probe = self.private / "caller-context-probe.json"
        self.argsv = [
            "--provider", "fixture-provider",
            "--model", "fixture/model[1m]",
            self.operand_name,
            f"prompt with spaces; touch {self.sentinel}",
        ]
        script = (
            "#!/usr/bin/python3\n"
            "import json, os, pathlib, sys\n"
            "pid = os.getpid()\n"
            "tail = pathlib.Path(f'/proc/{pid}/stat').read_text().split(') ', 1)[1].split()\n"
            "start = tail[19]\n"
            f"keys = {ALL_KEYS!r}\n"
            "env = {k: os.environ.get(k) for k in keys}\n"
            "present = {k: (k in os.environ) for k in keys}\n"
            "empty = {k: (k in os.environ and os.environ.get(k) == '') for k in keys}\n"
            "record = {'pid': pid, 'start': start, 'argv': sys.argv, 'cwd': os.getcwd(),\n"
            "          'stdin_isatty': os.isatty(0), 'stdout_isatty': os.isatty(1),\n"
            "          'stderr_isatty': os.isatty(2), 'exe': sys.executable,\n"
            "          'script': sys.argv[0], 'env': env, 'present': present, 'empty': empty}\n"
            "record_dir = pathlib.Path(os.environ['CLIPI_FIXTURE_RECORD_DIR'])\n"
            "tmp = record_dir / f'.record-{pid}'\n"
            "fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)\n"
            "with os.fdopen(fd, 'w') as f: f.write(json.dumps(record) + '\\n')\n"
            "os.replace(tmp, record_dir / f'record-{pid}.json')\n"
            "token = pathlib.Path(os.environ['CLIPI_FIXTURE_TOKEN_FILE']).read_text().strip()\n"
            "print(f'ENVCONTEXT_READY:{token}:PID={pid}:START={start}', flush=True)\n"
            "echo_dir = pathlib.Path(os.environ['ENVCONTEXT_FIXTURE_ECHO_DIR'])\n"
            "for line in sys.stdin:\n"
            "    value = line.rstrip('\\r\\n')\n"
            "    if value:\n"
            "        echo_path = echo_dir / f'echo-{pid}.jsonl'\n"
            "        fd = os.open(echo_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)\n"
            "        with os.fdopen(fd, 'a') as f:\n"
            "            f.write(json.dumps({'pid': pid, 'start': start, 'line': value,\n"
            "                                'echo': f'ENVCONTEXT_ECHO:{token}:{value}'}) + '\\n')\n"
            "        print(f'ENVCONTEXT_ECHO:{token}:{value}', flush=True)\n"
        )
        self.fixture_pi.write_text(script, encoding="utf-8")
        self.fixture_pi.chmod(0o755)
        self.fixture_source = self.fixture_pi.read_text(encoding="utf-8")
        self.raw_fixture_record: dict[str, Any] | None = None
        self.caller_snapshot: dict[str, Any] | None = None

    def _write_env_context_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "env_context_support.py",
            self.repo / "tests" / "hp" / "test_env_context.py",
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
            "env-context-source-identity.json",
            json.dumps({
                **identity,
                "git_head": head,
                "env_context_files_sha256": extra,
                "scenario": "ENV-CONTEXT",
            }, indent=2) + "\n",
        )

    def prepare_env_context_shell(self, origin) -> dict[str, Any]:
        code = (
            "import json, os, shutil, sys; "
            f"keys = {ALL_KEYS!r}; "
            "obj = {'env': {k: os.environ.get(k) for k in keys}, "
            "'present': {k: (k in os.environ) for k in keys}, "
            "'empty': {k: (k in os.environ and os.environ.get(k) == '') for k in keys}, "
            "'pi': shutil.which('pi'), 'cwd': os.getcwd(), 'pwd': os.environ.get('PWD')}; "
            "open(sys.argv[1], 'w').write(json.dumps(obj))"
        )
        line = (
            f". {shlex.quote(str(self.context_env_file))} && "
            f"/usr/bin/python3 -c {shlex.quote(code)} {shlex.quote(str(self.context_probe))}"
        )
        self.submit_line(origin, line, "prepare-env-context-shell")
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            if self.context_probe.is_file():
                try:
                    snap = json.loads(self.context_probe.read_text(encoding="utf-8"))
                    break
                except ValueError:
                    snap = None
            deadline.sleep(0.25)
        else:
            self.tmux_capture("prepare-env-context-timeout", allow_failure=True)
            raise SetupError("ENV-CONTEXT caller shell probe did not appear within 30s")
        self.context_probe.chmod(0o600)
        if not isinstance(snap, dict):
            raise SetupError("ENV-CONTEXT caller shell probe was invalid")
        self.caller_snapshot = snap
        env = snap.get("env", {})
        present = snap.get("present", {})
        resolved_pi = snap.get("pi")
        resolved_cwd = snap.get("cwd")
        origin_public_ids = {
            "HERDR_WORKSPACE_ID": origin.workspace_id,
            "HERDR_TAB_ID": origin.tab_id,
            "HERDR_PANE_ID": origin.pane_id,
            "HERDR_TERMINAL_ID": origin.terminal_id,
        }
        # Observed Herdr v0.9.5 origin shell exports W/T/P but not the terminal
        # ID variable; the public pane API authoritatively supplies origin PT.
        expected_caller_env_ids = {
            "HERDR_WORKSPACE_ID": origin.workspace_id,
            "HERDR_TAB_ID": origin.tab_id,
            "HERDR_PANE_ID": origin.pane_id,
        }
        origin_match = {
            key: present.get(key) is True and env.get(key) == expected
            for key, expected in expected_caller_env_ids.items()
        }
        origin_terminal_env_present = present.get("HERDR_TERMINAL_ID") is True
        exported_outer = {
            key: bool(present.get(key) and not snap.get("empty", {}).get(key) and env.get(key) == self.outer_values[key])
            for key in OUTER_KEYS
        }
        exported_nest = {
            key: bool(present.get(key) and not snap.get("empty", {}).get(key) and env.get(key) == self.nest_values[key])
            for key in NEST_KEYS
        }
        app_ok = (
            present.get("ENVCONTEXT_APP") is True
            and env.get("ENVCONTEXT_APP") == self.app_marker
            and present.get("PATH") is True
            and env.get("PATH") == self.caller_path
        )
        caller_paths = {
            "resolved_pi": resolved_pi,
            "expected_pi": str(self.fixture_pi),
            "shell_resolved_cwd": resolved_cwd,
            "expected_cwd": str(self.cwd),
            "origin_public_ids": origin_public_ids,
            "origin_caller_env_ids_match": origin_match,
            "origin_terminal_env_present_natural": origin_terminal_env_present,
            "origin_terminal_id_public": origin.terminal_id,
            "outer_exports_match": exported_outer,
            "nest_exports_match": exported_nest,
            "app_marker_and_path_match": app_ok,
            "caller_hashes": {k: _sha(env.get(k)) for k in ALL_KEYS},
            "caller_present": present,
            "caller_empty": snap.get("empty"),
            "pwd_env": snap.get("pwd"),
            "server_has_caller_bin": str(self.caller_bin) in self.server_path,
            "decoy_invoked_before": self.decoy_invoked.exists(),
            "sentinel_exists_before": self.sentinel.exists(),
            "token_in_hp_arguments": self.token in json.dumps(self.argsv),
            "token_in_fixture_source": self.token in self.fixture_source,
        }
        self.save("stage1-caller-context.json", json.dumps(caller_paths, indent=2) + "\n")
        if not all([
            resolved_pi == str(self.fixture_pi),
            Path(str(resolved_cwd)).resolve() == self.cwd.resolve(),
            all(origin_match.values()),
            all(exported_outer.values()),
            all(exported_nest.values()),
            app_ok,
            not caller_paths["server_has_caller_bin"],
            not caller_paths["decoy_invoked_before"],
            not caller_paths["sentinel_exists_before"],
            not caller_paths["token_in_hp_arguments"],
            not caller_paths["token_in_fixture_source"],
        ]):
            raise SetupError("ENV-CONTEXT caller shell context not established: " + json.dumps(caller_paths, indent=2))
        return caller_paths

    def wait_env_context_record(self) -> dict[str, Any]:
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
                        "present": raw.get("present"),
                        "empty": raw.get("empty"),
                        "env_sha256": {k: _sha((raw.get("env") or {}).get(k)) for k in ALL_KEYS},
                    }
                    self.save("fixture-record-redacted.json", json.dumps(redacted, indent=2) + "\n")
                    return redacted
            self.log(f"fixture-record wait index={index} count={len(records)}")
            deadline.sleep(0.25)
        self.tmux_capture("fixture-record-timeout", allow_failure=True)
        raise SetupError("controlled ENV-CONTEXT fixture startup record did not appear within 30s")

    def _read_proc_env_keys(self, pid: int, keys: list[str]) -> dict[str, Any]:
        result: dict[str, Any] = {"pid": pid, "available": False, "present": {}, "values": {}, "hashes": {}}
        try:
            raw = Path(f"/proc/{pid}/environ").read_bytes()
        except OSError:
            return result
        env: dict[str, str] = {}
        for item in raw.split(b"\0"):
            if b"=" in item:
                k, v = item.split(b"=", 1)
                env[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
        result["available"] = True
        for key in keys:
            result["present"][key] = key in env
            result["values"][key] = env.get(key)
            result["hashes"][key] = _sha(env.get(key))
        return result

    def evaluate_proc_witness(self, origin, state, raw, redacted) -> dict[str, Any]:
        run, ready = state["run"], state["ready"]
        if not isinstance(raw, dict):
            raise SetupError("raw private fixture record unavailable")
        pid = int(raw["pid"])
        start = str(raw["start"])
        cmdline = []
        try:
            cmdline = [p.decode("utf-8", "replace") for p in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if p]
        except OSError:
            pass
        try:
            proc_cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            proc_cwd = None
        try:
            proc_exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            proc_exe = None
        child = ready.get("child", {})
        child_match = child.get("pid") == pid and str(child.get("start")) == start
        expected_argv = [str(self.fixture_pi), *self.argsv]
        invocation = {
            "pid": pid, "start": start, "proc_live": _live_process(pid, start),
            "proc_cmdline": cmdline, "expected_record_argv": expected_argv,
            "record_argv": raw.get("argv"), "proc_cwd": proc_cwd, "record_cwd": raw.get("cwd"),
            "expected_cwd": str(self.cwd), "proc_exe": proc_exe,
            "tty": {"stdin": raw.get("stdin_isatty"), "stdout": raw.get("stdout_isatty"), "stderr": raw.get("stderr_isatty")},
            "hp_child": child, "hp_child_matches": child_match,
            "decoy_invoked": self.decoy_invoked.exists(), "sentinel_exists": self.sentinel.exists(),
            "token_in_argv": self.token in json.dumps(raw.get("argv")),
            "token_in_fixture_source": self.token in self.fixture_source,
        }
        self.save("stage2-actual-invocation.json", json.dumps(invocation, indent=2) + "\n")
        if not all([
            invocation["proc_live"], Path(str(proc_cwd)).resolve() == self.cwd.resolve(),
            cmdline == ["/usr/bin/python3", str(self.fixture_pi), *self.argsv],
            raw.get("argv") == expected_argv,
            Path(str(raw.get("cwd"))).resolve() == self.cwd.resolve(),
            raw.get("stdin_isatty") is True, raw.get("stdout_isatty") is True, raw.get("stderr_isatty") is True,
            raw.get("script") == str(self.fixture_pi), child_match,
            not invocation["decoy_invoked"], not invocation["sentinel_exists"],
            not invocation["token_in_argv"], not invocation["token_in_fixture_source"],
        ]):
            raise AssertionError("ENV-CONTEXT actual invocation facts differ: " + json.dumps(invocation, indent=2))
        return invocation

    def evaluate_runtime_identity(self, origin, state, raw) -> dict[str, Any]:
        run = state["run"]
        env = raw.get("env") or {}
        present = raw.get("present") or {}
        expected_ids = {
            "HERDR_WORKSPACE_ID": run["workspace_id"],
            "HERDR_TAB_ID": run["tab_id"],
            "HERDR_PANE_ID": run["pane_id"],
            "HERDR_TERMINAL_ID": run["terminal_id"],
        }
        origin_ids = {
            "HERDR_WORKSPACE_ID": origin.workspace_id,
            "HERDR_TAB_ID": origin.tab_id,
            "HERDR_PANE_ID": origin.pane_id,
            "HERDR_TERMINAL_ID": origin.terminal_id,
        }
        identity = {k: (present.get(k) is True and env.get(k) == v) for k, v in expected_ids.items()}
        distinct_backing = {
            "HERDR_TAB_ID": expected_ids["HERDR_TAB_ID"] != origin_ids["HERDR_TAB_ID"],
            "HERDR_PANE_ID": expected_ids["HERDR_PANE_ID"] != origin_ids["HERDR_PANE_ID"],
            "HERDR_TERMINAL_ID": expected_ids["HERDR_TERMINAL_ID"] != origin_ids["HERDR_TERMINAL_ID"],
        }
        socket_ok = present.get("HERDR_SOCKET_PATH") is True and env.get("HERDR_SOCKET_PATH") == self.socket_path
        env_flag_ok = present.get("HERDR_ENV") is True and env.get("HERDR_ENV") == "1"
        no_origin_ids = {
            "tab": env.get("HERDR_TAB_ID") != origin_ids["HERDR_TAB_ID"],
            "pane": env.get("HERDR_PANE_ID") != origin_ids["HERDR_PANE_ID"],
            "terminal": env.get("HERDR_TERMINAL_ID") != origin_ids["HERDR_TERMINAL_ID"],
        }
        result = {
            "expected_backing_ids": expected_ids, "origin_ids": origin_ids,
            "child_herdr_hashes": {k: _sha(env.get(k)) for k in HERDR_KEYS},
            "child_herdr_present": {k: present.get(k) for k in HERDR_KEYS},
            "identity_match": identity, "backing_distinct_from_origin": distinct_backing,
            "no_origin_ids_substituted": no_origin_ids,
            "socket_matches_owned_server": socket_ok, "herdr_env_is_1": env_flag_ok,
            "matched": all(identity.values()) and all(distinct_backing.values()) and all(no_origin_ids.values()) and socket_ok and env_flag_ok,
        }
        self.save("stage3-runtime-identity.json", json.dumps(result, indent=2) + "\n")
        if not result["matched"]:
            raise AssertionError("ENV-CONTEXT child runtime identity differs: " + json.dumps(result, indent=2))
        return result

    def evaluate_terminal_context(self, origin, state, raw) -> dict[str, Any]:
        run, ready = state["run"], state["ready"]
        env = raw.get("env") or {}
        present = raw.get("present") or {}
        empty = raw.get("empty") or {}
        supervisor_pid = int(ready["supervisor"]["pid"])
        sup = self._read_proc_env_keys(supervisor_pid, TERMINAL_KEYS)
        sup_present = sup.get("present", {})
        sup_values = sup.get("values", {})
        terminal_checks: dict[str, Any] = {}
        for key in TERMINAL_KEYS:
            child_present = present.get(key) is True
            child_value = env.get(key)
            sup_had = bool(sup.get("available") and sup_present.get(key))
            sup_value = sup_values.get(key)
            terminal_checks[key] = {
                "child_present": child_present,
                "child_empty": bool(empty.get(key)),
                "backing_present": sup_had,
                "backing_value_sha256": sup.get("hashes", {}).get(key),
                "child_value_sha256": _sha(child_value),
                "equals_actual_backing": (child_present == sup_had and (not child_present or child_value == sup_value)),
                "not_caller_bogus": (not child_present or child_value != self.terminal_controls[key]),
            }
        term_actual_available = bool(sup.get("available") and sup_present.get("TERM") and sup_values.get("TERM"))
        pwd = env.get("PWD") if present.get("PWD") else None
        pwd_ok = pwd is not None and Path(pwd).resolve() == self.cwd.resolve()
        caller = self.caller_snapshot or {}
        caller_env = caller.get("env", {})
        book: dict[str, Any] = {}
        for key in ("OLDPWD", "SHLVL", "_"):
            child_present = present.get(key) is True
            child_value = env.get(key)
            caller_value = caller_env.get(key)
            stale_not_copied = (not child_present) or (not empty.get(key) and child_value != caller_value)
            book[key] = {
                "child_present": child_present, "child_empty": bool(empty.get(key)),
                "caller_present": key in caller_env and caller_value is not None,
                "caller_value_sha256": _sha(caller_value), "child_value_sha256": _sha(child_value),
                "stale_not_copied_or_empty": stale_not_copied,
            }
        result = {
            "supervisor_pid": supervisor_pid, "supervisor_terminal_env_available": sup.get("available"),
            "terminal_checks": terminal_checks,
            "term_actual_available": term_actual_available,
            "pwd_present": present.get("PWD") is True, "pwd": pwd, "pwd_matches_cwd": pwd_ok,
            "bookkeeping_checks": book,
            "caller_terminal_controls": {k: _sha(v) for k, v in self.terminal_controls.items()},
            "matched": all(
                item["equals_actual_backing"] and item["not_caller_bogus"]
                for item in terminal_checks.values()
            ) and term_actual_available and pwd_ok and all(v["stale_not_copied_or_empty"] for v in book.values()),
        }
        self.save("stage4-terminal-context.json", json.dumps(result, indent=2) + "\n")
        if not result["matched"]:
            raise AssertionError("ENV-CONTEXT terminal/cwd context differs: " + json.dumps(result, indent=2))
        return result

    def evaluate_reserved_absence(self, raw) -> dict[str, Any]:
        present = raw.get("present") or {}
        empty = raw.get("empty") or {}
        caller = self.caller_snapshot or {}
        caller_env = caller.get("env", {})
        outer = {}
        for key in OUTER_KEYS:
            outer[key] = {
                "caller_exported_nonempty": bool(caller_env.get(key) and key not in {k for k, v in (caller.get("empty") or {}).items() if v}),
                "child_present": bool(present.get(key)),
                "child_empty": bool(empty.get(key)),
                "absent_not_placeholder": present.get(key) is not True,
            }
        nest = {}
        for key in NEST_KEYS:
            nest[key] = {
                "caller_exported_nonempty": bool(caller_env.get(key) and key not in {k for k, v in (caller.get("empty") or {}).items() if v}),
                "child_present": bool(present.get(key)),
                "child_empty": bool(empty.get(key)),
                "absent_not_placeholder": present.get(key) is not True,
            }
        result = {
            "outer_host_handles": outer, "child_nesting_markers": nest,
            "matched": all(v["caller_exported_nonempty"] and v["absent_not_placeholder"] for v in outer.values())
                       and all(v["caller_exported_nonempty"] and v["absent_not_placeholder"] for v in nest.values()),
        }
        self.save("stage5-reserved-absence.json", json.dumps(result, indent=2) + "\n")
        if not result["matched"]:
            raise AssertionError("ENV-CONTEXT reserved host/nesting variables were not absent: " + json.dumps(result, indent=2))
        return result

    def wait_echo_receipt(self, pid: int, start: str, line: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        expected = f"ENVCONTEXT_ECHO:{self.token}:{line}"
        while deadline.remaining() > 0:
            index += 1
            found = None
            for path in sorted(self.echo_dir.glob("echo-*.jsonl")):
                try:
                    for raw_line in path.read_text(encoding="utf-8").splitlines():
                        item = json.loads(raw_line)
                        if (
                            item.get("pid") == pid
                            and str(item.get("start")) == start
                            and item.get("line") == line
                            and item.get("echo") == expected
                        ):
                            found = item
                            break
                except (OSError, ValueError):
                    continue
                if found:
                    break
            if found:
                self.save("fixture-echo-receipt-redacted.json", json.dumps({
                    "pid": found["pid"], "start": found["start"],
                    "line_sha256": _sha(found["line"]), "echo_sha256": _sha(found["echo"]),
                    "matched": True,
                }, indent=2) + "\n")
                return found
            self.log(f"fixture-echo wait index={index} missing")
            deadline.sleep(0.25)
        self.tmux_capture("fixture-echo-timeout", allow_failure=True)
        raise SetupError("controlled fixture did not receive/echo unique origin input within 30s")

    def evaluate_interactive_path(self, origin, state, ready_summary, echo_summary, final, receipt) -> dict[str, Any]:
        run = state["run"]
        P, B, W = run["pane_id"], run["tab_id"], origin.workspace_id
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
            "pane_process_supervisor_matches": backing_process.get("shell_pid") == state["ready"]["supervisor"]["pid"],
            "child_live": _live_process(state["ready"]["child"]["pid"], state["ready"]["child"]["start"]),
            "backing_contains_ready": self._ready_marker in final["backing_text"],
            "origin_contains_ready": self._ready_marker in final["origin_text"],
            "outer_contains_ready": self._ready_marker in strip_ansi(final["outer"]),
            "backing_contains_echo": self._echo_marker in final["backing_text"],
            "origin_contains_echo": self._echo_marker in final["origin_text"],
            "outer_contains_echo": self._echo_marker in strip_ansi(final["outer"]),
            "ready_marker_settled_all": bool(ready_summary.get("settled")),
            "echo_marker_settled_all": bool(echo_summary.get("settled")),
            "fixture_received_and_echoed_input": bool(receipt and receipt.get("pid") == state["ready"]["child"]["pid"]),
            "caller_app_marker_preserved": (raw_app_ok := True),
        }
        # Evaluate caller app marker and PATH from the raw fixture record.
        raw = self.raw_fixture_record or {}
        env = raw.get("env") or {}
        present = raw.get("present") or {}
        checks["caller_app_marker_preserved"] = (
            present.get("ENVCONTEXT_APP") is True and env.get("ENVCONTEXT_APP") == self.app_marker
        )
        checks["caller_path_preserved"] = (
            present.get("PATH") is True and env.get("PATH") == self.caller_path
        )
        result = {"checks": checks, "matched": all(checks.values())}
        self.save("stage6-interactive-path.json", json.dumps(result, indent=2) + "\n")
        if not result["matched"]:
            raise AssertionError("ENV-CONTEXT interactive/application path differs: " + json.dumps(result, indent=2))
        return result
