"""Retained LIFE-REATTACH validator over fresh real-Herdr/real-Neovim captures."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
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
    for name in ("CAPTURE_DIR", "VERIFICATION_CAPTURE_DIR", "HERDR_RUNNER_CAPTURE_DIR"):
        value = os.environ.get(name)
        if value:
            path = Path(value)
            if not path.is_absolute() or not path.is_dir():
                raise RuntimeError(f"{name} must identify an existing absolute capture directory")
            return path
    raise RuntimeError("set CAPTURE_DIR/VERIFICATION_CAPTURE_DIR/HERDR_RUNNER_CAPTURE_DIR")


def _load(path: Path) -> Any:
    if not path.is_file():
        raise AssertionError(f"missing retained evidence file: {path.name}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise AssertionError(f"invalid JSON in {path.name}: {error}") from error


def _facts(obs: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        item["label"]: item
        for item in (obs.get("identity_facts") or [])
        if isinstance(item, dict) and isinstance(item.get("label"), str)
    }


def _assert_live(fact: dict[str, Any] | None, label: str, context: str, live: bool = True) -> None:
    if not isinstance(fact, dict):
        raise AssertionError(f"{context}: missing identity fact {label}")
    if bool(fact.get("live")) is not live:
        raise AssertionError(f"{context}: {label} live expected {live}: {json.dumps(fact, default=str)}")
    if live and fact.get("state") == "Z":
        raise AssertionError(f"{context}: {label} is zombie")


def _same(fact: dict[str, Any] | None, expected: dict[str, Any], context: str) -> None:
    _assert_live(fact, expected.get("label", "identity"), context)
    if fact.get("pid") != expected.get("pid") or str(fact.get("start")) != str(expected.get("start")):
        raise AssertionError(f"{context}: identity changed expected={expected} actual={fact}")


def _run_by_id(obs: dict[str, Any], run_id: str | None) -> dict[str, Any]:
    for item in obs.get("runs") or []:
        if isinstance(item, dict) and (item.get("run") or {}).get("id") == run_id:
            return item
    raise AssertionError(f"run {run_id} missing from observation {obs.get('label')}")


def _marker_matches(line: Any, marker: str) -> bool:
    return isinstance(line, str) and line.rstrip() == marker


def _has_marker(lines: list[Any], marker: str) -> bool:
    return any(_marker_matches(line, marker) for line in lines)


def _marker_order(lines: list[Any], markers: list[str], context: str) -> None:
    positions = []
    for marker in markers:
        hits = [index for index, line in enumerate(lines) if _marker_matches(line, marker)]
        if len(hits) != 1:
            raise AssertionError(f"{context}: marker {marker!r} count {len(hits)}")
        positions.append(hits[0])
    if positions != sorted(positions) or len(set(positions)) != len(positions):
        raise AssertionError(f"{context}: markers out of order")


class TestScrollLifecycle(unittest.TestCase):
    def test_takeover_restores_same_agent_screen_and_output(self):
        capture = _capture_dir("LIFE-REATTACH")
        provenance = _load(capture / "lifecycle-provenance.json")
        repo = Path(str(provenance.get("repo", "")))
        self.assertTrue(repo.is_absolute() and repo.is_dir(), "provenance repo missing")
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
            "tests/hp/scroll_lifecycle_common.py",
            "tests/hp/scroll_lifecycle_fixture.py",
            "tests/hp/scroll_lifecycle_observer.vim",
            "tests/hp/scroll_lifecycle_wrapper.py",
            "tests/hp/scroll_lifecycle_setup.py",
            "tests/hp/scroll_lifecycle_snapshot.py",
            "tests/hp/scroll_lifecycle_action.py",
            "tests/hp/scroll_lifecycle_wait.py",
            "tests/hp/test_scroll_lifecycle.py",
        }
        hashes = provenance.get("files_sha256") or {}
        self.assertTrue(required_source <= set(hashes), f"missing source hashes {sorted(required_source - set(hashes))}")
        for relative in sorted(required_source):
            digest = hashes[relative]
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            path = repo / relative
            self.assertTrue(path.is_file(), f"missing current source/support {relative}")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest, f"changed after capture: {relative}")
        observer_source = (repo / "tests/hp/scroll_lifecycle_observer.vim").read_text(encoding="utf-8")
        self.assertNotRegex(observer_source, r"(?mi)^\s*(?:[tvxnso]?no?re)?map\b")
        for forbidden in ("startinsert", "setbufline", "appendbufline", "term_sendkeys", "nvim_feedkeys", "chansend", "winrestview", "setpos", "feedkeys"):
            self.assertNotIn(forbidden, observer_source)
        fixture_source = (repo / "tests/hp/scroll_lifecycle_fixture.py").read_text(encoding="utf-8")
        for forbidden in ("pane.send", "send_text", "send_keys", "feedkeys", "setbufline", "nvim_feedkeys"):
            self.assertNotIn(forbidden, fixture_source)
        procedure_log = (capture / "procedure.log").read_text(encoding="utf-8", errors="replace")
        self.assertIn("HP_HERDR_TUI_RUNNER:", procedure_log)
        self.assertIn("HP_HERDR_TUI_LIFECYCLE_SETUP:", procedure_log)
        self.assertIn("--clean", procedure_log)
        self.assertIn("scroll_lifecycle_observer.vim", procedure_log)

        setup = _load(capture / "lifecycle-bindings.json")
        capture = Path(setup["capture_dir"])
        paths = setup["paths"]
        roles = setup["roles"]
        self.assertTrue(setup["session"])
        self.assertTrue(setup["runtime_short"])
        self.assertTrue(Path(setup["physical_runtime"]).is_dir())
        self.assertTrue(Path(setup["store"]).is_dir())
        self.assertEqual(roles["old"]["tab_id"], roles["new"]["tab_id"])
        self.assertEqual(roles["old"]["workspace_id"], roles["new"]["workspace_id"])
        self.assertNotEqual(roles["old"]["pane_id"], roles["new"]["pane_id"])
        self.assertNotEqual(roles["old"]["terminal_id"], roles["new"]["terminal_id"])
        self.assertNotEqual(roles["b"]["tab_id"], roles["old"]["tab_id"])
        self.assertNotEqual(roles["b"]["pane_id"], roles["old"]["pane_id"])
        split = _load(capture / "lifecycle-setup-new-pane-split.json")
        self.assertEqual(split.get("status"), 0)
        split_body = ((json.loads(split["stdout"]).get("result") or {}).get("pane") or {})
        self.assertEqual(split_body.get("pane_id"), roles["new"]["pane_id"])
        self.assertEqual(split_body.get("tab_id"), roles["old"]["tab_id"])
        self.assertEqual(split_body.get("workspace_id"), roles["old"]["workspace_id"])
        self.assertNotEqual(split_body.get("terminal_id"), roles["old"]["terminal_id"])
        for role in ("b", "old", "new"):
            launch = _load(capture / f"lifecycle-setup-{role}-nvim-launch.json")
            self.assertEqual(launch.get("status"), 0)
            launch_text = " ".join(str(part) for part in launch.get("argv", []))
            self.assertIn("--clean", launch_text)
            self.assertIn("HP_LIFECYCLE_EVENTS=", launch_text)
            self.assertIn("scroll_lifecycle_observer.vim", launch_text)
            self.assertIn(setup["ready"][role]["mode"], ("t",))

        labels = (
            "old-base", "pre-new", "post-takeover", "post-old-return", "post-old-shell",
            "post-screen", "post-screen-stable", "post-resize", "post-output",
            "pre-scroll", "post-scroll", "post-scroll-stable",
        )
        obs = {label: _load(capture / f"lifecycle-{label}-observation.json") for label in labels}

        # Required wait witnesses from the fixed stages.
        waits = {}
        for name in ("old-current", "b-current", "takeover", "old-return", "new-current",
                     "geometry", "new-output", "normal", "scroll-up", "old-shell"):
            waits[name] = _load(capture / f"lifecycle-wait-{name}.json")
            self.assertIs(waits[name].get("matched"), True, f"wait {name} not matched: {waits[name].get('reason')}")
        self.assertEqual(waits["geometry"].get("timeout"), False)
        self.assertEqual(waits["scroll-up"].get("timeout"), False)
        self.assertEqual(waits["old-current"].get("timeout"), False)

        old_base = obs["old-base"]
        pre_new = obs["pre-new"]
        self.assertTrue((old_base.get("session_entry") or {}).get("running"))
        self.assertTrue((old_base.get("snapshot") or {}).get("version"))
        self.assertTrue((old_base.get("snapshot") or {}).get("protocol"))

        # Fixture-generated genuine identities/markers.
        startup_a = _load(capture / "lifecycle-a-startup.json")
        startup_b = _load(capture / "lifecycle-b-startup.json")
        emitted_a = _load(capture / "lifecycle-a-emitted.json")
        emitted_b = _load(capture / "lifecycle-b-emitted.json")
        response_a = _load(capture / "lifecycle-a-response.json")
        for startup, emitted, role in ((startup_a, emitted_a, "A"), (startup_b, emitted_b, "B")):
            self.assertEqual(startup.get("role"), role)
            self.assertIsInstance(startup.get("pid"), int)
            self.assertTrue(startup.get("start"))
            self.assertTrue(startup.get("nonce"))
            for key in ("stdin_isatty", "stdout_isatty", "stderr_isatty"):
                self.assertIs(startup.get(key), True)
            self.assertIs(startup.get("echo_disabled"), True)
            self.assertEqual(emitted.get("nonce"), startup.get("nonce"))
            self.assertEqual(emitted.get("pid"), startup.get("pid"))
            self.assertEqual(emitted.get("role"), role)
            self.assertIs(emitted.get("echo_disabled"), True)
            self.assertEqual(emitted.get("clear_sequence_hex"), "1b5b324a1b5b48")
            self.assertEqual(len(emitted.get("current_lines") or []), 5)
            self.assertEqual(emitted["current_lines"][-1], emitted["current_last"])
            self.assertTrue(str(emitted["current_last"]).endswith("_END"))
        self.assertNotEqual(startup_a["nonce"], startup_b["nonce"])
        self.assertNotEqual(startup_a["pid"], startup_b["pid"])
        self.assertNotIn(startup_a["nonce"], " ".join(str(x) for x in startup_a.get("argv") or []))

        def journal(role: str):
            # Snapshot carries parsed input; use the latest snapshot for current data.
            return obs["post-scroll-stable"]["journals"][role]

        # Stage 1/2: old controller, current screen and exact original geometry.
        old_facts_base = _facts(old_base)
        self.assertEqual(old_base.get("current_client_role"), "old_client")
        run_a_base = _run_by_id(old_base, old_base.get("run_a_id"))
        self.assertIsNone(old_base.get("run_b_id"))
        self.assertEqual((run_a_base.get("run") or {}).get("origin_tab_id"), roles["old"]["tab_id"])
        self.assertEqual((run_a_base.get("ready") or {}).get("child"), {"pid": startup_a["pid"], "start": str(startup_a["start"])})
        old_client = ((run_a_base.get("controller") or {}).get("process") or {})
        self.assertEqual((run_a_base.get("controller") or {}).get("pane_id"), roles["old"]["pane_id"])
        self.assertEqual((run_a_base.get("controller") or {}).get("terminal_id"), roles["old"]["terminal_id"])
        _assert_live(old_facts_base.get("old_client"), "old_client", "old-base")
        self.assertEqual(old_facts_base["old_client"]["pid"], old_client.get("pid"))
        self.assertTrue(any(k.startswith("old_client_control_") for k in old_facts_base))
        for key in ("fixture_A", "supervisor_A", "child_A", "nvim_old", "nvim_new", "nvim_b", "terminal_job_old", "terminal_job_new", "terminal_job_b", "outer"):
            _assert_live(old_facts_base.get(key), key, "old-base")
        self.assertEqual(len({old_facts_base[k]["pid"] for k in ("nvim_old", "nvim_new", "nvim_b")}), 3)
        self.assertEqual(len({old_facts_base[k]["pid"] for k in ("terminal_job_old", "terminal_job_new", "terminal_job_b")}), 3)
        for role in ("old", "new", "b"):
            self.assertIn("nvim", " ".join(old_facts_base[f"nvim_{role}"].get("cmdline") or []))
        old_rec = (old_base.get("observers") or {}).get("old", {}).get("latest")
        self.assertEqual(old_rec.get("mode"), "t")
        self.assertIs(old_rec.get("terminal"), True)
        _marker_order(old_rec.get("visible_lines") or [], emitted_a["current_lines"], "old-base visible current")
        self.assertFalse(any(str(line).startswith(emitted_a["stale_prefix"]) for line in old_rec.get("visible_lines") or []))
        self.assertEqual(old_base["journals"]["A"]["byte_length"], 0)
        self.assertTrue(old_base["journals"]["A"]["identity_and_shape_valid"])
        self.assertFalse(old_base["statuses"]["old"]["exists"])
        old_geom = (((old_base.get("geometry") or {}).get("processes") or {}).get("old_client") or {})
        self.assertIs(old_geom.get("ok"), True)
        old_fixture_size = (old_base.get("geometry") or {}).get("fixture_ledger", {}).get("A") or {}
        self.assertEqual((old_fixture_size.get("rows"), old_fixture_size.get("cols")), (old_geom.get("rows"), old_geom.get("cols")))
        old_geometry = (int(old_geom["rows"]), int(old_geom["cols"]))

        # Stage 3: independent B, old still sole A controller, sibling new ready.
        pre_facts = _facts(pre_new)
        self.assertEqual(pre_new.get("current_client_role"), "old_client")
        self.assertEqual((pre_new["observers"]["old"]["latest"] or {}).get("mode"), "t")
        _marker_order(pre_new["observers"]["old"]["latest"].get("visible_lines") or [], emitted_a["current_lines"], "pre-new old current")
        self.assertEqual(pre_new["journals"]["A"]["byte_length"], 0)
        self.assertEqual(pre_new["statuses"]["old"]["exists"], False)
        _assert_live(pre_facts.get("old_client"), "old_client", "pre-new")
        _assert_live(pre_facts.get("b_client"), "b_client", "pre-new")
        self.assertFalse(pre_new["statuses"]["new"]["exists"])
        self.assertEqual((pre_new["observers"]["new"]["latest"] or {}).get("mode"), "t")
        self.assertIs((pre_new["observers"]["new"]["latest"] or {}).get("terminal"), True)
        self.assertTrue(any("old_client" in k for k in pre_facts))
        for k in pre_facts:
            self.assertFalse(k.startswith("new_client"), f"unexpected new controller before attach: {k}")
        run_a_pre = _run_by_id(pre_new, pre_new.get("run_a_id"))
        run_b_pre = _run_by_id(pre_new, pre_new.get("run_b_id"))
        for run_obj, startup, role in ((run_a_pre, startup_a, "A"), (run_b_pre, startup_b, "B")):
            self.assertEqual((run_obj.get("ready") or {}).get("child"), {"pid": startup["pid"], "start": str(startup["start"])})
        _marker_order(pre_new["observers"]["b"]["latest"].get("visible_lines") or [], emitted_b["current_lines"], "pre-new B current")
        self.assertFalse(any(str(line).startswith(emitted_b["stale_prefix"]) for line in pre_new["observers"]["b"]["latest"].get("visible_lines") or []))
        self.assertEqual(pre_new["journals"]["B"]["byte_length"], 0)
        b_geom = (((pre_new.get("geometry") or {}).get("processes") or {}).get("terminal_job_b") or {})
        self.assertIs(b_geom.get("ok"), True)
        new_job_geom = (((pre_new.get("geometry") or {}).get("processes") or {}).get("terminal_job_new") or {})
        self.assertIs(new_job_geom.get("ok"), True)
        geometry_new1 = (int(new_job_geom["rows"]), int(new_job_geom["cols"]))
        self.assertNotEqual(geometry_new1, old_geometry)
        new_rec_pre = pre_new["observers"]["new"]["latest"]
        self.assertEqual(new_rec_pre.get("mode"), "t")
        self.assertIs(new_rec_pre.get("terminal"), True)
        nvim_facts_pre = pre_facts
        for key in ("nvim_old", "nvim_new", "nvim_b", "terminal_job_old", "terminal_job_new", "terminal_job_b", "fixture_A", "fixture_B", "supervisor_A", "supervisor_B", "child_A", "child_B", "outer"):
            _assert_live(pre_facts.get(key), key, "pre-new")
        old_token_hash_pre = ((run_a_pre.get("controller") or {}).get("token_sha256"))

        def action(name: str, kind: str, role: str) -> dict[str, Any]:
            value = _load(capture / f"lifecycle-action-{name}.json")
            self.assertEqual(value.get("kind"), kind)
            self.assertEqual(value.get("label"), name)
            self.assertEqual(value.get("role"), role)
            self.assertEqual(value.get("pane"), roles[role]["pane_id"])
            self.assertEqual(value.get("status"), 0)
            herdr = setup["herdr_bin"]
            if kind == "key":
                self.assertEqual(value["argv"], [herdr, "--session", setup["session"], "pane", "send-keys", roles[role]["pane_id"], *value.get("keys", [])])
            elif kind == "text":
                self.assertEqual(value["text_action"]["argv"], [herdr, "--session", setup["session"], "pane", "send-text", roles[role]["pane_id"], value["text"]])
                self.assertEqual(value["enter_action"]["argv"], [herdr, "--session", setup["session"], "pane", "send-keys", roles[role]["pane_id"], "enter"])
                self.assertEqual(value["text_action"]["status"], 0)
                self.assertEqual(value["enter_action"]["status"], 0)
            elif kind == "resize":
                self.assertEqual(value["argv"], [herdr, "--session", setup["session"], "pane", "resize", "--pane", roles[role]["pane_id"], "--direction", value["direction"], "--amount", str(value["amount"])])
            def evidence(part):
                self.assertRegex(str(part.get("time_ns", "")), r"^[0-9]+$")
            evidence(value)
            if kind == "text":
                evidence(value["text_action"]); evidence(value["enter_action"])
            return value

        launch_old = action("launch-old", "text", "old")
        self.assertEqual(launch_old["text"], setup["commands"]["old_hp"])
        launch_b = action("launch-b", "text", "b")
        self.assertEqual(launch_b["text"], setup["commands"]["b_hp"])
        attach = action("attach", "text", "new")
        self.assertEqual(attach["text"], setup["commands"]["new_attach"])
        self.assertIn(str(repo / ".local/bin/hp"), attach["text"])
        self.assertTrue(attach["text"].endswith(" -- attach"))
        self.assertGreaterEqual(float(attach["time"]), float(pre_new["time"]))
        shell_cmd = action("shell", "text", "old")
        self.assertEqual(shell_cmd["text"], setup["old_shell_text"])
        self.assertNotIn(setup["old_shell_marker"], shell_cmd["text"])

        # Stage 4: takeover at same original; no replacement run.
        post_takeover = obs["post-takeover"]
        self.assertGreaterEqual(float(post_takeover["time"]), float(attach["time"]))
        self.assertEqual(post_takeover.get("current_client_role"), "new_client")
        takeover_facts = _facts(post_takeover)
        self.assertTrue(any(k.startswith("new_client_control_") for k in takeover_facts))
        run_a_post = _run_by_id(post_takeover, pre_new.get("run_a_id"))
        controller_post = run_a_post.get("controller") or {}
        self.assertEqual(controller_post.get("pane_id"), roles["new"]["pane_id"])
        self.assertEqual(controller_post.get("terminal_id"), roles["new"]["terminal_id"])
        self.assertEqual(controller_post.get("process", {}).get("pid"), takeover_facts["new_client"]["pid"])
        self.assertNotEqual(controller_post.get("token_sha256"), old_token_hash_pre)
        self.assertNotEqual(controller_post.get("process", {}).get("pid"), old_client.get("pid"))
        _assert_live(takeover_facts.get("old_client"), "old_client", "post-takeover", live=False)
        self.assertEqual(pre_facts.get("new_client"), None)
        for label, fact in takeover_facts.items():
            if label.startswith("old_client_control_"):
                _assert_live(fact, label, "post-takeover", live=False)
        for label in ("new_client", "fixture_A", "fixture_B", "supervisor_A", "supervisor_B", "child_A", "child_B", "nvim_old", "nvim_new", "nvim_b", "terminal_job_old", "terminal_job_new", "terminal_job_b", "outer"):
            _assert_live(takeover_facts.get(label), label, "post-takeover")
        for role_key in ("fixture_A", "fixture_B", "supervisor_A", "supervisor_B", "child_A", "child_B", "nvim_old", "nvim_new", "nvim_b", "outer"):
            _same(takeover_facts.get(role_key), pre_facts[role_key], f"post-takeover same {role_key}")
        for key in ("id", "name", "origin_tab_id", "pane_id", "tab_id", "terminal_id"):
            self.assertEqual((run_a_post.get("run") or {}).get(key), (run_a_pre.get("run") or {}).get(key))
        self.assertEqual(run_a_post.get("ready", {}).get("child"), run_a_pre.get("ready", {}).get("child"))
        self.assertEqual(run_a_post.get("ready", {}).get("supervisor"), run_a_pre.get("ready", {}).get("supervisor"))
        self.assertEqual((run_a_post.get("config") or {}).get("terminal_id"), (run_a_pre.get("config") or {}).get("terminal_id"))
        self.assertFalse(any((run_a_post.get("flags") or {}).values()))
        self.assertEqual(len(post_takeover.get("runs") or []), 2)
        self.assertEqual({r.get("run", {}).get("id") for r in post_takeover["runs"]}, {pre_new.get("run_a_id"), pre_new.get("run_b_id")})
        self.assertFalse(post_takeover["statuses"]["new"]["exists"])

        # Stage 5: displaced old client exact status/notice/usable shell.
        post_old_return = obs["post-old-return"]
        self.assertGreaterEqual(float(post_old_return["time"]), float(attach["time"]))
        self.assertGreaterEqual(post_old_return["time"], post_takeover["time"])
        self.assertEqual(post_old_return["statuses"]["old"]["raw"].strip(), "0")
        old_return_rec = post_old_return["observers"]["old"]["latest"]
        self.assertEqual(old_return_rec.get("mode"), "t")
        self.assertIs(old_return_rec.get("terminal"), True)
        old_return_text = "\n".join(str(x) for x in (old_return_rec.get("buffer_lines") or []))
        self.assertIn(setup["old_notice"], old_return_text)
        self.assertIn("LIFEOLD_RETURNED_0", old_return_text)
        self.assertIn(setup["old_notice"], post_old_return["screens"]["old"])
        self.assertIn("LIFEOLD_RETURNED_0", post_old_return["screens"]["old"])
        self.assertNotIn(setup["old_shell_marker"], old_return_text)
        for forbidden in ("hp: cleanup warning", "original agent exited before first attachment", "original agent terminated by signal", "To resume this session:"):
            self.assertNotIn(forbidden, old_return_text)
        self.assertEqual(post_old_return.get("current_client_role"), "new_client")
        self.assertEqual(((post_old_return["runs"] and _run_by_id(post_old_return, pre_new.get("run_a_id")).get("controller")) or {}).get("process"), controller_post.get("process"))
        self.assertGreaterEqual(float(
            (Path(paths["old_status"]).stat().st_mtime)
        ), float(attach["time"]) - 1.0)
        old_shell = obs["post-old-shell"]
        self.assertGreaterEqual(float(old_shell["time"]), float(shell_cmd["time"]))
        self.assertEqual(old_shell["statuses"]["old"]["raw"].strip(), "0")
        old_shell_rec = old_shell["observers"]["old"]["latest"]
        self.assertIn(setup["old_shell_marker"], "\n".join(str(x) for x in (old_shell_rec.get("buffer_lines") or [])))
        self.assertIn(setup["old_shell_marker"], old_shell["screens"]["old"])
        self.assertEqual(old_shell_rec.get("mode"), "t")
        for label in ("nvim_old", "terminal_job_old", "outer"):
            _same(_facts(old_shell).get(label), pre_facts[label], f"post-old-shell {label}")

        # Stage 6: restored current screen once/order in new buffer, stable.
        post_screen = obs["post-screen"]
        post_screen_stable = obs["post-screen-stable"]
        self.assertGreaterEqual(float(post_screen_stable["time"]) - float(post_screen["time"]), 1.0)
        for label, observation in (("post-screen", post_screen), ("post-screen-stable", post_screen_stable)):
            self.assertEqual(observation.get("current_client_role"), "new_client")
            rec = observation["observers"]["new"]["latest"]
            self.assertEqual(rec.get("mode"), "t")
            self.assertIs(rec.get("terminal"), True)
            self.assertEqual(rec.get("nvim_pid"), pre_facts["nvim_new"]["pid"])
            self.assertEqual(rec.get("buffer"), new_rec_pre.get("buffer"))
            self.assertEqual(rec.get("winid"), new_rec_pre.get("winid"))
            self.assertEqual(rec.get("job_pid"), pre_facts["terminal_job_new"]["pid"])
            _marker_order(rec.get("visible_lines") or [], emitted_a["current_lines"], f"{label} new visible current")
            self.assertFalse(any(str(line).startswith(emitted_a["stale_prefix"]) for line in rec.get("visible_lines") or []))
            self.assertTrue(all(line in observation["screens"]["new"] for line in emitted_a["current_lines"]))
            self.assertNotIn(emitted_a["stale_prefix"], observation["screens"]["new"])
            self.assertEqual(observation["journals"]["A"]["byte_length"], 0)
            self.assertTrue(observation["journals"]["A"]["identity_and_shape_valid"])
            self.assertFalse(any((_run_by_id(observation, pre_new.get("run_a_id")).get("flags") or {}).values()))
            self.assertEqual((( _run_by_id(observation, pre_new.get("run_a_id")).get("controller") or {}).get("process")), controller_post.get("process"))
            # Geometry agrees at new local baseline G_NEW1 after first attach.
            if label == "post-screen":
                geometry = observation["geometry"]["processes"]
                for pname in ("new_client", "supervisor_A", "terminal_job_new"):
                    self.assertIs(geometry[pname].get("ok"), True)
                    self.assertEqual((int(geometry[pname]["rows"]), int(geometry[pname]["cols"])), geometry_new1, f"{pname} should match G_NEW1")
                fixture_size = observation["geometry"]["fixture_ledger"]["A"]
                self.assertEqual((int(fixture_size["rows"]), int(fixture_size["cols"])), geometry_new1)

        # Stage 7: explicit resize + exact typed input to same original.
        resize = action("resize", "resize", "new")
        self.assertGreaterEqual(float(resize["time"]), float(post_screen_stable["time"]))
        self.assertEqual(resize["direction"], "up")
        resize_body = json.loads(resize["stdout"])
        self.assertEqual(resize_body.get("result", {}).get("resize", {}).get("changed"), True)
        post_resize = obs["post-resize"]
        self.assertGreaterEqual(float(post_resize["time"]), float(resize["time"]))
        geo_proc = post_resize["geometry"]["processes"]
        for pname in ("new_client", "supervisor_A", "terminal_job_new"):
            self.assertIs(geo_proc[pname].get("ok"), True)
        target_geom = (int(geo_proc["new_client"]["rows"]), int(geo_proc["new_client"]["cols"]))
        self.assertTrue(all((int(geo_proc[p]["rows"]), int(geo_proc[p]["cols"])) == target_geom for p in ("new_client", "supervisor_A", "terminal_job_new")))
        fixture_size = post_resize["geometry"]["fixture_ledger"]["A"]
        self.assertEqual((int(fixture_size["rows"]), int(fixture_size["cols"])), target_geom)
        self.assertNotEqual(target_geom, old_geometry)
        self.assertNotEqual(target_geom, geometry_new1)
        self.assertEqual((int(fixture_size["pid"]), str(fixture_size["start"])), (startup_a["pid"], str(startup_a["start"])))
        self.assertEqual(fixture_size.get("nonce"), startup_a["nonce"])
        self.assertEqual(post_resize["journals"]["A"]["byte_length"], 0)
        self.assertEqual((( _run_by_id(post_resize, pre_new.get("run_a_id")).get("controller") or {}).get("process")), controller_post.get("process"))
        _same(_facts(post_resize).get("new_client"), takeover_facts["new_client"], "post-resize new client")

        payload = str(emitted_a.get("typed_payload") or "")
        self.assertTrue(payload)
        typed = action("typed", "text", "new")
        self.assertEqual(typed["text"], payload)
        self.assertGreaterEqual(float(typed["time"]), float(post_resize["time"]))
        post_output = obs["post-output"]
        self.assertGreaterEqual(float(post_output["time"]), float(typed["time"]))
        new_out_rec = post_output["observers"]["new"]["latest"]
        self.assertEqual(new_out_rec.get("mode"), "t")
        lines = new_out_rec.get("buffer_lines") or []
        _marker_order(lines, emitted_a["current_lines"], "post-output current in buffer")
        self.assertEqual(response_a.get("emitted"), True)
        self.assertEqual((response_a.get("pid"), str(response_a.get("start")), response_a.get("nonce")), (startup_a["pid"], str(startup_a["start"]), startup_a["nonce"]))
        self.assertEqual(response_a.get("typed_payload"), payload)
        self.assertTrue(response_a.get("echo_disabled"))
        self.assertIsInstance(response_a.get("receipt_time_ns"), int)
        self.assertIsInstance(response_a.get("emission_time_ns"), int)
        self.assertGreaterEqual(response_a["receipt_time_ns"], 0)
        self.assertGreaterEqual(response_a["emission_time_ns"], response_a["receipt_time_ns"])
        self.assertGreaterEqual(response_a["receipt_time_ns"], typed["text_action"]["time_ns"])
        new_lines = response_a.get("new_lines") or []
        late = response_a.get("new_late")
        self.assertTrue(len(new_lines) >= 80)
        self.assertTrue(late)
        self.assertEqual(response_a.get("new_first"), new_lines[0])
        self.assertEqual(new_lines, post_output["emitted"]["A"].get("new_lines"))
        _marker_order(lines, emitted_a["current_lines"] + new_lines + [late], "post-output all original output order once")
        self.assertTrue(_has_marker(new_out_rec.get("visible_lines") or [], late))
        self.assertIn(late, post_output["screens"]["new"])
        self.assertNotIn(response_a.get("response_text"), (old_base.get("screens") or {}).get("old", ""))
        self.assertNotIn(response_a.get("response_text"), (old_base.get("screens") or {}).get("new", ""))
        journal_bytes = base64.b64decode(post_output["journals"]["A"]["bytes_b64"])
        self.assertIn(journal_bytes, [payload.encode() + ending for ending in (b"\n", b"\r", b"\r\n")])
        self.assertTrue(post_output["journals"]["A"]["identity_and_shape_valid"])
        self.assertEqual(response_a["receipt_size"].get("rows"), target_geom[0])
        self.assertEqual(response_a["receipt_size"].get("cols"), target_geom[1])
        self.assertEqual(_run_by_id(post_output, pre_new.get("run_a_id")).get("controller", {}).get("process"), controller_post.get("process"))
        self.assertEqual((post_output["observers"]["new"]["latest"].get("buffer"), post_output["observers"]["new"]["latest"].get("winid"), post_output["observers"]["new"]["latest"].get("job_pid")), (new_rec_pre.get("buffer"), new_rec_pre.get("winid"), pre_facts["terminal_job_new"]["pid"]))

        # Stage 8: native Normal mode scroll reaches earlier subsequent original output.
        mode_normal = action("mode-normal", "key", "new")
        self.assertEqual(mode_normal["keys"], ["ctrl+backslash", "ctrl+n"])
        self.assertGreaterEqual(float(mode_normal["time"]), float(post_output["time"]))
        pre_scroll = obs["pre-scroll"]
        self.assertGreaterEqual(float(pre_scroll["time"]), float(mode_normal["time"]))
        pre_scroll_rec = pre_scroll["observers"]["new"]["latest"]
        self.assertIn(pre_scroll_rec.get("mode"), ("n", "nt"))
        before_topline = int(pre_scroll_rec.get("topline") or 0)
        self.assertGreater(before_topline, 1)
        self.assertEqual(waits["scroll-up"].get("before_topline"), before_topline)
        ctrl_b = action("ctrl-b", "key", "new")
        self.assertEqual(ctrl_b["keys"], ["ctrl+b"])
        self.assertGreaterEqual(float(ctrl_b["time"]), float(pre_scroll["time"]))
        post_scroll = obs["post-scroll"]
        self.assertGreaterEqual(float(post_scroll["time"]), float(ctrl_b["time"]))
        post_scroll_rec = post_scroll["observers"]["new"]["latest"]
        self.assertIn(post_scroll_rec.get("mode"), ("n", "nt"))
        self.assertLess(int(post_scroll_rec.get("topline") or 0), before_topline)
        post_visible = post_scroll_rec.get("visible_lines") or []
        pre_visible = {line.rstrip() for line in (pre_scroll_rec.get("visible_lines") or []) if isinstance(line, str)}
        wanted_new = set(new_lines + [late])
        newly_visible = [line.rstrip() for line in post_visible if isinstance(line, str) and line.rstrip() not in pre_visible and line.rstrip() in wanted_new]
        self.assertTrue(newly_visible, "native Ctrl+B revealed no earlier subsequent original marker")
        self.assertTrue(any(str(marker) in post_scroll["screens"]["new"] for marker in newly_visible))
        self.assertEqual(post_scroll["journals"]["A"]["bytes_b64"], post_output["journals"]["A"]["bytes_b64"])
        final = obs["post-scroll-stable"]
        self.assertGreaterEqual(float(final["time"]) - float(post_scroll["time"]), 1.0)
        final_rec = final["observers"]["new"]["latest"]
        self.assertEqual(int(final_rec.get("topline") or 0), int(post_scroll_rec.get("topline") or 0))
        self.assertTrue(_has_marker(final_rec.get("visible_lines") or [], newly_visible[0]))
        self.assertIn(newly_visible[0], final["screens"]["new"])
        self.assertEqual(final["journals"]["A"]["bytes_b64"], post_output["journals"]["A"]["bytes_b64"])
        self.assertEqual(final["journals"]["B"]["byte_length"], 0)

        # Stage 9: old/new/B editors, original and outer context preserved.
        final_facts = _facts(final)
        self.assertEqual(len(final.get("runs") or []), 2)
        self.assertEqual({r.get("run", {}).get("id") for r in final["runs"]}, {pre_new.get("run_a_id"), pre_new.get("run_b_id")})
        for label in ("fixture_A", "fixture_B", "supervisor_A", "supervisor_B", "child_A", "child_B", "nvim_old", "nvim_new", "nvim_b", "terminal_job_old", "terminal_job_new", "terminal_job_b", "outer"):
            _same(final_facts.get(label), pre_facts[label], f"final preserved {label}")
        _same(final_facts.get("new_client"), takeover_facts["new_client"], "final new client")
        self.assertTrue(any(k.startswith("new_client_control_") for k in final_facts))
        self.assertFalse(any(final_facts[k].get("live") for k in final_facts if k.startswith("old_client")))
        for label in ("post-screen", "post-screen-stable", "post-resize", "post-output", "pre-scroll", "post-scroll", "post-scroll-stable"):
            self.assertIn("new_client", _facts(obs[label]))
            self.assertEqual(_facts(obs[label])["new_client"].get("pid"), takeover_facts["new_client"]["pid"])
        # Independent B records/controller/screen/input baseline unchanged.
        run_b_final = _run_by_id(final, pre_new.get("run_b_id"))
        for key in ("id", "name", "origin_tab_id", "pane_id", "tab_id", "terminal_id"):
            self.assertEqual((run_b_final.get("run") or {}).get(key), (run_b_pre.get("run") or {}).get(key))
        self.assertEqual(run_b_final.get("ready", {}).get("child"), run_b_pre.get("ready", {}).get("child"))
        self.assertEqual(run_b_final.get("ready", {}).get("supervisor"), run_b_pre.get("ready", {}).get("supervisor"))
        self.assertEqual(run_b_final.get("controller", {}).get("process"), run_b_pre.get("controller", {}).get("process"))
        self.assertEqual(run_b_final.get("controller", {}).get("token_sha256"), run_b_pre.get("controller", {}).get("token_sha256"))
        self.assertFalse(any((run_b_final.get("flags") or {}).values()))
        _same(final_facts.get("b_client"), pre_facts["b_client"], "final B client")
        for label in pre_facts:
            if label.startswith("b_client_control_"):
                _same(final_facts.get(label), pre_facts[label], f"final B {label}")
        b_final_rec = final["observers"]["b"]["latest"]
        self.assertEqual(b_final_rec.get("mode"), "t")
        self.assertEqual(b_final_rec.get("nvim_pid"), pre_facts["nvim_b"]["pid"])
        _marker_order(b_final_rec.get("visible_lines") or [], emitted_b["current_lines"], "final B visible current")
        self.assertFalse(any(str(line).startswith(emitted_b["stale_prefix"]) for line in b_final_rec.get("visible_lines") or []))
        self.assertTrue(all(line in final["screens"]["b"] for line in emitted_b["current_lines"]))
        self.assertEqual(final["journals"]["B"]["byte_length"], 0)
        self.assertFalse(final["statuses"]["b"]["exists"])
        # Old editor/shell record persists, and new/old target pane/terminal identities intact.
        old_final_rec = final["observers"]["old"]["latest"]
        self.assertEqual(old_final_rec.get("mode"), "t")
        old_final_text = "\n".join(str(x) for x in (old_final_rec.get("buffer_lines") or []))
        self.assertIn(setup["old_shell_marker"], old_final_text)
        self.assertIn(setup["old_notice"], old_final_text)
        self.assertFalse(final["statuses"]["new"]["exists"])
        self.assertEqual(final["statuses"]["old"]["raw"].strip(), "0")
        for role in ("old", "new", "b"):
            pane = setup["roles"][role]
            _assert_live(final_facts.get(f"nvim_{role}"), f"nvim_{role}", "final")
            self.assertTrue(pane["pane_id"] and pane["terminal_id"])
        # The owned outer TUI is the same live process and the named API still responds.
        self.assertTrue(final["session_entry"].get("running"))
        self.assertTrue(final["snapshot"].get("version"))
        self.assertEqual(final_facts["outer"]["pid"], pre_facts["outer"]["pid"])
        self.assertEqual(final_facts["outer"]["start"], pre_facts["outer"]["start"])


    def test_final_output_precedes_original_status(self):
        capture = _capture_dir("LIFE-EXIT")
        provenance = _load(capture / "lifecycle-exit-provenance.json")
        repo = Path(str(provenance.get("repo", "")))
        self.assertTrue(repo.is_absolute() and repo.is_dir(), "provenance repo missing")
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
            "tests/hp/scroll_lifecycle_common.py",
            "tests/hp/scroll_lifecycle_observer.vim",
            "tests/hp/scroll_lifecycle_exit_bin/pi",
            "tests/hp/scroll_lifecycle_exit_wrapper.py",
            "tests/hp/scroll_lifecycle_exit_action.py",
            "tests/hp/scroll_lifecycle_exit_setup.py",
            "tests/hp/scroll_lifecycle_exit_snapshot.py",
            "tests/hp/scroll_lifecycle_exit_wait.py",
            "tests/hp/test_scroll_lifecycle.py",
        }
        hashes = provenance.get("files_sha256") or {}
        self.assertTrue(required_source <= set(hashes), f"missing source hashes {sorted(required_source - set(hashes))}")
        for relative in sorted(required_source):
            digest = hashes[relative]
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            path = repo / relative
            self.assertTrue(path.is_file(), f"missing current source/support {relative}")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest, f"changed after capture: {relative}")
        terminal_observation = provenance.get("terminal_source") or {}
        self.assertEqual(terminal_observation.get("path"), ".local/share/hp/hp_lib/terminal.py")
        self.assertEqual(terminal_observation.get("sha256"), hashes.get(".local/share/hp/hp_lib/terminal.py"))
        self.assertIsInstance(terminal_observation.get("restore"), str)
        self.assertNotIn("?1049", terminal_observation["restore"])
        enter_source = str(terminal_observation.get("enter_source") or "")
        for forbidden in ("?1049h", "?47h", "?1047h"):
            self.assertNotIn(forbidden, enter_source)
        self.assertIn("?2004h", enter_source)
        self.assertIs(terminal_observation.get("restore_contains_1049"), False)
        self.assertIs(terminal_observation.get("enter_contains_1049h"), False)
        self.assertIs(terminal_observation.get("enter_contains_47h"), False)
        self.assertIs(terminal_observation.get("enter_contains_1047h"), False)
        self.assertIs(terminal_observation.get("enter_writes_2004h"), True)
        fixture_path = repo / "tests/hp/scroll_lifecycle_exit_bin/pi"
        self.assertEqual(fixture_path.name, "pi")
        self.assertTrue(os.access(fixture_path, os.X_OK))
        observer_source = (repo / "tests/hp/scroll_lifecycle_observer.vim").read_text(encoding="utf-8")
        self.assertNotRegex(observer_source, r"(?mi)^\s*(?:[tvxnso]?no?re)?map\b")
        for forbidden in ("startinsert", "setbufline", "appendbufline", "term_sendkeys", "nvim_feedkeys", "chansend", "winrestview", "setpos", "feedkeys"):
            self.assertNotIn(forbidden, observer_source)
        fixture_source = fixture_path.read_text(encoding="utf-8")
        for forbidden in ("pane.send", "send_text", "send_keys", "feedkeys", "nvim_feedkeys", "setbufline", "appendbufline", "term_sendkeys", "chansend"):
            self.assertNotIn(forbidden, fixture_source)
        procedure_log = (capture / "procedure.log").read_text(encoding="utf-8", errors="replace")
        for required in ("HP_HERDR_TUI_RUNNER:", "HP_HERDR_TUI_LIFECYCLE_SETUP:", "--clean", "scroll_lifecycle_observer.vim"):
            self.assertIn(required, procedure_log)

        setup = _load(capture / "lifecycle-exit-bindings.json")
        self.assertEqual(Path(setup["capture_dir"]).resolve(), capture.resolve())
        paths = setup["paths"]
        roles = setup["roles"]
        self.assertNotEqual(roles["origin"]["pane_id"], roles["sibling"]["pane_id"])
        self.assertNotEqual(roles["origin"]["terminal_id"], roles["sibling"]["terminal_id"])
        self.assertEqual(roles["origin"]["tab_id"], roles["sibling"]["tab_id"])
        self.assertEqual(roles["origin"]["workspace_id"], roles["sibling"]["workspace_id"])
        self.assertEqual(setup.get("trigger"), "LE_EXIT_TRIGGER")
        self.assertEqual(setup.get("exit_code"), 7)
        launch_setup = _load(capture / "lifecycle-exit-setup-origin-nvim-launch.json")
        self.assertEqual(launch_setup.get("status"), 0)
        launch_text = " ".join(str(x) for x in (launch_setup.get("argv") or []))
        self.assertIn("--clean", launch_text)
        self.assertIn("scroll_lifecycle_observer.vim", launch_text)
        self.assertIn("HP_LIFECYCLE_EVENTS=", launch_text)

        startup = _load(capture / "lifecycle-exit-startup.json")
        self.assertIsInstance(startup.get("pid"), int)
        self.assertTrue(startup.get("start"))
        nonce = str(startup.get("nonce") or "")
        self.assertTrue(nonce)
        self.assertTrue(str(startup.get("script", "")).endswith("scroll_lifecycle_exit_bin/pi"))
        for key in ("stdin_isatty", "stdout_isatty", "stderr_isatty"):
            self.assertIs(startup.get(key), True)
        self.assertIs(startup.get("echo_disabled"), True)
        self.assertIs(startup.get("echo_flag"), False)
        self.assertIs(startup.get("echonl_flag"), False)
        self.assertEqual(startup.get("trigger"), setup["trigger"])
        self.assertEqual(startup.get("exit_code"), 7)
        final_marker = f"LE_EXIT_FINAL_{nonce}"
        hint_line = f"To resume this session: pi --session {nonce}"
        ready_marker = f"LE_EXIT_READY_{nonce}"
        self.assertEqual(startup.get("final_marker"), final_marker)
        self.assertEqual(startup.get("hint_line"), hint_line)
        self.assertNotIn(nonce, " ".join(str(x) for x in (startup.get("argv") or [])))
        self.assertNotIn(nonce, setup["commands"]["hp"])
        self.assertEqual(setup["commands"]["fixture"][:2], ["run", str(fixture_path)])
        fixture_argv = [
            str(fixture_path),
            "--record", paths["startup"],
            "--input", paths["input"],
            "--emitted", paths["emitted"],
        ]
        for path_value in (paths["startup"], paths["input"], paths["emitted"]):
            self.assertTrue(Path(path_value).is_absolute())
        self.assertEqual(setup["commands"]["fixture"], ["run", *fixture_argv])
        self.assertEqual(startup.get("argv"), fixture_argv)
        self.assertEqual(startup.get("script"), str(fixture_path))

        emitted = _load(capture / "lifecycle-exit-emitted.json")
        self.assertEqual(emitted.get("pid"), startup["pid"])
        self.assertEqual(str(emitted.get("start")), str(startup["start"]))
        self.assertEqual(emitted.get("nonce"), nonce)
        self.assertIs(emitted.get("emitted"), True)
        self.assertEqual(emitted.get("exit_code"), 7)
        self.assertEqual(emitted.get("final_marker"), final_marker)
        self.assertEqual(emitted.get("hint_line"), hint_line)
        self.assertEqual(emitted.get("final_lines"), [final_marker, hint_line])
        receipt_ns = emitted.get("trigger_received_time_ns")
        emission_ns = emitted.get("final_emission_time_ns")
        self.assertIsInstance(receipt_ns, int)
        self.assertIsInstance(emission_ns, int)
        self.assertGreater(receipt_ns, 0)
        self.assertGreaterEqual(emission_ns, receipt_ns)

        status_path = Path(paths["status"])
        self.assertEqual(status_path.read_text(encoding="utf-8", errors="replace").strip(), "7")
        sidecar = _load(Path(paths["status_sidecar"]))
        marker = str(sidecar.get("marker") or "")
        marker_line = str(sidecar.get("marker_line") or "")
        self.assertTrue(marker.startswith("LE_EXIT_WRAPPER_RETURNED_"))
        self.assertEqual(marker_line, f"{marker}_7")
        self.assertEqual(sidecar.get("status"), 7)
        self.assertEqual(sidecar.get("hp"), str(repo / ".local/bin/hp"))
        self.assertGreaterEqual(sidecar["ended_time_ns"], sidecar["started_time_ns"])
        self.assertLessEqual(emission_ns, sidecar["ended_time_ns"])
        self.assertNotIn(marker, setup["commands"]["hp"])
        self.assertNotIn(marker, " ".join(str(x) for x in (startup.get("argv") or [])))
        self.assertNotIn(marker, setup["trigger"])
        self.assertNotIn(marker, launch_text)

        waits = {
            name: _load(capture / f"lifecycle-exit-wait-{name}.json")
            for name in ("established", "finished")
        }
        for name, wait in waits.items():
            self.assertIs(wait.get("matched"), True, f"wait {name} not matched: {wait.get('reason')}")
            self.assertIs(wait.get("timeout"), False)

        launch = _load(capture / "lifecycle-exit-action-launch.json")
        trigger = _load(capture / "lifecycle-exit-action-trigger.json")
        self.assertEqual(launch.get("kind"), "text")
        self.assertEqual(launch.get("role"), "origin")
        self.assertEqual(launch.get("pane"), roles["origin"]["pane_id"])
        self.assertEqual(launch.get("text"), setup["commands"]["hp"])
        self.assertEqual(launch.get("status"), 0)
        self.assertEqual(launch["text_action"]["status"], 0)
        self.assertEqual(launch["enter_action"]["status"], 0)
        self.assertEqual(trigger.get("text"), setup["trigger"])
        self.assertEqual(trigger.get("pane"), roles["origin"]["pane_id"])
        self.assertEqual(trigger.get("status"), 0)
        self.assertEqual(trigger["text_action"]["status"], 0)
        self.assertEqual(trigger["enter_action"]["status"], 0)
        herdr = setup["herdr_bin"]
        self.assertEqual(
            trigger["text_action"]["argv"],
            [herdr, "--session", setup["session"], "pane", "send-text", roles["origin"]["pane_id"], setup["trigger"]],
        )
        self.assertEqual(
            trigger["enter_action"]["argv"],
            [herdr, "--session", setup["session"], "pane", "send-keys", roles["origin"]["pane_id"], "enter"],
        )
        self.assertGreaterEqual(receipt_ns, trigger["enter_action"]["time_ns"] - 5_000_000)

        labels = ("base", "post-return", "post-stable")
        obs = {label: _load(capture / f"lifecycle-exit-{label}-observation.json") for label in labels}
        base = obs["base"]
        post_return = obs["post-return"]
        post_stable = obs["post-stable"]
        self.assertTrue((base.get("session_entry") or {}).get("running"))
        self.assertTrue((base.get("snapshot") or {}).get("version"))
        self.assertTrue((base.get("snapshot") or {}).get("protocol"))
        self.assertGreaterEqual(float(base["time"]), float(launch["ended_time"]))
        self.assertGreaterEqual(float(trigger["time"]), float(base["time"]))
        self.assertGreaterEqual(float(post_return["time"]), float(sidecar["ended_time"]) - 0.5)
        self.assertGreaterEqual(float(post_stable["time"]) - float(post_return["time"]), 1.0)

        # Base state: one established original/client, same buffer, no final output yet.
        self.assertEqual(len(base.get("runs") or []), 1)
        run_base = base["runs"][0]
        run_id = base.get("primary_run_id")
        self.assertTrue(run_id)
        self.assertEqual(run_base["run"].get("id"), run_id)
        self.assertEqual(run_base["config"].get("id"), run_id)
        self.assertEqual(run_base["ready"].get("run_id"), run_id)
        self.assertEqual(run_base["run"].get("origin_tab_id"), roles["origin"]["tab_id"])
        self.assertEqual(run_base["ready"].get("child"), {"pid": startup["pid"], "start": str(startup["start"])})
        self.assertEqual(run_base["layout_root_command"], run_base["run"].get("command"))
        self.assertTrue(any(str(repo) in str(part) for part in (run_base["run"].get("command") or [])))
        self.assertFalse(any((run_base.get("flags") or {}).values()))
        backing_pane = run_base["config"].get("pane_id")
        backing_terminal = run_base["config"].get("terminal_id")
        self.assertTrue(backing_pane and backing_terminal)
        self.assertNotIn(backing_pane, (roles["origin"]["pane_id"], roles["sibling"]["pane_id"]))
        self.assertNotIn(backing_terminal, (roles["origin"]["terminal_id"], roles["sibling"]["terminal_id"]))
        controller = run_base.get("controller") or {}
        self.assertTrue(run_base.get("controller_record_present"))
        self.assertEqual(controller.get("pane_id"), roles["origin"]["pane_id"])
        self.assertEqual(controller.get("terminal_id"), roles["origin"]["terminal_id"])
        self.assertIsInstance(controller.get("process"), dict)
        self.assertIn("token_sha256", controller)

        base_facts = _facts(base)
        self.assertEqual(base_facts["fixture"]["pid"], startup["pid"])
        self.assertEqual(str(base_facts["fixture"]["start"]), str(startup["start"]))
        for key in ("fixture", "supervisor", "child", "client", "nvim", "terminal_job", "outer", "sibling_process", "sibling_shell"):
            _assert_live(base_facts.get(key), key, "base")
        self.assertEqual(base_facts["child"]["pid"], base_facts["fixture"]["pid"])
        self.assertEqual(base_facts["client"]["pid"], controller["process"].get("pid"))
        self.assertEqual(str(base_facts["client"]["start"]), str(controller["process"].get("start")))
        self.assertEqual(base_facts["sibling_process"]["pid"], setup["sibling_process"]["pid"])
        self.assertEqual(str(base_facts["sibling_process"]["start"]), str(setup["sibling_process"]["start"]))
        if setup.get("sibling_shell"):
            self.assertEqual(base_facts["sibling_shell"]["pid"], setup["sibling_shell"]["pid"])
        self.assertTrue(any(k.startswith("control_") for k in base_facts))
        for key, fact in base_facts.items():
            if key.startswith("control_"):
                _assert_live(fact, key, "base")
                self.assertTrue(fact.get("is_descendant_of_client"))
        self.assertTrue(any(str(repo) in str(part) for part in (base_facts["supervisor"].get("cmdline") or [])))
        self.assertTrue(any(str(repo) in str(part) for part in (base_facts["client"].get("cmdline") or [])))

        base_obs = base["observer"]["latest"]
        self.assertIs(base_obs.get("terminal"), True)
        self.assertEqual(base_obs.get("mode"), "t")
        self.assertEqual(base_obs.get("nvim_pid"), base_facts["nvim"]["pid"])
        self.assertEqual(base_obs.get("job_pid"), base_facts["terminal_job"]["pid"])
        base_buffer = base_obs.get("buffer")
        base_winid = base_obs.get("winid")
        self.assertTrue(base_buffer and base_winid)
        self.assertIn(ready_marker, base_obs.get("buffer_lines") or [])
        self.assertIn(ready_marker, base_obs.get("visible_lines") or [])
        self.assertNotIn(final_marker, base_obs.get("buffer_lines") or [])
        self.assertNotIn(hint_line, base_obs.get("buffer_lines") or [])
        self.assertNotIn(marker_line, base_obs.get("buffer_lines") or [])
        self.assertIn(ready_marker, base["screens"]["origin"])
        self.assertIn("-- TERMINAL --", base["screens"]["origin"])
        self.assertTrue(base["screens"]["outer"])
        self.assertIn(ready_marker, base["screens"]["outer"])
        foreground = (base.get("origin_process_info") or {}).get("foreground_processes") or []
        self.assertTrue(any(
            isinstance(item, dict) and (
                item.get("pid") == base_facts["nvim"]["pid"]
                or "nvim" in str(item.get("name", "")).lower()
                or any("nvim" in str(part).lower() for part in (item.get("argv") or []))
            ) for item in foreground
        ))
        self.assertIs(base["emitted"].get("emitted"), False)
        self.assertEqual(base["emitted"].get("pid"), startup["pid"])
        self.assertFalse(base["status"].get("exists"))
        self.assertIsNone(base.get("wrapper_sidecar"))
        self.assertEqual(base["journal"]["byte_length"], 0)
        self.assertTrue(base["journal"]["identity_and_shape_valid"])
        base_panes = base.get("workspace_panes") or []
        base_pane_ids = {item.get("pane_id") for item in base_panes}
        base_terminal_ids = {item.get("terminal_id") for item in base_panes}
        self.assertIn(roles["origin"]["pane_id"], base_pane_ids)
        self.assertIn(roles["sibling"]["pane_id"], base_pane_ids)
        self.assertIn(backing_pane, base_pane_ids)
        self.assertIn(backing_terminal, base_terminal_ids)

        def check_shared(obs_label: str, observation: dict[str, Any]) -> dict[str, Any]:
            facts = _facts(observation)
            for key in ("nvim", "terminal_job", "outer", "sibling_process", "sibling_shell"):
                _same(facts.get(key), base_facts[key], f"{obs_label} {key}")
            rec = observation["observer"]["latest"]
            self.assertIs(rec.get("terminal"), True)
            self.assertEqual(rec.get("nvim_pid"), base_facts["nvim"]["pid"])
            self.assertEqual(rec.get("job_pid"), base_facts["terminal_job"]["pid"])
            self.assertEqual(rec.get("buffer"), base_buffer)
            self.assertEqual(rec.get("winid"), base_winid)
            lines = rec.get("buffer_lines") or []
            visible = rec.get("visible_lines") or []
            for text_marker in (final_marker, hint_line, marker_line):
                self.assertEqual(sum(1 for line in lines if _marker_matches(line, text_marker)), 1, f"{obs_label} count {text_marker}")
            i_final = next(i for i, line in enumerate(lines) if _marker_matches(line, final_marker))
            i_hint = next(i for i, line in enumerate(lines) if _marker_matches(line, hint_line))
            i_marker = next(i for i, line in enumerate(lines) if _marker_matches(line, marker_line))
            self.assertLess(i_final, i_hint)
            self.assertLess(i_hint, i_marker)
            for text_marker in (final_marker, hint_line, marker_line):
                self.assertTrue(_has_marker(visible, text_marker), f"{obs_label} visible {text_marker}")
            self.assertIn(final_marker, observation["screens"]["origin"])
            self.assertIn(hint_line, observation["screens"]["origin"])
            self.assertIn(marker_line, observation["screens"]["origin"])
            self.assertIn(marker_line, observation["screens"]["outer"])
            self.assertTrue(observation["journal"]["identity_and_shape_valid"])
            allowed = [(setup["trigger"] + ending).encode("ascii") for ending in ("\n", "\r", "\r\n")]
            decoded = base64.b64decode(observation["journal"]["bytes_b64"], validate=True)
            self.assertIn(decoded, allowed)
            self.assertEqual(observation["status"]["raw"].strip(), "7")
            self.assertEqual(observation["wrapper_sidecar"].get("marker_line"), marker_line)
            self.assertEqual(observation["wrapper_sidecar"].get("status"), 7)
            self.assertIs(observation["emitted"].get("emitted"), True)
            self.assertEqual(observation["emitted"].get("nonce"), nonce)
            self.assertEqual(observation["emitted"].get("final_marker"), final_marker)
            self.assertEqual(observation["emitted"].get("hint_line"), hint_line)
            self.assertEqual(observation["emitted"].get("exit_code"), 7)
            self.assertEqual(len(observation.get("runs") or []), 1)
            run_post = _run_by_id(observation, run_id)
            for key in ("id", "name", "origin_tab_id", "pane_id", "tab_id", "terminal_id"):
                self.assertEqual((run_post.get("run") or {}).get(key), (run_base.get("run") or {}).get(key))
            self.assertEqual(run_post.get("ready", {}).get("child"), run_base["ready"].get("child"))
            self.assertEqual(run_post.get("ready", {}).get("supervisor"), run_base["ready"].get("supervisor"))
            self.assertEqual((run_post.get("flags") or {}).get("result"), True)
            for flag in ("failure", "withdrawn", "stop"):
                self.assertIs((run_post.get("flags") or {}).get(flag), False)
            result = run_post.get("result") or {}
            self.assertEqual(result.get("run_id"), run_id)
            self.assertEqual(result.get("child"), run_base["ready"].get("child"))
            self.assertEqual(result.get("code"), 7)
            self.assertIsNone(result.get("signal"))
            self.assertIs(result.get("drained"), True)
            self.assertEqual(result.get("hint"), hint_line)
            _assert_live(facts.get("fixture"), "fixture", obs_label, live=False)
            self.assertEqual(facts["fixture"]["pid"], startup["pid"])
            self.assertEqual(str(facts["fixture"]["expected_start"]), str(startup["start"]))
            _assert_live(facts.get("client"), "client", obs_label, live=False)
            self.assertEqual(facts["client"]["pid"], base_facts["client"]["pid"])
            self.assertEqual(str(facts["client"]["expected_start"]), str(base_facts["client"]["start"]))
            base_controls = [key for key in base_facts if key.startswith("control_")]
            for key in base_controls:
                _assert_live(facts.get(key), key, obs_label, live=False)
                self.assertEqual(facts[key]["pid"], base_facts[key]["pid"])
                self.assertEqual(str(facts[key]["expected_start"]), str(base_facts[key]["start"]))
            self.assertTrue((observation.get("session_entry") or {}).get("running"))
            self.assertTrue((observation.get("snapshot") or {}).get("version"))
            self.assertTrue((observation.get("snapshot") or {}).get("protocol"))
            return facts

        facts_post = check_shared("post-return", post_return)
        facts_stable = check_shared("post-stable", post_stable)
        self.assertGreater(post_stable["observer"]["latest"]["time_us"], post_return["observer"]["latest"]["time_us"])
        self.assertEqual(post_stable["journal"]["bytes_b64"], post_return["journal"]["bytes_b64"])
        self.assertEqual(post_stable["status"]["raw"].strip(), "7")
        self.assertIs(post_stable["emitted"].get("emitted"), True)

        warning_text = "\n".join(post_return["observer"]["latest"].get("buffer_lines") or []) + "\n" + post_return["screens"]["origin"]
        cleanup_warning = "hp: cleanup warning:" in warning_text
        self.assertEqual(bool((post_return.get("cleanup_warning") or {}).get("present")), cleanup_warning)
        self.assertEqual(bool((post_stable.get("cleanup_warning") or {}).get("present")), cleanup_warning)
        for observation in (post_return, post_stable):
            pane_ids = {item.get("pane_id") for item in (observation.get("workspace_panes") or [])}
            terminal_ids = {item.get("terminal_id") for item in (observation.get("workspace_panes") or [])}
            self.assertIn(roles["origin"]["pane_id"], pane_ids)
            self.assertIn(roles["sibling"]["pane_id"], pane_ids)
            self.assertIn(roles["origin"]["terminal_id"], terminal_ids)
            self.assertIn(roles["sibling"]["terminal_id"], terminal_ids)
            if cleanup_warning:
                warning_lines = (observation.get("cleanup_warning") or {}).get("lines") or []
                self.assertTrue(any("hp: cleanup warning:" in line for line in warning_lines))
            else:
                self.assertNotIn(backing_pane, pane_ids)
                self.assertNotIn(backing_terminal, terminal_ids)
        if not cleanup_warning:
            _assert_live(facts_stable.get("supervisor"), "supervisor", "post-stable", live=False)
            self.assertEqual(facts_stable["supervisor"]["pid"], base_facts["supervisor"]["pid"])
            self.assertEqual(str(facts_stable["supervisor"]["expected_start"]), str(base_facts["supervisor"]["start"]))
        self.assertEqual(post_stable["status"]["raw"].strip(), "7")


    def test_output_link_error_preserves_original_agent(self):
        capture = _capture_dir("LIFE-LINK-ERROR")
        provenance = _load(capture / "lifecycle-link-provenance.json")
        repo = Path(str(provenance.get("repo", "")))
        self.assertTrue(repo.is_absolute() and repo.is_dir(), "provenance repo missing")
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
            "tests/hp/scroll_lifecycle_common.py",
            "tests/hp/scroll_lifecycle_observer.vim",
            "tests/hp/scroll_lifecycle_link_bin/pi",
            "tests/hp/scroll_lifecycle_link_wrapper.py",
            "tests/hp/scroll_lifecycle_link_action.py",
            "tests/hp/scroll_lifecycle_link_setup.py",
            "tests/hp/scroll_lifecycle_link_snapshot.py",
            "tests/hp/scroll_lifecycle_link_wait.py",
            "tests/hp/scroll_lifecycle_link_fault.py",
            "tests/hp/test_scroll_lifecycle.py",
        }
        hashes = provenance.get("files_sha256") or {}
        self.assertTrue(required_source <= set(hashes), f"missing source hashes {sorted(required_source - set(hashes))}")
        for relative in sorted(required_source):
            digest = hashes[relative]
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            path = repo / relative
            self.assertTrue(path.is_file(), f"missing current source/support {relative}")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest, f"changed after capture: {relative}")
        terminal_observation = provenance.get("terminal_source") or {}
        self.assertEqual(terminal_observation.get("path"), ".local/share/hp/hp_lib/terminal.py")
        self.assertEqual(terminal_observation.get("sha256"), hashes.get(".local/share/hp/hp_lib/terminal.py"))
        self.assertIsInstance(terminal_observation.get("restore"), str)
        self.assertNotIn("?1049", terminal_observation["restore"])
        enter_source = str(terminal_observation.get("enter_source") or "")
        for forbidden in ("?1049h", "?47h", "?1047h"):
            self.assertNotIn(forbidden, enter_source)
        self.assertIn("?2004h", enter_source)
        observer_source = (repo / "tests/hp/scroll_lifecycle_observer.vim").read_text(encoding="utf-8")
        self.assertNotRegex(observer_source, r"(?mi)^\s*(?:[tvxnso]?no?re)?map\b")
        for forbidden in ("startinsert", "setbufline", "appendbufline", "term_sendkeys", "nvim_feedkeys", "chansend", "winrestview", "setpos", "feedkeys"):
            self.assertNotIn(forbidden, observer_source)
        fixture_path = repo / "tests/hp/scroll_lifecycle_link_bin/pi"
        self.assertTrue(os.access(fixture_path, os.X_OK))
        self.assertEqual(fixture_path.name, "pi")
        fixture_source = fixture_path.read_text(encoding="utf-8")
        for forbidden in ("pane.send", "send_text", "send_keys", "feedkeys", "nvim_feedkeys", "setbufline", "appendbufline", "term_sendkeys", "chansend"):
            self.assertNotIn(forbidden, fixture_source)
        fault_source = (repo / "tests/hp/scroll_lifecycle_link_fault.py").read_text(encoding="utf-8")
        for forbidden in ("SIGKILL", "killpg", "output.sock", "terminal.input", "send-text", "send-keys"):
            self.assertNotIn(forbidden, fault_source)
        procedure_log = (capture / "procedure.log").read_text(encoding="utf-8", errors="replace")
        for required in ("HP_HERDR_TUI_RUNNER:", "HP_HERDR_TUI_LIFECYCLE_SETUP:", "--clean", "scroll_lifecycle_observer.vim"):
            self.assertIn(required, procedure_log)

        setup = _load(capture / "lifecycle-link-bindings.json")
        self.assertEqual(Path(setup["capture_dir"]).resolve(), capture.resolve())
        paths = setup["paths"]
        roles = setup["roles"]
        self.assertTrue(setup.get("session"))
        self.assertTrue(setup.get("runtime_short"))
        self.assertTrue(Path(setup["physical_runtime"]).is_dir())
        self.assertTrue(Path(setup["store"]).is_dir())
        self.assertEqual(roles["origin"]["tab_id"], roles["sibling"]["tab_id"])
        self.assertEqual(roles["origin"]["workspace_id"], roles["sibling"]["workspace_id"])
        self.assertNotEqual(roles["origin"]["pane_id"], roles["sibling"]["pane_id"])
        self.assertNotEqual(roles["origin"]["terminal_id"], roles["sibling"]["terminal_id"])
        launch_setup = _load(capture / "lifecycle-link-setup-origin-nvim-launch.json")
        self.assertEqual(launch_setup.get("status"), 0)
        launch_text = " ".join(str(x) for x in (launch_setup.get("argv") or []))
        self.assertIn("--clean", launch_text)
        self.assertIn("scroll_lifecycle_observer.vim", launch_text)
        self.assertIn("HP_LIFECYCLE_EVENTS=", launch_text)

        startup = _load(capture / "lifecycle-link-startup.json")
        self.assertIsInstance(startup.get("pid"), int)
        self.assertTrue(startup.get("start"))
        nonce = str(startup.get("nonce") or "")
        self.assertTrue(nonce)
        self.assertTrue(str(startup.get("script", "")).endswith("scroll_lifecycle_link_bin/pi"))
        for key in ("stdin_isatty", "stdout_isatty", "stderr_isatty"):
            self.assertIs(startup.get(key), True)
        self.assertIs(startup.get("echo_disabled"), True)
        self.assertIs(startup.get("echo_flag"), False)
        self.assertIs(startup.get("echonl_flag"), False)
        ready_marker = f"LE_LINK_READY_{nonce}"
        harm_marker = f"LE_LINK_HARM_OK_{nonce}"
        bulk_sentinel = f"LE_LINK_BULK_DONE_{nonce}"
        post_marker = f"LE_LINK_POST_{nonce}"
        self.assertEqual(startup.get("ready_marker"), ready_marker)
        self.assertEqual(startup.get("harm_response_marker"), harm_marker)
        self.assertEqual(startup.get("bulk_done_marker"), bulk_sentinel)
        self.assertEqual(startup.get("post_marker"), post_marker)
        self.assertNotIn(nonce, " ".join(str(x) for x in (startup.get("argv") or [])))
        self.assertNotIn(nonce, setup["commands"]["hp"])
        fixture_argv = [
            str(fixture_path),
            "--record", paths["startup"],
            "--input", paths["input"],
            "--emitted", paths["emitted"],
            "--post", paths["post"],
            "--bulk-trigger", paths["bulk_trigger"],
            "--post-trigger", paths["post_trigger"],
            "--exit-trigger", paths["exit_trigger"],
        ]
        for path_value in (paths["startup"], paths["input"], paths["emitted"], paths["post"], paths["bulk_trigger"], paths["post_trigger"], paths["exit_trigger"]):
            self.assertTrue(Path(path_value).is_absolute())
        self.assertEqual(setup["commands"]["fixture"], ["run", *fixture_argv])
        self.assertEqual(startup.get("argv"), fixture_argv)
        self.assertEqual(setup["commands"]["harm"], "LE_LINK_HARM")
        self.assertEqual(setup["commands"]["shell"], "printf 'LE_LINK_SHELL_OK\\n'")
        self.assertEqual(setup.get("expected_status"), 1)
        self.assertEqual(setup.get("bulk_target_bytes"), 14 * 1024 * 1024)
        self.assertEqual(setup.get("diagnostic"), "hp: original output link ended; local delivery incomplete, agent completion unclaimed")

        waits = {
            name: _load(capture / f"lifecycle-link-wait-{name}.json")
            for name in ("ready", "harm", "returned", "shell")
        }
        for name, wait in waits.items():
            self.assertIs(wait.get("matched"), True, f"wait {name} not matched: {wait.get('reason')}")
            self.assertIs(wait.get("timeout"), False)

        def action(name: str) -> dict[str, Any]:
            value = _load(capture / f"lifecycle-link-action-{name}.json")
            self.assertEqual(value.get("kind"), "text")
            self.assertEqual(value.get("label"), name)
            self.assertEqual(value.get("role"), "origin")
            self.assertEqual(value.get("pane"), roles["origin"]["pane_id"])
            self.assertEqual(value.get("status"), 0)
            self.assertEqual(value["text_action"]["status"], 0)
            self.assertEqual(value["enter_action"]["status"], 0)
            self.assertEqual(
                value["text_action"]["argv"],
                [setup["herdr_bin"], "--session", setup["session"], "pane", "send-text", roles["origin"]["pane_id"], value["text"]],
            )
            self.assertEqual(
                value["enter_action"]["argv"],
                [setup["herdr_bin"], "--session", setup["session"], "pane", "send-keys", roles["origin"]["pane_id"], "enter"],
            )
            return value

        launch_action = action("launch")
        self.assertEqual(launch_action["text"], setup["commands"]["hp"])
        harm_action = action("harm")
        self.assertEqual(harm_action["text"], setup["commands"]["harm"])
        shell_action = action("shell")
        self.assertEqual(shell_action["text"], setup["commands"]["shell"])
        self.assertGreaterEqual(float(harm_action["time"]), float(waits["ready"]["ended_at"]))
        self.assertGreaterEqual(float(shell_action["time"]), float(waits["returned"]["ended_at"]))

        labels = ("base", "post-return", "post-shell", "post-fault", "post-stable")
        obs = {label: _load(capture / f"lifecycle-link-{label}-observation.json") for label in labels}
        base = obs["base"]
        post_return = obs["post-return"]
        post_shell = obs["post-shell"]
        post_fault = obs["post-fault"]
        post_stable = obs["post-stable"]
        self.assertTrue((base.get("session_entry") or {}).get("running"))
        self.assertTrue((base.get("snapshot") or {}).get("version"))
        self.assertTrue((base.get("snapshot") or {}).get("protocol"))
        self.assertGreaterEqual(float(base["time"]), float(waits["harm"]["ended_at"]))
        self.assertGreaterEqual(float(post_return["time"]), float(waits["returned"]["ended_at"]))
        self.assertGreaterEqual(float(post_shell["time"]), float(waits["shell"]["ended_at"]))
        self.assertGreaterEqual(float(post_stable["time"]) - float(post_fault["time"]), 1.0)

        self.assertEqual(len(base.get("runs") or []), 1)
        run_base = base["runs"][0]
        run_id = base.get("primary_run_id")
        self.assertTrue(run_id)
        self.assertEqual(run_base["run"].get("id"), run_id)
        self.assertEqual(run_base["config"].get("id"), run_id)
        self.assertEqual(run_base["ready"].get("run_id"), run_id)
        self.assertEqual(run_base["run"].get("origin_tab_id"), roles["origin"]["tab_id"])
        self.assertEqual(run_base["ready"].get("child"), {"pid": startup["pid"], "start": str(startup["start"])})
        self.assertFalse(any((run_base.get("flags") or {}).values()))
        backing_pane = run_base["config"].get("pane_id")
        backing_terminal = run_base["config"].get("terminal_id")
        self.assertTrue(backing_pane and backing_terminal)
        self.assertNotIn(backing_pane, (roles["origin"]["pane_id"], roles["sibling"]["pane_id"]))
        self.assertNotIn(backing_terminal, (roles["origin"]["terminal_id"], roles["sibling"]["terminal_id"]))
        controller = run_base.get("controller") or {}
        self.assertTrue(run_base.get("controller_record_present"))
        self.assertEqual(controller.get("pane_id"), roles["origin"]["pane_id"])
        self.assertEqual(controller.get("terminal_id"), roles["origin"]["terminal_id"])
        self.assertIsInstance(controller.get("process"), dict)
        self.assertIn("token_sha256", controller)

        base_facts = _facts(base)
        self.assertEqual(base_facts["fixture"]["pid"], startup["pid"])
        self.assertEqual(str(base_facts["fixture"]["start"]), str(startup["start"]))
        for key in ("fixture", "supervisor", "child", "client", "nvim", "terminal_job", "outer", "sibling_process", "sibling_shell"):
            _assert_live(base_facts.get(key), key, "base")
        self.assertEqual(base_facts["child"]["pid"], base_facts["fixture"]["pid"])
        self.assertEqual(base_facts["client"]["pid"], controller["process"].get("pid"))
        self.assertEqual(str(base_facts["client"]["start"]), str(controller["process"].get("start")))
        self.assertEqual(base_facts["sibling_process"]["pid"], setup["sibling_process"]["pid"])
        self.assertTrue(any(k.startswith("control_") for k in base_facts))
        for key, fact in base_facts.items():
            if key.startswith("control_"):
                _assert_live(fact, key, "base")
                self.assertTrue(fact.get("is_descendant_of_client"))
        for fact in base_facts.values():
            if fact.get("label") in ("fixture", "child", "supervisor", "nvim", "terminal_job", "outer", "sibling_process", "sibling_shell"):
                self.assertNotEqual(fact.get("pid"), base_facts["client"]["pid"])
        base_observer = base["observer"]["latest"]
        self.assertIs(base_observer.get("terminal"), True)
        self.assertEqual(base_observer.get("mode"), "t")
        self.assertEqual(base_observer.get("nvim_pid"), base_facts["nvim"]["pid"])
        self.assertEqual(base_observer.get("job_pid"), base_facts["terminal_job"]["pid"])
        base_buffer = base_observer.get("buffer")
        base_winid = base_observer.get("winid")
        self.assertTrue(base_buffer and base_winid)
        for marker_text in (ready_marker, harm_marker):
            self.assertIn(marker_text, base_observer.get("buffer_lines") or [])
            self.assertIn(marker_text, base_observer.get("visible_lines") or [])
            self.assertIn(marker_text, base.get("screens")["origin"])
            self.assertIn(marker_text, base.get("screens")["outer"])
            self.assertIn(marker_text, base.get("screens")["backing"])
        for forbidden in (setup["diagnostic"], setup["shell_marker"], post_marker, "LE_LINK_WRAPPER_RETURNED_"):
            self.assertNotIn(forbidden, "\n".join(str(x) for x in (base_observer.get("buffer_lines") or [])))
        self.assertFalse(base["status"].get("exists"))
        self.assertIsNone(base.get("wrapper_sidecar"))
        base_emitted = base["emitted"]
        self.assertIs(base_emitted.get("harm_emitted"), True)
        self.assertIs(base_emitted.get("bulk_complete"), False)
        self.assertIs(base_emitted.get("post_complete"), False)
        self.assertEqual(base_emitted.get("harm_response_marker"), harm_marker)
        self.assertIsInstance(base_emitted.get("harm_emission_time_ns"), int)
        self.assertGreaterEqual(base_emitted["harm_emission_time_ns"], base_emitted["harm_received_time_ns"])
        allowed_harm = [(setup["commands"]["harm"] + ending).encode("ascii") for ending in ("\n", "\r", "\r\n")]
        base_journal_bytes = base64.b64decode(base["journal"]["bytes_b64"], validate=True)
        self.assertIn(base_journal_bytes, allowed_harm)
        self.assertTrue(base["journal"]["identity_and_shape_valid"])
        base_panes = base.get("workspace_panes") or []
        base_pane_ids = {item.get("pane_id") for item in base_panes}
        base_terminal_ids = {item.get("terminal_id") for item in base_panes}
        for pane_id in (roles["origin"]["pane_id"], roles["sibling"]["pane_id"], backing_pane):
            self.assertIn(pane_id, base_pane_ids)
        for terminal_id in (roles["origin"]["terminal_id"], roles["sibling"]["terminal_id"], backing_terminal):
            self.assertIn(terminal_id, base_terminal_ids)
        foreground = (base.get("origin_process_info") or {}).get("foreground_processes") or []
        self.assertTrue(any(isinstance(item, dict) and (item.get("pid") == base_facts["nvim"]["pid"] or "nvim" in str(item.get("name", "")).lower()) for item in foreground))

        fault = _load(capture / "lifecycle-link-action-fault.json")
        self.assertEqual(fault.get("status"), 0)
        self.assertIsNone(fault.get("error"))
        self.assertEqual(fault["client"], {"pid": base_facts["client"]["pid"], "start": str(base_facts["client"]["start"])})
        self.assertIn(fault.get("stopped_state"), ("T", "t"))
        self.assertEqual([item.get("signal") for item in fault.get("signals") or []], ["SIGSTOP", "SIGCONT"])
        for item in fault.get("signals") or []:
            self.assertEqual(item.get("pid"), fault["client"]["pid"])
            self.assertEqual(str(item.get("start")), fault["client"]["start"])
        self.assertGreaterEqual(float(fault["trigger_time"]), float(fault["signals"][0]["time"]))
        self.assertIs(fault.get("cont_sent"), True)
        self.assertNotIn(fault.get("resumed_state"), ("T", "t"))
        self.assertGreaterEqual(float(fault["ended_time"]), float(fault["signals"][1]["time"]))
        fault_emitted = fault.get("emitted") or {}
        self.assertEqual(fault_emitted.get("pid"), startup["pid"])
        self.assertEqual(str(fault_emitted.get("start")), str(startup["start"]))
        self.assertEqual(fault_emitted.get("nonce"), nonce)
        self.assertIs(fault_emitted.get("bulk_complete"), True)
        self.assertGreaterEqual(int(fault_emitted.get("bulk_bytes") or 0), int(setup["bulk_target_bytes"]))
        self.assertEqual(fault_emitted.get("bulk_done_marker"), bulk_sentinel)
        self.assertGreaterEqual(int(fault_emitted["bulk_emission_time_ns"]), int(fault["trigger_time_ns"]))
        backing_read = fault.get("backing_read") or {}
        self.assertIs(backing_read.get("matched"), True)
        self.assertEqual(backing_read.get("status"), 0)
        backing_read_path = Path(str(backing_read.get("backing_read_file") or ""))
        self.assertTrue(backing_read_path.is_file())
        self.assertIn(bulk_sentinel, backing_read_path.read_text(encoding="utf-8", errors="replace"))
        during = fault.get("during_fault") or {}
        self.assertEqual(during.get("api_snapshot_status"), 0)
        self.assertEqual(during.get("backing_pane_get_status"), 0)
        self.assertEqual(during.get("flags"), [])
        self.assertIs(during.get("original_live"), True)
        self.assertIs(during.get("supervisor_live"), True)
        self.assertIs(during.get("controller_same"), True)
        self.assertIs(during.get("controller_present"), True)

        status_path = Path(paths["status"])
        sidecar = _load(Path(paths["status_sidecar"]))
        marker = str(sidecar.get("marker") or "")
        marker_line = str(sidecar.get("marker_line") or "")
        self.assertEqual(status_path.read_text(encoding="utf-8", errors="replace").strip(), "1")
        self.assertEqual(sidecar.get("status"), 1)
        self.assertTrue(marker.startswith("LE_LINK_WRAPPER_RETURNED_"))
        self.assertEqual(marker_line, f"{marker}_1")
        self.assertEqual(sidecar.get("hp"), str(repo / ".local/bin/hp"))
        self.assertGreaterEqual(int(sidecar["ended_time_ns"]), int(fault["trigger_time_ns"]))
        self.assertGreaterEqual(int(sidecar["ended_time_ns"]), int(fault_emitted["bulk_emission_time_ns"]))
        self.assertNotIn(marker, setup["commands"]["hp"])
        self.assertNotIn(marker, " ".join(str(x) for x in (startup.get("argv") or [])))
        self.assertNotIn(marker, launch_text)

        def normalized(lines: list[Any]) -> str:
            return " ".join(" ".join(str(line) for line in lines).split())

        def check_shared(label: str, observation: dict[str, Any]) -> dict[str, dict[str, Any]]:
            facts = _facts(observation)
            for key in ("fixture", "child", "supervisor", "nvim", "terminal_job", "outer", "sibling_process", "sibling_shell"):
                _same(facts.get(key), base_facts[key], f"{label} {key}")
            _assert_live(facts.get("client"), "client", label, live=False)
            self.assertEqual(facts["client"]["pid"], base_facts["client"]["pid"])
            self.assertEqual(str(facts["client"]["expected_start"]), str(base_facts["client"]["start"]))
            for key in (item for item in base_facts if item.startswith("control_")):
                _assert_live(facts.get(key), key, label, live=False)
                self.assertEqual(facts[key]["pid"], base_facts[key]["pid"])
                self.assertEqual(str(facts[key]["expected_start"]), str(base_facts[key]["start"]))
            rec = observation["observer"]["latest"]
            self.assertIs(rec.get("terminal"), True)
            self.assertEqual(rec.get("nvim_pid"), base_facts["nvim"]["pid"])
            self.assertEqual(rec.get("job_pid"), base_facts["terminal_job"]["pid"])
            self.assertEqual(rec.get("buffer"), base_buffer)
            self.assertEqual(rec.get("winid"), base_winid)
            lines = rec.get("buffer_lines") or []
            visible = rec.get("visible_lines") or []
            self.assertEqual(observation["status"]["raw"].strip(), "1")
            self.assertEqual(observation["wrapper_sidecar"].get("marker_line"), marker_line)
            self.assertEqual(observation["wrapper_sidecar"].get("status"), 1)
            self.assertEqual(len(observation.get("runs") or []), 1)
            run_post = _run_by_id(observation, run_id)
            for key in ("id", "name", "origin_tab_id", "pane_id", "tab_id", "terminal_id"):
                self.assertEqual((run_post.get("run") or {}).get(key), (run_base.get("run") or {}).get(key))
            self.assertEqual(run_post.get("ready", {}).get("child"), run_base["ready"].get("child"))
            self.assertEqual(run_post.get("ready", {}).get("supervisor"), run_base["ready"].get("supervisor"))
            self.assertFalse(any((run_post.get("flags") or {}).values()))
            self.assertIsNone(run_post.get("result"))
            self.assertFalse(run_post.get("controller_record_present"))
            self.assertTrue((observation.get("session_entry") or {}).get("running"))
            self.assertTrue((observation.get("snapshot") or {}).get("version"))
            self.assertIn(setup["diagnostic"], normalized(lines))
            self.assertIn(marker_line, lines)
            self.assertIn(marker_line, visible)
            self.assertEqual(sum(1 for line in lines if _marker_matches(line, marker_line)), 1)
            text = "\n".join(str(x) for x in lines)
            for forbidden in ("To resume this session:", "hp: cleanup warning", "original agent exited before first attachment", "original agent terminated by signal", "controller displaced by a new attachment"):
                self.assertNotIn(forbidden, text)
            self.assertNotIn(post_marker, text)
            diagnostic_lines = [i for i, line in enumerate(lines) if setup["diagnostic"] in str(line)]
            marker_index = next(i for i, line in enumerate(lines) if _marker_matches(line, marker_line))
            self.assertTrue(diagnostic_lines and diagnostic_lines[0] < marker_index)
            self.assertIn(marker_line, observation["screens"]["origin"])
            self.assertIn(setup["diagnostic"], observation["screens"]["origin"])
            self.assertIn(marker_line, observation["screens"]["outer"])
            self.assertEqual(observation["journal"]["bytes_b64"], base["journal"]["bytes_b64"])
            self.assertTrue(observation["journal"]["identity_and_shape_valid"])
            return facts

        check_shared("post-return", post_return)
        self.assertIs(post_return["emitted"].get("post_complete"), False)
        self.assertNotIn(setup["shell_marker"], post_return["screens"]["origin"])

        post_shell_obs = post_shell["observer"]["latest"]
        self.assertEqual(post_shell_obs.get("mode"), "t")
        shell_marker = setup["shell_marker"]
        self.assertIn(shell_marker, post_shell_obs.get("buffer_lines") or [])
        self.assertIn(shell_marker, post_shell_obs.get("visible_lines") or [])
        self.assertIn(shell_marker, post_shell["screens"]["origin"])
        self.assertIn(shell_marker, post_shell["screens"]["outer"])
        check_shared("post-shell", post_shell)
        self.assertIn(setup["diagnostic"], normalized(post_shell_obs.get("buffer_lines") or []))
        self.assertIn(marker_line, post_shell_obs.get("buffer_lines") or [])
        self.assertNotIn(post_marker, "\n".join(str(x) for x in (post_shell_obs.get("buffer_lines") or [])))

        post_action = _load(capture / "lifecycle-link-action-post.json")
        self.assertEqual(post_action.get("status"), 0)
        self.assertIsNone(post_action.get("error"))
        self.assertIs(post_action.get("controller_present_before"), False)
        self.assertEqual(post_action.get("flags_before"), [])
        self.assertGreaterEqual(float(post_action["trigger_time"]), float(post_shell["time"]))
        post_record = post_action.get("post_record") or {}
        self.assertEqual(post_record.get("pid"), startup["pid"])
        self.assertEqual(str(post_record.get("start")), str(startup["start"]))
        self.assertEqual(post_record.get("nonce"), nonce)
        self.assertIs(post_record.get("post_complete"), True)
        self.assertEqual(post_record.get("post_marker"), post_marker)
        self.assertGreaterEqual(int(post_record["emission_time_ns"]), int(post_action["trigger_time_ns"]))
        post_backing = post_action.get("backing_read") or {}
        self.assertIs(post_backing.get("matched"), True)
        self.assertEqual(post_backing.get("status"), 0)
        post_backing_file = Path(str(post_backing.get("backing_read_file") or ""))
        self.assertTrue(post_backing_file.is_file())
        self.assertIn(post_marker, post_backing_file.read_text(encoding="utf-8", errors="replace"))
        self.assertIs(post_action.get("local_buffer_contains_marker"), False)
        self.assertIs(post_action.get("controller_present_after"), False)
        self.assertEqual(post_action.get("flags_after"), [])
        self.assertIs(post_action.get("original_live_after"), True)
        self.assertIs(post_action.get("supervisor_live_after"), True)
        self.assertGreaterEqual(float(post_fault["time"]), float(post_action["ended_time"]))

        def check_post_window(label: str, observation: dict[str, Any]) -> None:
            check_shared(label, observation)
            rec = observation["observer"]["latest"]
            lines = rec.get("buffer_lines") or []
            visible = rec.get("visible_lines") or []
            text = "\n".join(str(x) for x in lines)
            self.assertNotIn(post_marker, text)
            self.assertNotIn(post_marker, "\n".join(str(x) for x in visible))
            self.assertNotIn(post_marker, observation["screens"]["origin"])
            self.assertNotIn(post_marker, observation["screens"]["outer"])
            self.assertIn(post_marker, observation["screens"]["backing"])
            self.assertIn(shell_marker, lines)
            self.assertIn(shell_marker, observation["screens"]["origin"])
            self.assertIs(observation["emitted"].get("post_complete"), True)
            panes = observation.get("workspace_panes") or []
            self.assertIn(backing_pane, {item.get("pane_id") for item in panes})
            self.assertIn(backing_terminal, {item.get("terminal_id") for item in panes})
            self.assertEqual((observation.get("backing_pane") or {}).get("pane_id"), backing_pane)
            self.assertEqual((observation.get("backing_pane") or {}).get("terminal_id"), backing_terminal)

        check_post_window("post-fault", post_fault)
        check_post_window("post-stable", post_stable)
        self.assertGreater(post_stable["observer"]["latest"]["time_us"], post_fault["observer"]["latest"]["time_us"])
        self.assertEqual(post_stable["journal"]["bytes_b64"], post_return["journal"]["bytes_b64"])
        self.assertEqual(post_stable["status"]["raw"].strip(), "1")
        self.assertEqual(post_stable["wrapper_sidecar"].get("marker_line"), marker_line)

        exit_action = _load(capture / "lifecycle-link-action-exit.json")
        self.assertEqual(exit_action.get("status"), 0)
        self.assertIsNone(exit_action.get("error"))
        self.assertIs(exit_action.get("live_before"), True)
        self.assertIs(exit_action.get("fixture_dead"), True)
        self.assertGreaterEqual(float(exit_action["trigger_time"]), float(post_stable["time"]))


if __name__ == "__main__":
    unittest.main()
