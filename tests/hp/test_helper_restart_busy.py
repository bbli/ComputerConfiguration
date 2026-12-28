"""HELPER-RESTART-BUSY: overlapping explicit restart fails busy without action."""
from __future__ import annotations

import hashlib
import json
import os
import unittest
from pathlib import Path


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def result_of(raw):
    payload = json.loads(raw) if isinstance(raw, str) else raw
    return payload.get("result", payload)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def helper_source_hash(root: Path) -> dict:
    launcher = (root / ".local" / "bin" / "hp").resolve()
    library = root / ".local" / "share" / "hp" / "hp_lib"
    digest = hashlib.sha256()
    for path in [launcher, *sorted(library.glob("*.py"))]:
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return {"launcher": str(launcher), "sha256": digest.hexdigest()}


def topology(raw_tabs, raw_panes):
    tabs = {(t.get("tab_id"), t.get("workspace_id"))
            for t in result_of(raw_tabs).get("tabs", [])}
    panes = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
             for p in result_of(raw_panes).get("panes", [])}
    return tabs, panes


def check_preserved_state(test, state, baseline, origin_terminal):
    test.assertEqual(state["run_id"], baseline["run_id"])
    test.assertEqual(state["controller"], baseline["controller"])
    test.assertEqual(state["ready"], baseline["ready"])
    test.assertEqual({k: v for k, v in state["run"].items() if k != "origin_hosts"},
                     {k: v for k, v in baseline["run"].items() if k != "origin_hosts"})
    if "origin_hosts" in state["run"]:
        test.assertEqual(state["run"]["origin_hosts"], [origin_terminal])
    test.assertTrue(set(baseline["run_files"]).issubset(set(state["run_files"])))
    test.assertTrue(set(state["run_files"]).issubset(
        set(baseline["run_files"]) | {"origin-status.json"}))
    for name, record in state["file_hashes"].items():
        if name == "run.json":
            continue
        if name == "origin-status.json" and name not in baseline["file_hashes"]:
            continue
        test.assertEqual(record, baseline["file_hashes"][name], name)


