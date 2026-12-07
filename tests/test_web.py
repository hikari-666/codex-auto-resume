"""HTTP boundary tests use a fake backend, never a real account or business task."""
import http.client
from email.message import Message
import io
import json
import socket
import subprocess
import time
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from codex_resume.web import APIError, Backend, CompanionServer, Handler, serve
from codex_resume.api_probe import diagnose_in_process

THREAD = '11111111-1111-4111-8111-111111111111'


class FakeBackend:
    def __init__(self):
        self.calls = []
    def watches(self): return []
    def threads(self): return [{'id': THREAD, 'title': '<script>not markup</script>'}]
    def quota(self): return {'ready': False}
    def check(self, value):
        self.calls.append(('check', value))
        return {'threadId': value, 'decision': 'stop'}
    def mutate(self, action, data):
        self.calls.append((action, data))
        return {'ok': True}


class NativeDiagnosticTests(unittest.TestCase):
    @patch('codex_resume.api_probe.AppToolsDesktop')
    @patch('codex_resume.api_probe.windows_pipe_present', return_value=False)
    @patch('codex_resume.api_probe.app_tools_available', return_value=True)
    @patch('codex_resume.api_probe.cached_version', return_value={'version': 'test'})
    def test_console_recognizes_native_bridge_without_certifying_a_task(self, _version, _available, _old, native):
        backend = MagicMock()
        backend._read_only.return_value.__enter__.return_value.query.return_value = {
            'rateLimits': {'limitId': 'codex', 'primary': {
                'usedPercent': 0, 'resetsAt': 3000, 'windowDurationMins': 300}}}
        result = diagnose_in_process(Path('/app'), Path('/home'), backend)
        self.assertEqual((result['ipc'], result['quotaRead']), ('app_tools', 'ok'))
        self.assertFalse(result['autoResumeAllowed'])
        native.assert_called_once_with(Path('/home'), Path('/app'), read_only=True)


