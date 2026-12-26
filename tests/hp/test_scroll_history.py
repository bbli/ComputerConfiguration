"""Retained SCROLL-NORMAL validator over fresh owned-Herdr/real-Neovim captures."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import unittest
from pathlib import Path
from typing import Any


def _capture_dir(case: str) -> Path:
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
    raise RuntimeError("set CAPTURE_DIR/VERIFICATION_CAPTURE_DIR to fresh SCROLL-NORMAL evidence")


def _load(path: Path) -> Any:
    if not path.is_file():
        raise AssertionError(f"missing retained evidence file: {path.name}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise AssertionError(f"invalid JSON in {path.name}: {error}") from error


def _identities(observation: dict[str, Any]) -> dict[str, Any]:
    value = observation.get("identities")
    if not isinstance(value, dict):
        raise AssertionError("observation has no identities")
    return value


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
        raise AssertionError("no unique fixture-matching primary hp run")
    return primary


class TestScrollHistory(unittest.TestCase):
    def test_normal_keys_reach_original_history(self):
        capture = _capture_dir("SCROLL-NORMAL")
        provenance = _load(capture / "scroll-history-provenance.json")
        repo = Path(str(provenance.get("repo", "")))
        self.assertTrue(repo.is_absolute() and repo.is_dir(), "provenance repo missing/unusable")
        self.assertRegex(str(provenance.get("git_head", "")), r"^[0-9a-f]{40}$")
        self.assertEqual(provenance.get("missing"), [])
        self.assertEqual(provenance.get("empty"), [])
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
            "docs/hp.md",
            "tests/hp/scroll_input_snapshot.py",
            "tests/hp/scroll_history_fixture.py",
            "tests/hp/scroll_history_observer.vim",
            "tests/hp/scroll_history_action.py",
            "tests/hp/scroll_history_wait.py",
            "tests/hp/scroll_history_snapshot.py",
            "tests/hp/test_scroll_history.py",
        }
        hashes = provenance.get("files_sha256") or {}
        self.assertTrue(required_source <= set(hashes), f"missing hashes: {sorted(required_source - set(hashes))}")
        for relative in sorted(required_source):
            expected = hashes[relative]
            self.assertIsInstance(expected, str)
            self.assertEqual(len(expected), 64)
            int(expected, 16)
            path = repo / relative
            self.assertTrue(path.is_file(), f"missing candidate/support {relative}")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), expected, f"changed: {relative}")

        observer_source = (repo / "tests/hp/scroll_history_observer.vim").read_text(encoding="utf-8")
        self.assertNotRegex(observer_source, r"(?mi)^\s*(?:[tvxnso]?no?re)?map\b")
        for forbidden in ("startinsert", "setbufline", "appendbufline", "term_sendkeys", "nvim_feedkeys", "chansend"):
            self.assertNotIn(forbidden, observer_source)
        procedure_log = (capture / "procedure.log").read_text(encoding="utf-8", errors="replace")
        self.assertIn("HP_HERDR_TUI_RUNNER:", procedure_log)
        self.assertIn("--clean", procedure_log)
        self.assertIn("scroll_history_observer.vim", procedure_log)

        startup = _load(capture / "scroll-input-startup.json")
        self.assertIsInstance(startup.get("pid"), int)
        self.assertTrue(startup.get("start"))
        self.assertTrue(startup.get("nonce"))
        self.assertTrue(str(startup.get("script", "")).endswith("scroll_history_fixture.py"))
        for key in ("stdin_isatty", "stdout_isatty", "stderr_isatty"):
            self.assertIs(startup.get(key), True, f"fixture {key} not true")
        self.assertGreaterEqual(int(startup.get("rows", 0)), 8)
        self.assertNotIn(str(startup["nonce"]), " ".join(str(x) for x in (startup.get("argv") or [])))
        nonce = str(startup["nonce"])
        early_prefix = f"SN_E_{nonce}_"
        late_prefix = f"SN_L_{nonce}_"
        early_count = int(startup["rows"]) * 3 + 12
        early_count = max(early_count, 80)
        late_count = int(startup["rows"]) + 1
        first_early = f"{early_prefix}0000"
        last_early = f"{early_prefix}{early_count - 1:04d}"
        late_final = f"{late_prefix}{late_count - 1:04d}"

        emitted = _load(capture / "scroll-input-emitted.json")
        self.assertEqual(emitted.get("nonce"), nonce)
        self.assertEqual(emitted.get("early_prefix"), early_prefix)
        self.assertEqual(emitted.get("late_prefix"), late_prefix)
        self.assertEqual(emitted.get("early_count"), early_count)
        self.assertEqual(emitted.get("late_count"), late_count)
        self.assertEqual(emitted.get("first_early"), first_early)
        self.assertEqual(emitted.get("last_early"), last_early)
        self.assertEqual(emitted.get("late_final_line"), late_final)
        self.assertIs(emitted.get("lines_have_ansi"), False)

        labels = ("base0", "pre", "post-b", "post-b-stable", "base-u", "post-u", "post-u-stable")
        obs = {
            label: _load(capture / f"scroll-history-{label}-observation.json")
            for label in labels
        }
        base = obs["base0"]
        origin = base.get("origin_pane") or {}
        for key in ("pane_id", "tab_id", "workspace_id", "terminal_id"):
            self.assertTrue(origin.get(key), f"origin missing {key}")
        session = str(base.get("session"))
        self.assertTrue((base.get("session_entry") or {}).get("running"))
        snapshot = base.get("snapshot") or {}
        self.assertTrue(snapshot.get("version"))
        self.assertTrue(snapshot.get("protocol"))
        self.assertTrue(base.get("origin_process_has_nvim"))
        primary_base = _primary(base)
        run_base = primary_base.get("run") or {}
        config_base = primary_base.get("config") or {}
        ready_base = primary_base.get("ready") or {}
        layout_export = primary_base.get("layout_export") or {}
        self.assertEqual(layout_export.get("root_command"), run_base.get("command"))
        repo_text = str(repo)
        for role in ("supervisor", "client"):
            fact = _fact(base, role)
            self.assertTrue(any(repo_text in str(part) for part in (fact.get("cmdline") or [])), f"{role} not bound to repo")

        fixture = _fact(base, "fixture")
        supervisor = _fact(base, "supervisor")
        child = _fact(base, "child")
        client = _fact(base, "client")
        nvim = _fact(base, "nvim")
        outer = _fact(base, "outer")
        terminal_job = _fact(base, "terminal_job")
        for role, fact in (("fixture", fixture), ("supervisor", supervisor), ("child", child),
                           ("client", client), ("nvim", nvim), ("outer", outer), ("terminal_job", terminal_job)):
            _assert_live(fact, f"base0 {role}")
        self.assertEqual(fixture.get("pid"), startup["pid"])
        self.assertEqual(str(fixture.get("start")), str(startup["start"]))
        self.assertTrue(primary_base.get("matches_startup_fixture"))
        self.assertEqual(child.get("pid"), fixture.get("pid"))
        self.assertEqual(str(child.get("start")), str(fixture.get("start")))
        self.assertEqual(controller_pid := (_primary(base).get("controller") or {}).get("process", {}).get("pid"), client.get("pid"))
        controller = primary_base.get("controller")
        self.assertIsInstance(controller, dict)
        self.assertEqual(controller.get("pane_id"), origin["pane_id"])
        self.assertEqual(controller.get("terminal_id"), origin["terminal_id"])
        controls = _identities(base).get("controls")
        self.assertIsInstance(controls, list)
        self.assertTrue(controls)
        for item in controls:
            _assert_live(item, "base0 control")
            self.assertTrue(item.get("is_descendant_of_client"))
        self.assertTrue(base.get("terminal_job_is_ancestor_of_client"))

        base_hist = (base.get("history") or {}).get("observer_latest")
        self.assertIsInstance(base_hist, dict)
        self.assertIs(base_hist.get("terminal"), True)
        self.assertIsInstance(base_hist.get("time_us"), int)
        last_time_us = [base_hist["time_us"]]
        self.assertEqual(base_hist.get("mode"), "t")
        self.assertEqual(base_hist.get("nvim_pid"), nvim.get("pid"))
        self.assertEqual(base_hist.get("job_pid"), terminal_job.get("pid"))
        term_buffer = base_hist.get("buffer")
        term_win = base_hist.get("winid")
        self.assertTrue(term_buffer and term_win)
        self.assertIn("-- TERMINAL --", base["screens"]["origin_text"])
        self.assertIn(late_final, base["screens"]["origin_text"])
        self.assertNotIn(early_prefix, base["screens"]["origin_text"])
        self.assertIn(late_final, base["screens"]["outer_text"])
        self.assertNotIn(early_prefix, base["screens"]["outer_text"])
        base_visible = base_hist["visible_lines"]
        base_all = base_hist["buffer_lines"]
        self.assertIn(late_final, base_visible)
        self.assertFalse(any(line.startswith(early_prefix) for line in base_visible))
        self.assertIn(first_early, base_all)
        self.assertIn(last_early, base_all)
        self.assertIn(late_final, base_all)
        self.assertGreaterEqual(int(base_hist["line_count"]), early_count + late_count)
        self.assertGreater(int(base_hist["line_count"]), int(base_hist["height"]))
        base_top = int(base_hist["topline"])
        height = int(base_hist["height"])
        self.assertGreater(base_top, 1)
        # Geometry makes early markers reachable by both Ctrl+B and Ctrl+u.
        self.assertLessEqual(base_top - max(height - 2, 1), early_count + 1)
        self.assertLessEqual(base_top - max(height // 2, 1), early_count + 1)

        def journal_empty(observation: dict[str, Any], label: str) -> None:
            journal = observation.get("journal") or {}
            self.assertTrue(journal.get("exists"), f"{label} journal missing")
            self.assertTrue(journal.get("identity_and_shape_valid"), f"{label} journal schema/identity invalid")
            self.assertEqual(journal.get("byte_length"), 0, f"{label} original agent received input")
            self.assertEqual(journal.get("bytes_b64"), "", f"{label} original agent received input")

        journal_empty(base, "base0")
        self.assertFalse((base.get("return_status") or {}).get("exists"))
        self.assertFalse(base.get("return_marker_present"))

        def check_common(observation: dict[str, Any], label: str, mode: str) -> dict[str, Any]:
            mode_expected = ("n", "nt") if mode == "n" else (mode,)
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
                f"{label} control identity changed",
            )
            for item in current_controls:
                _assert_live(item, f"{label} control")
                self.assertTrue(item.get("is_descendant_of_client"))
            self.assertTrue(observation.get("terminal_job_is_ancestor_of_client"))
            primary = _primary(observation)
            run, config, ready = primary.get("run") or {}, primary.get("config") or {}, primary.get("ready") or {}
            for key in ("id", "name", "origin_tab_id", "pane_id", "tab_id", "terminal_id"):
                self.assertEqual(run.get(key), run_base.get(key), f"{label} run {key} changed")
                self.assertEqual(config.get(key), config_base.get(key), f"{label} config {key} changed")
            self.assertEqual(ready.get("run_id"), ready_base.get("run_id"))
            self.assertEqual(ready.get("child"), ready_base.get("child"))
            self.assertEqual(ready.get("supervisor"), ready_base.get("supervisor"))
            self.assertFalse(any((primary.get("flags") or {}).values()), f"{label} completion/withdrawal/failure flag")
            self.assertTrue(primary.get("controller_record_present"), f"{label} controller missing")
            post_controller = primary.get("controller")
            self.assertIsInstance(post_controller, dict)
            self.assertEqual(post_controller.get("process"), controller.get("process"))
            self.assertEqual(post_controller.get("pane_id"), origin["pane_id"])
            self.assertEqual(post_controller.get("terminal_id"), origin["terminal_id"])
            current_origin = observation.get("origin_pane") or {}
            for key in ("pane_id", "tab_id", "workspace_id", "terminal_id"):
                self.assertEqual(current_origin.get(key), origin.get(key), f"{label} origin {key} changed")
            self.assertTrue(observation["screens"].get("origin_text"))
            self.assertTrue(observation["screens"].get("outer_text"))
            journal_empty(observation, label)
            self.assertFalse((observation.get("return_status") or {}).get("exists"))
            self.assertFalse(observation.get("return_marker_present"))
            hist = (observation.get("history") or {}).get("observer_latest")
            self.assertIsInstance(hist, dict, f"{label} observer state missing")
            self.assertIs(hist.get("terminal"), True)
            self.assertIn(hist.get("mode"), mode_expected, f"{label} mode mismatch")
            self.assertIsInstance(hist.get("time_us"), int)
            self.assertGreater(hist["time_us"], last_time_us[0], f"{label} observer clock did not advance")
            last_time_us[0] = hist["time_us"]
            self.assertEqual(hist.get("nvim_pid"), nvim.get("pid"))
            self.assertEqual(hist.get("buffer"), term_buffer)
            self.assertEqual(hist.get("winid"), term_win)
            self.assertEqual(hist.get("job_pid"), terminal_job.get("pid"))
            return hist

        def action(name: str, expected_keys: list[str], prior_obs: dict[str, Any], next_obs: dict[str, Any]):
            value = _load(capture / f"scroll-history-action-{name}.json")
            self.assertEqual(value.get("keys"), expected_keys)
            self.assertEqual(value.get("session"), session)
            self.assertEqual(value.get("pane"), origin["pane_id"])
            self.assertEqual(value.get("status"), 0)
            argv = [str(x) for x in (value.get("argv") or [])]
            self.assertEqual(argv[1:], ["--session", session, "pane", "send-keys", origin["pane_id"], *expected_keys])
            self.assertTrue(os.path.isabs(argv[0]))
            self.assertGreaterEqual(float(value["time"]), float(prior_obs["time"]), f"{name} before prior snapshot")
            self.assertLessEqual(float(value["time"]), float(next_obs["time"]), f"{name} after next snapshot")
            return value

        wait_base = _load(capture / "scroll-history-wait-base.json")
        self.assertIs(wait_base.get("matched"), True)
        wait_normal = _load(capture / "scroll-history-wait-normal.json")
        self.assertIs(wait_normal.get("matched"), True)
        wait_b = _load(capture / "scroll-history-wait-b.json")
        self.assertIs(wait_b.get("matched"), True)
        wait_tail = _load(capture / "scroll-history-wait-tail.json")
        self.assertIs(wait_tail.get("matched"), True)
        wait_u = _load(capture / "scroll-history-wait-u.json")
        self.assertIs(wait_u.get("matched"), True)

        pre = obs["pre"]
        pre_hist = check_common(pre, "pre", "n")
        action("mode-normal", ["ctrl+backslash", "ctrl+n"], base, pre)
        self.assertIn(late_final, pre_hist["visible_lines"])
        self.assertFalse(any(line.startswith(early_prefix) for line in pre_hist["visible_lines"]))
        self.assertIn(first_early, pre_hist["buffer_lines"])
        pre_top = int(pre_hist["topline"])

        post_b = obs["post-b"]
        post_b_hist = check_common(post_b, "post-b", "n")
        action("ctrl-b", ["ctrl+b"], pre, post_b)
        self.assertLess(int(post_b_hist["topline"]), pre_top)
        self.assertEqual(int(post_b_hist["height"]), int(pre_hist["height"]))
        early_visible_b = [line for line in post_b_hist["visible_lines"] if line.startswith(early_prefix)]
        self.assertTrue(early_visible_b, "Ctrl+B revealed no earlier original marker")
        early_visible_pre = {line for line in pre_hist["visible_lines"] if line.startswith(early_prefix)}
        new_b = next(line for line in early_visible_b if line not in early_visible_pre)
        self.assertIn(new_b, post_b["screens"]["origin_text"])
        self.assertIn(new_b, post_b["screens"]["outer_text"])
        stable_b = obs["post-b-stable"]
        stable_b_hist = check_common(stable_b, "post-b-stable", "n")
        self.assertGreaterEqual(float(stable_b["time"]) - float(post_b["time"]), 1.0)
        self.assertEqual(int(stable_b_hist["topline"]), int(post_b_hist["topline"]))
        self.assertIn(new_b, stable_b_hist["visible_lines"])

        base_u = obs["base-u"]
        base_u_hist = check_common(base_u, "base-u", "n")
        action("tail-reset", ["shift+g"], stable_b, base_u)
        self.assertGreater(int(base_u_hist["topline"]), int(post_b_hist["topline"]))
        self.assertIn(late_final, base_u_hist["visible_lines"])
        self.assertFalse(any(line.startswith(early_prefix) for line in base_u_hist["visible_lines"]))
        self.assertIn(first_early, base_u_hist["buffer_lines"])
        base_u_top = int(base_u_hist["topline"])

        post_u = obs["post-u"]
        post_u_hist = check_common(post_u, "post-u", "n")
        action("ctrl-u", ["ctrl+u"], base_u, post_u)
        self.assertLess(int(post_u_hist["topline"]), base_u_top)
        self.assertEqual(int(post_u_hist["height"]), int(base_u_hist["height"]))
        early_visible_u = [line for line in post_u_hist["visible_lines"] if line.startswith(early_prefix)]
        self.assertTrue(early_visible_u, "Ctrl+u revealed no earlier original marker")
        visible_base_u = {line for line in base_u_hist["visible_lines"] if line.startswith(early_prefix)}
        new_u = next(line for line in early_visible_u if line not in visible_base_u)
        self.assertIn(new_u, post_u["screens"]["origin_text"])
        self.assertIn(new_u, post_u["screens"]["outer_text"])
        stable_u = obs["post-u-stable"]
        stable_u_hist = check_common(stable_u, "post-u-stable", "n")
        self.assertGreaterEqual(float(stable_u["time"]) - float(post_u["time"]), 1.0)
        self.assertEqual(int(stable_u_hist["topline"]), int(post_u_hist["topline"]))
        self.assertIn(new_u, stable_u_hist["visible_lines"])


    def test_wheel_reaches_same_local_history(self):
        capture = _capture_dir("SCROLL-WHEEL")
        provenance = _load(capture / "scroll-history-provenance.json")
        repo = Path(str(provenance.get("repo", "")))
        self.assertTrue(repo.is_absolute() and repo.is_dir(), "provenance repo missing/unusable")
        self.assertRegex(str(provenance.get("git_head", "")), r"^[0-9a-f]{40}$")
        self.assertEqual(provenance.get("missing"), [])
        self.assertEqual(provenance.get("empty"), [])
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
            "docs/hp.md",
            "tests/hp/scroll_input_snapshot.py",
            "tests/hp/scroll_history_fixture.py",
            "tests/hp/scroll_history_observer.vim",
            "tests/hp/scroll_history_action.py",
            "tests/hp/scroll_history_wheel_action.py",
            "tests/hp/scroll_history_target.py",
            "tests/hp/scroll_history_wait.py",
            "tests/hp/scroll_history_snapshot.py",
            "tests/hp/test_scroll_history.py",
        }
        hashes = provenance.get("files_sha256") or {}
        self.assertTrue(required_source <= set(hashes), f"missing hashes: {sorted(required_source - set(hashes))}")
        for relative in sorted(required_source):
            expected = hashes[relative]
            self.assertIsInstance(expected, str)
            self.assertEqual(len(expected), 64)
            int(expected, 16)
            path = repo / relative
            self.assertTrue(path.is_file(), f"missing candidate/support {relative}")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), expected, f"changed: {relative}")

        observer_source = (repo / "tests/hp/scroll_history_observer.vim").read_text(encoding="utf-8")
        self.assertNotRegex(observer_source, r"(?mi)^\s*(?:[tvxnso]?no?re)?map\b")
        for forbidden in ("startinsert", "setbufline", "appendbufline", "term_sendkeys", "nvim_feedkeys", "chansend", "winrestview", "setpos", "feedkeys"):
            self.assertNotIn(forbidden, observer_source)
        self.assertIn("vim.on_key", observer_source)
        self.assertIn("HP_SCROLL_KEY_EVENTS", observer_source)
        for helper in ("scroll_history_wheel_action.py", "scroll_history_target.py"):
            helper_source = (repo / "tests/hp" / helper).read_text(encoding="utf-8", errors="replace")
            for forbidden in ("pane.scroll", "nvim_feedkeys", "winrestview", "setpos", "setbufline", "appendbufline", "term_sendkeys", "feedkeys"):
                self.assertNotIn(forbidden, helper_source)
        procedure_log = (capture / "procedure.log").read_text(encoding="utf-8", errors="replace")
        self.assertIn("HP_HERDR_TUI_RUNNER:", procedure_log)
        self.assertIn("--clean", procedure_log)
        self.assertIn("scroll_history_observer.vim", procedure_log)
        self.assertIn("HP_SCROLL_KEY_EVENTS", procedure_log)

        startup = _load(capture / "scroll-input-startup.json")
        self.assertIsInstance(startup.get("pid"), int)
        self.assertTrue(startup.get("start"))
        self.assertTrue(startup.get("nonce"))
        self.assertTrue(str(startup.get("script", "")).endswith("scroll_history_fixture.py"))
        for key in ("stdin_isatty", "stdout_isatty", "stderr_isatty"):
            self.assertIs(startup.get(key), True, f"fixture {key} not true")
        self.assertGreaterEqual(int(startup.get("rows", 0)), 8)
        self.assertNotIn(str(startup["nonce"]), " ".join(str(x) for x in (startup.get("argv") or [])))
        nonce = str(startup["nonce"])
        early_prefix = f"SN_E_{nonce}_"
        late_prefix = f"SN_L_{nonce}_"
        early_count = max(int(startup["rows"]) * 3 + 12, 80)
        late_count = int(startup["rows"]) + 1
        first_early = f"{early_prefix}0000"
        last_early = f"{early_prefix}{early_count - 1:04d}"
        late_final = f"{late_prefix}{late_count - 1:04d}"

        emitted = _load(capture / "scroll-input-emitted.json")
        self.assertEqual(emitted.get("nonce"), nonce)
        self.assertEqual(emitted.get("early_prefix"), early_prefix)
        self.assertEqual(emitted.get("late_prefix"), late_prefix)
        self.assertEqual(emitted.get("early_count"), early_count)
        self.assertEqual(emitted.get("late_count"), late_count)
        self.assertEqual(emitted.get("first_early"), first_early)
        self.assertEqual(emitted.get("last_early"), last_early)
        self.assertEqual(emitted.get("late_final_line"), late_final)
        self.assertIs(emitted.get("lines_have_ansi"), False)
        self.assertIs(emitted.get("mouse_sequences_emitted"), False)

        labels = (
            "base0", "post-wheel-up", "post-wheel-up-stable",
            "post-wheel-down", "post-wheel-down-stable",
            "pre-native", "post-native-b", "post-native-b-stable",
            "base-native-u", "post-native-u", "post-native-u-stable",
        )
        obs = {
            label: _load(capture / f"scroll-history-{label}-observation.json")
            for label in labels
        }
        base = obs["base0"]
        origin = base.get("origin_pane") or {}
        for key in ("pane_id", "tab_id", "workspace_id", "terminal_id"):
            self.assertTrue(origin.get(key), f"origin missing {key}")
        session = str(base.get("session"))
        self.assertTrue((base.get("session_entry") or {}).get("running"))
        snapshot = base.get("snapshot") or {}
        self.assertTrue(snapshot.get("version"))
        self.assertTrue(snapshot.get("protocol"))
        self.assertTrue(base.get("origin_process_has_nvim"))
        primary_base = _primary(base)
        run_base = primary_base.get("run") or {}
        config_base = primary_base.get("config") or {}
        ready_base = primary_base.get("ready") or {}
        layout_export = primary_base.get("layout_export") or {}
        self.assertEqual(layout_export.get("root_command"), run_base.get("command"))
        repo_text = str(repo)
        for role in ("supervisor", "client"):
            fact = _fact(base, role)
            self.assertTrue(any(repo_text in str(part) for part in (fact.get("cmdline") or [])), f"{role} not bound to repo")

        fixture = _fact(base, "fixture")
        supervisor = _fact(base, "supervisor")
        child = _fact(base, "child")
        client = _fact(base, "client")
        nvim = _fact(base, "nvim")
        outer = _fact(base, "outer")
        terminal_job = _fact(base, "terminal_job")
        for role, fact in (("fixture", fixture), ("supervisor", supervisor), ("child", child),
                           ("client", client), ("nvim", nvim), ("outer", outer), ("terminal_job", terminal_job)):
            _assert_live(fact, f"base0 {role}")
        self.assertEqual(fixture.get("pid"), startup["pid"])
        self.assertEqual(str(fixture.get("start")), str(startup["start"]))
        self.assertTrue(primary_base.get("matches_startup_fixture"))
        self.assertEqual(child.get("pid"), fixture.get("pid"))
        self.assertEqual(str(child.get("start")), str(fixture.get("start")))
        controller = primary_base.get("controller")
        self.assertIsInstance(controller, dict)
        self.assertEqual(controller.get("process", {}).get("pid"), client.get("pid"))
        self.assertEqual(controller.get("pane_id"), origin["pane_id"])
        self.assertEqual(controller.get("terminal_id"), origin["terminal_id"])
        controls = _identities(base).get("controls")
        self.assertIsInstance(controls, list)
        self.assertTrue(controls)
        for item in controls:
            _assert_live(item, "base0 control")
            self.assertTrue(item.get("is_descendant_of_client"))
        self.assertTrue(base.get("terminal_job_is_ancestor_of_client"))

        base_hist = (base.get("history") or {}).get("observer_latest")
        self.assertIsInstance(base_hist, dict)
        self.assertIs(base_hist.get("terminal"), True)
        self.assertIsInstance(base_hist.get("time_us"), int)
        last_time_us = [base_hist["time_us"]]
        self.assertEqual(base_hist.get("mode"), "t")
        self.assertEqual(base_hist.get("nvim_pid"), nvim.get("pid"))
        self.assertEqual(base_hist.get("job_pid"), terminal_job.get("pid"))
        self.assertEqual(base_hist.get("mouse"), "nvi")
        self.assertEqual(base_hist.get("mousescroll"), "ver:3,hor:6")
        term_buffer = base_hist.get("buffer")
        term_win = base_hist.get("winid")
        self.assertTrue(term_buffer and term_win)
        self.assertIn("-- TERMINAL --", base["screens"]["origin_text"])
        self.assertIn(late_final, base["screens"]["origin_text"])
        self.assertNotIn(early_prefix, base["screens"]["origin_text"])
        self.assertIn(late_final, base["screens"]["outer_text"])
        self.assertNotIn(early_prefix, base["screens"]["outer_text"])
        base_visible = base_hist["visible_lines"]
        base_all = base_hist["buffer_lines"]
        self.assertIn(late_final, base_visible)
        self.assertFalse(any(line.startswith(early_prefix) for line in base_visible))
        self.assertIn(first_early, base_all)
        self.assertIn(last_early, base_all)
        self.assertIn(late_final, base_all)
        self.assertGreater(int(base_hist["line_count"]), int(base_hist["height"]))
        base_top = int(base_hist["topline"])
        self.assertGreater(base_top, 1)
        self.assertLessEqual(base_top - max(int(base_hist["height"]) // 2, 1), early_count + 1)

        target = _load(capture / "scroll-history-target.json")
        target_x = int(target.get("x", 0))
        target_y = int(target.get("y", 0))
        self.assertGreater(target_x, 0)
        self.assertGreater(target_y, 0)
        target_marker = str(target.get("marker", ""))
        self.assertTrue(target_marker.startswith(late_prefix))
        outer_lines = base["screens"]["outer_text"].splitlines()
        self.assertGreaterEqual(len(outer_lines), target_y)
        selected_line = outer_lines[target_y - 1]
        self.assertGreaterEqual(len(selected_line), target_x - 1 + len(target_marker))
        self.assertEqual(selected_line[target_x - 1:target_x - 1 + len(target_marker)], target_marker)
        self.assertIn(target_marker, base["screens"]["origin_text"])

        def journal_empty(observation, label):
            journal = observation.get("journal") or {}
            self.assertTrue(journal.get("exists"), f"{label} journal missing")
            self.assertTrue(journal.get("identity_and_shape_valid"), f"{label} journal schema/identity invalid")
            self.assertEqual(journal.get("byte_length"), 0, f"{label} original agent received input")
            self.assertEqual(journal.get("bytes_b64"), "", f"{label} original agent received input")

        journal_empty(base, "base0")
        self.assertFalse((base.get("return_status") or {}).get("exists"))
        self.assertFalse(base.get("return_marker_present"))

        def check_common(observation, label, mode_expected):
            if isinstance(mode_expected, str):
                mode_expected = (mode_expected,)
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
                f"{label} control identity changed",
            )
            for item in current_controls:
                _assert_live(item, f"{label} control")
                self.assertTrue(item.get("is_descendant_of_client"))
            self.assertTrue(observation.get("terminal_job_is_ancestor_of_client"))
            primary = _primary(observation)
            run, config, ready = primary.get("run") or {}, primary.get("config") or {}, primary.get("ready") or {}
            for key in ("id", "name", "origin_tab_id", "pane_id", "tab_id", "terminal_id"):
                self.assertEqual(run.get(key), run_base.get(key), f"{label} run {key} changed")
                self.assertEqual(config.get(key), config_base.get(key), f"{label} config {key} changed")
            self.assertEqual(ready.get("run_id"), ready_base.get("run_id"))
            self.assertEqual(ready.get("child"), ready_base.get("child"))
            self.assertEqual(ready.get("supervisor"), ready_base.get("supervisor"))
            self.assertFalse(any((primary.get("flags") or {}).values()), f"{label} completion/withdrawal/failure flag")
            self.assertTrue(primary.get("controller_record_present"), f"{label} controller missing")
            post_controller = primary.get("controller")
            self.assertIsInstance(post_controller, dict)
            self.assertEqual(post_controller.get("process"), controller.get("process"))
            self.assertEqual(post_controller.get("pane_id"), origin["pane_id"])
            self.assertEqual(post_controller.get("terminal_id"), origin["terminal_id"])
            current_origin = observation.get("origin_pane") or {}
            for key in ("pane_id", "tab_id", "workspace_id", "terminal_id"):
                self.assertEqual(current_origin.get(key), origin.get(key), f"{label} origin {key} changed")
            self.assertTrue(observation["screens"].get("origin_text"))
            self.assertTrue(observation["screens"].get("outer_text"))
            journal_empty(observation, label)
            self.assertFalse((observation.get("return_status") or {}).get("exists"))
            self.assertFalse(observation.get("return_marker_present"))
            hist = (observation.get("history") or {}).get("observer_latest")
            self.assertIsInstance(hist, dict, f"{label} observer state missing")
            self.assertIs(hist.get("terminal"), True)
            self.assertIn(hist.get("mode"), mode_expected, f"{label} mode mismatch")
            self.assertEqual(hist.get("mouse"), "nvi")
            self.assertEqual(hist.get("mousescroll"), "ver:3,hor:6")
            self.assertIsInstance(hist.get("time_us"), int)
            self.assertGreater(hist["time_us"], last_time_us[0], f"{label} observer clock did not advance")
            last_time_us[0] = hist["time_us"]
            self.assertEqual(hist.get("nvim_pid"), nvim.get("pid"))
            self.assertEqual(hist.get("buffer"), term_buffer)
            self.assertEqual(hist.get("winid"), term_win)
            self.assertEqual(hist.get("job_pid"), terminal_job.get("pid"))
            return hist

        def action(name, expected_keys, prior_obs, next_obs):
            value = _load(capture / f"scroll-history-action-{name}.json")
            self.assertEqual(value.get("keys"), expected_keys)
            self.assertEqual(value.get("session"), session)
            self.assertEqual(value.get("pane"), origin["pane_id"])
            self.assertEqual(value.get("status"), 0)
            argv = [str(x) for x in (value.get("argv") or [])]
            self.assertEqual(argv[1:], ["--session", session, "pane", "send-keys", origin["pane_id"], *expected_keys])
            self.assertTrue(os.path.isabs(argv[0]))
            self.assertGreaterEqual(float(value["time"]), float(prior_obs["time"]))
            self.assertLessEqual(float(value["time"]), float(next_obs["time"]))
            return value

        up_labels = [f"wheel-up-{index:02d}" for index in range(1, 11)]
        down_labels = [f"wheel-down-{index:02d}" for index in range(1, 21)]

        def wheel_action(name, direction, prior_obs, next_obs):
            value = _load(capture / f"scroll-history-wheel-action-{name}.json")
            self.assertEqual(value.get("direction"), direction)
            self.assertEqual(int(value.get("x")), target_x)
            self.assertEqual(int(value.get("y")), target_y)
            cb = 64 if direction == "up" else 65
            decoded = f"\x1b[<{cb};{target_x};{target_y}M".encode("ascii")
            self.assertEqual(value.get("decoded_bytes_hex"), decoded.hex())
            self.assertEqual(value.get("decoded_bytes_b64"), base64.b64encode(decoded).decode("ascii"))
            hex_args = [f"{byte:02x}" for byte in decoded]
            self.assertEqual(value.get("hex_args"), hex_args)
            tmux_bin = str(value.get("tmux_bin") or "")
            self.assertTrue(os.path.isabs(tmux_bin))
            self.assertEqual(
                value.get("argv"),
                [tmux_bin, "-L", str(value.get("tmux_socket")), "send-keys", "-t", str(value.get("tui_pane")), "-H", *hex_args],
            )
            self.assertEqual(value.get("status"), 0)
            self.assertGreaterEqual(float(value["time"]), float(prior_obs["time"]))
            self.assertLessEqual(float(value["time"]), float(next_obs["time"]))
            return value

        def wheel_keys(observation, direction):
            events = ((observation.get("history") or {}).get("key_events") or [])
            wanted = "ScrollWheelUp" if direction == "up" else "ScrollWheelDown"
            return [
                event for event in events
                if isinstance(event, dict)
                and wanted in str(event.get("keytrans", ""))
                and int(event.get("time_us", 0)) > 0
            ]

        wait_base = _load(capture / "scroll-history-wait-base.json")
        self.assertIs(wait_base.get("matched"), True)
        wait_up = _load(capture / "scroll-history-wait-wheel-up.json")
        self.assertIs(wait_up.get("matched"), True)
        wait_down = _load(capture / "scroll-history-wait-wheel-down.json")
        self.assertIs(wait_down.get("matched"), True)
        wait_b = _load(capture / "scroll-history-wait-wheel-b.json")
        self.assertIs(wait_b.get("matched"), True)
        wait_tail = _load(capture / "scroll-history-wait-wheel-tail.json")
        self.assertIs(wait_tail.get("matched"), True)
        wait_u = _load(capture / "scroll-history-wait-wheel-u.json")
        self.assertIs(wait_u.get("matched"), True)

        first_up_time = None
        for index, name in enumerate(up_labels):
            value = wheel_action(name, "up", base, obs["post-wheel-up"])
            if first_up_time is None:
                first_up_time = float(value["time"])
        up_keys = wheel_keys(obs["post-wheel-up"], "up")
        self.assertTrue(up_keys, "no decoded ScrollWheelUp at Neovim input boundary")
        self.assertFalse(wheel_keys(obs["post-wheel-up"], "down"), "unexpected ScrollWheelDown before wheel-down phase")
        start_us = int(first_up_time * 1_000_000) - 1_000_000
        end_us = int(float(obs["post-wheel-up"]["time"]) * 1_000_000) + 1_000_000
        self.assertTrue(any(start_us <= int(e["time_us"]) <= end_us for e in up_keys), "wheel-up key outside action window")

        post_up_hist = check_common(obs["post-wheel-up"], "post-wheel-up", ("n", "nt", "t"))
        self.assertLess(int(post_up_hist["topline"]), base_top)
        self.assertEqual(int(post_up_hist["height"]), int(base_hist["height"]))
        early_visible_up = [line for line in post_up_hist["visible_lines"] if line.startswith(early_prefix)]
        self.assertTrue(early_visible_up, "wheel up revealed no earlier original marker")
        marker_up = early_visible_up[0]
        self.assertTrue(marker_up.startswith(early_prefix))
        self.assertIn(marker_up, obs["post-wheel-up"]["screens"]["origin_text"])
        self.assertIn(marker_up, obs["post-wheel-up"]["screens"]["outer_text"])
        stable_up_hist = check_common(obs["post-wheel-up-stable"], "post-wheel-up-stable", ("n", "nt", "t"))
        self.assertGreaterEqual(float(obs["post-wheel-up-stable"]["time"]) - float(obs["post-wheel-up"]["time"]), 1.0)
        self.assertEqual(int(stable_up_hist["topline"]), int(post_up_hist["topline"]))
        self.assertIn(marker_up, stable_up_hist["visible_lines"])

        first_down_time = None
        for name in down_labels:
            value = wheel_action(name, "down", obs["post-wheel-up-stable"], obs["post-wheel-down"])
            if first_down_time is None:
                first_down_time = float(value["time"])
        down_keys = wheel_keys(obs["post-wheel-down"], "down")
        self.assertTrue(down_keys, "no decoded ScrollWheelDown at Neovim input boundary")
        down_start_us = int(first_down_time * 1_000_000) - 1_000_000
        down_end_us = int(float(obs["post-wheel-down"]["time"]) * 1_000_000) + 1_000_000
        self.assertTrue(any(down_start_us <= int(e["time_us"]) <= down_end_us for e in down_keys), "wheel-down key outside action window")

        post_down_hist = check_common(obs["post-wheel-down"], "post-wheel-down", ("n", "nt", "t"))
        self.assertGreater(int(post_down_hist["topline"]), int(post_up_hist["topline"]))
        self.assertEqual(int(post_down_hist["height"]), int(base_hist["height"]))
        self.assertIn(late_final, post_down_hist["visible_lines"])
        self.assertFalse(any(line.startswith(early_prefix) for line in post_down_hist["visible_lines"]))
        self.assertIn(late_final, obs["post-wheel-down"]["screens"]["origin_text"])
        self.assertIn(late_final, obs["post-wheel-down"]["screens"]["outer_text"])
        self.assertNotIn(early_prefix, obs["post-wheel-down"]["screens"]["origin_text"])
        self.assertNotIn(early_prefix, obs["post-wheel-down"]["screens"]["outer_text"])
        stable_down_hist = check_common(obs["post-wheel-down-stable"], "post-wheel-down-stable", ("n", "nt", "t"))
        self.assertGreaterEqual(float(obs["post-wheel-down-stable"]["time"]) - float(obs["post-wheel-down"]["time"]), 1.0)
        self.assertEqual(int(stable_down_hist["topline"]), int(post_down_hist["topline"]))
        self.assertIn(late_final, stable_down_hist["visible_lines"])
        self.assertFalse(any(line.startswith(early_prefix) for line in stable_down_hist["visible_lines"]))

        down_mode = str(stable_down_hist.get("mode"))
        mode_action_path = capture / "scroll-history-action-mode-normal.json"
        pre_native = obs["pre-native"]
        if down_mode == "t":
            action("mode-normal", ["ctrl+backslash", "ctrl+n"], obs["post-wheel-down-stable"], pre_native)
            wait_normal = _load(capture / "scroll-history-wait-wheel-normal.json")
            self.assertIs(wait_normal.get("matched"), True)
        else:
            self.assertIn(down_mode, ("n", "nt"))
            self.assertFalse(mode_action_path.exists(), "unexpected mode input when already Normal/Terminal-Normal")
        pre_native_hist = check_common(pre_native, "pre-native", ("n", "nt"))
        self.assertIn(late_final, pre_native_hist["visible_lines"])
        self.assertFalse(any(line.startswith(early_prefix) for line in pre_native_hist["visible_lines"]))
        pre_native_top = int(pre_native_hist["topline"])

        action("native-ctrl-b", ["ctrl+b"], pre_native, obs["post-native-b"])
        post_b_hist = check_common(obs["post-native-b"], "post-native-b", ("n", "nt"))
        self.assertLess(int(post_b_hist["topline"]), pre_native_top)
        self.assertEqual(int(post_b_hist["height"]), int(base_hist["height"]))
        early_visible_b = [line for line in post_b_hist["visible_lines"] if line.startswith(early_prefix)]
        self.assertTrue(early_visible_b)
        marker_b = early_visible_b[0]
        self.assertIn(marker_b, obs["post-native-b"]["screens"]["origin_text"])
        self.assertIn(marker_b, obs["post-native-b"]["screens"]["outer_text"])
        stable_b_hist = check_common(obs["post-native-b-stable"], "post-native-b-stable", ("n", "nt"))
        self.assertGreaterEqual(float(obs["post-native-b-stable"]["time"]) - float(obs["post-native-b"]["time"]), 1.0)
        self.assertEqual(int(stable_b_hist["topline"]), int(post_b_hist["topline"]))
        self.assertIn(marker_b, stable_b_hist["visible_lines"])

        action("native-tail-reset", ["shift+g"], obs["post-native-b-stable"], obs["base-native-u"])
        base_u_hist = check_common(obs["base-native-u"], "base-native-u", ("n", "nt"))
        self.assertGreater(int(base_u_hist["topline"]), int(post_b_hist["topline"]))
        self.assertIn(late_final, base_u_hist["visible_lines"])
        self.assertFalse(any(line.startswith(early_prefix) for line in base_u_hist["visible_lines"]))
        base_u_top = int(base_u_hist["topline"])

        action("native-ctrl-u", ["ctrl+u"], obs["base-native-u"], obs["post-native-u"])
        post_u_hist = check_common(obs["post-native-u"], "post-native-u", ("n", "nt"))
        self.assertLess(int(post_u_hist["topline"]), base_u_top)
        self.assertEqual(int(post_u_hist["height"]), int(base_hist["height"]))
        early_visible_u = [line for line in post_u_hist["visible_lines"] if line.startswith(early_prefix)]
        self.assertTrue(early_visible_u)
        marker_u = early_visible_u[0]
        self.assertIn(marker_u, obs["post-native-u"]["screens"]["origin_text"])
        self.assertIn(marker_u, obs["post-native-u"]["screens"]["outer_text"])
        stable_u_hist = check_common(obs["post-native-u-stable"], "post-native-u-stable", ("n", "nt"))
        self.assertGreaterEqual(float(obs["post-native-u-stable"]["time"]) - float(obs["post-native-u"]["time"]), 1.0)
        self.assertEqual(int(stable_u_hist["topline"]), int(post_u_hist["topline"]))
        self.assertIn(marker_u, stable_u_hist["visible_lines"])


    def test_return_to_input_keeps_original_agent(self):
        capture = _capture_dir("SCROLL-RETURN")
        provenance = _load(capture / "scroll-history-provenance.json")
        repo = Path(str(provenance.get("repo", "")))
        self.assertTrue(repo.is_absolute() and repo.is_dir(), "provenance repo missing/unusable")
        self.assertRegex(str(provenance.get("git_head", "")), r"^[0-9a-f]{40}$")
        self.assertEqual(provenance.get("missing"), [])
        self.assertEqual(provenance.get("empty"), [])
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
            "docs/hp.md",
            "tests/hp/scroll_input_snapshot.py",
            "tests/hp/scroll_history_fixture.py",
            "tests/hp/scroll_history_observer.vim",
            "tests/hp/scroll_history_action.py",
            "tests/hp/scroll_history_return_input.py",
            "tests/hp/scroll_history_wait.py",
            "tests/hp/scroll_history_snapshot.py",
            "tests/hp/test_scroll_history.py",
        }
        hashes = provenance.get("files_sha256") or {}
        self.assertTrue(required_source <= set(hashes), f"missing hashes: {sorted(required_source - set(hashes))}")
        for relative in sorted(required_source):
            expected = hashes[relative]
            self.assertIsInstance(expected, str)
            self.assertEqual(len(expected), 64)
            int(expected, 16)
            path = repo / relative
            self.assertTrue(path.is_file(), f"missing candidate/support {relative}")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), expected, f"changed: {relative}")

        observer_source = (repo / "tests/hp/scroll_history_observer.vim").read_text(encoding="utf-8")
        self.assertNotRegex(observer_source, r"(?mi)^\s*(?:[tvxnso]?no?re)?map\b")
        for forbidden in ("startinsert", "setbufline", "appendbufline", "term_sendkeys", "nvim_feedkeys", "chansend", "winrestview", "setpos", "feedkeys"):
            self.assertNotIn(forbidden, observer_source)
        for helper in ("scroll_history_return_input.py",):
            helper_source = (repo / "tests/hp" / helper).read_text(encoding="utf-8", errors="replace")
            self.assertIn("pane", helper_source)
            self.assertIn("send-text", helper_source)
            self.assertIn("send-keys", helper_source)
            for forbidden in ("pane.scroll", "terminal.scroll", "feedkeys", "nvim_feedkeys", "winrestview", "setpos", "setbufline", "appendbufline", "term_sendkeys"):
                self.assertNotIn(forbidden, helper_source)
        procedure_log = (capture / "procedure.log").read_text(encoding="utf-8", errors="replace")
        self.assertIn("HP_HERDR_TUI_RUNNER:", procedure_log)
        self.assertIn("--clean", procedure_log)
        self.assertIn("scroll_history_observer.vim", procedure_log)
        self.assertIn("scroll_history_return_input.py", procedure_log)

        startup = _load(capture / "scroll-input-startup.json")
        self.assertIsInstance(startup.get("pid"), int)
        self.assertTrue(startup.get("start"))
        self.assertTrue(startup.get("nonce"))
        self.assertTrue(str(startup.get("script", "")).endswith("scroll_history_fixture.py"))
        for key in ("stdin_isatty", "stdout_isatty", "stderr_isatty"):
            self.assertIs(startup.get(key), True, f"fixture {key} not true")
        self.assertGreaterEqual(int(startup.get("rows", 0)), 8)
        self.assertNotIn(str(startup["nonce"]), " ".join(str(x) for x in (startup.get("argv") or [])))
        nonce = str(startup["nonce"])
        early_prefix = f"SN_E_{nonce}_"
        late_prefix = f"SN_L_{nonce}_"
        early_count = max(int(startup["rows"]) * 3 + 12, 80)
        late_count = int(startup["rows"]) + 1
        first_early = f"{early_prefix}0000"
        last_early = f"{early_prefix}{early_count - 1:04d}"
        late_final = f"{late_prefix}{late_count - 1:04d}"
        typed_payload = f"SR_TYPED_{nonce}"
        response_text = f"SR_RESPONSE_{nonce}_ACK"
        self.assertIs(startup.get("return_ack"), True)
        self.assertIs(startup.get("echo_disabled"), True)
        self.assertIs(startup.get("echo_flag"), False)
        self.assertIs(startup.get("echonl_flag"), False)
        self.assertEqual(startup.get("typed_payload"), typed_payload)
        self.assertEqual(startup.get("response_text"), response_text)

        emitted = _load(capture / "scroll-input-emitted.json")
        self.assertEqual(emitted.get("nonce"), nonce)
        self.assertEqual(emitted.get("early_prefix"), early_prefix)
        self.assertEqual(emitted.get("late_prefix"), late_prefix)
        self.assertEqual(emitted.get("early_count"), early_count)
        self.assertEqual(emitted.get("late_count"), late_count)
        self.assertEqual(emitted.get("first_early"), first_early)
        self.assertEqual(emitted.get("last_early"), last_early)
        self.assertEqual(emitted.get("late_final_line"), late_final)
        self.assertIs(emitted.get("lines_have_ansi"), False)
        self.assertIs(emitted.get("mouse_sequences_emitted"), False)
        self.assertIs(emitted.get("return_ack"), True)
        self.assertIs(emitted.get("echo_disabled"), True)
        self.assertEqual(emitted.get("typed_payload"), typed_payload)
        self.assertEqual(emitted.get("response_text"), response_text)

        response = _load(capture / "scroll-history-return-response.json")
        self.assertEqual(response.get("pid"), startup.get("pid"))
        self.assertEqual(str(response.get("start")), str(startup.get("start")))
        self.assertEqual(response.get("nonce"), nonce)
        self.assertEqual(response.get("typed_payload"), typed_payload)
        self.assertEqual(response.get("response_text"), response_text)
        self.assertIs(response.get("echo_disabled"), True)
        self.assertIs(response.get("echo_flag"), False)
        self.assertIs(response.get("echonl_flag"), False)
        self.assertIs(response.get("emitted"), True)
        receipt_ns = response.get("receipt_time_ns")
        emission_ns = response.get("emission_time_ns")
        self.assertIsInstance(receipt_ns, int)
        self.assertIsInstance(emission_ns, int)
        self.assertGreater(receipt_ns, 0)
        self.assertGreaterEqual(emission_ns, receipt_ns)

        labels = (
            "base0", "pre-browse", "post-browse", "post-browse-stable",
            "tail-reset", "pre-typed", "pre-typed-stable",
            "post-response", "post-response-stable",
        )
        obs = {
            label: _load(capture / f"scroll-history-{label}-observation.json")
            for label in labels
        }
        base = obs["base0"]
        origin = base.get("origin_pane") or {}
        for key in ("pane_id", "tab_id", "workspace_id", "terminal_id"):
            self.assertTrue(origin.get(key), f"origin missing {key}")
        session = str(base.get("session"))
        self.assertTrue((base.get("session_entry") or {}).get("running"))
        snapshot = base.get("snapshot") or {}
        self.assertTrue(snapshot.get("version"))
        self.assertTrue(snapshot.get("protocol"))
        self.assertTrue(base.get("origin_process_has_nvim"))
        primary_base = _primary(base)
        run_base = primary_base.get("run") or {}
        config_base = primary_base.get("config") or {}
        ready_base = primary_base.get("ready") or {}
        layout_export = primary_base.get("layout_export") or {}
        self.assertEqual(layout_export.get("root_command"), run_base.get("command"))
        repo_text = str(repo)
        for role in ("supervisor", "client"):
            fact = _fact(base, role)
            self.assertTrue(any(repo_text in str(part) for part in (fact.get("cmdline") or [])), f"{role} not bound to repo")

        fixture = _fact(base, "fixture")
        supervisor = _fact(base, "supervisor")
        child = _fact(base, "child")
        client = _fact(base, "client")
        nvim = _fact(base, "nvim")
        outer = _fact(base, "outer")
        terminal_job = _fact(base, "terminal_job")
        for role, fact in (("fixture", fixture), ("supervisor", supervisor), ("child", child),
                           ("client", client), ("nvim", nvim), ("outer", outer), ("terminal_job", terminal_job)):
            _assert_live(fact, f"base0 {role}")
        self.assertEqual(fixture.get("pid"), startup["pid"])
        self.assertEqual(str(fixture.get("start")), str(startup["start"]))
        self.assertTrue(primary_base.get("matches_startup_fixture"))
        self.assertEqual(child.get("pid"), fixture.get("pid"))
        self.assertEqual(str(child.get("start")), str(fixture.get("start")))
        controller = primary_base.get("controller")
        self.assertIsInstance(controller, dict)
        self.assertEqual(controller.get("process", {}).get("pid"), client.get("pid"))
        self.assertEqual(controller.get("pane_id"), origin["pane_id"])
        self.assertEqual(controller.get("terminal_id"), origin["terminal_id"])
        controls = _identities(base).get("controls")
        self.assertIsInstance(controls, list)
        self.assertTrue(controls)
        for item in controls:
            _assert_live(item, "base0 control")
            self.assertTrue(item.get("is_descendant_of_client"))
        self.assertTrue(base.get("terminal_job_is_ancestor_of_client"))

        base_hist = (base.get("history") or {}).get("observer_latest")
        self.assertIsInstance(base_hist, dict)
        self.assertIs(base_hist.get("terminal"), True)
        self.assertIsInstance(base_hist.get("time_us"), int)
        last_time_us = [base_hist["time_us"]]
        self.assertEqual(base_hist.get("mode"), "t")
        self.assertEqual(base_hist.get("nvim_pid"), nvim.get("pid"))
        self.assertEqual(base_hist.get("job_pid"), terminal_job.get("pid"))
        term_buffer = base_hist.get("buffer")
        term_win = base_hist.get("winid")
        self.assertTrue(term_buffer and term_win)
        self.assertIn("-- TERMINAL --", base["screens"]["origin_text"])
        self.assertIn(late_final, base["screens"]["origin_text"])
        self.assertNotIn(early_prefix, base["screens"]["origin_text"])
        self.assertNotIn(response_text, base["screens"]["origin_text"])
        self.assertIn(late_final, base["screens"]["outer_text"])
        self.assertNotIn(early_prefix, base["screens"]["outer_text"])
        self.assertNotIn(response_text, base["screens"]["outer_text"])
        base_visible = base_hist["visible_lines"]
        base_all = base_hist["buffer_lines"]
        self.assertIn(late_final, base_visible)
        self.assertFalse(any(line.startswith(early_prefix) for line in base_visible))
        self.assertNotIn(response_text, base_visible)
        self.assertNotIn(response_text, base_all)
        self.assertIn(first_early, base_all)
        self.assertIn(last_early, base_all)
        self.assertIn(late_final, base_all)
        self.assertGreater(int(base_hist["line_count"]), int(base_hist["height"]))
        base_top = int(base_hist["topline"])
        self.assertGreater(base_top, 1)
        self.assertLessEqual(base_top - max(int(base_hist["height"]) // 2, 1), early_count + 1)
        journal_base = base.get("journal") or {}
        self.assertTrue(journal_base.get("exists"))
        self.assertTrue(journal_base.get("identity_and_shape_valid"))
        self.assertEqual(journal_base.get("byte_length"), 0)
        self.assertFalse((base.get("return_status") or {}).get("exists"))
        self.assertFalse(base.get("return_marker_present"))

        def journal_data(observation, label):
            journal = observation.get("journal") or {}
            self.assertTrue(journal.get("exists"), f"{label} journal missing")
            self.assertTrue(journal.get("identity_and_shape_valid"), f"{label} journal invalid")
            return base64.b64decode(journal.get("bytes_b64") or "", validate=True)

        def journal_empty(observation, label):
            self.assertEqual(len(journal_data(observation, label)), 0, f"{label} agent received unexpected input")

        allowed_inputs = [typed_payload.encode("ascii") + ending for ending in (b"\n", b"\r", b"\r\n")]

        def check_common(observation, label, mode_expected):
            self.assertEqual(observation.get("label"), label)
            self.assertEqual(len(observation.get("runs") or []), 1, f"{label} extra/missing runs")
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
                f"{label} control identity changed",
            )
            for item in current_controls:
                _assert_live(item, f"{label} control")
                self.assertTrue(item.get("is_descendant_of_client"))
            self.assertTrue(observation.get("terminal_job_is_ancestor_of_client"))
            primary = _primary(observation)
            run, config, ready = primary.get("run") or {}, primary.get("config") or {}, primary.get("ready") or {}
            for key in ("id", "name", "origin_tab_id", "pane_id", "tab_id", "terminal_id"):
                self.assertEqual(run.get(key), run_base.get(key), f"{label} run {key} changed")
                self.assertEqual(config.get(key), config_base.get(key), f"{label} config {key} changed")
            self.assertEqual(ready.get("run_id"), ready_base.get("run_id"))
            self.assertEqual(ready.get("child"), ready_base.get("child"))
            self.assertEqual(ready.get("supervisor"), ready_base.get("supervisor"))
            self.assertFalse(any((primary.get("flags") or {}).values()), f"{label} completion/withdrawal/failure flag")
            self.assertTrue(primary.get("controller_record_present"), f"{label} controller missing")
            post_controller = primary.get("controller")
            self.assertIsInstance(post_controller, dict)
            self.assertEqual(post_controller.get("process"), controller.get("process"))
            self.assertEqual(post_controller.get("pane_id"), origin["pane_id"])
            self.assertEqual(post_controller.get("terminal_id"), origin["terminal_id"])
            current_origin = observation.get("origin_pane") or {}
            for key in ("pane_id", "tab_id", "workspace_id", "terminal_id"):
                self.assertEqual(current_origin.get(key), origin.get(key), f"{label} origin {key} changed")
            self.assertTrue(observation["screens"].get("origin_text"))
            self.assertTrue(observation["screens"].get("outer_text"))
            self.assertFalse((observation.get("return_status") or {}).get("exists"))
            self.assertFalse(observation.get("return_marker_present"))
            hist = (observation.get("history") or {}).get("observer_latest")
            self.assertIsInstance(hist, dict, f"{label} observer state missing")
            self.assertIs(hist.get("terminal"), True)
            self.assertIn(hist.get("mode"), mode_expected, f"{label} mode mismatch")
            self.assertIsInstance(hist.get("time_us"), int)
            self.assertGreater(hist["time_us"], last_time_us[0], f"{label} observer clock did not advance")
            last_time_us[0] = hist["time_us"]
            self.assertEqual(hist.get("nvim_pid"), nvim.get("pid"))
            self.assertEqual(hist.get("buffer"), term_buffer)
            self.assertEqual(hist.get("winid"), term_win)
            self.assertEqual(hist.get("job_pid"), terminal_job.get("pid"))
            return hist

        def action(name, expected_keys, prior_obs, next_obs):
            value = _load(capture / f"scroll-history-action-{name}.json")
            self.assertEqual(value.get("keys"), expected_keys)
            self.assertEqual(value.get("session"), session)
            self.assertEqual(value.get("pane"), origin["pane_id"])
            self.assertEqual(value.get("status"), 0)
            argv = [str(x) for x in (value.get("argv") or [])]
            self.assertEqual(argv[1:], ["--session", session, "pane", "send-keys", origin["pane_id"], *expected_keys])
            self.assertTrue(os.path.isabs(argv[0]))
            self.assertGreaterEqual(float(value["time"]), float(prior_obs["time"]))
            self.assertLessEqual(float(value["time"]), float(next_obs["time"]))
            return value

        for name in ("base0", "normal", "browse", "tail", "return", "response"):
            wait = _load(capture / f"scroll-history-wait-{name}.json")
            self.assertIs(wait.get("matched"), True, f"wait-{name} not matched: {wait.get('reason')}")

        pre_browse = obs["pre-browse"]
        pre_browse_hist = check_common(pre_browse, "pre-browse", ("n", "nt"))
        action("mode-normal", ["ctrl+backslash", "ctrl+n"], base, pre_browse)
        journal_empty(pre_browse, "pre-browse")
        self.assertIn(late_final, pre_browse_hist["visible_lines"])
        self.assertFalse(any(line.startswith(early_prefix) for line in pre_browse_hist["visible_lines"]))
        self.assertNotIn(response_text, pre_browse_hist["buffer_lines"])
        pre_browse_top = int(pre_browse_hist["topline"])

        post_browse = obs["post-browse"]
        post_browse_hist = check_common(post_browse, "post-browse", ("n", "nt"))
        action("ctrl-b", ["ctrl+b"], pre_browse, post_browse)
        self.assertLess(int(post_browse_hist["topline"]), pre_browse_top)
        self.assertEqual(int(post_browse_hist["height"]), int(base_hist["height"]))
        early_visible = [line for line in post_browse_hist["visible_lines"] if line.startswith(early_prefix)]
        self.assertTrue(early_visible, "native browsing revealed no earlier original marker")
        marker = early_visible[0]
        self.assertIn(marker, post_browse["screens"]["origin_text"])
        self.assertIn(marker, post_browse["screens"]["outer_text"])
        self.assertNotIn(response_text, post_browse_hist["buffer_lines"])
        journal_empty(post_browse, "post-browse")
        stable_browse = obs["post-browse-stable"]
        stable_browse_hist = check_common(stable_browse, "post-browse-stable", ("n", "nt"))
        self.assertGreaterEqual(float(stable_browse["time"]) - float(post_browse["time"]), 1.0)
        self.assertEqual(int(stable_browse_hist["topline"]), int(post_browse_hist["topline"]))
        self.assertIn(marker, stable_browse_hist["visible_lines"])
        journal_empty(stable_browse, "post-browse-stable")

        tail_reset = obs["tail-reset"]
        tail_reset_hist = check_common(tail_reset, "tail-reset", ("n", "nt"))
        action("tail-reset", ["shift+g"], stable_browse, tail_reset)
        self.assertGreater(int(tail_reset_hist["topline"]), int(post_browse_hist["topline"]))
        self.assertIn(late_final, tail_reset_hist["visible_lines"])
        self.assertFalse(any(line.startswith(early_prefix) for line in tail_reset_hist["visible_lines"]))
        self.assertNotIn(response_text, tail_reset_hist["buffer_lines"])
        journal_empty(tail_reset, "tail-reset")

        pre_typed = obs["pre-typed"]
        pre_typed_hist = check_common(pre_typed, "pre-typed", ("t",))
        action("enter-input", ["i"], tail_reset, pre_typed)
        self.assertIn(late_final, pre_typed_hist["visible_lines"])
        self.assertFalse(any(line.startswith(early_prefix) for line in pre_typed_hist["visible_lines"]))
        self.assertNotIn(response_text, pre_typed_hist["buffer_lines"])
        self.assertIn("-- TERMINAL --", pre_typed["screens"]["origin_text"])
        journal_empty(pre_typed, "pre-typed")
        pre_typed_stable = obs["pre-typed-stable"]
        pre_typed_stable_hist = check_common(pre_typed_stable, "pre-typed-stable", ("t",))
        self.assertGreaterEqual(float(pre_typed_stable["time"]) - float(pre_typed["time"]), 1.0)
        self.assertIn(late_final, pre_typed_stable_hist["visible_lines"])
        self.assertFalse(any(line.startswith(early_prefix) for line in pre_typed_stable_hist["visible_lines"]))
        self.assertNotIn(response_text, pre_typed_stable_hist["buffer_lines"])
        journal_empty(pre_typed_stable, "pre-typed-stable")

        typed_record = _load(capture / "scroll-history-return-input-typed.json")
        self.assertEqual(typed_record.get("status"), 0)
        self.assertEqual(typed_record.get("label"), "typed")
        self.assertEqual(typed_record.get("session"), session)
        self.assertEqual(typed_record.get("pane"), origin["pane_id"])
        self.assertEqual(typed_record.get("text"), typed_payload)
        text_action = typed_record.get("text_action") or {}
        enter_action = typed_record.get("enter_action") or {}
        herdr_bin = str(text_action.get("argv", [""])[0])
        self.assertTrue(os.path.isabs(herdr_bin))
        self.assertEqual(text_action.get("argv"), [herdr_bin, "--session", session, "pane", "send-text", origin["pane_id"], typed_payload])
        self.assertEqual(enter_action.get("argv"), [herdr_bin, "--session", session, "pane", "send-keys", origin["pane_id"], "enter"])
        self.assertEqual(text_action.get("status"), 0)
        self.assertEqual(enter_action.get("status"), 0)
        self.assertGreaterEqual(float(text_action["time"]), float(pre_typed_stable["time"]))
        self.assertLessEqual(float(text_action["ended_time"]), float(enter_action["time"]) + 0.5)
        self.assertIsInstance(enter_action.get("time_ns"), int)
        self.assertIsInstance(text_action.get("time_ns"), int)
        self.assertGreaterEqual(receipt_ns, enter_action["time_ns"])
        self.assertGreaterEqual(enter_action.get("ended_time_ns", 0), enter_action["time_ns"])
        self.assertGreaterEqual(emission_ns, receipt_ns)

        post_response = obs["post-response"]
        post_response_hist = check_common(post_response, "post-response", ("t",))
        journal_bytes = journal_data(post_response, "post-response")
        self.assertIn(journal_bytes, allowed_inputs, "ordinary typed payload/Enter receipt mismatch")
        all_response_lines = post_response_hist["buffer_lines"]
        visible_response_lines = post_response_hist["visible_lines"]
        self.assertIn(response_text, visible_response_lines, "fixture response marker not visible at local tail")
        self.assertEqual(all_response_lines.count(response_text), 1)
        self.assertLess(all_response_lines.index(late_final), all_response_lines.index(response_text), "response not appended after late original output")
        self.assertIn(first_early, all_response_lines)
        self.assertIn(last_early, all_response_lines)
        self.assertIn(late_final, all_response_lines)
        self.assertIn(response_text, post_response["screens"]["origin_text"])
        self.assertIn(response_text, post_response["screens"]["outer_text"])
        self.assertNotIn(response_text, base["screens"]["origin_text"])
        self.assertNotIn(response_text, base["screens"]["outer_text"])
        self.assertGreaterEqual(emission_ns, int(base["time"] * 1_000_000_000))
        self.assertLessEqual(emission_ns, int(post_response_hist["time_us"]) * 1000 + 1_000_000_000)
        stable_response = obs["post-response-stable"]
        stable_response_hist = check_common(stable_response, "post-response-stable", ("t",))
        self.assertGreaterEqual(float(stable_response["time"]) - float(post_response["time"]), 1.0)
        self.assertIn(response_text, stable_response_hist["visible_lines"])
        self.assertEqual(stable_response_hist["buffer_lines"].count(response_text), 1)
        self.assertIn(late_final, stable_response_hist["buffer_lines"])
        self.assertIn("-- TERMINAL --", stable_response["screens"]["origin_text"])
        self.assertIn(response_text, stable_response["screens"]["origin_text"])
        self.assertEqual(journal_data(stable_response, "post-response-stable"), journal_bytes)


if __name__ == "__main__":
    unittest.main()
