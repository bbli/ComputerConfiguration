"""Fast launcher-contract regressions; real Herdr coverage is in test_cli_pi."""
import contextlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".local/share/hp"))
from hp_lib import cli, supervisor
from hp_lib.herdr import HpError
from hp_lib.state import read_json


DEFAULT_PI_ARGS = [
    "--provider", "litellm",
    "--model", "litellm/gpt-6.1-sol-claude-compatible[1m]",
]


class TestLiteRequest(unittest.TestCase):
    def test_default_and_literal_launches_select_lite_pi(self):
        for args, forwarded in [([], []), (["--", "attach"], ["attach"]),
                                (["--model", "model[1m]", "prompt with spaces"],
                                 ["--model", "model[1m]", "prompt with spaces"])]:
            with self.subTest(args=args):
                self.assertEqual(cli.parse_request(args), {
                    "action": "launch", "executable": "lite", "argv": ["pi", *DEFAULT_PI_ARGS, *forwarded],
                })

    def test_defaults_precede_user_overrides_without_modifying_input(self):
        args = ["--provider", "other", "--model", "other/model", "prompt"]
        original = list(args)
        request = cli.parse_request(args)
        self.assertEqual(request["argv"], ["pi", *DEFAULT_PI_ARGS, *original])
        self.assertEqual(args, original)

    def test_default_maintenance_commands_rejected_before_adding_defaults(self):
        for command in ("config", "install", "remove", "update", "list"):
            for prefix in ([], ["--"]):
                with self.subTest(command=command, prefix=prefix):
                    with self.assertRaisesRegex(HpError, "maintenance is not interactive"):
                        cli.parse_request([*prefix, command, "package"])

    def test_reserved_actions_and_explicit_executables_stay_explicit(self):
        self.assertEqual(cli.parse_request(["attach"]), {"action": "attach"})
        self.assertEqual(cli.parse_request(["help"]), {"action": "help"})
        for executable, args in [("pi", []), ("/bin/codex", ["pi"]),
                                 ("lite", ["pi", "--model", "model"]),
                                 ("lite", ["claude", "--print"])]:
            self.assertEqual(cli.parse_request(["run", executable, *args]), {
                "action": "launch", "executable": executable, "argv": args,
            })


class TestLitePreflight(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in ("lite", "pi", "herdr", "codex"):
            path = self.bin / name
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        self.api = Mock()
        self.api.call.side_effect = [
            {"pane": {"pane_id": "origin", "tab_id": "tab", "workspace_id": "workspace"}},
            {"tab": {"label": "Origin"}},
        ]
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {
            "PATH": str(self.bin), "HERDR_ENV": "1", "HERDR_PANE_ID": "origin",
            "LITELLM_PROXY_URL": "https://proxy.invalid", "LITELLM_PROXY_API_KEY": "dummy-test-key",
        }, clear=True))
        self.stack.enter_context(patch.object(cli.os, "isatty", return_value=True))
        self.stack.enter_context(patch.object(cli, "terminal_size", return_value=(100, 30)))
        self.stack.enter_context(patch.object(cli.sys, "platform", "linux"))
        self.stack.enter_context(patch.object(cli, "Herdr", return_value=self.api))
        self.stack.enter_context(patch.object(cli, "socket_path", return_value="/unused/socket"))

    def test_default_retains_pi_identity_argv_and_application_environment(self):
        argv = ["--provider", "litellm", "--model", "litellm/model[1m]", "text; $literal"]
        request = cli.parse_request(argv)
        cli.preflight(request)
        self.assertTrue(request["is_pi"])
        self.assertEqual(request["executable"], str(self.bin / "lite"))
        self.assertEqual(request["argv"], ["pi", *DEFAULT_PI_ARGS, *argv])
        self.assertEqual(request["environment"]["PATH"], str(self.bin))
        self.assertEqual(request["environment"]["LITELLM_PROXY_API_KEY"], "dummy-test-key")
        self.assertNotIn("HERDR_PANE_ID", request["environment"])

    def test_explicit_native_pi_does_not_require_lite(self):
        (self.bin / "lite").unlink()
        request = cli.parse_request(["run", "pi", "prompt"])
        cli.preflight(request)
        self.assertTrue(request["is_pi"])
        self.assertEqual(request["executable"], str(self.bin / "pi"))
        self.assertEqual(request["argv"], ["prompt"])

    def test_explicit_absolute_lite_pi_is_classified_as_pi(self):
        request = cli.parse_request(["run", str(self.bin / "lite"), "pi", "--skip-verify", "--", "prompt"])
        cli.preflight(request)
        self.assertTrue(request["is_pi"])
        self.assertEqual(request["argv"], ["pi", "--skip-verify", "--", "prompt"])

    def test_missing_lite_or_pi_fails_before_contacting_herdr(self):
        for name in ("lite", "pi"):
            with self.subTest(name=name):
                path = self.bin / name
                path.chmod(0o644)
                try:
                    with self.assertRaisesRegex(HpError, f"agent executable unavailable: {name}"):
                        cli.preflight(cli.parse_request([]))
                    self.api.call.assert_not_called()
                finally:
                    path.chmod(0o755)

    def test_non_pi_commands_are_not_inferred_from_arguments(self):
        for argv in (["run", "lite", "claude", "--print"], ["run", "codex", "pi", "--print"]):
            with self.subTest(argv=argv):
                self.api.call.side_effect = [{"pane": {"tab_id": "tab"}}, {"tab": {"label": "Origin"}}]
                request = cli.parse_request(argv)
                cli.preflight(request)
                self.assertFalse(request["is_pi"])

    def test_pi_noninteractive_requests_rejected_before_tty_or_resources(self):
        rejected = [["--print"], ["--mode", "rpc"], ["--mode", "json"], ["--help"],
                    ["--version"], ["--export", "out.html"], ["install", "package"],
                    ["--skip-verify", "--print"], ["--", "--print"]]
        for prefix in ([], ["run", "lite", "pi"], ["run", "pi"]):
            for args in rejected:
                if prefix == ["run", "pi"] and args[0] in ("--skip-verify", "--"):
                    continue
                with self.subTest(prefix=prefix, args=args):
                    with patch.object(cli.os, "isatty", return_value=False):
                        with self.assertRaisesRegex(HpError, "pi .*hp|pi .*interactive"):
                            cli.preflight(cli.parse_request([*prefix, *args]))
                    self.api.call.assert_not_called()

    def test_option_values_are_not_misclassified_as_pi_modes(self):
        request = cli.parse_request(["--system-prompt", "--print", "--model", "rpc"])
        cli.preflight(request)
        self.assertTrue(request["is_pi"])
        self.assertEqual(request["argv"], ["pi", *DEFAULT_PI_ARGS, "--system-prompt", "--print", "--model", "rpc"])

    def test_attach_does_not_resolve_lite_or_pi(self):
        (self.bin / "lite").unlink()
        (self.bin / "pi").unlink()
        request = cli.parse_request(["attach"])
        cli.preflight(request)
        self.assertEqual(request, {"action": "attach"})

    def test_allocation_publishes_logical_pi_kind_and_lite_launch_request(self):
        request = cli.parse_request([])
        context = cli.preflight(request)
        store = Mock(path=self.root)
        run_path = self.root / "run"
        store.run_path.return_value = run_path
        self.api.call.side_effect = None
        self.api.call.return_value = {"agents": []}
        self.api.panes.return_value = [{"tab_id": "tab", "terminal_id": "origin-terminal"}]
        run = cli.allocate_run(store, context, request)
        self.assertEqual(run["kind"], "pi")
        retained = read_json(run_path / "request.json")
        self.assertEqual(retained["executable"], str(self.bin / "lite"))
        self.assertEqual(retained["argv"], ["pi", *DEFAULT_PI_ARGS])
        self.assertTrue(retained["is_pi"])
        self.assertNotIn("dummy-test-key", str(run["command"]))


