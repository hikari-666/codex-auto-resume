"""Degraded send-path regressions; never contacts the real App or account."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from codex_resume.persisted import PersistedDesktop, queue_continuation
from codex_resume.policy import decide, fingerprint

THREAD = '11111111-1111-4111-8111-111111111111'


def stored(turn_status='failed', error='usageLimitExceeded', ephemeral=False):
    turn = {'id': 'turn-1', 'status': turn_status}
    if error:
        turn['error'] = {'codexErrorInfo': error}
    return {'id': THREAD, 'ephemeral': ephemeral, 'cwd': 'C:/work', 'turns': [turn]}


def desktop():
    return PersistedDesktop(Path('/home'), Path('/app'), system='windows')


class SnapshotTests(unittest.TestCase):
    def test_persisted_turn_id_is_exposed_under_the_live_field_name(self):
        with patch('codex_resume.persisted.ReadOnlyServer'), \
                patch('codex_resume.persisted.read_stored_thread', return_value=stored()):
            state = desktop().snapshot(THREAD)
        self.assertEqual(state['turns'][-1]['turnId'], 'turn-1')
        self.assertEqual(decide(state).action, 'resume')

    def test_ephemeral_thread_stays_unsupported(self):
        with patch('codex_resume.persisted.ReadOnlyServer'), \
                patch('codex_resume.persisted.read_stored_thread', return_value=stored(ephemeral=None)):
            state = desktop().snapshot(THREAD)
        self.assertEqual(decide(state).task_state, 'unsupported')

    def test_finished_turn_never_authorises_a_send(self):
        with patch('codex_resume.persisted.ReadOnlyServer'), \
                patch('codex_resume.persisted.read_stored_thread',
                      return_value=stored('completed', None)):
            state = desktop().snapshot(THREAD)
        self.assertEqual(decide(state).action, 'stop')

    def test_unknown_turn_shape_stays_closed(self):
        with patch('codex_resume.persisted.ReadOnlyServer'), \
                patch('codex_resume.persisted.read_stored_thread',
                      return_value={'id': THREAD, 'ephemeral': False, 'turns': None}):
            state = desktop().snapshot(THREAD)
        self.assertEqual(decide(state).action, 'stop')


class ResumeTests(unittest.TestCase):
    def test_changed_task_aborts_before_queueing(self):
        with patch('codex_resume.persisted.ReadOnlyServer'), \
                patch('codex_resume.persisted.read_stored_thread', return_value=stored()), \
                patch('codex_resume.persisted.queue_continuation') as queue:
            with self.assertRaises(Exception):
                desktop().resume(THREAD, 'stale-baseline', 'msg')
        queue.assert_not_called()

    def test_cancelled_dispatch_never_queues(self):
        with patch('codex_resume.persisted.ReadOnlyServer'), \
                patch('codex_resume.persisted.read_stored_thread', return_value=stored()), \
                patch('codex_resume.persisted.queue_continuation') as queue:
            baseline = fingerprint(desktop().snapshot(THREAD))
            with self.assertRaises(Exception):
                desktop().resume(THREAD, baseline, 'msg', dispatch_guard=lambda: False)
        queue.assert_not_called()

    def test_matching_baseline_queues_once_and_returns_an_intent_marker(self):
        with patch('codex_resume.persisted.ReadOnlyServer'), \
                patch('codex_resume.persisted.read_stored_thread', return_value=stored()), \
                patch('codex_resume.persisted.queue_continuation') as queue:
            baseline = fingerprint(desktop().snapshot(THREAD))
            marker = desktop().resume(THREAD, baseline, 'msg')
        self.assertEqual(queue.call_count, 1)
        self.assertTrue(marker.startswith('queued:'))
        self.assertIn(THREAD[:8], marker)


class QueueCommandTests(unittest.TestCase):
    def test_queue_invocation_targets_the_exact_thread(self):
        done = SimpleNamespace(returncode=0, stdout='', stderr='')
        with patch('codex_resume.persisted.subprocess.run', return_value=done) as run, \
                patch('codex_resume.persisted.codex_binary', return_value=Path('C:/app/codex.exe')):
            queue_continuation(Path('C:/app'), Path('/home'), THREAD, 'hello', cwd='C:/work')
        command = run.call_args.args[0]
        self.assertEqual(command[1:3], ['queue', '--thread'])
        self.assertEqual(command[3], THREAD)
        self.assertIn('--resume', command)
        self.assertEqual(command[command.index('-C') + 1], 'C:/work')

    def test_queue_failure_surfaces_the_tool_error(self):
        done = SimpleNamespace(returncode=1, stdout='', stderr='no rollout found')
        with patch('codex_resume.persisted.subprocess.run', return_value=done), \
                patch('codex_resume.persisted.codex_binary', return_value=Path('C:/app/codex.exe')):
            with self.assertRaisesRegex(Exception, 'no rollout found'):
                queue_continuation(Path('C:/app'), Path('/home'), THREAD, 'hello')


if __name__ == '__main__':
    unittest.main()
