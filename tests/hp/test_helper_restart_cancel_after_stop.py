"""HELPER-RESTART-CANCEL-AFTER-STOP: handled post-stop cancellation preserves runtime and records truthful failure."""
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
    paths = [launcher, *sorted(library.glob("*.py"))]
    for path in paths:
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return {"launcher": str(launcher), "sha256": digest.hexdigest()}


def run_immutable_fresh(test, state, baseline, origin_terminal):
    test.assertEqual(state["run_id"], baseline["run_id"])
    test.assertEqual(state["controller"], baseline["controller"])
    test.assertEqual(state["ready"], baseline["ready"])
    test.assertEqual({k: v for k, v in state["run"].items() if k != "origin_hosts"},
                     {k: v for k, v in baseline["run"].items() if k != "origin_hosts"})
    if "origin_hosts" in state["run"]:
        test.assertEqual(state["run"]["origin_hosts"], [origin_terminal])
    test.assertEqual(state["run_files"], baseline["run_files"])
    for name, record in state["file_hashes"].items():
        if name != "run.json":
            test.assertEqual(record, baseline["file_hashes"][name], name)


def topology(raw_tabs, raw_panes):
    tabs = {(t.get("tab_id"), t.get("workspace_id"))
            for t in result_of(raw_tabs).get("tabs", [])}
    panes = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
             for p in result_of(raw_panes).get("panes", [])}
    return tabs, panes


