"""Status bridge contract tests; real Pi/Neovim regression uses status_bug_launch."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / '.local/share/hp'))
from hp_lib import agent_status
from hp_lib.herdr import HpError
from hp_lib.state import read_json, write_json


class TestAgentStatus(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.config = dict(id='run', pane_id='backing', terminal_id='terminal', tab_id='tab',
                           workspace_id='workspace', kind='pi', name='hp-1', cwd='/cwd',
                           socket='/socket', command=['hp', '_supervise'])
        write_json(self.path / 'run.json', self.config)
        self.child = Mock()
        self.child.poll.return_value = None
        self.ready = {'supervisor': {'pid': 1, 'start': '1'}, 'child': {'pid': 2, 'start': '2'}}
        self.reporter = agent_status.AgentStatusReporter(self.path, self.config, self.ready, self.child)
        self.api = self.reporter.api = Mock()
        self.pane = {key: self.config[key] for key in ('pane_id', 'tab_id', 'workspace_id', 'terminal_id')}
        self.api.pane.return_value = self.pane
        self.explain = dict(agent='pi', state='idle', screen_detection_skipped=False,
                            skip_state_update=False, fallback_reason='default_known_agent_idle_fallback')

        def call(method, **params):
            if method == 'agent.explain':
                return {'explain': self.explain}
            if method == 'pane.read':
                return {'read': {'text': 'pi v0.78.1\n>\n'}}
            return {'type': 'ok'}

        self.api.call.side_effect = call
        self.addCleanup(patch.stopall)
        patch.object(agent_status, 'process_matches', return_value=True).start()
        self.validation = patch.object(agent_status, 'validate_pane_location', return_value=self.pane).start()
        self.clock = patch.object(agent_status.time, 'monotonic', return_value=10).start()

    def reports(self):
        return [call for call in self.api.call.call_args_list if call.args[0] == 'pane.report_agent']

    def settle(self):
        self.reporter.update()
        self.clock.return_value += 0.6
        self.reporter.update()

    def test_idle_bridges_after_debounce_and_does_not_repeat(self):
        self.settle()
        self.api.call.assert_any_call('pane.report_agent', pane_id='backing', source='hp:run',
                                      agent='pi', state='idle', seq=1)
        self.reporter.update()
        self.assertEqual(len(self.reports()), 1)
        self.assertEqual(read_json(self.path / 'agent-status.json')['state'], 'idle')

    def test_working_blocked_and_idle_use_newer_sequences(self):
        for state in ('working', 'blocked'):
            self.explain['state'] = state
            self.reporter.update()
        self.explain['state'] = 'idle'
        self.settle()
        self.assertEqual([(c.kwargs['state'], c.kwargs['seq']) for c in self.reports()],
                         [('working', 1), ('blocked', 2), ('idle', 3)])

    def test_skipped_unknown_or_wrong_agent_does_not_create_idle(self):
        for overrides in ({'screen_detection_skipped': True}, {'skip_state_update': True},
                          {'state': 'done'}, {'agent': 'codex'}):
            with self.subTest(overrides=overrides):
                original = dict(self.explain)
                self.explain.update(overrides)
                self.settle()
                self.assertEqual(self.reports(), [])
                self.explain = original

    def test_empty_screen_is_not_idle(self):
        self.api.call.side_effect = lambda method, **params: (
            {'explain': self.explain} if method == 'agent.explain' else {'read': {'text': '\n  '}})
        self.settle()
        self.assertEqual(self.reports(), [])

    def test_exit_stop_retirement_and_cancellation_prevent_calls(self):
        for filename in ('stop.json', 'retirement.json', 'withdrawn.json', 'result.json'):
            write_json(self.path / filename, {})
            self.reporter.update()
            self.api.call.assert_not_called()
            (self.path / filename).unlink()
        self.child.poll.return_value = 0
        self.reporter.update()
        self.api.call.assert_not_called()
        self.child.poll.return_value = None
        self.reporter.stop()
        self.reporter.update()
        self.api.call.assert_not_called()

    def test_pane_replacement_and_changed_retained_identity_are_rejected(self):
        run = dict(self.config, terminal_id='replacement')
        write_json(self.path / 'run.json', run)
        with self.assertRaises(HpError):
            self.reporter.update()
        self.assertEqual(self.reports(), [])
        write_json(self.path / 'run.json', self.config)
        self.validation.side_effect = HpError('changed occupant')
        with self.assertRaises(HpError):
            self.reporter.update()
        self.assertEqual(self.reports(), [])

    def test_authorized_move_before_publication_uses_same_terminal(self):
        self.pane['tab_id'] = 'destination'
        with self.assertRaises(HpError):
            self.reporter.update()
        write_json(self.path / 'move.json', dict(run_id='run', terminal_id='terminal', target_tab_id='destination'))
        self.settle()
        self.assertEqual(self.validation.call_args.args[1]['tab_id'], 'destination')
        self.assertEqual(len(self.reports()), 1)

    def test_changed_location_between_query_and_report_is_rejected(self):
        self.explain['state'] = 'working'
        self.api.pane.side_effect = [dict(self.pane), dict(self.pane, terminal_id='replacement')]
        with self.assertRaises(HpError):
            self.reporter.update()
        self.assertEqual(self.reports(), [])

    def test_lost_report_response_does_not_reuse_sequence(self):
        self.explain['state'] = 'working'
        original = self.api.call.side_effect

        def fail_report(method, **params):
            if method == 'pane.report_agent':
                raise HpError('response lost')
            return original(method, **params)

        self.api.call.side_effect = fail_report
        with self.assertRaises(HpError):
            self.reporter.update()
        self.api.call.side_effect = original
        self.reporter.update()
        self.assertEqual([c.kwargs['seq'] for c in self.reports()], [1, 2])

    def test_api_timeout_does_not_change_default_transport_timeout(self):
        self.assertEqual(agent_status.Herdr('/socket').timeout, 8)
        self.assertEqual(agent_status.AgentStatusReporter(self.path, self.config, self.ready, self.child).api.timeout, 0.3)


if __name__ == '__main__':
    unittest.main()
