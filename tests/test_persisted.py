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


class Engine:
    """Stands in for the persisted thread as the App updates it."""

    def __init__(self, thread=None):
        self.thread = thread or stored()

    def read(self, _server, _thread_id):
        return self.thread

    def stillborn(self):
        """The queued message started a turn that was killed immediately."""
        self.thread = dict(self.thread, turns=[{'id': 'turn-dead', 'status': 'interrupted'}])

    def ready_now(self):
        """Simulate the queued message actually starting a new turn."""
        self.thread = dict(self.thread, turns=[{'id': 'turn-2', 'status': 'inProgress'}])

    def quiet(self):
        pass


def desktop(verify_timeout=1.0):
    # Zero interval keeps the verification loop instant; sleeps are patched out.
    return PersistedDesktop(Path('/home'), Path('/app'), system='windows',
                            verify_timeout=verify_timeout, verify_interval=0.0)


class SnapshotTests(unittest.TestCase):
    def test_persisted_turn_id_is_exposed_under_the_live_field_name(self):
        with patch('codex_resume.persisted.ReadOnlyServer'), \
                patch('codex_resume.persisted.read_stored_thread', return_value=stored()):
            state = desktop().snapshot(THREAD)
        self.assertEqual(state['turns'][-1]['turnId'], 'turn-1')
        self.assertEqual(decide(state).action, 'resume')

    def test_ephemeral_thread_stays_unsupported(self):
        with patch('codex_resume.persisted.ReadOnlyServer'), \
                patch('codex_resume.persisted.read_stored_thread',
                      return_value=stored(ephemeral=None)):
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

    def test_confirmed_new_turn_is_returned_as_the_receipt(self):
        engine = Engine()
        with patch('codex_resume.persisted.ReadOnlyServer'), \
                patch('codex_resume.persisted.read_stored_thread', side_effect=engine.read), \
                patch('codex_resume.persisted.time.sleep'), \
                patch('codex_resume.persisted.queue_continuation',
                      side_effect=lambda *a, **k: engine.ready_now()) as queue:
            baseline = fingerprint(desktop().snapshot(THREAD))
            receipt = desktop().resume(THREAD, baseline, 'msg')
        self.assertEqual(queue.call_count, 1)
        self.assertEqual(receipt, 'turn-2')

    def test_a_turn_that_dies_immediately_is_not_reported_as_delivered(self):
        engine = Engine()
        with patch('codex_resume.persisted.ReadOnlyServer'), \
                patch('codex_resume.persisted.read_stored_thread', side_effect=engine.read), \
                patch('codex_resume.persisted.time.sleep'), \
                patch('codex_resume.persisted.queue_continuation',
                      side_effect=lambda *a, **k: engine.stillborn()):
            baseline = fingerprint(desktop().snapshot(THREAD))
            with self.assertRaisesRegex(Exception, '未生效'):
                desktop().resume(THREAD, baseline, 'msg')

    def test_queue_without_a_new_turn_is_reported_as_unconfirmed(self):
        engine = Engine()
        with patch('codex_resume.persisted.ReadOnlyServer'), \
                patch('codex_resume.persisted.read_stored_thread', side_effect=engine.read), \
                patch('codex_resume.persisted.queue_continuation',
                      side_effect=lambda *a, **k: engine.quiet()) as queue:
            baseline = fingerprint(desktop(verify_timeout=0.0).snapshot(THREAD))
            with self.assertRaisesRegex(Exception, '未观察到新一轮'):
                desktop(verify_timeout=0.0).resume(THREAD, baseline, 'msg')
        self.assertEqual(queue.call_count, 1)


class PersistentReaderTests(unittest.TestCase):
    """A long-running watcher must not start an engine per step."""

    def test_two_snapshots_reuse_one_engine(self):
        engine = Engine()
        with patch('codex_resume.persisted.ReadOnlyServer') as server, \
                patch('codex_resume.persisted.read_stored_thread', side_effect=engine.read):
            watcher = PersistedDesktop(Path('/home'), Path('/app'), system='windows',
                                       persistent=True)
            watcher.snapshot(THREAD)
            watcher.snapshot(THREAD)
            closed_before = server.return_value.__exit__.call_count
            watcher.close()
        self.assertEqual(server.call_count, 1)
        self.assertEqual(closed_before, 0)
        self.assertEqual(server.return_value.__exit__.call_count, 1)

    def test_a_failed_read_drops_the_engine_for_the_next_step(self):
        engine = Engine()
        with patch('codex_resume.persisted.ReadOnlyServer') as server, \
                patch('codex_resume.persisted.read_stored_thread',
                      side_effect=[RuntimeError('engine gone')] + [stored()] * 4):
            watcher = PersistedDesktop(Path('/home'), Path('/app'), system='windows',
                                       persistent=True)
            with self.assertRaises(RuntimeError):
                watcher.snapshot(THREAD)
            self.assertIsNone(watcher.reader)
            watcher.snapshot(THREAD)
        self.assertEqual(server.call_count, 2)

    def test_non_persistent_use_closes_each_time(self):
        with patch('codex_resume.persisted.ReadOnlyServer') as server, \
                patch('codex_resume.persisted.read_stored_thread', return_value=stored()):
            with desktop() as watcher:
                watcher.snapshot(THREAD)
        self.assertEqual(server.call_count, 1)
        self.assertEqual(server.return_value.__exit__.call_count, 1)