class TestLiteSupervisor(unittest.TestCase):
    def test_reports_pi_and_captures_actual_resume_hint(self):
        # Exercise supervisor publication/reporting without controlling a live
        # pane. The integration suite exercises actual process/PTY attachment.
        class StopSupervisor(Exception):
            pass

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            request = {"executable": "/caller/bin/lite", "argv": ["pi"], "is_pi": True}
            config = {"socket": "/unused/socket", "pane_id": "backing", "id": "run", "kind": "pi", "name": "hp-1", "origin_tab_id": "origin", "workspace_id": "workspace"}
            (path / "request.json").write_text("{}")
            api = Mock()
            api.call.return_value = {"panes": [{"tab_id": "origin"}]}
            child = Mock(pid=123)
            hint = "To resume this session: pi --session actual-session"
            with patch.object(supervisor, "wait_json", side_effect=[request, config]), \
                 patch.object(supervisor, "process_identity", return_value={"pid": 123, "start": "456"}), \
                 patch.object(supervisor, "Herdr", return_value=api), \
                 patch.object(supervisor.termios, "tcgetattr", return_value=[]), \
                 patch.object(supervisor.termios, "tcsetattr"), \
                 patch("tty.setraw"), \
                 patch.object(supervisor, "OwnedGroupStopper"), \
                 patch.object(supervisor, "AgentStatusReporter") as reporter, \
                 patch.object(supervisor, "spawn_agent", return_value=(child, 10, 11)) as spawn, \
                 patch.object(supervisor, "relay_agent", return_value=(0, (hint + "\n").encode())), \
                 patch.object(supervisor.time, "sleep", side_effect=StopSupervisor):
                with self.assertRaises(StopSupervisor):
                    supervisor.supervise(path)
            spawn.assert_called_once_with(request, config)
            reporter.return_value.start.assert_called_once_with()
            reporter.return_value.stop.assert_called_once_with()
            api.call.assert_any_call("pane.report_agent", pane_id="backing", source="hp:run", agent="pi", state="unknown")
            api.call.assert_any_call("agent.rename", target="backing", name="hp-1")
            result = read_json(path / "result.json")
            self.assertEqual(result["hint"], hint)
            self.assertEqual(result["code"], 0)
            self.assertTrue(result["drained"])
            self.assertIsNone(read_json(path / "failure.json"))


if __name__ == "__main__":
    unittest.main()
