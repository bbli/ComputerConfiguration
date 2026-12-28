"""HELPER-RESTART-START-FAIL: spawn failure and pre-readiness death are truthful."""
from __future__ import annotations

import hashlib
import json
import os
import signal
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


class TestHelperRestartStartFail(unittest.TestCase):
    def test_helper_restart_start_fail(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (load(Path(map_path))["HELPER-RESTART-START-FAIL"] if map_path else
                         os.environ.get("HP_HELPER_RESTART_START_FAIL_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR"))
        self.assertTrue(capture_value, "capture binding required")
        case = Path(capture_value)
        self.assertTrue(case.is_absolute() and case.is_dir())

        top = load(case / "driver-status.json")
        self.assertTrue(top.get("ok"), top)
        self.assertEqual(set(top.get("branches", {})), {"spawn-fail", "death"})
        for branch in ("spawn-fail", "death"):
            with self.subTest(branch=branch):
                self.check_branch(case / branch, branch)

    def check_branch(self, cap: Path, branch: str):
        status = load(cap / "driver-status.json")
        self.assertTrue(status.get("ok"), status)
        self.assertIsNone(status.get("error"))
        self.assertTrue(status.get("cleanup_ok"), status.get("cleanup"))
        self.assertIsNone(status.get("cleanup_exception"))
        scenario = load(cap / "scenario.json")
        self.assertTrue(scenario.get("ok"), scenario)
        self.assertEqual(scenario.get("branch"), branch)
        pre = load(cap / "primary-pre.json")
        precondition = load(cap / "start-fail-precondition.json")
        post = load(cap / "primary-post.json")
        disposition = load(cap / "restart-disposition.json")
        traces = load(cap / "traces.json")
        state_pre = load(cap / "primary-state-pre.json")
        state_post = load(cap / "primary-state-post.json")
        self.assertEqual(disposition["branch"], branch)

        # Stage 1 — candidate deployment, old live H, established runtime.
        deployments = scenario["deployments"]
        old_files = deployments["primary_old"]["files"]
        updated_files = deployments["primary_updated"]["files"]
        self.assertTrue(old_files and updated_files)
        self.assertNotIn(".local/share/hp/hp_lib/helper.py", old_files)
        self.assertNotIn(".local/share/hp/hp_lib/lifecycle.py", old_files)
        self.assertIn(".local/share/hp/hp_lib/helper.py", updated_files)
        self.assertIn(".local/share/hp/hp_lib/lifecycle.py", updated_files)
        self.assertNotEqual(old_files.get(".local/share/hp/hp_lib/cli.py"), updated_files.get(".local/share/hp/hp_lib/cli.py"))
        self.assertNotEqual(old_files, updated_files)
        updated_root = cap / "deployment-primary"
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
        self.assertEqual(len(h_info["lifetime_lock"]["held"]), 1)
        self.assertEqual(h_info["lifetime_lock"]["held"][0]["pid"], h_identity["pid"])
        self.assertEqual(h_info["lifetime_lock"]["waiting"], [])
        self.assertTrue(h_info["fd_has_lock"])
        self.assertEqual(len(pre["helper_argv"]), 5)
        self.assertEqual(pre["helper_argv"][2:5], ["_helper", pre["observer"]["socket"], str(Path(pre["state_root"]).parent)])
        self.assertTrue(Path(pre["helper_argv"][1]).resolve().is_relative_to(Path(pre["deployment"])))
        self.assertEqual(precondition["h_identity"], h_identity)
        self.assertTrue(precondition["h_live"])
        self.assertEqual(precondition["helper_start_lock"].get("held"), [])
        self.assertEqual(precondition["helper_start_lock"].get("waiting"), [])
        self.assertFalse(precondition["acquisition_exists"])
        self.assertIsNone(precondition["acquisition"])
        self.assertEqual(precondition["pending_terminal_or_retirement"], [])
        for files in precondition["run_files"].values():
            for forbidden in ("retirement.json", "withdrawn.json", "result.json", "failure.json", "stop.json", "stop-result.json"):
                self.assertNotIn(forbidden, files)
        self.assertTrue(pre["gate_env_pre"]["all_absent"], pre["gate_env_pre"])
        self.assertTrue(post["gate_env_post"]["all_absent"], post["gate_env_post"])
        self.assertTrue(scenario["stages"]["update_start_wall"] > 0)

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
        self.assertTrue(pre["restart_shell"]["pane_id"] and pre["restart_shell"]["terminal_id"])
        self.assertNotEqual(pre["real_socket_identity"]["ino"], pre["observer"]["socket_identity"]["ino"])
        self.assertTrue(pre["observer"]["live_process"]["live"])
        self.assertTrue(pre["primary_session"]["name"].startswith("hp-verify-"))

        # Stage 2 — verified old H stop and observed absence before replacement start.
        attempt_path = Path(traces["attempt_path"])
        attempt = traces["attempt"]
        self.assertIsInstance(attempt, dict)
        self.assertEqual(attempt["kind"], "restart")
        self.assertEqual(attempt["socket"], pre["observer"]["socket"])
        expected_server = f"{os.path.realpath(pre['observer']['socket'])}:{pre['observer']['socket_identity']['dev']}:{pre['observer']['socket_identity']['ino']}"
        self.assertEqual(attempt["server"], expected_server)
        self.assertEqual(attempt["old"]["process"], h_identity)
        self.assertEqual(attempt["old"]["disposition"], "absent")
        stages = [item["stage"] for item in attempt["transitions"]]
        for required in ("created", "cleanup-check", "verify", "verified", "stop-requested", "old-absent", "start"):
            self.assertIn(required, stages)
        self.assertLess(stages.index("verified"), stages.index("old-absent"))
        self.assertLess(stages.index("old-absent"), stages.index("start"))
        self.assertEqual(stages.count("old-absent"), 1)
        self.assertFalse(post["helper_state"]["helper_live"])
        self.assertEqual(post["helper_state"]["lifetime_lock"].get("held"), [])
        self.assertEqual(post["helper_state"]["lifetime_lock"].get("waiting"), [])
        self.assertEqual(post["selected_helper_processes_final"], [])
        self.assertEqual(post["acquisition_post_final"]["exists"], False)
        self.assertIsNone(post["acquisition_post_final"]["value"])
        self.assertEqual(len(disposition["attempt_paths"]), 1)

        # Stage 3 — branch-specific failure stimulus actually reached product boundary.
        if branch == "spawn-fail":
            gate = load(cap / "gate-activation.json")
            self.assertIsInstance(gate, dict, "start gate activation missing")
            self.assertIn(gate["exception"], ("PermissionError", "OSError"))
            self.assertEqual(gate["process"], attempt["process"])
            self.assertEqual(gate["target_socket"], pre["observer"]["socket"])
            self.assertEqual(gate["target_state_parent"], str(Path(pre["state_root"]).parent))
            self.assertGreaterEqual(len(gate["argv"]), 6)
            self.assertEqual(gate["argv"][2:5], ["_helper", pre["observer"]["socket"], str(Path(pre["state_root"]).parent)])
            self.assertTrue(gate["argv"][5])
            self.assertLessEqual(disposition["start_ns"], gate["time_ns"])
            self.assertLessEqual(gate["time_ns"], disposition["status_time_ns"])
            self.assertIsNone(attempt.get("new"))
            self.assertNotIn("readiness", stages)
            self.assertEqual(post["helper_state"]["helper_live"], False)
            for forbidden in ("ready", "complete"):
                self.assertNotIn(forbidden, stages)
        else:
            held = load(cap / "death-held-window.json")
            before_death = load(cap / "death-before-readiness.json")
            kill = load(cap / "death-kill.json")
            release = load(cap / "release.json")
            j_identity = held["j_identity"]
            self.assertNotEqual(j_identity, h_identity)
            self.assertTrue(held["j_process"]["live"])
            self.assertEqual(held["proxy_state"]["subscription_acknowledged"]["peer"]["identity"], j_identity)
            held_response = held["proxy_state"]["held"]
            self.assertEqual(held_response["status"], "holding")
            self.assertEqual(held_response["request"]["method"], "pane.list")
            self.assertEqual(held_response["peer"]["identity"], j_identity)
            self.assertIs(held_response["forwarded_to_client"], False)
            self.assertIsInstance(held_response["response"], dict)
            self.assertEqual(held["attempt"]["new"]["process"], j_identity)
            self.assertEqual(held["attempt"]["new"]["disposition"], "live")
            self.assertEqual(held["attempt"]["stage"], "readiness")
            self.assertFalse(held["ready_matches_j_attempt"])
            self.assertTrue(kill["killed"])
            self.assertEqual(kill["identity"], j_identity)
            self.assertEqual(kill["method"], "pidfd_send_signal")
            self.assertEqual(int(kill["signal"]), int(signal.SIGKILL))
            self.assertLessEqual(kill["start_ns"], kill["end_ns"])
            self.assertFalse(before_death["j_live_after"])
            self.assertFalse(before_death["h_live_after"])
            self.assertFalse(before_death["proxy_state_after_kill"]["held"]["forwarded_to_client"])
            self.assertLessEqual(kill["start_ns"], before_death["time_ns"])
            self.assertLessEqual(before_death["time_ns"], release["time_ns"])
            self.assertEqual(attempt["new"], {"process": j_identity, "disposition": "absent"})
            self.assertEqual(len(attempt["transitions"]), len(stages))
            readiness = [item for item in attempt["transitions"] if item["stage"] == "readiness" and (item.get("new") or {}).get("process") == j_identity]
            self.assertTrue(readiness)
            self.assertTrue(any((item.get("new") or {}) == {"process": j_identity, "disposition": "live"} for item in readiness))
            start_failed = [item for item in attempt["transitions"] if item["stage"] == "start-failed" and (item.get("new") or {}).get("process") == j_identity]
            self.assertTrue(start_failed)
            self.assertEqual(start_failed[-1]["new"]["disposition"], "absent")
            for forbidden in ("ready", "complete"):
                self.assertNotIn(forbidden, stages)
            helper_ready = traces["diag_paths"].get("helper_ready")
            self.assertIsNotNone(helper_ready)
            self.assertFalse(helper_ready["exists"])

        # Stage 4 — truthful nonzero failure, branch-correct stage/reason/no false success.
        self.assertNotEqual(str(disposition["shell_status"]).strip(), "0")
        self.assertNotIn("helper restart complete", disposition["stdout"].lower())
        self.assertIn("helper coordination unavailable", disposition["stderr"].lower())
        self.assertIn(str(attempt_path), disposition["stderr"])
        self.assertEqual(attempt["status"], "failed")
        self.assertIn("helper coordination unavailable", attempt["reason"])
        self.assertTrue(attempt["reason"])
        self.assertEqual(attempt["source"], helper_source_hash(updated_root))
        if branch == "spawn-fail":
            self.assertEqual(attempt["stage"], "start")
            self.assertIn("hp-start-gate", attempt["reason"].lower())
            self.assertIn("hp-start-gate", disposition["stderr"].lower())
            self.assertTrue(attempt.get("traceback"))
            self.assertIn("PermissionError", attempt["traceback"])
            self.assertIn("spawn_helper", attempt["traceback"])
            self.assertIn("HP-START-GATE", attempt["traceback"])
            self.assertNotIn("replacement exited before readiness", attempt["reason"].lower())
        else:
            self.assertEqual(attempt["stage"], "start-failed")
            self.assertIn("replacement exited before readiness", attempt["reason"].lower())
            self.assertIn("replacement exited before readiness", disposition["stderr"].lower())
            self.assertNotIn("traceback", attempt)
            self.assertEqual(attempt["new"]["disposition"], "absent")
            self.assertEqual(attempt["old"]["disposition"], "absent")

        # Stage 5 — no rollback/second startup; runtime preserved and client roundtrips.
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
        for role in ("A", "S", "C", "K"):
            self.assertTrue(state_post["processes"][role]["live"], role)
            self.assertEqual(state_post["processes"][role]["identity"], state_pre["processes"][role]["identity"])
        self.assertFalse(state_post["processes"]["H"]["live"])
        if branch == "death":
            self.assertFalse(state_post["processes"]["J"]["live"])
        for role in ("supervisor", "original", "client"):
            self.assertTrue(post[role]["live"], role)
            self.assertEqual(post[role]["identity"], pre["processes"][role]["identity"])
        snapshot_post = result_of(post["public_snapshot"]).get("snapshot", {})
        self.assertEqual(snapshot_post.get("focused_pane_id"), pre["origin"]["pane_id"])
        proxy_state = traces.get("proxy_state") or {}
        r_pid = attempt["process"]["pid"]
        r_conns = {peer.get("conn") for peer in proxy_state.get("peers", []) if peer.get("pid") == r_pid}
        mutating = {"pane.close", "pane.move", "pane.focus", "pane.split", "pane.release_agent",
                    "tab.create", "tab.close", "tab.move", "tab.rename", "agent.rename", "layout.apply"}
        for req in proxy_state.get("requests", []):
            if req.get("conn") in r_conns:
                self.assertNotIn(req.get("method"), mutating)
        # No automatic retry or second helper in bounded post-return window.
        self.assertEqual(post["selected_helper_processes_final"], [])
        self.assertFalse(post["acquisition_post_final"]["exists"])

        # Stage 6 — durable private diagnostics, correct identities/paths/no leakage.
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
        self.assertNotIn(before["nonce"], json.dumps(attempt, default=str))
        self.assertNotIn(after["nonce"], json.dumps(attempt, default=str))
        self.assertNotIn("FIXTURE_RECORD_DIR", json.dumps(attempt, default=str))



if __name__ == "__main__":
    unittest.main()
