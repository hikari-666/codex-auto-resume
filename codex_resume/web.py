"""Small authenticated companion UI. No shell commands or App RPC exposed over HTTP."""
import contextlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit, parse_qs
import uuid

from .rpc import ReadOnlyServer
from .app_tools import available as app_tools_available
from .runtime import WINDOWS_NO_WINDOW, codex_binary, discover_app_path, windows_pipe_present
from .tasks import list_conversations
from .policy import quota_windows

STATIC = Path(__file__).with_name('static')
ASSETS = {'/': ('index.html', 'text/html; charset=utf-8'),
          '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
          '/style.css': ('style.css', 'text/css; charset=utf-8'),
          '/icon.svg': ('icon.svg', 'image/svg+xml')}


class APIError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def thread_id(value):
    try:
        if not isinstance(value, str):
            raise ValueError()
        return str(uuid.UUID(value))
    except ValueError:
        raise APIError('请选择一个有效的任务 UUID。')


class Backend:
    """Reuse the guarded CLI, never accept arbitrary paths, prompts or commands."""

    # Only these CLI commands read the engine; status and stop never do.
    ENGINE_COMMANDS = ('doctor', 'list', 'check', 'start')
    # Off by default so any caller (including tests) gets the guarded CLI path.
    # `serve()` opts in, which keeps one read-only engine alive for the console.
    use_in_process = False
    PREWARM_INTERVAL = 60
    THREADS_TTL = 70
    ENGINE_TTL = 30

    def __init__(self, args):
        self.args = args
        self.quota_lock = threading.Lock()
        self.threads_lock = threading.Lock()
        self.mutation_lock = threading.Lock()
        self.cached_quota = None
        self.cached_at = 0
        self.cached_threads = None
        self.threads_cached_at = 0
        # One long-lived read-only engine process: spawning a fresh app-server
        # for every list request cost multiple seconds on Windows.
        self.reader_lock = threading.Lock()
        self.reader = None
        self.engine = None
        self.engine_checked_at = 0
        self.version_cache = None
        self.version_cache_at = 0
        self.prewarm_lock = threading.Lock()
        self.prewarm = None

    def _engine(self):
        if self.args.app is not None:
            return self.args.app
        now = time.monotonic()
        if self.engine is None or now - self.engine_checked_at >= self.ENGINE_TTL:
            engine = discover_app_path()
            if engine != self.engine:
                self.version_cache = None
            self.engine = engine
            self.engine_checked_at = now
        return self.engine

    def _drop_reader(self):
        server, self.reader = self.reader, None
        if server is not None:
            try:
                server.__exit__(None, None, None)
            except Exception:
                pass

    @contextlib.contextmanager
    def _read_only(self):
        """Reuse the read-only engine; drop it on any failure so it reboots."""
        with self.reader_lock:
            binary = codex_binary(self._engine())
            if self.reader is not None and self.reader.binary != str(binary):
                self._drop_reader()
            if self.reader is None:
                server = ReadOnlyServer(binary, self.args.home)
                server.__enter__()
                self.reader = server
            try:
                yield self.reader
            except Exception:
                self._drop_reader()
                raise

    def _list_threads(self):
        """Read the full conversation list in-process, falling back to the CLI."""
        if not self.use_in_process:
            return self.command('list')
        try:
            with self._read_only() as server:
                return list_conversations(server, timeout=getattr(self.args, 'list_timeout', 55),
                                          index_only=True)
        except Exception:
            # An unexpected engine or protocol change keeps the guarded, slower
            # CLI path instead of breaking the picker.
            return self.command('list')

    def command(self, *parts):
        cmd = [sys.executable, '-m', 'codex_resume', '--home', str(self.args.home)]
        # Let the CLI rediscover the engine for each operation after App updates.
        if self.args.app is not None and parts[0] in self.ENGINE_COMMANDS:
            cmd += ['--app', str(self.args.app)]
        cmd += ['--state-dir', str(self.args.state_dir), *parts]
        try:
            result = subprocess.run(cmd, cwd=Path(__file__).resolve().parent.parent,
                                    env=dict(os.environ, PYTHONIOENCODING='utf-8'),
                                    capture_output=True, encoding='utf-8', timeout=65,
                                    creationflags=WINDOWS_NO_WINDOW)
        except subprocess.TimeoutExpired:
            # start may already have spawned a watcher. Never retry a mutation here.
            raise APIError('操作超时，结果未确认。请刷新监控记录；不要重复点击开启。', 504)
        if result.returncode:
            message = result.stderr.strip()
            if not message or len(message) > 300 or 'Traceback' in message:
                message = '操作未成功。请检查 App 是否打开、任务是否可读取，以及本机工具日志。'
            raise APIError(message, 409)
        try:
            return json.loads(result.stdout)
        except (ValueError, TypeError):
            raise APIError('本机工具返回了无法识别的结果；请检查监控记录。', 502)

    def watches(self):
        if not self.use_in_process:
            return self.command('status')
        from .runtime import process_exists
        from .store import Store
        try:
            store = Store(self.args.state_dir)
        except Exception:
            return self.command('status')
        try:
            rows = store.all()
            for row in rows:
                row['attempts'] = store.count(row['thread_id'])
                if row.get('pid') and row['enabled']:
                    row['process'] = ('pid_exists_not_identity_verified'
                                      if process_exists(row['pid']) else 'not_running')
            return rows
        finally:
            store.close()

    @staticmethod
    def _rows(rows):
        return [{'id': row['id'], 'title': row.get('name') or (row.get('preview') or '未命名任务')[:120],
                 'cwd': row.get('cwd', ''), 'archived': row.get('archived', False),
                 'updatedAt': row.get('updatedAt')} for row in rows]

    def _refresh_threads(self):
        value = self._rows(self._list_threads())
        self.cached_threads = value
        self.threads_cached_at = time.monotonic()
        return value

    def threads(self):
        # Discovery is display-only; check/start still read fresh task state.
        with self.threads_lock:
            if self.cached_threads is None or time.monotonic() - self.threads_cached_at >= self.THREADS_TTL:
                self._refresh_threads()
            value = self.cached_threads
        self._start_prewarm()
        return value

    def _start_prewarm(self):
        """Keep the picker's list warm so opening it never waits on the engine.

        Only local session files are read here; no account request is made.
        """
        if not self.use_in_process or self.prewarm is not None:
            return
        with self.prewarm_lock:
            if self.prewarm is not None:
                return
            self.prewarm = threading.Thread(target=self._prewarm, name='threads-prewarm', daemon=True)
            self.prewarm.start()

    def _prewarm(self):
        # Read the installation metadata once so the first quota view is cheap.
        try:
            from .api_probe import cached_version
            cached_version(self)
        except Exception:
            pass
        while True:
            time.sleep(self.PREWARM_INTERVAL)
            with self.threads_lock:
                try:
                    self._refresh_threads()
                except Exception:
                    pass

    def _diagnose(self):
        """Same answer as the CLI doctor, without paying two process starts."""
        from .api_probe import diagnose_in_process
        if not self.use_in_process:
            return self.command('doctor')
        try:
            return diagnose_in_process(self._engine(), self.args.home, self)
        except Exception:
            return self.command('doctor')

    def check(self, value):
        target = thread_id(value)
        if not self.use_in_process:
            return self.command('check', target)
        from .tasks import inspect_task, live_assessment
        try:
            app_path = self._engine()
            result = None
            if app_tools_available(self.args.home, app_path) and not windows_pipe_present():
                # Native snapshots already check this UUID's archive and guard state.
                result = live_assessment(self.args.home, app_path, target)
            if result is None:
                with self._read_only() as server:
                    result = inspect_task(self.args.home, app_path, target,
                                          list_timeout=getattr(self.args, 'list_timeout', 55),
                                          server=server, allow_navigation=False)
        except Exception:
            # Any in-process surprise keeps the guarded CLI answer.
            return self.command('check', target)
        return dict(result, note='只读后台检查；没有打开聊天、开启托管或发送消息；发送前仍需实时核验')

    def quota(self):
        with self.quota_lock:
            if self.cached_quota is None or time.monotonic() - self.cached_at >= 45:
                raw = self._diagnose()
                limits = raw.get('rateLimits') or {}
                try:
                    five_hour, weekly = quota_windows(limits)
                except ValueError:
                    five_hour = weekly = None
                self.cached_quota = {'app': raw['app'], 'ipc': raw['ipc'],
                    'ready': raw['ready'], 'reason': raw['reason'],
                    'quotaRead': raw.get('quotaRead', 'unknown'),
                    'quotaReason': raw.get('quotaReason', raw['reason']),
                    'ipcReason': raw.get('ipcReason', ''),
                    'primary': five_hour, 'secondary': weekly,
                    'limitId': limits.get('limitId'), 'checkedAt': time.time()}
                self.cached_at = time.monotonic()
            return self.cached_quota

    def mutate(self, action, data):
        if not isinstance(data, dict):
            raise APIError('请求必须是 JSON 对象。')
        allowed = {'threadId'} if action == 'stop' else {'threadId', 'maxResumes', 'limitId', 'confirmed'}
        if set(data) - allowed:
            raise APIError('请求包含不支持的字段。')
        target = thread_id(data.get('threadId'))
        if action == 'stop':
            # Serialize stop after an in-flight start, so a late arm cannot undo stop.
            # The CLI start has a bounded timeout; do not report cancellation before it finishes.
            with self.mutation_lock:
                return self.command('stop', target)
        if action != 'start':
            raise APIError('不支持的操作。', 404)
        maximum = data.get('maxResumes', 1)
        if type(maximum) is not int or not 1 <= maximum <= 100:
            raise APIError('本次续跑上限应为 1 到 100 的整数。')
        if data.get('confirmed') is not True:
            raise APIError('请先确认只监控所选任务，并了解停止操作的边界。')
        limit = data.get('limitId')
        if limit is not None and (not isinstance(limit, str) or not 1 <= len(limit) <= 100
                                  or limit.startswith('-') or not all(c.isalnum() or c in '_-.' for c in limit)):
            raise APIError('额度桶 ID 格式不正确。')
        if not self.mutation_lock.acquire(blocking=False):
            raise APIError('另一个开启请求仍在处理，请查看监控记录，不要重复提交。', 409)
        try:
            args = ['start', target, '--max-resumes', str(maximum)]
            if limit:
                args += ['--limit-id', limit]
            return self.command(*args)
        finally:
            self.mutation_lock.release()


class CompanionServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    max_workers = 16
    def __init__(self, address, backend, token=None):
        self.backend = backend
        self.token = token or secrets.token_urlsafe(32)
        self.worker_slots = threading.BoundedSemaphore(self.max_workers)
        super().__init__(address, Handler)
        host, port = self.server_address[:2]
        self.authority = f'{host}:{port}'
        self.origin = f'http://{self.authority}'

    def process_request(self, request, client_address):
        # Never queue an unlimited number of sockets/threads. Handshake and HTTP
        # readers consume the same bounded pool; the accept loop never waits.
        if not self.worker_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.worker_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        except OSError:
            self.shutdown_request(request)
        finally:
            self.worker_slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = 'CodexRelay'

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *_args):
        pass  # No URLs, titles, credentials or request bodies in access logs.

    def send(self, status, body, content_type='application/json; charset=utf-8', cache='no-store'):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', cache)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "img-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
                         "frame-ancestors 'none'; form-action 'self'")
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def guard(self, api=False):
        # Exact authority blocks DNS rebinding and proxy Host confusion. No CORS.
        if self.headers.get_all('Host') != [self.server.authority]:
            raise APIError('访问地址不匹配，请使用启动时提供的地址。', 403)
        origin = self.headers.get('Origin')
        if origin is not None and origin != self.server.origin:
            raise APIError('拒绝来自其他网站的请求。', 403)
        if api:
            tokens = self.headers.get_all('X-Resume-Token') or []
            if len(tokens) != 1 or not secrets.compare_digest(tokens[0], self.server.token):
                raise APIError('连接凭据无效或已过期，请重新连接。', 401)
        if self.headers.get('Sec-Fetch-Site') not in (None, 'none', 'same-origin'):
            raise APIError('请直接打开本机控制台。', 403)

    def discard_rejected_body(self):
        # Closing with unread input can reset the socket before Windows clients
        # receive our error. Drain only a small declared body, with a short deadline.
        lengths = self.headers.get_all('Content-Length') or []
        if (len(lengths) != 1 or len(lengths[0]) > 5 or not lengths[0].isascii()
                or not lengths[0].isdigit() or self.headers.get('Transfer-Encoding')):
            return
        length = int(lengths[0])
        if not 0 < length <= 65536:
            return
        previous_timeout = self.connection.gettimeout()
        deadline = time.monotonic() + 0.2
        try:
            remaining = length
            while remaining:
                seconds = deadline - time.monotonic()
                if seconds <= 0:
                    break
                self.connection.settimeout(seconds)
                chunk = self.rfile.read1(min(remaining, 8192))
                if not chunk:
                    break
                remaining -= len(chunk)
        except (OSError, ValueError):
            pass  # The request remains rejected even if its body never arrives.
        finally:
            self.connection.settimeout(previous_timeout)

    def do_GET(self):
        try:
            path = urlsplit(self.path)
            self.guard(path.path.startswith('/api/'))
            if path.path in ASSETS and not path.query:
                filename, content_type = ASSETS[path.path]
                self.send(200, (STATIC / filename).read_bytes(), content_type, cache='no-cache')
                return
            if path.path == '/api/health':
                value = {'service': 'codex-auto-resume'}
            elif path.path == '/api/watches':
                value = self.server.backend.watches()
            elif path.path == '/api/threads':
                value = self.server.backend.threads()
            elif path.path == '/api/quota':
                value = self.server.backend.quota()
            elif path.path == '/api/check':
                params = parse_qs(path.query)
                if set(params) != {'threadId'} or len(params['threadId']) != 1:
                    raise APIError('需要一个明确的任务 UUID。')
                value = self.server.backend.check(params['threadId'][0])
            else:
                raise APIError('没有这个页面或接口。', 404)
            self.send(200, value)
        except APIError as exc:
            self.send(exc.status, {'error': str(exc)})
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass
        except Exception:
            self.send(500, {'error': '本机服务暂时不可用，请检查服务终端。'})

    def do_POST(self):
        body_read = False
        try:
            self.guard(api=True)
            if self.path not in ('/api/start', '/api/stop'):
                raise APIError('不支持的操作。', 404)
            if self.headers.get_content_type() != 'application/json':
                raise APIError('只接受 JSON 请求。', 415)
            lengths = self.headers.get_all('Content-Length') or []
            if len(lengths) != 1 or not lengths[0].isdigit() or self.headers.get('Transfer-Encoding'):
                raise APIError('请求长度不正确。')
            length = int(lengths[0])
            if not 0 < length <= 2048:
                raise APIError('请求体过大或为空。', 413)
            try:
                body = self.rfile.read(length)
                body_read = True
                data = json.loads(body)
            except (ValueError, UnicodeError):
                raise APIError('请求不是有效 JSON。')
            self.send(200, self.server.backend.mutate(self.path.rsplit('/', 1)[1], data))
        except APIError as exc:
            if not body_read:
                self.discard_rejected_body()
            self.send(exc.status, {'error': str(exc)})
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass
        except Exception:
            self.send(500, {'error': '操作结果未确认，请刷新监控记录，不要自动重试。'})


def serve(args):
    backend = Backend(args)
    # The console keeps one read-only engine alive; every request reuses it.
    backend.use_in_process = True
    with CompanionServer(('127.0.0.1', args.port), backend) as server:
        print(f'控制台地址：{server.origin}/', flush=True)
        print(f'连接凭据：{server.token}', flush=True)
        print(f'Resume-Token: {server.token}', flush=True)
        print('仅向你自己的设备提供凭据。服务重启后凭据失效；网页关闭不会停止监控。', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
