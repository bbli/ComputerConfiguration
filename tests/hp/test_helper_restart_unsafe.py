"""HELPER-RESTART-UNSAFE: unresolved old-helper ownership must fail safely."""
from __future__ import annotations

import hashlib
import json
import os
import unittest
from pathlib import Path


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def helper_source_hash(root: Path) -> dict:
    launcher = (root / ".local" / "bin" / "hp").resolve()
    library = root / ".local" / "share" / "hp" / "hp_lib"
    digest = hashlib.sha256()
    paths = [launcher, *sorted(library.glob("*.py"))]
    for path in paths:
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return {"launcher": str(launcher), "sha256": digest.hexdigest()}


def result_of(raw):
    payload = json.loads(raw) if isinstance(raw, str) else raw
    return payload.get("result", payload)


class TestHelperRestartUnsafe(unittest.TestCase):
    def test_helper_restart_unsafe(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (load(Path(map_path))["HELPER-RESTART-UNSAFE"] if map_path else
                         os.environ.get("HP_HELPER_RESTART_UNSAFE_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR"))
        self.assertTrue(capture_value, "capture binding required")
        capture = Path(capture_value)
        self.assertTrue(capture.is_absolute() and capture.is_dir())

        status = load(capture / "driver-status.json")
        self.assertTrue(status.get("ok"), status)
        self.assertIsNone(status.get("error"))
        self.assertTrue(status.get("cleanup_ok"), status.get("cleanup"))
        self.assertIsNone(status.get("cleanup_exception"))
        scenario = load(capture / "scenario.json")
        self.assertTrue(scenario.get("ok"), scenario)
        pre = load(capture / "primary-pre.json")
        unsafe = load(capture / "unsafe-precondition.json")
        post = load(capture / "primary-post.json")
        disposition = load(capture / "restart-disposition.json")
        traces = load(capture / "traces.json")
        state_pre = load(capture / "primary-state-pre.json")
        state_post = load(capture / "primary-state-post.json")
        gate = load(capture / "gate-activation.json")

        # Stage 1: candidate deployment, old live H, active runtime, M, gate absent.
        deployments = scenario["deployments"]
        old_files = deployments["primary_old"]["files"]
        updated_files = deployments["primary_updated"]["files"]
        self.assertTrue(old_files and updated_files)
        cli_key = ".local/share/hp/hp_lib/cli.py"
        self.assertNotIn(".local/share/hp/hp_lib/helper.py", old_files)
        self.assertNotIn(".local/share/hp/hp_lib/lifecycle.py", old_files)
        self.assertIn(".local/share/hp/hp_lib/helper.py", updated_files)
        self.assertIn(".local/share/hp/hp_lib/lifecycle.py", updated_files)
        self.assertNotEqual(old_files.get(cli_key), updated_files.get(cli_key))
        self.assertNotEqual(old_files, updated_files)
        updated_root = capture / "deployment-primary"
        updated_files_expected = helper_source_hash(updated_root)
        for rel, record in updated_files.items():
            path = updated_root / rel
            self.assertTrue(path.is_file(), rel)
            self.assertEqual(sha256(path), record["sha256"], rel)
            self.assertEqual(oct(path.stat().st_mode & 0o777), record["mode"], rel)

        h_info = pre["helper"]
        h_identity = pre["processes"]["helper"]["identity"]
        self.assertTrue(h_info["helper_live"])
        self.assertEqual(h_info["helper"]["process"], h_identity)
        self.assertEqual(h_info["helper"]["socket"], pre["observer"]["socket"])
        self.assertEqual(h_info["lifetime_lock"]["held"][0]["pid"], h_identity["pid"])
        self.assertEqual(len(h_info["lifetime_lock"]["held"]), 1)
        self.assertEqual(h_info["lifetime_lock"]["waiting"], [])
        self.assertTrue(h_info["fd_has_lock"])
        self.assertEqual(len(pre["helper_argv"]), 5)
        self.assertEqual(pre["helper_argv"][2:5], [
            "_helper", pre["observer"]["socket"], str(Path(pre["state_root"]).parent)])
        self.assertTrue(Path(pre["helper_argv"][1]).resolve().is_relative_to(Path(pre["deployment"])))
        self.assertEqual(unsafe["h_identity"], h_identity)
        self.assertTrue(unsafe["h_live"])
        self.assertEqual(unsafe["selected_helper_processes"][0]["pid"], h_identity["pid"])
        self.assertEqual(unsafe["selected_helper_processes"][0]["start"], h_identity["start"])
        self.assertEqual(unsafe["helper_start_lock"].get("held"), [])
        self.assertEqual(unsafe["helper_start_lock"].get("waiting"), [])
        self.assertFalse(unsafe["acquisition_exists"])
        self.assertIsNone(unsafe["acquisition"])
        self.assertFalse(unsafe["gate_activation_exists"])
        self.assertEqual(unsafe["pending_terminal_or_retirement"], [])
        self.assertTrue(unsafe["run_files"])
        for files in unsafe["run_files"].values():
            for forbidden in ("retirement.json", "withdrawn.json", "result.json", "failure.json", "stop.json", "stop-result.json"):
                self.assertNotIn(forbidden, files)
        self.assertTrue(pre["gate_env_pre"]["all_absent"], pre["gate_env_pre"])
        self.assertTrue(scenario["stages"]["update_start_wall"] > 0)
        self.assertTrue(post["gate_env_post"]["all_absent"], post["gate_env_post"])

        processes = pre["processes"]
        for role in ("helper", "supervisor", "original", "client"):
            self.assertTrue(processes[role]["live"], role)
        self.assertTrue(processes["control_child"])
        controller = processes["controller_record"]
        self.assertEqual(controller["pane_id"], pre["origin"]["pane_id"])
        self.assertEqual(controller["terminal_id"], pre["origin"]["terminal_id"])
        self.assertEqual(controller["process"], processes["client"]["identity"])
        self.assertTrue(controller.get("token"))
        self.assertEqual(pre["fixture_startup"]["pid"], processes["original"]["identity"]["pid"])
        self.assertEqual(pre["fixture_startup"]["start"], processes["original"]["identity"]["start"])
        self.assertTrue(pre["fixture_startup"]["stdin_isatty"])
        self.assertTrue(pre["fixture_startup"]["stdout_isatty"])
        before = pre["before_roundtrip"]
        self.assertEqual(before["received"]["nonce"], before["nonce"])
        self.assertEqual(before["received"]["pid"], pre["fixture_startup"]["pid"])
        self.assertEqual(before["received"]["start"], pre["fixture_startup"]["start"])
        self.assertEqual(before["received"]["response"], before["expected"])
        self.assertTrue(before["rendered"]["found"])
        self.assertIn(before["expected"], before["rendered"]["text_tail"])
        for forbidden in ("result.json", "failure.json", "stop.json", "withdrawn.json", "retirement.json"):
            self.assertNotIn(forbidden, processes["run_files"])
        self.assertEqual(pre["run"]["origin_tab_id"], pre["origin"]["tab_id"])
        self.assertEqual(pre["run"]["workspace_id"], pre["origin"]["workspace_id"])
        panes_pre = result_of(processes["public_panes"]).get("panes", [])
        self.assertTrue(any(p.get("pane_id") == pre["run"]["pane_id"]
                            and p.get("terminal_id") == pre["run"]["terminal_id"]
                            and p.get("tab_id") == pre["run"]["tab_id"] for p in panes_pre))
        snapshot_pre = result_of(processes["public_snapshot"]).get("snapshot", {})
        self.assertEqual(snapshot_pre.get("focused_pane_id"), pre["origin"]["pane_id"])
        self.assertTrue(pre["restart_shell"]["pane_id"])
        self.assertTrue(pre["restart_shell"]["terminal_id"])
        self.assertNotEqual(pre["real_socket_identity"]["ino"], pre["observer"]["socket_identity"]["ino"])
        self.assertTrue(pre["observer"]["live_process"]["live"])
        self.assertEqual(pre["primary_session"]["name"].startswith("hp-verify-"), True)

        # Stage 2: gate actually denied only old H cmdline and attempt reached verify.
        self.assertIsInstance(gate, dict, "gate activation missing")
        self.assertEqual(gate["target_path"], f"/proc/{h_identity['pid']}/cmdline")
        self.assertEqual(gate["target_pid"], h_identity["pid"])
        self.assertEqual(str(gate["target_start"]), str(h_identity["start"]))
        self.assertIn(gate["method"], ("read_bytes", "read_text"))
        self.assertIn(gate["exception"], ("PermissionError", "OSError"))
        self.assertTrue(gate.get("time_ns"))
        attempt_path = Path(traces["attempt_path"])
        attempt = traces["attempt"]
        self.assertIsInstance(attempt, dict)
        self.assertEqual(attempt["status"], "failed")
        self.assertEqual(attempt["kind"], "restart")
        self.assertEqual(attempt["socket"], pre["observer"]["socket"])
        self.assertEqual(attempt["process"]["pid"], gate["process"]["pid"])
        self.assertEqual(attempt["process"]["start"], gate["process"]["start"])
        self.assertEqual(attempt["old"]["process"], h_identity)
        self.assertIn(attempt["old"].get("disposition"), ("live", "unknown"))
        expected_server = f"{os.path.realpath(pre['observer']['socket'])}:{pre['observer']['socket_identity']['dev']}:{pre['observer']['socket_identity']['ino']}"
        self.assertEqual(attempt["server"], expected_server)
        stages = [item["stage"] for item in attempt["transitions"]]
        for required in ("created", "cleanup-check", "verify"):
            self.assertIn(required, stages)
        verify_steps = [item for item in attempt["transitions"]
                        if item["stage"] == "verify" and (item.get("old") or {}).get("process") == h_identity]
        self.assertTrue(verify_steps, attempt["transitions"])
        self.assertEqual(verify_steps[0]["old"].get("disposition"), "unknown")
        for forbidden in ("verified", "stop-requested", "stop-escalation", "old-absent",
                          "start", "readiness", "ready", "complete"):
            self.assertNotIn(forbidden, stages)
        self.assertEqual(post["helper_state"]["helper_live"], True)
        self.assertEqual(post["helper_state"]["helper"]["process"], h_identity)
        self.assertTrue(post["helper_state"]["fd_has_lock"])
        self.assertEqual(post["helper_state"]["lifetime_lock"]["held"][0]["pid"], h_identity["pid"])
        self.assertEqual(len(post["helper_state"]["lifetime_lock"]["held"]), 1)
        self.assertEqual(post["selected_helper_processes_final"], [unsafe["selected_helper_processes"][0]])
        self.assertFalse(post["acquisition_post_final"]["exists"])
        self.assertIsNone(post["acquisition_post_final"]["value"])

        # Stage 3: nonzero truthful failure, no guessed signal/replacement, preservation.
        self.assertNotEqual(str(disposition["shell_status"]).strip(), "0")
        self.assertNotIn("helper restart complete", disposition["stdout"].lower())
        self.assertIn("unsafe-gate", disposition["stderr"].lower())
        self.assertIn(str(attempt_path), disposition["stderr"])
        self.assertNotIn("complete", (attempt.get("new") or {}))
        self.assertIsNone(attempt.get("new"))
        after = scenario["stages"]["after_roundtrip"]
        self.assertEqual(after["received"]["nonce"], after["nonce"])
        self.assertEqual(after["received"]["pid"], pre["fixture_startup"]["pid"])
        self.assertEqual(after["received"]["start"], pre["fixture_startup"]["start"])
        self.assertEqual(after["received"]["response"], after["expected"])
        self.assertTrue(after["rendered"]["found"])
        self.assertIn(after["expected"], after["rendered"]["text_tail"])
        for forbidden in ("result.json", "failure.json", "stop.json", "withdrawn.json", "retirement.json", "stop-result.json"):
            self.assertNotIn(forbidden, post["run_files"])
        self.assertEqual(post["counter"], pre["counter"])
        self.assertEqual(state_post["run_id"], state_pre["run_id"])
        self.assertEqual(state_post["controller"], state_pre["controller"])
        self.assertEqual(state_post["ready"], state_pre["ready"])
        self.assertEqual({k: v for k, v in state_post["run"].items() if k != "origin_hosts"},
                         {k: v for k, v in state_pre["run"].items() if k != "origin_hosts"})
        if "origin_hosts" in state_post["run"]:
            self.assertEqual(state_post["run"]["origin_hosts"], [pre["origin"]["terminal_id"]])
        self.assertEqual(state_post["run_files"], state_pre["run_files"])
        for name, record in state_post["file_hashes"].items():
            if name != "run.json":
                self.assertEqual(record, state_pre["file_hashes"][name], name)
        for role in ("A", "S", "C", "K", "H"):
            self.assertTrue(state_post["processes"][role]["live"], role)
            self.assertEqual(state_post["processes"][role]["identity"], state_pre["processes"][role]["identity"])
        for role in ("supervisor", "original", "client"):
            self.assertTrue(post[role]["live"], role)
            self.assertEqual(post[role]["identity"], pre["processes"][role]["identity"])
        snapshot_post = result_of(post["public_snapshot"]).get("snapshot", {})
        self.assertEqual(snapshot_post.get("focused_pane_id"), pre["origin"]["pane_id"])
        # R's proxy peer must have issued no mutating API request.
        proxy_state = traces.get("proxy_state") or {}
        r_pid = attempt["process"]["pid"]
        r_conns = {peer.get("conn") for peer in proxy_state.get("peers", []) if peer.get("pid") == r_pid}
        mutating = {"pane.close", "pane.move", "pane.focus", "pane.split", "pane.release_agent",
                    "tab.create", "tab.close", "tab.move", "tab.rename", "agent.rename",
                    "layout.apply"}
        for req in proxy_state.get("requests", []):
            if req.get("conn") in r_conns:
                self.assertNotIn(req.get("method"), mutating)

        # Stage 4: durable private truthful attempt record and diagnostics.
        self.assertTrue(attempt_path.is_absolute())
        self.assertEqual(attempt_path.parent.name, attempt["attempt_id"])
        self.assertEqual(attempt_path.name, "attempt.json")
        self.assertEqual(attempt_path.parent.parent.parent, Path(pre["state_root"]))
        self.assertEqual(attempt_path.parent.parent.name, "helper-commands")
        attempt_stat = traces["attempt_stat"]
        self.assertTrue(attempt_stat["exists"])
        self.assertEqual(int(attempt_stat["file_mode"], 0) & 0o077, 0)
        self.assertEqual(int(attempt_stat["dir_mode"], 0) & 0o077, 0)
        self.assertEqual(int(attempt_stat["commands_mode"], 0) & 0o077, 0)
        self.assertEqual(attempt_stat["uid"], os.getuid())
        self.assertEqual(attempt_stat["dir_uid"], os.getuid())
        self.assertEqual(attempt_stat["commands_uid"], os.getuid())
        self.assertEqual(attempt_stat["path"], str(attempt_path))
        self.assertEqual(attempt["stage"], "verify")
        self.assertTrue(attempt["reason"])
        self.assertIn("unsafe-gate", attempt["reason"].lower())
        self.assertTrue(attempt.get("traceback"))
        self.assertIn("PermissionError", attempt["traceback"])
        self.assertIn("verify_helper_process", attempt["traceback"])
        self.assertIn("HP-UNSAFE-GATE", attempt["traceback"])
        self.assertEqual(attempt["source"], helper_source_hash(updated_root))
        paths = attempt["paths"]
        for key in ("attempt", "helper_log", "reconcile_status", "helper_ready"):
            self.assertTrue(Path(paths[key]).is_absolute(), key)
        diag_paths = traces["diag_paths"]
        for key in ("attempt", "helper_log", "reconcile_status", "helper_ready"):
            recorded = diag_paths[key]
            self.assertEqual(recorded["path"], paths[key])
            if not recorded["exists"]:
                self.assertIn(paths[key], disposition["stderr"])
                self.assertIn("(not available)", disposition["stderr"])
        self.assertTrue(diag_paths["attempt"]["exists"])
        self.assertEqual(diag_paths["attempt"]["path"], str(attempt_path))
        self.assertFalse(diag_paths["helper_ready"]["exists"])
        self.assertNotIn(before["nonce"], json.dumps(attempt, default=str))
        self.assertNotIn(after["nonce"], json.dumps(attempt, default=str))
        self.assertNotIn("FIXTURE_RECORD_DIR", json.dumps(attempt, default=str))
        self.assertEqual(unsafe["helper_record"]["process"], h_identity)
        self.assertEqual(unsafe["helper_record"]["socket"], pre["observer"]["socket"])


if __name__ == "__main__":
    unittest.main()
