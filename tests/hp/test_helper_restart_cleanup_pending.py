"""HELPER-RESTART-CLEANUP-PENDING: refusal while prior explicit cleanup is pending."""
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


class TestHelperRestartCleanupPending(unittest.TestCase):
    def test_helper_restart_cleanup_pending(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (load(Path(map_path))["HELPER-RESTART-CLEANUP-PENDING"] if map_path else
                         os.environ.get("HP_HELPER_RESTART_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR"))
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
        primary_pre = load(capture / "primary-pre.json")
        c_complete = load(capture / "c-complete.json")
        a_pending = load(capture / "a-stop-pending.json")
        d_pending = load(capture / "d-stop-pending.json")
        b_pending = load(capture / "b-remove-pending.json")
        d_missing = load(capture / "d-status-missing.json")
        g_exit = load(capture / "g-natural-exit.json")
        p1 = load(capture / "p1.json")
        p1_window = load(capture / "p1-post-window.json")
        e_malformed = load(capture / "e-status-malformed.json")
        p2 = load(capture / "p2.json")
        p2_window = load(capture / "p2-post-window.json")
        secondary_pre = load(capture / "secondary-pre.json")
        watcher = load(capture / "watcher.json")
        roles = primary_pre["roles"]
        h_identity = {"pid": primary_pre["helper"]["helper"]["process"]["pid"],
                      "start": primary_pre["helper"]["helper"]["process"]["start"]}
        self.assertEqual(scenario["h_identity"], h_identity)
        self.assertEqual(primary_pre["helper_record"]["process"], h_identity)

        # Stage 1: effective candidate, S1 managed context, independent S2 and clean-Neovim F.
        primary_source = scenario["deployments"]["primary_source"]
        repo_source = scenario["deployments"]["repo_source"]
        self.assertEqual(primary_source["sha256"], repo_source["sha256"])
        self.assertTrue(scenario["deployments"]["deployment_matches_repo"])
        self.assertEqual(source_hash(capture / "primary" / "deployment-primary"), primary_source)
        self.assertEqual(source_hash(capture / "secondary" / "deployment-secondary"),
                         scenario["deployments"]["secondary_source"])
        self.assertNotIn("(helper.py absent)", json.dumps(primary_source))
        self.assertTrue(primary_pre["session"]["name"].startswith("hp-verify-"))
        self.assertNotEqual(primary_pre["session"]["name"], secondary_pre["session"]["name"])
        self.assertNotEqual(primary_pre["real_socket_identity"]["ino"], secondary_pre["socket_identity"]["ino"])
        self.assertTrue(primary_pre["proxy"]["live_process"]["live"])
        self.assertEqual(primary_pre["proxy"]["process"]["pid"], primary_pre["proxy"]["live_process"]["pid"])
        self.assertEqual(primary_pre["state_root_stat"]["mode"], "0o700")
        self.assertEqual(primary_pre["state_root_stat"]["uid"], os.getuid())
        h_info = primary_pre["helper"]
        self.assertTrue(h_info["helper_live"])
        self.assertEqual(h_info["helper"]["process"], h_identity)
        self.assertEqual(h_info["helper"]["socket"], primary_pre["proxy"]["socket"])
        self.assertEqual([x["pid"] for x in h_info["lifetime_lock"]["held"]], [h_identity["pid"]])
        self.assertEqual(h_info["lifetime_lock"]["waiting"], [])
        self.assertTrue(h_info["fd_has_lock"])
        self.assertEqual(primary_pre["helper_ready"]["process"], h_identity)
        self.assertEqual(primary_pre["helper_ready"]["source"], primary_source)
        self.assertTrue(primary_pre["helper_ready"]["subscription_acknowledged"])
        self.assertTrue(primary_pre["helper_ready"]["initial_pass_completed"])
        f_meta = roles["F"]
        f_nvim = scenario["roles"]["F"]["nvim_callback"]
        self.assertIsNotNone(f_nvim)
        self.assertIn("t", str(f_nvim["mode"]))
        self.assertTrue(f_nvim["nvim_pid"])
        self.assertTrue(f_nvim["job_pid"])
        (capture / "primary" / "nvim-term-enter.selected.json").read_text()
        f_before = primary_pre["f_before_roundtrip"]
        self.assertEqual(f_before["received"]["nonce"], f_before["nonce"])
        self.assertEqual(f_before["received"]["response"], f_before["expected"])
        self.assertTrue(f_before["rendered"]["found"])
        self.assertIn(f_before["expected"], f_before["rendered"]["text_tail"])
        self.assertEqual(f_before["received"]["pid"], f_meta["fixture_startup"]["pid"])
        self.assertEqual(f_before["received"]["start"], f_meta["fixture_startup"]["start"])
        # S2 is a genuinely independent running server/helper/runtime.
        self.assertTrue(secondary_pre["session"]["name"].startswith("hp-verify-"))
        self.assertTrue(secondary_pre["helper"]["helper_live"])
        h2 = secondary_pre["helper"]["helper"]["process"]
        self.assertEqual(secondary_pre["helper"]["lifetime_lock"]["held"][0]["pid"], h2["pid"])
        self.assertEqual(secondary_pre["helper"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(secondary_pre["helper"]["fd_has_lock"])
        self.assertEqual(secondary_pre["helper_argv"][2:5][0], "_helper")
        for role in ("helper", "supervisor", "original", "client"):
            self.assertTrue(secondary_pre["processes"][role]["live"], role)
        for forbidden in ("retirement.json", "retirement-status.json", "stop.json", "result.json"):
            self.assertNotIn(forbidden, secondary_pre["processes"]["run_files"])

        # Stage 2: genuine prior retirement states A(stop), B(remove), C(complete),
        # D(missing under a hold), plus active F and result-only G.
        self.assertEqual(c_complete["native_close"]["status"], 0)
        self.assertEqual(c_complete["complete"]["retirement"]["run_id"], roles["C"]["run_id"])
        self.assertEqual(c_complete["complete"]["status"]["run_id"], roles["C"]["run_id"])
        self.assertEqual(c_complete["complete"]["status"]["stage"], "complete")
        self.assertTrue(c_complete["complete"]["status"]["complete"])
        self.assertTrue(c_complete["complete"]["stop_result"]["complete"])
        self.assertTrue(c_complete["complete"]["stop_result"]["original_reaped"])
        self.assertIn("retirement.json", c_complete["files"])
        self.assertIn("retirement-status.json", c_complete["files"])
        for key in ("C_original", "C_supervisor"):
            self.assertFalse(c_complete["state"]["processes"][key]["live"], key)

        for role, pending, record in (("A", a_pending, a_pending), ("D", d_pending, d_pending)):
            run_id = roles[role]["run_id"]
            self.assertEqual(pending["native_close"]["status"], 0)
            self.assertEqual(pending["stage"]["retirement"]["run_id"], run_id)
            self.assertEqual(pending["stage"]["retirement"]["evidence"]["classification"], "closed")
            self.assertEqual(pending["stage"]["retirement"]["evidence"]["origin_tab_id"],
                             roles[role]["origin"]["tab_id"])
            self.assertEqual(pending["stage"]["status"]["run_id"], run_id)
            self.assertEqual(pending["stage"]["status"]["stage"], "stop")
            self.assertIs(pending["stage"]["status"]["complete"], False)
            self.assertTrue(pending["stage"]["status"]["reason"])
            self.assertIsNone(pending["stage"]["stop_result"])
            pause = pending["pause"]
            self.assertEqual(pause["supervisor"], roles[role]["ready"]["supervisor"])
            self.assertEqual(pause["process"]["state"], "T")
            snap = pending["snapshot"]["processes"]
            self.assertTrue(snap["original"]["live"])
            self.assertTrue(snap["supervisor"]["live"])
            self.assertEqual(snap["supervisor"]["state"], "T")
            self.assertTrue(record["stage"]["status"]["reason"])

        b_run = roles["B"]
        self.assertEqual(b_pending["native_close"]["status"], 0)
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
        self.assertEqual(b_hold["method"], "pane.close")
        self.assertEqual(b_hold["request"]["method"], "pane.close")
        self.assertEqual(b_hold["request"]["params"]["pane_id"], b_run["run"]["pane_id"])
        self.assertIs(b_hold["forwarded_to_real_server"], False)
        self.assertIsNone(b_pending["snapshot"]["processes"]["original"])
        self.assertTrue(b_pending["snapshot"]["processes"]["supervisor"]["live"])

        self.assertTrue(d_missing["backup"]["exists"])
        self.assertFalse(d_missing["exists_after_delete"])
        backup_status = json.loads(d_missing["backup"]["text"])
        self.assertEqual(backup_status["run_id"], roles["D"]["run_id"])
        self.assertEqual(backup_status["stage"], "stop")
        self.assertIs(backup_status["complete"], False)

        f_pre = primary_pre["snapshots"]["roles"]["F"]
        self.assertNotIn("retirement.json", f_pre["files"])
        self.assertNotIn("result.json", f_pre["files"])
        for proc in ("original", "supervisor", "client"):
            self.assertTrue(f_pre["processes"][proc]["live"], proc)
        self.assertTrue(f_pre["controller"])
        e_pre = primary_pre["snapshots"]["roles"]["E"]
        for forbidden in ("retirement.json", "retirement-status.json", "result.json", "stop.json"):
            self.assertNotIn(forbidden, e_pre["files"])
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

        # Stage 3: P1 prompt nonzero refusal before any helper handoff.
        self.assertEqual(p1["status_raw"], "1")
        self.assertEqual(p1["stdout"], "")
        self.assertIn("helper restart refused: origin cleanup pending", p1["stderr"])
        self.assertLess(p1["elapsed_ns"], 30_000_000_000)
        attempt = p1["attempt"]
        self.assertIsNotNone(attempt)
        self.assertEqual(attempt["process"], p1["pid_identity"])
        self.assertEqual(attempt["kind"], "restart")
        self.assertEqual(attempt["status"], "failed")
        self.assertEqual(attempt["stage"], "cleanup-pending")
        self.assertIn("helper restart refused: origin cleanup pending", attempt["reason"])
        self.assertIsNone(attempt["old"])
        self.assertIsNone(attempt["new"])
        stages = [item["stage"] for item in attempt["transitions"]]
        self.assertIn("cleanup-check", stages)
        self.assertIn("cleanup-pending", stages)
        for forbidden in ("verify", "stop-requested", "stop-escalation", "start",
                          "readiness", "complete"):
            self.assertNotIn(forbidden, stages)
        p1_fields = p1["attempt_paths_before"]
        self.assertEqual(p1_fields, [])
        self.assertEqual(p1["new_attempt_paths"], [p1["attempt_path"]])
        self.assertEqual(p1["attempt_paths_immediate"], [p1["attempt_path"]])
        proxy_socket = primary_pre["proxy"]["socket"]
        proxy_info = primary_pre["proxy"]["socket_identity"]
        store_identity = f"{os.path.realpath(proxy_socket)}:{proxy_info['dev']}:{proxy_info['ino']}"
        self.assertEqual(attempt["server"], store_identity)
        self.assertEqual(attempt["source"], primary_source)
        self.assertEqual(p1["d_status_exists_immediate"], False)
        self.assertIsNotNone(p1["b_proxy_hold_immediate"])
        self.assertEqual(p1["b_proxy_hold_immediate"]["hold"]["status"], "holding")
        self.assertFalse(p1["b_release_exists_immediate"])
        self.assertEqual(p1["a_paused_immediate"]["state"], "T")
        self.assertEqual(p1["d_paused_immediate"]["state"], "T")
        helper_imm = p1["helper_immediate"]
        self.assertTrue(helper_imm["helper_live"])
        self.assertEqual(helper_imm["helper"]["process"], h_identity)
        self.assertEqual(helper_imm["helper"]["socket"], proxy_socket)
        self.assertEqual([x["pid"] for x in helper_imm["lifetime_lock"]["held"]], [h_identity["pid"]])
        self.assertEqual(helper_imm["lifetime_lock"]["waiting"], [])
        self.assertTrue(helper_imm["fd_has_lock"])
        self.assertEqual(p1["helper_record_immediate"]["process"], h_identity)
        self.assertEqual(p1["helper_ready_immediate"]["process"], h_identity)
        self.assertEqual(p1["helper_ready_immediate"]["source"], primary_source)
        self.assertIsNone(p1["helper_acquisition_immediate"])
        self.assertFalse(p1["helper_acquisition_exists_immediate"])
        self.assertEqual([x["pid"] for x in p1["selected_helpers_immediate"]], [h_identity["pid"]])
        for role, pre_snap in primary_pre["snapshots"]["roles"].items():
            immediate = p1["snapshots_immediate"]["roles"][role]
            if role in ("F", "E", "G"):
                self.assertEqual(immediate["files"], pre_snap["files"], role)
            if role in ("A", "B", "D"):
                for fname, data in immediate["run_files"].items():
                    if role == "D" and fname == "retirement-status.json":
                        continue
                    self.assertIn(fname, pre_snap["run_files"], (role, fname))
                    self.assertEqual(data["sha256"], pre_snap["run_files"][fname]["sha256"],
                                     (role, fname))
        self.assertEqual(p1["counter_immediate"], primary_pre["counter"])
        self.assertEqual(p1["g_natural_file_sha_immediate"], scenario["g_result_sha256"])
        self.assertTrue(p1["g_natural_file_exists_immediate"])
        self.assertEqual(p1["secondary_immediate"]["helper"]["helper"]["process"],
                         secondary_pre["helper"]["helper"]["process"])
        self.assertEqual(p1["secondary_immediate"]["run_files"],
                         secondary_pre["processes"]["run_files"])

        # Stage 4: exact blocker set A/B/D with truthful private diagnostics.
        blockers = attempt.get("blockers")
        self.assertIsInstance(blockers, list)
        self.assertEqual(len(blockers), 3)
        by_run = {item["run_id"]: item for item in blockers}
        self.assertEqual(set(by_run), {roles["A"]["run_id"], roles["B"]["run_id"], roles["D"]["run_id"]})
        for excluded in ("C", "E", "F", "G"):
            self.assertNotIn(roles[excluded]["run_id"], by_run)
        for excluded in (secondary_pre["meta"]["run_id"],):
            self.assertNotIn(excluded, by_run)

        a_status = a_pending["stage"]["status"]
        a_block = by_run[roles["A"]["run_id"]]
        self.assertEqual(a_block["name"], roles["A"]["run"]["name"])
        self.assertEqual(a_block["stage"], "stop")
        self.assertEqual(a_block["reason"], a_status["reason"])
        self.assertEqual(a_block["resources"], a_status["resources"])
        self.assertEqual(a_block["path"], str(Path(roles["A"]["run_path"]) / "retirement-status.json"))
        self.assertIn("retirement-status.json", p1["snapshots_immediate"]["roles"]["A"]["run_files"])

        b_block = by_run[roles["B"]["run_id"]]
        self.assertEqual(b_block["name"], roles["B"]["run"]["name"])
        self.assertEqual(b_block["stage"], "remove")
        self.assertEqual(b_block["reason"], "retirement completion not established")
        self.assertEqual(b_block["resources"], b_status["resources"])
        self.assertEqual(b_block["path"], str(Path(roles["B"]["run_path"]) / "retirement-status.json"))
        self.assertIn("retirement-status.json", p1["snapshots_immediate"]["roles"]["B"]["run_files"])

        d_block = by_run[roles["D"]["run_id"]]
        self.assertEqual(d_block["name"], roles["D"]["run"]["name"])
        self.assertEqual(d_block["stage"], "pending/unknown")
        self.assertEqual(d_block["reason"], "retirement completion not established")
        self.assertEqual(d_block["resources"], {
            key: roles["D"]["run"][key] for key in
            ("workspace_id", "tab_id", "pane_id", "terminal_id")})
        self.assertEqual(d_block["path"], str(Path(roles["D"]["run_path"]) / "retirement-status.json"))
        self.assertNotIn("retirement-status.json", p1["snapshots_immediate"]["roles"]["D"]["run_files"])

        for blocker in blockers:
            self.assertIn(blocker["name"], p1["stderr"])
            self.assertIn(blocker["run_id"], p1["stderr"])
            self.assertIn(blocker["stage"], p1["stderr"])
            self.assertIn(blocker["reason"], p1["stderr"])
            self.assertIn(blocker["path"], p1["stderr"])
            self.assertTrue(blocker["reason"])

        # Private truthful attempt diagnostic, source/server/process/path bound.
        attempt_stat = p1["attempt_stat"]
        self.assertIsNotNone(attempt_stat)
        self.assertEqual(attempt_stat["file_mode"], "0o600")
        self.assertEqual(attempt_stat["dir_mode"], "0o700")
        self.assertEqual(attempt_stat["commands_mode"], "0o700")
        self.assertEqual(attempt_stat["uid"], os.getuid())
        self.assertEqual(attempt_stat["dir_uid"], os.getuid())
        self.assertEqual(attempt_stat["commands_uid"], os.getuid())
        self.assertEqual(attempt_stat["path"], p1["attempt_path"])
        self.assertLess(attempt_stat["size"], 200_000)
        self.assertFalse(p1["secret_present_in_attempt"])
        attempt_text = json.dumps(p1["attempt"], sort_keys=True)
        self.assertNotIn(p1["secret_sentinel"], attempt_text)
        self.assertNotIn("HP-RSP-", attempt_text)
        paths = attempt["paths"]
        self.assertEqual(Path(paths["attempt"]).resolve(), Path(p1["attempt_path"]).resolve())
        self.assertEqual(paths["helper_ready"], str(Path(primary_pre["state_root"]) / "helper-ready.json"))
        for key, path in paths.items():
            actual = p1["diag_paths"][key]
            self.assertEqual(actual["path"], path)
            marker = f"{path} (not available)"
            if actual["exists"]:
                self.assertNotIn(marker, p1["stderr"], key)
                self.assertIn(f"{key}: {path}", p1["stderr"])
                self.assertEqual(actual["uid"], os.getuid())
            else:
                self.assertIn(marker, p1["stderr"], key)

        # Stage 5: preserved F/G/S2 and no freeze after holds release; no queued restart.
        self.assertEqual(p1_window["attempt_paths"], [p1["attempt_path"]])
        self.assertEqual([x["pid"] for x in p1_window["selected_helpers"]], [h_identity["pid"]])
        self.assertTrue(p1_window["helper"]["helper_live"])
        self.assertEqual(p1_window["helper"]["helper"]["process"], h_identity)
        self.assertEqual([x["pid"] for x in p1_window["helper"]["lifetime_lock"]["held"]],
                         [h_identity["pid"]])
        self.assertEqual(p1_window["helper"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(p1_window["helper"]["fd_has_lock"])
        self.assertEqual(p1_window["helper_record"]["process"], h_identity)
        self.assertEqual(p1_window["helper_ready"]["process"], h_identity)
        self.assertIsNone(p1_window["helper_acquisition"])
        self.assertFalse(p1_window["helper_acquisition_exists"])
        self.assertTrue(p1_window["reconcile_status"]["ok"])
        self.assertGreaterEqual(p1_window["reconcile_status"]["time"], p1["end_ns"] / 1_000_000_000)
        self.assertTrue(p1_window["fresh_reconcile_observed"]["ok"])
        self.assertEqual(p1_window["counter"], primary_pre["counter"])
        f_after = p1_window["f_after_roundtrip"]
        self.assertEqual(f_after["received"]["response"], f_after["expected"])
        self.assertTrue(f_after["rendered"]["found"])
        self.assertEqual(f_after["received"]["pid"], f_meta["fixture_startup"]["pid"])
        self.assertEqual(f_after["received"]["start"], f_meta["fixture_startup"]["start"])
        f_window = p1_window["snapshots"]["roles"]["F"]
        self.assertEqual(f_window["ready"], f_pre["ready"])
        self.assertEqual(f_window["controller"], f_pre["controller"])
        for proc in ("original", "supervisor", "client"):
            self.assertTrue(f_window["processes"][proc]["live"], proc)
            self.assertEqual(f_window["processes"][proc]["start"],
                             f_pre["processes"][proc]["start"], proc)
        self.assertEqual(f_window["files"], f_pre["files"])
        g_window = p1_window["g_natural"]
        self.assertTrue(g_window["exists"])
        self.assertEqual(g_window["sha256"], scenario["g_result_sha256"])
        g_window_snap = p1_window["snapshots"]["roles"]["G"]
        for forbidden in ("retirement.json", "retirement-status.json", "stop.json"):
            self.assertNotIn(forbidden, g_window_snap["files"])
        e_window = p1_window["snapshots"]["roles"]["E"]
        self.assertEqual(e_window["files"], e_pre["files"])
        self.assertEqual(e_window["controller"], e_pre["controller"])
        sec_win = p1_window["secondary"]
        self.assertEqual(sec_win["helper"]["helper"]["process"], h2)
        self.assertTrue(sec_win["helper"]["helper_live"])
        self.assertEqual(sec_win["run_files"], secondary_pre["processes"]["run_files"])
        for key in ("run_id", "controller", "ready", "run", "file_hashes"):
            self.assertEqual(sec_win["state"][key], secondary_pre["state"][key], key)
        for role in ("helper", "supervisor", "original", "client"):
            self.assertTrue(sec_win["processes"][role]["live"], role)
        self.assertTrue(watcher)
        self.assertTrue(all(record.get("h_live") for record in watcher), watcher[-3:])
        self.assertTrue(all(record.get("j") is None for record in watcher))

        # Stage 4 separate branch: malformed E status is refused truthfully without handoff.
        self.assertEqual(e_malformed["native_close"]["status"], 0)
        self.assertTrue(e_malformed["valid_backup"]["exists"])
        valid_e_status = json.loads(e_malformed["valid_backup"]["text"])
        self.assertEqual(valid_e_status["run_id"], roles["E"]["run_id"])
        self.assertEqual(valid_e_status["stage"], "remove")
        self.assertIs(valid_e_status["complete"], False)
        self.assertTrue(e_malformed["malformed"]["exists"])
        with self.assertRaises(ValueError):
            json.loads(e_malformed["malformed"]["text"])
        self.assertEqual(p2["status_raw"], "1")
        self.assertIn("hp:", p2["stderr"])
        p2_attempt = p2["attempt"]
        self.assertIsNotNone(p2_attempt)
        self.assertEqual(p2_attempt["process"], p2["pid_identity"])
        self.assertNotEqual(p2["attempt_path"], p1["attempt_path"])
        self.assertEqual(p2_attempt["kind"], "restart")
        self.assertEqual(p2_attempt["status"], "failed")
        self.assertEqual(p2_attempt["stage"], "cleanup-check")
        self.assertTrue(p2_attempt["reason"])
        self.assertIn("JSONDecodeError", p2_attempt.get("traceback", ""))
        self.assertNotIn("blockers", p2_attempt)
        self.assertNotIn("raw helper read data", p2_attempt["reason"])
        p2_stages = [item["stage"] for item in p2_attempt["transitions"]]
        for forbidden in ("verify", "stop-requested", "stop-escalation", "start",
                          "readiness", "complete"):
            self.assertNotIn(forbidden, p2_stages)
        self.assertEqual(p2_attempt["server"], store_identity)
        self.assertEqual(p2_attempt["source"], primary_source)
        self.assertIsNone(p2_attempt["old"])
        self.assertIsNone(p2_attempt["new"])
        self.assertFalse(p2["secret_present_in_attempt"])
        self.assertEqual(len(p2["attempt_paths_immediate"]), 2)
        self.assertEqual(set(p2["attempt_paths_immediate"]),
                         {p1["attempt_path"], p2["attempt_path"]})
        p2_stat = p2["attempt_stat"]
        self.assertIsNotNone(p2_stat)
        self.assertEqual(p2_stat["file_mode"], "0o600")
        self.assertEqual(p2_stat["dir_mode"], "0o700")
        self.assertEqual(p2_stat["uid"], os.getuid())
        self.assertTrue(p2["e_status_malformed_immediate"]["exists"])
        with self.assertRaises(ValueError):
            json.loads(p2["e_status_malformed_immediate"]["text"])
        self.assertFalse(p2["e_release_exists_immediate"])
        self.assertIn("e_proxy_hold_immediate", p2)
        self.assertIsNotNone(p2["e_proxy_hold_immediate"])
        self.assertEqual(p2["e_proxy_hold_immediate"]["hold"]["status"], "holding")
        self.assertEqual(p2["p1_attempt_sha_immediate"]["sha256"], p1["attempt_sha256"])
        helper_p2 = p2["helper_immediate"]
        self.assertTrue(helper_p2["helper_live"])
        self.assertEqual(helper_p2["helper"]["process"], h_identity)
        self.assertEqual([x["pid"] for x in helper_p2["lifetime_lock"]["held"]], [h_identity["pid"]])
        self.assertEqual(helper_p2["lifetime_lock"]["waiting"], [])
        self.assertTrue(helper_p2["fd_has_lock"])
        self.assertEqual(p2["helper_record_immediate"]["process"], h_identity)
        self.assertEqual(p2["helper_ready_immediate"]["process"], h_identity)
        self.assertIsNone(p2["helper_acquisition_immediate"])
        self.assertFalse(p2["helper_acquisition_exists_immediate"])
        self.assertEqual([x["pid"] for x in p2["selected_helpers_immediate"]], [h_identity["pid"]])
        # Runtimes and result-only G unchanged through E/P2 branch.
        p2_f = p2["snapshots_immediate"]["roles"]["F"]
        self.assertEqual(p2_f["controller"], f_pre["controller"])
        for proc in ("original", "supervisor", "client"):
            self.assertTrue(p2_f["processes"][proc]["live"], proc)
        self.assertEqual(p2["secondary_immediate"]["helper"]["helper"]["process"], h2)
        # After release, explicit P2 leaves no queued retry and helper remains same.
        self.assertEqual(p2_window["attempt_paths"], [p1["attempt_path"], p2["attempt_path"]])
        self.assertEqual([x["pid"] for x in p2_window["selected_helpers"]], [h_identity["pid"]])
        self.assertTrue(p2_window["helper"]["helper_live"])
        self.assertEqual(p2_window["helper"]["helper"]["process"], h_identity)
        self.assertTrue(p2_window["reconcile_status"]["ok"])
        self.assertGreaterEqual(p2_window["reconcile_status"]["time"], p2["end_ns"] / 1_000_000_000)
        self.assertEqual(p2_window["snapshots"]["roles"]["G"]["run_files"]["result.json"]["sha256"],
                         scenario["g_result_sha256"])
        self.assertEqual(p2_window["snapshots"]["roles"]["F"]["controller"], f_pre["controller"])
        self.assertEqual(p2_window["secondary"]["helper"]["helper"]["process"], h2)
        self.assertEqual(p2_window["secondary"]["run_files"], secondary_pre["processes"]["run_files"])


if __name__ == "__main__":
    unittest.main()