class NativeCheckTests(unittest.TestCase):
    @patch('codex_resume.web.windows_pipe_present', return_value=False)
    @patch('codex_resume.web.app_tools_available', return_value=True)
    @patch('codex_resume.tasks.live_assessment')
    def test_native_check_does_not_wait_for_the_list_reader(self, live, _available, _legacy):
        backend = Backend(SimpleNamespace(home=Path('/home'), app=Path('/app'), state_dir=Path('/state')))
        backend.use_in_process = True
        live.return_value = {'threadId': THREAD, 'source': 'live', 'canMonitor': False,
                             'taskState': 'archived', 'decision': 'stop'}
        with patch.object(backend, '_read_only', side_effect=AssertionError('list reader used')), \
                patch.object(backend, 'command') as command:
            result = backend.check(THREAD)
        self.assertFalse(result['canMonitor'])
        self.assertEqual(result['taskState'], 'archived')
        live.assert_called_once_with(Path('/home'), Path('/app'), THREAD)
        command.assert_not_called()

    @patch('codex_resume.web.windows_pipe_present', return_value=False)
    @patch('codex_resume.web.app_tools_available', return_value=True)
    @patch('codex_resume.tasks.live_assessment', return_value=None)
    @patch('codex_resume.tasks.inspect_task')
    def test_unloaded_native_chat_keeps_the_history_fallback(self, inspect, _live, _available, _legacy):
        backend = Backend(SimpleNamespace(home=Path('/home'), app=Path('/app'), state_dir=Path('/state')))
        backend.use_in_process = True
        inspect.return_value = {'threadId': THREAD, 'source': 'history', 'canMonitor': False}
        with patch.object(backend, '_read_only') as reader:
            result = backend.check(THREAD)
        self.assertFalse(result['canMonitor'])
        self.assertEqual(result['source'], 'history')
        inspect.assert_called_once_with(Path('/home'), Path('/app'), THREAD,
            list_timeout=55, server=reader.return_value.__enter__.return_value, allow_navigation=False)

    @patch('codex_resume.web.list_conversations')
    def test_only_display_listing_uses_indexed_metadata_and_can_fall_back(self, conversations):
        backend = Backend(SimpleNamespace(home=Path('/home'), app=Path('/app'), state_dir=Path('/state')))
        backend.use_in_process = True
        conversations.return_value = []
        with patch.object(backend, '_read_only') as reader:
            self.assertEqual(backend._list_threads(), [])
        conversations.assert_called_once_with(reader.return_value.__enter__.return_value,
                                              timeout=55, index_only=True)
        conversations.side_effect = RuntimeError('index option unsupported')
        with patch.object(backend, '_read_only'), patch.object(backend, 'command', return_value=[]) as command:
            self.assertEqual(backend._list_threads(), [])
        command.assert_called_once_with('list')

    def test_indexed_discovery_preserves_pagination_and_archive_filters(self):
        from codex_resume.tasks import list_conversations
        reader = MagicMock()
        reader.query.side_effect = [
            {'data': [{'id': 'a'}], 'nextCursor': 'next'},
            {'data': [{'id': 'b'}], 'nextCursor': None},
            {'data': [{'id': 'c'}], 'nextCursor': None}]
        rows = list_conversations(reader, index_only=True)
        self.assertEqual([(r['id'], r['archived']) for r in rows],
                         [('a', False), ('b', False), ('c', True)])
        params = [call.args[1] for call in reader.query.call_args_list]
        self.assertTrue(all(p['useStateDbOnly'] is True for p in params))
        self.assertEqual(params[1]['cursor'], 'next')


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backend = FakeBackend()
        cls.server = CompanionServer(('127.0.0.1', 0), cls.backend, token='test-credential')
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.worker.join()
    def setUp(self): self.backend.calls.clear()
    def request(self, method, path, body=None, headers=None, auth=True):
        c = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        h = {'X-Resume-Token':'test-credential'} if auth else {}
        if headers: h.update(headers)
        c.request(method, path, body=body, headers=h)
        response = c.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        c.close()
        return result
    def test_static_shell_has_no_secret_and_does_not_read_tasks(self):
        status, headers, body = self.request('GET', '/', auth=False)
        self.assertEqual(status, 200)
        self.assertNotIn(b'test-credential', body)
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(headers['Cache-Control'], 'no-cache')  # assets revalidate; bodies still use no-store
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
    def test_all_private_gets_require_authentication(self):
        for path in ['/api/health','/api/watches','/api/threads','/api/quota','/api/check?threadId='+THREAD]:
            self.assertEqual(self.request('GET',path,auth=False)[0],401)
        self.assertEqual(self.backend.calls, [])
    def test_authenticated_health_check_never_reads_the_backend(self):
        with patch.object(self.backend, 'watches', side_effect=AssertionError('ledger read')), \
                patch.object(self.backend, 'quota', side_effect=AssertionError('quota read')):
            status, headers, body = self.request('GET', '/api/health')
        self.assertEqual(status, 200)
        self.assertEqual(body, b'{"service": "codex-auto-resume"}')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(self.request('GET', '/api/health', headers={'X-Resume-Token': 'old'})[0], 401)
        self.assertEqual(self.request('GET', '/api/health', headers={'Origin': 'https://other.example'})[0], 403)
    def test_bad_token_and_cross_site_requests_never_mutate(self):
        for headers, expected in [({'X-Resume-Token':'wrong'},401),
                                  ({'Origin':'https://other.example'},403),
                                  ({'Host':'attacker.example'},403),
                                  ({'Sec-Fetch-Site':'cross-site'},403)]:
            headers['Content-Type']='application/json'
            self.assertEqual(self.request('POST','/api/start',json.dumps({'threadId':THREAD}),headers)[0],expected)
        self.assertEqual(self.backend.calls, [])
    def test_same_origin_json_post(self):
        body={'threadId':THREAD,'confirmed':True,'maxResumes':1}
        code, _, _ = self.request('POST','/api/start',json.dumps(body),{'Content-Type':'application/json','Origin':self.server.origin})
        self.assertEqual(code,200)
        self.assertEqual(self.backend.calls,[('start',body)])
    def test_get_cannot_start_and_unknown_paths_do_not_escape_static_root(self):
        for path in ['/api/start','/../web.py','/%2e%2e/web.py','/app.js?secret=123']:
            self.assertEqual(self.request('GET',path)[0],404)
        self.assertEqual(self.backend.calls, [])
    def test_check_requires_exactly_one_id(self):
        for path in ['/api/check','/api/check?threadId='+THREAD+'&threadId='+THREAD]:
            self.assertEqual(self.request('GET',path)[0],400)
        self.assertEqual(self.request('GET','/api/check?threadId='+THREAD)[0],200)
    def test_malformed_large_and_non_json_requests_rejected(self):
        for body, headers, expected in [('{}', {'Content-Type':'text/plain'},415),
                                        ('{', {'Content-Type':'application/json'},400),
                                        ('x'*2049, {'Content-Type':'application/json'},413)]:
            self.assertEqual(self.request('POST','/api/start',body,headers)[0],expected)
        self.assertEqual(self.backend.calls, [])
    def test_no_cors_or_reflected_private_error(self):
        with patch.object(self.backend,'quota',side_effect=Exception('private auth dump')):
            code, headers, body=self.request('GET','/api/quota')
        self.assertEqual(code,500)
        self.assertNotIn(b'private auth dump',body)
        self.assertNotIn('Access-Control-Allow-Origin',headers)
    def test_assets_are_served(self):
        for path in ['/app.js','/style.css','/icon.svg']:
            code, _, body=self.request('GET',path,auth=False)
            self.assertEqual(code,200)


