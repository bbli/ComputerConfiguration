"""HELPER-RESTART-DIAGNOSTICS: A failure survives a distinct successful B."""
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


class TestHelperRestartDiagnostics(unittest.TestCase):
    def test_helper_restart_diagnostics(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (load(Path(map_path))["HELPER-RESTART-DIAGNOSTICS"] if map_path else
                         os.environ.get("HP_HELPER_RESTART_DIAGNOSTICS_CAPTURE_DIR")
                         or os.environ.get("CAPTURE_DIR"))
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
        secondary_pre = load(capture / "secondary-pre.json")
        secondary_post = load(capture / "secondary-post.json")
        state_pre = load(capture / "primary-state-pre.json")
        state_pre_b = load(capture / "primary-state-pre-b.json")
        state_post = load(capture / "primary-state-post.json")
        q_pre = load(capture / "secondary-state-pre.json")
        q_post = load(capture / "secondary-state-post.json")
        a_disp = load(capture / "restart-a-disposition.json")
        b_disp = load(capture / "restart-b-disposition.json")
        a_snap = load(capture / "a-attempt-snapshot.json")
        b_snap = load(capture / "b-attempt-snapshot.json")
        a_after_b = load(capture / "a-after-b.json")
        pre_b = load(capture / "pre-b-window.json")
        a_imm = load(capture / "a-immediate-state.json")
        post = load(capture / "primary-post.json")
        gate = load(capture / "gate-activation.json")
        privacy = load(capture / "privacy.json")
        b_after_b = load(capture / "b-after-b.json")

        # Stage 1 precondition: stable source/server/runtime/old H and Q.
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
        self.assertTrue(h_info["owned_helper"])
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
        self.assertEqual(pre["pending_terminal_or_retirement"], [])
        self.assertTrue(pre["gate_env_pre"]["all_absent"], pre["gate_env_pre"])
        self.assertTrue(scenario["stages"]["update_start_wall"] > 0)
        for role in ("helper", "supervisor", "original", "client"):
            self.assertTrue(pre["processes"][role]["live"], role)
        self.assertTrue(pre["processes"]["control_child"])
        controller = pre["processes"]["controller_record"]
        self.assertEqual(controller["pane_id"], pre["origin"]["pane_id"])
        self.assertEqual(controller["terminal_id"], pre["origin"]["terminal_id"])
        self.assertEqual(controller["process"], pre["processes"]["client"]["identity"])
        self.assertTrue(controller.get("token"))
        self.assertEqual(pre["fixture_startup"]["pid"], pre["processes"]["original"]["identity"]["pid"])
        self.assertEqual(pre["fixture_startup"]["start"], pre["processes"]["original"]["identity"]["start"])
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
            self.assertNotIn(forbidden, pre["processes"]["run_files"])
        self.assertEqual(pre["run"]["origin_tab_id"], pre["origin"]["tab_id"])
        self.assertEqual(pre["run"]["workspace_id"], pre["origin"]["workspace_id"])
        panes_pre = result_of(pre["processes"]["public_panes"]).get("panes", [])
        self.assertTrue(any(p.get("pane_id") == pre["run"]["pane_id"]
                            and p.get("terminal_id") == pre["run"]["terminal_id"]
                            and p.get("tab_id") == pre["run"]["tab_id"] for p in panes_pre))
        snapshot_pre = result_of(pre["processes"]["public_snapshot"]).get("snapshot", {})
        self.assertEqual(snapshot_pre.get("focused_pane_id"), pre["origin"]["pane_id"])
        self.assertTrue(pre["restart_shell"]["pane_id"])
        self.assertNotEqual(pre["real_socket_identity"]["ino"], pre["observer"]["socket_identity"]["ino"])
        self.assertTrue(pre["observer"]["live_process"]["live"])
        self.assertEqual(pre["primary_session"]["name"].startswith("hp-verify-"), True)

        # Q is an independent live secondary source.
        q_h_info = secondary_pre["helper"]
        q_h_identity = q_h_info["helper"]["process"]
        self.assertEqual(q_h_identity, scenario["identities"]["H2"])
        self.assertTrue(q_h_info["owned_helper"])
        self.assertTrue(q_h_info["helper_live"])
        self.assertEqual(q_h_info["helper"]["socket"], secondary_pre["session"]["socket_path"])
        q_proc = secondary_pre["processes"]
        for role in ("helper", "supervisor", "original", "client"):
            self.assertTrue(q_proc[role]["live"], role)
        for key in ("run_id", "controller", "ready", "run", "file_hashes"):
            self.assertEqual(q_post[key], q_pre[key], key)

        # Stage 2 precondition: exact test-only failure, H/runtime preserved.
        self.assertIsInstance(gate, dict, "gate activation missing")
        self.assertEqual(gate["target_path"], f"/proc/{h_identity['pid']}/cmdline")
        self.assertEqual(gate["target_pid"], h_identity["pid"])
        self.assertEqual(str(gate["target_start"]), str(h_identity["start"]))
        self.assertIn(gate["method"], ("read_bytes", "read_text"))
        self.assertIn(gate["exception"], ("PermissionError", "OSError"))
        self.assertTrue(gate.get("time_ns"))
        a_path = Path(a_snap["path"])
        a_record = a_snap["record"]
        self.assertIsInstance(a_record, dict)
        self.assertEqual(a_record["status"], "failed")
        self.assertEqual(a_record["kind"], "restart")
        self.assertEqual(a_record["process"]["pid"], gate["process"]["pid"])
        self.assertEqual(a_record["process"]["start"], gate["process"]["start"])
        self.assertEqual(a_record["old"]["process"], h_identity)
        self.assertIn(a_record["old"].get("disposition"), ("live", "unknown"))
        self.assertIsNone(a_record.get("new"))
        a_stages = [item["stage"] for item in a_record["transitions"]]
        for required in ("created", "cleanup-check", "verify"):
            self.assertIn(required, a_stages)
        for forbidden in ("verified", "stop-requested", "stop-escalation", "old-absent",
                          "start", "readiness", "ready", "complete"):
            self.assertNotIn(forbidden, a_stages)
        verify_steps = [item for item in a_record["transitions"]
                        if item["stage"] == "verify" and (item.get("old") or {}).get("process") == h_identity]
        self.assertTrue(verify_steps, a_record["transitions"])
        self.assertTrue(pre_b["h_live"])
        self.assertEqual(pre_b["helper"]["helper"]["process"], h_identity)
        self.assertTrue(pre_b["helper"]["owned_helper"])
        self.assertEqual(len(pre_b["selected_helpers"]), 1)
        self.assertEqual(pre_b["selected_helpers"][0]["pid"], h_identity["pid"])
        self.assertEqual(pre_b["selected_helpers"][0]["start"], h_identity["start"])
        self.assertEqual(a_imm["helper"]["helper"]["process"], h_identity)
        self.assertEqual(a_imm["selected_helpers"], pre_b["selected_helpers"])
        self.assertTrue(a_imm["h_live"])
        self.assertTrue(pre_b["attempt_paths"] and len(pre_b["attempt_paths"]) == 1)
        self.assertEqual(pre_b["attempt_paths"][0], str(a_path))

        # Stage 3 precondition: B is a distinct real explicit successful retry.
        self.assertNotEqual(str(a_disp["shell_status"]).strip(), "0")
        self.assertEqual(str(b_disp["shell_status"]).strip(), "0")
        self.assertTrue(b_snap["path"])
        b_path = Path(b_snap["path"])
        b_record = b_snap["record"]
        self.assertNotEqual(a_path, b_path)
        self.assertNotEqual(a_record["attempt_id"], b_record["attempt_id"])
        self.assertEqual(b_record["kind"], "restart")
        self.assertEqual(b_record["status"], "success")
        self.assertEqual(b_record["stage"], "complete")
        self.assertIsNone(b_record.get("traceback"))
        self.assertEqual(b_record["server"], a_record["server"])
        self.assertEqual(b_record["source"], a_record["source"])
        self.assertEqual(b_record["source"], helper_source_hash(updated_root))
        j_identity = b_record["new"]["process"]
        self.assertNotEqual(j_identity, h_identity)
        self.assertEqual(j_identity, post["helper_state"]["helper"]["process"])
        self.assertTrue(post["helper_state"]["helper_live"])
        self.assertTrue(post["helper_state"]["owned_helper"])
        self.assertEqual(post["helper_state"]["helper"]["process"], j_identity)
        self.assertEqual(post["helper_state"]["lifetime_lock"]["held"][0]["pid"], j_identity["pid"])
        self.assertEqual(len(post["helper_state"]["lifetime_lock"]["held"]), 1)
        self.assertTrue(post["helper_state"]["fd_has_lock"])
        self.assertEqual(len(post["selected_helper_processes"]), 1)
        self.assertEqual(post["selected_helper_processes"][0]["pid"], j_identity["pid"])
        self.assertEqual(post["selected_helper_processes"][0]["start"], j_identity["start"])
        self.assertFalse(state_post["processes"]["H"]["live"])
        self.assertEqual(b_record["old"].get("disposition"), "absent")
        self.assertEqual(b_record["old"]["process"], h_identity)
        self.assertEqual(b_record["new"].get("disposition"), "live")
        ready = b_disp["ready"]
        self.assertTrue(ready)
        self.assertEqual(ready["process"], j_identity)
        self.assertEqual(ready["attempt_id"], b_record["attempt_id"])
        self.assertEqual(ready["server"], b_record["server"])
        self.assertEqual(ready["source"], b_record["source"])
        self.assertTrue(ready.get("subscription_acknowledged"))
        self.assertTrue(ready.get("initial_pass_completed"))
        self.assertTrue(post["gate_env_post"]["all_absent"], post["gate_env_post"])

        # Stage 4 outcome: A is nonzero and its printed diagnostics are truthful.
        self.assertNotIn("helper restart complete", a_disp["stdout"].lower())
        self.assertTrue(a_path.is_absolute())
        self.assertEqual(a_path.parent.name, a_record["attempt_id"])
        self.assertEqual(a_path.name, "attempt.json")
        self.assertEqual(a_path.parent.parent.parent, Path(pre["state_root"]))
        self.assertEqual(a_path.parent.parent.name, "helper-commands")
        a_stat = a_snap["stat"]
        self.assertTrue(a_stat["exists"])
        self.assertEqual(int(a_stat["file_mode"], 0) & 0o077, 0)
        self.assertEqual(int(a_stat["dir_mode"], 0) & 0o077, 0)
        self.assertEqual(int(a_stat["commands_mode"], 0) & 0o077, 0)
        self.assertEqual(a_stat["uid"], os.getuid())
        self.assertEqual(a_stat["dir_uid"], os.getuid())
        self.assertEqual(a_stat["commands_uid"], os.getuid())
        self.assertEqual(a_stat["path"], str(a_path))
        self.assertEqual(a_record["stage"], "verify")
        self.assertTrue(a_record["reason"])
        self.assertIn("unsafe-gate", a_record["reason"].lower())
        self.assertTrue(a_record.get("traceback"))
        self.assertIn("PermissionError", a_record["traceback"])
        self.assertIn("verify_helper_process", a_record["traceback"])
        self.assertIn("HP-UNSAFE-GATE", a_record["traceback"])
        expected_server = f"{os.path.realpath(pre['observer']['socket'])}:{pre['observer']['socket_identity']['dev']}:{pre['observer']['socket_identity']['ino']}"
        self.assertEqual(a_record["server"], expected_server)
        a_paths = a_record["paths"]
        for key in ("attempt", "helper_log", "reconcile_status", "helper_ready"):
            self.assertTrue(Path(a_paths[key]).is_absolute(), key)
            marker = f"{key}: {a_paths[key]}"
            self.assertIn(marker, a_disp["stderr"])
            actual = a_snap["diag_paths_at_return"][key]
            self.assertEqual(actual["path"], a_paths[key])
            if not actual["exists"]:
                self.assertIn(f"{marker} (not available)", a_disp["stderr"])
        self.assertTrue(a_snap["diag_paths_at_return"]["attempt"]["exists"])
        self.assertEqual(a_snap["diag_paths_at_return"]["attempt"]["path"], str(a_path))

        # Stage 5 outcome: B is distinct/successful and A's exact bytes persist.
        self.assertEqual(a_after_b["path"], str(a_path))
        self.assertTrue(a_after_b["exists"])
        self.assertEqual(a_after_b["sha256"], a_snap["sha256"])
        self.assertEqual(a_after_b["raw_text"], a_snap["raw_text"])
        self.assertEqual(a_after_b["record"], a_snap["record"])
        self.assertEqual(a_after_b["stat"], a_snap["stat"])
        self.assertTrue(b_after_b["exists"])
        self.assertEqual(b_after_b["sha256"], b_snap["sha256"])
        self.assertEqual(b_after_b["raw_text"], b_snap["raw_text"])
        self.assertEqual(sorted(post["attempt_paths_final"]), sorted([str(a_path), str(b_path)]))
        self.assertEqual(len(post["attempt_paths_final"]), 2)
        self.assertEqual(b_record["attempt_id"], b_path.parent.name)
        self.assertEqual(b_record["new"]["process"], j_identity)
        self.assertEqual(b_record["status"], "success")
        self.assertGreater(post["reconcile_status_mtime_ns"], b_disp["status_time_ns"])
        self.assertTrue(post["reconcile_status"].get("ok"))

        # Stage 6 outcome: private, bounded, truthful, no injected app material.
        b_stat = b_snap["stat"]
        for rec in (a_stat, b_stat):
            self.assertEqual(int(rec["file_mode"], 0) & 0o077, 0)
            self.assertEqual(int(rec["dir_mode"], 0) & 0o077, 0)
            self.assertEqual(int(rec["commands_mode"], 0) & 0o077, 0)
            self.assertEqual(rec["uid"], os.getuid())
        for text in (a_snap["raw_text"], b_snap["raw_text"], a_disp["stdout"], a_disp["stderr"],
                     b_disp["stdout"], b_disp["stderr"]):
            self.assertNotIn(privacy["env_sentinel"], text)
            for nonce in privacy["nonces"]:
                self.assertNotIn(nonce, text)
            for key in privacy["fixture_keys"]:
                self.assertNotIn(key, text)
        for record in (a_record, b_record):
            serialized = json.dumps(record, sort_keys=True)
            self.assertNotIn(privacy["env_sentinel"], serialized)
            for nonce in privacy["nonces"]:
                self.assertNotIn(nonce, serialized)
            for key in ("environment", "env", "transcript", "prompt", "raw_output", "output"):
                self.assertNotIn(key, record)
            self.assertLess(len(serialized), 50000)
            transitions = record["transitions"]
            self.assertGreaterEqual(len(transitions), 2)
            self.assertLessEqual(len(transitions), 48)
            for item in transitions:
                self.assertIn("time", item)
                self.assertIn("monotonic", item)
            mono = [item["monotonic"] for item in transitions]
            self.assertEqual(mono, sorted(mono))
        self.assertTrue(gate["message"].startswith("HP-UNSAFE-GATE:"))
        self.assertIsNone(a_record.get("new"))
        self.assertIn(a_record["old"]["disposition"], ("live", "unknown"))
        self.assertEqual(b_record["old"]["disposition"], "absent")
        self.assertTrue(a_record.get("traceback"))
        self.assertIsNone(b_snap["record"].get("traceback"))
        self.assertEqual(privacy["a_diag_paths_at_return"]["attempt"]["path"], str(a_path))
        self.assertEqual(privacy["b_diag_paths_at_return"]["attempt"]["path"], str(b_path))

        # Stage 7 outcome: no implicit retry; only explicit B replaces helper;
        # primary runtime, secondary source and interaction are preserved.
        for role in ("A", "S", "C", "K"):
            self.assertTrue(state_pre_b["processes"][role]["live"], role)
            self.assertEqual(state_pre_b["processes"][role]["identity"], state_pre["processes"][role]["identity"])
        self.assertTrue(pre_b["processes"]["supervisor"]["live"])
        self.assertTrue(pre_b["processes"]["original"]["live"])
        self.assertTrue(pre_b["processes"]["client"]["live"])
        self.assertEqual(pre_b["processes"]["controller_record"], pre["processes"]["controller_record"])
        self.assertTrue(pre_b["processes"]["control_child"])
        self.assertEqual(pre_b["processes"]["control_child"]["pid"], pre["processes"]["control_child"]["pid"])
        self.assertEqual(pre_b["processes"]["run_files"], pre["processes"]["run_files"])
        self.assertEqual(pre_b["a_after_roundtrip"]["received"]["nonce"], pre_b["a_after_roundtrip"]["nonce"])
        self.assertEqual(pre_b["a_after_roundtrip"]["received"]["pid"], pre["fixture_startup"]["pid"])
        self.assertEqual(pre_b["a_after_roundtrip"]["received"]["start"], pre["fixture_startup"]["start"])
        self.assertTrue(pre_b["a_after_roundtrip"]["rendered"]["found"])
        self.assertEqual(pre_b["attempt_paths"], [str(a_path)])
        self.assertEqual(pre_b["selected_helpers"], [{
            "pid": h_identity["pid"], "start": h_identity["start"],
            "argv": pre_b["selected_helpers"][0]["argv"], "new_style": pre_b["selected_helpers"][0]["new_style"],
        }])
        self.assertTrue(pre_b["reconcile_status"].get("ok"))
        # No signal/spawn action is present in A's failed record.
        for item in a_record["transitions"]:
            self.assertNotIn(item["stage"], ("stop-requested", "stop-escalation", "start", "complete"))
        self.assertEqual(secondary_post["helper"]["helper"]["process"], q_h_identity)
        self.assertTrue(secondary_post["helper"]["owned_helper"])
        for role in ("A2", "S2", "H2"):
            self.assertTrue(q_post["processes"][role]["live"], role)
            self.assertEqual(q_post["processes"][role]["identity"], q_pre["processes"][role]["identity"])
        for role in ("A2", "S2", "H2"):
            self.assertIn(role, scenario["identities"])
        for role in ("A", "S", "C", "K"):
            self.assertTrue(state_post["processes"][role]["live"], role)
            self.assertEqual(state_post["processes"][role]["identity"], state_pre["processes"][role]["identity"])
        self.assertTrue(post["supervisor"]["live"])
        self.assertTrue(post["original"]["live"])
        self.assertTrue(post["client"]["live"])
        self.assertEqual(post["controller_record"], pre["processes"]["controller_record"])
        self.assertTrue(post["control_child"])
        self.assertEqual(post["control_child"]["pid"], pre["processes"]["control_child"]["pid"])
        self.assertEqual(post["run_files"], pre["processes"]["run_files"])
        self.assertEqual(post["counter"], pre["counter"])
        self.assertEqual(post["gate_env_post"]["all_absent"], True)
        snapshot_post = result_of(post["public_snapshot"]).get("snapshot", {})
        self.assertEqual(snapshot_post.get("focused_pane_id"), pre["origin"]["pane_id"])
        after = post["a_after_b"]
        self.assertEqual(after["raw_text"], a_snap["raw_text"])
        self.assertEqual(after["sha256"], a_snap["sha256"])
        after_rt = pre_b["a_after_roundtrip"]
        self.assertEqual(after_rt["received"]["nonce"], after_rt["nonce"])
        self.assertEqual(after_rt["received"]["pid"], pre["fixture_startup"]["pid"])
        self.assertEqual(after_rt["received"]["start"], pre["fixture_startup"]["start"])
        self.assertEqual(after_rt["received"]["response"], after_rt["expected"])
        self.assertTrue(after_rt["rendered"]["found"])
        self.assertIn(after_rt["expected"], after_rt["rendered"]["text_tail"])
        # Post-B later interaction and state preservation.
        after_b = post
        # b_after roundtrip is stored in stages/scenario; retrieve from scenario stages.
        b_rt = scenario["stages"]["b_after_roundtrip"]
        self.assertEqual(b_rt["received"]["nonce"], b_rt["nonce"])
        self.assertEqual(b_rt["received"]["pid"], pre["fixture_startup"]["pid"])
        self.assertEqual(b_rt["received"]["start"], pre["fixture_startup"]["start"])
        self.assertEqual(b_rt["received"]["response"], b_rt["expected"])
        self.assertTrue(b_rt["rendered"]["found"])
        self.assertIn(b_rt["expected"], b_rt["rendered"]["text_tail"])
        # State preservation independent of allowed helper handoff and origin_hosts bookkeeping.
        self.assertEqual({k: v for k, v in state_post["run"].items() if k != "origin_hosts"},
                         {k: v for k, v in state_pre["run"].items() if k != "origin_hosts"})
        if "origin_hosts" in state_post["run"]:
            self.assertEqual(state_post["run"]["origin_hosts"], [pre["origin"]["terminal_id"]])
        self.assertEqual(state_post["controller"], state_pre["controller"])
        self.assertEqual(state_post["ready"], state_pre["ready"])
        self.assertEqual(state_post["run_files"], state_pre["run_files"])
        for name, record in state_post["file_hashes"].items():
            if name != "run.json":
                self.assertEqual(record, state_pre["file_hashes"][name], name)
        self.assertEqual(q_post["controller"], q_pre["controller"])
        self.assertEqual(q_post["ready"], q_pre["ready"])
        self.assertEqual(q_post["run_files"], q_pre["run_files"])
        for name, record in q_post["file_hashes"].items():
            if name != "run.json":
                self.assertEqual(record, q_pre["file_hashes"][name], name)
        # No non-owned restart/new attempt after bounded completion.
        self.assertEqual(len(post["attempt_paths_final"]), 2)


if __name__ == "__main__":
    unittest.main()
