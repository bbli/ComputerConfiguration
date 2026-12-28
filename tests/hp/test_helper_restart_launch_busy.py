"""HELPER-RESTART-LAUNCH-BUSY: ordinary launch rejects busy during restart handoff."""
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


def result_of(raw):
    payload = json.loads(raw) if isinstance(raw, str) else raw
    return payload.get("result", payload)


def helper_source_hash(root: Path) -> dict:
    launcher = (root / ".local" / "bin" / "hp").resolve()
    library = root / ".local" / "share" / "hp" / "hp_lib"
    digest = hashlib.sha256()
    for path in [launcher, *sorted(library.glob("*.py"))]:
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return {"launcher": str(launcher), "sha256": digest.hexdigest()}


def identities_from_processes(raw):
    tabs = {(t.get("tab_id"), t.get("workspace_id"))
            for t in result_of(raw["tabs"]).get("tabs", [])}
    panes = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
             for p in result_of(raw["panes"]).get("panes", [])}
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
        if name in ("run.json", "origin-status.json"):
            continue
        test.assertEqual(record, baseline["file_hashes"][name], name)


def check_roundtrip(test, roundtrip, original_identity, phase):
    test.assertEqual(roundtrip["received"]["nonce"], roundtrip["nonce"], phase)
    test.assertEqual(roundtrip["received"]["pid"], original_identity["pid"], phase)
    test.assertEqual(roundtrip["received"]["start"], str(original_identity["start"]), phase)
    test.assertEqual(roundtrip["received"]["response"], roundtrip["expected"], phase)
    test.assertTrue(roundtrip["rendered"]["found"], phase)
    test.assertIn(roundtrip["expected"], roundtrip["rendered"]["text_tail"], phase)


