"""HELPER-RESTART-DEAD: explicit restart from a demonstrably absent old helper."""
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


class TestHelperRestartDead(unittest.TestCase):
    def test_helper_restart_dead(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (load(Path(map_path))["HELPER-RESTART-DEAD"] if map_path else
                         os.environ.get("HP_HELPER_RESTART_DEAD_CAPTURE_DIR") or os.environ.get("CAPTURE_DIR"))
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
        dead = load(capture / "helper-dead-precondition.json")
        secondary_pre = load(capture / "secondary-pre.json")
        held = load(capture / "held-window.json")
        release = load(capture / "release.json")
        disposition = load(capture / "restart-disposition.json")
        post = load(capture / "primary-post.json")
        secondary_post = load(capture / "secondary-post.json")
        traces = load(capture / "traces.json")
        fresh = [load(capture / f"primary-state-{phase}.json") for phase in ("pre", "held", "post")]
        for state in fresh:
            self.assertEqual(state["run_id"], pre["run_id"])
            self.assertEqual(state["controller"], fresh[0]["controller"])
            self.assertEqual(state["ready"], fresh[0]["ready"])
            # Identity and launch values are preserved. Native host witnesses
            # are ordinary coordinator bookkeeping, not immutable launch data.
            self.assertEqual({k: v for k, v in state["run"].items() if k != "origin_hosts"},
                             {k: v for k, v in fresh[0]["run"].items() if k != "origin_hosts"})
            if "origin_hosts" in state["run"]:
                self.assertEqual(state["run"]["origin_hosts"], [pre["origin"]["terminal_id"]])
            self.assertEqual(state["run_files"], fresh[0]["run_files"])
            for name, record in state["file_hashes"].items():
                if name != "run.json":
                    self.assertEqual(record, fresh[0]["file_hashes"][name], name)
            for role in ("A", "S", "C", "K"):
                self.assertTrue(state["processes"][role]["live"], role)
                self.assertEqual(state["processes"][role]["identity"],
                                 fresh[0]["processes"][role]["identity"])
        q_pre = load(capture / "secondary-state-pre.json")
        q_post = load(capture / "secondary-state-post.json")
        for key in ("run_id", "controller", "ready", "run", "file_hashes"):
            self.assertEqual(q_post[key], q_pre[key], key)

        # Stage 1: genuine old deployment loaded by live old H, kernel owner.
        deployments = scenario["deployments"]
        old_files = deployments["primary_old"]["files"]
        updated_files = deployments["primary_updated"]["files"]
        self.assertTrue(old_files and updated_files)
        cli_key = ".local/share/hp/hp_lib/cli.py"
        self.assertNotIn(".local/share/hp/hp_lib/helper.py", old_files)
        self.assertIn(".local/share/hp/hp_lib/helper.py", updated_files)
        self.assertIn(".local/share/hp/hp_lib/lifecycle.py", updated_files)
        self.assertNotEqual(old_files.get(cli_key), updated_files.get(cli_key))
        self.assertNotEqual(old_files, updated_files)
        h_info = pre["helper"]
        h_identity = pre["processes"]["helper"]["identity"]
        self.assertTrue(h_info["helper_live"])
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
        # Old processes started before update, replacement source hash independent.
        update_wall = scenario["stages"]["update_start_wall"]
        update_end_ns = scenario["stages"]["update_end_ns"]
        self.assertLess(h_info["time_ns"], scenario["stages"]["update_start_ns"])
        self.assertLess(pre["helper_start_wall"], update_wall + 0.05)
        self.assertIsNotNone(post["helper_state"].get("start_wall"))
        # /proc/stat btime is integer seconds, so tick-derived start wall is a
        # lower bound within one second; exact ordering also uses live watcher times.
        self.assertGreaterEqual(post["helper_state"]["start_wall"], update_wall - 1.0)
        updated_root = capture / "deployment-primary"
        independent_source = helper_source_hash(updated_root)
        # Every source file in the retained updated deployment matches manifest.
        for rel, record in updated_files.items():
            path = updated_root / rel
            self.assertTrue(path.is_file(), rel)
            self.assertEqual(sha256(path), record["sha256"], rel)
            self.assertEqual(oct(path.stat().st_mode & 0o777), record["mode"], rel)
        # Stage 2 DEAD precondition: H was live before stop, demonstrably absent
        # with free kernel lock and no competing helper before restart.
        self.assertEqual(dead["h_identity"], h_identity)
        self.assertTrue(dead["h_live_before_stop"])
        self.assertFalse(dead["h_live_after"])
        self.assertFalse(dead["helper_inspection"]["helper_live"])
        self.assertFalse(dead["h_process_after"] and dead["h_process_after"].get("live"))
        self.assertEqual(dead["helper_inspection"]["lifetime_lock"].get("held"), [])
        self.assertEqual(dead["helper_inspection"]["lifetime_lock"].get("waiting"), [])
        self.assertFalse(dead["helper_inspection"]["fd_has_lock"])
        self.assertEqual(dead["selected_helper_processes"], [])
        self.assertFalse(dead["acquisition_exists"])
        self.assertIsNone(dead["acquisition"])
        self.assertEqual(dead["stale_helper_record"].get("process"), h_identity)
        self.assertEqual(dead["stale_helper_record"].get("socket"), pre["observer"]["socket"])
        self.assertEqual(dead["pending_terminal_or_retirement"], [])
        self.assertTrue(dead["run_files"])
        for files in dead["run_files"].values():
            for forbidden in ("retirement.json", "withdrawn.json", "result.json", "failure.json", "stop.json"):
                self.assertNotIn(forbidden, files)
        self.assertTrue(all(dead["run_files"].values()))
        self.assertNotEqual(pre["real_socket_identity"]["ino"], pre["observer"]["socket_identity"]["ino"])
        self.assertTrue(pre["observer"]["live_process"]["live"])
        self.assertEqual(pre["observer"]["live_process"]["start"], pre["observer"]["process"]["start"])
        # primary P is actual named running original server, not comparison Q.
        self.assertTrue(pre["primary_session"]["name"].startswith("hp-verify-"))
        self.assertEqual(secondary_pre["session"]["name"] != pre["primary_session"]["name"], True)
        self.assertNotEqual(secondary_pre["socket_identity"]["ino"], pre["real_socket_identity"]["ino"])

        # Stage 2: client/original/supervisor/backing peer and independent Q.
        primary_processes = pre["processes"]
        self.assertFalse(primary_processes["helper"]["live"])
        for role in ("supervisor", "original", "client"):
            self.assertTrue(primary_processes[role]["live"], role)
        self.assertTrue(primary_processes["control_child"])
        controller_pre = primary_processes["controller_record"]
        self.assertEqual(controller_pre["pane_id"], pre["origin"]["pane_id"])
        self.assertEqual(controller_pre["terminal_id"], pre["origin"]["terminal_id"])
        self.assertEqual(controller_pre["process"], primary_processes["client"]["identity"])
        self.assertTrue(controller_pre.get("token"))
        self.assertEqual(pre["fixture_startup"]["pid"], primary_processes["original"]["identity"]["pid"])
        self.assertEqual(pre["fixture_startup"]["start"], primary_processes["original"]["identity"]["start"])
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
            self.assertNotIn(forbidden, primary_processes["run_files"])
        self.assertEqual(pre["run"]["origin_tab_id"], pre["origin"]["tab_id"])
        self.assertEqual(pre["run"]["workspace_id"], pre["origin"]["workspace_id"])
        # public backing pane exact & running.
        panes_pre = result_of(primary_processes["public_panes"]).get("panes", [])
        self.assertTrue(any(p.get("pane_id") == pre["run"]["pane_id"]
                            and p.get("terminal_id") == pre["run"]["terminal_id"]
                            and p.get("tab_id") == pre["run"]["tab_id"] for p in panes_pre))
        snapshot_pre = result_of(primary_processes["public_snapshot"]).get("snapshot", {})
        self.assertEqual(snapshot_pre.get("focused_pane_id"), pre["origin"]["pane_id"])
        # Comparative Q is a genuinely independent established runtime.
        q_helper = secondary_pre["helper"]
        h2 = q_helper["helper"]["process"]
        self.assertTrue(q_helper["helper_live"])
        self.assertEqual(q_helper["helper"]["socket"], secondary_pre["session"]["socket_path"])
        self.assertEqual(q_helper["lifetime_lock"]["held"][0]["pid"], h2["pid"])
        self.assertEqual(q_helper["lifetime_lock"]["waiting"], [])
        self.assertTrue(q_helper["fd_has_lock"])
        for role in ("helper", "supervisor", "original"):
            self.assertTrue(secondary_pre["processes"][role]["live"], role)
            self.assertTrue(secondary_pre["processes"][role]["identity"])
        self.assertNotEqual(secondary_pre["run_id"], pre["run_id"])
        self.assertNotEqual(h2, h_identity)
        self.assertNotIn("result.json", secondary_pre["processes"]["run_files"])

        # Stage 3: explicit restart replaced only P with updated J after H absence.
        self.assertEqual(disposition["shell_status"], "0")
        self.assertIn("helper restart complete", disposition["stdout"].lower())
        attempt = traces["attempt"]
        self.assertEqual(attempt["status"], "success")
        self.assertEqual(attempt["kind"], "restart")
        j_identity = scenario["identities"]["J"]
        self.assertNotEqual(j_identity, h_identity)
        self.assertGreater(int(j_identity["start"]), int(h_identity["start"]))
        self.assertEqual(attempt["socket"], pre["observer"]["socket"])
        self.assertEqual(attempt["old"]["process"], h_identity)
        self.assertEqual(attempt["old"]["disposition"], "absent")
        self.assertEqual(attempt["new"]["process"], j_identity)
        self.assertEqual(attempt["new"]["disposition"], "live")
        stages = [item["stage"] for item in attempt["transitions"]]
        self.assertNotIn("stop-requested", stages)
        self.assertNotIn("stop-escalation", stages)
        self.assertLess(stages.index("old-absent"), stages.index("start"))
        self.assertLess(stages.index("start"), stages.index("complete"))
        self.assertEqual(stages[-1], "complete")
        # J is exact new replacement process with updated wrapper/attempt argv.
        j_process = held["j_process"]
        self.assertTrue(j_process["live"])
        self.assertEqual(j_process["start"], j_identity["start"])
        self.assertEqual(len(j_process["argv"]), 6)
        self.assertEqual(j_process["argv"][2:5], [
            "_helper", pre["observer"]["socket"], str(Path(pre["state_root"]).parent)])
        self.assertEqual(j_process["argv"][5], attempt["attempt_id"])
        self.assertTrue(Path(j_process["argv"][1]).resolve().is_relative_to(updated_root))
        # H was observed live before J and absent when J first observed; no overlap.
        watcher = scenario["watcher"]
        self.assertFalse(any(record.get("h_live") for record in watcher))
        first_j = next(record for record in watcher if record.get("j"))
        self.assertGreaterEqual(first_j["time_ns"], update_end_ns)
        self.assertFalse(first_j["h_live"])
        self.assertEqual(first_j["j"]["pid"], j_identity["pid"])
        self.assertFalse(any(record.get("h_live") and record.get("j") for record in watcher))
        self.assertFalse(held["h_live"])
        self.assertFalse(any(r.get("pid") == h_identity["pid"] and r.get("start") == h_identity["start"]
                             for record in watcher[-1:] for r in record.get("helpers", [])))
        # Updated source hash independently matches retained updated deployment.
        ready = traces["ready"]
        self.assertEqual(ready["source"], independent_source)
        self.assertEqual(attempt["source"], independent_source)
        self.assertEqual(ready["attempt_id"], attempt["attempt_id"])
        self.assertEqual(ready["process"], j_identity)
        self.assertEqual(ready["server"], attempt["server"])
        self.assertTrue(ready["subscription_acknowledged"])
        self.assertTrue(ready["initial_pass_completed"])

        # Stage 8: durable private attempt diagnostics and no gate leakage.
        attempt_path = Path(attempt["paths"]["attempt"])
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
        for key in ("attempt", "helper_log", "reconcile_status", "helper_ready"):
            self.assertTrue(Path(attempt["paths"][key]).is_absolute(), key)
        diag_paths = traces["diag_paths"]
        for key in ("attempt", "helper_log", "reconcile_status", "helper_ready"):
            self.assertEqual(diag_paths[key]["path"], attempt["paths"][key], key)
        self.assertTrue(diag_paths["attempt"]["exists"])
        self.assertEqual(diag_paths["attempt"]["path"], str(attempt_path))
        self.assertTrue(pre["gate_env_pre"]["all_absent"], pre["gate_env_pre"])
        self.assertTrue(post["gate_env_post"]["all_absent"], post["gate_env_post"])

        # Stage 4: real output held before ready/success, then released unchanged.
        proxy_held = held["proxy_state"]
        held_record = proxy_held["held"]
        self.assertEqual(held_record["status"], "holding")
        self.assertFalse(held_record["forwarded_to_client"])
        self.assertEqual(held_record["request"]["method"], "pane.list")
        self.assertEqual(held_record["peer"]["identity"], j_identity)
        self.assertEqual(held_record["peer"]["pid"], j_identity["pid"])
        raw_response = capture / "observer" / "held-response.raw"
        raw_bytes = raw_response.read_bytes()
        self.assertEqual(hashlib.sha256(raw_bytes).hexdigest(), held_record["response_sha256"])
        self.assertEqual(len(raw_bytes), held_record["response_bytes"])
        raw_payload = json.loads(raw_bytes)
        self.assertEqual(raw_payload.get("id"), held_record["request"]["id"])
        self.assertNotIn("error", raw_payload)
        self.assertIn("result", raw_payload)
        self.assertTrue(held["command_status_absent"])
        self.assertEqual(held["command_stdout"], "")
        self.assertEqual(held["command_stderr"], "")
        self.assertFalse(held["ready_matches_j_attempt"])
        self.assertEqual(held["attempt"]["status"], "running")
        self.assertFalse(held["attempt"].get("complete"))
        self.assertTrue(held["helper"]["helper_live"])
        self.assertEqual(held["helper"]["helper"]["process"], j_identity)
        self.assertTrue(held["helper"]["fd_has_lock"])
        self.assertEqual(held["helper"]["lifetime_lock"]["held"][0]["pid"], j_identity["pid"])
        # During hold, existing same client/agent still completed nonce transform.
        during = scenario["stages"]["during_roundtrip"]
        self.assertEqual(during["received"]["nonce"], during["nonce"])
        self.assertEqual(during["received"]["response"], during["expected"])
        self.assertTrue(during["rendered"]["found"])
        self.assertIn(during["expected"], during["rendered"]["text_tail"])
        self.assertTrue(held["processes"]["original"]["live"])
        self.assertEqual(held["processes"]["original"]["identity"], primary_processes["original"]["identity"])
        self.assertEqual(held["processes"]["supervisor"]["identity"], primary_processes["supervisor"]["identity"])
        self.assertEqual(held["processes"]["client"]["identity"], primary_processes["client"]["identity"])
        def control_key(value):
            return None if not value else (value.get("pid"), value.get("start"))
        self.assertEqual(control_key(held["processes"]["control_child"]),
                         control_key(primary_processes["control_child"]))
        # Exact release order and no synthetic/timeout response.
        final_proxy = traces["proxy"]
        self.assertEqual(final_proxy["errors"], [])
        self.assertTrue(final_proxy["subscription_acknowledged"])
        ack = final_proxy["subscription_acknowledged"]
        self.assertEqual(ack["peer"]["identity"], j_identity)
        self.assertEqual(ack["response"]["result"]["type"], "subscription_started")
        self.assertLess(ack["time_ns"], held_record["hold_time_ns"])
        self.assertLess(held_record["hold_time_ns"], release["time_ns"])
        self.assertLess(release["time_ns"], final_proxy["release_observed_ns"])
        self.assertEqual(final_proxy["held"]["status"], "released")
        self.assertTrue(final_proxy["held"]["released_by_file"])
        self.assertTrue(final_proxy["held"]["forwarded_to_client"])
        self.assertEqual(final_proxy["held"]["response_sha256"], held_record["response_sha256"])
        ready_time_ns = int(float(ready["initial_pass_completed"]) * 1_000_000_000)
        ready_sub_ns = int(float(ready["subscription_acknowledged"]) * 1_000_000_000)
        self.assertGreaterEqual(ready_sub_ns, ack["time_ns"] - 10_000_000)
        self.assertLessEqual(ready_sub_ns, ready_time_ns)
        self.assertGreaterEqual(ready_time_ns, final_proxy["release_observed_ns"])
        self.assertGreaterEqual(disposition["status_time_ns"], ready_time_ns)
        # Both initial calls (held pane.list and later reconcile) successful real traffic.
        self.assertTrue(any(r.get("request_method") == "pane.list"
                            and r.get("response_sha256") == held_record["response_sha256"]
                            for r in final_proxy["responses"]))
        self.assertTrue(any(r.get("request_method") in (
            "tab.list", "pane.get", "pane.process_info", "layout.export")
            and r["time_ns"] >= release["time_ns"]
            for r in final_proxy["responses"]))
        self.assertTrue(any(m.get("method") in ("tab.list", "tab.get", "layout.export", "pane.get")
                            for m in final_proxy["methods"]))

        # Stage 5: same original/client/backing preserved and genuinely interactive.
        post_processes = post["settled"]
        for role in ("helper", "supervisor", "original", "client"):
            self.assertTrue(post_processes[role]["live"], role)
        self.assertEqual(post_processes["helper"]["identity"], j_identity)
        self.assertEqual(post_processes["supervisor"]["identity"], primary_processes["supervisor"]["identity"])
        self.assertEqual(post_processes["original"]["identity"], primary_processes["original"]["identity"])
        self.assertEqual(post_processes["client"]["identity"], primary_processes["client"]["identity"])
        self.assertEqual(control_key(post_processes["control_child"]),
                         control_key(primary_processes["control_child"]))
        self.assertEqual(post_processes["controller_record"]["token"], controller_pre["token"])
        self.assertEqual(post_processes["controller_record"]["process"], controller_pre["process"])
        self.assertEqual(post_processes["controller_record"]["pane_id"], controller_pre["pane_id"])
        self.assertEqual(post_processes["controller_record"]["terminal_id"], controller_pre["terminal_id"])
        self.assertEqual(post_processes["run_files"], primary_processes["run_files"])
        self.assertEqual(post["run_files"], primary_processes["run_files"])
        self.assertEqual(post["parent_run_files"], [pre["run_id"]])
        self.assertEqual(post["counter"], pre["counter"])
        self.assertEqual(pre["counter"], 1)
        self.assertEqual(post_processes["helper"]["identity"], j_identity)
        post_j = post["helper_state"]
        self.assertTrue(post_j["helper_live"])
        self.assertEqual(post_j["helper"]["process"], j_identity)
        self.assertEqual(post_j["lifetime_lock"]["held"][0]["pid"], j_identity["pid"])
        self.assertEqual(post_j["lifetime_lock"]["waiting"], [])
        self.assertTrue(post_j["fd_has_lock"])
        after = scenario["stages"]["after_roundtrip"]
        self.assertEqual(after["received"]["nonce"], after["nonce"])
        self.assertEqual(after["received"]["response"], after["expected"])
        self.assertTrue(after["rendered"]["found"])
        self.assertIn(after["expected"], after["rendered"]["text_tail"])
        # No focus added by restart and topology same ordinary tabs/panes plus M.
        snapshot_post = result_of(post_processes["public_snapshot"]).get("snapshot", {})
        self.assertEqual(snapshot_post.get("focused_pane_id"), snapshot_pre.get("focused_pane_id"))
        tabs_pre = {(t["tab_id"], t.get("workspace_id"))
                    for t in result_of(primary_processes["public_tabs"]).get("tabs", [])}
        tabs_post = {(t["tab_id"], t.get("workspace_id"))
                     for t in result_of(post_processes["public_tabs"]).get("tabs", [])}
        self.assertEqual(tabs_pre, tabs_post)
        panes_pre_ids = {(p["pane_id"], p["terminal_id"], p["tab_id"], p["workspace_id"])
                         for p in panes_pre}
        panes_post_ids = {(p["pane_id"], p["terminal_id"], p["tab_id"], p["workspace_id"])
                          for p in result_of(post_processes["public_panes"]).get("panes", [])}
        self.assertEqual(panes_pre_ids, panes_post_ids)
        self.assertTrue(any(p[0] == pre["restart_shell"]["pane_id"] and p[1] == pre["restart_shell"]["terminal_id"]
                            for p in panes_pre_ids))
        self.assertNotIn("pane.focus", {m.get("method") for m in final_proxy["methods"]})

        # Stage 6: independent comparison Q entirely preserved.
        self.assertTrue(secondary_post["session_entry"]["running"])
        self.assertEqual(secondary_post["session_entry"]["socket_path"], secondary_pre["session"]["socket_path"])
        q_helper_post = secondary_post["helper"]
        self.assertTrue(q_helper_post["helper_live"])
        self.assertEqual(q_helper_post["helper"]["process"], h2)
        self.assertEqual(q_helper_post["lifetime_lock"]["held"][0]["pid"], h2["pid"])
        self.assertEqual(q_helper_post["lifetime_lock"]["waiting"], [])
        self.assertTrue(q_helper_post["fd_has_lock"])
        for role in ("helper", "supervisor", "original"):
            self.assertTrue(secondary_post["processes"][role]["live"], role)
        self.assertEqual(secondary_post["processes"]["helper"]["identity"],
                         secondary_pre["processes"]["helper"]["identity"])
        self.assertEqual(secondary_post["processes"]["supervisor"]["identity"],
                         secondary_pre["processes"]["supervisor"]["identity"])
        self.assertEqual(secondary_post["processes"]["original"]["identity"],
                         secondary_pre["processes"]["original"]["identity"])
        self.assertEqual(secondary_post["run_files"], secondary_pre["processes"]["run_files"])
        self.assertNotEqual(h2, j_identity)
        self.assertNotEqual(secondary_pre["state_root"], pre["state_root"])
        q_snapshot_pre = result_of(secondary_pre["public_snapshot"]).get("snapshot", {})
        q_snapshot_post = result_of(secondary_post["public_snapshot"]).get("snapshot", {})
        self.assertEqual(q_snapshot_post.get("focused_pane_id"), q_snapshot_pre.get("focused_pane_id"))
        q_panes_pre = {(p["pane_id"], p["terminal_id"], p["tab_id"])
                       for p in result_of(secondary_pre["processes"]["public_panes"]).get("panes", [])}
        q_panes_post = {(p["pane_id"], p["terminal_id"], p["tab_id"])
                        for p in result_of(secondary_post["processes"]["public_panes"]).get("panes", [])}
        self.assertEqual(q_panes_pre, q_panes_post)

        # Artifacts and exact cleanup evidence retained.
        for name in ("primary-pre.json", "helper-dead-precondition.json", "secondary-pre.json", "held-window.json", "release.json",
                     "restart-disposition.json", "primary-post.json", "secondary-post.json",
                     "traces.json", "watcher.json", "cleanup.json", "driver-procedure.log"):
            self.assertTrue((capture / name).is_file(), name)
        cleanup = load(capture / "cleanup.json")
        self.assertEqual(cleanup["proxy"]["disposition"], "absent")
        for role in ("primary_runtime", "secondary_runtime"):
            self.assertIn(role, cleanup)
            self.assertTrue(cleanup[role]["ok"], cleanup[role])
        for role in ("J", "H", "A", "S", "C", "K", "A2", "S2", "H2"):
            record = cleanup[role]
            self.assertIn(record["disposition"], ("absent", "not_recorded"), (role, record))


if __name__ == "__main__":
    unittest.main()