class ControllerWiringTests(unittest.TestCase):
    """The watcher must reach the CLI send through the degraded adapter."""

    def setUp(self):
        import tempfile
        from codex_resume.store import Store
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(self.temp.name)
        self.addCleanup(self.store.close)
        self.store.arm(THREAD, 2)
        self.engine = Engine()

    def patches(self, ready=True, send_works=True):
        from contextlib import ExitStack
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch('codex_resume.persisted.ReadOnlyServer'))
        stack.enter_context(patch('codex_resume.persisted.read_stored_thread',
                                  side_effect=self.engine.read))
        stack.enter_context(patch('codex_resume.persisted.time.sleep'))
        action = self.engine.ready_now if send_works else self.engine.quiet
        queue = stack.enter_context(patch('codex_resume.persisted.queue_continuation',
                                          side_effect=lambda *a, **k: action()))
        outcome = (True, None, 'ok') if ready else (False, 2000.0, '额度仍不足')
        stack.enter_context(patch('codex_resume.controller.quota_status', return_value=outcome))
        return queue

    def controller(self):
        from codex_resume.controller import Controller
        return Controller(THREAD, self.store,
                          desktop_factory=lambda: desktop(),
                          quota_reader=lambda: {'rateLimits': {}},
                          clock=lambda: 1000.0)

    def test_ready_quota_dispatches_once_and_records_resumed(self):
        queue = self.patches()
        self.assertTrue(self.controller().step())
        self.assertEqual(queue.call_count, 1)
        self.assertEqual(self.store.get(THREAD)['status'], 'resumed')
        self.assertEqual(self.store.count(THREAD), 1)

    def test_confirmed_turn_is_not_sent_again(self):
        queue = self.patches()
        controller = self.controller()
        controller.step()
        controller.step()
        self.assertEqual(queue.call_count, 1)

    def test_unready_quota_never_dispatches(self):
        queue = self.patches(ready=False)
        self.assertTrue(self.controller().step())
        queue.assert_not_called()
        self.assertEqual(self.store.get(THREAD)['status'], 'waiting_quota')

    def test_unconfirmed_delivery_stops_without_a_retry(self):
        queue = self.patches(send_works=False)
        self.assertFalse(self.controller().step())
        self.assertEqual(queue.call_count, 1)
        self.assertEqual(self.store.get(THREAD)['status'], 'uncertain')


class AppRunningGateTests(unittest.TestCase):
    """A running App kills externally started turns, so refuse before sending."""

    def setUp(self):
        import codex_resume.persisted as persisted
        persisted._EXECUTOR_READY.clear()
        self.addCleanup(persisted._EXECUTOR_READY.clear)

    def test_send_is_refused_while_the_app_holds_the_store(self):
        ready = SimpleNamespace(returncode=0, stdout='{"status":"alreadyRunning"}', stderr='')
        with patch('codex_resume.persisted.subprocess.run', return_value=ready) as run, \
                patch('codex_resume.persisted.codex_binary', return_value=Path('C:/app/codex.exe')), \
                patch('codex_resume.persisted.app_is_running', return_value=True):
            with self.assertRaisesRegex(Exception, '正在运行'):
                queue_continuation(Path('C:/app'), Path('/home'), THREAD, 'hello')
        self.assertEqual(run.call_count, 1)
        self.assertNotIn('queue', run.call_args.args[0])

    def test_send_proceeds_once_the_app_is_closed(self):
        ready = SimpleNamespace(returncode=0, stdout='{"status":"alreadyRunning"}', stderr='')
        with patch('codex_resume.persisted.subprocess.run', return_value=ready) as run, \
                patch('codex_resume.persisted.codex_binary', return_value=Path('C:/app/codex.exe')), \
                patch('codex_resume.persisted.app_is_running', return_value=False):
            queue_continuation(Path('C:/app'), Path('/home'), THREAD, 'hello')
        self.assertEqual(run.call_count, 2)
        self.assertIn('queue', run.call_args.args[0])

    def test_detection_uses_the_real_process_table(self):
        import codex_resume.persisted as persisted
        with patch('codex_resume.persisted._windows_process_table',
                   return_value=[(1, 0, 'ChatGPT.exe')]):
            self.assertTrue(persisted.app_is_running())
        with patch('codex_resume.persisted._windows_process_table',
                   return_value=[(1, 0, 'explorer.exe')]):
            self.assertFalse(persisted.app_is_running())


class ExecutorGateTests(unittest.TestCase):
    """A CLI without a complete package must not be asked to send."""

    def setUp(self):
        import codex_resume.persisted as persisted
        persisted._EXECUTOR_READY.clear()
        self.addCleanup(persisted._EXECUTOR_READY.clear)

    def test_queue_is_refused_before_touching_the_thread(self):
        missing = SimpleNamespace(
            returncode=1, stdout='',
            stderr='Error: this CLI has no complete local package; install a packaged Codex CLI')
        with patch('codex_resume.persisted.subprocess.run', return_value=missing) as run, \
                patch('codex_resume.persisted.codex_binary', return_value=Path('C:/app/codex.exe')):
            with self.assertRaisesRegex(Exception, '没有完整本地包'):
                queue_continuation(Path('C:/app'), Path('/home'), THREAD, 'hello')
        self.assertEqual(run.call_count, 1)
        self.assertNotIn('queue', run.call_args.args[0])

    def test_a_started_daemon_lets_the_queue_command_run(self):
        ready = SimpleNamespace(returncode=0, stdout='', stderr='')
        with patch('codex_resume.persisted.subprocess.run', return_value=ready) as run, \
                patch('codex_resume.persisted.codex_binary', return_value=Path('C:/app/codex.exe')):
            queue_continuation(Path('C:/app'), Path('/home'), THREAD, 'hello')
        self.assertEqual(run.call_count, 2)
        self.assertIn('queue', run.call_args.args[0])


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
