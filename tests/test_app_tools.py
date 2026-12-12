"""No real App writes. The one authorized delivery check is kept separate."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from codex_resume.app import AppError, AppUpdatedBeforeDispatch, CONTINUATIONS, ThreadUnavailable
from codex_resume.app_tools import AppToolsDesktop
from codex_resume.controller import Controller
from codex_resume.store import Store


THREAD = '11111111-1111-4111-8111-111111111111'
TURN = '22222222-2222-4222-8222-222222222222'
NEXT = '33333333-3333-4333-8333-333333333333'


def state(runtime='systemError', turn='failed'):
    return {'id': THREAD, 'title': 'test', 'cwd': 'C:/work', 'runtime': {'type': runtime},
            'turn': {'id': TURN, 'status': turn,
                     'error': {'codexErrorInfo': 'usageLimitExceeded'}},
            'updatedAt': 1,
            'structuredQuotaFailure': True,
            'guards': {'archived': False, 'goal': None, 'deferrals': 0,
                       'queued': 0, 'followups': False}}


class AppToolsGuardTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.home = Path(self.folder.name)
        self.desk = AppToolsDesktop(self.home, Path('/app'))
        self.desk._structured_failure = Mock(return_value=True)
        for name, ddl in (
                ('state_5.sqlite', 'CREATE TABLE threads (id TEXT, archived INTEGER)'),
                ('goals_1.sqlite', 'CREATE TABLE thread_goals (thread_id TEXT, status TEXT);'
                                    'CREATE TABLE thread_goal_continuation_deferrals (thread_id TEXT)'),
                ('queue_1.sqlite', 'CREATE TABLE queued_items (thread_id TEXT)')):
            with closing(sqlite3.connect(self.home / name)) as db, db:
                db.executescript(ddl)
        with closing(sqlite3.connect(self.home / 'state_5.sqlite')) as db, db:
            db.execute('INSERT INTO threads VALUES (?,0)', (THREAD,))
        (self.home / '.codex-global-state.json').write_text(
            json.dumps({'queued-follow-ups': {}}), encoding='utf-8')

    def test_native_start_preflight_reads_exact_guards_without_listing_archives(self):
        from codex_resume.tasks import inspect_task
        def read(client, tid):
            self.assertTrue(client.read_only)
            self.assertEqual(tid, THREAD)
            return ({'cwd': 'C:/work', 'status': {'type': 'active', 'activeFlags': []}},
                    {'id': TURN, 'status': 'inProgress'})
        with patch('codex_resume.tasks.app_tools_available', return_value=True), \
                patch('codex_resume.tasks.windows_pipe_present', return_value=False), \
                patch.object(AppToolsDesktop, '__enter__', lambda client: client), \
                patch.object(AppToolsDesktop, '_read_thread', read), \
                patch('codex_resume.tasks.ReadOnlyServer', side_effect=AssertionError('bulk query')), \
                patch('codex_resume.tasks.open_selected_thread', side_effect=AssertionError('navigation')):
            def check():
                return inspect_task(self.home, Path('/app'), THREAD, allow_navigation=False)
            self.assertTrue(check()['canMonitor'])
            with closing(sqlite3.connect(self.home / 'state_5.sqlite')) as db, db:
                db.execute('UPDATE threads SET archived=1')
            self.assertEqual(check()['taskState'], 'archived')
            self.assertFalse(check()['canMonitor'])
            with closing(sqlite3.connect(self.home / 'state_5.sqlite')) as db, db:
                db.execute('DELETE FROM threads')
            with self.assertRaises(AppError):
                check()

    def test_unloaded_native_preflight_reuses_one_history_reader_and_checks_archives(self):
        from codex_resume.tasks import inspect_task
        with patch('codex_resume.tasks.app_tools_available', return_value=True), \
                patch('codex_resume.tasks.windows_pipe_present', return_value=False), \
                patch.object(AppToolsDesktop, '__enter__', lambda client: client), \
                patch.object(AppToolsDesktop, 'snapshot', return_value=state('notLoaded')), \
                patch('codex_resume.tasks.ReadOnlyServer') as server, \
                patch('codex_resume.tasks.open_selected_thread') as navigate:
            query = server.return_value.__enter__.return_value.query
            saved = {'id': THREAD, 'ephemeral': False, 'turns': [{'id': TURN, 'status': 'inProgress'}]}
            query.side_effect = [{'data': [], 'nextCursor': None}, {'thread': saved}, {'thread': saved},
                                 {'data': [{'id': THREAD}], 'nextCursor': None}]
            result = inspect_task(self.home, Path('/app'), THREAD, allow_navigation=False)
            self.assertEqual((result['source'], result['canMonitor']), ('history', True))
            server.assert_called_once()
            result = inspect_task(self.home, Path('/app'), THREAD, allow_navigation=False)
            self.assertEqual(result['taskState'], 'archived')
            navigate.assert_not_called()

    def test_quota_failure_requires_live_identity_and_all_readable_guards(self):
        self.desk._read_thread = Mock(return_value=(
            {'id': THREAD, 'kind': 'codex', 'hostId': 'local', 'cwd': 'C:/work',
             'status': {'type': 'systemError'}, 'updatedAt': 1},
            {'id': TURN, 'status': 'failed', 'error': {'codexErrorInfo': 'usageLimitExceeded'}}))
        self.assertEqual(self.desk.decide(self.desk.snapshot(THREAD)).action, 'resume')
        with closing(sqlite3.connect(self.home / 'goals_1.sqlite')) as db, db:
            db.execute('INSERT INTO thread_goals VALUES (?,?)', (THREAD, 'paused'))
        self.assertEqual(self.desk.decide(self.desk.snapshot(THREAD)).task_state, 'needs_attention')
        with closing(sqlite3.connect(self.home / 'goals_1.sqlite')) as db, db:
            db.execute('DELETE FROM thread_goals')
            db.execute('INSERT INTO thread_goal_continuation_deferrals VALUES (?)', (THREAD,))
        self.assertEqual(self.desk.decide(self.desk.snapshot(THREAD)).task_state, 'needs_attention')
        with closing(sqlite3.connect(self.home / 'goals_1.sqlite')) as db, db:
            db.execute('DELETE FROM thread_goal_continuation_deferrals')
        with closing(sqlite3.connect(self.home / 'queue_1.sqlite')) as db, db:
            db.execute('INSERT INTO queued_items VALUES (?)', (THREAD,))
        self.assertEqual(self.desk.decide(self.desk.snapshot(THREAD)).task_state, 'needs_attention')
        with closing(sqlite3.connect(self.home / 'queue_1.sqlite')) as db, db:
            db.execute('DELETE FROM queued_items')
        (self.home / '.codex-global-state.json').write_text(
            json.dumps({'queued-follow-ups': {'other-chat': ['queued']}}), encoding='utf-8')
        self.assertEqual(self.desk.decide(self.desk.snapshot(THREAD)).task_state, 'needs_attention')

    def test_missing_or_mismatched_state_never_authorizes_send(self):
        self.desk._read_thread = Mock(return_value=(
            {'id': THREAD, 'kind': 'codex', 'hostId': 'local', 'cwd': 'C:/work', 'status': {'type': 'idle'}},
            {'id': TURN, 'status': 'failed', 'error': {'codexErrorInfo': 'usageLimitExceeded'}}))
        (self.home / '.codex-global-state.json').write_text('{}', encoding='utf-8')
        with self.assertRaises(AppError):
            self.desk.snapshot(THREAD)
        with closing(sqlite3.connect(self.home / 'state_5.sqlite')) as db, db:
            db.execute('UPDATE threads SET archived=1 WHERE id=?', (THREAD,))
        (self.home / '.codex-global-state.json').write_text(
            json.dumps({'queued-follow-ups': {}}), encoding='utf-8')
        self.assertEqual(self.desk.decide(self.desk.snapshot(THREAD)).task_state, 'archived')

    def test_active_turn_waits_and_attention_flags_block(self):
        current = state(runtime='active', turn='inProgress')
        current['runtime']['activeFlags'] = []
        self.assertEqual(self.desk.decide(current).task_state, 'running')
        current['runtime']['activeFlags'] = ['approval']
        self.assertEqual(self.desk.decide(current).task_state, 'needs_attention')
        current = state()
        current['runtime']['activeFlags'] = ['waitingOnApproval']
        self.assertEqual(self.desk.decide(current).task_state, 'needs_attention')

    @patch('codex_resume.tasks.read_stored_thread')
    @patch('codex_resume.app_tools.ReadOnlyServer')
    def test_only_exact_structured_quota_failure_authorizes_resume(self, _server, stored):
        saved = {'id': THREAD, 'ephemeral': False, 'turns': [
            {'id': TURN, 'status': 'failed', 'error': {'codexErrorInfo': 'usageLimitExceeded'}}]}
        stored.return_value = saved
        check = lambda: AppToolsDesktop._structured_failure(self.desk, THREAD, TURN)
        self.assertIs(check(), True)
        saved['turns'][0]['id'] = NEXT
        self.assertIsNone(check())
        saved['turns'][0]['id'] = TURN
        saved['turns'][0]['error']['codexErrorInfo'] = 'otherFailure'
        self.assertIs(check(), False)
        saved['turns'][0]['error'] = {'message': 'usage limit'}
        self.assertIsNone(check())

        current = state()
        current['structuredQuotaFailure'] = None
        self.assertEqual(self.desk.decide(current).task_state, 'connecting')
        current['structuredQuotaFailure'] = False
        self.assertEqual(self.desk.decide(current).task_state, 'other_failure')
        current['structuredQuotaFailure'] = True
        before = self.desk.fingerprint(current)
        current['runtime']['type'] = 'idle'
        self.assertEqual(before, self.desk.fingerprint(current))

    def test_controller_uses_native_decision_and_existing_durable_claim(self):
        class Connected:
            def __enter__(self):
                return self.desk

            def __exit__(self, *_args):
                pass

            def __init__(self, desk):
                self.desk = desk

        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            try:
                store.arm(THREAD, 1)
                self.desk.snapshot = Mock(return_value=state())
                self.desk.resume = Mock(return_value=NEXT)
                quota = {'rateLimits': {'limitId': 'codex', 'primary': {
                    'usedPercent': 0, 'resetsAt': 3000, 'windowDurationMins': 300}}}
                controller = Controller(THREAD, store, lambda: Connected(self.desk),
                                        lambda: quota, clock=lambda: 1000)
                self.assertTrue(controller.step())
                self.assertEqual(store.count(THREAD), 0)
                controller.clock = lambda: 1015
                self.assertTrue(controller.step())
                self.assertEqual(store.attempt(THREAD, TURN)['resumed_turn'], NEXT)
                self.assertEqual(store.count(THREAD), 1)
                self.assertTrue(controller.step())
                self.desk.resume.assert_called_once()
            finally:
                store.close()

    @patch('codex_resume.app_tools.check_version', return_value={'version': 'test'})
    @patch('codex_resume.app_tools.continuation_message', return_value=CONTINUATIONS[0])
    def test_dispatch_claim_is_checked_and_receipt_matches_exact_prompt(self, _message, _version):
        self.desk.owner_pid = 10
        self.desk.app_info = {'version': 'test'}
        self.desk._verify_owner = Mock(return_value=10)
        self.desk.snapshot = Mock(return_value=state())
        self.desk._tool = Mock(return_value={'threadId': THREAD})
        for message in CONTINUATIONS:
            _message.return_value = message
            self.desk._read_thread = Mock(return_value=(
                {'id': THREAD}, {'id': NEXT, 'items': [{
                    'type': 'functionCallOutput', 'name': 'send_message_to_thread',
                    'output': {'text': '<input>' + message + '</input>', 'truncated': False}}]}))
            self.desk._tool.reset_mock()
            result = self.desk.resume(THREAD, self.desk.fingerprint(state()), 'claim-1',
                                      dispatch_guard=lambda: True)
            self.assertEqual(result, NEXT)
            self.desk._tool.assert_called_once_with('send_message_to_thread', THREAD,
                                                    {'threadId': THREAD, 'prompt': message},
                                                    call_id='claim-1')
        self.assertEqual(_message.call_count, 2)
        self.desk._tool.reset_mock()
        with self.assertRaises(AppError):
            self.desk.resume(THREAD, 'wrong fingerprint', 'claim-2')
        self.desk._tool.assert_not_called()
        with self.assertRaises(AppError):
            self.desk.resume(THREAD, self.desk.fingerprint(state()), 'claim-3',
                             dispatch_guard=lambda: False)
        self.desk._tool.assert_not_called()
        self.assertEqual(_message.call_count, 2)

    def test_random_prompt_pool_contains_only_the_two_requested_messages(self):
        from codex_resume.app import continuation_message
        expected = ('继续，并且不要重复已完成步骤',
                    'come on!please!And do not repeat completed steps')
        self.assertEqual(CONTINUATIONS, expected)
        with patch('codex_resume.app.random.choice', side_effect=expected) as choose:
            self.assertEqual((continuation_message(), continuation_message()), expected)
        self.assertTrue(all(call.args == (expected,) for call in choose.call_args_list))

    @patch('codex_resume.app_tools.check_version', side_effect=AppError('updated'))
    def test_installation_change_before_send_releases_to_recheck(self, _version):
        self.desk.owner_pid = 10
        self.desk._verify_owner = Mock(return_value=10)
        self.desk._tool = Mock()
        with self.assertRaises(AppUpdatedBeforeDispatch):
            self.desk.resume(THREAD, 'fingerprint', 'claim-4')
        self.desk._tool.assert_not_called()

    @patch('codex_resume.app_tools.available', return_value=True)
    @patch('codex_resume.app_tools.os.listdir', return_value=['codex-app-tools-test'])
    @patch('codex_resume.app_tools.WindowsPipe')
    @patch('codex_resume.app_tools.check_version')
    def test_read_only_connection_skips_version_probe_and_cannot_send(self, version, _pipe, _names, _available):
        self.desk.read_only = True
        self.desk._verify_owner = Mock(return_value=10)
        self.desk._request = Mock(return_value={'tools': [
            {'namespace': 'codex_app', 'name': name}
            for name in ('read_thread', 'send_message_to_thread')]})
        self.desk._tool = Mock()
        with self.desk:
            with self.assertRaisesRegex(AppError, '只读'):
                self.desk.resume(THREAD, 'fingerprint', 'claim-read-only')
        version.assert_not_called()
        self.desk._tool.assert_not_called()

    def test_unloaded_enrolled_chat_is_loaded_without_sending_and_respects_cancel(self):
        self.desk._read_thread = Mock(return_value=(
            {'status': {'type': 'notLoaded'}}, {'id': TURN, 'status': 'failed'}))
        self.desk._tool = Mock(return_value={})
        with self.assertRaises(ThreadUnavailable):
            self.desk.snapshot(THREAD)
        self.desk.load_selected(THREAD, lambda: False)
        self.desk._tool.assert_not_called()
        self.desk.load_selected(THREAD, lambda: True)
        self.desk._tool.assert_called_once_with('navigate_to_codex_page', THREAD, {'threadId': THREAD})
        self.desk._tool.reset_mock()
        self.desk._structured_failure.return_value = None
        self.desk.load_selected(THREAD, lambda: True)
        self.desk._tool.assert_not_called()

    @patch('codex_resume.tasks.app_tools_available', return_value=True)
    @patch('codex_resume.tasks.live_assessment', return_value=None)
    @patch('codex_resume.tasks.open_selected_thread', return_value=False)
    @patch('codex_resume.tasks.ReadOnlyServer')
    def test_unloaded_chat_does_not_report_a_missing_app_channel(self, server, _open, _live, _available):
        from codex_resume.tasks import inspect_task
        saved = {'id': THREAD, 'ephemeral': False, 'turns': [{'id': TURN, 'status': 'inProgress'}]}
        server.return_value.__enter__.return_value.query.side_effect = [
            {'data': [], 'nextCursor': None}, {'thread': saved}, {'thread': saved}]
        result = inspect_task(self.home, Path('/app'), THREAD)
        self.assertTrue(result['canMonitor'])
        self.assertEqual(result['connection'], 'waiting')
        self.assertNotIn('通道不可用', result['reason'])

    def test_healthy_unloaded_work_does_not_navigate_to_read_quota(self):
        self.desk._read_thread = Mock(return_value=(
            {'status': {'type': 'notLoaded'}}, {'id': TURN, 'status': 'inProgress'}))
        self.desk._tool = Mock()
        self.assertIsNone(self.desk.load_selected(THREAD, lambda: True))
        self.desk._tool.assert_not_called()


if __name__ == '__main__':
    unittest.main()