class TestHelperRestartCancelAfterStop(unittest.TestCase):
    def test_helper_restart_cancel_after_stop(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (
            load(Path(map_path))["HELPER-RESTART-CANCEL-AFTER-STOP"] if map_path else
            os.environ.get("HP_HELPER_RESTART_CANCEL_AFTER_STOP_CAPTURE_DIR")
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
        pre = load(capture / "primary-pre.json")
        secondary_pre = load(capture / "secondary-pre.json")
        secondary_post = load(capture / "secondary-post.json")
        marker_obs = load(capture / "marker-observation.json")
        cancellation = load(capture / "cancellation.json")
        path_disclosure = load(capture / "path-disclosure.json")
        attempt_immediate = load(capture / "attempt-immediate.json")
        post_cancel = load(capture / "post-cancel-window.json")
        later = load(capture / "later-restart.json")
        source_hashes = load(capture / "source-hashes.json")
        deployments = scenario["deployments"]
        identities = scenario["identities"]
        h_identity = identities["H"]
        r_identity = identities["R"]

        # Stage 1: genuine old deployment loaded by live old H, preserved
        # original/client/supervisor and independent comparison server Q.
        old_files = deployments["primary_old"]["files"]
        updated_files = deployments["primary_updated"]["files"]
        self.assertTrue(old_files and updated_files)
        self.assertNotIn(".local/share/hp/hp_lib/helper.py", old_files)
        self.assertIn(".local/share/hp/hp_lib/helper.py", updated_files)
        self.assertNotEqual(old_files, updated_files)
        self.assertTrue(source_hashes["deployment_matches_repo"], source_hashes)
        h_info = pre["helper"]
        self.assertTrue(h_info["helper_live"])
        self.assertEqual(h_info["helper"]["process"], h_identity)
        self.assertEqual(h_info["helper"]["socket"], pre["primary_session"]["socket_path"])
        self.assertEqual(len(h_info["lifetime_lock"]["held"]), 1)
        self.assertEqual(h_info["lifetime_lock"]["held"][0]["pid"], h_identity["pid"])
        self.assertEqual(h_info["lifetime_lock"]["waiting"], [])
        self.assertTrue(h_info["fd_has_lock"])
        self.assertEqual(len(pre["helper_argv"]), 5)
        self.assertEqual(pre["helper_argv"][2:5], [
            "_helper", pre["primary_session"]["socket_path"],
            str(Path(pre["state_root"]).parent)])
        old_root = capture / "deployment-primary"
        self.assertTrue(Path(pre["helper_argv"][1]).resolve().is_relative_to(old_root))
        self.assertFalse(pre["acquisition_exists"])
        self.assertEqual(pre["helper_start_lock_pre"]["held"], [])
        self.assertEqual(pre["helper_start_lock_pre"]["waiting"], [])
        self.assertFalse(pre["pending_terminal_or_retirement"])
        self.assertTrue(pre["before_roundtrip"]["rendered"]["found"])
        for role in ("helper", "supervisor", "original", "client"):
            self.assertTrue(pre["processes"][role]["live"], role)
        self.assertTrue(pre["processes"]["control_child"])
        controller_pre = pre["processes"]["controller_record"]
        self.assertEqual(controller_pre["process"], identities["C"])
        self.assertEqual(pre["run"]["origin_tab_id"], pre["origin"]["tab_id"])
        self.assertEqual(pre["run"]["workspace_id"], pre["origin"]["workspace_id"])
        self.assertEqual(identities["A"], pre["processes"]["original"]["identity"])
        self.assertEqual(identities["S"], pre["processes"]["supervisor"]["identity"])
        self.assertEqual(identities["C"], pre["processes"]["client"]["identity"])
        self.assertEqual(identities["K"], {"pid": pre["processes"]["control_child"]["pid"],
                                           "start": pre["processes"]["control_child"]["start"]})
        q_pre = secondary_pre
        self.assertTrue(q_pre["helper"]["helper_live"])
        self.assertEqual(q_pre["helper"]["lifetime_lock"]["held"][0]["pid"],
                         q_pre["helper"]["helper"]["process"]["pid"])
        self.assertTrue(q_pre["helper"]["fd_has_lock"])
        self.assertTrue(q_pre["processes"]["helper"]["live"])
        self.assertTrue(secondary_post["helper"]["helper_live"])
        self.assertEqual(secondary_post["helper"]["helper"]["process"],
                         q_pre["helper"]["helper"]["process"])
        for role in ("supervisor", "original", "helper"):
            self.assertTrue(secondary_post["processes"][role]["live"], role)
            self.assertTrue(q_pre["processes"][role]["live"], role)
        self.assertEqual({k: v for k, v in secondary_post["helper"]["helper"].items()},
                         {k: v for k, v in q_pre["helper"]["helper"].items()})

        # Stage 2: exact public restart sent the real stop, reached old-absent,
        # then paused before start/spawn; real SIGINT targeted exact R.
        marker = marker_obs["marker"]
        self.assertEqual(marker["process"], r_identity)
        self.assertEqual(marker["socket"], pre["primary_session"]["socket_path"])
        self.assertEqual(marker["state_parent"], str(Path(pre["state_root"]).parent))
        self.assertEqual(marker["store_identity"], pre["state_identity"])
        self.assertEqual(marker["old_identity"], h_identity)
        self.assertIs(marker["post_stop"], True)
        self.assertEqual(marker["attempt_stage"], "old-absent")
        self.assertEqual(marker["attempt_status"], "running")
        self.assertEqual(marker["old_disposition"], "absent")
        self.assertIsNone(marker["new"])
        self.assertEqual(Path(marker["attempt_path"]), Path(attempt_immediate["path"]))
        self.assertEqual(Path(marker["attempt_path"]),
                         Path(pre["state_root"]) / "helper-commands" / marker["attempt_id"] / "attempt.json")
        marker_stages = [item["stage"] for item in marker["attempt_transitions"]]
        self.assertTrue(marker_stages)
        self.assertEqual(marker_stages[-1], "old-absent")
        self.assertEqual(marker_stages.count("stop-requested"), 1)
        self.assertLess(marker_stages.index("stop-requested"), marker_stages.index("old-absent"))
        self.assertTrue(set(marker_stages) <= {"created", "cleanup-check", "verify", "verified",
                                               "stop-requested", "stop-escalation", "old-absent"})
        self.assertTrue(marker_obs["r_process"]["live"])
        self.assertEqual(str(marker_obs["r_process"]["start"]), str(r_identity["start"]))
        self.assertEqual(marker["python_argv"][1:3], ["helper", "restart"])
        self.assertEqual(Path(marker["python_argv"][0]).resolve(), old_root / ".local" / "bin" / "hp")
        self.assertTrue(marker_obs["acquisition"])
        self.assertEqual(marker_obs["acquisition"]["kind"], "restart")
        self.assertEqual(marker_obs["acquisition"]["process"], r_identity)
        self.assertEqual(marker_obs["acquisition"]["attempt_id"], marker["attempt_id"])
        self.assertTrue(marker_obs["acquisition_exists"])
        self.assertEqual(marker_obs["helper_start_lock"]["held"][0]["pid"], r_identity["pid"])
        self.assertEqual(len(marker_obs["helper_start_lock"]["held"]), 1)
        self.assertEqual(marker_obs["helper_start_lock"]["waiting"], [])
        marker_call = marker_obs["signal_calls"]
        self.assertTrue(marker_call)
        self.assertTrue(all(item["target"]["pid"] == h_identity["pid"]
                            and item["target"]["start"] == str(h_identity["start"])
                            for item in marker_call))
        self.assertTrue(any(item["signal"] == 15 for item in marker_call))
        self.assertTrue(all(item["signal"] in (15, 9) for item in marker_call))
        self.assertEqual(marker_obs["spawn_events"], [])
        self.assertEqual(marker["spawns"], [])
        self.assertEqual(marker_obs["helpers"], [])
        self.assertFalse(marker_obs["h_live"])
        self.assertFalse(marker_obs["helper_state"]["helper_live"])
        self.assertEqual(marker_obs["helper_state"]["lifetime_lock"]["held"], [])
        self.assertEqual(marker_obs["helper_state"]["lifetime_lock"]["waiting"], [])
        self.assertFalse(marker_obs["helper_state"]["fd_has_lock"])
        self.assertTrue(pre["gate_env_pre"]["all_absent"])
        for key in ("HP_HELPER_RESTART_CANCEL_GATE", "HP_HELPER_RESTART_CANCEL_SOCKET",
                    "HP_HELPER_RESTART_CANCEL_STATE_PARENT", "HP_HELPER_RESTART_CANCEL_PIDFILE",
                    "HP_HELPER_RESTART_CANCEL_LAUNCHER", "HP_HELPER_RESTART_CANCEL_SIGNAL_LOG",
                    "PYTHONPATH"):
            self.assertIn(key, marker_obs["r_environ_keys"])
        signal_send = post_cancel["signal_send"]
        self.assertEqual(signal_send["target"], r_identity)
        self.assertEqual(signal_send["signal"], 2)
        self.assertEqual(signal_send["method"], "os.kill(pid, SIGINT)")
        self.assertGreaterEqual(signal_send["time_ns"], marker["time_ns"])
        self.assertLessEqual(signal_send["time_ns"], cancellation["status_time_ns"])

        # Stage 3: interrupted nonzero command and truthful unavailable diagnostics.
        self.assertNotEqual(cancellation["shell_status"], "0")
        self.assertEqual(cancellation["shell_status"], "1")
        self.assertIn("helper restart interrupted", cancellation["stderr"])
        self.assertIn("helper coordination unavailable", cancellation["stderr"])
        self.assertNotIn("local client interrupted", cancellation["stderr"])
        self.assertNotIn("helper restart complete", cancellation["stdout"].lower())
        for key, record in path_disclosure.items():
            self.assertIn(f"{key}: {record['path']}", cancellation["stderr"])
            if record["exists"]:
                self.assertNotIn(f"{key}: {record['path']} (not available)", cancellation["stderr"])
            else:
                self.assertIn(f"{key}: {record['path']} (not available)", cancellation["stderr"])
        immediate = attempt_immediate["attempt"]
        self.assertTrue(attempt_immediate["exists"])
        self.assertIsNotNone(immediate)
        self.assertEqual(immediate["kind"], "restart")
        self.assertEqual(immediate["status"], "interrupted")
        self.assertEqual(immediate["stage"], "old-absent")
        self.assertEqual(immediate["reason"], "helper restart interrupted; helper coordination unavailable")
        self.assertNotIn("traceback", immediate)
        self.assertIn("helper coordination unavailable", immediate["reason"])
        self.assertEqual(immediate["process"], r_identity)
        self.assertEqual(immediate["server"], pre["state_identity"])
        self.assertEqual(immediate["socket"], pre["primary_session"]["socket_path"])
        self.assertEqual(Path(immediate["source"]["launcher"]).resolve(), old_root / ".local" / "bin" / "hp")
        self.assertEqual(immediate["source"]["sha256"], source_hashes["deployment_updated"]["sha256"])
        self.assertEqual(immediate["old"]["process"], h_identity)
        self.assertEqual(immediate["old"]["disposition"], "absent")
        self.assertIsNone(immediate["new"])
        self.assertEqual(set(immediate["paths"]), {"attempt", "helper_log", "reconcile_status", "helper_ready"})
        for key, value in immediate["paths"].items():
            self.assertTrue(Path(value).is_absolute(), value)
        self.assertEqual(Path(immediate["paths"]["attempt"]), Path(attempt_immediate["path"]))
        for key in ("helper_log", "reconcile_status", "helper_ready"):
            self.assertEqual(Path(immediate["paths"][key]).parent, Path(pre["state_root"]))
        stages = [item["stage"] for item in immediate["transitions"]]
        self.assertTrue(stages)
        self.assertEqual(stages[-1], "old-absent")
        self.assertEqual(stages.count("stop-requested"), 1)
        self.assertLess(stages.index("stop-requested"), stages.index("old-absent"))
        self.assertTrue(set(stages) <= {"created", "cleanup-check", "verify", "verified",
                                        "stop-requested", "stop-escalation", "old-absent"})
        self.assertTrue(all(not stage.startswith(("start", "readiness", "complete"))
                            for stage in stages))
        self.assertLessEqual(marker["time_ns"], int(immediate["time"] * 1_000_000_000))
        self.assertLessEqual(int(immediate["time"] * 1_000_000_000), cancellation["status_time_ns"])
        self.assertNotIn("environment", immediate)
        self.assertNotIn("prompt", immediate)
        self.assertNotIn("stdout", immediate)
        self.assertNotIn("stderr", immediate)
        self.assertEqual(attempt_immediate["mode"], "0o600")
        self.assertEqual(attempt_immediate["dir_mode"], "0o700")
        self.assertEqual(attempt_immediate["commands_mode"], "0o700")
        self.assertEqual(attempt_immediate["uid"], os.getuid())

        # Stage 4: after handled cancellation no further stop signal/spawn occurs;
        # H stays absent, runtime/client/backing remain exact and interactive.
        signal_events = [json.loads(line) for line in
                         (capture / "cancel-after-stop-gate" / "signal-log.ndjson").read_text().splitlines()
                         if line.strip()]
        final_pidfd = [item for item in signal_events if item.get("event") == "pidfd-send-signal"]
        self.assertEqual([int(item["signal"]) for item in final_pidfd],
                         [int(item["signal"]) for item in marker_obs["signal_calls"]])
        self.assertTrue(all((item.get("target") or {}).get("pid") == h_identity["pid"]
                            for item in final_pidfd))
        self.assertTrue(all(item["time_ns"] <= marker["time_ns"] for item in final_pidfd))
        self.assertFalse(any(item.get("event") == "spawn-helper" for item in signal_events))
        second_helper = post_cancel["second_helper_state"]
        self.assertFalse(second_helper["helper_live"])
        self.assertEqual(second_helper["helper"]["process"], h_identity)
        self.assertEqual(second_helper["lifetime_lock"]["held"], [])
        self.assertEqual(second_helper["lifetime_lock"]["waiting"], [])
        self.assertFalse(second_helper["fd_has_lock"])
        self.assertEqual(post_cancel["second_helpers"], [])
        self.assertFalse(post_cancel["acquisition_after_exists"])
        self.assertEqual(post_cancel["helper_start_lock_after"]["held"], [])
        self.assertEqual(post_cancel["helper_start_lock_after"]["waiting"], [])
        r_after = post_cancel["r_process"]
        self.assertFalse(bool(r_after and r_after.get("live")))
        for phase in ("immediate_processes", "second_processes"):
            processes = post_cancel[phase]
            self.assertFalse(processes["helper"]["live"], f"{phase}:helper must be absent")
            self.assertEqual(processes["helper"]["identity"], pre["processes"]["helper"]["identity"])
            for role in ("supervisor", "original", "client"):
                self.assertTrue(processes[role]["live"], f"{phase}:{role}")
                self.assertEqual(processes[role]["identity"], pre["processes"][role]["identity"])
            self.assertEqual(processes["controller_record"]["process"], pre["processes"]["controller_record"]["process"])
            self.assertTrue(processes["control_child"])
            self.assertEqual(processes["control_child"],
                             pre["processes"]["control_child"])
        pre_state = load(capture / "primary-state-pre.json")
        origin_terminal = pre["origin"]["terminal_id"]
        run_immutable_fresh(self, post_cancel["immediate_state"], pre_state, origin_terminal)
        run_immutable_fresh(self, post_cancel["second_state"], pre_state, origin_terminal)
        for state in (post_cancel["immediate_state"], post_cancel["second_state"]):
            for forbidden in ("result.json", "failure.json", "stop.json", "withdrawn.json", "retirement.json"):
                self.assertNotIn(forbidden, state["run_files"])
        for phase in ("immediate_processes", "second_processes"):
            panes = result_of(post_cancel[phase]["public_panes"]).get("panes", [])
            self.assertTrue(any(p.get("pane_id") == pre["run"]["pane_id"]
                                and p.get("terminal_id") == pre["run"]["terminal_id"]
                                and p.get("tab_id") == pre["run"]["tab_id"] for p in panes))
            tabs = result_of(post_cancel[phase]["public_tabs"]).get("tabs", [])
            self.assertTrue(any(t.get("tab_id") == pre["origin"]["tab_id"] for t in tabs))
            self.assertTrue(any(t.get("tab_id") == pre["restart_shell"]["tab_id"] for t in tabs))
            self.assertEqual(topology(post_cancel[phase]["public_tabs"], post_cancel[phase]["public_panes"]),
                             topology(pre["processes"]["public_tabs"], pre["processes"]["public_panes"]))
            snapshot_pre = result_of(pre["processes"]["public_snapshot"]).get("snapshot", {})
            snapshot_phase = result_of(post_cancel[phase]["public_snapshot"]).get("snapshot", {})
            self.assertEqual(snapshot_phase.get("focused_pane_id"), snapshot_pre.get("focused_pane_id"))
        self.assertEqual(pre["counter"], post_cancel["counter_after"])
        self.assertTrue(post_cancel["gate_env_post_cancel"]["all_absent"])
        after = post_cancel["after_roundtrip"]
        self.assertTrue(after["rendered"]["found"])
        self.assertEqual(after["received"]["response"], after["expected"])
        self.assertEqual(after["received"]["pid"], pre["fixture_startup"]["pid"])
        self.assertEqual(after["received"]["start"], pre["fixture_startup"]["start"])

        # Stage 5: durable truthful private interrupted record, stable through W.
        self.assertTrue(post_cancel["attempt_unchanged"])
        self.assertEqual(post_cancel["attempt_hash_before_window"], post_cancel["attempt_hash_after_window"])
        self.assertEqual(post_cancel["attempt_hash_before_window"], attempt_immediate["sha256"])
        ready_before_later = post_cancel["second_helper_state"].get("ready")
        if isinstance(ready_before_later, dict):
            self.assertNotEqual(ready_before_later.get("attempt_id"), immediate["attempt_id"])

        # Stage 6: later independent successful restart preserves old record and source.
        self.assertEqual(later["shell_status"], "0")
        self.assertIn("helper restart complete", later["stdout"].lower())
        self.assertEqual(later["later_gate_keys_present"], [])
        self.assertEqual(later["old_attempt_hash_before"], attempt_immediate["sha256"])
        self.assertEqual(later["old_attempt_hash_after"], attempt_immediate["sha256"])
        self.assertTrue(later["old_attempt_unchanged"])
        self.assertTrue(later["old_attempt_after_content_equal"])
        self.assertIsNotNone(later["attempt"])
        self.assertEqual(later["attempt"]["status"], "success")
        self.assertEqual(later["attempt"]["kind"], "restart")
        self.assertNotEqual(Path(later["attempt_path"]).resolve(),
                            Path(attempt_immediate["path"]).resolve())
        j_identity = later["j_identity"]
        self.assertIsNotNone(j_identity)
        self.assertNotEqual(j_identity, h_identity)
        self.assertFalse(later["h_live_after"])
        self.assertTrue(later["helper_state"]["helper_live"])
        self.assertEqual(later["helper_state"]["helper"]["process"], j_identity)
        ready = later["ready"]
        self.assertEqual(ready["process"], j_identity)
        self.assertEqual(ready["attempt_id"], later["attempt"]["attempt_id"])
        self.assertEqual(ready["server"], pre["state_identity"])
        self.assertEqual(ready["source"]["sha256"], source_hashes["deployment_updated"]["sha256"])
        self.assertTrue(ready["subscription_acknowledged"])
        self.assertTrue(ready["initial_pass_completed"])
        self.assertTrue(later["deployment_matches_updated"])
        self.assertTrue(later["source_matches_updated"])
        self.assertTrue(later["gate_env_post_later"]["all_absent"])
        self.assertEqual(later["processes"]["helper"]["live"], True)
        self.assertEqual(later["processes"]["supervisor"]["identity"], pre["processes"]["supervisor"]["identity"])
        self.assertEqual(later["processes"]["original"]["identity"], pre["processes"]["original"]["identity"])
        self.assertEqual(later["processes"]["client"]["identity"], pre["processes"]["client"]["identity"])
        self.assertEqual(pre["counter"], later["counter_after"])
        run_immutable_fresh(self, later["state"], pre_state, origin_terminal)
        watcher = load(capture / "watcher.json") if (capture / "watcher.json").exists() else []
        self.assertTrue(any(record.get("h_live") for record in watcher))
        self.assertFalse(any(record.get("h_live") and record.get("j") for record in watcher))
        self.assertTrue(any(record.get("j") for record in watcher))
        # Secondary comparison server remains unchanged.
        run_immutable_fresh(self, load(capture / "secondary-state-post.json"),
                            load(capture / "secondary-state-pre.json"),
                            secondary_pre["origin"]["terminal_id"])
        for role in ("supervisor", "original", "helper"):
            self.assertEqual(secondary_post["processes"][role]["identity"],
                             q_pre["processes"][role]["identity"])


if __name__ == "__main__":
    unittest.main()
