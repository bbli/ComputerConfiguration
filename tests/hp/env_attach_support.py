"""ENV-ATTACH support: later attach preserves original live run environment."""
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
from tests.hp.launch_repeat_support import LaunchRepeatRuntime
from tests.hp.place_a_support import (
    Deadline,
    SetupError,
    _json_envelope,
    _live_process,
    _pane_from,
    _result,
    _sgr_style,
    _tab_from,
    strip_ansi,
)


ENV_KEYS = ["ENVATTACH_PROXY", "ENVATTACH_CUSTOM", "ENVATTACH_DUMMY"]


def _sha(value: str | None) -> str | None:
    if value is None:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _env_hashes(values: dict[str, str]) -> dict[str, str | None]:
    return {key: _sha(values.get(key)) for key in ENV_KEYS}


class EnvAttachRuntimeMixin(CliPiRuntimeMixin):
    def _init_env_attach(self) -> None:
        self._init_cli_pi()
        nonce = secrets.token_hex(12)
        self.e1_values = {
            "ENVATTACH_PROXY": f"http://envattach-e1.invalid/proxy-{nonce}",
            "ENVATTACH_CUSTOM": f"envattach-e1-custom-{nonce}",
            "ENVATTACH_DUMMY": f"envattach-e1-dummy-{secrets.token_hex(16)}",
        }
        self.e2_values = {
            "ENVATTACH_PROXY": f"http://envattach-e2.invalid/proxy-{nonce}",
            "ENVATTACH_CUSTOM": f"envattach-e2-custom-{nonce}",
            "ENVATTACH_DUMMY": f"envattach-e2-dummy-{secrets.token_hex(16)}",
        }
        if any(self.e1_values[key] == self.e2_values[key] for key in ENV_KEYS):
            raise SetupError("ENV-ATTACH generated E1/E2 values are not distinct")
        self.caller_path = str(self.caller_bin) + ":" + self.minimal_path
        self.e1_file = self.private / "caller-e1-env.sh"
        self.e2_file = self.private / "caller-e2-env.sh"
        for path, values in ((self.e1_file, self.e1_values), (self.e2_file, self.e2_values)):
            lines = [
                f"export PATH={shlex.quote(self.caller_path)}",
                f"export CLIPI_FIXTURE_TOKEN_FILE={shlex.quote(str(self.token_file))}",
                f"export CLIPI_FIXTURE_RECORD_DIR={shlex.quote(str(self.records))}",
                *[f"export {key}={shlex.quote(value)}" for key, value in values.items()],
            ]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            path.chmod(0o600)
        self.e1_probe = self.private / "caller-e1-probe.txt"
        self.e2_probe = self.private / "caller-e2-probe.txt"
        self.hp_error_file = self.private / "hp-client.stderr"
        self.raw_startup: dict[str, Any] | None = None
        script = """#!/usr/bin/python3
import hashlib, json, os, pathlib, secrets, sys
pid = os.getpid()
tail = pathlib.Path(f\"/proc/{pid}/stat\").read_text().split(\") \", 1)[1].split()
start = tail[19]
instance_nonce = secrets.token_hex(10)
keys = KEYS_LIST
record_dir = pathlib.Path(os.environ[\"CLIPI_FIXTURE_RECORD_DIR\"])
def env_snapshot():
    out = {}
    for key in keys:
        present = key in os.environ
        value = os.environ.get(key)
        out[key] = {\"present\": present, \"sha256\": hashlib.sha256(value.encode()).hexdigest() if present else None}
    return out
def write_private(name, obj):
    tmp = record_dir / ( \".\" + name + \"-\" + secrets.token_hex(4) )
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, \"w\") as stream:
        stream.write(json.dumps(obj) + \"\\n\")
    os.replace(tmp, record_dir / name)
startup = {\"pid\": pid, \"start\": start, \"nonce\": instance_nonce,
           \"argv\": sys.argv, \"cwd\": os.getcwd(), \"script\": sys.argv[0],
           \"stdin_isatty\": os.isatty(0), \"stdout_isatty\": os.isatty(1),
           \"stderr_isatty\": os.isatty(2),
           \"env_values\": {key: os.environ.get(key) if key in os.environ else None for key in keys},
           \"env_present\": {key: (key in os.environ) for key in keys}}
write_private(f\"startup-{pid}-{instance_nonce}.json\", startup)
token = pathlib.Path(os.environ[\"CLIPI_FIXTURE_TOKEN_FILE\"]).read_text().strip()
print(f\"ENVATTACH_READY:{token}:{instance_nonce}:PID={pid}:START={start}\", flush=True)
for line in sys.stdin:
    value = line.rstrip(\"\\r\\n\")
    if not value:
        continue
    if value == \"hp-env-report\":
        live = env_snapshot()
        report = {\"pid\": pid, \"start\": start, \"nonce\": instance_nonce,
                  \"queried_live\": True, \"env_sha\": live,
                  \"env_present\": {key: live[key][\"present\"] for key in keys}}
        write_private(f\"report-{pid}-{instance_nonce}.json\", report)
        parts = \",\".join(\"{}={}\".format(key, live[key][\"sha256\"] or \"ABSENT\") for key in keys)
        print(f\"ENVATTACH_REPORT:{token}:{instance_nonce}:PID={pid}:START={start}:{parts}\", flush=True)
    else:
        print(f\"ENVATTACH_ECHO:{token}:{instance_nonce}:PID={pid}:START={start}:{value}\", flush=True)
""".replace("KEYS_LIST", repr(ENV_KEYS))
        self.fixture_pi.write_text(script, encoding="utf-8")
        self.fixture_pi.chmod(0o755)
        self.fixture_source = script
        if any(self.e1_values[key] in script or self.e2_values[key] in script for key in ENV_KEYS):
            raise SetupError("generated ENV-ATTACH values unexpectedly present in fixture source")

    def _write_env_attach_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "env_attach_support.py",
            self.repo / "tests" / "hp" / "test_env_attach.py",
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
            "env-attach-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "env_attach_files_sha256": extra,
                    "scenario": "ENV-ATTACH",
                },
                indent=2,
            )
            + "\n",
        )

    def build_hp_command(self) -> str:
        command = shlex.join([self.hp_bin, *self.argsv])
        self.save("intended-argv.json", json.dumps(self.argsv, indent=2) + "\n")
        return command + " 2> " + shlex.quote(str(self.hp_error_file))

    def _prepare_env_shell(self, origin, env_file: Path, probe_file: Path, values: dict[str, str], label: str) -> dict[str, Any]:
        if probe_file.exists():
            probe_file.unlink()
        command = (
            f"__hp_umask=$(umask); umask 077; . {shlex.quote(str(env_file))} && "
            f"{{ printf '%s\\n' \"$PATH\"; "
            + " ".join(f"printf '%s\\n' \"${key}\";" for key in ENV_KEYS)
            + f" command -v pi; pwd; }} > {shlex.quote(str(probe_file))}; "
            f"umask \"$__hp_umask\""
        )
        self.submit_line(origin, command, label)
        deadline = Deadline(self.MAX_WAIT)
        while deadline.remaining() > 0:
            if probe_file.is_file():
                text = probe_file.read_text(encoding="utf-8", errors="replace")
                if text.count("\n") >= 6:
                    break
            deadline.sleep(0.25)
        else:
            raise SetupError(f"{label} caller shell environment probe did not settle within 30s")
        lines = probe_file.read_text(encoding="utf-8", errors="replace").splitlines()
        if len(lines) < 6:
            raise SetupError(f"{label} probe missing lines")
        expected = [self.caller_path, *[values[key] for key in ENV_KEYS], str(self.fixture_pi), str(self.cwd)]
        redacted = {
            "label": label,
            "path_sha256": _sha(lines[0]),
            "expected_path_sha256": _sha(expected[0]),
            "values_sha256": {key: _sha(lines[1 + i]) for i, key in enumerate(ENV_KEYS)},
            "expected_values_sha256": _env_hashes(values),
            "resolved_pi": lines[4],
            "expected_pi": str(self.fixture_pi),
            "cwd": lines[5],
            "expected_cwd": str(self.cwd),
            "matches": lines == expected,
            "e1_e2_distinct": values != self.e2_values if label.startswith("e1") else values != self.e1_values,
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
        }
        self.save(f"{label}-probe.json", json.dumps(redacted, indent=2) + "\n")
        if lines != expected or redacted["decoy_invoked"] or redacted["sentinel_exists"]:
            raise SetupError(f"{label} caller environment was not established: {redacted}")
        return redacted

    def prepare_e1_shell(self, origin) -> dict[str, Any]:
        return self._prepare_env_shell(origin, self.e1_file, self.e1_probe, self.e1_values, "e1-caller-shell")

    def prepare_e2_shell(self, origin) -> dict[str, Any]:
        return self._prepare_env_shell(origin, self.e2_file, self.e2_probe, self.e2_values, "e2-caller-shell")

    def startup_files(self) -> list[Path]:
        return sorted(self.records.glob("startup-*.json"))

    def report_files(self) -> list[Path]:
        return sorted(self.records.glob("report-*.json"))

    def wait_startup_record(self) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            files = self.startup_files()
            if len(files) == 1:
                try:
                    raw = json.loads(files[0].read_text(encoding="utf-8"))
                except ValueError:
                    raw = None
                if isinstance(raw, dict):
                    self.raw_startup = raw
                    return raw
            if len(files) > 1:
                raise AssertionError(f"multiple fixture startups observed: {files}")
            self.log(f"startup-record wait index={index} count={len(files)}")
            deadline.sleep(0.25)
        raise SetupError("controlled env-attach fixture startup record did not appear within 30s")

    def observe_startup(self, origin, raw: dict[str, Any]) -> dict[str, Any]:
        pid = int(raw["pid"])
        start = str(raw["start"])
        nonce = str(raw["nonce"])
        values = raw.get("env_values") or {}
        present = raw.get("env_present") or {}
        ready = (self.hp_state.get("ready") or {})
        child = ready.get("child") or {}
        proc_live = _live_process(pid, start)
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = None
        try:
            cmdline_raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            cmdline_raw = b""
        cmdline = [part.decode("utf-8", "replace") for part in cmdline_raw.split(b"\0") if part]
        env_matches = {key: bool(present.get(key)) and values.get(key) == self.e1_values[key] for key in ENV_KEYS}
        env_differs_e2 = {key: values.get(key) != self.e2_values[key] for key in ENV_KEYS}
        info = {
            "pid": pid,
            "start": start,
            "nonce": nonce,
            "proc_live": proc_live,
            "proc_cwd": cwd,
            "proc_cmdline": cmdline,
            "expected_cmdline": ["/usr/bin/python3", str(self.fixture_pi), *self.argsv],
            "record_argv": raw.get("argv"),
            "expected_record_argv": [str(self.fixture_pi), *self.argsv],
            "record_cwd": raw.get("cwd"),
            "record_tty": [raw.get("stdin_isatty"), raw.get("stdout_isatty"), raw.get("stderr_isatty")],
            "script": raw.get("script"),
            "env_matches_e1": env_matches,
            "env_differs_e2": env_differs_e2,
            "env_hashes_e1": {key: _sha(values.get(key)) for key in ENV_KEYS},
            "expected_e1_hashes": _env_hashes(self.e1_values),
            "hp_child": child,
            "hp_child_matches": child.get("pid") == pid and str(child.get("start")) == start,
            "decoy_invoked": self.decoy_invoked.exists(),
            "sentinel_exists": self.sentinel.exists(),
            "e1_in_hp_args": any(value in json.dumps(self.argsv) for value in self.e1_values.values()),
            "token_in_hp_args": self.token in json.dumps(self.argsv),
            "origin_pane": origin.pane_id,
        }
        ok = all([
            proc_live,
            cwd is not None and Path(cwd).resolve() == self.cwd.resolve(),
            cmdline == info["expected_cmdline"],
            raw.get("argv") == info["expected_record_argv"],
            Path(str(raw.get("cwd"))).resolve() == self.cwd.resolve(),
            raw.get("stdin_isatty") is True,
            raw.get("stdout_isatty") is True,
            raw.get("stderr_isatty") is True,
            raw.get("script") == str(self.fixture_pi),
            raw.get("nonce") == nonce and bool(nonce),
            all(env_matches.values()),
            all(env_differs_e2.values()),
            info["hp_child_matches"],
            not info["decoy_invoked"],
            not info["sentinel_exists"],
            not info["e1_in_hp_args"],
            not info["token_in_hp_args"],
        ])
        info["matched"] = ok
        self.save("stage1-startup-invocation.json", json.dumps(info, indent=2, default=str) + "\n")
        if not ok:
            raise SetupError("initial E1 startup identity/environment not established: " + json.dumps(info, indent=2, default=str))
        return info

    def _run_dirs(self) -> list[Path]:
        if not self.store_path or not (self.store_path / "runs").is_dir():
            return []
        return sorted(path for path in (self.store_path / "runs").iterdir() if path.is_dir())

    def verify_after_detach(self, state: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
        old = state.get("controller") or {}
        Hs = state["ready"]["supervisor"]
        child = state["ready"]["child"]
        checks = {
            "old_client_dead": not _live_process(old["process"]["pid"], old["process"]["start"]),
            "controller_file_absent": self._read_json(state["path"] / "controller.json") is None,
            "supervisor_live": _live_process(Hs["pid"], Hs["start"]),
            "child_live": _live_process(child["pid"], child["start"]),
            "fixture_live": _live_process(raw["pid"], raw["start"]),
            "one_run_dir": len(self._run_dirs()) == 1,
            "one_startup_record": len(self.startup_files()) == 1,
        }
        info = {"checks": checks, "matched": all(checks.values()), "old_controller": old}
        self.save("stage1-after-detach-retained.json", json.dumps(info, indent=2, default=str) + "\n")
        if not all(checks.values()):
            raise SetupError("original run not retained live after local detach: " + json.dumps(info, indent=2, default=str))
        return info

    def submit_attach(self, origin) -> str:
        command = shlex.join([self.hp_bin, "attach"])
        self.save("attach-command.txt", command + "\n")
        self.log(f"attach exact command={command}")
        self.submit_line(origin, command, "attach-command")
        return command

    def wait_attach_controller(self, first_state: dict[str, Any], old_controller: dict[str, Any]) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        old_proc = old_controller["process"]
        path = first_state["path"] / "controller.json"
        while deadline.remaining() > 0:
            index += 1
            current = self._read_json(path)
            live = False
            new_identity = False
            if isinstance(current, dict) and isinstance(current.get("process"), dict):
                proc = current["process"]
                live = _live_process(proc.get("pid"), proc.get("start"))
                new_identity = (
                    proc.get("pid") != old_proc.get("pid")
                    or str(proc.get("start")) != str(old_proc.get("start"))
                )
            self.log(f"attach-controller wait index={index} present={bool(current)} live={live} new={new_identity}")
            if live and new_identity:
                info = {
                    "controller": current,
                    "old_controller": old_controller,
                    "new_client_live": live,
                    "old_client_dead": not _live_process(old_proc["pid"], old_proc["start"]),
                    "new_identity_differs": new_identity,
                    "one_run_dir": len(self._run_dirs()) == 1,
                    "one_startup_record": len(self.startup_files()) == 1,
                }
                self.save("stage4-attach-controller.json", json.dumps(info, indent=2, default=str) + "\n")
                self.hp_state = {**first_state, "controller": current}
                return current
            deadline.sleep(0.25)
        self.archive_hp_state("attach-controller-timeout")
        raise SetupError("later hp attach did not publish a live new controller within 30s")

    def wait_env_report(self, pid: int, start: str, nonce: str) -> dict[str, Any]:
        deadline = Deadline(self.MAX_WAIT)
        index = 0
        while deadline.remaining() > 0:
            index += 1
            files = self.report_files()
            if len(files) == 1:
                try:
                    raw = json.loads(files[0].read_text(encoding="utf-8"))
                except ValueError:
                    raw = None
                if isinstance(raw, dict):
                    env_sha = raw.get("env_sha") or {}
                    e1_hashes = _env_hashes(self.e1_values)
                    e2_hashes = _env_hashes(self.e2_values)
                    per_key = {}
                    for key in ENV_KEYS:
                        observed = (env_sha.get(key) or {}).get("sha256")
                        per_key[key] = {
                            "present": bool((env_sha.get(key) or {}).get("present")),
                            "sha256": observed,
                            "matches_e1": observed == e1_hashes[key],
                            "differs_e2": observed != e2_hashes[key],
                            "matches_e2": observed == e2_hashes[key],
                        }
                    info = {
                        "pid": raw.get("pid"),
                        "start": raw.get("start"),
                        "nonce": raw.get("nonce"),
                        "queried_live": raw.get("queried_live"),
                        "expected_pid": pid,
                        "expected_start": start,
                        "expected_nonce": nonce,
                        "env_present": raw.get("env_present"),
                        "per_key": per_key,
                        "e1_hashes": e1_hashes,
                        "e2_hashes": e2_hashes,
                    }
                    info["matched"] = all([
                        info["pid"] == pid,
                        str(info["start"]) == start,
                        info["nonce"] == nonce,
                        info["queried_live"] is True,
                        all(item["present"] and item["matches_e1"] and item["differs_e2"] and not item["matches_e2"]
                            for item in per_key.values()),
                    ])
                    self.save("stage3-live-env-report.json", json.dumps(info, indent=2) + "\n")
                    if not info["matched"]:
                        raise AssertionError("post-attach live environment report differs from E1/same process: " + json.dumps(info, indent=2))
                    return info
            if len(files) > 1:
                raise AssertionError(f"multiple fixture environment reports observed: {files}")
            self.log(f"env-report wait index={index} count={len(files)}")
            deadline.sleep(0.25)
        raise SetupError("controlled fixture live environment report did not appear within 30s")

    def evaluate_stage3(self, first_state: dict[str, Any], raw: dict[str, Any], report_info: dict[str, Any], final: dict[str, Any]) -> dict[str, Any]:
        run = first_state["run"]
        ready = first_state["ready"]
        Hs = ready["supervisor"]
        child = ready["child"]
        current_controller = self.hp_state["controller"]
        live_names = None
        checks = {
            "same_run_id": (self._read_json(first_state["path"] / "run.json") or {}).get("id") == run["id"],
            "same_pane": final["backing_pane"].get("pane_id") == run["pane_id"],
            "same_terminal": final["backing_pane"].get("terminal_id") == first_state["config"].get("terminal_id"),
            "same_tab": final["backing_pane"].get("tab_id") == run["tab_id"],
            "same_supervisor_live": _live_process(Hs["pid"], Hs["start"]),
            "same_child_live": _live_process(child["pid"], child["start"]),
            "fixture_same_live": _live_process(raw["pid"], raw["start"]),
            "one_run_dir": len(self._run_dirs()) == 1,
            "one_startup_record": len(self.startup_files()) == 1,
            "same_fixture_nonce": report_info.get("nonce") == raw.get("nonce"),
            "report_pid_start_matches": report_info.get("pid") == raw.get("pid") and str(report_info.get("start")) == str(raw.get("start")),
            "report_env_matches": bool(report_info.get("matched")),
        }
        info = {"checks": checks, "matched": all(checks.values()), "report_matched": report_info.get("matched")}
        self.save("stage3-same-run-env.json", json.dumps(info, indent=2, default=str) + "\n")
        if not all(checks.values()):
            raise AssertionError("ENV-ATTACH same-run/E1-retained outcome contradicted: " + json.dumps(info, indent=2, default=str))
        return info

    def evaluate_stage4(self, origin, final: dict[str, Any], fence: dict[str, Any], start_seq: int) -> dict[str, Any]:
        run = self.hp_state["run"]
        ready = self.hp_state["ready"]
        controller = self.hp_state["controller"]
        old = getattr(self, "_old_controller", None)
        if old is None:
            # first detached controller was archived in stage1 file; load it
            try:
                old = json.loads((self.out / "stage1-after-detach-retained.json").read_text(encoding="utf-8"))["old_controller"]
            except Exception:
                old = {}
        Hs = ready["supervisor"]
        child = ready["child"]
        P = run["pane_id"]
        C = origin.pane_id
        W = origin.workspace_id
        O = origin.tab_id
        snap = final["snapshot"]
        baseline_ansi = (self.out / "origin-nvim-baseline-outer.ansi.txt").read_text(encoding="utf-8", errors="replace")
        base_matches = []
        for line in baseline_ansi.splitlines():
            base_matches.extend(_sgr_style(line, origin.label))
        final_origin_matches = []
        final_backing_matches = []
        for line in final["outer_ansi"].splitlines():
            final_origin_matches.extend(_sgr_style(line, origin.label))
            final_backing_matches.extend(_sgr_style(line, expected_backing_label(origin.label)))
        base_style = base_matches[0]["style"] if base_matches else None
        final_origin_style = final_origin_matches[0]["style"] if final_origin_matches else None
        final_backing_style = final_backing_matches[0]["style"] if final_backing_matches else None
        style_matches = bool(
            base_style is not None
            and final_origin_style == base_style
            and final_backing_style is not None
            and final_backing_style != final_origin_style
        )
        self.save(
            "stage4-focus-style.json",
            json.dumps(
                {
                    "baseline_origin_matches": base_matches,
                    "final_origin_matches": final_origin_matches,
                    "final_backing_matches": final_backing_matches,
                    "style_matches": style_matches,
                },
                indent=2,
                default=str,
            )
            + "\n",
        )
        entries = fence.get("entries", [])
        fence1_seq = fence.get("fence1_seq")
        valid_stream = bool(fence.get("valid"))
        in_window = [
            entry for entry in entries
            if entry["seq"] >= start_seq and fence1_seq is not None and entry["seq"] < fence1_seq
            and entry["payload"].get("event") in {"workspace_focused", "tab_focused", "pane_focused"}
        ]
        violations = []
        for entry in in_window:
            event = entry["payload"].get("event")
            data = entry["payload"].get("data", {})
            if event == "workspace_focused":
                wrong = data.get("workspace_id") != W
            elif event == "tab_focused":
                wrong = data.get("tab_id") != O or data.get("workspace_id") != W
            else:
                wrong = data.get("pane_id") != C or data.get("workspace_id") != W
            if wrong:
                violations.append({"seq": entry["seq"], "payload": entry["payload"]})
        public_origin_selected = bool(
            snap.get("focused_workspace_id") == W
            and snap.get("focused_tab_id") == O
            and snap.get("focused_pane_id") == C
        )
        old_proc = old.get("process") if isinstance(old, dict) else {}
        new_proc = controller.get("process") or {}
        checks = {
            "new_controller_identity_differs": bool(
                new_proc.get("pid") and old_proc.get("pid")
                and (new_proc.get("pid") != old_proc.get("pid") or str(new_proc.get("start")) != str(old_proc.get("start")))
            ),
            "new_client_live": _live_process(new_proc.get("pid"), new_proc.get("start")),
            "old_client_dead": not _live_process(old_proc.get("pid"), old_proc.get("start")),
            "controller_host_origin_pane": controller.get("pane_id") == C,
            "controller_host_origin_terminal": controller.get("terminal_id") == origin.terminal_id,
            "final_public_selected_origin": public_origin_selected,
            "outer_origin_style_retained": style_matches,
            "event_subscription_valid": valid_stream,
            "event_fences": fence.get("fence1_seq") is not None and fence.get("fence2_seq") is not None,
            "no_non_origin_focus_events": not violations,
            "same_supervisor_live": _live_process(Hs["pid"], Hs["start"]),
            "same_child_live": _live_process(child["pid"], child["start"]),
            "backing_visible_same_workspace": final["backing_tab"].get("label") == expected_backing_label(origin.label) and final["backing_pane"].get("workspace_id") == W,
        }
        info = {
            "checks": checks,
            "matched": all(checks.values()),
            "in_window_focus_count": len(in_window),
            "violations": violations,
        }
        self.save("stage4-attach-client-control.json", json.dumps(info, indent=2, default=str) + "\n")
        if not valid_stream or fence.get("fence1_seq") is None or fence.get("fence2_seq") is None:
            raise SetupError("ENV-ATTACH focus observation stream/fences not established")
        if not all(checks.values()):
            raise AssertionError("ENV-ATTACH later attachment control/display outcome contradicted: " + json.dumps(info, indent=2, default=str))
        return info


class EnvAttachRuntimeBase(EnvAttachRuntimeMixin, LaunchRepeatRuntime):
    pass