class TestHelperRestartLaunchBusy(unittest.TestCase):
    def test_helper_restart_launch_busy(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (
            load(Path(map_path))["HELPER-RESTART-LAUNCH-BUSY"] if map_path else
            os.environ.get("HP_HELPER_RESTART_LAUNCH_BUSY_CAPTURE_DIR")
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
        self.assertEqual(scenario.get("branch"), "launch-busy")
        source_root = cap if (cap / "source-pre.json").exists() else cap.parent.parent
        source_pre = load(source_root / "source-pre.json")
        source_post = load(source_root / "source-post.json")
        self.assertEqual(source_pre, source_post)
        for rel in (".local/bin/hp", ".local/share/hp/hp_lib/helper.py",
                    ".local/share/hp/hp_lib/cli.py", ".local/share/hp/hp_lib/reconcile.py",
                    "tests/hp/helper_restart_launch_busy_driver.py",
                    "tests/hp/test_helper_restart_launch_busy.py"):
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
        self.assertNotEqual(old_files.get(".local/share/hp/hp_lib/cli.py"),
                            updated_files.get(".local/share/hp/hp_lib/cli.py"))
        updated_root = cap / "deployment-primary"
        for rel, record in updated_files.items():
            if not rel.endswith(".py") and rel != ".local/bin/hp":
                continue
            path = updated_root / rel
            self.assertTrue(path.is_file(), rel)
            self.assertEqual(sha256(path), record["sha256"], rel)
            repo_path = Path.cwd() / rel
            self.assertTrue(repo_path.is_file(), rel)
            self.assertEqual(sha256(repo_path), record["sha256"], rel)
            self.assertEqual(oct(path.stat().st_mode & 0o777), record["mode"], rel)
        updated_source = helper_source_hash(updated_root)
        self.assertEqual(updated_source["sha256"], helper_source_hash(Path.cwd())["sha256"])

        pre = load(cap / "primary-pre.json")
        precondition = load(cap / "not-ready-precondition.json")
        held = load(cap / "held-window.json")
        held_roundtrip = load(cap / "held-roundtrip.json")
        busy_baseline = load(cap / "busy-baseline-state.json")
        state_busy_baseline = load(cap / "primary-state-busy-baseline.json")
        busy_after = load(cap / "busy-return.json")
        state_busy_after = load(cap / "primary-state-busy-after.json")
        post_release = load(cap / "post-release.json")
        state_post_release = load(cap / "primary-state-post-release.json")
        quiet = load(cap / "quiet-window.json")
        final = load(cap / "retry-final.json")
        state_final = load(cap / "primary-state-retry-final.json")
        retry_fixture = load(cap / "retry-fixture-startup.json")
        traces = load(cap / "traces.json")

        # Stage 1-2 — real old runtime, stable selected server and launch context.
        self.assertTrue(pre["primary_session"]["name"].startswith("hp-verify-"))
        self.assertEqual(pre["state_root"], str(Path(pre["state_root"])))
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
        processes = pre["processes"]
        for role in ("helper", "supervisor", "original", "client"):
            self.assertTrue(processes[role]["live"], role)
        self.assertTrue(processes["control_child"])
        self.assertTrue(pre["fixture_startup"]["stdin_isatty"])
        self.assertTrue(pre["fixture_startup"]["stdout_isatty"])
        before = pre["before_roundtrip"]
        check_roundtrip(self, before, {"pid": pre["fixture_startup"]["pid"],
                                      "start": pre["fixture_startup"]["start"]}, "before")
        self.assertTrue(pre["restart_shell"]["pane_id"] and pre["restart_shell"]["terminal_id"])
        self.assertTrue(pre["launch_shell"]["pane_id"] and pre["launch_shell"]["terminal_id"])
        self.assertNotEqual(pre["launch_shell"]["pane_id"], pre["restart_shell"]["pane_id"])
        self.assertNotEqual(pre["launch_shell"]["pane_id"], pre["origin"]["pane_id"])
        self.assertNotEqual(pre["real_socket_identity"]["ino"], pre["observer"]["socket_identity"]["ino"])
        self.assertTrue(pre["observer"]["live_process"]["live"])
        self.assertEqual(h_identity["pid"], h_info["helper"]["process"]["pid"])

        # Stage 3 — explicit restart owns handoff, exact live J genuinely held.
        j_identity = held["j_identity"]
        self.assertNotEqual(j_identity, h_identity)
        self.assertTrue(held["j_process"]["live"])
        self.assertEqual(held["j_process"]["start"], str(j_identity["start"]))
        self.assertFalse(held["h_live"])
        self.assertEqual(held["attempt"]["new"]["process"], j_identity)
        self.assertEqual(held["attempt"]["new"]["disposition"], "live")
        self.assertEqual(held["attempt"]["stage"], "readiness")
        self.assertEqual(held["attempt"]["status"], "running")
        self.assertFalse(held["ready_matches_j_attempt"])
        self.assertTrue(held["command_status_absent"])
        ack = held["proxy_state"]["subscription_acknowledged"]
        self.assertEqual(ack["peer"]["identity"], j_identity)
        held_responses = held["held_responses"]
        self.assertTrue(held_responses)
        self.assertTrue(any(item["request"]["method"] == "pane.list" for item in held_responses))
        for item in held_responses:
            self.assertIn(item["request"]["method"], ("pane.list", "tab.list"))
            self.assertEqual(item["peer"]["identity"], j_identity)
            self.assertEqual(item["status"], "holding")
            self.assertIs(item["forwarded_to_client"], False)
            raw_path = Path(item["held_response_path"])
            self.assertTrue(raw_path.is_file())
            self.assertEqual(sha256(raw_path), item["response_sha256"])
            self.assertEqual(os.stat(raw_path).st_size, item["response_bytes"])
            self.assertEqual(item["response"].get("id"), item["request"].get("id"))
            self.assertNotIn("error", item["response"])
        attempt_path = Path(held["attempt_path"])
        attempt_A = held["attempt"]
        self.assertEqual(attempt_A["kind"], "restart")
        self.assertEqual(attempt_A["stage"], "readiness")
        self.assertEqual(attempt_A["server"], f"{os.path.realpath(pre['observer']['socket'])}:{pre['observer']['socket_identity']['dev']}:{pre['observer']['socket_identity']['ino']}")
        self.assertEqual(attempt_A["source"], updated_source)
        self.assertTrue(Path(held["attempt_process_info"]["argv"][1]).resolve().is_relative_to(updated_root.resolve()))
        self.assertEqual(busy_baseline["helper_record"]["process"], j_identity)
        self.assertEqual(busy_baseline["helper_record"]["source"]["sha256"], updated_source["sha256"])
        self.assertEqual(busy_baseline["helper_record"]["attempt_id"], attempt_A["attempt_id"])
        self.assertEqual(busy_baseline["acquisition"]["kind"], "restart")
        self.assertEqual(busy_baseline["acquisition"]["attempt_path"], str(attempt_path))
        self.assertEqual(busy_baseline["acquisition"]["process"], attempt_A["process"])
        self.assertIn(attempt_A["process"]["pid"], [x.get("pid") if isinstance(x, dict) else x for x in busy_baseline["start_lock"].get("held", [])])
        self.assertEqual(busy_baseline["start_lock"].get("waiting"), [])
        self.assertTrue(busy_baseline["helper_state"]["helper_live"])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in busy_baseline["selected_helpers"]],
                         [j_identity])
        self.assertEqual({p["pid"] for p in busy_baseline["selected_helpers"]}, {j_identity["pid"]})
        check_roundtrip(self, held_roundtrip, {"pid": pre["fixture_startup"]["pid"],
                                              "start": pre["fixture_startup"]["start"]}, "held")

        # Stage 4-7 — ordinary launch returns busy without any launch side effects.
        self.assertEqual(str(busy_after["status"]).strip(), "1")
        self.assertLess(busy_after["return_time_ns"], load(cap / "release.json")["time_ns"])
        self.assertGreater(busy_after["return_time_ns"], busy_after["start_time_ns"])
        self.assertLess(busy_after["return_time_ns"] - busy_after["start_time_ns"], 8_000_000_000)
        self.assertIn("busy", busy_after["stderr"].lower())
        self.assertIn("helper acquisition/restart busy", busy_after["stderr"].lower())
        self.assertIn(str(busy_after["busy_attempt_path"]), busy_after["stderr"])
        self.assertIn("active acquisition:", busy_after["stderr"])
        attempt_busy_path = Path(busy_after["busy_attempt_path"])
        attempt_busy = busy_after["busy_attempt"]
        self.assertEqual(attempt_busy["kind"], "launch")
        self.assertEqual(attempt_busy["status"], "failed")
        self.assertIn("busy", attempt_busy["reason"].lower())
        self.assertNotIn("unavailable", attempt_busy["reason"].lower())
        self.assertNotIn("traceback", attempt_busy)
        self.assertNotEqual(str(attempt_busy_path), str(attempt_path))
        self.assertEqual(attempt_busy["process"]["pid"], busy_after["busy_proc_pid"])
        self.assertTrue(attempt_busy["process"]["start"])
        owner = attempt_busy.get("active_owner") or {}
        self.assertEqual(owner.get("kind"), "restart")
        self.assertEqual(owner.get("process"), attempt_A["process"])
        self.assertEqual(owner.get("attempt_id"), attempt_A["attempt_id"])
        self.assertEqual(owner.get("attempt_path"), str(attempt_path))
        self.assertEqual(attempt_busy["server"], attempt_A["server"])
        self.assertEqual(attempt_busy["socket"], attempt_A["socket"])
        self.assertEqual(attempt_busy["source"], updated_source)
        self.assertTrue(attempt_busy_path.is_absolute())
        self.assertEqual(attempt_busy_path.name, "attempt.json")
        self.assertEqual(attempt_busy_path.parent.parent.parent, Path(pre["state_root"]))
        stat = busy_after["busy_attempt_stat"]
        self.assertTrue(stat["exists"])
        self.assertEqual(int(stat["file_mode"], 0) & 0o077, 0)
        self.assertEqual(int(stat["dir_mode"], 0) & 0o077, 0)
        self.assertEqual(int(stat["commands_mode"], 0) & 0o077, 0)
        self.assertEqual(stat["uid"], os.getuid())
        self.assertEqual(stat["dir_uid"], os.getuid())
        self.assertEqual(stat["path"], str(attempt_busy_path))
        disclosure = busy_after["busy_path_disclosure"]
        for key in ("attempt", "helper_log", "reconcile_status", "helper_ready"):
            self.assertIn(key, disclosure)
            self.assertTrue(Path(disclosure[key]["path"]).is_absolute(), key)
            self.assertEqual(disclosure[key]["path"],
                             attempt_busy["paths"][key])
        self.assertTrue(disclosure["attempt"]["exists"])
        self.assertEqual(disclosure["attempt"]["path"], str(attempt_busy_path))
        self.assertFalse(disclosure["helper_ready"]["exists"])
        self.assertEqual(disclosure["attempt"]["mode"], "0o600")
        self.assertEqual(disclosure["attempt"]["uid"], os.getuid())
        self.assertNotIn(before["nonce"], json.dumps(attempt_busy, default=str))
        self.assertNotIn(pre["origin"]["pane_id"], json.dumps(attempt_busy, default=str))
        self.assertNotIn("FIXTURE_RECORD_DIR", json.dumps(attempt_busy, default=str))
        self.assertIn(str(attempt_path), busy_after["stderr"])
        self.assertEqual(busy_after["counter"], busy_baseline["counter"])
        self.assertEqual(busy_after["runs"], busy_baseline["runs"])
        self.assertEqual(busy_after["run_files"], busy_baseline["run_files"])
        self.assertEqual(busy_after["busy_fixture_record_files"], [])
        self.assertEqual(busy_after["retry_fixture_record_files"], [])
        base_tabs, base_panes = identities_from_processes(busy_baseline["topology"])
        after_tabs, after_panes = identities_from_processes(busy_after["topology"])
        self.assertEqual(after_tabs, base_tabs)
        self.assertEqual(after_panes, base_panes)
        self.assertEqual(busy_after["selected_helpers"], busy_baseline["selected_helpers"])
        self.assertEqual(busy_after["helper_record"], busy_baseline["helper_record"])
        self.assertEqual(busy_after["helper_ready"], busy_baseline["helper_ready"])
        self.assertFalse(busy_after["helper_ready"] and
                         busy_after["helper_ready"].get("process") == j_identity)
        self.assertEqual(busy_after["acquisition"]["kind"], "restart")
        self.assertEqual(busy_after["acquisition"]["attempt_path"], str(attempt_path))
        self.assertEqual(busy_after["acquisition"]["process"], attempt_A["process"])
        self.assertIn(attempt_A["process"]["pid"], [x.get("pid") if isinstance(x, dict) else x for x in busy_after["start_lock"].get("held", [])])
        self.assertEqual(busy_after["start_lock"].get("waiting"), [])
        self.assertTrue(busy_after["helper_state"]["helper_live"])
        self.assertEqual(busy_after["helper_state"]["helper"]["process"], j_identity)
        self.assertFalse(busy_after["helper_state"]["ready"])
        self.assertEqual(set(busy_after["attempt_paths"]) - set(busy_baseline["attempt_paths"]),
                         {str(attempt_busy_path)})
        self.assertEqual(set(busy_after["attempt_paths"]), {str(attempt_path), str(attempt_busy_path)})
        busy_a = load(cap / "roundtrip-after-busy.json") if (cap / "roundtrip-after-busy.json").exists() else None
        # The driver roundtrip helper writes label-prefixed rendered/line files;
        # authoritative nonce/response evidence is also retained in traces.
        self.assertIsNotNone(busy_a)
        check_roundtrip(self, busy_a, {"pid": pre["fixture_startup"]["pid"],
                                      "start": pre["fixture_startup"]["start"]}, "after-busy")
        check_preserved_state(self, state_busy_after, state_busy_baseline, pre["origin"]["terminal_id"])
        for role in ("A", "S", "C", "K"):
            self.assertTrue(state_busy_after["processes"][role]["live"], role)
            self.assertEqual(state_busy_after["processes"][role]["identity"],
                             state_busy_baseline["processes"][role]["identity"])
        self.assertTrue(state_busy_after["processes"]["J"]["live"])
        self.assertFalse(state_busy_after["processes"]["H"]["live"])
        self.assertEqual(state_busy_after["processes"]["J"]["identity"], j_identity)
        self.assertEqual(state_busy_after["controller"], state_busy_baseline["controller"])
        self.assertEqual(state_busy_after["ready"], state_busy_baseline["ready"])

        # Stage 5 — release real response; same J/RA becomes ready and releases ownership.
        release = load(cap / "release.json")
        self.assertGreater(release["time_ns"], busy_after["return_time_ns"])
        self.assertEqual(str(post_release["restart_status"]).strip(), "0")
        self.assertIn("helper restart complete", post_release["restart_stdout"].lower())
        self.assertNotIn("failed", post_release["restart_stderr"].lower())
        self.assertEqual(post_release["attempt_path"], str(attempt_path))
        self.assertEqual(post_release["attempt"]["status"], "success")
        self.assertEqual(post_release["attempt"]["stage"], "complete")
        self.assertEqual(post_release["attempt"]["old"]["process"], h_identity)
        self.assertEqual(post_release["attempt"]["old"]["disposition"], "absent")
        self.assertEqual(post_release["attempt"]["new"]["process"], j_identity)
        self.assertEqual(post_release["attempt"]["new"]["disposition"], "live")
        self.assertEqual(post_release["attempt"]["process"], attempt_A["process"])
        ready = post_release["ready"]
        self.assertEqual(ready["process"], j_identity)
        self.assertEqual(ready["attempt_id"], attempt_A["attempt_id"])
        self.assertEqual(ready["server"], attempt_A["server"])
        self.assertEqual(ready["source"], updated_source)
        self.assertIsNotNone(ready["subscription_acknowledged"])
        self.assertIsNotNone(ready["initial_pass_completed"])
        self.assertLessEqual(ready["subscription_acknowledged"], ready["initial_pass_completed"])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in post_release["selected_helpers"]],
                         [j_identity])
        self.assertEqual(post_release["helper_record"]["process"], j_identity)
        self.assertEqual(post_release["helper_ready"]["process"], j_identity)
        self.assertEqual([x["pid"] for x in post_release["helper_state"]["lifetime_lock"]["held"]],
                         [j_identity["pid"]])
        self.assertEqual(post_release["helper_state"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(post_release["helper_state"]["fd_has_lock"])
        self.assertFalse(post_release["acquisition_exists"])
        self.assertEqual(post_release["start_lock"].get("held"), [])
        self.assertEqual(post_release["start_lock"].get("waiting"), [])
        self.assertEqual(set(post_release["attempt_paths"]), {str(attempt_path), str(attempt_busy_path)})
        proxy = post_release["proxy_state"]
        self.assertEqual(proxy.get("errors"), [])
        for item in proxy.get("held_responses") or []:
            self.assertNotEqual(item["status"], "holding")
            self.assertEqual(item["peer"]["identity"], j_identity)
            self.assertTrue(item["forwarded_to_client"] or item.get("forward_error"))
            self.assertTrue(item["released_by_file"])
        for role in ("A", "S", "C", "K"):
            self.assertTrue(state_post_release["processes"][role]["live"], role)
            self.assertEqual(state_post_release["processes"][role]["identity"],
                             state_busy_baseline["processes"][role]["identity"])
        self.assertTrue(state_post_release["processes"]["J"]["live"])
        self.assertFalse(state_post_release["processes"]["H"]["live"])
        self.assertEqual(state_post_release["processes"]["J"]["identity"], j_identity)
        check_preserved_state(self, state_post_release, state_busy_baseline, pre["origin"]["terminal_id"])

        # Stage 8 — bounded quiet window: no queued/automatic launch; busy record retained.
        samples = quiet["samples"]
        self.assertEqual(len(samples), 2)
        self.assertGreaterEqual(quiet["window_ns"], 1_000_000_000)
        for sample in samples:
            self.assertEqual(sample["counter"], busy_baseline["counter"])
            self.assertEqual(sample["runs"], busy_baseline["runs"])
            self.assertEqual(sample["run_files"], busy_baseline["run_files"])
            self.assertEqual(sample["attempt_paths"], post_release["attempt_paths"])
            self.assertFalse(sample["acquisition_exists"])
            self.assertEqual(sample["start_lock"].get("held"), [])
            self.assertEqual(sample["start_lock"].get("waiting"), [])
            self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in sample["selected_helpers"]],
                             [j_identity])
            self.assertEqual(sample["busy_fixture_record_files"], [])
            self.assertEqual(sample["retry_fixture_record_files"], [])
        self.assertEqual(quiet["busy_attempt_hash_initial"], busy_after["busy_attempt_hash"])
        self.assertEqual(quiet["busy_attempt_hash_after"], busy_after["busy_attempt_hash"])
        self.assertEqual(quiet["busy_attempt"], attempt_busy)
        self.assertEqual(quiet["busy_attempt_hash_before"], quiet["busy_attempt_hash_after"])
        check_roundtrip(self, quiet["after_busy_roundtrip"], {"pid": pre["fixture_startup"]["pid"],
                                                            "start": pre["fixture_startup"]["start"]}, "quiet")

        # Stage 9 — distinct explicit retry creates exactly one new C using same J.
        new_runs = sorted(set(final["state"]["runs"]) - set(busy_baseline["runs"]))
        self.assertEqual(len(new_runs), 1)
        c_run_id = final["c_run"]["run_id"]
        self.assertEqual(new_runs, [c_run_id])
        c_run = final["c_run"]
        self.assertEqual(c_run["run_dir"], str(Path(pre["state_root"]) / "runs" / c_run_id))
        self.assertEqual(c_run["run"]["id"], c_run_id)
        self.assertEqual(c_run["ready"]["child"]["pid"], final["retry_identity"]["pid"])
        self.assertEqual(str(c_run["ready"]["child"]["start"]), str(final["retry_identity"]["start"]))
        self.assertEqual(c_run["ready"]["child"]["pid"], retry_fixture["startup"]["pid"])
        self.assertEqual(c_run["ready"]["child"]["start"], retry_fixture["startup"]["start"])
        self.assertTrue(retry_fixture["startup"]["stdin_isatty"])
        self.assertTrue(retry_fixture["startup"]["stdout_isatty"])
        self.assertEqual(c_run["run"]["origin_tab_id"], pre["launch_shell"]["tab_id"])
        self.assertEqual(c_run["ready"]["supervisor"], state_final["processes"]["S_C"]["identity"])
        self.assertTrue(state_final["processes"]["S_C"]["live"])
        self.assertTrue(state_final["processes"]["C_ORIG"]["live"])
        self.assertEqual(state_final["processes"]["C_ORIG"]["identity"], final["retry_identity"])
        self.assertEqual(state_final["processes"]["S_C"]["identity"], c_run["ready"]["supervisor"])
        self.assertTrue(state_final["processes"]["C_CLIENT"]["live"])
        self.assertEqual(state_final["processes"]["C_CLIENT"]["identity"], c_run["controller"]["process"])
        self.assertEqual(final["retry_proc"]["pid"], c_run["controller"]["process"]["pid"])
        self.assertEqual(final["retry_proc"]["start"], str(c_run["controller"]["process"]["start"]))
        self.assertNotEqual(final["retry_identity"]["pid"], pre["fixture_startup"]["pid"])
        self.assertNotEqual(c_run["ready"]["supervisor"]["pid"], state_busy_baseline["processes"]["S"]["identity"]["pid"])
        self.assertNotEqual(c_run["controller"]["process"]["pid"], state_busy_baseline["processes"]["C"]["identity"]["pid"])
        self.assertEqual(final["ready"]["process"], j_identity)
        self.assertEqual(final["ready"]["attempt_id"], attempt_A["attempt_id"])
        self.assertEqual(final["ready"]["source"], updated_source)
        self.assertEqual(final["helper_record"]["process"], j_identity)
        self.assertEqual(final["helper"]["helper"]["process"], j_identity)
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in final["selection"]], [j_identity])
        self.assertFalse(final["state"]["acquisition_exists"])
        self.assertEqual(final["state"]["start_lock"].get("held"), [])
        self.assertEqual(final["state"]["start_lock"].get("waiting"), [])
        self.assertEqual(final["state"]["counter"], busy_baseline["counter"] + 1)
        self.assertEqual(final["state"]["attempt_paths"], post_release["attempt_paths"])
        self.assertEqual(final["busy_attempt_hash"], busy_after["busy_attempt_hash"])
        archived_busy = cap / "state-archive" / "primary" / "helper-commands" / attempt_busy["attempt_id"] / "attempt.json"
        self.assertTrue(archived_busy.is_file(), archived_busy)
        self.assertEqual(sha256(archived_busy), busy_after["busy_attempt_hash"])
        self.assertEqual(load(archived_busy), attempt_busy)
        check_roundtrip(self, final["c_roundtrip"], final["retry_identity"], "retry-c")
        check_roundtrip(self, final["a_roundtrip"], {"pid": pre["fixture_startup"]["pid"],
                                                    "start": pre["fixture_startup"]["start"]}, "retry-a")
        check_roundtrip(self, final["final_a_roundtrip"], {"pid": pre["fixture_startup"]["pid"],
                                                        "start": pre["fixture_startup"]["start"]}, "final-a")
        check_preserved_state(self, state_final, state_busy_baseline, pre["origin"]["terminal_id"])
        for role in ("A", "S", "C", "K"):
            self.assertTrue(state_final["processes"][role]["live"], role)
            self.assertEqual(state_final["processes"][role]["identity"],
                             state_busy_baseline["processes"][role]["identity"])
        self.assertFalse(state_final["processes"]["H"]["live"])
        self.assertTrue(state_final["processes"]["J"]["live"])
        self.assertEqual(state_final["processes"]["J"]["identity"], j_identity)
        for role in ("supervisor", "original", "client"):
            self.assertTrue(final["processes"][role]["live"], role)
            self.assertEqual(final["processes"][role]["identity"],
                             pre["processes"][role]["identity"])
        self.assertEqual(final["processes"]["control_child"], pre["processes"]["control_child"])
        self.assertEqual(final["processes"]["controller_record"]["process"],
                         pre["processes"]["controller_record"]["process"])
        self.assertNotIn("result.json", state_final["run_files"])
        self.assertNotIn("retirement.json", state_final["run_files"])
        self.assertNotIn("withdrawn.json", state_final["run_files"])


if __name__ == "__main__":
    unittest.main()