class RejectedBodyTests(unittest.TestCase):
    def handler(self, length, body=b'', content_type='application/json'):
        handler = object.__new__(Handler)
        handler.path = '/api/start'
        handler.headers = Message()
        for name, value in (('Host', '127.0.0.1:1234'), ('X-Resume-Token', 'fixture'),
                            ('Content-Type', content_type), ('Content-Length', str(length))):
            handler.headers[name] = value
        handler.server = SimpleNamespace(authority='127.0.0.1:1234', origin='http://127.0.0.1:1234',
                                         token='fixture', backend=unittest.mock.Mock())
        handler.connection = unittest.mock.Mock()
        handler.connection.gettimeout.return_value = 10
        handler.rfile = io.BytesIO(body)
        handler.send = unittest.mock.Mock()
        return handler

    def test_small_rejected_bodies_are_consumed_without_accepting_oversize_requests(self):
        for body, content_type, status in ((b'{}', 'text/plain', 415),
                                           (b'x' * 2049, 'application/json', 413)):
            with self.subTest(status=status):
                handler = self.handler(len(body), body, content_type)
                handler.do_POST()
                self.assertEqual(handler.rfile.tell(), len(body))
                self.assertEqual(handler.send.call_args.args[0], status)
                handler.server.backend.mutate.assert_not_called()
                handler.connection.settimeout.assert_called_with(10)

    def test_drain_is_skipped_for_unbounded_or_ambiguous_framing(self):
        for length, extra in ((65537, None), ('9' * 1000, None), ('invalid', None),
                               (2, ('Content-Length', '2')), (2, ('Transfer-Encoding', 'chunked'))):
            handler = self.handler(length, b'{}')
            if extra:
                handler.headers[extra[0]] = extra[1]
            handler.discard_rejected_body()
            self.assertEqual(handler.rfile.tell(), 0)
            handler.connection.settimeout.assert_not_called()

    def test_drain_deadline_is_total_even_if_a_slow_client_keeps_sending(self):
        handler = self.handler(4)
        handler.rfile = unittest.mock.Mock()
        handler.rfile.read1.return_value = b'x'
        with patch('codex_resume.web.time.monotonic', side_effect=[100, 100.05, 100.21]):
            handler.discard_rejected_body()
        handler.rfile.read1.assert_called_once_with(4)
        self.assertLessEqual(handler.connection.settimeout.call_args_list[0].args[0], 0.2)
        handler.connection.settimeout.assert_called_with(10)

    def test_rejected_body_timeout_still_sends_error_and_restores_socket_timeout(self):
        handler = self.handler(2, content_type='text/plain')
        handler.rfile = unittest.mock.Mock()
        handler.rfile.read1.side_effect = socket.timeout()
        handler.do_POST()
        self.assertEqual(handler.send.call_args.args[0], 415)
        handler.connection.settimeout.assert_called_with(10)
        handler.server.backend.mutate.assert_not_called()

    def test_already_consumed_invalid_json_is_not_drained_twice(self):
        handler = self.handler(1, b'{')
        with patch.object(handler, 'discard_rejected_body') as discard:
            handler.do_POST()
        discard.assert_not_called()
        self.assertEqual(handler.rfile.tell(), 1)
        self.assertEqual(handler.send.call_args.args[0], 400)
        handler.server.backend.mutate.assert_not_called()


