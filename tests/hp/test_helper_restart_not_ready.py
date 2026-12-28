"""HELPER-RESTART-NOT-READY: live replacement stays running when readiness cannot settle."""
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


class TestHelperRestartNotReady(unittest.TestCase):
    def test_helper_restart_not_ready(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (load(Path(map_path))["HELPER-RESTART-NOT-READY"] if map_path else
                         os.environ.get("HP_HELPER_RESTART_NOT_READY_CAPTURE_DIR")
                         or os.environ.get("CAPTURE_DIR"))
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
        self.assertEqual(scenario.get("branch"), "not-ready")
        pre = load(cap / "primary-pre.json")
        precondition = load(cap / "not-ready-precondition.json")
        post = load(cap / "primary-post.json")
        disposition = load(cap / "restart-disposition.json")
        traces = load(cap / "traces.json")
        state_pre = load(cap / "primary-state-pre.json")
        state_post = load(cap / "primary-state-post.json")
        held_window = load(cap / "held-window.json")
        failure_before_release = load(cap / "failure-before-release.json")
        late_window = load(cap / "late-ready-window.json")
        release = load(cap / "release.json")
        late_state = load(cap / "late-ready-state.json")

        # Stage 1 — candidate deployment, live old H, established runtime.
        deployments = scenario["deployments"]
        old_files = deployments["primary_old"]["files"]
        updated_files = deployments["primary_updated"]["files"]
        self.assertTrue(old_files and updated_files)
        self.assertNotIn(".local/share/hp/hp_lib/helper.py", old_files)
        self.assertNotIn(".local/share/hp/hp_lib/lifecycle.py", old_files)
        self.assertIn(".local/share/hp/hp_lib/helper.py", updated_files)
        self.assertIn(".local/share/hp/hp_lib/lifecycle.py", updated_files)
        self.assertNotEqual(old_files.get(".local/share/hp/hp_lib/cli.py"), updated_files.get(".local/share/hp/hp_lib/cli.py"))
        self.assertNotEqual(old_files, updated_files)
        updated_root = cap / "deployment-primary"
        for rel, record in updated_files.items():
            path = updated_root / rel
            self.assertTrue(path.is_file(), rel)
            self.assertEqual(sha256(path), record["sha256"], rel)
            self.assertEqual(oct(path.stat().st_mode & 0o777), record["mode"], rel)
        self.assertTrue(scenario["stages"]["update_start_wall"] > 0)
        self.assertLessEqual(scenario["stages"]["update_end_ns"], disposition["start_ns"])

        h_info = pre["helper"]
        h_identity = pre["processes"]["helper"]["identity"]
        self.assertTrue(h_info["helper_live"])
        self.assertEqual(h_info["helper"]["process"], h_identity)
        self.assertEqual(h_info["helper"]["socket"], pre["observer"]["socket"])
        self.assertEqual(len(h_info["lifetime_lock"]["held"]), 1)
        self.assertEqual(h_info["lifetime_lock"]["held"][0]["pid"], h_identity["pid"])
        self.assertEqual(h_info["lifetime_lock"]["waiting"], [])
        self.assertTrue(h_info["fd_has_lock"])
        self.assertEqual(len(pre["helper_argv"]), 5)
        self.assertEqual(pre["helper_argv"][2:5], ["_helper", pre["observer"]["socket"], str(Path(pre["state_root"]).parent)])
        self.assertTrue(Path(pre["helper_argv"][1]).resolve().is_relative_to(Path(pre["deployment"])))
        self.assertEqual(precondition["h_identity"], h_identity)
        self.assertTrue(precondition["h_live"])
        self.assertEqual(precondition["helper_start_lock"].get("held"), [])
        self.assertEqual(precondition["helper_start_lock"].get("waiting"), [])
        self.assertFalse(precondition["acquisition_exists"])
        self.assertIsNone(precondition["acquisition"])
        self.assertEqual(precondition["pending_terminal_or_retirement"], [])
        for files in precondition["run_files"].values():
            for forbidden in ("retirement.json", "withdrawn.json", "result.json", "failure.json", "stop.json", "stop-result.json"):
                self.assertNotIn(forbidden, files)
        self.assertTrue(pre["control_env_pre"]["all_absent"], pre["control_env_pre"])
        self.assertTrue(post["control_env_post"]["all_absent"], post["control_env_post"])
        processes = pre["processes"]
        for role in ("helper", "supervisor", "original", "client"):
            self.assertTrue(processes[role]["live"], role)
        self.assertTrue(processes["control_child"])
        controller = processes["controller_record"]
        self.assertEqual(controller["pane_id"], pre["origin"]["pane_id"])
        self.assertEqual(controller["terminal_id"], pre["origin"]["terminal_id"])
        self.assertEqual(controller["process"], processes["client"]["identity"])
        self.assertTrue(controller.get("token"))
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
        for forbidden in ("result.json", "failure.json", "stop.json", "withdrawn.json", "retirement.json"):
            self.assertNotIn(forbidden, processes["run_files"])
        self.assertEqual(pre["run"]["origin_tab_id"], pre["origin"]["tab_id"])
        self.assertEqual(pre["run"]["workspace_id"], pre["origin"]["workspace_id"])
        panes_pre = result_of(processes["public_panes"]).get("panes", [])
        self.assertTrue(any(p.get("pane_id") == pre["run"]["pane_id"]
                            and p.get("terminal_id") == pre["run"]["terminal_id"]
                            and p.get("tab_id") == pre["run"]["tab_id"] for p in panes_pre))
        snapshot_pre = result_of(processes["public_snapshot"]).get("snapshot", {})
        self.assertEqual(snapshot_pre.get("focused_pane_id"), pre["origin"]["pane_id"])
        self.assertTrue(pre["restart_shell"]["pane_id"] and pre["restart_shell"]["terminal_id"])
        self.assertNotEqual(pre["real_socket_identity"]["ino"], pre["observer"]["socket_identity"]["ino"])
        self.assertTrue(pre["observer"]["live_process"]["live"])
        self.assertTrue(pre["primary_session"]["name"].startswith("hp-verify-"))

        # Stage 2 — real J live, subscribed, with real pane.list responses genuinely held.
        j_identity = held_window["j_identity"]
        self.assertNotEqual(j_identity, h_identity)
        self.assertTrue(held_window["j_process"]["live"])
        self.assertEqual(held_window["j_process"]["start"], str(j_identity["start"]))
        ack = held_window["proxy_state"]["subscription_acknowledged"]
        self.assertEqual(ack["peer"]["identity"], j_identity)
        held_responses = held_window["held_responses"]
        self.assertTrue(held_responses)
        self.assertTrue(any(item["request"]["method"] == "pane.list" for item in held_responses))
        for item in held_responses:
            self.assertIn(item["request"]["method"], ("pane.list", "tab.list"))
            self.assertEqual(item["peer"]["identity"], j_identity)
            self.assertEqual(item["status"], "holding")
            self.assertIs(item["forwarded_to_client"], False)
            self.assertIsInstance(item["response"], dict)
            raw_path = Path(item["held_response_path"])
            self.assertTrue(raw_path.is_file())
            self.assertEqual(sha256(raw_path), item["response_sha256"])
            self.assertEqual(os.stat(raw_path).st_size, item["response_bytes"])
        self.assertEqual(held_window["attempt"]["new"]["process"], j_identity)
        self.assertEqual(held_window["attempt"]["new"]["disposition"], "live")
        self.assertEqual(held_window["attempt"]["stage"], "readiness")
        self.assertFalse(held_window["ready_matches_j_attempt"])
        self.assertIsInstance(held_window["attempt_process_info"], dict)
        self.assertIn("helper", " ".join(held_window["attempt_process_info"].get("argv") or []))
        self.assertIn("restart", " ".join(held_window["attempt_process_info"].get("argv") or []))
        self.assertFalse(held_window["h_live"])
        self.assertTrue(held_window["command_status_absent"])
        self.assertFalse(failure_before_release["h_live"])
        self.assertTrue(failure_before_release["j_live"])
        self.assertEqual(failure_before_release["j_process"]["start"], str(j_identity["start"]))
        self.assertTrue(failure_before_release["held_responses"])
        self.assertTrue(any(item["request"]["method"] == "pane.list"
                            for item in failure_before_release["held_responses"]))
        for item in failure_before_release["held_responses"]:
            self.assertIn(item["request"]["method"], ("pane.list", "tab.list"))
            self.assertEqual(item["peer"]["identity"], j_identity)
            self.assertIs(item["forwarded_to_client"], False)
        self.assertFalse(failure_before_release["ready"] and
                         failure_before_release["ready"].get("process") == j_identity)
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in failure_before_release["selected_helpers"]],
                         [j_identity])

        # Stage 3 — bounded readiness failure is truthful, leaves J live, no replacement.
        attempt_path = Path(traces["attempt_path"])
        attempt = traces["attempt"]
        self.assertIsInstance(attempt, dict)
        self.assertNotEqual(str(disposition["shell_status"]).strip(), "0")
        self.assertEqual(str(disposition["shell_status"]).strip(), "1")
        self.assertNotIn("helper restart complete", disposition["stdout"].lower())
        self.assertIn("replacement live but subscription/initial reconciliation readiness unconfirmed; left running",
                      disposition["stderr"].lower())
        self.assertIn(str(attempt_path), disposition["stderr"])
        self.assertEqual(attempt["kind"], "restart")
        self.assertEqual(attempt["status"], "failed")
        self.assertEqual(attempt["stage"], "readiness")
        self.assertIn("replacement live but subscription/initial reconciliation readiness unconfirmed; left running", attempt["reason"])
        self.assertNotIn("helper coordination unavailable", attempt["reason"])
        self.assertNotIn("traceback", attempt)
        self.assertEqual(attempt["old"]["process"], h_identity)
        self.assertEqual(attempt["old"]["disposition"], "absent")
        self.assertEqual(attempt["new"]["process"], j_identity)
        self.assertEqual(attempt["new"]["disposition"], "live")
        self.assertEqual(attempt["source"], helper_source_hash(updated_root))
        expected_server = f"{os.path.realpath(pre['observer']['socket'])}:{pre['observer']['socket_identity']['dev']}:{pre['observer']['socket_identity']['ino']}"
        self.assertEqual(attempt["server"], expected_server)
        self.assertEqual(attempt["socket"], pre["observer"]["socket"])
        self.assertEqual(attempt["process"], held_window["attempt"]["process"])
        stages = [item["stage"] for item in attempt["transitions"]]
        for required in ("created", "cleanup-check", "verify", "verified", "stop-requested", "old-absent", "start", "readiness"):
            self.assertIn(required, stages)
        self.assertLess(stages.index("verified"), stages.index("old-absent"))
        self.assertLess(stages.index("old-absent"), stages.index("start"))
        self.assertEqual(stages.count("old-absent"), 1)
        self.assertEqual(stages.count("start"), 1)
        for forbidden in ("start-failed", "ready", "complete"):
            self.assertNotIn(forbidden, stages)
        readiness = [item for item in attempt["transitions"] if item["stage"] == "readiness"]
        self.assertTrue(any((item.get("new") or {}) == {"process": j_identity, "disposition": "live"}
                            for item in readiness))
        self.assertEqual(len(disposition["attempt_paths"]), 1)
        self.assertEqual(post["attempt"], attempt)
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in post["selected_helper_processes"]], [j_identity])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in post["selected_helper_processes_final"]], [j_identity])
        self.assertEqual(post["acquisition_post_final"]["exists"], False)
        self.assertIsNone(post["acquisition_post_final"]["value"])
        self.assertFalse(post["helper_state"]["ready_path_exists"])
        self.assertFalse(post["helper_state"]["ready"])
        self.assertEqual(post["helper_state"]["helper"]["process"], j_identity)
        self.assertTrue(post["helper_state"]["helper_live"])

        # Stage 4 — original agent, client interaction, and backing preserved.
        after = scenario["stages"]["after_roundtrip"]
        self.assertEqual(after["received"]["nonce"], after["nonce"])
        self.assertEqual(after["received"]["pid"], pre["fixture_startup"]["pid"])
        self.assertEqual(after["received"]["start"], pre["fixture_startup"]["start"])
        self.assertEqual(after["received"]["response"], after["expected"])
        self.assertTrue(after["rendered"]["found"])
        self.assertIn(after["expected"], after["rendered"]["text_tail"])
        for forbidden in ("result.json", "failure.json", "stop.json", "withdrawn.json", "retirement.json", "stop-result.json"):
            self.assertNotIn(forbidden, post["run_files"])
        self.assertEqual(post["counter"], pre["counter"])
        self.assertEqual(state_post["run_id"], state_pre["run_id"])
        self.assertEqual(state_post["controller"], state_pre["controller"])
        self.assertEqual(state_post["ready"], state_pre["ready"])
        self.assertEqual({k: v for k, v in state_post["run"].items() if k != "origin_hosts"},
                         {k: v for k, v in state_pre["run"].items() if k != "origin_hosts"})
        if "origin_hosts" in state_post["run"]:
            self.assertEqual(state_post["run"]["origin_hosts"], [pre["origin"]["terminal_id"]])
        # The expected held initial pass may leave J's truthful unresolved
        # origin-status diagnostic; all pre-existing files must remain, and
        # no terminal/retirement/takeover files may appear.
        self.assertTrue(set(state_pre["run_files"]).issubset(set(state_post["run_files"])))
        self.assertTrue(set(state_post["run_files"]).issubset(
            set(state_pre["run_files"]) | {"origin-status.json"}))
        for name, record in state_post["file_hashes"].items():
            if name == "run.json":
                continue
            if name == "origin-status.json" and name not in state_pre["file_hashes"]:
                continue
            self.assertEqual(record, state_pre["file_hashes"][name], name)
        if "origin-status.json" in state_post["run_files"] and (
                "origin-status.json" not in state_pre["run_files"]):
            origin_status_path = (cap / "state-archive" / "primary" / "runs"
                                  / state_post["run_id"] / "origin-status.json")
            self.assertTrue(origin_status_path.is_file(), origin_status_path)
            origin_status = load(origin_status_path)
            self.assertEqual(origin_status.get("run_id"), state_pre["run_id"])
            self.assertEqual(origin_status.get("classification"), "unresolved")
        for role in ("A", "S", "C", "K"):
            self.assertTrue(state_post["processes"][role]["live"], role)
            self.assertEqual(state_post["processes"][role]["identity"], state_pre["processes"][role]["identity"])
        self.assertFalse(state_post["processes"]["H"]["live"])
        self.assertTrue(state_post["processes"]["J"]["live"])
        self.assertEqual(state_post["processes"]["J"]["identity"], j_identity)
        for role in ("supervisor", "original", "client"):
            self.assertTrue(post[role]["live"], role)
            self.assertEqual(post[role]["identity"], pre["processes"][role]["identity"])
        snapshot_post = result_of(post["public_snapshot"]).get("snapshot", {})
        self.assertEqual(snapshot_post.get("focused_pane_id"), pre["origin"]["pane_id"])
        # restart process must not perform forbidden mutating requests
        proxy_state = traces["proxy_state"]
        r_pid = attempt["process"]["pid"]
        r_conns = {peer.get("conn") for peer in proxy_state.get("peers", []) if peer.get("pid") == r_pid}
        mutating = {"pane.close", "pane.move", "pane.focus", "pane.split", "pane.release_agent",
                    "tab.create", "tab.close", "tab.move", "tab.rename", "agent.rename", "layout.apply"}
        for req in proxy_state.get("requests", []):
            if req.get("conn") in r_conns:
                self.assertNotIn(req.get("method"), mutating)

        # Stage 5 — private durable failure diagnostics truthful and bounded.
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
        paths = attempt["paths"]
        for key in ("attempt", "helper_log", "reconcile_status", "helper_ready"):
            self.assertTrue(Path(paths[key]).is_absolute(), key)
        diag_paths = traces["diag_paths"]
        for key in ("attempt", "helper_log", "reconcile_status", "helper_ready"):
            recorded = diag_paths[key]
            self.assertEqual(recorded["path"], paths[key])
            if not recorded["exists"]:
                self.assertIn(paths[key], disposition["stderr"])
                self.assertIn("(not available)", disposition["stderr"])
        self.assertTrue(diag_paths["attempt"]["exists"])
        self.assertEqual(diag_paths["attempt"]["path"], str(attempt_path))
        self.assertNotIn(before["nonce"], json.dumps(attempt, default=str))
        self.assertNotIn(after["nonce"], json.dumps(attempt, default=str))
        self.assertNotIn("FIXTURE_RECORD_DIR", json.dumps(attempt, default=str))

        # Stage 6 — release delayed real responses; late readiness cannot rewrite failure.
        self.assertIn("time_ns", release)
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
        self.assertEqual(late_window["attempt_hash_before_release"], late_window["attempt_hash_after_release"])
        self.assertEqual(late_window["attempt_after_release"]["status"], "failed")
        self.assertEqual(late_window["attempt_after_release"]["stage"], "readiness")
        self.assertIn("replacement live but subscription/initial reconciliation readiness unconfirmed; left running",
                      late_window["attempt_after_release"]["reason"])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in late_window["selected_helpers"]], [j_identity])
        if late_window["late_ready_observed"]:
            ready = late_window["late_ready"]["ready"]
            self.assertEqual(ready["process"], j_identity)
            self.assertEqual(ready["attempt_id"], attempt["attempt_id"])
            self.assertEqual(ready["server"], expected_server)
            self.assertEqual(ready["source"], helper_source_hash(updated_root))
            self.assertIsNotNone(ready["subscription_acknowledged"])
            self.assertIsNotNone(ready["initial_pass_completed"])
            self.assertLessEqual(ready["subscription_acknowledged"], ready["initial_pass_completed"])
            # Preserve original runtime after late readiness as well.
            for role in ("A", "S", "C", "K"):
                self.assertTrue(late_state["processes"][role]["live"], role)
                self.assertEqual(late_state["processes"][role]["identity"], state_pre["processes"][role]["identity"])
            self.assertTrue(late_state["processes"]["J"]["live"])
            self.assertEqual(late_state["processes"]["J"]["identity"], j_identity)


if __name__ == "__main__":
    unittest.main()
