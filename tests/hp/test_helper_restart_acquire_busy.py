"""HELPER-RESTART-ACQUIRE-BUSY: ordinary acquisition owns first; restart busy; later restart succeeds."""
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
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict) and "result" in raw:
        raw = raw["result"]
    return raw


def helper_source_hash(root: Path) -> dict:
    launcher = (root / ".local" / "bin" / "hp").resolve()
    library = root / ".local" / "share" / "hp" / "hp_lib"
    digest = hashlib.sha256()
    for path in [launcher, *sorted(library.glob("*.py"))]:
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return {"launcher": str(launcher), "sha256": digest.hexdigest()}


def topology_ids(raw_tabs, raw_panes):
    tabs = {(t.get("tab_id"), t.get("workspace_id")) for t in result_of(raw_tabs).get("tabs", [])}
    panes = {(p.get("pane_id"), p.get("terminal_id"), p.get("tab_id"), p.get("workspace_id"))
             for p in result_of(raw_panes).get("panes", [])}
    return tabs, panes


def topology_from_snapshot(snapshot):
    return topology_ids(snapshot["public_tabs"], snapshot["public_panes"])


def check_roundtrip(test, roundtrip, original_identity, phase):
    test.assertEqual(roundtrip["received"]["nonce"], roundtrip["nonce"], phase)
    test.assertEqual(roundtrip["received"]["pid"], original_identity["pid"], phase)
    test.assertEqual(roundtrip["received"]["start"], str(original_identity["start"]), phase)
    test.assertEqual(roundtrip["received"]["response"], roundtrip["expected"], phase)
    test.assertTrue(roundtrip["rendered"]["found"], phase)
    test.assertIn(roundtrip["expected"], roundtrip["rendered"]["text_tail"], phase)


def check_preserved_state(test, state, baseline, origin_host_options):
    test.assertEqual(state["run_id"], baseline["run_id"])
    test.assertEqual(state["controller"], baseline["controller"])
    test.assertEqual(state["ready"], baseline["ready"])
    test.assertEqual({k: v for k, v in state["run"].items() if k != "origin_hosts"},
                     {k: v for k, v in baseline["run"].items() if k != "origin_hosts"})
    if "origin_hosts" in state["run"]:
        allowed = {frozenset(option) for option in origin_host_options}
        test.assertIn(frozenset(state["run"]["origin_hosts"]), allowed)
    expected_files = set(baseline["run_files"])
    actual_files = set(state["run_files"])
    test.assertTrue(expected_files.issubset(actual_files), (expected_files, actual_files))
    test.assertTrue(actual_files.issubset(expected_files | {"origin-status.json"}),
                    (actual_files, expected_files))
    for name, record in baseline["file_hashes"].items():
        if name in ("run.json", "origin-status.json"):
            continue
        test.assertEqual(state["file_hashes"].get(name), record, name)