class BackendTests(unittest.TestCase):
    # Keep engine access mocked; the fast in-process path is production-only.
    use_in_process = False
    def setUp(self):
        self.backend=Backend(SimpleNamespace(home=Path('/tmp/home'),app=Path('/tmp/app'),state_dir=Path('/tmp/state')))
    def test_thread_list_cache_expires_after_its_ttl(self):
        ttl = self.backend.THREADS_TTL
        clock = [100.0]
        calls = []
        def query(name):
            calls.append(name)
            clock[0] += 10  # The query itself may be slow.
            return [{'id': THREAD, 'name': 'query-' + str(len(calls))}]
        with patch('codex_resume.web.time.monotonic', side_effect=lambda: clock[0]), \
             patch.object(self.backend, 'command', side_effect=query):
            first = self.backend.threads()
            clock[0] = 100.0 + 10 + ttl - 0.1
            self.assertEqual(self.backend.threads(), first)
            self.assertEqual(calls, ['list'])
            clock[0] = 100.0 + 10 + ttl
            second = self.backend.threads()
            self.assertEqual(second[0]['title'], 'query-2')
            self.assertEqual(calls, ['list', 'list'])

    def test_empty_thread_list_is_a_valid_cached_result(self):
        with patch.object(self.backend, 'command', return_value=[]) as command:
            self.assertEqual(self.backend.threads(), [])
            self.assertEqual(self.backend.threads(), [])
            command.assert_called_once_with('list')
    def test_concurrent_thread_list_requests_share_one_successful_query(self):
        entered = threading.Event()
        release = threading.Event()
        second_started = threading.Event()
        second_query = threading.Event()
        results, failures = [], []
        def query(name):
            if command.call_count > 1:
                second_query.set()
            entered.set()
            if not release.wait(2):
                raise RuntimeError('test query was not released')
            return [{'id': THREAD, 'name': 'shared'}]
        def request(started=None):
            if started:
                started.set()
            try:
                results.append(self.backend.threads())
            except Exception as error:
                failures.append(error)
        with patch.object(self.backend, 'command', side_effect=query) as command:
            first = threading.Thread(target=request)
            second = threading.Thread(target=request, args=(second_started,))
            first.start()
            try:
                self.assertTrue(entered.wait(1))
                second.start()
                self.assertTrue(second_started.wait(1))
                self.assertFalse(second_query.wait(.05))
            finally:
                release.set()
                first.join(2)
                if second.ident is not None:
                    second.join(2)
            self.assertFalse(first.is_alive())
            self.assertFalse(second.is_alive())
            self.assertEqual(failures, [])
            self.assertEqual(len(results), 2)
            self.assertEqual(results[0], results[1])
            command.assert_called_once_with('list')
    def test_failed_thread_list_refresh_is_not_cached_or_reported_as_fresh(self):
        clock = [100.0]
        rows = [{'id': THREAD, 'name': 'first'}]
        with patch('codex_resume.web.time.monotonic', side_effect=lambda: clock[0]), \
             patch.object(self.backend, 'command', side_effect=[APIError('initial failure'), rows,
                                                               APIError('refresh failure'), []]) as command:
            with self.assertRaisesRegex(APIError, 'initial failure'):
                self.backend.threads()
            self.assertEqual(self.backend.threads()[0]['title'], 'first')
            clock[0] = 100.0 + self.backend.THREADS_TTL
            with self.assertRaisesRegex(APIError, 'refresh failure'):
                self.backend.threads()
            self.assertEqual(self.backend.threads(), [])
            self.assertEqual(command.call_count, 4)
    def test_thread_list_cache_does_not_cache_checks_or_monitoring_operations(self):
        with patch.object(self.backend, 'command', return_value=[]) as command:
            self.backend.threads()
            for _ in range(2):
                self.backend.check(THREAD)
                self.backend.watches()
                self.backend.mutate('stop', {'threadId': THREAD})
                self.backend.mutate('start', {'threadId': THREAD, 'confirmed': True})
            self.backend.threads()
            names = [call.args[0] for call in command.call_args_list]
            self.assertEqual(names.count('list'), 1)
            for name in ('check', 'status', 'stop', 'start'):
                self.assertEqual(names.count(name), 2)
    def test_start_requires_confirmation_uuid_budget_and_only_supported_fields(self):
        good={'threadId':THREAD,'confirmed':True,'maxResumes':1}
        cases=[{}, [], dict(good,confirmed=False),dict(good,threadId='; rm file'),
               dict(good,maxResumes=True),dict(good,maxResumes=0),dict(good,maxResumes=101),
               dict(good,maxResumes='3'),dict(good,prompt='run anything'),dict(good,limitId='--arg')]
        with patch.object(self.backend,'command') as command:
            for body in cases:
                with self.subTest(body=body), self.assertRaises(APIError): self.backend.mutate('start',body)
            command.assert_not_called()
    def test_start_calls_guarded_cli_and_does_not_expose_arbitrary_prompt(self):
        with patch.object(self.backend,'command',return_value={'status':'starting'}) as command:
            self.backend.mutate('start',{'threadId':THREAD,'confirmed':True,'limitId':'codex'})
            command.assert_called_once_with('start',THREAD,'--max-resumes','1','--limit-id','codex')
    def test_concurrent_start_refused_and_stop_runs_after_pending_start(self):
        self.backend.mutation_lock.acquire()
        entered = threading.Event()
        done = threading.Event()
        def stop():
            entered.set()
            self.backend.mutate('stop', {'threadId': THREAD})
            done.set()
        with patch.object(self.backend, 'command') as command:
            try:
                with self.assertRaises(APIError): self.backend.mutate('start', {'threadId': THREAD, 'confirmed': True})
                worker = threading.Thread(target=stop)
                worker.start()
                self.assertTrue(entered.wait(1))
                self.assertFalse(done.wait(.05))
                command.assert_not_called()
            finally:
                self.backend.mutation_lock.release()
            worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertTrue(done.is_set())
            command.assert_called_once_with('stop', THREAD)
    def test_quota_cached_without_exposing_credits(self):
        raw={'app':{'version':'test'},'ipc':'connected','ready':True,'reason':'ok',
             'rateLimits':{'primary':{'usedPercent':10},'credits':{'balance':'secret'}}}
        with patch.object(self.backend,'command',return_value=raw) as command:
            first=self.backend.quota(); second=self.backend.quota()
            self.assertEqual(first,second); self.assertEqual(command.call_count,1)
            self.assertNotIn('credits',first)
            self.assertEqual(first['quotaRead'], 'unknown')
            self.assertEqual(first['quotaReason'], 'ok')
            self.assertEqual(first['ipcReason'], '')
    def test_quota_exposes_desktop_unavailability_separately_from_available_usage(self):
        raw={'app':{'version':'test','cliVersion':'cli-test'},'ipc':'unavailable',
             'quotaRead':'ok','ready':True,'reason':'usage available',
             'quotaReason':'usage available','ipcReason':'desktop transport missing',
             'rateLimits':{'primary':{'usedPercent':10},'credits':{'balance':'private'}}}
        with patch.object(self.backend,'command',return_value=raw):
            value=self.backend.quota()
        self.assertTrue(value['ready'])
        self.assertEqual(value['quotaRead'], 'ok')
        self.assertEqual(value['quotaReason'], 'usage available')
        self.assertEqual(value['ipc'], 'unavailable')
        self.assertEqual(value['ipcReason'], 'desktop transport missing')
        self.assertNotIn('credits',value)

    def test_quota_display_normalizes_five_hour_and_weekly_by_duration(self):
        five = {'usedPercent': 22, 'windowDurationMins': 300, 'resetsAt': 2000}
        week = {'usedPercent': 77, 'windowDurationMins': 10080, 'resetsAt': 9000}
        raw = {'app': {'version': 'test'}, 'ipc': 'connected', 'ready': True, 'reason': 'ok',
               'rateLimits': {'primary': week, 'secondary': five}}
        with patch.object(self.backend, 'command', return_value=raw):
            result = self.backend.quota()
        self.assertEqual(result['primary'], five)
        self.assertEqual(result['secondary'], week)

    def test_command_timeout_no_retry(self):
        import subprocess
        with patch('codex_resume.web.subprocess.run',side_effect=subprocess.TimeoutExpired('test',65)) as run:
            with self.assertRaises(APIError): self.backend.command('start',THREAD)
            self.assertEqual(run.call_count,1)
    def test_serve_always_binds_loopback(self):
        args=SimpleNamespace(port=0,home=Path('/tmp/home'),app=Path('/tmp/app'),state_dir=Path('/tmp/state'))
        with patch('codex_resume.web.CompanionServer') as companion, patch('builtins.print') as output:
            server=companion.return_value.__enter__.return_value
            server.origin='http://127.0.0.1:1234'
            server.token='test-token'
            server.serve_forever.side_effect=KeyboardInterrupt
            serve(args)
        self.assertEqual(companion.call_args.args[0],('127.0.0.1',0))
        output.assert_any_call('连接凭据：test-token', flush=True)
        output.assert_any_call('Resume-Token: test-token', flush=True)


