"""Per-enrollment budgets must retain historical delivery and uncertainty guards."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from codex_resume.__main__ import main, parser
from codex_resume.store import Store

THREAD = '11111111-1111-4111-8111-111111111111'


class EnrollmentBudgetTests(unittest.TestCase):
    def test_reopening_resets_budget_but_not_failed_turn_deduplication(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            try:
                store.arm(THREAD, 1)
                first = store.claim(THREAD, 'failed-1', 'state')
                store.acknowledged(THREAD, 'failed-1', 'resumed-1')
                self.assertEqual(store.count(THREAD), 1)
                self.assertIsNone(store.claim(THREAD, 'failed-2', 'state'))
                store.stop(THREAD)
                store.arm(THREAD, 1)
                self.assertEqual(store.count(THREAD), 0)
                self.assertEqual(store.attempt(THREAD, 'failed-1')['message_id'], first)
                self.assertIsNone(store.claim(THREAD, 'failed-1', 'state'))
                self.assertIsNotNone(store.claim(THREAD, 'failed-2', 'state'))
                self.assertEqual(store.count(THREAD), 1)
            finally:
                store.close()

    def test_old_uncertain_claim_cannot_dispatch_in_a_new_enrollment(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            try:
                store.arm(THREAD, 1)
                message = store.claim(THREAD, 'failed-1', 'state')
                self.assertTrue(store.can_dispatch(THREAD, 'failed-1', message))
                store.stop(THREAD)
                store.arm(THREAD, 1)
                self.assertEqual(store.count(THREAD), 0)
                self.assertTrue(store.uncertain(THREAD))
                self.assertFalse(store.can_dispatch(THREAD, 'failed-1', message))
            finally:
                store.close()

    def test_legacy_migration_preserves_records_and_handles_concurrent_open(self):
        with tempfile.TemporaryDirectory() as folder:
            db = sqlite3.connect(Path(folder) / 'state.sqlite3')
            db.executescript('''
                CREATE TABLE watches (thread_id TEXT PRIMARY KEY, enabled INTEGER NOT NULL,
                  max_resumes INTEGER NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL,
                  pid INTEGER, updated REAL NOT NULL);
                CREATE TABLE attempts (thread_id TEXT NOT NULL, failed_turn TEXT NOT NULL,
                  message_id TEXT NOT NULL, fingerprint TEXT NOT NULL, state TEXT NOT NULL,
                  resumed_turn TEXT, created REAL NOT NULL, PRIMARY KEY(thread_id,failed_turn));
            ''')
            db.execute("INSERT INTO watches VALUES (?,0,3,'stopped','done',NULL,1000)", (THREAD,))
            db.execute("INSERT INTO attempts VALUES (?,'old','message','hash','sent','next',1000)", (THREAD,))
            db.commit(); db.close()
            def open_store(_):
                store = Store(folder)
                try:
                    return store.count(THREAD)
                finally:
                    store.close()
            with ThreadPoolExecutor(max_workers=2) as workers:
                self.assertEqual(list(workers.map(open_store, range(2))), [1, 1])
            store = Store(folder)
            try:
                self.assertEqual(store.attempt(THREAD, 'old')['message_id'], 'message')
                store.arm(THREAD, 1)
                self.assertEqual(store.count(THREAD), 0)
                self.assertIsNone(store.claim(THREAD, 'old', 'hash'))
                self.assertIsNotNone(store.claim(THREAD, 'fresh', 'hash'))
            finally:
                store.close()

    def test_cli_start_and_watcher_default_to_one_resume(self):
        for command in ('start', '_watch'):
            self.assertEqual(parser().parse_args([command, THREAD]).max_resumes, 1)

    @patch('codex_resume.__main__.check_version')
    @patch('codex_resume.__main__.inspect_task', return_value={'canMonitor': True})
    @patch('codex_resume.__main__.output')
    def test_cli_reopening_an_exhausted_previous_budget_starts_at_zero(self, _output, _inspect, _version):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            store.arm(THREAD, 1)
            store.claim(THREAD, 'old', 'hash')
            store.acknowledged(THREAD, 'old', 'next')
            store.stop(THREAD); store.close()
            def launch(*_args, **_kwargs):
                ledger = Store(folder)
                try:
                    self.assertEqual(ledger.count(THREAD), 0)
                    self.assertEqual(ledger.get(THREAD)['max_resumes'], 1)
                    self.assertIsNotNone(ledger.attempt(THREAD, 'old'))
                    ledger.update(THREAD, 'watching', 'simulated child ready')
                finally:
                    ledger.close()
                return Mock(pid=os.getpid(), poll=Mock(return_value=None))
            with patch('codex_resume.__main__.subprocess.Popen', side_effect=launch) as spawn:
                main(['--app', '/fake/codex.exe', '--state-dir', folder, 'start', THREAD])
            spawn.assert_called_once()
