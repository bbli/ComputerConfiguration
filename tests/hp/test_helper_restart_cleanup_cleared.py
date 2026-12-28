"""HELPER-RESTART-CLEANUP-CLEARED: later retry after independent completion."""
from __future__ import annotations

import hashlib
import json
import os
import unittest
from pathlib import Path


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def source_hash(root: Path) -> dict:
    launcher = (root / ".local" / "bin" / "hp").resolve()
    library = root / ".local" / "share" / "hp" / "hp_lib"
    digest = hashlib.sha256()
    for path in [launcher, *sorted(library.glob("*.py"))]:
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return {"launcher": str(launcher), "sha256": digest.hexdigest()}


def result_of(raw):
    payload = json.loads(raw) if isinstance(raw, str) else raw
    return payload.get("result", payload)


class TestHelperRestartCleanupCleared(unittest.TestCase):
    def test_helper_restart_cleanup_cleared(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (load(Path(map_path))["HELPER-RESTART-CLEANUP-CLEARED"] if map_path else
                         os.environ.get("HP_HELPER_RESTART_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR"))
        self.assertTrue(capture_value, "capture binding required")
        capture = Path(capture_value)
        self.assertTrue(capture.is_absolute() and capture.is_dir())
        root_capture = capture.parent.parent

        status = load(capture / "driver-status.json")
        self.assertTrue(status.get("ok"), status)
        self.assertIsNone(status.get("error"))
        self.assertTrue(status.get("cleanup_ok"), status.get("cleanup"))
        self.assertIsNone(status.get("cleanup_exception"))
        scenario = load(capture / "scenario.json")
        self.assertTrue(scenario.get("ok"), scenario)
        primary_pre = load(capture / "primary-pre.json")
        a_pending = load(capture / "a-stop-pending.json")
        b_pending = load(capture / "b-remove-pending.json")
        g_exit = load(capture / "g-natural-exit.json")
        a0 = load(capture / "prior-refusal.json")
        completed = load(capture / "completed-pre-retry.json")
        a1 = load(capture / "retry.json")
        post = load(capture / "post-window.json")
        retry_proxy = load(capture / "retry-proxy-state.json")
        watcher = load(capture / "watcher.json")
        roles = primary_pre["roles"]
        h_identity = {"pid": primary_pre["helper"]["helper"]["process"]["pid"],
                      "start": primary_pre["helper"]["helper"]["process"]["start"]}
        self.assertEqual(scenario["h_identity"], h_identity)
        self.assertEqual(primary_pre["helper_record"]["process"], h_identity)

        # Stage 1: effective candidate, selected server, exact old H, active F.
        primary_source = scenario["deployments"]["primary_source"]
        repo_source = scenario["deployments"]["repo_source"]
        self.assertEqual(primary_source["sha256"], repo_source["sha256"])
        self.assertTrue(scenario["deployments"]["deployment_matches_repo"])
        self.assertEqual(source_hash(capture / "primary" / "deployment-primary"), primary_source)
        self.assertTrue((capture / "primary" / "deployment-primary" / ".local" / "share" / "hp" / "hp_lib" / "helper.py").is_file())
        self.assertTrue(primary_pre["session"]["name"].startswith("hp-verify-"))
        self.assertEqual(primary_pre["state_root_stat"]["mode"], "0o700")
        self.assertEqual(primary_pre["state_root_stat"]["uid"], os.getuid())
        h_info = primary_pre["helper"]
        self.assertTrue(h_info["helper_live"])
        self.assertEqual(h_info["helper"]["process"], h_identity)
        self.assertEqual(h_info["helper"]["socket"], primary_pre["proxy"]["socket"])
        self.assertEqual([x["pid"] for x in h_info["lifetime_lock"]["held"]], [h_identity["pid"]])
        self.assertEqual(h_info["lifetime_lock"]["waiting"], [])
        self.assertTrue(h_info["fd_has_lock"])
        self.assertTrue(primary_pre["proxy"]["live_process"]["live"])
        self.assertEqual(primary_pre["helper_ready"]["process"], h_identity)
        self.assertEqual(primary_pre["helper_ready"]["source"], primary_source)
        self.assertTrue(primary_pre["helper_ready"]["subscription_acknowledged"])
        self.assertTrue(primary_pre["helper_ready"]["initial_pass_completed"])

        # Source manifest and deployed-copy binding must remain stable across the attempt.
        source_pre = root_capture / "source-pre.json"
        source_post = root_capture / "source-post.json"
        self.assertTrue(source_pre.is_file())
        self.assertEqual(source_pre.read_bytes(), source_post.read_bytes())
        binding = capture / "deployment-binding-primary.json"
        if not binding.exists():
            binding = root_capture / "deployment-binding-primary.json"
        self.assertTrue(binding.is_file())
        bind = load(binding)
        self.assertTrue(bind["matches"], bind)
        self.assertEqual(bind["current"], bind["deployed"])

        # Stage 2: A stop-pending and B remove-pending are genuine held states.
        self.assertEqual(a_pending["native_close"]["status"], 0)
        a_run_id = roles["A"]["run_id"]
        self.assertEqual(a_pending["stage"]["retirement"]["run_id"], a_run_id)
        self.assertEqual(a_pending["stage"]["retirement"]["evidence"]["classification"], "closed")
        self.assertEqual(a_pending["stage"]["retirement"]["evidence"]["origin_tab_id"],
                         roles["A"]["origin"]["tab_id"])
        a_status = a_pending["stage"]["status"]
        self.assertEqual(a_status["run_id"], a_run_id)
        self.assertEqual(a_status["stage"], "stop")
        self.assertIs(a_status["complete"], False)
        self.assertTrue(a_status["reason"])
        self.assertIsNone(a_pending["stage"]["stop_result"])
        self.assertEqual(a_pending["pause"]["process"]["state"], "T")
        a_snap = a_pending["snapshot"]["processes"]
        self.assertTrue(a_snap["original"]["live"])
        self.assertTrue(a_snap["supervisor"]["live"])
        self.assertEqual(a_snap["supervisor"]["state"], "T")

        self.assertEqual(b_pending["native_close"]["status"], 0)
        b_run = roles["B"]
        self.assertEqual(b_pending["retirement"]["run_id"], b_run["run_id"])
        self.assertEqual(b_pending["stop_result"]["run_id"], b_run["run_id"])
        self.assertTrue(b_pending["stop_result"]["complete"])
        self.assertTrue(b_pending["stop_result"]["original_reaped"])
        b_status = b_pending["observation"]["status"]
        self.assertEqual(b_status["run_id"], b_run["run_id"])
        self.assertEqual(b_status["stage"], "remove")
        self.assertIs(b_status["complete"], False)
        b_hold = b_pending["observation"]["hold"]["hold"]
        self.assertEqual(b_hold["status"], "holding")
        self.assertEqual(b_hold["pane_id"], b_run["run"]["pane_id"])
        self.assertEqual(b_hold["request"]["method"], "pane.close")
        self.assertEqual(b_hold["request"]["params"]["pane_id"], b_run["run"]["pane_id"])
        self.assertIs(b_hold["forwarded_to_real_server"], False)
        self.assertIsNone(b_pending["snapshot"]["processes"]["original"])
        self.assertTrue(b_pending["snapshot"]["processes"]["supervisor"]["live"])

        # Natural result-only G and active F clean-Neovim client.
        self.assertTrue(g_exit["result"]["drained"])
        self.assertIsNone(g_exit["result"]["signal"])
        self.assertEqual(g_exit["result"]["code"], 0)
        self.assertEqual(g_exit["result"]["run_id"], roles["G"]["run_id"])
        self.assertIn("result.json", g_exit["files"])
        self.assertFalse(g_exit["retirement_exists"])
        self.assertFalse(g_exit["stop_exists"])
        self.assertIsNone(g_exit["controller"])
        for forbidden in ("retirement.json", "retirement-status.json", "stop.json", "withdrawn.json"):
            self.assertNotIn(forbidden, g_exit["files"])
        g_snap = g_exit["snapshot"]
        self.assertIsNone(g_snap["processes"]["original"])
        # The attached G client may still be finishing local cleanup at this
        # early snapshot; later pre-retry/retry/post-window snapshots require
        # all G processes absent while its result-only files remain unchanged.
        f_meta = roles["F"]
        f_nvim = scenario["roles"]["F"]["nvim_callback"]
        self.assertIsNotNone(f_nvim)
        self.assertIn("t", str(f_nvim["mode"]))
        self.assertTrue(f_nvim["nvim_pid"] and f_nvim["job_pid"])
        f_before = primary_pre["f_before_roundtrip"]
        self.assertEqual(f_before["received"]["nonce"], f_before["nonce"])
        self.assertEqual(f_before["received"]["response"], f_before["expected"])
        self.assertTrue(f_before["rendered"]["found"])
        self.assertIn(f_before["expected"], f_before["rendered"]["text_tail"])
        self.assertEqual(f_before["received"]["pid"], f_meta["fixture_startup"]["pid"])
        self.assertEqual(f_before["received"]["start"], f_meta["fixture_startup"]["start"])

        # Stage 3: prior refusal is prompt, truthful and isolated; no helper action.
        self.assertEqual(a0["status_raw"], "1")
        self.assertEqual(a0["stdout"], "")
        self.assertIn("helper restart refused: origin cleanup pending", a0["stderr"])
        self.assertLess(a0["elapsed_ns"], 30_000_000_000)
        attempt0 = a0["attempt"]
        self.assertIsNotNone(attempt0)
        a0_path = a0["attempt_path"]
        self.assertTrue(a0_path)
        self.assertEqual(attempt0["process"], a0["pid_identity"])
        self.assertEqual(attempt0["kind"], "restart")
        self.assertEqual(attempt0["status"], "failed")
        self.assertEqual(attempt0["stage"], "cleanup-pending")
        self.assertIn("helper restart refused: origin cleanup pending", attempt0["reason"])
        self.assertIsNone(attempt0["old"])
        self.assertIsNone(attempt0["new"])
        stages0 = [item["stage"] for item in attempt0["transitions"]]
        self.assertIn("cleanup-check", stages0)
        self.assertIn("cleanup-pending", stages0)
        for forbidden in ("verify", "stop-requested", "stop-escalation", "start",
                          "readiness", "complete"):
            self.assertNotIn(forbidden, stages0)
        self.assertEqual(a0["attempt_paths_before"], [])
        self.assertEqual(a0["new_attempt_paths"], [a0_path])
        self.assertEqual(a0["attempt_paths_immediate"], [a0_path])
        proxy_socket = primary_pre["proxy"]["socket"]
        proxy_info = primary_pre["proxy"]["socket_identity"]
        store_identity = f"{os.path.realpath(proxy_socket)}:{proxy_info['dev']}:{proxy_info['ino']}"
        self.assertEqual(attempt0["server"], store_identity)
        self.assertEqual(attempt0["source"], primary_source)
        blockers = attempt0.get("blockers")
        self.assertIsInstance(blockers, list)
        self.assertEqual(len(blockers), 2)
        by_run = {item["run_id"]: item for item in blockers}
        self.assertEqual(set(by_run), {roles["A"]["run_id"], roles["B"]["run_id"]})
        for excluded in ("F", "G"):
            self.assertNotIn(roles[excluded]["run_id"], by_run)
        a_block = by_run[roles["A"]["run_id"]]
        self.assertEqual(a_block["name"], roles["A"]["run"]["name"])
        self.assertEqual(a_block["stage"], "stop")
        self.assertEqual(a_block["reason"], a_status["reason"])
        self.assertEqual(a_block["resources"], a_status["resources"])
        self.assertEqual(a_block["path"], str(Path(roles["A"]["run_path"]) / "retirement-status.json"))
        b_block = by_run[roles["B"]["run_id"]]
        self.assertEqual(b_block["name"], roles["B"]["run"]["name"])
        self.assertEqual(b_block["stage"], "remove")
        self.assertEqual(b_block["reason"], "retirement completion not established")
        self.assertEqual(b_block["resources"], b_status["resources"])
        self.assertEqual(b_block["path"], str(Path(roles["B"]["run_path"]) / "retirement-status.json"))
        for blocker in blockers:
            self.assertIn(blocker["name"], a0["stderr"])
            self.assertIn(blocker["run_id"], a0["stderr"])
            self.assertIn(blocker["stage"], a0["stderr"])
            self.assertIn(blocker["reason"], a0["stderr"])
            self.assertIn(blocker["path"], a0["stderr"])
        self.assertFalse(a0["secret_present_in_attempt"])
        self.assertNotIn(a0["secret_sentinel"], json.dumps(attempt0, sort_keys=True))
        self.assertNotIn("HP-RSP-", json.dumps(attempt0, sort_keys=True))
        self.assertNotIn("traceback", attempt0)
        stat0 = a0["attempt_stat"]
        self.assertEqual(stat0["file_mode"], "0o600")
        self.assertEqual(stat0["dir_mode"], "0o700")
        self.assertEqual(stat0["commands_mode"], "0o700")
        self.assertEqual(stat0["uid"], os.getuid())
        for key, path in attempt0["paths"].items():
            self.assertTrue(Path(path).is_absolute(), key)
            self.assertIn(key, a0["diag_paths"])
            self.assertEqual(a0["diag_paths"][key]["path"], path)
        h0 = a0["helper_immediate"]
        self.assertTrue(h0["helper_live"])
        self.assertEqual(h0["helper"]["process"], h_identity)
        self.assertEqual(h0["helper"]["socket"], proxy_socket)
        self.assertEqual([x["pid"] for x in h0["lifetime_lock"]["held"]], [h_identity["pid"]])
        self.assertEqual(h0["lifetime_lock"]["waiting"], [])
        self.assertTrue(h0["fd_has_lock"])
        self.assertEqual(a0["helper_record_immediate"]["process"], h_identity)
        self.assertEqual(a0["helper_ready_immediate"]["process"], h_identity)
        self.assertIsNone(a0["helper_acquisition_immediate"])
        self.assertFalse(a0["helper_acquisition_exists_immediate"])
        self.assertEqual([x["pid"] for x in a0["selected_helpers_immediate"]], [h_identity["pid"]])
        self.assertEqual(a0["a_paused_immediate"]["state"], "T")
        self.assertIsNotNone(a0["b_proxy_hold_immediate"])
        self.assertEqual(a0["b_proxy_hold_immediate"]["hold"]["status"], "holding")
        self.assertFalse(a0["b_release_exists_immediate"])
        self.assertEqual(a0["counter_immediate"], primary_pre["counter"])
        self.assertEqual(a0["g_natural_file_sha_immediate"], scenario["g_result_sha256"])
        self.assertTrue(a0["g_natural_file_exists_immediate"])
        a0_snapshot = a0["a0_snapshot"]
        self.assertIsNotNone(a0_snapshot)
        self.assertEqual(a0_snapshot["sha256"], a0["attempt_sha256"])

        # Stage 4: independent H completes A/B cleanup before any explicit retry.
        self.assertEqual(completed["release"]["A"]["released"], True)
        completion = completed["completion"]
        for role in ("A", "B"):
            rec = completion["records"][role]
            self.assertEqual(rec["status"]["run_id"], roles[role]["run_id"])
            self.assertEqual(rec["status"]["stage"], "complete")
            self.assertIs(rec["status"]["complete"], True)
            self.assertEqual(rec["intent"]["run_id"], roles[role]["run_id"])
            self.assertEqual(rec["stop_result"]["run_id"], roles[role]["run_id"])
            self.assertTrue(rec["stop_result"]["complete"])
            self.assertTrue(rec["stop_result"]["original_reaped"])
            self.assertIn("retirement.json", rec["files"])
            self.assertIn("retirement-status.json", rec["files"])
            self.assertIn("stop-result.json", rec["files"])
            self.assertFalse(rec["original_process"] and rec["original_process"]["live"], role)
            self.assertFalse(rec["supervisor_process"] and rec["supervisor_process"]["live"], role)
        completion_top = (completion["topology"].get("snapshot") or {})
        panes = completion_top.get("panes") or []
        tabs = completion_top.get("tabs") or []
        for role in ("A", "B"):
            run = roles[role]["run"]
            for key in ("pane_id", "terminal_id"):
                self.assertFalse(any(p.get(key) == run.get(key) for p in panes), (role, key))
            self.assertFalse(any(t.get("tab_id") == run.get("tab_id") for t in tabs), role)
        completed_helper = completed["helper"]
        self.assertTrue(completed_helper["helper_live"])
        self.assertEqual(completed_helper["helper"]["process"], h_identity)
        self.assertEqual(completed_helper["helper"]["socket"], proxy_socket)
        self.assertEqual([x["pid"] for x in completed_helper["lifetime_lock"]["held"]], [h_identity["pid"]])
        self.assertEqual(completed_helper["lifetime_lock"]["waiting"], [])
        self.assertTrue(completed_helper["fd_has_lock"])
        self.assertEqual(completed["helper_record"]["process"], h_identity)
        self.assertEqual(completed["helper_ready"]["process"], h_identity)
        self.assertEqual([x["pid"] for x in completed["selected_helpers"]], [h_identity["pid"]])
        self.assertEqual(completed["attempt_paths"], [a0_path])
        self.assertTrue(completed["fresh_reconcile_observed"]["ok"])
        f_pre = completed["roles_snapshot"]["roles"]["F"]
        f_pre_snapshot = completed["f_before_snapshot"]
        self.assertEqual(f_pre["ready"], f_pre_snapshot["ready"])
        self.assertEqual(f_pre["controller"], f_pre_snapshot["controller"])
        for proc in ("original", "supervisor", "client"):
            self.assertTrue(f_pre["processes"][proc]["live"], proc)
            self.assertEqual(f_pre["processes"][proc]["start"],
                             f_pre_snapshot["processes"][proc]["start"], proc)
        self.assertEqual(f_pre["files"], f_pre_snapshot["files"])
        # Completed A/B retain retirement/stop records; no unrelated result/withdrawal.
        for role in ("A", "B"):
            for expected in ("retirement.json", "retirement-status.json", "stop-result.json"):
                self.assertIn(expected, completed["roles_snapshot"]["roles"][role]["files"])
        self.assertEqual(completed["g_result"]["sha256"], scenario["g_result_sha256"])
        g_pre = completed["roles_snapshot"]["roles"]["G"]
        self.assertEqual(g_pre["files"], g_exit["files"])
        self.assertEqual(g_pre["run_files"], {"result.json": completed["g_result"]})
        self.assertEqual(g_pre["processes"], {"original": None, "supervisor": None, "client": None})
        for forbidden in ("retirement.json", "retirement-status.json", "stop.json"):
            self.assertNotIn(forbidden, g_pre["files"])

        # Stage 5: distinct retry succeeds and replaces only H with J.
        cmd1 = a1["command"]
        self.assertEqual(cmd1["status_raw"], "0")
        self.assertEqual(cmd1["stderr"], "")
        self.assertIn("hp: helper restart complete", cmd1["stdout"])
        self.assertEqual(cmd1["attempt_paths_before"], [a0_path])
        a1_path = cmd1["attempt_path"]
        self.assertIsNotNone(a1_path)
        self.assertEqual(set(a1["attempt_paths"]), {a0_path, a1_path})
        self.assertEqual(len(a1["attempt_paths"]), 2)
        self.assertEqual(cmd1["new_attempt_paths"], [a1_path])
        attempt1 = cmd1["attempt"]
        self.assertEqual(attempt1["process"], cmd1["pid_identity"])
        self.assertNotEqual(a1_path, a0_path)
        self.assertEqual(attempt1["kind"], "restart")
        self.assertEqual(attempt1["status"], "success")
        self.assertEqual(attempt1["stage"], "complete")
        self.assertIsNone(attempt1["reason"])
        self.assertEqual(attempt1["server"], store_identity)
        self.assertEqual(attempt1["source"], primary_source)
        self.assertNotIn("blockers", attempt1)
        stages1 = [item["stage"] for item in attempt1["transitions"]]
        for stage_name in ("verify", "old-absent", "start", "ready", "complete"):
            self.assertIn(stage_name, stages1)
        self.assertLess(stages1.index("old-absent"), stages1.index("start"))
        self.assertLess(stages1.index("start"), stages1.index("ready"))
        self.assertLess(stages1.index("ready"), stages1.index("complete"))
        self.assertEqual(attempt1["old"]["process"], h_identity)
        self.assertEqual(attempt1["old"]["disposition"], "absent")
        j_identity = attempt1["new"]["process"]
        self.assertEqual(attempt1["new"]["disposition"], "live")
        self.assertNotEqual(j_identity, h_identity)
        self.assertIsNotNone(j_identity)
        retry_helper = a1["helper"]
        self.assertTrue(retry_helper["helper_live"])
        self.assertEqual(retry_helper["helper"]["process"], j_identity)
        self.assertEqual(retry_helper["helper"]["socket"], proxy_socket)
        self.assertEqual(retry_helper["process"]["pid"], j_identity["pid"])
        self.assertEqual(str(retry_helper["process"]["start"]), str(j_identity["start"]))
        self.assertEqual([x["pid"] for x in retry_helper["lifetime_lock"]["held"]], [j_identity["pid"]])
        self.assertEqual(retry_helper["lifetime_lock"]["waiting"], [])
        self.assertTrue(retry_helper["fd_has_lock"])
        self.assertEqual(a1["helper_record"]["process"], j_identity)
        self.assertEqual(a1["helper_record"]["attempt_id"], attempt1["attempt_id"])
        self.assertEqual(a1["helper_ready"]["process"], j_identity)
        self.assertEqual(a1["helper_ready"]["attempt_id"], attempt1["attempt_id"])
        self.assertEqual(a1["helper_ready"]["server"], store_identity)
        self.assertEqual(a1["helper_ready"]["source"], primary_source)
        self.assertTrue(a1["helper_ready"]["subscription_acknowledged"])
        self.assertTrue(a1["helper_ready"]["initial_pass_completed"])
        self.assertEqual([x["pid"] for x in a1["selected_helpers"]], [j_identity["pid"]])
        self.assertIsNone(a1["helper_acquisition"])
        self.assertFalse(a1["helper_acquisition_exists"])
        self.assertTrue(a1["helper_ready_stat"]["exists"])
        # Real subscription acknowledgment and initial read from exact J.
        self.assertEqual(retry_proxy["errors"], [])
        ack = retry_proxy.get("subscription_acknowledged")
        self.assertIsNotNone(ack)
        self.assertEqual(ack["peer"]["identity"], j_identity)
        self.assertEqual(ack["response"]["result"]["type"], "subscription_started")
        self.assertEqual(result_of(ack["response"]).get("type"), "subscription_started")
        ack_time_ns = ack["time_ns"]
        ready_time_ns = int(float(a1["helper_ready"]["initial_pass_completed"]) * 1_000_000_000)
        ready_ack_ns = int(float(a1["helper_ready"]["subscription_acknowledged"]) * 1_000_000_000)
        self.assertGreaterEqual(ready_ack_ns, ack_time_ns - 10_000_000)
        self.assertLessEqual(ready_ack_ns, ready_time_ns)
        self.assertGreaterEqual(ready_time_ns, ready_ack_ns)
        initial_methods = {"pane.list", "tab.list", "pane.get", "pane.process_info", "layout.export"}
        initial_reads = [
            r for r in retry_proxy.get("responses", [])
            if r.get("request_method") in initial_methods
            and r.get("success") is True
            and (r.get("peer") or {}).get("identity") == j_identity
            and r.get("time_ns", 0) >= ack_time_ns
            and r.get("time_ns", 0) <= ready_time_ns + 50_000_000
        ]
        self.assertTrue(initial_reads, retry_proxy.get("responses", [])[-10:])
        self.assertTrue(any(r.get("response_bytes", 0) > 0 for r in initial_reads))
        # Protected A/B records retained unchanged; no new work.
        self.assertEqual(a1["a_files"], completed["a_files"])
        self.assertEqual(a1["b_files"], completed["b_files"])
        self.assertEqual(a1["g_result"]["sha256"], scenario["g_result_sha256"])
        self.assertEqual(a1["counter"], primary_pre["counter"])
        # Stage 6: prior failed diagnostic unchanged, private, truthful, sentinel-free.
        self.assertEqual(a1["a0_after"]["sha256"], a0["a0_snapshot"]["sha256"])
        self.assertEqual(a1["a0_after"]["text"], a0["a0_snapshot"]["text"])
        self.assertFalse(a1["a0_after"]["exists"] and a1["a0_after"]["sha256"] != a0["attempt_sha256"])
        self.assertFalse(cmd1["secret_present_in_attempt"])
        self.assertNotIn(cmd1["secret_sentinel"], json.dumps(attempt1, sort_keys=True))
        self.assertNotIn("HP-RSP-", json.dumps(attempt1, sort_keys=True))
        self.assertNotIn("traceback", attempt1)
        stat1 = cmd1["attempt_stat"]
        self.assertEqual(stat1["file_mode"], "0o600")
        self.assertEqual(stat1["dir_mode"], "0o700")
        self.assertEqual(stat1["commands_mode"], "0o700")
        self.assertEqual(stat1["uid"], os.getuid())
        for key, path in attempt1["paths"].items():
            self.assertTrue(Path(path).is_absolute(), key)
            self.assertIn(key, cmd1["diag_paths"])
            self.assertEqual(cmd1["diag_paths"][key]["path"], path)
        # Stage 7: F exact client/agent preserved and interactive; G untouched.
        f_after = a1["f_after_roundtrip"]
        self.assertEqual(f_after["received"]["nonce"], f_after["nonce"])
        self.assertEqual(f_after["received"]["response"], f_after["expected"])
        self.assertTrue(f_after["rendered"]["found"])
        self.assertIn(f_after["expected"], f_after["rendered"]["text_tail"])
        self.assertEqual(f_after["received"]["pid"], f_meta["fixture_startup"]["pid"])
        self.assertEqual(f_after["received"]["start"], f_meta["fixture_startup"]["start"])
        f_post = a1["roles_snapshot"]["roles"]["F"]
        self.assertEqual(f_post["ready"], f_pre["ready"])
        self.assertEqual(f_post["controller"], f_pre["controller"])
        for proc in ("original", "supervisor", "client"):
            self.assertTrue(f_post["processes"][proc]["live"], proc)
            self.assertEqual(f_post["processes"][proc]["start"],
                             f_pre["processes"][proc]["start"], proc)
        self.assertEqual(f_post["files"], f_pre["files"])
        g_post = a1["roles_snapshot"]["roles"]["G"]
        self.assertEqual(g_post["files"], g_pre["files"])
        self.assertEqual(g_post["run_files"], g_pre["run_files"])
        self.assertEqual(g_post["processes"], g_pre["processes"])
        for forbidden in ("retirement.json", "retirement-status.json", "stop.json"):
            self.assertNotIn(forbidden, g_post["files"])
        # Public snapshot still contains F's resources; G is result-only with its
        # normal client cleanup completed before the retry.
        snap_post = a1["topology"]["snapshot"]
        f_run = roles["F"]["run"]
        self.assertTrue(any(p.get("pane_id") == f_run["pane_id"] for p in snap_post.get("panes", [])))
        g_run = roles["G"]["run"]
        self.assertFalse(any(p.get("pane_id") == g_run["pane_id"] for p in snap_post.get("panes", [])))
        # Bounded post-return settled window.
        self.assertEqual(set(post["attempt_paths"]), {a0_path, a1_path})
        self.assertEqual(len(post["attempt_paths"]), 2)
        self.assertEqual([x["pid"] for x in post["selected_helpers"]], [j_identity["pid"]])
        self.assertIsNone(post["helper_acquisition"])
        self.assertFalse(post["helper_acquisition_exists"])
        self.assertTrue(post["helper"]["helper_live"])
        self.assertEqual(post["helper"]["helper"]["process"], j_identity)
        self.assertEqual([x["pid"] for x in post["helper"]["lifetime_lock"]["held"]], [j_identity["pid"]])
        self.assertEqual(post["helper"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(post["helper"]["fd_has_lock"])
        self.assertTrue(post["fresh_reconcile_observed"]["ok"])
        self.assertGreaterEqual(post["reconcile_status"]["time"], cmd1["end_ns"] / 1_000_000_000)
        self.assertEqual(post["counter"], primary_pre["counter"])
        self.assertEqual(post["a0"]["sha256"], a0["a0_snapshot"]["sha256"])
        self.assertEqual(post["a_files"], completed["a_files"])
        self.assertEqual(post["b_files"], completed["b_files"])
        self.assertEqual(post["g_result"]["sha256"], scenario["g_result_sha256"])
        for role in ("A", "B"):
            self.assertEqual(post["roles_snapshot"]["roles"][role]["files"],
                             completed["roles_snapshot"]["roles"][role]["files"])
        self.assertEqual(post["roles_snapshot"]["roles"]["F"]["controller"], f_pre["controller"])
        self.assertEqual(post["roles_snapshot"]["roles"]["F"]["ready"], f_pre["ready"])
        self.assertEqual(post["roles_snapshot"]["roles"]["G"]["files"], g_pre["files"])
        self.assertEqual(post["roles_snapshot"]["roles"]["G"]["run_files"], g_pre["run_files"])
        self.assertEqual(post["roles_snapshot"]["roles"]["G"]["processes"], g_pre["processes"])
        # Watcher records H-only before retry and J-only after, no overlap.
        self.assertTrue(any(rec.get("h_live") and rec.get("j") is None for rec in watcher))
        self.assertTrue(any((not rec.get("h_live")) and rec.get("j") and
                            rec["j"].get("pid") == j_identity["pid"] for rec in watcher))
        self.assertFalse(any(rec.get("h_live") and rec.get("j") for rec in watcher))


if __name__ == "__main__":
    unittest.main()