class LazyEngineTests(unittest.TestCase):
    # Keep engine access mocked; the fast in-process path is production-only.
    use_in_process = False
    """The console reaches watches and stop before any engine is resolved."""

    def backend(self, app=None):
        return Backend(SimpleNamespace(home=Path('/tmp/home'), app=app, state_dir=Path('/tmp/state')))

    def argv(self, backend, *parts):
        completed = subprocess.CompletedProcess(parts, 0, stdout='{}', stderr='')
        with patch('codex_resume.web.subprocess.run', return_value=completed) as run:
            backend.command(*parts)
        return run.call_args.args[0]

    def test_status_and_stop_never_pass_an_engine(self):
        backend = self.backend(Path('/explicit/codex.exe'))
        status = self.argv(backend, 'status')
        stop = self.argv(backend, 'stop', THREAD)
        self.assertNotIn('--app', status)
        self.assertNotIn('--app', stop)
        self.assertEqual(status[-1], 'status')
        self.assertEqual(stop[-2:], ['stop', THREAD])

    def test_engine_commands_let_each_cli_call_discover_the_app(self):
        backend = self.backend()
        for parts in [('list',), ('doctor',), ('check', THREAD), ('start', THREAD)]:
            with self.subTest(command=parts[0]):
                self.assertNotIn('--app', self.argv(backend, *parts))

    def test_ambiguous_discovery_only_fails_engine_calls(self):
        backend = self.backend()
        failed = subprocess.CompletedProcess([], 1, stdout='', stderr='检测到多个正在运行的 Codex 引擎')
        with patch('codex_resume.web.subprocess.run', return_value=failed):
            with self.assertRaises(APIError) as raised:
                backend.threads()
        self.assertEqual(raised.exception.status, 409)
        self.assertIn('多个正在运行', str(raised.exception))
        status = self.argv(backend, 'status')
        self.assertNotIn('--app', status)

    def test_explicit_app_skips_discovery(self):
        backend = self.backend(Path('/explicit/codex.exe'))
        argv = self.argv(backend, 'check', THREAD)
        self.assertEqual(argv[argv.index('--app') + 1], str(Path('/explicit/codex.exe')))


