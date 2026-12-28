"""HELPER-RESTART-LATER: a later explicit restart performs a fresh replacement."""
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


def check_roundtrip(test, roundtrip, startup, phase):
    test.assertEqual(roundtrip["received"]["nonce"], roundtrip["nonce"], phase)
    test.assertEqual(roundtrip["received"]["pid"], startup["pid"], phase)
    test.assertEqual(roundtrip["received"]["start"], startup["start"], phase)
    test.assertEqual(roundtrip["received"]["response"], roundtrip["expected"], phase)
    test.assertTrue(roundtrip["rendered"]["found"], phase)
    test.assertIn(roundtrip["expected"], roundtrip["rendered"]["text_tail"], phase)


class TestHelperRestartLater(unittest.TestCase):
    def test_helper_restart_later(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (
            load(Path(map_path))["HELPER-RESTART-LATER"] if map_path else
            os.environ.get("HP_HELPER_RESTART_LATER_CAPTURE_DIR")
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
        self.assertEqual(scenario.get("branch"), "later")
        pre = load(capture / "primary-pre.json")
        after_a = load(capture / "after-a.json")
        pre_b = load(capture / "later-pre-b.json")
        after_b = load(capture / "after-b.json")
        final = load(capture / "later-final.json")
        window = load(capture / "post-return-window.json")
        source_hashes = load(capture / "source-hashes.json")
        deployment_before = load(capture / "deployment-before.json")
        deployment_after = load(capture / "deployment-after.json")
        state_pre = load(capture / "primary-state-pre.json")
        state_after_a = load(capture / "primary-state-after-a.json")
        state_after_b = load(capture / "primary-state-after-b.json")
        state_final = load(capture / "primary-state-final.json")
        watcher = load(capture / "watcher.json") if (capture / "watcher.json").exists() else load(capture / "watcher-final.json")
        identities = scenario["identities"]
        h_identity = identities["H"]
        j_identity = identities["J"]
        k_identity = identities["K"]
        updated_root = capture / "deployment-primary"
        updated_source = helper_source_hash(updated_root)

        # Stage 1 — stable owned server, D/H, original/client/supervisor/backing,
        # no pending cleanup or topology action.
        self.assertTrue(pre["primary_session"]["name"].startswith("hp-verify-"))
        self.assertEqual(pre["state_root"], str(Path(pre["state_root"])))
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
        self.assertTrue(source_hashes["deployment_unchanged"])
        self.assertTrue(source_hashes["deployment_matches_repo"])
        self.assertEqual(pre["helper_source"], updated_source)
        self.assertEqual(pre["repo_source"]["sha256"], updated_source["sha256"])
        self.assertEqual(pre["deployment"], str(updated_root))
        self.assertEqual(pre["helper_start_lock"].get("held"), [])
        self.assertEqual(pre["helper_start_lock"].get("waiting"), [])
        self.assertFalse(pre["acquisition_exists"])
        self.assertEqual(pre["pending_terminal_or_retirement"], [])
        for files in pre["run_files"].values():
            for forbidden in ("retirement.json", "withdrawn.json", "result.json", "failure.json",
                              "stop.json", "stop-result.json"):
                self.assertNotIn(forbidden, files)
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
            "_helper", pre["primary_session"]["socket_path"], str(Path(pre["state_root"]).parent)])
        self.assertTrue(Path(pre["helper_argv"][1]).resolve().is_relative_to(updated_root.resolve()))
        self.assertEqual(pre["state_root"], str(Path(pre["state_root"])))
        self.assertEqual(pre["run"]["origin_tab_id"], pre["origin"]["tab_id"])
        self.assertEqual(pre["run"]["workspace_id"], pre["origin"]["workspace_id"])
        self.assertEqual(pre["fixture_startup"]["pid"], identities["O"]["pid"])
        self.assertEqual(pre["fixture_startup"]["start"], identities["O"]["start"])
        self.assertTrue(pre["processes"]["helper"]["live"])
        self.assertTrue(pre["processes"]["supervisor"]["live"])
        self.assertTrue(pre["processes"]["original"]["live"])
        self.assertTrue(pre["processes"]["client"]["live"])
        self.assertTrue(pre["processes"]["control_child"])
        self.assertEqual(pre["processes"]["controller_record"]["process"], identities["C"])
        self.assertEqual(pre["processes"]["controller_record"]["pane_id"], pre["origin"]["pane_id"])
        self.assertEqual(pre["processes"]["controller_record"]["terminal_id"], pre["origin"]["terminal_id"])
        self.assertEqual(pre["processes"]["original"]["identity"], identities["O"])
        self.assertEqual(pre["processes"]["supervisor"]["identity"], identities["S"])
        self.assertEqual(pre["processes"]["client"]["identity"], identities["C"])
        check_roundtrip(self, pre["before_roundtrip"], pre["fixture_startup"], "before")
        self.assertTrue(pre["restart_shell"]["pane_id"] and pre["unrelated_shell"]["pane_id"])
        self.assertNotEqual(pre["restart_shell"]["pane_id"], pre["unrelated_shell"]["pane_id"])
        self.assertTrue(pre["rendered"]["outer_path"] and Path(pre["rendered"]["outer_path"]).exists())

        # Stage 2 — real A returns success with ready J and releases coordination.
        a = after_a
        self.assertEqual(a["command"]["status_raw"], "0")
        self.assertIn("helper restart complete", a["command"]["stdout"])
        a_attempt = a["attempt"]
        self.assertEqual(a_attempt["kind"], "restart")
        self.assertEqual(a_attempt["status"], "success")
        self.assertEqual(a_attempt["stage"], "complete")
        self.assertEqual(a_attempt["server"], f"{os.path.realpath(pre['primary_session']['socket_path'])}:"
                                             f"{pre['socket_identity']['dev']}:{pre['socket_identity']['ino']}")
        self.assertEqual(a_attempt["socket"], pre["primary_session"]["socket_path"])
        self.assertEqual(a_attempt["source"], updated_source)
        self.assertEqual(a_attempt["process"]["pid"], a["command"]["pid"])
        self.assertEqual(a_attempt["old"]["process"], h_identity)
        self.assertEqual(a_attempt["old"]["disposition"], "absent")
        self.assertEqual(a_attempt["new"]["process"], j_identity)
        self.assertEqual(a_attempt["new"]["disposition"], "live")
        a_stages = [x["stage"] for x in a_attempt["transitions"]]
        for required in ("created", "cleanup-check", "verify", "verified", "stop-requested",
                         "old-absent", "start", "readiness", "ready", "complete"):
            self.assertIn(required, a_stages)
        self.assertLess(a_stages.index("verified"), a_stages.index("old-absent"))
        self.assertLess(a_stages.index("old-absent"), a_stages.index("start"))
        self.assertLess(a_stages.index("start"), a_stages.index("readiness"))
        self.assertLess(a_stages.index("readiness"), a_stages.index("ready"))
        self.assertLess(a_stages.index("ready"), a_stages.index("complete"))
        self.assertTrue(a_attempt["old"]["process"] != a_attempt["new"]["process"])
        self.assertFalse(a["state"]["processes"]["H"]["live"])
        self.assertTrue(a["state"]["processes"]["J"]["live"])
        self.assertEqual(a["attempt_path"], str(Path(a["attempt_path"])))
        archive_a = capture / "state-archive" / "primary" / "helper-commands" / a_attempt["attempt_id"] / "attempt.json"
        self.assertTrue(archive_a.is_file())
        self.assertEqual(a["attempt_hash"], sha256(archive_a))
        self.assertEqual(a["release"]["acquisition_exists"], False)
        self.assertEqual(a["release"]["lock"].get("held"), [])
        self.assertEqual(a["release"]["lock"].get("waiting"), [])
        self.assertFalse(a["acquisition_exists"])
        self.assertTrue(a["helper_state"]["helper_live"])
        self.assertEqual(a["helper_state"]["helper"]["process"], j_identity)
        self.assertEqual([x["pid"] for x in a["helper_state"]["lifetime_lock"]["held"]], [j_identity["pid"]])
        self.assertEqual(a["helper_state"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(a["helper_state"]["fd_has_lock"])
        self.assertEqual(a["ready"]["process"], j_identity)
        self.assertEqual(a["ready"]["attempt_id"], a_attempt["attempt_id"])
        self.assertEqual(a["ready"]["server"], a_attempt["server"])
        self.assertEqual(a["ready"]["source"], updated_source)
        self.assertIsNotNone(a["ready"]["subscription_acknowledged"])
        self.assertIsNotNone(a["ready"]["initial_pass_completed"])
        self.assertLessEqual(a["ready"]["subscription_acknowledged"], a["ready"]["initial_pass_completed"])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in a["selected_helpers"]], [j_identity])
        self.assertEqual(a["attempt_paths"], [a["attempt_path"]])
        self.assertEqual(a["counter"], pre["counter"])
        check_roundtrip(self, a["roundtrip"], pre["fixture_startup"], "after-a")
        self.assertTrue(a["processes"]["original"]["live"])
        self.assertTrue(a["processes"]["supervisor"]["live"])
        self.assertTrue(a["processes"]["client"]["live"])
        check_preserved_state(self, state_after_a, state_pre, pre["origin"]["terminal_id"])

        # Stage 3 — B is a distinct later invocation after A's ownership release.
        self.assertGreater(pre_b["time_ns"], a["command"]["end_ns"])
        self.assertGreaterEqual(pre_b["time_ns"], a["command"]["end_ns"])
        self.assertFalse(pre_b["acquisition_exists"])
        self.assertEqual(pre_b["helper_start_lock"].get("held"), [])
        self.assertEqual(pre_b["helper_start_lock"].get("waiting"), [])
        self.assertEqual(pre_b["j_identity"], j_identity)
        self.assertTrue(pre_b["j_process"]["live"])
        self.assertEqual(str(pre_b["j_process"]["start"]), str(j_identity["start"]))
        self.assertEqual(pre_b["helper_state"]["helper"]["process"], j_identity)
        self.assertEqual(pre_b["attempt_paths"], [a["attempt_path"]])
        self.assertEqual(pre_b["counter"], pre["counter"])
        self.assertEqual(pre_b["pending_terminal_or_retirement"], [])

        # Stage 4/5/6 — B stops exact J, starts distinct K, reports only K ready,
        # and preserves A's successful record.
        b = after_b
        self.assertEqual(b["command"]["status_raw"], "0")
        self.assertIn("helper restart complete", b["command"]["stdout"])
        self.assertGreater(b["command"]["start_ns"], a["command"]["end_ns"])
        self.assertNotEqual(b["attempt_path"], a["attempt_path"])
        self.assertNotEqual(b["attempt"]["attempt_id"], a_attempt["attempt_id"])
        self.assertNotEqual(b["attempt"]["process"], a_attempt["process"])
        self.assertEqual(b["attempt"]["process"]["pid"], b["command"]["pid"])
        b_attempt = b["attempt"]
        self.assertEqual(b_attempt["kind"], "restart")
        self.assertEqual(b_attempt["status"], "success")
        self.assertEqual(b_attempt["stage"], "complete")
        self.assertEqual(b_attempt["server"], a_attempt["server"])
        self.assertEqual(b_attempt["socket"], a_attempt["socket"])
        self.assertEqual(b_attempt["source"], updated_source)
        self.assertEqual(b_attempt["old"]["process"], j_identity)
        self.assertEqual(b_attempt["old"]["disposition"], "absent")
        self.assertEqual(b_attempt["new"]["process"], k_identity)
        self.assertEqual(b_attempt["new"]["disposition"], "live")
        self.assertNotEqual(k_identity, j_identity)
        self.assertNotEqual(k_identity, h_identity)
        b_stages = [x["stage"] for x in b_attempt["transitions"]]
        for required in ("created", "cleanup-check", "verify", "verified", "stop-requested",
                         "old-absent", "start", "readiness", "ready", "complete"):
            self.assertIn(required, b_stages)
        self.assertLess(b_stages.index("verified"), b_stages.index("old-absent"))
        self.assertLess(b_stages.index("old-absent"), b_stages.index("start"))
        self.assertLess(b_stages.index("start"), b_stages.index("readiness"))
        self.assertLess(b_stages.index("readiness"), b_stages.index("ready"))
        self.assertLess(b_stages.index("ready"), b_stages.index("complete"))
        self.assertFalse(b["state"]["processes"]["H"]["live"])
        self.assertFalse(b["state"]["processes"]["J"]["live"])
        self.assertTrue(b["state"]["processes"]["K"]["live"])
        self.assertFalse(b["acquisition_exists"])
        self.assertEqual(b["helper_start_lock"].get("held"), [])
        self.assertEqual(b["helper_start_lock"].get("waiting"), [])
        self.assertTrue(b["helper_state"]["helper_live"])
        self.assertEqual(b["helper_state"]["helper"]["process"], k_identity)
        self.assertEqual([x["pid"] for x in b["helper_state"]["lifetime_lock"]["held"]], [k_identity["pid"]])
        self.assertEqual(b["helper_state"]["lifetime_lock"]["waiting"], [])
        self.assertTrue(b["helper_state"]["fd_has_lock"])
        self.assertEqual(b["ready"]["process"], k_identity)
        self.assertEqual(b["ready"]["attempt_id"], b_attempt["attempt_id"])
        self.assertEqual(b["ready"]["server"], b_attempt["server"])
        self.assertEqual(b["ready"]["source"], updated_source)
        self.assertIsNotNone(b["ready"]["subscription_acknowledged"])
        self.assertIsNotNone(b["ready"]["initial_pass_completed"])
        self.assertLessEqual(b["ready"]["subscription_acknowledged"], b["ready"]["initial_pass_completed"])
        self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in b["selected_helpers"]], [k_identity])
        self.assertTrue(b["a_attempt_unchanged"])
        self.assertEqual(b["a_attempt"], a_attempt)
        self.assertEqual(set(b["attempt_paths"]), {a["attempt_path"], b["attempt_path"]})
        self.assertEqual(len(b["attempt_paths"]), 2)
        self.assertEqual(b["counter"], pre["counter"])
        check_roundtrip(self, b["roundtrip"], pre["fixture_startup"], "after-b")
        self.assertTrue(b["processes"]["original"]["live"])
        self.assertTrue(b["processes"]["supervisor"]["live"])
        self.assertTrue(b["processes"]["client"]["live"])
        self.assertEqual(b["processes"]["original"]["identity"], pre["processes"]["original"]["identity"])
        self.assertEqual(b["processes"]["supervisor"]["identity"], pre["processes"]["supervisor"]["identity"])
        self.assertEqual(b["processes"]["client"]["identity"], pre["processes"]["client"]["identity"])
        check_preserved_state(self, state_after_b, state_pre, pre["origin"]["terminal_id"])
        # No overlapping helper observations: watcher sees at most one live helper.
        for record in watcher:
            self.assertLessEqual(len(record.get("helpers", [])), 1, record)

        # Stage 7 — same original/client/supervisor/backing/ordinary work; no
        # new run/tab/pane/focus/takeover/agent-stop/terminal/retirement record.
        final_processes = final["processes"]
        for role in ("supervisor", "original", "client"):
            self.assertTrue(final_processes[role]["live"], role)
            self.assertEqual(final_processes[role]["identity"], pre["processes"][role]["identity"])
        self.assertEqual(final_processes["controller_record"]["process"],
                         pre["processes"]["controller_record"]["process"])
        self.assertEqual(final_processes["control_child"], pre["processes"]["control_child"])
        for role in ("M", "U"):
            self.assertTrue(final_processes[role + "_process"]["live"], role)
            self.assertEqual(final_processes[role + "_process"]["start"], str(identities[role]["start"]))
            self.assertEqual(final_processes[role + "_process"]["pid"], identities[role]["pid"])
        self.assertEqual(topology(final_processes["public_tabs"], final_processes["public_panes"]),
                         topology(pre["processes"]["public_tabs"], pre["processes"]["public_panes"]))
        snapshot_pre = result_of(pre["processes"]["public_snapshot"]).get("snapshot", {})
        snapshot_final = result_of(final_processes["public_snapshot"]).get("snapshot", {})
        self.assertEqual(snapshot_final.get("focused_pane_id"), snapshot_pre.get("focused_pane_id"))
        check_preserved_state(self, state_final, state_pre, pre["origin"]["terminal_id"])
        for state in (state_after_a, state_after_b, state_final):
            for role in ("O", "S", "C", "X"):
                self.assertTrue(state["processes"][role]["live"], role)
                self.assertEqual(state["processes"][role]["identity"], state_pre["processes"][role]["identity"])
            self.assertFalse(state["processes"]["H"]["live"])
            for forbidden in ("result.json", "failure.json", "stop.json", "withdrawn.json", "retirement.json"):
                self.assertNotIn(forbidden, state["run_files"])
        self.assertTrue(state_after_a["processes"]["J"]["live"])
        self.assertEqual(state_after_a["processes"]["J"]["identity"], j_identity)
        for state in (state_after_b, state_final):
            self.assertFalse(state["processes"]["J"]["live"])
            self.assertTrue(state["processes"]["K"]["live"])
            self.assertEqual(state["processes"]["K"]["identity"], k_identity)
        self.assertEqual(final["counter"], pre["counter"])
        self.assertEqual(set(final["attempt_paths"]), {a["attempt_path"], b["attempt_path"]})
        self.assertEqual(len(final["attempt_paths"]), 2)

        # Stage 8 — truthful private durable A/B records and paths.
        for record, path, attempt_id in ((after_a, Path(a["attempt_path"]), a_attempt["attempt_id"]),
                                         (after_b, Path(b["attempt_path"]), b_attempt["attempt_id"])):
            self.assertTrue(path.is_absolute())
            self.assertEqual(path.parent.name, attempt_id)
            self.assertEqual(path.parent.parent.name, "helper-commands")
            self.assertTrue(str(path).startswith(str(Path(pre["state_root"])) + "/"))
            self.assertEqual(record["attempt_stat"]["file_mode"], "0o600")
            self.assertEqual(record["attempt_stat"]["dir_mode"], "0o700")
            self.assertEqual(record["attempt_stat"]["commands_mode"], "0o700")
            self.assertEqual(record["attempt_stat"]["uid"], os.getuid())
            disclosure = record["path_disclosure"]
            self.assertEqual(set(disclosure), {"attempt", "helper_log", "reconcile_status", "helper_ready"})
            for key, item in disclosure.items():
                self.assertTrue(Path(item["path"]).is_absolute())
                if item["exists"]:
                    self.assertEqual(item["mode"], "0o600" if item["is_file"] else "0o700")
                    self.assertEqual(item["uid"], os.getuid())
            self.assertEqual(disclosure["attempt"]["path"], str(path))
            self.assertEqual(record["attempt"]["status"], "success")
            self.assertEqual(record["attempt"]["stage"], "complete")
            self.assertIsNone(record["attempt"].get("reason"))
            self.assertNotIn("traceback", record["attempt"])
            self.assertNotIn("HelperBusy", json.dumps(record["attempt"]))
            self.assertNotIn("interrupted", json.dumps(record["attempt"]))
        self.assertEqual(a_attempt["paths"]["attempt"], a["attempt_path"])
        self.assertEqual(b_attempt["paths"]["attempt"], b["attempt_path"])
        self.assertEqual(a_attempt["paths"]["helper_log"], str(Path(pre["state_root"]) / "helper.log"))
        self.assertEqual(b_attempt["paths"]["helper_log"], str(Path(pre["state_root"]) / "helper.log"))

        # Stage 9 — post-success window: K remains exact ready helper/lock owner,
        # no third attempt/helper/retry.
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
            self.assertEqual(set(sample["attempt_paths"]), {a["attempt_path"], b["attempt_path"]})
            self.assertEqual(len(sample["attempt_paths"]), 2)
            self.assertEqual([{"pid": x["pid"], "start": x["start"]} for x in sample["selected_helpers"]], [k_identity])
        self.assertTrue(final["state"]["processes"]["K"]["live"])
        self.assertEqual(final["state"]["processes"]["K"]["identity"], k_identity)
        self.assertEqual(final["helper_state"]["helper"]["process"], k_identity)
        self.assertEqual(final["helper_record"]["process"], k_identity)
        self.assertEqual(final["ready"]["attempt_id"], b_attempt["attempt_id"])
        self.assertEqual(set(final["attempt_paths"]), {a["attempt_path"], b["attempt_path"]})
        self.assertEqual(len(final["attempt_paths"]), 2)

        # Stage 10 — stable deployment/source across both handoffs; J/K from D.
        self.assertEqual(a_attempt["source"], updated_source)
        self.assertEqual(b_attempt["source"], updated_source)
        self.assertEqual(a["ready"]["source"], updated_source)
        self.assertEqual(b["ready"]["source"], updated_source)
        self.assertEqual(final["helper_source"], updated_source)
        self.assertEqual(pre["deployment_manifest"], deployment_after)
        self.assertEqual(a["helper_state"]["process"]["argv"][1], str(updated_root / ".local" / "bin" / "hp"))
        self.assertTrue(Path(b["helper_state"]["process"]["argv"][1]).resolve().is_relative_to(updated_root.resolve()))
        self.assertFalse(final["acquisition_exists"])


def proc_live(identity_value):
    try:
        raw = Path(f"/proc/{int(identity_value['pid'])}/stat").read_text()
        fields = raw[raw.rfind(")") + 2:].split()
        return bool(fields and fields[0] != "Z" and fields[19] == str(identity_value["start"]))
    except (OSError, ValueError, KeyError, IndexError):
        return False


if __name__ == "__main__":
    unittest.main()
