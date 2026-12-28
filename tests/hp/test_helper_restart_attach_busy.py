"""HELPER-RESTART-ATTACH-BUSY: same-tab attach rejects busy, retry takes over."""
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


def public_panes(raw):
    return result_of(raw).get("panes", [])


def check_run_files(test, before, after, allow_origin_status=False):
    allowed_extra = {"origin-status.json"} if allow_origin_status else set()
    if isinstance(before, dict) and isinstance(after, dict):
        test.assertEqual(set(after), set(before))
        for run_id, files in before.items():
            expected = set(files)
            actual = set(after[run_id])
            test.assertTrue(expected.issubset(actual), (run_id, expected, actual))
            test.assertTrue(actual.issubset(expected | allowed_extra), (run_id, actual, expected))
    elif isinstance(before, list) and isinstance(after, list):
        expected = set(before)
        actual = set(after)
        test.assertTrue(expected.issubset(actual), (expected, actual))
        test.assertTrue(actual.issubset(expected | allowed_extra), (actual, expected))
    else:
        test.fail(f"unsupported run_files shapes: {type(before)!r} vs {type(after)!r}")


def check_preserved_fields(test, state, baseline, origin_host_options, controller_changed=False):
    test.assertEqual(state["run_id"], baseline["run_id"])
    if not controller_changed:
        test.assertEqual(state["controller"], baseline["controller"])
    test.assertEqual(state["ready"], baseline["ready"])
    test.assertEqual({k: v for k, v in state["run"].items() if k != "origin_hosts"},
                     {k: v for k, v in baseline["run"].items() if k != "origin_hosts"})
    if "origin_hosts" in state["run"]:
        allowed = {frozenset(option) for option in origin_host_options}
        test.assertIn(frozenset(state["run"]["origin_hosts"]), allowed)
    check_run_files(test, baseline["run_files"], state["run_files"], allow_origin_status=True)
    for name, record in baseline["file_hashes"].items():
        if name in ("run.json", "origin-status.json"):
            continue
        if name == "controller.json" and controller_changed:
            continue
        test.assertEqual(state["file_hashes"].get(name), record, name)


def check_roundtrip(test, roundtrip, original_identity, phase):
    test.assertEqual(roundtrip["received"]["nonce"], roundtrip["nonce"], phase)
    test.assertEqual(roundtrip["received"]["pid"], original_identity["pid"], phase)
    test.assertEqual(roundtrip["received"]["start"], str(original_identity["start"]), phase)
    test.assertEqual(roundtrip["received"]["response"], roundtrip["expected"], phase)
    test.assertTrue(roundtrip["rendered"]["found"], phase)
    test.assertIn(roundtrip["expected"], roundtrip["rendered"]["text_tail"], phase)