class EngineRefreshTests(unittest.TestCase):
    @patch('codex_resume.web.discover_app_path')
    def test_automatic_engine_cache_refreshes_after_app_update(self, discover):
        backend = Backend(SimpleNamespace(home=Path('/home'), app=None, state_dir=Path('/state')))
        discover.side_effect = [Path('/old/codex.exe'), Path('/new/codex.exe')]
        with patch('codex_resume.web.time.monotonic', return_value=100) as clock:
            self.assertEqual(backend._engine(), Path('/old/codex.exe'))
            backend.version_cache = {'version': 'old'}
            clock.return_value = 100 + backend.ENGINE_TTL - 1
            self.assertEqual(backend._engine(), Path('/old/codex.exe'))
            clock.return_value += 1
            self.assertEqual(backend._engine(), Path('/new/codex.exe'))
        self.assertIsNone(backend.version_cache)
        self.assertEqual(discover.call_count, 2)

    @patch('codex_resume.web.ReadOnlyServer')
    def test_engine_change_closes_only_the_old_read_only_reader(self, server):
        backend = Backend(SimpleNamespace(home=Path('/home'), app=None, state_dir=Path('/state')))
        old, new = MagicMock(), MagicMock()
        old.binary, new.binary = '/old/codex.exe', '/new/codex.exe'
        server.side_effect = [old, new]
        with patch.object(backend, '_engine', side_effect=[Path(old.binary), Path(new.binary)]), \
                patch('codex_resume.web.codex_binary', side_effect=lambda p: p):
            with backend._read_only():
                pass
            with backend._read_only():
                pass
        old.__exit__.assert_called_once()
        self.assertIs(backend.reader, new)
        new.__exit__.assert_not_called()

    @patch('codex_resume.web.discover_app_path', side_effect=AssertionError('explicit engine rediscovered'))
    def test_explicit_engine_override_is_preserved(self, _discover):
        path = Path('/explicit/codex.exe')
        backend = Backend(SimpleNamespace(home=Path('/home'), app=path, state_dir=Path('/state')))
        self.assertEqual(backend._engine(), path)


class ServerLimitTests(unittest.TestCase):
    def test_worker_pool_rejects_excess_connections_and_releases_slots(self):
        server=CompanionServer(('127.0.0.1',0),FakeBackend(),token='pool-test')
        # Use one worker to exercise the same bounded admission path without
        # opening dozens of sockets. No account, TLS trust, or network changes.
        server.worker_slots=threading.BoundedSemaphore(1)
        entered=threading.Event();release=threading.Event()
        class SlowHandler:
            def __init__(self,*args): entered.set();release.wait(2)
        server.RequestHandlerClass=SlowHandler
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        first=socket.create_connection(server.server_address,timeout=1)
        try:
            self.assertTrue(entered.wait(1))
            rejected=socket.create_connection(server.server_address,timeout=1)
            try:self.assertEqual(rejected.recv(1),b'')
            finally:rejected.close()
            release.set()
            deadline=time.monotonic()+1
            while time.monotonic()<deadline:
                if server.worker_slots.acquire(blocking=False):
                    server.worker_slots.release();break
                time.sleep(.01)
            else:self.fail('worker slot leaked after request completion')
        finally:
            release.set();first.close();server.shutdown();server.server_close();worker.join()

if __name__=='__main__': unittest.main()
