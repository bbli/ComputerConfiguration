"""Retained KEY-CTRL-B validator over fresh live captures (read-only)."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import unittest
from pathlib import Path
from typing import Any


def _capture_dir(case: str) -> Path:
    # Accumulated runs produce a fresh capture per distinct live interaction.
    mapping = os.environ.get("HP_DESIGN_CAPTURE_MAP")
    if mapping:
        paths = json.loads(Path(mapping).read_text(encoding="utf-8"))
        path = Path(paths[case])
        if not path.is_absolute() or not path.is_dir():
            raise RuntimeError(f"fresh capture for {case} is missing/unusable")
        return path
    for name in ("VERIFICATION_CAPTURE_DIR", "CAPTURE_DIR", "HERDR_RUNNER_CAPTURE_DIR"):
        value = os.environ.get(name)
        if value:
            path = Path(value)
            if not path.is_absolute() or not path.is_dir():
                raise RuntimeError(f"{name} must name an existing absolute capture directory")
            return path
    raise RuntimeError("set CAPTURE_DIR/VERIFICATION_CAPTURE_DIR to the fresh KEY-CTRL-B evidence directory")


def _load(path: Path) -> Any:
    if not path.is_file():
        raise AssertionError(f"missing retained evidence file: {path.name}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise AssertionError(f"invalid JSON in {path.name}: {error}") from error


def _identities(observation: dict[str, Any]) -> dict[str, Any]:
    result = observation.get("identities")
    if not isinstance(result, dict):
        raise AssertionError("observation has no identities")
    return result


def _fact(observation: dict[str, Any], role: str) -> dict[str, Any]:
    value = _identities(observation).get(role)
    if not isinstance(value, dict) or value.get("pid") is None or value.get("start") is None:
        raise AssertionError(f"missing identity fact {role}")
    return value


def _assert_live(fact: dict[str, Any], context: str) -> None:
    if bool(fact.get("live")) is not True or fact.get("state") == "Z":
        raise AssertionError(f"{context}: identity not live/same: {json.dumps(fact, default=str)}")


def _assert_same_identity(current: dict[str, Any], expected: dict[str, Any], context: str) -> None:
    if current.get("pid") != expected.get("pid") or str(current.get("start")) != str(expected.get("start")):
        raise AssertionError(f"{context}: identity changed")
    _assert_live(current, context)


def _primary(observation: dict[str, Any]) -> dict[str, Any]:
    primary = observation.get("primary_run")
    if not isinstance(primary, dict):
        raise AssertionError("no unique fixture-matching primary hp run in observation")
    return primary


class TestScrollInput(unittest.TestCase):
    def test_ctrl_b_is_ordinary_input(self):
        capture = _capture_dir("KEY-CTRL-B")
        provenance = _load(capture / "scroll-input-provenance.json")
        repo = Path(str(provenance.get("repo", "")))
        self.assertTrue(repo.is_absolute() and repo.is_dir(), "provenance repo missing/unusable")
        self.assertRegex(str(provenance.get("git_head", "")), r"^[0-9a-f]{40}$")
        self.assertEqual(provenance.get("missing"), [])
        self.assertEqual(provenance.get("empty"), [])
        hashes = provenance.get("files_sha256") or {}
        required_source = {
            ".local/bin/hp",
            ".local/share/hp/hp_lib/cli.py",
            ".local/share/hp/hp_lib/client.py",
            ".local/share/hp/hp_lib/output.py",
            ".local/share/hp/hp_lib/supervisor.py",
            ".local/share/hp/hp_lib/terminal.py",
            ".local/share/hp/hp_lib/state.py",
            ".local/share/hp/hp_lib/herdr.py",
            ".config/herdr/config.toml",
            "tests/hp/scroll_input_fixture.py",
            "tests/hp/scroll_input_observer.vim",
            "tests/hp/scroll_input_wait.py",
            "tests/hp/scroll_input_snapshot.py",
            "tests/hp/test_scroll_input.py",
        }
        self.assertTrue(required_source <= set(hashes), f"missing provenance hashes: {sorted(required_source - set(hashes))}")
        for relative in sorted(required_source):
            expected = hashes[relative]
            self.assertIsInstance(expected, str)
            self.assertEqual(len(expected), 64)
            int(expected, 16)
            path = repo / relative
            self.assertTrue(path.is_file(), f"missing candidate/support file {relative}")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), expected, f"candidate/support changed: {relative}")

        observer_source = (repo / "tests/hp/scroll_input_observer.vim").read_text(encoding="utf-8")
        self.assertNotRegex(observer_source, r"(?mi)^\s*(?:[tvxnso]?no?re)?map\b")
        self.assertNotIn("startinsert", observer_source)
        log_path = capture / "procedure.log"
        self.assertTrue(log_path.is_file(), "procedure.log missing")
        procedure_log = log_path.read_text(encoding="utf-8", errors="replace")
        self.assertIn("HP_HERDR_TUI_RUNNER:", procedure_log)
        self.assertIn("--clean", procedure_log)
        self.assertIn("scroll_input_observer.vim", procedure_log)

        startup = _load(capture / "scroll-input-startup.json")
        self.assertIsInstance(startup.get("pid"), int)
        self.assertTrue(startup.get("start"))
        self.assertTrue(startup.get("nonce"))
        self.assertTrue(str(startup.get("script", "")).endswith("scroll_input_fixture.py"))
        for key in ("stdin_isatty", "stdout_isatty", "stderr_isatty"):
            self.assertIs(startup.get(key), True, f"fixture {key} not true")
        marker = f"HP_FIXTURE_READY_{startup['nonce']}"

        pre = _load(capture / "scroll-input-pre-observation.json")
        post1 = _load(capture / "scroll-input-post1-observation.json")
        post2 = _load(capture / "scroll-input-post2-observation.json")
        order_obs = _load(capture / "scroll-input-order-observation.json")
        receipt_obs = _load(capture / "scroll-input-receipt-observation.json")
        action_ctrl_b = _load(capture / "scroll-input-action-ctrl-b.json")
        action_q = _load(capture / "scroll-input-action-q.json")

        self.assertEqual(pre.get("label"), "pre")
        self.assertTrue((pre.get("session_entry") or {}).get("running"))
        self.assertTrue((pre.get("session_entry") or {}).get("session_dir"))
        self.assertTrue((pre.get("session_entry") or {}).get("socket_path"))
        snapshot = pre.get("snapshot") or {}
        self.assertTrue(snapshot.get("version"))
        self.assertTrue(snapshot.get("protocol"))
        origin = pre.get("origin_pane") or {}
        for key in ("pane_id", "tab_id", "workspace_id", "terminal_id"):
            self.assertTrue(origin.get(key), f"origin missing {key}")
        origin_tab = next(
            (tab for tab in ((pre.get("tabs") or {}).get("tabs") or []) if tab.get("tab_id") == origin["tab_id"]),
            None,
        )
        origin_label = (origin_tab or {}).get("label")
        self.assertTrue(origin_label, "origin tab label unavailable")
        self.assertTrue(pre.get("origin_process_has_nvim"))
        self.assertEqual(pre.get("startup"), startup)
        self.assertTrue((pre.get("screens") or {}).get("origin_text"))
        self.assertIn("-- TERMINAL --", pre["screens"]["origin_text"])
        self.assertIn(marker, pre["screens"]["origin_text"])
        self.assertIn(marker, (pre.get("screens") or {}).get("outer_text", ""))
        self.assertIn(origin_label, (pre.get("screens") or {}).get("outer_text", ""))

        self.assertEqual(len(pre.get("runs") or []), 1, "expected one prepared hp run")
        primary = _primary(pre)
        run, config, ready = primary.get("run") or {}, primary.get("config") or {}, primary.get("ready") or {}
        self.assertTrue(run.get("id"))
        self.assertEqual(run.get("id"), config.get("id"))
        self.assertEqual(run.get("id"), ready.get("run_id"))
        self.assertEqual(run.get("name"), config.get("name"))
        self.assertEqual(run.get("origin_tab_id"), origin["tab_id"])
        for key in ("pane_id", "tab_id", "terminal_id"):
            self.assertTrue(run.get(key))
            self.assertEqual(run.get(key), config.get(key))
        self.assertTrue(primary.get("matches_startup_fixture"))
        self.assertFalse(any((primary.get("flags") or {}).values()), "completion/withdrawal/failure flags present before stimulus")
        self.assertTrue(primary.get("controller_record_present"))
        controller = primary.get("controller")
        self.assertIsInstance(controller, dict, "controller record missing/redacted invalid")
        if "token" in controller:
            self.assertEqual(controller["token"], "[redacted]", "controller token must be redacted")
        self.assertEqual(controller.get("pane_id"), origin["pane_id"])
        self.assertEqual(controller.get("terminal_id"), origin["terminal_id"])

        facts = _identities(pre)
        fixture = _fact(pre, "fixture")
        supervisor = _fact(pre, "supervisor")
        child = _fact(pre, "child")
        client = _fact(pre, "client")
        nvim = _fact(pre, "nvim")
        outer = _fact(pre, "outer")
        terminal_job = _fact(pre, "terminal_job")
        for role, fact in (("fixture", fixture), ("supervisor", supervisor), ("child", child), ("client", client), ("nvim", nvim), ("outer", outer), ("terminal_job", terminal_job)):
            _assert_live(fact, f"pre {role}")
        self.assertEqual(fixture.get("pid"), startup["pid"])
        self.assertEqual(str(fixture.get("start")), str(startup["start"]))
        self.assertEqual(child.get("pid"), fixture.get("pid"))
        self.assertEqual(str(child.get("start")), str(fixture.get("start")))
        self.assertEqual((ready.get("child") or {}).get("pid"), fixture.get("pid"))
        self.assertEqual(str((ready.get("child") or {}).get("start")), str(fixture.get("start")))
        self.assertEqual((ready.get("supervisor") or {}).get("pid"), supervisor.get("pid"))
        self.assertEqual(str((ready.get("supervisor") or {}).get("start")), str(supervisor.get("start")))
        self.assertEqual(controller.get("process", {}).get("pid"), client.get("pid"))
        self.assertEqual(str(controller.get("process", {}).get("start")), str(client.get("start")))
        controls = facts.get("controls")
        self.assertIsInstance(controls, list)
        self.assertTrue(controls, "no live hp control transport child")
        for item in controls:
            _assert_live(item, "pre control")
            self.assertTrue(item.get("is_descendant_of_client"))
        self.assertTrue(pre.get("terminal_job_is_ancestor_of_client"))
        repo_text = str(repo)
        for role, fact in (("supervisor", supervisor), ("client", client)):
            self.assertTrue(any(repo_text in str(part) for part in (fact.get("cmdline") or [])), f"{role} does not execute bound candidate")
        self.assertTrue(any("_supervise" in str(part) for part in (supervisor.get("cmdline") or [])))
        layout_export = primary.get("layout_export") or {}
        self.assertEqual(layout_export.get("root_command"), run.get("command"), "dedicated backing layout command differs from run command")
        self.assertTrue(any(repo_text in str(part) for part in (run.get("command") or [])), "retained run supervisor command not bound to candidate")
        self.assertTrue(Path(str(layout_export.get("response_path", ""))).is_file())

        latest_event = pre.get("latest_event")
        self.assertIsInstance(latest_event, dict, "passive Neovim terminal event missing")
        self.assertEqual(latest_event.get("nvim_pid"), nvim.get("pid"))
        self.assertEqual(latest_event.get("job_pid"), terminal_job.get("pid"))
        self.assertEqual(latest_event.get("mode"), "t")
        self.assertIn(latest_event.get("event"), ("TermOpen", "TermEnter"))

        pre_journal = pre.get("journal") or {}
        self.assertTrue(pre_journal.get("exists"))
        self.assertEqual(pre_journal.get("byte_length"), 0)
        self.assertEqual(pre_journal.get("bytes_b64"), "")
        self.assertTrue(pre_journal.get("identity_and_shape_valid"))
        self.assertFalse((pre.get("return_status") or {}).get("exists"))
        self.assertFalse(pre.get("return_marker_present"))

        self.assertEqual(order_obs.get("expect"), "ctrl-b")
        self.assertIs(order_obs.get("ctrl_b_received_before_q"), True)
        self.assertIs(order_obs.get("q_sent"), False)
        self.assertIs(order_obs.get("matched"), True)
        self.assertIs(order_obs.get("timeout"), False)
        self.assertIs(order_obs.get("record_identity_and_shape_valid"), True)
        self.assertIn("02", str(order_obs.get("bytes_hex", "")))
        self.assertEqual(receipt_obs.get("expect"), "full")
        self.assertIs(receipt_obs.get("matched"), True)
        self.assertIs(receipt_obs.get("timeout"), False)
        self.assertIs(receipt_obs.get("record_identity_and_shape_valid"), True)
        self.assertEqual(receipt_obs.get("bytes_hex"), "0271")
        self.assertEqual(receipt_obs.get("bytes_b64"), base64.b64encode(b"\x02q").decode("ascii"))
        self.assertEqual(receipt_obs.get("byte_length"), 2)
        self.assertLessEqual(float(action_ctrl_b.get("time", 0)), float(order_obs.get("ended_at", 0)) + 1.0)
        self.assertGreaterEqual(float(action_q.get("time", 0)), float(order_obs.get("started_at", 0)))

        ctrl_b_argv = [str(value) for value in (action_ctrl_b.get("argv") or [])]
        q_argv = [str(value) for value in (action_q.get("argv") or [])]
        ctrl_b_lower = [value.lower() for value in ctrl_b_argv]
        q_lower = [value.lower() for value in q_argv]
        self.assertEqual(action_ctrl_b.get("status"), 0)
        self.assertEqual(action_q.get("status"), 0)
        session_name = str(pre.get("session"))
        origin_id = str(origin["pane_id"]).lower()
        for expected in ("pane", "send-keys", origin_id, "ctrl+b", "--session"):
            self.assertIn(expected, ctrl_b_lower)
        self.assertEqual(ctrl_b_lower.count("ctrl+b"), 1)
        self.assertEqual(ctrl_b_lower.count("--session"), 1)
        self.assertEqual(ctrl_b_argv[ctrl_b_lower.index("--session") + 1], session_name)
        for expected in ("pane", "send-text", origin_id, "q", "--session"):
            self.assertIn(expected, q_lower)
        self.assertEqual(q_lower.count("q"), 1)
        self.assertEqual(q_lower.count("--session"), 1)
        self.assertEqual(q_argv[q_lower.index("--session") + 1], session_name)

        def check_post(observation: dict[str, Any], label: str) -> None:
            self.assertEqual(observation.get("label"), label)
            current = _identities(observation)
            for role, expected in (
                ("fixture", fixture), ("supervisor", supervisor), ("child", child),
                ("client", client), ("nvim", nvim), ("outer", outer), ("terminal_job", terminal_job),
            ):
                _assert_same_identity(_fact(observation, role), expected, f"{label} {role}")
            current_controls = current.get("controls") or []
            self.assertEqual(
                sorted((item.get("pid"), str(item.get("start"))) for item in current_controls),
                sorted((item.get("pid"), str(item.get("start"))) for item in controls),
                f"{label} control transport identity changed",
            )
            for item in current_controls:
                _assert_live(item, f"{label} control")
                self.assertTrue(item.get("is_descendant_of_client"))
            self.assertTrue(observation.get("terminal_job_is_ancestor_of_client"))
            post_primary = _primary(observation)
            post_run, post_config, post_ready = post_primary.get("run") or {}, post_primary.get("config") or {}, post_primary.get("ready") or {}
            for key in ("id", "name", "origin_tab_id", "pane_id", "tab_id", "terminal_id"):
                self.assertEqual(post_run.get(key), run.get(key), f"{label} run {key} changed")
                self.assertEqual(post_config.get(key), config.get(key), f"{label} config {key} changed")
            self.assertEqual(post_ready.get("run_id"), ready.get("run_id"))
            self.assertEqual(post_ready.get("child"), ready.get("child"))
            self.assertEqual(post_ready.get("supervisor"), ready.get("supervisor"))
            self.assertFalse(any((post_primary.get("flags") or {}).values()), f"{label} completion/withdrawal/failure flags appeared")
            self.assertTrue(post_primary.get("controller_record_present"), f"{label} controller record disappeared")
            post_controller = post_primary.get("controller")
            self.assertIsInstance(post_controller, dict)
            self.assertEqual(post_controller.get("process"), controller.get("process"))
            self.assertEqual(post_controller.get("pane_id"), origin["pane_id"])
            self.assertEqual(post_controller.get("terminal_id"), origin["terminal_id"])
            post_origin = observation.get("origin_pane") or {}
            for key in ("pane_id", "tab_id", "workspace_id", "terminal_id"):
                self.assertEqual(post_origin.get(key), origin.get(key), f"{label} origin {key} changed")
            self.assertTrue((observation.get("screens") or {}).get("origin_text"))
            self.assertIn("-- TERMINAL --", observation["screens"]["origin_text"], f"{label} not in Terminal-mode")
            self.assertIn(origin_label, (observation.get("screens") or {}).get("outer_text", ""))
            post_events = observation.get("events") or []
            self.assertGreaterEqual(len(post_events), len(pre.get("events") or []), f"{label} passive event history lost")
            new_events = post_events[len(pre.get("events") or []):]
            self.assertTrue(all(item.get("event") != "TermLeave" for item in new_events), f"{label} left Terminal-mode after delivery")
            post_latest = observation.get("latest_event") or {}
            self.assertEqual(post_latest.get("mode"), "t")
            self.assertEqual(post_latest.get("buffer"), latest_event.get("buffer"))
            self.assertEqual(post_latest.get("job_pid"), latest_event.get("job_pid"))
            self.assertEqual(post_latest.get("nvim_pid"), latest_event.get("nvim_pid"))
            journal = observation.get("journal") or {}
            self.assertTrue(journal.get("exists"))
            self.assertTrue(journal.get("identity_and_shape_valid"))
            self.assertEqual(journal.get("bytes_b64"), base64.b64encode(b"\x02q").decode("ascii"))
            self.assertEqual(journal.get("bytes_hex"), "0271")
            self.assertEqual(journal.get("byte_length"), 2)
            self.assertTrue(journal.get("records"))
            self.assertFalse((observation.get("return_status") or {}).get("exists"))
            self.assertFalse(observation.get("return_marker_present"))

        check_post(post1, "post1")
        check_post(post2, "post2")
        self.assertGreaterEqual(float(post2.get("time", 0)) - float(post1.get("time", 0)), 1.0)


    def test_f12_is_ordinary_input(self):
        capture = _capture_dir("KEY-F12")
        provenance = _load(capture / "scroll-input-provenance.json")
        repo = Path(str(provenance.get("repo", "")))
        self.assertTrue(repo.is_absolute() and repo.is_dir(), "provenance repo missing/unusable")
        self.assertRegex(str(provenance.get("git_head", "")), r"^[0-9a-f]{40}$")
        self.assertEqual(provenance.get("missing"), [])
        self.assertEqual(provenance.get("empty"), [])
        hashes = provenance.get("files_sha256") or {}
        required_source = {
            ".local/bin/hp",
            ".local/share/hp/hp_lib/cli.py",
            ".local/share/hp/hp_lib/client.py",
            ".local/share/hp/hp_lib/output.py",
            ".local/share/hp/hp_lib/supervisor.py",
            ".local/share/hp/hp_lib/terminal.py",
            ".local/share/hp/hp_lib/state.py",
            ".local/share/hp/hp_lib/herdr.py",
            ".config/herdr/config.toml",
            "tests/hp/scroll_input_fixture.py",
            "tests/hp/scroll_input_observer.vim",
            "tests/hp/scroll_input_wait.py",
            "tests/hp/scroll_input_snapshot.py",
            "tests/hp/test_scroll_input.py",
        }
        self.assertTrue(required_source <= set(hashes), f"missing provenance hashes: {sorted(required_source - set(hashes))}")
        for relative in sorted(required_source):
            expected = hashes[relative]
            self.assertIsInstance(expected, str)
            self.assertEqual(len(expected), 64)
            int(expected, 16)
            path = repo / relative
            self.assertTrue(path.is_file(), f"missing candidate/support file {relative}")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), expected, f"candidate/support changed: {relative}")

        observer_source = (repo / "tests/hp/scroll_input_observer.vim").read_text(encoding="utf-8")
        self.assertNotRegex(observer_source, r"(?mi)^\s*(?:[tvxnso]?no?re)?map\b")
        self.assertNotIn("startinsert", observer_source)
        log_path = capture / "procedure.log"
        self.assertTrue(log_path.is_file(), "procedure.log missing")
        procedure_log = log_path.read_text(encoding="utf-8", errors="replace")
        self.assertIn("HP_HERDR_TUI_RUNNER:", procedure_log)
        self.assertIn("--clean", procedure_log)
        self.assertIn("scroll_input_observer.vim", procedure_log)

        startup = _load(capture / "scroll-input-startup.json")
        self.assertIsInstance(startup.get("pid"), int)
        self.assertTrue(startup.get("start"))
        self.assertTrue(startup.get("nonce"))
        self.assertTrue(str(startup.get("script", "")).endswith("scroll_input_fixture.py"))
        for key in ("stdin_isatty", "stdout_isatty", "stderr_isatty"):
            self.assertIs(startup.get(key), True, f"fixture {key} not true")
        marker = f"HP_FIXTURE_READY_{startup['nonce']}"

        pre = _load(capture / "scroll-input-pre-observation.json")
        post1 = _load(capture / "scroll-input-post1-observation.json")
        post2 = _load(capture / "scroll-input-post2-observation.json")
        receipt_obs = _load(capture / "scroll-input-f12-receipt-observation.json")
        action_f12 = _load(capture / "scroll-input-action-f12.json")
        self.assertFalse((capture / "scroll-input-action-q.json").exists(), "unexpected q action in F12 capture")

        self.assertEqual(pre.get("label"), "pre")
        self.assertTrue((pre.get("session_entry") or {}).get("running"))
        self.assertTrue((pre.get("session_entry") or {}).get("session_dir"))
        self.assertTrue((pre.get("session_entry") or {}).get("socket_path"))
        snapshot = pre.get("snapshot") or {}
        self.assertTrue(snapshot.get("version"))
        self.assertTrue(snapshot.get("protocol"))
        origin = pre.get("origin_pane") or {}
        for key in ("pane_id", "tab_id", "workspace_id", "terminal_id"):
            self.assertTrue(origin.get(key), f"origin missing {key}")
        origin_tab = next(
            (tab for tab in ((pre.get("tabs") or {}).get("tabs") or []) if tab.get("tab_id") == origin["tab_id"]),
            None,
        )
        origin_label = (origin_tab or {}).get("label")
        self.assertTrue(origin_label, "origin tab label unavailable")
        self.assertTrue(pre.get("origin_process_has_nvim"))
        self.assertEqual(pre.get("startup"), startup)
        self.assertTrue((pre.get("screens") or {}).get("origin_text"))
        self.assertIn("-- TERMINAL --", pre["screens"]["origin_text"])
        self.assertIn(marker, pre["screens"]["origin_text"])
        self.assertIn(marker, (pre.get("screens") or {}).get("outer_text", ""))
        self.assertIn(origin_label, (pre.get("screens") or {}).get("outer_text", ""))

        self.assertEqual(len(pre.get("runs") or []), 1, "expected one prepared hp run")
        primary = _primary(pre)
        run, config, ready = primary.get("run") or {}, primary.get("config") or {}, primary.get("ready") or {}
        self.assertTrue(run.get("id"))
        self.assertEqual(run.get("id"), config.get("id"))
        self.assertEqual(run.get("id"), ready.get("run_id"))
        self.assertEqual(run.get("name"), config.get("name"))
        self.assertEqual(run.get("origin_tab_id"), origin["tab_id"])
        for key in ("pane_id", "tab_id", "terminal_id"):
            self.assertTrue(run.get(key))
            self.assertEqual(run.get(key), config.get(key))
        self.assertTrue(primary.get("matches_startup_fixture"))
        self.assertFalse(any((primary.get("flags") or {}).values()), "completion/withdrawal/failure flags present before stimulus")
        self.assertTrue(primary.get("controller_record_present"))
        controller = primary.get("controller")
        self.assertIsInstance(controller, dict, "controller record missing/redacted invalid")
        if "token" in controller:
            self.assertEqual(controller["token"], "[redacted]", "controller token must be redacted")
        self.assertEqual(controller.get("pane_id"), origin["pane_id"])
        self.assertEqual(controller.get("terminal_id"), origin["terminal_id"])

        facts = _identities(pre)
        fixture = _fact(pre, "fixture")
        supervisor = _fact(pre, "supervisor")
        child = _fact(pre, "child")
        client = _fact(pre, "client")
        nvim = _fact(pre, "nvim")
        outer = _fact(pre, "outer")
        terminal_job = _fact(pre, "terminal_job")
        for role, fact in (("fixture", fixture), ("supervisor", supervisor), ("child", child), ("client", client), ("nvim", nvim), ("outer", outer), ("terminal_job", terminal_job)):
            _assert_live(fact, f"pre {role}")
        self.assertEqual(fixture.get("pid"), startup["pid"])
        self.assertEqual(str(fixture.get("start")), str(startup["start"]))
        self.assertEqual(child.get("pid"), fixture.get("pid"))
        self.assertEqual(str(child.get("start")), str(fixture.get("start")))
        self.assertEqual((ready.get("child") or {}).get("pid"), fixture.get("pid"))
        self.assertEqual(str((ready.get("child") or {}).get("start")), str(fixture.get("start")))
        self.assertEqual((ready.get("supervisor") or {}).get("pid"), supervisor.get("pid"))
        self.assertEqual(str((ready.get("supervisor") or {}).get("start")), str(supervisor.get("start")))
        self.assertEqual(controller.get("process", {}).get("pid"), client.get("pid"))
        self.assertEqual(str(controller.get("process", {}).get("start")), str(client.get("start")))
        controls = facts.get("controls")
        self.assertIsInstance(controls, list)
        self.assertTrue(controls, "no live hp control transport child")
        for item in controls:
            _assert_live(item, "pre control")
            self.assertTrue(item.get("is_descendant_of_client"))
        self.assertTrue(pre.get("terminal_job_is_ancestor_of_client"))
        repo_text = str(repo)
        for role, fact in (("supervisor", supervisor), ("client", client)):
            self.assertTrue(any(repo_text in str(part) for part in (fact.get("cmdline") or [])), f"{role} does not execute bound candidate")
        self.assertTrue(any("_supervise" in str(part) for part in (supervisor.get("cmdline") or [])))
        layout_export = primary.get("layout_export") or {}
        self.assertEqual(layout_export.get("root_command"), run.get("command"), "dedicated backing layout command differs from run command")
        self.assertTrue(any(repo_text in str(part) for part in (run.get("command") or [])), "retained run supervisor command not bound to candidate")
        self.assertTrue(Path(str(layout_export.get("response_path", ""))).is_file())

        latest_event = pre.get("latest_event")
        self.assertIsInstance(latest_event, dict, "passive Neovim terminal event missing")
        self.assertEqual(latest_event.get("nvim_pid"), nvim.get("pid"))
        self.assertEqual(latest_event.get("job_pid"), terminal_job.get("pid"))
        self.assertEqual(latest_event.get("mode"), "t")
        self.assertIn(latest_event.get("event"), ("TermOpen", "TermEnter"))

        pre_journal = pre.get("journal") or {}
        self.assertTrue(pre_journal.get("exists"))
        self.assertEqual(pre_journal.get("byte_length"), 0)
        self.assertEqual(pre_journal.get("bytes_b64"), "")
        self.assertTrue(pre_journal.get("identity_and_shape_valid"))
        self.assertFalse((pre.get("return_status") or {}).get("exists"))
        self.assertFalse(pre.get("return_marker_present"))

        self.assertEqual(receipt_obs.get("expect"), "f12")
        self.assertIs(receipt_obs.get("matched"), True)
        self.assertIs(receipt_obs.get("timeout"), False)
        self.assertIs(receipt_obs.get("record_identity_and_shape_valid"), True)
        self.assertIs(receipt_obs.get("f12_received"), True)
        self.assertEqual(receipt_obs.get("bytes_hex"), "1b5b32347e")
        self.assertEqual(receipt_obs.get("bytes_b64"), base64.b64encode(b"\x1b[24~").decode("ascii"))
        self.assertEqual(receipt_obs.get("byte_length"), 5)

        f12_argv = [str(value) for value in (action_f12.get("argv") or [])]
        f12_lower = [value.lower() for value in f12_argv]
        self.assertEqual(action_f12.get("status"), 0)
        session_name = str(pre.get("session"))
        origin_id = str(origin["pane_id"]).lower()
        for expected in ("pane", "send-keys", origin_id, "f12", "--session"):
            self.assertIn(expected, f12_lower)
        self.assertEqual(f12_lower.count("f12"), 1)
        self.assertEqual(f12_lower.count("--session"), 1)
        self.assertEqual(f12_argv[f12_lower.index("--session") + 1], session_name)
        action_time = float(action_f12.get("time", 0))
        self.assertLessEqual(action_time, float(receipt_obs.get("ended_at", 0)) + 0.5)
        self.assertLessEqual(float(receipt_obs.get("ended_at", 0)), float(post1.get("time", 0)) + 0.5)

        def check_post(observation: dict[str, Any], label: str) -> None:
            self.assertEqual(observation.get("label"), label)
            current = _identities(observation)
            for role, expected in (
                ("fixture", fixture), ("supervisor", supervisor), ("child", child),
                ("client", client), ("nvim", nvim), ("outer", outer), ("terminal_job", terminal_job),
            ):
                _assert_same_identity(_fact(observation, role), expected, f"{label} {role}")
            current_controls = current.get("controls") or []
            self.assertEqual(
                sorted((item.get("pid"), str(item.get("start"))) for item in current_controls),
                sorted((item.get("pid"), str(item.get("start"))) for item in controls),
                f"{label} control transport identity changed",
            )
            for item in current_controls:
                _assert_live(item, f"{label} control")
                self.assertTrue(item.get("is_descendant_of_client"))
            self.assertTrue(observation.get("terminal_job_is_ancestor_of_client"))
            post_primary = _primary(observation)
            post_run, post_config, post_ready = post_primary.get("run") or {}, post_primary.get("config") or {}, post_primary.get("ready") or {}
            for key in ("id", "name", "origin_tab_id", "pane_id", "tab_id", "terminal_id"):
                self.assertEqual(post_run.get(key), run.get(key), f"{label} run {key} changed")
                self.assertEqual(post_config.get(key), config.get(key), f"{label} config {key} changed")
            self.assertEqual(post_ready.get("run_id"), ready.get("run_id"))
            self.assertEqual(post_ready.get("child"), ready.get("child"))
            self.assertEqual(post_ready.get("supervisor"), ready.get("supervisor"))
            self.assertFalse(any((post_primary.get("flags") or {}).values()), f"{label} completion/withdrawal/failure flags appeared")
            self.assertTrue(post_primary.get("controller_record_present"), f"{label} controller record disappeared")
            post_controller = post_primary.get("controller")
            self.assertIsInstance(post_controller, dict)
            self.assertEqual(post_controller.get("process"), controller.get("process"))
            self.assertEqual(post_controller.get("pane_id"), origin["pane_id"])
            self.assertEqual(post_controller.get("terminal_id"), origin["terminal_id"])
            post_origin = observation.get("origin_pane") or {}
            for key in ("pane_id", "tab_id", "workspace_id", "terminal_id"):
                self.assertEqual(post_origin.get(key), origin.get(key), f"{label} origin {key} changed")
            self.assertTrue((observation.get("screens") or {}).get("origin_text"))
            self.assertIn("-- TERMINAL --", observation["screens"]["origin_text"], f"{label} not in Terminal-mode")
            self.assertIn(origin_label, (observation.get("screens") or {}).get("outer_text", ""))
            post_events = observation.get("events") or []
            self.assertGreaterEqual(len(post_events), len(pre.get("events") or []), f"{label} passive event history lost")
            new_events = post_events[len(pre.get("events") or []):]
            self.assertTrue(all(item.get("event") != "TermLeave" for item in new_events), f"{label} left Terminal-mode after delivery")
            post_latest = observation.get("latest_event") or {}
            self.assertEqual(post_latest.get("mode"), "t")
            self.assertEqual(post_latest.get("buffer"), latest_event.get("buffer"))
            self.assertEqual(post_latest.get("job_pid"), latest_event.get("job_pid"))
            self.assertEqual(post_latest.get("nvim_pid"), latest_event.get("nvim_pid"))
            journal = observation.get("journal") or {}
            self.assertTrue(journal.get("exists"))
            self.assertTrue(journal.get("identity_and_shape_valid"))
            self.assertEqual(journal.get("bytes_b64"), base64.b64encode(b"\x1b[24~").decode("ascii"))
            self.assertEqual(journal.get("bytes_hex"), "1b5b32347e")
            self.assertEqual(journal.get("byte_length"), 5)
            self.assertTrue(journal.get("records"))
            self.assertFalse((observation.get("return_status") or {}).get("exists"))
            self.assertFalse(observation.get("return_marker_present"))

        check_post(post1, "post1")
        check_post(post2, "post2")
        self.assertGreaterEqual(float(post2.get("time", 0)) - float(post1.get("time", 0)), 1.0)


if __name__ == "__main__":
    unittest.main()