class TestHelperRestartAcquireBusy(unittest.TestCase):
    def test_helper_restart_acquire_busy(self):
        map_path = os.environ.get("HP_HELPER_RESTART_CAPTURE_MAP")
        capture_value = (
            load(Path(map_path))["HELPER-RESTART-ACQUIRE-BUSY"] if map_path else
            os.environ.get("HP_HELPER_RESTART_ACQUIRE_BUSY_CAPTURE_DIR")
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
        self.assertEqual(scenario.get("branch"), "acquire-busy")

        source_root = cap if (cap / "source-pre.json").exists() else cap.parent.parent
        source_pre = load(source_root / "source-pre.json")
        source_post = load(source_root / "source-post.json")
        self.assertEqual(source_pre, source_post)
        for rel in (".local/bin/hp", ".local/share/hp/hp_lib/helper.py",
                    ".local/share/hp/hp_lib/cli.py", ".local/share/hp/hp_lib/reconcile.py",
                    "tests/hp/helper_restart_acquire_gate/sitecustomize.py",
                    "tests/hp/helper_restart_acquire_busy_driver.py",
                    "tests/hp/test_helper_restart_acquire_busy.py"):
            self.assertIn(rel, source_pre["files"], rel)
            path = Path.cwd() / rel
            self.assertTrue(path.is_file(), rel)
            self.assertEqual(sha256(path), source_pre["files"][rel]["sha256"], rel)

        deployment_old = load(cap / "deployment-old.json")
        deployment_updated = load(cap / "deployment-updated.json")
        deployment_after = load(cap / "deployment-after.json")
        old_files = scenario["deployments"]["primary_old"]["files"]
        updated_files = scenario["deployments"]["primary_updated"]["files"]
        self.assertTrue(old_files and updated_files)
        self.assertNotIn(".local/share/hp/hp_lib/helper.py", old_files)
        self.assertIn(".local/share/hp/hp_lib/helper.py", updated_files)
        self.assertNotEqual(old_files, updated_files)
        self.assertEqual(scenario["deployments"]["primary_updated"], deployment_updated)
        self.assertEqual(deployment_updated, deployment_after)
        self.assertEqual(deployment_old["primary_old"],
                         scenario["deployments"]["primary_old"])
        self.assertEqual(deployment_old["old_source_snapshot"],
                         scenario["deployments"]["old_source_snapshot"])
        updated_root = cap / "deployment-primary"
        for rel, record in updated_files.items():
            path = updated_root / rel
            self.assertTrue(path.is_file(), rel)
            self.assertEqual(sha256(path), record["sha256"], rel)
            self.assertEqual(oct(path.stat().st_mode & 0o777), record["mode"], rel)
            if rel in source_pre["files"]:
                self.assertEqual(record["sha256"], source_pre["files"][rel]["sha256"], rel)
        updated_source = helper_source_hash(updated_root)
        self.assertEqual(updated_source["sha256"], helper_source_hash(Path.cwd())["sha256"])
        binding_path = cap / "deployment-binding.json"
        if not binding_path.exists():
            binding_path = source_root / "deployment-binding.json"
        binding = load(binding_path)
        self.assertTrue(binding["matches"])
        self.assertEqual(binding["deployment"], str(updated_root))
        source_before = load(cap / "source-before.json")
        source_after = load(cap / "source-after.json")
        self.assertEqual(source_before["deployment"], updated_source)
        self.assertEqual(source_after["deployment"], updated_source)
        self.assertTrue(source_before["deployment_matches_repo"])
        self.assertTrue(source_after["deployment_matches_repo"])
        self.assertEqual(source_after["repo"]["sha256"], updated_source["sha256"])

        pre = load(cap / "primary-pre.json")
        dead = load(cap / "helper-dead-precondition.json")
        held = load(cap / "ordinary-held.json")
        held_processes = load(cap / "ordinary-held-processes.json")
        held_roundtrip = load(cap / "ordinary-held-roundtrip.json")
        rb_command = load(cap / "restart-b-command.json")
        rb_busy = load(cap / "restart-b-busy.json")
        busy_state = load(cap / "primary-state-busy.json")
        acquire_release = load(cap / "acquire-release.json")
        gate_released = load(cap / "ordinary-gate-released.json")
        ordinary_post = load(cap / "ordinary-post.json")
        state_ordinary = load(cap / "primary-state-ordinary.json")
        state_new_run = load(cap / "primary-state-new-run.json")
        launch_roundtrip = load(cap / "ordinary-launch-roundtrip.json")
        rb2_pre_spawn = load(cap / "restart-c-pre-spawn.json")
        rb2_pre_processes = load(cap / "restart-c-pre-spawn-processes.json")
        rb2_command = load(cap / "restart-c-command.json")
        final = load(cap / "final.json")
        state_pre = load(cap / "primary-state-pre.json")
        state_held = load(cap / "primary-state-held.json")
        state_final = load(cap / "primary-state-final.json")
        state_new_final = load(cap / "primary-state-new-final.json")
        final_roundtrip_original = load(cap / "final-original-roundtrip.json")
        final_roundtrip_new = load(cap / "final-new-roundtrip.json")

        identities = scenario["identities"]
        a_identity = identities["A"]
        s_identity = identities["S"]
        c_identity = identities["C"]
        x_identity = identities["X"]
        h_identity = identities["H"]
        j_identity = identities["J"]
        k_identity = identities["K"]
        r0_identity = identities["R0"]
        rb_identity = identities["RB"]
        rb2_identity = identities["RB2"]
        c2_orig = identities["C2_ORIG"]
        s_c = identities["S_C"]
        c_client = identities["C_CLIENT"]
        c2_x = identities["C2_X"]
        for value in (a_identity, s_identity, c_identity, x_identity, h_identity, j_identity,
                      k_identity, r0_identity, rb_identity, rb2_identity, c2_orig,
                      s_c, c_client, c2_x):
            self.assertTrue(value and value.get("pid") and value.get("start"), value)
        self.assertEqual(len({(v["pid"], v["start"]) for v in (h_identity, j_identity, k_identity,
                                                               r0_identity, rb_identity, rb2_identity)}), 6)
        self.assertNotEqual(j_identity, k_identity)
        self.assertNotEqual(h_identity, j_identity)

        # Stage 1: stable candidate/server and established original runtime with old H absent.
        self.assertTrue(pre["primary_session"]["name"].startswith("hp-verify-"))
        self.assertEqual(pre["state_root"], str(Path(pre["state_root"])))
        self.assertEqual(pre["launch_shell"]["tab_id"].split(":")[0], pre["origin"]["workspace_id"])
        self.assertEqual(pre["restart_shell"]["tab_id"].split(":")[0], pre["origin"]["workspace_id"])
        self.assertNotEqual(pre["origin"]["tab_id"], pre["launch_shell"]["tab_id"])
        self.assertNotEqual(pre["origin"]["tab_id"], pre["restart_shell"]["tab_id"])
        self.assertNotEqual(pre["launch_shell"]["pane_id"], pre["restart_shell"]["pane_id"])
        self.assertNotEqual(pre["launch_shell"]["terminal_id"], pre["restart_shell"]["terminal_id"])
        self.assertTrue(pre["launch_shell"]["process"] and pre["launch_shell"]["process"]["start"])
        self.assertTrue(pre["restart_shell"]["process"] and pre["restart_shell"]["process"]["start"])
        self.assertNotEqual(pre["real_socket_identity"]["ino"], 0)
        self.assertTrue(pre["control_env_pre"]["all_absent"])
        for role, process_key in (("A", "original"), ("S", "supervisor"), ("C", "client")):
            self.assertTrue(pre["processes"][process_key]["live"], role)
            self.assertEqual(pre["processes"][process_key]["identity"], identities[role])
        self.assertTrue(pre["processes"]["control_child"])
        self.assertEqual(pre["processes"]["controller_record"]["process"], c_identity)
        self.assertEqual(pre["fixture_startup"]["pid"], a_identity["pid"])
        self.assertEqual(pre["fixture_startup"]["start"], a_identity["start"])
        self.assertTrue(pre["fixture_startup"]["stdin_isatty"])
        self.assertTrue(pre["fixture_startup"]["stdout_isatty"])
        check_roundtrip(self, pre["before_roundtrip"], a_identity, "before")
        self.assertEqual(pre["dead_precondition"], dead)
        self.assertEqual(dead["h_identity"], h_identity)
        self.assertTrue(dead["h_live_after"] is False)
        self.assertFalse(dead["helper_inspection"]["helper_live"])
        self.assertEqual(dead["helper_inspection"]["lifetime_lock"].get("held"), [])
        self.assertEqual(dead["helper_inspection"]["lifetime_lock"].get("waiting"), [])
        self.assertEqual(dead["selected_helper_processes"], [])
        self.assertFalse(dead["acquisition_exists"])
        self.assertEqual(dead["acquisition"], None)
        self.assertEqual(dead["pending_terminal_or_retirement"], [])
        self.assertEqual(pre["counter"], 1)
        self.assertEqual(len(pre["run_id"]), 32)

        # Stage 2: real ordinary acquisition owns startup while J starts; restart arrives during it.
        self.assertEqual(held["r0_identity"], r0_identity)
        self.assertEqual(held["gate"]["process"], r0_identity)
        self.assertEqual(held["gate"]["child_process"], j_identity)
        self.assertEqual(held["gate"]["argv"][1:3], ["run", str(Path.cwd() / "tests" / "hp" / "helper_restart_fixture.py")])
        self.assertTrue(held["r0_process"]["live"])
        self.assertTrue(held["j_process"]["live"])
        self.assertFalse(held["h_live"])
        self.assertEqual(held["acquisition"]["kind"], "ordinary")
        self.assertEqual(held["acquisition"]["process"], r0_identity)
        self.assertIsNone(held["acquisition"]["attempt_id"])
        self.assertIsNone(held["acquisition"]["attempt_path"])
        self.assertEqual([x["pid"] for x in held["helper_start_lock"]["held"]], [r0_identity["pid"]])
        self.assertEqual(held["helper_start_lock"]["waiting"], [])
        self.assertEqual([x["pid"] for x in held["selected_helpers"]], [j_identity["pid"]])
        self.assertIn((held["helper_inspection"]["helper"] or {}).get("process"),
                      (None, h_identity, j_identity), held["helper_inspection"])
        if held["helper_inspection"]["helper_live"]:
            self.assertEqual((held["helper_inspection"]["helper"] or {}).get("process"), j_identity)
        self.assertEqual(held["counter"], pre["counter"])
        self.assertEqual(held["runs"], [pre["run_id"]])
        self.assertEqual(set(held["run_files"][pre["run_id"]]),
                         set(state_pre["run_files"]) | {"output.sock"})
        self.assertEqual(held["fixture_record_files"], [])
        self.assertEqual(held["attempt_paths"], [])
        held_topo = topology_ids(held["topology"]["tabs"], held["topology"]["panes"])
        pre_topo = topology_from_snapshot(pre["processes"])
        self.assertEqual(held_topo, pre_topo)
        self.assertEqual(topology_from_snapshot(held_processes), pre_topo)
        check_preserved_state(self, state_held, state_pre, [[pre["origin"]["terminal_id"]]])
        for role in ("A", "S", "C", "X"):
            self.assertTrue(state_held["processes"][role]["live"], role)
            self.assertEqual(state_held["processes"][role]["identity"], identities[role])
        check_roundtrip(self, held_roundtrip, a_identity, "held")
        self.assertGreater(rb_command["start_ns"], held["gate_entry_ns"])
        self.assertLess(rb_command["end_ns"], acquire_release["time_ns"])
        self.assertTrue(rb_command["returned_before_release"])
        self.assertFalse(rb_busy["release_exists"])

        # Stage 3: RB busy without interruption; R0/J complete ordinary launch and interaction.
        self.assertEqual(str(rb_command["status_raw"]).strip(), "1")
        self.assertGreater(rb_command["end_ns"], rb_command["start_ns"])
        self.assertLess(rb_command["end_ns"] - rb_command["start_ns"], 8_000_000_000)
        self.assertIn("helper acquisition/restart busy", rb_command["stderr"].lower())
        self.assertIn("active acquisition:", rb_command["stderr"])
        self.assertIn(str(held["acquisition"]["process"]["pid"]), rb_command["stderr"])
        self.assertIn(rb_command["attempt_path"], rb_command["stderr"])
        self.assertNotIn("helper restart complete", rb_command["stdout"].lower())
        self.assertTrue(rb_command["gate_loaded"])
        event_types = {x.get("event") for x in rb_command["gate_events"]}
        self.assertEqual(event_types, {"gate-loaded"})
        self.assertEqual(rb_command["gate_loaded"]["process"], rb_identity)
        self.assertEqual(rb_command["attempt_path"], rb_busy["rb_attempt_path"])
        self.assertEqual(rb_command["attempt_hash"], rb_busy["rb_attempt_hash"])
        self.assertEqual(rb_command["attempt"], rb_busy["rb_attempt"])
        self.assertEqual(rb_busy["rb_identity"], rb_identity)
        for proc in (rb_busy["rb_process"], rb_command["pid_process_after"]):
            self.assertTrue(proc is None or str(proc["start"]) == str(rb_identity["start"]))
        rb_attempt = rb_busy["rb_attempt"]
        self.assertTrue(Path(rb_command["attempt_path"]).is_absolute())
        self.assertEqual(Path(rb_command["attempt_path"]).parent.parent.parent, Path(pre["state_root"]))
        self.assertEqual(rb_attempt["kind"], "restart")
        self.assertEqual(rb_attempt["status"], "failed")
        self.assertEqual(rb_attempt["stage"], "created")
        self.assertEqual(rb_attempt["reason"],
                         "helper acquisition/restart busy; retry explicitly after it finishes")
        self.assertEqual(rb_attempt["active_owner"], held["acquisition"])
        self.assertEqual(rb_attempt["process"], rb_identity)
        self.assertEqual(rb_attempt["socket"], pre["primary_session"]["socket_path"])
        expected_server = f"{os.path.realpath(pre['primary_session']['socket_path'])}:"\
                          f"{pre['real_socket_identity']['dev']}:{pre['real_socket_identity']['ino']}"
        self.assertEqual(rb_attempt["server"], expected_server)
        self.assertEqual(rb_attempt["source"], updated_source)
        self.assertIsNone(rb_attempt.get("old"))
        self.assertIsNone(rb_attempt.get("new"))
        self.assertNotIn("traceback", rb_attempt)
        transitions = [x["stage"] for x in rb_attempt["transitions"]]
        self.assertTrue(transitions)
        self.assertEqual(set(transitions), {"created"})
        disclosure = rb_busy["rb_path_disclosure"]
        self.assertEqual(set(disclosure), {"attempt", "helper_log", "reconcile_status", "helper_ready"})
        for key, record in disclosure.items():
            self.assertTrue(Path(record["path"]).is_absolute(), key)
            self.assertEqual(record["path"], rb_attempt["paths"][key])
            if record["exists"]:
                self.assertEqual(record["mode"], "0o600" if record["is_file"] else "0o700", key)
                self.assertEqual(record["uid"], os.getuid(), key)
            else:
                self.assertIn(f"{key}: {record['path']} (not available)", rb_command["stderr"])
        stat = rb_busy["rb_attempt_stat"]
        self.assertEqual(stat["file_mode"], "0o600")
        self.assertEqual(stat["dir_mode"], "0o700")
        self.assertEqual(stat["commands_mode"], "0o700")
        self.assertEqual(stat["uid"], os.getuid())
        for forbidden in ("environment", "prompt", "stdout", "stderr"):
            self.assertNotIn(forbidden, rb_attempt)
        serialized_rb = json.dumps(rb_attempt)
        for roundtrip in (pre["before_roundtrip"], held_roundtrip, rb_busy["roundtrip"]):
            self.assertNotIn(roundtrip["nonce"], serialized_rb)
            self.assertNotIn(roundtrip["expected"], serialized_rb)
            self.assertNotIn(roundtrip["nonce"], rb_command["stderr"])
        self.assertEqual(rb_busy["acquisition"], held["acquisition"])
        self.assertEqual([x["pid"] for x in rb_busy["helper_start_lock"]["held"]],
                         [x["pid"] for x in held["helper_start_lock"]["held"]])
        self.assertEqual(rb_busy["helper_start_lock"]["waiting"], [])
        self.assertIn((rb_busy["helper_record"] or {}).get("process"), (h_identity, j_identity))
        if rb_busy["helper_state"]["helper_live"]:
            self.assertEqual(rb_busy["helper_state"]["helper"]["process"], j_identity)
        self.assertEqual([x["pid"] for x in rb_busy["selected_helpers"]], [j_identity["pid"]])
        self.assertFalse(rb_busy["h_live"])
        self.assertTrue(rb_busy["j_process"]["live"])
        self.assertEqual(rb_busy["counter"], held["counter"])
        self.assertEqual(rb_busy["runs"], held["runs"])
        self.assertEqual(rb_busy["run_files"], held["run_files"])
        self.assertEqual(rb_busy["fixture_record_files"], [])
        self.assertEqual(topology_ids(rb_busy["topology"]["tabs"], rb_busy["topology"]["panes"]),
                         held_topo)
        self.assertEqual(topology_from_snapshot(rb_busy["processes"]), pre_topo)
        self.assertEqual(set(rb_busy["attempt_paths"]),
                         {rb_command["attempt_path"]})
        check_preserved_state(self, rb_busy["state"], state_held,
                              [[pre["origin"]["terminal_id"]]])
        for role in ("A", "S", "C", "X"):
            self.assertTrue(rb_busy["state"]["processes"][role]["live"], role)
            self.assertEqual(rb_busy["state"]["processes"][role]["identity"], identities[role])
        check_roundtrip(self, rb_busy["roundtrip"], a_identity, "after-busy")

        # Ordinary gate release and normal launch/admission/interaction.
        self.assertEqual(rb2_pre_spawn["rb2_identity"], rb2_identity)
        self.assertEqual(gate_released["process"], r0_identity)
        self.assertEqual(gate_released["child_process"]["pid"], j_identity["pid"])
        self.assertGreater(gate_released["time_ns"], acquire_release["time_ns"])
        self.assertEqual(gate_released["child_process"]["start"], j_identity["start"])
        self.assertEqual(ordinary_post["r0_identity"], r0_identity)
        self.assertTrue(ordinary_post["r0_process"] is not None)
        self.assertEqual(str(ordinary_post["r0_process"]["start"]), str(r0_identity["start"]))
        self.assertTrue(ordinary_post["r0_process"]["live"])
        self.assertEqual(c_client, r0_identity)
        self.assertEqual(ordinary_post["j_identity"], j_identity)
        self.assertTrue(ordinary_post["j_process"]["live"])
        self.assertFalse(ordinary_post["h_live"])
        self.assertFalse(ordinary_post["acquisition_exists"])
        self.assertEqual(ordinary_post["acquisition"], None)
        self.assertEqual(ordinary_post["helper_start_lock"]["held"], [])
        self.assertEqual(ordinary_post["helper_start_lock"]["waiting"], [])
        self.assertTrue(ordinary_post["helper_state"]["helper_live"])
        self.assertEqual(ordinary_post["helper_state"]["helper"]["process"], j_identity)
        self.assertEqual(ordinary_post["helper_record"]["process"], j_identity)
        self.assertEqual(ordinary_post["helper_ready"]["process"], j_identity)
        self.assertIsNone(ordinary_post["helper_ready"].get("attempt_id"))
        self.assertEqual(ordinary_post["helper_ready"]["source"], updated_source)
        self.assertTrue(ordinary_post["helper_ready"]["subscription_acknowledged"])
        self.assertTrue(ordinary_post["helper_ready"]["initial_pass_completed"])
        self.assertEqual([x["pid"] for x in ordinary_post["selected_helpers"]], [j_identity["pid"]])
        self.assertEqual(ordinary_post["helper_state"]["lifetime_lock"]["held"][0]["pid"],
                         j_identity["pid"])
        self.assertEqual(ordinary_post["j_ready"]["ready"]["process"], j_identity)
        self.assertEqual(ordinary_post["j_ready"]["expected_server"], expected_server)
        c_run = ordinary_post["c_run"]
        self.assertNotEqual(c_run["run_id"], pre["run_id"])
        self.assertEqual(c_run["run"]["origin_tab_id"], pre["launch_shell"]["tab_id"])
        self.assertEqual(c_run["run"]["id"], c_run["run_id"])
        self.assertEqual(c_run["ready"]["child"]["pid"], c2_orig["pid"])
        self.assertEqual(str(c_run["ready"]["child"]["start"]), str(c2_orig["start"]))
        self.assertEqual(c_run["startup"]["pid"], c2_orig["pid"])
        self.assertEqual(c_run["startup"]["start"], c2_orig["start"])
        self.assertTrue(c_run["startup"]["stdin_isatty"])
        self.assertTrue(c_run["startup"]["stdout_isatty"])
        self.assertEqual(c_run["ready"]["supervisor"], s_c)
        self.assertEqual(c_run["controller"]["process"], c_client)
        self.assertEqual(c_run["controller"]["pane_id"], pre["launch_shell"]["pane_id"])
        self.assertEqual(c_run["controller"]["terminal_id"], pre["launch_shell"]["terminal_id"])
        self.assertEqual(ordinary_post["identities"]["C2_ORIG"], c2_orig)
        self.assertEqual(ordinary_post["identities"]["S_C"], s_c)
        self.assertEqual(ordinary_post["identities"]["C_CLIENT"], c_client)
        self.assertEqual(ordinary_post["identities"]["C2_X"], c2_x)
        self.assertEqual(sorted(ordinary_post["runs"]), sorted([pre["run_id"], c_run["run_id"]]))
        self.assertEqual(ordinary_post["counter"], pre["counter"] + 1)
        self.assertEqual(len(ordinary_post["fixture_launch_files"]) > 0, True)
        self.assertTrue(any(name.endswith("startup.json") for name in ordinary_post["fixture_launch_files"]))
        check_preserved_state(self, ordinary_post["state_original"], state_pre,
                              [[pre["origin"]["terminal_id"]]])
        for role in ("A", "S", "C", "X"):
            self.assertTrue(ordinary_post["state_original"]["processes"][role]["live"], role)
            self.assertEqual(ordinary_post["state_original"]["processes"][role]["identity"], identities[role])
        for role in ("C2_ORIG", "S_C", "C_CLIENT", "C2_X"):
            self.assertTrue(ordinary_post["state_new"]["processes"][role]["live"], role)
            self.assertEqual(ordinary_post["state_new"]["processes"][role]["identity"], identities[role])
        check_roundtrip(self, launch_roundtrip, c2_orig, "launch")
        check_roundtrip(self, ordinary_post["roundtrip_original"], a_identity, "after-ordinary")
        self.assertGreaterEqual(ordinary_post["counter"], 2)

        # Stage 4: later distinct explicit restart replaces J with ready K while agents stay active.
        self.assertEqual(rb2_pre_spawn["rb2_identity"], rb2_identity)
        gate_proc = rb2_pre_spawn["gate"]["process"]
        self.assertEqual(gate_proc["pid"], rb2_identity["pid"])
        self.assertEqual(str(gate_proc["start"]), str(rb2_identity["start"]))
        self.assertTrue(rb2_pre_spawn["rb2_process"]["live"])
        self.assertFalse(rb2_pre_spawn["j_live"])
        self.assertTrue(rb2_pre_spawn["j_process"] is None or not rb2_pre_spawn["j_process"]["live"])
        self.assertEqual(rb2_pre_spawn["selected_helpers"], [])
        self.assertEqual(rb2_pre_spawn["lifetime_lock"].get("held"), [])
        self.assertEqual(rb2_pre_spawn["lifetime_lock"].get("waiting"), [])
        self.assertEqual([x["pid"] for x in rb2_pre_spawn["helper_start_lock"]["held"]],
                         [rb2_identity["pid"]])
        self.assertEqual(rb2_pre_spawn["acquisition"]["kind"], "restart")
        self.assertEqual(rb2_pre_spawn["acquisition"]["process"], rb2_identity)
        self.assertEqual(rb2_pre_spawn["acquisition"]["attempt_path"],
                         rb2_pre_spawn["attempt_path"])
        self.assertTrue(rb2_pre_spawn["acquisition_exists"])
        self.assertEqual(rb2_pre_spawn["attempt_path"], rb2_command["attempt_path"])
        self.assertEqual(rb2_pre_spawn["attempt_hash"], rb2_command["attempt_pre_hash"])
        self.assertEqual(rb2_pre_spawn["attempt"]["kind"], "restart")
        self.assertEqual(rb2_pre_spawn["attempt"]["status"], "running")
        self.assertIn(rb2_pre_spawn["attempt"]["stage"], ("start", "readiness"))
        self.assertEqual(rb2_pre_spawn["attempt"]["old"]["process"], j_identity)
        self.assertEqual(rb2_pre_spawn["attempt"]["old"]["disposition"], "absent")
        self.assertEqual(rb2_pre_spawn["helper_record"]["process"], j_identity)
        self.assertNotEqual(rb2_command["attempt_path"], rb_command["attempt_path"])
        self.assertEqual(str(rb2_command["status_raw"]).strip(), "0")
        self.assertIn("helper restart complete", rb2_command["stdout"].lower())
        self.assertNotIn("failed", rb2_command["stderr"].lower())
        entered_proc = rb2_command["gate_entered"]["process"]
        self.assertEqual(entered_proc["pid"], rb2_identity["pid"])
        self.assertEqual(str(entered_proc["start"]), str(rb2_identity["start"]))
        self.assertTrue(rb2_command["gate_released"])
        rb2_after = rb2_command["pid_process_after"]
        self.assertTrue(rb2_after is None or str(rb2_after["start"]) == str(rb2_identity["start"]))
        rb2_attempt = rb2_command["attempt"]
        self.assertEqual(rb2_attempt["kind"], "restart")
        self.assertEqual(rb2_attempt["status"], "success")
        self.assertEqual(rb2_attempt["stage"], "complete")
        self.assertEqual(rb2_attempt["old"]["process"], j_identity)
        self.assertEqual(rb2_attempt["old"]["disposition"], "absent")
        self.assertEqual(rb2_attempt["new"]["process"], k_identity)
        self.assertEqual(rb2_attempt["new"]["disposition"], "live")
        self.assertNotIn("traceback", rb2_attempt)
        self.assertEqual(rb2_attempt["process"], rb2_identity)
        self.assertEqual(rb2_attempt["server"], expected_server)
        self.assertEqual(rb2_attempt["socket"], pre["primary_session"]["socket_path"])
        self.assertEqual(rb2_attempt["source"], updated_source)
        self.assertEqual(rb2_command["k_identity"], k_identity)
        self.assertTrue(rb2_command["k_live"])
        self.assertTrue(rb2_command["k_process"]["live"])
        self.assertEqual(rb2_command["k_process"]["pid"], final["k_process"]["pid"])
        self.assertEqual(str(rb2_command["k_process"]["start"]), str(final["k_process"]["start"]))
        self.assertIsNotNone(rb2_command["k_ready"])
        k_ready = rb2_command["k_ready"]
        self.assertEqual(k_ready["ready"]["process"], k_identity)
        self.assertEqual(k_ready["ready"]["attempt_id"], rb2_attempt["attempt_id"])
        self.assertEqual(k_ready["ready"]["server"], expected_server)
        self.assertEqual(k_ready["ready"]["source"], updated_source)
        self.assertTrue(k_ready["ready"]["subscription_acknowledged"])
        self.assertTrue(k_ready["ready"]["initial_pass_completed"])
        stages_order = [x["stage"] for x in rb2_attempt["transitions"]]
        order_required = ["verify", "verified", "stop-requested", "old-absent", "start",
                          "readiness", "ready", "complete"]
        positions = [stages_order.index(name) for name in order_required]
        self.assertEqual(positions, sorted(positions))
        rb2_stat = rb2_command["attempt_stat"]
        self.assertEqual(rb2_stat["file_mode"], "0o600")
        self.assertEqual(rb2_stat["dir_mode"], "0o700")
        self.assertEqual(rb2_stat["commands_mode"], "0o700")
        self.assertEqual(rb2_stat["uid"], os.getuid())
        rb2_disclosure = rb2_command["path_disclosure"]
        self.assertEqual(set(rb2_disclosure), {"attempt", "helper_log", "reconcile_status", "helper_ready"})
        for key, record in rb2_disclosure.items():
            self.assertTrue(Path(record["path"]).is_absolute(), key)
            self.assertEqual(record["path"], rb2_attempt["paths"][key])
            if record["exists"]:
                self.assertEqual(record["mode"], "0o600" if record["is_file"] else "0o700", key)
                self.assertEqual(record["uid"], os.getuid(), key)
        archived_busy = cap / "state-archive" / "primary" / "helper-commands" / rb_attempt["attempt_id"] / "attempt.json"
        self.assertTrue(archived_busy.is_file())
        self.assertEqual(sha256(archived_busy), rb_busy["rb_attempt_hash"])

        for role in ("R0", "RB", "RB2"):
            self.assertNotEqual(identities[role]["pid"], identities["A"]["pid"])
        self.assertTrue(final["rb_busy_attempt_unchanged"])
        self.assertEqual(final["rb_busy_attempt_hash"], rb_busy["rb_attempt_hash"])
        self.assertEqual(final["rb2_attempt_path"], rb2_command["attempt_path"])
        self.assertTrue(final["k_live"])
        self.assertTrue(final["k_process"]["live"])
        self.assertEqual(final["helper_state"]["helper"]["process"], k_identity)
        self.assertEqual(final["helper_record"]["process"], k_identity)
        self.assertEqual(final["helper_ready"]["process"], k_identity)
        self.assertEqual(final["helper_ready"]["attempt_id"], rb2_attempt["attempt_id"])
        self.assertEqual(final["helper_ready"]["source"], updated_source)
        self.assertEqual(final["helper_state"]["lifetime_lock"]["held"][0]["pid"], k_identity["pid"])
        self.assertEqual([x["pid"] for x in final["selected_helpers"]], [k_identity["pid"]])
        self.assertEqual(final["state"]["helper_start_lock"]["held"], [])
        self.assertEqual(final["state"]["helper_start_lock"]["waiting"], [])
        self.assertFalse(final["state"]["acquisition_exists"])
        self.assertEqual(final["state"]["acquisition"], None)
        self.assertEqual(final["counter"], ordinary_post["counter"])
        self.assertEqual(sorted(final["runs"]), sorted([pre["run_id"], c_run["run_id"]]))
        self.assertEqual(final["runs"], sorted(final["runs"]))
        self.assertTrue(final["control_env_final"]["all_absent"])
        self.assertEqual(final["deployment_after"], deployment_updated)
        self.assertEqual(final["source_after"], updated_source)
        self.assertEqual(final["repo_source_after"]["sha256"], updated_source["sha256"])

        # Same original/runtime and new agent/runtime preserved and interactive after RB2.
        for role in ("A", "S", "C", "X"):
            self.assertTrue(final["state_original"]["processes"][role]["live"], role)
            self.assertEqual(final["state_original"]["processes"][role]["identity"], identities[role])
        for role in ("C2_ORIG", "S_C", "C_CLIENT", "C2_X"):
            self.assertTrue(final["state_new"]["processes"][role]["live"], role)
            self.assertEqual(final["state_new"]["processes"][role]["identity"], identities[role])
        self.assertEqual(final["state_original"]["processes"]["J"]["live"], False)
        self.assertEqual(final["state_original"]["processes"]["K"]["live"], True)
        self.assertEqual(final["state_new"]["processes"]["J"]["live"], False)
        self.assertEqual(final["state_new"]["processes"]["K"]["live"], True)
        check_preserved_state(self, final["state_original"], state_ordinary,
                              [[pre["origin"]["terminal_id"]]])
        check_preserved_state(self, final["state_original"], state_pre,
                              [[pre["origin"]["terminal_id"]]])
        check_preserved_state(self, final["state_new"], state_new_run,
                              [[pre["launch_shell"]["terminal_id"]]])
        check_roundtrip(self, final_roundtrip_original, a_identity, "final-original")
        check_roundtrip(self, final_roundtrip_new, c2_orig, "final-new")
        self.assertEqual(final["roundtrip_original"], final_roundtrip_original)
        self.assertEqual(final["roundtrip_new"], final_roundtrip_new)
        self.assertEqual(final["state_original"]["ready"], state_pre["ready"])
        self.assertEqual(final["state_new"]["ready"], state_new_run["ready"])

        # Watcher bounded sample: no simultaneous J/K or hidden second helper.
        watcher = load(cap / "watcher.json")
        j_pid = j_identity["pid"]
        k_pid = k_identity["pid"]
        saw_j = saw_k = False
        for record in watcher:
            helpers = record.get("helpers") or []
            pids = {x["pid"] for x in helpers}
            self.assertFalse(j_pid in pids and k_pid in pids, record)
            saw_j = saw_j or j_pid in pids
            saw_k = saw_k or k_pid in pids
        self.assertTrue(saw_j)
        self.assertTrue(saw_k)
        self.assertEqual(rb2_pre_spawn["selected_helpers"], [])
        self.assertEqual(rb2_pre_spawn["lifetime_lock"].get("held"), [])



if __name__ == "__main__":
    unittest.main()