class TestHelperRestartBusy(unittest.TestCase):
    def test_helper_restart_busy(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (
            load(Path(map_path))["HELPER-RESTART-BUSY"] if map_path else
            os.environ.get("HP_HELPER_RESTART_BUSY_CAPTURE_DIR")
            or os.environ.get("HP_HELPER_RESTART_CAPTURE_DIR")
            or os.environ.get("CAPTURE_DIR")
        )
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
        self.assertEqual(scenario.get("branch"), "busy")
        pre = load(capture / "primary-pre.json")
        precondition = load(capture / "readiness-precondition.json")
        busy_pre = load(capture / "busy-pre.json")
        busy_post = load(capture / "busy-post-b.json")
        busy_final = load(capture / "busy-final.json")
        source_hashes = load(capture / "source-hashes.json")
        state_pre = load(capture / "primary-state-pre.json")
        state_pre_b = load(capture / "primary-state-pre-b.json")
        state_post_b = load(capture / "primary-state-post-b.json")
        state_final = load(capture / "primary-state-final.json")
        secondary_pre = load(capture / "secondary-pre.json")
        secondary_post = load(capture / "secondary-post.json")
        secondary_state_pre = load(capture / "secondary-state-pre.json")
        secondary_state_post = load(capture / "secondary-state-post.json")
        deployments = scenario["deployments"]
        identities = scenario["identities"]
        h_identity = identities["H"]
        a_restart = identities["RA"]
        b_restart = identities["RB"]
        j_identity = busy_pre["j_identity"]
        updated_root = capture / "deployment-primary"

        # Stage 1 — genuine old deployment, stable updated candidate, live
        # established original/client, old H and exact updated overlap A/J.
        old_files = deployments["primary_old"]["files"]
        updated_files = deployments["primary_updated"]["files"]
        self.assertTrue(old_files and updated_files)
        self.assertNotIn(".local/share/hp/hp_lib/helper.py", old_files)
        self.assertNotIn(".local/share/hp/hp_lib/lifecycle.py", old_files)
        self.assertIn(".local/share/hp/hp_lib/helper.py", updated_files)
        self.assertIn(".local/share/hp/hp_lib/lifecycle.py", updated_files)
        self.assertNotEqual(old_files, updated_files)
        for rel, record in updated_files.items():
            path = updated_root / rel
            self.assertTrue(path.is_file(), rel)
            self.assertEqual(sha256(path), record["sha256"], rel)
            self.assertEqual(oct(path.stat().st_mode & 0o777), record["mode"], rel)
        self.assertTrue(source_hashes["deployment_matches_repo"], source_hashes)
        updated_source = helper_source_hash(updated_root)
        self.assertEqual(source_hashes["deployment_updated"], updated_source)
        binding = load(capture.parent.parent / "HELPER-RESTART-BUSY-deployment-binding-before.json")
        self.assertTrue(binding["matches"])
        self.assertEqual(binding["deployment"], str(updated_root))

        self.assertTrue(pre["primary_session"]["name"].startswith("hp-verify-"))
        self.assertNotEqual(pre["real_socket_identity"]["ino"],
                            pre["observer"]["socket_identity"]["ino"])
        self.assertTrue(pre["observer"]["live_process"]["live"])
        self.assertEqual(pre["observer"]["live_process"]["start"],
                         str(pre["observer"]["process"]["start"]))
        self.assertEqual(pre["state_root_stat"]["uid"], os.getuid())
        self.assertEqual(int(pre["state_root_stat"]["mode"], 0) & 0o077, 0)
        h_info = pre["helper"]
        self.assertTrue(h_info["helper_live"])
        self.assertEqual(h_info["helper"]["process"], h_identity)
        self.assertEqual(h_info["helper"]["socket"], pre["observer"]["socket"])
        self.assertEqual(len(h_info["lifetime_lock"]["held"]), 1)
        self.assertEqual(h_info["lifetime_lock"]["held"][0]["pid"], h_identity["pid"])
        self.assertEqual(h_info["lifetime_lock"]["waiting"], [])
        self.assertTrue(h_info["fd_has_lock"])
        self.assertEqual(pre["helper_argv"][2:5], [
            "_helper", pre["observer"]["socket"], str(Path(pre["state_root"]).parent)])
        self.assertEqual(precondition["h_identity"], h_identity)
        self.assertTrue(precondition["h_live"])
        self.assertEqual(precondition["helper_start_lock"].get("held"), [])
        self.assertEqual(precondition["helper_start_lock"].get("waiting"), [])
        self.assertFalse(precondition["acquisition_exists"])
        self.assertEqual(precondition["pending_terminal_or_retirement"], [])
        for files in precondition["run_files"].values():
            for forbidden in ("retirement.json", "withdrawn.json", "result.json", "failure.json",
                              "stop.json", "stop-result.json"):
                self.assertNotIn(forbidden, files)
        self.assertTrue(pre["control_env_pre"]["all_absent"])
        processes = pre["processes"]
        for role in ("helper", "supervisor", "original", "client"):
            self.assertTrue(processes[role]["live"], role)
        self.assertTrue(processes["control_child"])
        controller = processes["controller_record"]
        self.assertEqual(controller["pane_id"], pre["origin"]["pane_id"])
        self.assertEqual(controller["terminal_id"], pre["origin"]["terminal_id"])
        self.assertEqual(controller["process"], processes["client"]["identity"])
        self.assertEqual(pre["fixture_startup"]["pid"], processes["original"]["identity"]["pid"])
        self.assertEqual(pre["fixture_startup"]["start"], processes["original"]["identity"]["start"])
        before = pre["before_roundtrip"]
        self.assertEqual(before["received"]["nonce"], before["nonce"])
        self.assertEqual(before["received"]["pid"], pre["fixture_startup"]["pid"])
        self.assertEqual(before["received"]["start"], pre["fixture_startup"]["start"])
        self.assertEqual(before["received"]["response"], before["expected"])
        self.assertTrue(before["rendered"]["found"])
        self.assertIn(before["expected"], before["rendered"]["text_tail"])
        self.assertEqual(identities["A"], processes["original"]["identity"])
        self.assertEqual(identities["S"], processes["supervisor"]["identity"])
        self.assertEqual(identities["C"], processes["client"]["identity"])
        self.assertEqual(identities["K"], {"pid": processes["control_child"]["pid"],
                                           "start": processes["control_child"]["start"]})
        self.assertEqual(topology(busy_pre["processes"]["public_tabs"],
                                  busy_pre["processes"]["public_panes"]),
                         topology(processes["public_tabs"], processes["public_panes"]))

        self.assertEqual(busy_pre["a_identity"], a_restart)
        self.assertTrue(busy_pre["a_process"] and busy_pre["a_process"]["live"])
        self.assertEqual(str(busy_pre["a_process"]["start"]), str(a_restart["start"]))
        a_attempt = busy_pre["a_attempt"]
        self.assertEqual(a_attempt["process"], a_restart)
        self.assertEqual(a_attempt["kind"], "restart")
        self.assertEqual(a_attempt["status"], "running")
        self.assertEqual(a_attempt["stage"], "readiness")
        self.assertEqual(a_attempt["server"], f"{os.path.realpath(pre['observer']['socket'])}:"
                                             f"{pre['observer']['socket_identity']['dev']}:"
                                             f"{pre['observer']['socket_identity']['ino']}")
        self.assertEqual(a_attempt["socket"], pre["observer"]["socket"])
        self.assertEqual(a_attempt["source"], updated_source)
        self.assertEqual(a_attempt["old"]["process"], h_identity)
        self.assertEqual(a_attempt["old"]["disposition"], "absent")
        self.assertEqual(a_attempt["new"]["process"], j_identity)
        self.assertEqual(a_attempt["new"]["disposition"], "live")
        a_stages = [x["stage"] for x in a_attempt["transitions"]]
        for required in ("created", "cleanup-check", "verify", "verified", "stop-requested",
                         "old-absent", "start", "readiness"):
            self.assertIn(required, a_stages)
        self.assertEqual(a_stages[-1], "readiness")
        for forbidden in ("ready", "complete", "start-failed"):
            self.assertNotIn(forbidden, a_stages)
        self.assertEqual(busy_pre["acquisition"]["kind"], "restart")
        self.assertEqual(busy_pre["acquisition"]["process"], a_restart)
        self.assertEqual(busy_pre["acquisition"]["attempt_id"], a_attempt["attempt_id"])
        self.assertEqual(busy_pre["acquisition"]["attempt_path"], busy_pre["a_attempt_path"])
        self.assertEqual([x["pid"] for x in busy_pre["helper_start_lock"]["held"]], [a_restart["pid"]])
        self.assertEqual(busy_pre["helper_start_lock"]["waiting"], [])
        self.assertFalse(busy_pre["h_live"])
        self.assertTrue(busy_pre["j_process"] and busy_pre["j_process"]["live"])
        self.assertEqual(str(busy_pre["j_process"]["start"]), str(j_identity["start"]))
        self.assertTrue(busy_pre["helper_state"]["helper_live"])
        self.assertEqual(busy_pre["helper_state"]["helper"]["process"], j_identity)
        self.assertEqual([x["pid"] for x in busy_pre["helper_state"]["lifetime_lock"]["held"]],
                         [j_identity["pid"]])
        self.assertEqual(busy_pre["helper_state"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(busy_pre["helper_state"]["fd_has_lock"])
        self.assertFalse(bool(busy_pre["ready"] and busy_pre["ready"].get("process") == j_identity))
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in busy_pre["selected_helpers"]],
                         [j_identity])
        self.assertEqual(busy_pre["attempt_paths"], [busy_pre["a_attempt_path"]])
        self.assertTrue(busy_pre["command_a_status_absent"])
        held_pre = busy_pre["held_responses"]
        self.assertTrue(held_pre)
        self.assertTrue(any(x["request"]["method"] == "pane.list" for x in held_pre))
        for item in held_pre:
            self.assertEqual(item["peer"]["identity"], j_identity)
            self.assertEqual(item["status"], "holding")
            self.assertIs(item["forwarded_to_client"], False)
            raw_path = Path(item["held_response_path"])
            self.assertTrue(raw_path.is_file())
            self.assertEqual(sha256(raw_path), item["response_sha256"])
            self.assertEqual(os.stat(raw_path).st_size, item["response_bytes"])
        pre_b_roundtrip = busy_pre["roundtrip"]
        self.assertEqual(pre_b_roundtrip["received"]["nonce"], pre_b_roundtrip["nonce"])
        self.assertEqual(pre_b_roundtrip["received"]["pid"], pre["fixture_startup"]["pid"])
        self.assertEqual(pre_b_roundtrip["received"]["start"], pre["fixture_startup"]["start"])
        self.assertEqual(pre_b_roundtrip["received"]["response"], pre_b_roundtrip["expected"])
        self.assertTrue(pre_b_roundtrip["rendered"]["found"])
        self.assertIn(pre_b_roundtrip["expected"], pre_b_roundtrip["rendered"]["text_tail"])

        # Stage 2 — B returns nonzero busy before release with own truthful
        # private record naming active A; no dead/shared-success/traceback.
        self.assertEqual(busy_post["b_status_raw"], "1")
        self.assertEqual(busy_post["b_identity"], b_restart)
        b_stderr = busy_post["b_stderr"]
        self.assertIn("helper acquisition/restart busy; retry explicitly after it finishes", b_stderr)
        self.assertIn("active acquisition:", b_stderr)
        self.assertIn(busy_pre["a_attempt_path"], b_stderr)
        self.assertIn(str(a_restart["pid"]), b_stderr)
        self.assertNotIn("helper restart complete", busy_post["b_stdout"].lower())
        self.assertNotIn("helper coordination unavailable", b_stderr)
        self.assertNotIn("local client interrupted", b_stderr)
        self.assertFalse(busy_post["release_exists"])
        self.assertLessEqual(busy_post["b_end_ns"], busy_final["release"]["time_ns"])
        self.assertLess(busy_post["b_start_ns"], busy_post["b_end_ns"])
        self.assertFalse(bool(busy_post["b_process"] and busy_post["b_process"].get("live")))
        b_attempt = busy_post["b_attempt"]
        self.assertEqual(b_attempt["kind"], "restart")
        self.assertEqual(b_attempt["status"], "failed")
        self.assertEqual(b_attempt["stage"], "created")
        self.assertEqual(b_attempt["reason"], "helper acquisition/restart busy; retry explicitly after it finishes")
        self.assertEqual(b_attempt["active_owner"], busy_pre["acquisition"])
        self.assertEqual(b_attempt["process"], b_restart)
        self.assertEqual(b_attempt["server"], a_attempt["server"])
        self.assertEqual(b_attempt["socket"], pre["observer"]["socket"])
        self.assertEqual(b_attempt["source"], updated_source)
        self.assertNotIn("traceback", b_attempt)
        self.assertIsNone(b_attempt.get("old"))
        self.assertIsNone(b_attempt.get("new"))
        b_stages = [x["stage"] for x in b_attempt["transitions"]]
        self.assertTrue(b_stages)
        self.assertEqual(set(b_stages), {"created"})
        for forbidden in ("verify", "verified", "stop-requested", "stop-escalation", "old-absent",
                          "start", "readiness", "ready", "complete", "start-failed"):
            self.assertNotIn(forbidden, b_stages)
        self.assertNotEqual(busy_post["b_attempt_path"], busy_pre["a_attempt_path"])
        self.assertEqual(set(busy_post["attempt_paths"]),
                         {busy_pre["a_attempt_path"], busy_post["b_attempt_path"]})
        disclosure = busy_post["b_path_disclosure"]
        self.assertEqual(set(disclosure), {"attempt", "helper_log", "reconcile_status", "helper_ready"})
        for key, record in disclosure.items():
            self.assertTrue(Path(record["path"]).is_absolute())
            if key == "helper_ready":
                self.assertFalse(record["exists"])
                self.assertIn(f"helper_ready: {record['path']} (not available)", b_stderr)
            if record["exists"]:
                self.assertEqual(record["mode"], "0o600" if record["is_file"] else "0o700")
                self.assertEqual(record["uid"], os.getuid())
                self.assertNotIn(f"{key}: {record['path']} (not available)", b_stderr)
            else:
                self.assertIn(f"{key}: {record['path']} (not available)", b_stderr)
        stat = busy_post["b_attempt_stat"]
        self.assertEqual(stat["file_mode"], "0o600")
        self.assertEqual(stat["dir_mode"], "0o700")
        self.assertEqual(stat["commands_mode"], "0o700")
        self.assertEqual(stat["uid"], os.getuid())
        self.assertEqual(stat["dir_uid"], os.getuid())
        self.assertEqual(stat["commands_uid"], os.getuid())
        for forbidden in ("environment", "prompt", "stdout", "stderr"):
            self.assertNotIn(forbidden, b_attempt)
        serialized_b = json.dumps(b_attempt)
        for roundtrip in (before, pre_b_roundtrip):
            self.assertNotIn(roundtrip["nonce"], b_stderr)
            self.assertNotIn(roundtrip["expected"], b_stderr)
            self.assertNotIn(roundtrip["nonce"], serialized_b)
            self.assertNotIn(roundtrip["expected"], serialized_b)

        # Stage 3 — passive B gate records no process-control/spawn, A record
        # and ownership unchanged, same sole J, no competing helper/ready.
        self.assertEqual(busy_post["gate_loaded"]["event"], "gate-loaded")
        self.assertEqual(busy_post["gate_loaded"]["process"], b_restart)
        self.assertEqual(busy_post["gate_loaded"]["socket"], pre["observer"]["socket"])
        self.assertEqual(busy_post["gate_loaded"]["state_parent"], str(Path(pre["state_root"]).parent))
        self.assertEqual(busy_post["gate_loaded"]["launcher"], str(updated_root / ".local" / "bin" / "hp"))
        self.assertEqual(busy_post["gate_loaded"]["python_argv"][1:3], ["helper", "restart"])
        events = busy_post["gate_events"]
        self.assertTrue(events)
        self.assertEqual([x["event"] for x in events], ["gate-loaded"])
        for forbidden in ("pidfd-open", "pidfd-send-signal", "os-kill", "os-killpg",
                          "subprocess-popen"):
            self.assertNotIn(forbidden, [x["event"] for x in events])
        self.assertTrue(busy_post["a_attempt_unchanged"])
        self.assertEqual(busy_post["a_attempt_hash"], busy_pre["a_attempt_hash"])
        self.assertEqual(busy_post["a_attempt"], a_attempt)
        self.assertEqual(busy_post["a_identity"], a_restart)
        self.assertTrue(busy_post["a_process"] and busy_post["a_process"]["live"])
        self.assertEqual(str(busy_post["a_process"]["start"]), str(a_restart["start"]))
        self.assertEqual(busy_post["a_process"]["argv"], busy_pre["a_process"]["argv"])
        self.assertEqual(busy_post["acquisition"], busy_pre["acquisition"])
        self.assertEqual([x["pid"] for x in busy_post["helper_start_lock"]["held"]], [a_restart["pid"]])
        self.assertEqual(busy_post["helper_start_lock"]["waiting"], [])
        self.assertFalse(busy_post["h_live"])
        self.assertTrue(busy_post["j_process"] and busy_post["j_process"]["live"])
        self.assertEqual(str(busy_post["j_process"]["start"]), str(j_identity["start"]))
        self.assertEqual(busy_post["j_identity"], j_identity)
        self.assertTrue(busy_post["helper_state"]["helper_live"])
        self.assertEqual(busy_post["helper_state"]["helper"]["process"], j_identity)
        self.assertEqual([x["pid"] for x in busy_post["helper_state"]["lifetime_lock"]["held"]],
                         [j_identity["pid"]])
        self.assertEqual(busy_post["helper_state"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(busy_post["helper_state"]["fd_has_lock"])
        self.assertFalse(bool(busy_post["ready"] and busy_post["ready"].get("process") == j_identity))
        held_post = busy_post["held_responses"]
        self.assertTrue(held_post)
        self.assertTrue(any(x["request"]["method"] == "pane.list" for x in held_post))
        for item in held_post:
            self.assertEqual(item["peer"]["identity"], j_identity)
            self.assertEqual(item["status"], "holding")
            self.assertIs(item["forwarded_to_client"], False)
        # No additional helper beyond exact live J, nor newly ready B record.
        self.assertEqual([{"pid": x["pid"], "start": x["start"]}
                          for x in busy_post["selected_helpers"]], [j_identity])

        # Stage 4 — release real held response lets same J/A complete normally;
        # original/client/backing/counter/secondary remain preserved.
        self.assertEqual(busy_final["a_status_raw"], "0")
        self.assertIn("helper restart complete", busy_final["a_stdout"])
        self.assertEqual(busy_final["a_identity"], a_restart)
        self.assertEqual(busy_final["a_attempt_path"], busy_pre["a_attempt_path"])
        final_a = busy_final["a_attempt"]
        self.assertEqual(final_a["process"], a_restart)
        self.assertEqual(final_a["status"], "success")
        self.assertEqual(final_a["stage"], "complete")
        final_stages = [x["stage"] for x in final_a["transitions"]]
        for required in ("created", "cleanup-check", "verify", "verified", "stop-requested",
                         "old-absent", "start", "readiness", "ready", "complete"):
            self.assertIn(required, final_stages)
        self.assertLess(final_stages.index("readiness"), final_stages.index("ready"))
        self.assertLess(final_stages.index("ready"), final_stages.index("complete"))
        self.assertEqual(final_a["old"]["process"], h_identity)
        self.assertEqual(final_a["old"]["disposition"], "absent")
        self.assertEqual(final_a["new"]["process"], j_identity)
        self.assertEqual(final_a["new"]["disposition"], "live")
        self.assertNotEqual(busy_final["a_attempt_hash"], busy_pre["a_attempt_hash"])
        self.assertTrue(busy_final["b_attempt_unchanged"])
        self.assertEqual(busy_final["b_attempt_hash"], busy_post["b_attempt_hash"])
        self.assertEqual(busy_final["b_attempt"], b_attempt)
        self.assertEqual(busy_final["b_identity"], b_restart)
        self.assertEqual(busy_final["j_identity"], j_identity)
        self.assertTrue(busy_final["j_process"] and busy_final["j_process"]["live"])
        self.assertEqual(str(busy_final["j_process"]["start"]), str(j_identity["start"]))
        ready = busy_final["ready"]
        self.assertEqual(ready["process"], j_identity)
        self.assertEqual(ready["attempt_id"], a_attempt["attempt_id"])
        self.assertEqual(ready["server"], a_attempt["server"])
        self.assertEqual(ready["source"], updated_source)
        self.assertIsNotNone(ready["subscription_acknowledged"])
        self.assertIsNotNone(ready["initial_pass_completed"])
        self.assertLessEqual(ready["subscription_acknowledged"], ready["initial_pass_completed"])
        self.assertTrue(busy_final["helper_state"]["helper_live"])
        self.assertEqual(busy_final["helper_state"]["helper"]["process"], j_identity)
        self.assertEqual([x["pid"] for x in busy_final["helper_state"]["lifetime_lock"]["held"]],
                         [j_identity["pid"]])
        self.assertEqual(busy_final["helper_state"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(busy_final["helper_state"]["fd_has_lock"])
        self.assertFalse(busy_final["acquisition_exists"])
        self.assertEqual(busy_final["helper_start_lock"]["held"], [])
        self.assertEqual(busy_final["helper_start_lock"]["waiting"], [])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]}
                          for x in busy_final["selected_helpers"]], [j_identity])
        self.assertEqual(set(busy_final["attempt_paths"]),
                         {busy_pre["a_attempt_path"], busy_post["b_attempt_path"]})
        self.assertTrue(busy_final["control_env_final"]["all_absent"])
        self.assertEqual(busy_final["counter"], pre["counter"])

        for roundtrip, phase in ((busy_final["roundtrip_after_b"], "after-b"),
                                 (busy_final["roundtrip_after_a"], "after-a")):
            self.assertEqual(roundtrip["received"]["nonce"], roundtrip["nonce"], phase)
            self.assertEqual(roundtrip["received"]["pid"], pre["fixture_startup"]["pid"], phase)
            self.assertEqual(roundtrip["received"]["start"], pre["fixture_startup"]["start"], phase)
            self.assertEqual(roundtrip["received"]["response"], roundtrip["expected"], phase)
            self.assertTrue(roundtrip["rendered"]["found"], phase)
            self.assertIn(roundtrip["expected"], roundtrip["rendered"]["text_tail"], phase)
        final_processes = busy_final["processes"]
        for role in ("supervisor", "original", "client"):
            self.assertTrue(final_processes[role]["live"], role)
            self.assertEqual(final_processes[role]["identity"], pre["processes"][role]["identity"])
        self.assertEqual(final_processes["controller_record"]["process"],
                         pre["processes"]["controller_record"]["process"])
        self.assertTrue(final_processes["control_child"])
        self.assertEqual(final_processes["control_child"], pre["processes"]["control_child"])
        self.assertEqual(topology(final_processes["public_tabs"], final_processes["public_panes"]),
                         topology(pre["processes"]["public_tabs"], pre["processes"]["public_panes"]))
        snapshot_pre = result_of(pre["processes"]["public_snapshot"]).get("snapshot", {})
        snapshot_final = result_of(final_processes["public_snapshot"]).get("snapshot", {})
        self.assertEqual(snapshot_final.get("focused_pane_id"), snapshot_pre.get("focused_pane_id"))
        for state in (state_pre_b, state_post_b, state_final):
            check_preserved_state(self, state, state_pre, pre["origin"]["terminal_id"])
            for role in ("A", "S", "C", "K"):
                self.assertTrue(state["processes"][role]["live"], role)
                self.assertEqual(state["processes"][role]["identity"],
                                 state_pre["processes"][role]["identity"])
            self.assertFalse(state["processes"]["H"]["live"])
            self.assertTrue(state["processes"]["J"]["live"])
            self.assertEqual(state["processes"]["J"]["identity"], j_identity)
            for forbidden in ("result.json", "failure.json", "stop.json",
                              "withdrawn.json", "retirement.json"):
                self.assertNotIn(forbidden, state["run_files"])
        check_preserved_state(self, secondary_state_post, secondary_state_pre,
                              secondary_pre["origin"]["terminal_id"])
        for role in ("A2", "S2", "H2"):
            self.assertTrue(secondary_state_post["processes"][role]["live"], role)
            self.assertEqual(secondary_state_post["processes"][role]["identity"],
                             secondary_state_pre["processes"][role]["identity"])
        self.assertTrue(secondary_post["helper"]["helper_live"])
        self.assertEqual(secondary_post["helper"]["helper"]["process"],
                         secondary_pre["helper"]["helper"]["process"])
        self.assertTrue(load(capture / "driver-status.json").get("cleanup_ok"))



if __name__ == "__main__":
    unittest.main()