class TestHelperRestartAttachBusy(unittest.TestCase):
    def test_helper_restart_attach_busy(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (
            load(Path(map_path))["HELPER-RESTART-ATTACH-BUSY"] if map_path else
            os.environ.get("HP_HELPER_RESTART_ATTACH_BUSY_CAPTURE_DIR")
            or os.environ.get("HP_HELPER_RESTART_CAPTURE_DIR")
            or os.environ.get("CAPTURE_DIR")
        )
        self.assertTrue(capture_value, "capture binding required")
        cap = Path(capture_value)
        self.assertTrue(cap.is_absolute() and cap.is_dir())

        status = load(cap / "driver-status.json")
        self.assertTrue(status.get("ok"), status)
        self.assertIsNone(status.get("error"))
        self.assertTrue(status.get("cleanup_ok"), status.get("cleanup"))
        self.assertIsNone(status.get("cleanup_exception"))
        scenario = load(cap / "scenario.json")
        self.assertTrue(scenario.get("ok"), scenario)
        self.assertEqual(scenario.get("branch"), "attach-busy")

        source_root = cap if (cap / "source-pre.json").exists() else cap.parent.parent
        source_pre = load(source_root / "source-pre.json")
        source_post = load(source_root / "source-post.json")
        self.assertEqual(source_pre, source_post)
        for rel in (".local/bin/hp", ".local/share/hp/hp_lib/helper.py",
                    ".local/share/hp/hp_lib/cli.py", ".local/share/hp/hp_lib/reconcile.py",
                    "tests/hp/helper_restart_attach_busy_driver.py",
                    "tests/hp/test_helper_restart_attach_busy.py"):
            self.assertIn(rel, source_pre["files"], rel)
            path = Path.cwd() / rel
            self.assertTrue(path.is_file(), rel)
            self.assertEqual(sha256(path), source_pre["files"][rel]["sha256"], rel)
        deployments = scenario["deployments"]
        old_files = deployments["primary_old"]["files"]
        updated_files = deployments["primary_updated"]["files"]
        self.assertTrue(old_files and updated_files)
        self.assertNotIn(".local/share/hp/hp_lib/helper.py", old_files)
        self.assertIn(".local/share/hp/hp_lib/helper.py", updated_files)
        self.assertNotEqual(old_files, updated_files)
        self.assertEqual(deployments["primary_updated"], deployments["primary_after"])
        self.assertEqual(load(cap / "deployment-after.json"), deployments["primary_after"])
        updated_root = cap / "deployment-primary"
        for rel, record in updated_files.items():
            path = updated_root / rel
            self.assertTrue(path.is_file(), rel)
            self.assertEqual(sha256(path), record["sha256"], rel)
            self.assertEqual(oct(path.stat().st_mode & 0o777), record["mode"], rel)
        updated_source = helper_source_hash(updated_root)
        self.assertEqual(updated_source["sha256"], helper_source_hash(Path.cwd())["sha256"])
        binding_path = cap / "deployment-binding.json"
        if not binding_path.exists():
            binding_path = source_root / "deployment-binding.json"
        binding = load(binding_path)
        self.assertTrue(binding["matches"])
        self.assertEqual(binding["deployment"], str(updated_root))

        pre = load(cap / "primary-pre.json")
        precondition = load(cap / "not-ready-precondition.json")
        held = load(cap / "held-window.json")
        held_roundtrip = load(cap / "held-roundtrip.json")
        busy_baseline = load(cap / "busy-baseline-state.json")
        state_busy_baseline = load(cap / "primary-state-busy-baseline.json")
        busy_after = load(cap / "busy-return.json")
        state_busy_after = load(cap / "primary-state-busy-after.json")
        busy_after_roundtrip = load(cap / "roundtrip-after-busy.json")
        release = load(cap / "release.json")
        post_release = load(cap / "post-release.json")
        state_post_release = load(cap / "primary-state-post-release.json")
        quiet = load(cap / "quiet-window.json")
        final = load(cap / "retry-final.json")
        state_final = load(cap / "primary-state-retry-final.json")
        retry_fixture = load(cap / "retry-fixture-startup.json")
        traces = load(cap / "traces.json")

        # Stage 1 — candidate deployment and established old runtime.
        self.assertTrue(pre["primary_session"]["name"].startswith("hp-verify-"))
        self.assertNotEqual(pre["real_socket_identity"]["ino"], pre["observer"]["socket_identity"]["ino"])
        self.assertTrue(pre["observer"]["live_process"]["live"])
        self.assertEqual(pre["observer"]["live_process"]["start"], str(pre["observer"]["process"]["start"]))
        self.assertEqual(pre["state_root"], str(Path(pre["state_root"])))
        self.assertEqual(pre["attach_shell"]["tab_id"], pre["origin"]["tab_id"])
        self.assertNotEqual(pre["attach_shell"]["pane_id"], pre["origin"]["pane_id"])
        self.assertNotEqual(pre["attach_shell"]["terminal_id"], pre["origin"]["terminal_id"])
        self.assertTrue(pre["attach_shell"]["process"] and pre["attach_shell"]["process"]["start"])
        pre_panes = public_panes(pre["processes"]["public_panes"])
        self.assertTrue(any(p.get("pane_id") == pre["attach_shell"]["pane_id"]
                            and p.get("terminal_id") == pre["attach_shell"]["terminal_id"]
                            and p.get("tab_id") == pre["origin"]["tab_id"]
                            and p.get("workspace_id") == pre["origin"]["workspace_id"] for p in pre_panes))
        self.assertTrue(any(p.get("pane_id") == pre["origin"]["pane_id"]
                            and p.get("terminal_id") == pre["origin"]["terminal_id"] for p in pre_panes))
        h_info = pre["helper"]
        h_identity = pre["processes"]["helper"]["identity"]
        self.assertTrue(h_info["helper_live"])
        self.assertEqual(h_info["helper"]["process"], h_identity)
        self.assertEqual(h_info["helper"]["socket"], pre["observer"]["socket"])
        self.assertEqual(len(h_info["lifetime_lock"]["held"]), 1)
        self.assertEqual(h_info["lifetime_lock"]["held"][0]["pid"], h_identity["pid"])
        self.assertEqual(h_info["lifetime_lock"]["waiting"], [])
        self.assertTrue(h_info["fd_has_lock"])
        self.assertTrue(precondition["h_live"])
        self.assertEqual(precondition["h_identity"], h_identity)
        self.assertEqual(precondition["helper_start_lock"].get("held"), [])
        self.assertEqual(precondition["helper_start_lock"].get("waiting"), [])
        self.assertFalse(precondition["acquisition_exists"])
        self.assertEqual(precondition["pending_terminal_or_retirement"], [])
        for files in precondition["run_files"].values():
            for forbidden in ("retirement.json", "withdrawn.json", "result.json",
                              "failure.json", "stop.json", "stop-result.json"):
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
        check_roundtrip(self, pre["before_roundtrip"], pre["processes"]["original"]["identity"], "before")

        # Stage 2 — explicit restart owns held handoff; same-tab attach starts during it.
        self.assertLess(held["time_ns"], busy_after["start_time_ns"])
        self.assertLess(busy_after["start_time_ns"], busy_after["return_time_ns"])
        self.assertLess(busy_after["return_time_ns"], release["time_ns"])
        j_identity = held["j_identity"]
        self.assertNotEqual(j_identity, h_identity)
        self.assertFalse(held["h_live"])
        self.assertTrue(held["j_process"]["live"])
        self.assertEqual(held["j_process"]["start"], str(j_identity["start"]))
        self.assertEqual(held["attempt"]["new"]["process"], j_identity)
        self.assertEqual(held["attempt"]["new"]["disposition"], "live")
        self.assertEqual(held["attempt"]["stage"], "readiness")
        self.assertEqual(held["attempt"]["status"], "running")
        self.assertFalse(held["ready_matches_j_attempt"])
        self.assertTrue(held["command_status_absent"])
        self.assertTrue(held["helper"]["helper_live"])
        self.assertEqual(held["helper"]["helper"]["process"], j_identity)
        self.assertEqual([x["pid"] for x in held["helper"]["lifetime_lock"]["held"]], [j_identity["pid"]])
        self.assertEqual(held["helper"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(held["helper"]["fd_has_lock"])
        ack = held["proxy_state"]["subscription_acknowledged"]
        self.assertEqual(ack["peer"]["identity"], j_identity)
        held_responses = held["held_responses"]
        self.assertTrue(held_responses)
        self.assertTrue(any(x["request"]["method"] == "pane.list" for x in held_responses))
        for item in held_responses:
            self.assertEqual(item["peer"]["identity"], j_identity)
            self.assertEqual(item["status"], "holding")
            self.assertIs(item["forwarded_to_client"], False)
            raw_path = Path(item["held_response_path"])
            self.assertTrue(raw_path.is_file())
            self.assertEqual(sha256(raw_path), item["response_sha256"])
            self.assertEqual(os.stat(raw_path).st_size, item["response_bytes"])
        self.assertIsNone(held["proxy_state"].get("release_observed_ns"))
        self.assertEqual(busy_baseline["acquisition"]["kind"], "restart")
        self.assertEqual(busy_baseline["acquisition"]["process"], held["attempt"]["process"])
        self.assertEqual(busy_baseline["acquisition"]["attempt_id"], held["attempt"]["attempt_id"])
        self.assertEqual(busy_baseline["acquisition"]["attempt_path"], held["attempt_path"])
        self.assertEqual([x["pid"] for x in busy_baseline["start_lock"]["held"]], [held["attempt"]["process"]["pid"]])
        self.assertEqual(busy_baseline["start_lock"]["waiting"], [])
        self.assertEqual(busy_baseline["attempt_paths"], [held["attempt_path"]])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in busy_baseline["selected_helpers"]],
                         [j_identity])
        self.assertEqual(busy_baseline["attach_processes"], [])
        self.assertEqual(busy_baseline["controller"], controller)
        self.assertFalse(bool(busy_baseline["helper_ready"] and busy_baseline["helper_ready"].get("process") == j_identity))
        check_roundtrip(self, held_roundtrip, pre["processes"]["original"]["identity"], "held")

        # Stage 3 — busy attach returns promptly, truthful diagnostics, no takeover/side effects.
        self.assertEqual(str(busy_after["status"]).strip(), "1")
        elapsed = busy_after["return_time_ns"] - busy_after["start_time_ns"]
        self.assertGreater(elapsed, 0)
        self.assertLess(elapsed, 8_000_000_000)
        self.assertIn("helper acquisition/restart busy", busy_after["stderr"].lower())
        self.assertIn("active acquisition:", busy_after["stderr"])
        self.assertIn(held["attempt_path"], busy_after["stderr"])
        self.assertIn(str(held["attempt"]["process"]["pid"]), busy_after["stderr"])
        self.assertNotIn("helper coordination unavailable", busy_after["stderr"])
        self.assertNotIn("local client interrupted", busy_after["stderr"])
        self.assertNotIn("helper restart complete", busy_after["stdout_file"].lower())
        self.assertFalse(busy_after["proxy_release_exists"])
        busy_attempt = busy_after["busy_attempt"]
        busy_attempt_path = Path(busy_after["busy_attempt_path"])
        self.assertTrue(busy_attempt_path.is_absolute())
        self.assertEqual(busy_attempt_path.parent.parent.parent, Path(pre["state_root"]))
        self.assertNotEqual(busy_attempt_path, Path(held["attempt_path"]))
        self.assertEqual(busy_attempt["kind"], "attach")
        self.assertEqual(busy_attempt["status"], "failed")
        self.assertEqual(busy_attempt["stage"], "created")
        self.assertEqual(busy_attempt["reason"], "helper acquisition/restart busy; retry explicitly after it finishes")
        self.assertNotIn("unavailable", busy_attempt["reason"].lower())
        self.assertEqual(busy_attempt["active_owner"], busy_baseline["acquisition"])
        self.assertEqual(busy_attempt["process"], busy_after["busy_proc_identity"])
        self.assertEqual(busy_attempt["process"]["pid"], busy_after["busy_proc_pid"])
        self.assertEqual(busy_attempt["server"], held["attempt"]["server"])
        self.assertEqual(busy_attempt["socket"], pre["observer"]["socket"])
        self.assertEqual(busy_attempt["source"], updated_source)
        self.assertNotIn("traceback", busy_attempt)
        self.assertIsNone(busy_attempt.get("old"))
        self.assertIsNone(busy_attempt.get("new"))
        transitions = [x["stage"] for x in busy_attempt["transitions"]]
        self.assertTrue(transitions)
        self.assertEqual(set(transitions), {"created"})
        disclosure = busy_after["busy_path_disclosure"]
        self.assertEqual(set(disclosure), {"attempt", "helper_log", "reconcile_status", "helper_ready"})
        for key, record in disclosure.items():
            self.assertTrue(Path(record["path"]).is_absolute(), key)
            if record["exists"]:
                self.assertEqual(record["mode"], "0o600" if record["is_file"] else "0o700")
                self.assertEqual(record["uid"], os.getuid())
            else:
                self.assertIn(f"{key}: {record['path']} (not available)", busy_after["stderr"])
        self.assertFalse(disclosure["helper_ready"]["exists"])
        stat = busy_after["busy_attempt_stat"]
        self.assertEqual(stat["file_mode"], "0o600")
        self.assertEqual(stat["dir_mode"], "0o700")
        self.assertEqual(stat["commands_mode"], "0o700")
        self.assertEqual(stat["uid"], os.getuid())
        for forbidden in ("environment", "prompt", "stdout", "stderr"):
            self.assertNotIn(forbidden, busy_attempt)
        serialized_busy = json.dumps(busy_attempt)
        for roundtrip in (pre["before_roundtrip"], held_roundtrip):
            self.assertNotIn(roundtrip["nonce"], serialized_busy)
            self.assertNotIn(roundtrip["expected"], serialized_busy)
            self.assertNotIn(roundtrip["nonce"], busy_after["stderr"])
            self.assertNotIn(roundtrip["expected"], busy_after["stderr"])

        self.assertEqual(busy_after["controller"], controller)
        self.assertEqual(busy_after["counter"], busy_baseline["counter"])
        self.assertEqual(busy_after["runs"], busy_baseline["runs"])
        self.assertEqual(busy_after["run_files"], busy_baseline["run_files"])
        self.assertEqual(busy_after["fixture_record_files"], busy_baseline["fixture_record_files"])
        self.assertEqual(busy_after["attach_processes"], [])
        self.assertEqual(topology(busy_after["topology"]["tabs"], busy_after["topology"]["panes"]),
                         topology(busy_baseline["topology"]["tabs"], busy_baseline["topology"]["panes"]))
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in busy_after["selected_helpers"]],
                         [j_identity])
        self.assertEqual(busy_after["acquisition"], busy_baseline["acquisition"])
        self.assertEqual([x["pid"] for x in busy_after["start_lock"]["held"]], [held["attempt"]["process"]["pid"]])
        self.assertEqual(busy_after["start_lock"]["waiting"], [])
        self.assertEqual(set(busy_after["attempt_paths"]),
                         {held["attempt_path"], str(busy_attempt_path)})
        self.assertFalse(bool(busy_after["helper_ready"] and busy_after["helper_ready"].get("process") == j_identity))
        busy_held = busy_after["proxy_state"]["held_responses"]
        self.assertTrue(busy_held)
        self.assertTrue(all(x["peer"]["identity"] == j_identity and x["status"] == "holding"
                            and x["forwarded_to_client"] is False for x in busy_held))
        origin_host_options = [[pre["origin"]["terminal_id"]],
                               [pre["origin"]["terminal_id"], pre["attach_shell"]["terminal_id"]]]
        check_preserved_fields(self, state_busy_after, state_busy_baseline, origin_host_options)
        for role in ("A", "S", "C", "K"):
            self.assertTrue(state_busy_after["processes"][role]["live"], role)
            self.assertEqual(state_busy_after["processes"][role]["identity"],
                             state_busy_baseline["processes"][role]["identity"])
        self.assertTrue(state_busy_after["processes"]["J"]["live"])
        self.assertFalse(state_busy_after["processes"]["H"]["live"])
        self.assertEqual(state_busy_after["processes"]["J"]["identity"], j_identity)
        check_roundtrip(self, busy_after_roundtrip, pre["processes"]["original"]["identity"], "after-busy")

        # Stage 4 — release real held response, same J/RA completes, no queued attach.
        self.assertEqual(str(post_release["restart_status"]).strip(), "0")
        self.assertIn("helper restart complete", post_release["restart_stdout"].lower())
        self.assertNotIn("failed", post_release["restart_stderr"].lower())
        self.assertEqual(post_release["attempt_path"], held["attempt_path"])
        self.assertEqual(post_release["attempt"]["status"], "success")
        self.assertEqual(post_release["attempt"]["stage"], "complete")
        self.assertEqual(post_release["attempt"]["old"]["process"], h_identity)
        self.assertEqual(post_release["attempt"]["old"]["disposition"], "absent")
        self.assertEqual(post_release["attempt"]["new"]["process"], j_identity)
        self.assertEqual(post_release["attempt"]["new"]["disposition"], "live")
        ready = post_release["ready"]
        self.assertEqual(ready["process"], j_identity)
        self.assertEqual(ready["attempt_id"], held["attempt"]["attempt_id"])
        self.assertEqual(ready["server"], held["attempt"]["server"])
        self.assertEqual(ready["source"], updated_source)
        self.assertIsNotNone(ready["subscription_acknowledged"])
        self.assertIsNotNone(ready["initial_pass_completed"])
        self.assertLessEqual(ready["subscription_acknowledged"], ready["initial_pass_completed"])
        self.assertFalse(post_release["acquisition_exists"])
        self.assertEqual(post_release["start_lock"]["held"], [])
        self.assertEqual(post_release["start_lock"]["waiting"], [])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in post_release["selected_helpers"]],
                         [j_identity])
        self.assertEqual(set(post_release["attempt_paths"]),
                         {held["attempt_path"], str(busy_attempt_path)})
        proxy = post_release["proxy_state"]
        self.assertEqual(proxy.get("errors"), [])
        for item in proxy.get("held_responses") or []:
            self.assertNotEqual(item["status"], "holding")
            self.assertEqual(item["peer"]["identity"], j_identity)
            self.assertTrue(item["forwarded_to_client"])
            self.assertTrue(item["released_by_file"])
        self.assertEqual(post_release["controller"], controller)
        check_preserved_fields(self, state_post_release, state_busy_baseline, origin_host_options)
        for role in ("A", "S", "C", "K"):
            self.assertTrue(state_post_release["processes"][role]["live"], role)
            self.assertEqual(state_post_release["processes"][role]["identity"],
                             state_busy_baseline["processes"][role]["identity"])
        self.assertTrue(state_post_release["processes"]["J"]["live"])
        self.assertFalse(state_post_release["processes"]["H"]["live"])

        samples = quiet["samples"]
        self.assertEqual(len(samples), 2)
        self.assertGreaterEqual(quiet["window_ns"], 1_000_000_000)
        for sample in samples:
            self.assertEqual(sample["counter"], busy_baseline["counter"])
            self.assertEqual(sample["runs"], busy_baseline["runs"])
            check_run_files(self, busy_baseline["run_files"], sample["run_files"], allow_origin_status=True)
            self.assertEqual(sample["attempt_paths"], post_release["attempt_paths"])
            self.assertFalse(sample["acquisition_exists"])
            self.assertEqual(sample["start_lock"].get("held"), [])
            self.assertEqual(sample["start_lock"].get("waiting"), [])
            self.assertEqual(sample["controller"], controller)
            self.assertEqual(sample["attach_processes"], [])
            self.assertTrue(sample["helper_state"]["helper_live"])
            self.assertEqual(sample["helper_state"]["helper"]["process"], j_identity)
            self.assertEqual([x["pid"] for x in sample["helper_state"]["lifetime_lock"]["held"]],
                             [j_identity["pid"]])
            self.assertEqual(sample["helper_state"]["lifetime_lock"]["waiting"], [])
            self.assertTrue(sample["helper_state"]["fd_has_lock"])
            self.assertTrue(sample["helper_ready"] and sample["helper_ready"].get("process") == j_identity
                            and sample["helper_ready"].get("attempt_id") == held["attempt"]["attempt_id"]
                            and sample["helper_ready"].get("subscription_acknowledged")
                            and sample["helper_ready"].get("initial_pass_completed"))
            self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in sample["selected_helpers"]],
                             [j_identity])
            self.assertEqual(topology(sample["topology"]["tabs"], sample["topology"]["panes"]),
                             topology(busy_baseline["topology"]["tabs"], busy_baseline["topology"]["panes"]))
        self.assertEqual(samples[0]["fixture_record_files"], samples[1]["fixture_record_files"])
        self.assertEqual(quiet["busy_attempt_hash_initial"], busy_after["busy_attempt_hash"])
        self.assertEqual(quiet["busy_attempt_hash_before"], busy_after["busy_attempt_hash"])
        self.assertEqual(quiet["busy_attempt_hash_after"], busy_after["busy_attempt_hash"])
        self.assertEqual(quiet["busy_attempt"], busy_attempt)
        check_roundtrip(self, quiet["after_busy_roundtrip"], pre["processes"]["original"]["identity"], "quiet")

        # Stage 5 — explicit attach retry normally takes over the same original/supervisor.
        self.assertGreater(final["retry_start_ns"], max(s["time_ns"] for s in samples))
        self.assertEqual(final["takeover"]["controller"], final["controller_after"])
        c2 = final["retry_identity"]
        self.assertEqual(final["controller_after"]["process"], c2)
        self.assertEqual(final["controller_after"]["pane_id"], pre["attach_shell"]["pane_id"])
        self.assertEqual(final["controller_after"]["terminal_id"], pre["attach_shell"]["terminal_id"])
        self.assertNotEqual(final["controller_after"]["token"], controller["token"])
        self.assertEqual(final["controller_before"], controller)
        self.assertEqual(final["state"]["controller"], final["controller_after"])
        self.assertEqual(final["processes"]["processes"]["A"]["identity"], pre["processes"]["original"]["identity"])
        self.assertEqual(final["processes"]["processes"]["S"]["identity"], pre["processes"]["supervisor"]["identity"])
        self.assertTrue(final["processes"]["processes"]["A"]["live"])
        self.assertTrue(final["processes"]["processes"]["S"]["live"])
        self.assertFalse(final["processes"]["processes"]["C"]["live"])
        self.assertFalse(final["processes"]["processes"]["K"]["live"])
        self.assertFalse(final["processes"]["processes"]["H"]["live"])
        self.assertTrue(final["processes"]["processes"]["J"]["live"])
        self.assertEqual(final["processes"]["processes"]["J"]["identity"], j_identity)
        self.assertTrue(final["processes"]["processes"]["C2"]["live"])
        self.assertEqual(final["processes"]["processes"]["C2"]["identity"], c2)
        self.assertTrue(final["processes"]["processes"]["K2"]["live"])
        self.assertEqual(final["processes"]["processes"]["K2"]["identity"],
                         {"pid": final["takeover"]["control_child"]["pid"],
                          "start": final["takeover"]["control_child"]["start"]})
        self.assertTrue(final["processes"]["attach_shell_live"])
        self.assertEqual(final["processes"]["attach_shell_identity"], pre["attach_shell"]["process"])
        self.assertTrue(final["fresh_state"]["processes"]["A"]["live"])
        self.assertTrue(final["fresh_state"]["processes"]["S"]["live"])
        self.assertFalse(final["fresh_state"]["processes"]["C"]["live"])
        self.assertFalse(final["fresh_state"]["processes"]["K"]["live"])
        self.assertFalse(final["fresh_state"]["processes"]["H"]["live"])
        self.assertTrue(final["fresh_state"]["processes"]["J"]["live"])
        self.assertEqual(final["fresh_state"]["processes"]["J"]["identity"], j_identity)
        self.assertTrue(final["fresh_state"]["processes"]["C2"]["live"])
        self.assertEqual(final["fresh_state"]["processes"]["C2"]["identity"], c2)
        self.assertTrue(final["fresh_state"]["processes"]["K2"]["live"])
        self.assertEqual(final["fresh_state"]["processes"]["K2"]["identity"],
                         {"pid": final["takeover"]["control_child"]["pid"],
                          "start": final["takeover"]["control_child"]["start"]})
        check_preserved_fields(self, final["fresh_state"], state_busy_baseline,
                               origin_host_options, controller_changed=True)
        self.assertEqual(final["helper_record"]["process"], j_identity)
        self.assertEqual(final["helper"]["helper"]["process"], j_identity)
        self.assertEqual([x["pid"] for x in final["helper"]["lifetime_lock"]["held"]], [j_identity["pid"]])
        self.assertEqual(final["helper"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(final["helper"]["fd_has_lock"])
        self.assertEqual(final["ready"]["process"], j_identity)
        self.assertEqual(final["ready"]["attempt_id"], held["attempt"]["attempt_id"])
        self.assertEqual(final["ready"]["source"], updated_source)
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in final["selection"]], [j_identity])
        self.assertFalse(final["state"]["acquisition_exists"])
        self.assertEqual(final["state"]["start_lock"].get("held"), [])
        self.assertEqual(final["state"]["start_lock"].get("waiting"), [])
        self.assertEqual(final["state"]["counter"], busy_baseline["counter"])
        self.assertEqual(final["state"]["runs"], busy_baseline["runs"])
        self.assertEqual(set(final["state"]["attempt_paths"]),
                         {held["attempt_path"], str(busy_attempt_path)})
        self.assertEqual(topology(final["processes"]["public_tabs"], final["processes"]["public_panes"]),
                         topology(busy_baseline["topology"]["tabs"], busy_baseline["topology"]["panes"]))
        self.assertEqual(retry_fixture["startup"]["pid"], pre["fixture_startup"]["pid"])
        self.assertEqual(retry_fixture["startup"]["start"], pre["fixture_startup"]["start"])
        self.assertTrue(retry_fixture["startup"]["stdin_isatty"])
        self.assertTrue(retry_fixture["startup"]["stdout_isatty"])
        check_roundtrip(self, final["c_roundtrip"], pre["processes"]["original"]["identity"], "retry-attach")
        self.assertEqual(final["retry_pid"], c2["pid"])
        self.assertNotIn("Traceback", final["retry_stderr"])
        # No secret / transcript dumps in the retained busy diagnostic.
        for rt in (pre["before_roundtrip"], held_roundtrip, busy_after_roundtrip, quiet["after_busy_roundtrip"],
                   final["c_roundtrip"]):
            self.assertNotIn(rt["nonce"], json.dumps(busy_attempt))
            self.assertNotIn(rt["expected"], json.dumps(busy_attempt))
            self.assertNotIn(rt["nonce"], busy_after["stderr"])
            self.assertNotIn(rt["expected"], busy_after["stderr"])

        # Stage 6 — durable busy diagnostics, source/deployment stability and cleanup evidence.
        self.assertEqual(final["busy_attempt_path"], str(busy_attempt_path))
        self.assertEqual(final["busy_attempt_hash"], busy_after["busy_attempt_hash"])
        archived_busy = cap / "state-archive" / "primary" / "helper-commands" / busy_attempt["attempt_id"] / "attempt.json"
        self.assertTrue(archived_busy.is_file(), archived_busy)
        self.assertEqual(sha256(archived_busy), busy_after["busy_attempt_hash"])
        self.assertEqual(load(archived_busy), busy_attempt)
        self.assertEqual(scenario["deployments"]["primary_after"], scenario["deployments"]["primary_updated"])
        self.assertEqual(load(cap / "deployment-after.json"), scenario["deployments"]["primary_updated"])
        cleanup = load(cap / "cleanup.json")
        for record in cleanup.values():
            if isinstance(record, dict) and "disposition" in record:
                self.assertNotIn(record["disposition"],
                                 ("still_live", "identity_changed_not_signaled"), record)
        self.assertTrue(load(cap / "driver-status.json").get("cleanup_ok"))


if __name__ == "__main__":
    unittest.main()
