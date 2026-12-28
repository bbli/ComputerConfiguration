"""HELPER-RESTART-RETRY-AFTER-FAILURE: post-release retry replaces live J with K."""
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
        if name == "origin-status.json":
            continue
        test.assertEqual(record, baseline["file_hashes"][name], name)


def check_roundtrip(test, roundtrip, original_identity, phase):
    test.assertEqual(roundtrip["received"]["nonce"], roundtrip["nonce"], phase)
    test.assertEqual(roundtrip["received"]["pid"], original_identity["pid"], phase)
    test.assertEqual(roundtrip["received"]["start"], str(original_identity["start"]), phase)
    test.assertEqual(roundtrip["received"]["response"], roundtrip["expected"], phase)
    test.assertTrue(roundtrip["rendered"]["found"], phase)
    test.assertIn(roundtrip["expected"], roundtrip["rendered"]["text_tail"], phase)


class TestHelperRestartRetryAfterFailure(unittest.TestCase):
    def test_helper_restart_retry_after_failure(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (
            load(Path(map_path))["HELPER-RESTART-RETRY-AFTER-FAILURE"] if map_path else
            os.environ.get("HP_HELPER_RESTART_RETRY_AFTER_FAILURE_CAPTURE_DIR")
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
        self.assertEqual(scenario.get("branch"), "retry-after-failure")

        primary_pre = load(capture / "primary-pre.json")
        a_failure = load(capture / "retry-a-failure.json")
        pre_b = load(capture / "retry-pre-b.json")
        after_b = load(capture / "retry-after-b.json")
        final = load(capture / "retry-final.json")
        window = load(capture / "retry-window.json")
        source_hashes = load(capture / "source-hashes.json")
        deployment_before = load(capture / "deployment-before.json")
        deployment_after = load(capture / "deployment-after.json")
        state_pre_b = load(capture / "primary-state-retry-pre-b.json")
        state_after_b = load(capture / "primary-state-retry-after-b.json")
        state_final = load(capture / "primary-state-retry-final.json")
        identities = scenario["identities"]

        h_identity = identities["H"]
        j_identity = identities["J"]
        k_identity = identities["K"]
        o_identity = identities["O"]
        updated_root = capture / "deployment-primary"
        updated_source = helper_source_hash(updated_root)

        # Stage 1 — stable owned server/deployment and established runtime.
        self.assertTrue(primary_pre["primary_session"]["name"].startswith("hp-verify-"))
        self.assertEqual(primary_pre["state_root"], str(Path(primary_pre["state_root"])))
        precondition = primary_pre["precondition"]
        self.assertEqual(precondition["pending_terminal_or_retirement"], [])
        self.assertEqual(precondition["helper_start_lock"].get("held"), [])
        self.assertEqual(precondition["helper_start_lock"].get("waiting"), [])
        self.assertFalse(precondition["acquisition_exists"])
        self.assertTrue(primary_pre["helper"]["helper_live"])
        self.assertEqual(primary_pre["helper"]["helper"]["process"], h_identity)
        self.assertEqual(primary_pre["helper"]["helper"]["socket"], primary_pre["observer"]["socket"])
        self.assertEqual(len(primary_pre["helper"]["lifetime_lock"]["held"]), 1)
        self.assertEqual(primary_pre["helper"]["lifetime_lock"]["held"][0]["pid"], h_identity["pid"])
        self.assertTrue(primary_pre["helper"]["fd_has_lock"])
        self.assertTrue(primary_pre["processes"]["original"]["live"])
        self.assertTrue(primary_pre["processes"]["supervisor"]["live"])
        self.assertTrue(primary_pre["processes"]["client"]["live"])
        self.assertTrue(primary_pre["processes"]["control_child"])
        self.assertEqual(primary_pre["processes"]["original"]["identity"], o_identity)
        self.assertEqual(primary_pre["processes"]["supervisor"]["identity"], identities["S"])
        self.assertEqual(primary_pre["processes"]["client"]["identity"], identities["C"])
        check_roundtrip(self, primary_pre["before_roundtrip"], primary_pre["fixture_startup"], "before-a")
        self.assertEqual(primary_pre["deployment"], str(updated_root))
        self.assertTrue(deployment_before["files"])
        self.assertEqual(deployment_before, deployment_after)
        for rel, record in deployment_before["files"].items():
            path = updated_root / rel
            self.assertTrue(path.is_file(), rel)
            self.assertEqual(sha256(path), record["sha256"], rel)
            self.assertEqual(oct(path.stat().st_mode & 0o777), record["mode"], rel)
        self.assertEqual(source_hashes["deployment_before"], source_hashes["deployment_after"])
        self.assertEqual(source_hashes["deployment_before"], updated_source)
        self.assertEqual(source_hashes["repo_before"]["sha256"], updated_source["sha256"])
        self.assertEqual(source_hashes["repo_after"]["sha256"], updated_source["sha256"])
        self.assertTrue(source_hashes["deployment_unchanged"])
        self.assertTrue(source_hashes["deployment_matches_repo"])

        # Stage 2 — real A timed out at readiness, left J live and released ownership.
        a_disp = a_failure["disposition"]
        a_attempt = a_failure["attempt"]
        a_path = Path(a_failure["attempt_path"])
        a_hash = a_failure["attempt_hash"]
        self.assertEqual(a_disp["shell_status"], "1")
        self.assertNotIn("helper restart complete", a_disp["stdout"])
        self.assertTrue(a_disp["stderr"])
        self.assertEqual(a_attempt["kind"], "restart")
        self.assertEqual(a_attempt["status"], "failed")
        self.assertEqual(a_attempt["stage"], "readiness")
        self.assertTrue(a_attempt.get("reason"))
        self.assertIn("left running", a_attempt["reason"])
        self.assertNotIn("traceback", a_attempt)
        self.assertEqual(a_attempt["old"]["process"], h_identity)
        self.assertEqual(a_attempt["old"]["disposition"], "absent")
        self.assertEqual(a_attempt["new"]["process"], j_identity)
        self.assertEqual(a_attempt["new"]["disposition"], "live")
        self.assertNotEqual(a_attempt["new"]["process"], a_attempt["old"]["process"])
        a_stages = [x["stage"] for x in a_attempt["transitions"]]
        for required in ("created", "cleanup-check", "verify", "verified", "stop-requested",
                         "old-absent", "start", "readiness"):
            self.assertIn(required, a_stages)
        self.assertLess(a_stages.index("verified"), a_stages.index("old-absent"))
        self.assertLess(a_stages.index("old-absent"), a_stages.index("start"))
        self.assertLess(a_stages.index("start"), a_stages.index("readiness"))
        self.assertNotIn("complete", a_stages)
        self.assertNotIn("ready", a_stages)
        a_fail = a_failure["failure_before_release"]
        self.assertTrue(a_fail["j_live"])
        self.assertFalse(a_fail["h_live"])
        self.assertEqual(a_fail["j_identity"], j_identity)
        self.assertEqual(a_fail["attempt_path"], str(a_path))
        self.assertEqual(a_fail["attempt"], a_attempt)
        self.assertEqual(a_failure["attempt_stat"]["file_mode"], "0o600")
        self.assertEqual(a_failure["attempt_stat"]["dir_mode"], "0o700")
        self.assertEqual(a_failure["attempt_stat"]["commands_mode"], "0o700")
        self.assertEqual(a_failure["attempt_stat"]["uid"], os.getuid())
        self.assertEqual(set(a_failure["path_disclosure"]),
                         {"attempt", "helper_log", "reconcile_status", "helper_ready"})
        self.assertEqual(a_failure["path_disclosure"]["attempt"]["path"], str(a_path))
        proxy_fail = a_fail["proxy_state"]
        self.assertEqual(proxy_fail.get("errors"), [])
        ack = proxy_fail.get("subscription_acknowledged")
        self.assertTrue(ack)
        self.assertEqual(ack["peer"]["identity"], j_identity)
        self.assertEqual(ack["response"]["result"]["type"], "subscription_started")
        self.assertTrue(a_fail.get("held_responses"))
        for held in a_fail["held_responses"]:
            self.assertIn(held["request"]["method"], ("pane.list", "tab.list"))
            self.assertEqual(held["peer"]["identity"], j_identity)
            self.assertEqual(held["status"], "holding")
            self.assertFalse(held["forwarded_to_client"])
            self.assertEqual(held["response"].get("id"), held["request"].get("id"))
            self.assertNotIn("error", held["response"])
            self.assertTrue(Path(held["held_response_path"]).is_file())
        self.assertFalse(a_fail["ready"] and a_fail["ready"].get("process") == j_identity
                         and a_fail["ready"].get("initial_pass_completed"))
        late = a_failure["late_window"]
        self.assertEqual(late["attempt_hash_before_release"], a_hash)
        self.assertEqual(late["attempt_hash_after_release"], a_hash)
        self.assertEqual(late["attempt_after_release"], a_attempt)
        self.assertIn("release", late)
        self.assertTrue(late["release"])
        self.assertTrue(late["j_live"])

        # Stage 3 — B is a distinct explicit invocation after A release, J available.
        self.assertGreater(pre_b["time_ns"], pre_b["a_end_ns"])
        self.assertEqual(pre_b["a_attempt_path"], str(a_path))
        self.assertEqual(pre_b["a_attempt_hash"], a_hash)
        self.assertEqual(pre_b["j_identity"], j_identity)
        self.assertTrue(pre_b["j_process"]["live"])
        self.assertEqual(str(pre_b["j_process"]["start"]), str(j_identity["start"]))
        self.assertEqual(pre_b["helper_state"]["helper"]["process"], j_identity)
        self.assertTrue(pre_b["helper_state"]["helper_live"])
        self.assertEqual([x["pid"] for x in pre_b["helper_state"]["lifetime_lock"]["held"]], [j_identity["pid"]])
        self.assertEqual(pre_b["helper_state"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(pre_b["helper_state"]["fd_has_lock"])
        self.assertFalse(pre_b["acquisition_exists"])
        self.assertEqual(pre_b["helper_start_lock"].get("held"), [])
        self.assertEqual(pre_b["helper_start_lock"].get("waiting"), [])
        self.assertEqual(pre_b["attempt_paths"], [str(a_path)])
        self.assertEqual(pre_b["pending_terminal_or_retirement"], [])
        self.assertEqual(pre_b["source"], updated_source)
        self.assertTrue(pre_b["repo_source"]["sha256"] == updated_source["sha256"])
        self.assertEqual(pre_b["counter"], primary_pre["counter"])
        self.assertTrue(pre_b["restart_shell_identity"])
        self.assertTrue(pre_b["restart_shell_identity"]["pid"])
        self.assertEqual(pre_b["processes"]["original"]["identity"], o_identity)
        self.assertEqual(pre_b["processes"]["supervisor"]["identity"], identities["S"])
        self.assertEqual(pre_b["processes"]["client"]["identity"], identities["C"])
        # Stage 4 — B stops J at the pre-spawn boundary, starts K, reaches genuine readiness.
        b_cmd = after_b["command"]
        self.assertEqual(b_cmd["status_raw"], "0")
        self.assertIn("helper restart complete", b_cmd["stdout"])
        self.assertNotIn("failed", b_cmd["stderr"].lower())
        self.assertGreater(b_cmd["start_ns"], a_disp["status_time_ns"])
        b_attempt = after_b["attempt"]
        b_path = Path(after_b["attempt_path"])
        b_hash = after_b["attempt_hash"]
        self.assertNotEqual(str(b_path), str(a_path))
        self.assertNotEqual(b_attempt["attempt_id"], a_attempt["attempt_id"])
        self.assertNotEqual(b_attempt["process"], a_attempt["process"])
        self.assertEqual(b_attempt["process"]["pid"], b_cmd["pid"])
        self.assertEqual(b_attempt["kind"], "restart")
        self.assertEqual(b_attempt["status"], "success")
        self.assertEqual(b_attempt["stage"], "complete")
        observer_socket = primary_pre["observer"]["socket"]
        observer_identity = primary_pre["observer"]["socket_identity"]
        self.assertEqual(b_attempt["server"], f"{os.path.realpath(observer_socket)}:"
                                             f"{observer_identity['dev']}:{observer_identity['ino']}")
        self.assertEqual(b_attempt["socket"], observer_socket)
        self.assertEqual(b_attempt["source"], updated_source)
        self.assertEqual(b_attempt["old"]["process"], j_identity)
        self.assertEqual(b_attempt["old"]["disposition"], "absent")
        self.assertEqual(b_attempt["new"]["process"], k_identity)
        self.assertEqual(b_attempt["new"]["disposition"], "live")
        self.assertNotIn(k_identity, (h_identity, j_identity))
        b_stages = [x["stage"] for x in b_attempt["transitions"]]
        for required in ("created", "cleanup-check", "verify", "verified", "stop-requested",
                         "old-absent", "start", "readiness", "ready", "complete"):
            self.assertIn(required, b_stages)
        self.assertLess(b_stages.index("verified"), b_stages.index("old-absent"))
        self.assertLess(b_stages.index("old-absent"), b_stages.index("start"))
        self.assertLess(b_stages.index("start"), b_stages.index("readiness"))
        self.assertLess(b_stages.index("readiness"), b_stages.index("ready"))
        self.assertLess(b_stages.index("ready"), b_stages.index("complete"))
        self.assertTrue(after_b["a_attempt_unchanged"])
        self.assertEqual(after_b["a_attempt"], a_attempt)
        self.assertEqual(after_b["a_attempt_stat_after"], a_failure["attempt_stat"])

        gate = after_b["gate"]
        self.assertTrue(gate["entered"])
        self.assertEqual(gate["entered"]["process"]["pid"], b_cmd["pid"])
        self.assertTrue(gate["entered"]["time_ns"] <= gate["released"]["time_ns"])
        self.assertEqual(gate["released"]["process"]["pid"], b_cmd["pid"])
        self.assertEqual(gate["j_identity"], j_identity)
        self.assertFalse(gate["j_live_at_gate"])
        self.assertTrue(gate["j_at_gate"] is None or gate["j_at_gate"].get("state") == "Z")
        self.assertEqual(gate["selected_helpers_at_gate"], [])
        self.assertEqual(gate["lifetime_lock_at_gate"].get("held"), [])
        self.assertEqual(gate["lifetime_lock_at_gate"].get("waiting"), [])
        self.assertTrue(gate["acquisition_exists_at_gate"])
        acquisition_gate = gate["acquisition_at_gate"]
        self.assertTrue(acquisition_gate)
        self.assertEqual(acquisition_gate["kind"], "restart")
        self.assertEqual(acquisition_gate["process"]["pid"], b_cmd["pid"])
        self.assertEqual(acquisition_gate["attempt_path"], str(b_path))
        self.assertTrue(gate["command_status_absent_at_gate"])
        held_start = [x["pid"] for x in gate["helper_start_lock_at_gate"].get("held", [])]
        self.assertIn(b_cmd["pid"], held_start)
        self.assertNotIn(j_identity["pid"], held_start)
        self.assertEqual(gate["helper_start_lock_at_gate"].get("waiting"), [])
        self.assertEqual(gate["k_identity_after_gate_release"], k_identity)
        self.assertTrue(gate["k_alive_after_gate_release"])
        self.assertFalse(gate["j_alive_after_gate_release"])

        ready = after_b["ready"]
        self.assertEqual(after_b["expected_server"], b_attempt["server"])
        self.assertEqual(ready["process"], k_identity)
        self.assertEqual(ready["attempt_id"], b_attempt["attempt_id"])
        self.assertEqual(ready["server"], b_attempt["server"])
        self.assertEqual(ready["source"], updated_source)
        self.assertIsNotNone(ready["subscription_acknowledged"])
        self.assertIsNotNone(ready["initial_pass_completed"])
        self.assertLessEqual(ready["subscription_acknowledged"], ready["initial_pass_completed"])
        self.assertEqual(after_b["helper_state"]["helper"]["process"], k_identity)
        self.assertTrue(after_b["helper_state"]["helper_live"])
        self.assertEqual([x["pid"] for x in after_b["helper_state"]["lifetime_lock"]["held"]], [k_identity["pid"]])
        self.assertEqual(after_b["helper_state"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(after_b["helper_state"]["fd_has_lock"])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in after_b["selected_helpers"]],
                         [k_identity])
        self.assertFalse(after_b["acquisition_exists"])
        self.assertEqual(after_b["helper_start_lock"].get("held"), [])
        self.assertEqual(after_b["helper_start_lock"].get("waiting"), [])
        self.assertEqual(set(after_b["attempt_paths"]), {str(a_path), str(b_path)})
        self.assertEqual(len(after_b["attempt_paths"]), 2)
        proxy_after = after_b["proxy_state"]
        self.assertEqual(proxy_after.get("errors"), [])
        held_after = proxy_after.get("held_responses") or []
        self.assertTrue(held_after)
        for held in held_after:
            self.assertEqual(held["peer"]["identity"], j_identity)
            self.assertNotEqual(held["status"], "holding")
            self.assertTrue(held["forwarded_to_client"] or held.get("forward_error"))
            self.assertTrue(held["released_by_file"])
        proxy_ack = proxy_after.get("subscription_acknowledged")
        self.assertTrue(proxy_ack)
        self.assertEqual(proxy_ack["peer"]["identity"], k_identity)
        self.assertEqual(proxy_ack["response"]["result"]["type"], "subscription_started")

        # Stage 5 — A record intact; B private/truthful.
        self.assertTrue(b_path.is_absolute())
        self.assertEqual(b_path.parent.name, b_attempt["attempt_id"])
        self.assertEqual(b_path.parent.parent.name, "helper-commands")
        self.assertTrue(str(b_path).startswith(str(Path(primary_pre["state_root"])) + "/"))
        self.assertEqual(after_b["attempt_stat"]["file_mode"], "0o600")
        self.assertEqual(after_b["attempt_stat"]["dir_mode"], "0o700")
        self.assertEqual(after_b["attempt_stat"]["commands_mode"], "0o700")
        self.assertEqual(after_b["attempt_stat"]["uid"], os.getuid())
        disclosure = after_b["path_disclosure"]
        self.assertEqual(set(disclosure), {"attempt", "helper_log", "reconcile_status", "helper_ready"})
        for key, item in disclosure.items():
            self.assertTrue(Path(item["path"]).is_absolute())
            if item["exists"]:
                self.assertEqual(item["mode"], "0o600" if item["is_file"] else "0o700")
                self.assertEqual(item["uid"], os.getuid())
        self.assertEqual(disclosure["attempt"]["path"], str(b_path))
        self.assertEqual(b_attempt["paths"]["attempt"], str(b_path))
        self.assertEqual(b_attempt["paths"]["helper_log"], str(Path(primary_pre["state_root"]) / "helper.log"))
        self.assertNotIn("traceback", b_attempt)
        archive_a = capture / "state-archive" / "primary" / "helper-commands" / a_attempt["attempt_id"] / "attempt.json"
        archive_b = capture / "state-archive" / "primary" / "helper-commands" / b_attempt["attempt_id"] / "attempt.json"
        self.assertTrue(archive_a.is_file())
        self.assertTrue(archive_b.is_file())
        self.assertEqual(sha256(archive_a), a_hash)
        self.assertEqual(sha256(archive_b), b_hash)
        self.assertNotIn("after-retry-b-", archive_b.read_text(encoding="utf-8"))

        # Stage 6 — post-success window and preservation of original/unrelated work.
        samples = window["samples"]
        self.assertEqual(len(samples), 2)
        self.assertGreaterEqual(samples[1]["time_ns"] - samples[0]["time_ns"], 500_000_000)
        for sample in samples:
            self.assertTrue(sample["helper_state"]["helper_live"])
            self.assertEqual(sample["helper_state"]["helper"]["process"], k_identity)
            self.assertEqual([x["pid"] for x in sample["helper_state"]["lifetime_lock"]["held"]], [k_identity["pid"]])
            self.assertEqual(sample["helper_state"]["lifetime_lock"]["waiting"], [])
            self.assertTrue(sample["helper_state"]["fd_has_lock"])
            self.assertEqual(sample["helper_record"]["process"], k_identity)
            self.assertEqual(sample["helper_ready"]["process"], k_identity)
            self.assertEqual(sample["helper_ready"]["attempt_id"], b_attempt["attempt_id"])
            self.assertTrue(sample["reconcile_status"]["ok"])
            self.assertFalse(sample["acquisition_exists"])
            self.assertEqual(sample["helper_start_lock"].get("held"), [])
            self.assertEqual(sample["helper_start_lock"].get("waiting"), [])
            self.assertEqual(set(sample["attempt_paths"]), {str(a_path), str(b_path)})
            self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in sample["selected_helpers"]],
                             [k_identity])
        final_processes = final["processes"]
        for role in ("supervisor", "original", "client"):
            self.assertTrue(final_processes[role]["live"], role)
            self.assertEqual(final_processes[role]["identity"], pre_b["processes"][role]["identity"])
        self.assertEqual(final_processes["controller_record"]["process"],
                         pre_b["processes"]["controller_record"]["process"])
        self.assertEqual(final_processes["control_child"], pre_b["processes"]["control_child"])
        self.assertEqual(after_b["processes"]["controller_record"]["process"],
                         pre_b["processes"]["controller_record"]["process"])
        self.assertEqual(after_b["processes"]["control_child"], pre_b["processes"]["control_child"])
        self.assertEqual(after_b["restart_shell_identity"], pre_b["restart_shell_identity"])
        self.assertEqual(final["restart_shell_identity"], pre_b["restart_shell_identity"])
        self.assertTrue(final["restart_shell_identity"])
        self.assertEqual(topology(final_processes["public_tabs"], final_processes["public_panes"]),
                         topology(pre_b["processes"]["public_tabs"], pre_b["processes"]["public_panes"]))
        snapshot_pre = result_of(pre_b["processes"]["public_snapshot"]).get("snapshot", {})
        snapshot_final = result_of(final_processes["public_snapshot"]).get("snapshot", {})
        self.assertEqual(snapshot_final.get("focused_pane_id"), snapshot_pre.get("focused_pane_id"))
        check_preserved_state(self, state_after_b, state_pre_b, pre_b["origin"]["terminal_id"])
        check_preserved_state(self, state_final, state_pre_b, pre_b["origin"]["terminal_id"])
        for state in (state_pre_b, state_after_b, state_final):
            for role in ("O", "S", "C", "X"):
                self.assertTrue(state["processes"][role]["live"], role)
                if role in ("O", "S", "C", "X"):
                    self.assertEqual(state["processes"][role]["identity"], state_pre_b["processes"][role]["identity"])
            for forbidden in ("result.json", "failure.json", "stop.json", "withdrawn.json", "retirement.json"):
                self.assertNotIn(forbidden, state["run_files"])
        self.assertFalse(state_after_b["processes"]["H"]["live"])
        self.assertFalse(state_after_b["processes"]["J"]["live"])
        self.assertTrue(state_after_b["processes"]["K"]["live"])
        self.assertEqual(state_after_b["processes"]["K"]["identity"], k_identity)
        self.assertFalse(state_final["processes"]["J"]["live"])
        self.assertTrue(state_final["processes"]["K"]["live"])
        self.assertEqual(state_final["processes"]["K"]["identity"], k_identity)
        self.assertEqual(after_b["roundtrip"]["received"]["pid"], o_identity["pid"])
        self.assertEqual(final["roundtrip"]["received"]["start"], str(o_identity["start"]))
        check_roundtrip(self, final["roundtrip"], o_identity, "after-b")
        self.assertEqual(final["counter"], primary_pre["counter"])
        self.assertEqual(set(final["attempt_paths"]), {str(a_path), str(b_path)})
        self.assertEqual(final["helper_state"]["helper"]["process"], k_identity)
        self.assertEqual(final["helper_record"]["process"], k_identity)
        self.assertEqual(final["ready"]["attempt_id"], b_attempt["attempt_id"])
        self.assertTrue(final["a_attempt_unchanged"])
        self.assertFalse(final["acquisition_exists"])
        self.assertEqual(final["helper_start_lock"].get("held"), [])
        self.assertEqual(final["helper_start_lock"].get("waiting"), [])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in final["selected_helpers"]],
                         [k_identity])

        # Watcher and pre-spawn gate together establish bounded no-overlap and
        # J absent/lock-free before K existed.
        watcher = final["watcher"]
        self.assertTrue(any(record.get("helpers") for record in watcher))
        for record in watcher:
            self.assertLessEqual(len(record.get("helpers", [])), 1, record)
            ids = {x["pid"] for x in record.get("helpers", [])}
            self.assertFalse(j_identity["pid"] in ids and k_identity["pid"] in ids, record)
        self.assertTrue(any(x["pid"] == k_identity["pid"] for record in watcher
                            for x in record.get("helpers", [])))
        self.assertEqual(gate["lifetime_lock_at_gate"].get("held"), [])
        self.assertEqual(gate["selected_helpers_at_gate"], [])

        # Independent secondary old-deployment server/fixture preserved after B.
        secondary_pre = load(capture / "secondary-state-pre.json")
        secondary_post = load(capture / "secondary-state-post-b.json")
        self.assertEqual(secondary_post["run_id"], secondary_pre["run_id"])
        self.assertEqual(secondary_post["controller"], secondary_pre["controller"])
        self.assertEqual(secondary_post["ready"], secondary_pre["ready"])
        self.assertEqual(secondary_post["run_files"], secondary_pre["run_files"])
        for role in ("A2", "S2", "H2"):
            self.assertTrue(secondary_post["processes"][role]["live"], role)
            self.assertEqual(secondary_post["processes"][role]["identity"],
                             secondary_pre["processes"][role]["identity"])
        self.assertTrue(scenario["stages"].get("secondary_unchanged"))
        self.assertTrue(scenario["stages"].get("secondary_unchanged_after_b"))


if __name__ == "__main__":
    unittest.main()
