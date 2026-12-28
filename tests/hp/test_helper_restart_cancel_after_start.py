"""HELPER-RESTART-CANCEL-AFTER-START: handled cancellation after live J starts."""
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
    test.assertEqual(set(baseline["run_files"]).issubset(set(state["run_files"])), True)
    test.assertEqual(set(state["run_files"]).issubset(
        set(baseline["run_files"]) | {"origin-status.json"}), True)
    for name, record in state["file_hashes"].items():
        if name == "run.json":
            continue
        if name == "origin-status.json" and name not in baseline["file_hashes"]:
            continue
        test.assertEqual(record, baseline["file_hashes"][name], name)


class TestHelperRestartCancelAfterStart(unittest.TestCase):
    def test_helper_restart_cancel_after_start(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (
            load(Path(map_path))["HELPER-RESTART-CANCEL-AFTER-START"] if map_path else
            os.environ.get("HP_HELPER_RESTART_CANCEL_AFTER_START_CAPTURE_DIR")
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
        self.assertEqual(scenario.get("branch"), "cancel-after-start")
        pre = load(capture / "primary-pre.json")
        precondition = load(capture / "readiness-precondition.json")
        marker_obs = load(capture / "marker-observation.json")
        cancellation = load(capture / "cancellation.json")
        path_disclosure = load(capture / "path-disclosure.json")
        attempt_immediate = load(capture / "attempt-immediate.json")
        post_cancel = load(capture / "post-cancel-window.json")
        failure_before_release = load(capture / "failure-before-release.json")
        late_window = load(capture / "late-ready-window.json")
        late_state = load(capture / "late-ready-state.json")
        release = load(capture / "release.json")
        source_hashes = load(capture / "source-hashes.json")
        state_pre = load(capture / "primary-state-pre.json")
        secondary_pre = load(capture / "secondary-pre.json")
        secondary_post = load(capture / "secondary-post.json")
        secondary_state_pre = load(capture / "secondary-state-pre.json")
        secondary_state_post = load(capture / "secondary-state-post.json")
        deployments = scenario["deployments"]
        identities = scenario["identities"]
        h_identity = identities["H"]
        r_identity = identities["R"]
        j_identity = marker_obs["j_identity"]
        updated_root = capture / "deployment-primary"

        # Stage 1 — genuine old deployment, stable updated candidate, live old H,
        # owned server/runtime, private state and clean baseline.
        old_files = deployments["primary_old"]["files"]
        updated_files = deployments["primary_updated"]["files"]
        self.assertTrue(old_files and updated_files)
        self.assertNotIn(".local/share/hp/hp_lib/helper.py", old_files)
        self.assertNotIn(".local/share/hp/hp_lib/lifecycle.py", old_files)
        self.assertIn(".local/share/hp/hp_lib/helper.py", updated_files)
        self.assertIn(".local/share/hp/hp_lib/lifecycle.py", updated_files)
        self.assertNotEqual(old_files.get(".local/share/hp/hp_lib/cli.py"),
                            updated_files.get(".local/share/hp/hp_lib/cli.py"))
        self.assertNotEqual(old_files, updated_files)
        for rel, record in updated_files.items():
            path = updated_root / rel
            self.assertTrue(path.is_file(), rel)
            self.assertEqual(sha256(path), record["sha256"], rel)
            self.assertEqual(oct(path.stat().st_mode & 0o777), record["mode"], rel)
        self.assertTrue(source_hashes["deployment_matches_repo"], source_hashes)
        updated_source = helper_source_hash(updated_root)
        self.assertEqual(source_hashes["deployment_updated"], updated_source)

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
        self.assertEqual(len(pre["helper_argv"]), 5)
        self.assertEqual(pre["helper_argv"][2:5], [
            "_helper", pre["observer"]["socket"], str(Path(pre["state_root"]).parent)])
        self.assertTrue(Path(pre["helper_argv"][1]).resolve().is_relative_to(Path(pre["deployment"]).resolve()))
        self.assertEqual(precondition["h_identity"], h_identity)
        self.assertTrue(precondition["h_live"])
        self.assertEqual(precondition["helper_start_lock"].get("held"), [])
        self.assertEqual(precondition["helper_start_lock"].get("waiting"), [])
        self.assertFalse(precondition["acquisition_exists"])
        self.assertIsNone(precondition["acquisition"])
        self.assertEqual(precondition["pending_terminal_or_retirement"], [])
        for files in precondition["run_files"].values():
            for forbidden in ("retirement.json", "withdrawn.json", "result.json", "failure.json",
                              "stop.json", "stop-result.json"):
                self.assertNotIn(forbidden, files)
        self.assertTrue(pre["control_env_pre"]["all_absent"], pre["control_env_pre"])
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
        self.assertTrue(pre["fixture_startup"]["stdin_isatty"])
        self.assertTrue(pre["fixture_startup"]["stdout_isatty"])
        before = pre["before_roundtrip"]
        self.assertEqual(before["received"]["nonce"], before["nonce"])
        self.assertEqual(before["received"]["pid"], pre["fixture_startup"]["pid"])
        self.assertEqual(before["received"]["start"], pre["fixture_startup"]["start"])
        self.assertEqual(before["received"]["response"], before["expected"])
        self.assertTrue(before["rendered"]["found"])
        self.assertIn(before["expected"], before["rendered"]["text_tail"])
        self.assertEqual(pre["run"]["origin_tab_id"], pre["origin"]["tab_id"])
        self.assertEqual(pre["run"]["workspace_id"], pre["origin"]["workspace_id"])
        self.assertEqual(identities["A"], processes["original"]["identity"])
        self.assertEqual(identities["S"], processes["supervisor"]["identity"])
        self.assertEqual(identities["C"], processes["client"]["identity"])
        self.assertEqual(identities["K"], {"pid": processes["control_child"]["pid"],
                                           "start": processes["control_child"]["start"]})
        self.assertTrue(pre["restart_shell"]["pane_id"] and pre["restart_shell"]["terminal_id"])
        q_pre = secondary_pre
        self.assertTrue(q_pre["helper"]["helper_live"])
        self.assertEqual(q_pre["helper"]["lifetime_lock"]["held"][0]["pid"],
                         q_pre["helper"]["helper"]["process"]["pid"])
        self.assertTrue(q_pre["helper"]["fd_has_lock"])
        for role in ("supervisor", "original", "helper"):
            self.assertTrue(q_pre["processes"][role]["live"], role)
        self.assertTrue(secondary_post["helper"]["helper_live"])
        self.assertEqual(secondary_post["helper"]["helper"]["process"],
                         q_pre["helper"]["helper"]["process"])
        for role in ("supervisor", "original", "helper"):
            self.assertTrue(secondary_post["processes"][role]["live"], role)
            self.assertEqual(secondary_post["processes"][role]["identity"],
                             q_pre["processes"][role]["identity"])

        # Stage 2/3 — exact public R stopped H, spawned real J, recorded live J,
        # and reached the real readiness wait while J's real pane.list is held.
        marker = marker_obs["marker"]
        self.assertEqual(marker["process"], r_identity)
        self.assertEqual(marker["after_start"], True)
        self.assertEqual(marker["attempt_stage"], "readiness")
        self.assertEqual(marker["attempt_status"], "running")
        self.assertEqual(marker["old"]["process"], h_identity)
        self.assertEqual(marker["old"]["disposition"], "absent")
        self.assertEqual(marker["new"]["process"], j_identity)
        self.assertEqual(marker["new"]["disposition"], "live")
        self.assertEqual(marker["child_pid"], j_identity["pid"])
        self.assertEqual(marker["socket"], pre["observer"]["socket"])
        self.assertEqual(marker["state_parent"], str(Path(pre["state_root"]).parent))
        expected_server = (
            f"{os.path.realpath(pre['observer']['socket'])}:"
            f"{pre['observer']['socket_identity']['dev']}:{pre['observer']['socket_identity']['ino']}")
        self.assertEqual(marker["store_identity"], expected_server)
        self.assertEqual(Path(marker["attempt_path"]),
                         Path(pre["state_root"]) / "helper-commands" / marker["attempt_id"] / "attempt.json")
        marker_stages = [item["stage"] for item in marker["attempt_transitions"]]
        for required in ("created", "cleanup-check", "verify", "verified", "stop-requested",
                         "old-absent", "start", "readiness"):
            self.assertIn(required, marker_stages)
        self.assertEqual(marker_stages.count("old-absent"), 1)
        self.assertEqual(marker_stages.count("start"), 1)
        self.assertLess(marker_stages.index("verified"), marker_stages.index("old-absent"))
        self.assertLess(marker_stages.index("old-absent"), marker_stages.index("start"))
        self.assertLess(marker_stages.index("start"), marker_stages.index("readiness"))
        self.assertEqual(marker_stages[-1], "readiness")
        for forbidden in ("start-failed", "ready", "complete"):
            self.assertNotIn(forbidden, marker_stages)
        self.assertTrue(marker_obs["r_process"]["live"])
        self.assertEqual(str(marker_obs["r_process"]["start"]), str(r_identity["start"]))
        self.assertEqual(marker["python_argv"][1:3], ["helper", "restart"])
        self.assertEqual(Path(marker["python_argv"][0]).resolve(),
                         updated_root / ".local" / "bin" / "hp")
        for key in ("HP_HELPER_RESTART_AFTER_START_GATE",
                    "HP_HELPER_RESTART_AFTER_START_SOCKET",
                    "HP_HELPER_RESTART_AFTER_START_STATE_PARENT",
                    "HP_HELPER_RESTART_AFTER_START_PIDFILE",
                    "HP_HELPER_RESTART_AFTER_START_LAUNCHER",
                    "HP_HELPER_RESTART_AFTER_START_SIGNAL_LOG", "PYTHONPATH"):
            self.assertIn(key, marker_obs["r_environ_keys"])
        self.assertTrue(marker_obs["acquisition"])
        self.assertEqual(marker_obs["acquisition"]["kind"], "restart")
        self.assertEqual(marker_obs["acquisition"]["process"], r_identity)
        self.assertEqual(marker_obs["acquisition"]["attempt_id"], marker["attempt_id"])
        self.assertEqual(marker_obs["helper_start_lock"]["held"][0]["pid"], r_identity["pid"])
        self.assertEqual(len(marker_obs["helper_start_lock"]["held"]), 1)
        self.assertEqual(marker_obs["helper_start_lock"]["waiting"], [])
        marker_signals = marker_obs["signal_calls"]
        self.assertTrue(marker_signals)
        self.assertTrue(all(item["target"]["pid"] == h_identity["pid"]
                            and item["target"]["start"] == str(h_identity["start"])
                            for item in marker_signals))
        self.assertTrue(any(item["signal"] == 15 for item in marker_signals))
        self.assertTrue(all(item["signal"] in (15, 9) for item in marker_signals))
        self.assertEqual(len(marker_obs["spawn_events"]), 1)
        self.assertEqual(marker_obs["kills"], [])
        self.assertEqual(len(marker["spawns"]), 1)
        self.assertIn("_helper", " ".join(marker["spawns"][0]["argv"]))
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in marker_obs["helpers"]],
                         [j_identity])
        self.assertTrue(marker_obs["helper_state"]["helper_live"])
        self.assertEqual(marker_obs["helper_state"]["helper"]["process"], j_identity)
        self.assertEqual([x["pid"] for x in marker_obs["helper_state"]["lifetime_lock"]["held"]],
                         [j_identity["pid"]])
        self.assertEqual(marker_obs["helper_state"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(marker_obs["helper_state"]["fd_has_lock"])
        self.assertFalse(marker_obs["h_live"])
        self.assertTrue(marker_obs["j_process"]["live"])
        self.assertEqual(marker_obs["j_process"]["start"], str(j_identity["start"]))
        self.assertTrue(marker_obs["command_status_absent"])
        self.assertFalse(marker_obs["ready_matches_j_attempt"])
        proxy_state = marker_obs["proxy_state"]
        ack = proxy_state["subscription_acknowledged"]
        self.assertEqual(ack["peer"]["identity"], j_identity)
        held = marker_obs["held_responses"]
        self.assertTrue(held)
        self.assertTrue(any(item["request"]["method"] == "pane.list" for item in held))
        for item in held:
            self.assertIn(item["request"]["method"], ("pane.list", "tab.list"))
            self.assertEqual(item["peer"]["identity"], j_identity)
            self.assertEqual(item["status"], "holding")
            self.assertIs(item["forwarded_to_client"], False)
            self.assertIsInstance(item["response"], dict)
            self.assertNotIn("error", item["response"])
            raw_path = Path(item["held_response_path"])
            self.assertTrue(raw_path.is_file())
            self.assertEqual(sha256(raw_path), item["response_sha256"])
            self.assertEqual(os.stat(raw_path).st_size, item["response_bytes"])

        # Stage 5 — exact R received a real SIGINT while live at readiness.
        signal_send = post_cancel["signal_send"]
        self.assertEqual(signal_send["target"], r_identity)
        self.assertEqual(signal_send["signal"], 2)
        self.assertEqual(signal_send["method"], "os.kill(pid, SIGINT)")
        self.assertGreaterEqual(signal_send["time_ns"], marker["time_ns"])
        self.assertGreaterEqual(signal_send["time_ns"], marker_obs["hold_observed_ns"])
        self.assertGreaterEqual(signal_send["time_ns"], cancellation["marker_observed_ns"])
        self.assertLessEqual(signal_send["time_ns"], cancellation["status_time_ns"])

        # Stage 6 — interrupted nonzero return, old absent, live J and truthful paths.
        self.assertEqual(cancellation["shell_status"], "1")
        self.assertIn("helper restart interrupted", cancellation["stderr"])
        self.assertNotIn("helper coordination unavailable", cancellation["stderr"])
        self.assertNotIn("local client interrupted", cancellation["stderr"])
        self.assertNotIn("helper restart complete", cancellation["stdout"].lower())
        self.assertEqual(set(path_disclosure), {"attempt", "helper_log", "reconcile_status", "helper_ready"})
        for key, record in path_disclosure.items():
            self.assertIn(f"{key}: {record['path']}", cancellation["stderr"])
            self.assertTrue(Path(record["path"]).is_absolute())
            if record["exists"]:
                self.assertNotIn(f"{key}: {record['path']} (not available)", cancellation["stderr"])
            else:
                self.assertIn(f"{key}: {record['path']} (not available)", cancellation["stderr"])
        immediate = attempt_immediate["attempt"]
        self.assertTrue(attempt_immediate["exists"])
        self.assertIsNotNone(immediate)
        self.assertEqual(immediate["kind"], "restart")
        self.assertEqual(immediate["status"], "interrupted")
        self.assertEqual(immediate["stage"], "readiness")
        self.assertEqual(immediate["reason"], "helper restart interrupted")
        self.assertNotIn("traceback", immediate)
        self.assertEqual(immediate["process"], r_identity)
        self.assertEqual(immediate["server"], expected_server)
        self.assertEqual(immediate["socket"], pre["observer"]["socket"])
        self.assertEqual(immediate["source"], updated_source)
        self.assertEqual(immediate["old"]["process"], h_identity)
        self.assertEqual(immediate["old"]["disposition"], "absent")
        self.assertEqual(immediate["new"]["process"], j_identity)
        self.assertEqual(immediate["new"]["disposition"], "live")
        self.assertEqual(Path(immediate["paths"]["attempt"]), Path(attempt_immediate["path"]))
        for key in ("helper_log", "reconcile_status", "helper_ready"):
            self.assertTrue(Path(immediate["paths"][key]).is_absolute(), key)
            self.assertEqual(Path(immediate["paths"][key]).parent, Path(pre["state_root"]))
        stages = [item["stage"] for item in immediate["transitions"]]
        for required in ("created", "cleanup-check", "verify", "verified", "stop-requested",
                         "old-absent", "start", "readiness"):
            self.assertIn(required, stages)
        self.assertEqual(stages.count("old-absent"), 1)
        self.assertEqual(stages.count("start"), 1)
        self.assertLess(stages.index("verified"), stages.index("old-absent"))
        self.assertLess(stages.index("old-absent"), stages.index("start"))
        self.assertLess(stages.index("start"), stages.index("readiness"))
        self.assertEqual(stages[-1], "readiness")
        for forbidden in ("start-failed", "ready", "complete"):
            self.assertNotIn(forbidden, stages)
        self.assertLessEqual(marker["time_ns"], int(immediate["time"] * 1_000_000_000))
        self.assertLessEqual(int(immediate["time"] * 1_000_000_000), cancellation["status_time_ns"])
        for forbidden in ("environment", "prompt", "stdout", "stderr"):
            self.assertNotIn(forbidden, immediate)
        self.assertEqual(attempt_immediate["mode"], "0o600")
        self.assertEqual(attempt_immediate["dir_mode"], "0o700")
        self.assertEqual(attempt_immediate["commands_mode"], "0o700")
        self.assertEqual(attempt_immediate["uid"], os.getuid())
        self.assertEqual(attempt_immediate["dir_uid"], os.getuid())
        self.assertEqual(attempt_immediate["commands_uid"], os.getuid())
        self.assertTrue(post_cancel["immediate_helper_state"]["helper_live"])
        self.assertTrue(post_cancel["immediate_processes"]["helper"]["live"])
        self.assertEqual(post_cancel["immediate_processes"]["helper"]["identity"], j_identity)
        self.assertFalse(post_cancel["immediate_state"]["processes"]["H"]["live"])

        # Stage 7 — no further stop signals/spawn/rollback/second helper after SIGINT.
        signal_events = [json.loads(line) for line in
                         (capture / "cancel-after-start-gate" / "signal-log.ndjson").read_text().splitlines()
                         if line.strip()]
        final_pidfd = [item for item in signal_events if item.get("event") == "pidfd-send-signal"]
        self.assertEqual([(item["signal"], (item.get("target") or {}).get("pid"),
                           (item.get("target") or {}).get("start"), item["time_ns"]) for item in final_pidfd],
                         [(item["signal"], (item.get("target") or {}).get("pid"),
                           (item.get("target") or {}).get("start"), item["time_ns"]) for item in marker_signals])
        self.assertTrue(all(item["time_ns"] <= signal_send["time_ns"] for item in final_pidfd))
        final_spawns = [item for item in signal_events if item.get("event") == "subprocess-popen"]
        self.assertEqual(len(final_spawns), 1)
        self.assertEqual(final_spawns, marker_obs["spawn_events"])
        self.assertTrue(all(item["time_ns"] <= signal_send["time_ns"] for item in final_spawns))
        self.assertFalse(any(item.get("event") == "os-kill" for item in signal_events))
        self.assertFalse(any(item.get("event") == "pidfd-open" for item in signal_events
                             if item.get("time_ns", 0) > signal_send["time_ns"]))
        self.assertTrue(post_cancel["attempt_unchanged"])
        self.assertEqual(post_cancel["attempt_hash_before_window"],
                         post_cancel["attempt_hash_after_window"])
        self.assertEqual(post_cancel["attempt_hash_before_window"], attempt_immediate["sha256"])
        r_after = post_cancel["r_process"]
        self.assertFalse(bool(r_after and r_after.get("live")))
        self.assertFalse(post_cancel["acquisition_after_exists"])
        self.assertIsNone(post_cancel["acquisition_after"])
        self.assertEqual(post_cancel["helper_start_lock_after"]["held"], [])
        self.assertEqual(post_cancel["helper_start_lock_after"]["waiting"], [])
        for phase in ("immediate_helper_state", "second_helper_state"):
            helper_state = post_cancel[phase]
            self.assertTrue(helper_state["helper_live"], phase)
            self.assertEqual(helper_state["helper"]["process"], j_identity)
            self.assertEqual([x["pid"] for x in helper_state["lifetime_lock"]["held"]],
                             [j_identity["pid"]])
            self.assertEqual(helper_state["lifetime_lock"]["waiting"], [])
            self.assertTrue(helper_state["fd_has_lock"])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in post_cancel["immediate_helpers"]],
                         [j_identity])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in post_cancel["second_helpers"]],
                         [j_identity])
        ready_after = post_cancel["ready_after"]
        self.assertFalse(bool(ready_after and ready_after.get("process") == j_identity
                              and ready_after.get("attempt_id") == immediate["attempt_id"]
                              and ready_after.get("initial_pass_completed")))
        self.assertEqual(late_window["new_attempts_after_cancelled"], [])
        self.assertEqual([Path(x).resolve() for x in late_window["all_attempt_paths"]],
                         [Path(attempt_immediate["path"]).resolve()])

        # Stage 8 — exact original/client/supervisor/control/backing preserved,
        # and the same established client interaction still succeeds.
        after = post_cancel["after_roundtrip"]
        self.assertEqual(after["received"]["nonce"], after["nonce"])
        self.assertEqual(after["received"]["pid"], pre["fixture_startup"]["pid"])
        self.assertEqual(after["received"]["start"], pre["fixture_startup"]["start"])
        self.assertEqual(after["received"]["response"], after["expected"])
        self.assertTrue(after["rendered"]["found"])
        self.assertIn(after["expected"], after["rendered"]["text_tail"])
        for phase in ("immediate_processes", "second_processes"):
            script = post_cancel[phase]
            for role in ("supervisor", "original", "client"):
                self.assertTrue(script[role]["live"], f"{phase}:{role}")
                self.assertEqual(script[role]["identity"], pre["processes"][role]["identity"])
            self.assertEqual(script["helper"]["identity"], j_identity)
            self.assertTrue(script["helper"]["live"])
            self.assertEqual(script["controller_record"]["process"],
                             pre["processes"]["controller_record"]["process"])
            self.assertTrue(script["control_child"])
            self.assertEqual(script["control_child"], pre["processes"]["control_child"])
            self.assertEqual(topology(script["public_tabs"], script["public_panes"]),
                             topology(pre["processes"]["public_tabs"], pre["processes"]["public_panes"]))
            snapshot_pre = result_of(pre["processes"]["public_snapshot"]).get("snapshot", {})
            snapshot_phase = result_of(script["public_snapshot"]).get("snapshot", {})
            self.assertEqual(snapshot_phase.get("focused_pane_id"), snapshot_pre.get("focused_pane_id"))
        for state in (post_cancel["immediate_state"], post_cancel["second_state"]):
            check_preserved_state(self, state, state_pre, pre["origin"]["terminal_id"])
            for role in ("A", "S", "C", "K"):
                self.assertTrue(state["processes"][role]["live"], role)
                self.assertEqual(state["processes"][role]["identity"],
                                 state_pre["processes"][role]["identity"])
            self.assertFalse(state["processes"]["H"]["live"])
            self.assertTrue(state["processes"]["J"]["live"])
            self.assertEqual(state["processes"]["J"]["identity"], j_identity)
            for forbidden in ("result.json", "failure.json", "stop.json", "withdrawn.json", "retirement.json"):
                self.assertNotIn(forbidden, state["run_files"])
        self.assertEqual(pre["counter"], post_cancel["counter_after"])
        self.assertTrue(post_cancel["gate_env_post_cancel"]["all_absent"])
        self.assertFalse(any(record["present"] for record in post_cancel["gate_env_post_cancel"]["records"]))

        # Stage 9 — private truthful durable record is immutable through late same-J readiness.
        self.assertTrue(failure_before_release["j_live"])
        self.assertEqual(failure_before_release["j_process"]["start"], str(j_identity["start"]))
        self.assertFalse(failure_before_release["h_live"])
        self.assertTrue(failure_before_release["held_responses"])
        self.assertTrue(any(item["request"]["method"] == "pane.list"
                            for item in failure_before_release["held_responses"]))
        for item in failure_before_release["held_responses"]:
            self.assertEqual(item["peer"]["identity"], j_identity)
            self.assertIs(item["forwarded_to_client"], False)
        self.assertFalse(failure_before_release["ready"] and
                         failure_before_release["ready"].get("process") == j_identity)
        self.assertEqual([{"pid": x["pid"], "start": x["start"]}
                          for x in failure_before_release["selected_helpers"]], [j_identity])
        released_state = late_window["released_proxy_state"]
        held_after = released_state["held_responses"]
        self.assertTrue(held_after)
        for item in held_after:
            self.assertNotEqual(item["status"], "holding")
            self.assertEqual(item["peer"]["identity"], j_identity)
            raw_path = Path(item["held_response_path"])
            self.assertTrue(raw_path.is_file())
            self.assertEqual(sha256(raw_path), item["response_sha256"])
        self.assertTrue(any(item.get("forwarded_to_client") is True for item in held_after))
        self.assertTrue(late_window["j_live"])
        self.assertEqual(late_window["j_process"]["start"], str(j_identity["start"]))
        self.assertTrue(late_window["late_ready_observed"], late_window)
        ready = late_window["late_ready"]["ready"]
        self.assertEqual(ready["process"], j_identity)
        self.assertEqual(ready["attempt_id"], immediate["attempt_id"])
        self.assertEqual(ready["server"], expected_server)
        self.assertEqual(ready["source"], updated_source)
        self.assertIsNotNone(ready["subscription_acknowledged"])
        self.assertIsNotNone(ready["initial_pass_completed"])
        self.assertLessEqual(ready["subscription_acknowledged"], ready["initial_pass_completed"])
        self.assertEqual(late_window["attempt_hash_before_release"], after_hash(attempt_immediate))
        self.assertEqual(late_window["attempt_hash_after_release"], late_window["attempt_hash_before_release"])
        self.assertEqual(late_window["attempt_after_release"], immediate)
        self.assertEqual(late_window["attempt_after_release"]["status"], "interrupted")
        self.assertEqual(late_window["attempt_after_release"]["stage"], "readiness")
        self.assertEqual(late_window["attempt_after_release"]["reason"], "helper restart interrupted")
        self.assertEqual([{"pid": x["pid"], "start": x["start"]}
                          for x in late_window["selected_helpers"]], [j_identity])
        check_preserved_state(self, late_state, state_pre, pre["origin"]["terminal_id"])
        for role in ("A", "S", "C", "K"):
            self.assertTrue(late_state["processes"][role]["live"], role)
            self.assertEqual(late_state["processes"][role]["identity"],
                             state_pre["processes"][role]["identity"])
        self.assertFalse(late_state["processes"]["H"]["live"])
        self.assertTrue(late_state["processes"]["J"]["live"])
        self.assertEqual(late_state["processes"]["J"]["identity"], j_identity)
        check_preserved_state(self, secondary_state_post, secondary_state_pre,
                              secondary_pre["origin"]["terminal_id"])
        for role in ("A2", "S2", "H2"):
            self.assertTrue(secondary_state_post["processes"][role]["live"], role)
            self.assertEqual(secondary_state_post["processes"][role]["identity"],
                             secondary_state_pre["processes"][role]["identity"])
        self.assertTrue(load(capture / "driver-status.json").get("cleanup_ok"))



def after_hash(attempt_immediate):
    return attempt_immediate["sha256"]


if __name__ == "__main__":
    unittest.main()
