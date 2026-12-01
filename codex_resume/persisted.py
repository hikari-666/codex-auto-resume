"""Degraded send path: persisted thread state plus the official `codex queue` CLI.

Codex App 26.1120 removed the desktop IPC named pipe that the verified send
path depends on, so `Desktop.snapshot()` can no longer observe
live state. This adapter substitutes the persisted thread record and sends with
`codex queue --thread <uuid> --message <text> --resume`.

It deliberately trades away live verification, and callers must opt in:

* `requests`, `queuedFollowUps`, `unconfirmedTurnSubmissions` and
  `threadGoal` are assumed empty/idle instead of observed. A send can
  therefore happen while the App is actually waiting for approval, or while a
  user message is already queued.
* `codex queue --resume` reports a warning rather than a failure when the
  resume never runs, so the returned turn id is an intent marker, not a
  receipt. The ledger claim on the failed turn still prevents a second send.
"""
import contextlib
import os
import subprocess
import time

from .app import AppError, CONTINUATION
from .policy import fingerprint
from .rpc import ReadOnlyServer
from .runtime import WINDOWS_NO_WINDOW, _windows_process_table, codex_binary, platform_name
from .tasks import read_stored_thread


# How long to watch the persisted store for the turn this send should create.
VERIFY_TIMEOUT = 25.0
VERIFY_INTERVAL = 2.5


def _last_turn(state):
    turns = state.get('turns')
    if isinstance(turns, list) and turns:
        turn = turns[-1]
        if isinstance(turn, dict):
            return turn
    return {}

def _turn_id(state):
    turns = state.get('turns')
    if isinstance(turns, list) and turns:
        turn = turns[-1]
        if isinstance(turn, dict):
            return turn.get('turnId') or turn.get('id')
    return None


_EXECUTOR_READY = {}


def app_is_running():
    """True when the Codex desktop App holds the thread store.

    2026-12-02 实测：App 运行期间，`codex queue --resume` 起始的轮次会在数秒内
    变成 interrupted；关闭 App 后同一条命令的轮次正常 completed。App 会把不是
    它自己发起的轮次判为中断，所以发送前必须先排除它。
    """
    for _pid, _parent, name in _windows_process_table():
        if (name or '').lower() == 'chatgpt.exe':
            return True
    return False


def ensure_executor(app_path, system=None):
    """Start the local app-server daemon, or explain why this CLI cannot host one.

    The Store/MSIX-bundled codex.exe answers `app-server daemon start` with
    "this CLI has no complete local package". Without a daemon, `codex queue`
    still creates a turn, but the turn is killed the moment the CLI exits, so
    the conversation ends up with an interrupted turn instead of a continuation.
    """
    binary = str(codex_binary(app_path, system))
    if _EXECUTOR_READY.get(binary) is True:
        return True, ''
    try:
        result = subprocess.run([binary, 'app-server', 'daemon', 'start'],
                                capture_output=True, text=True, timeout=60,
                                stdin=subprocess.DEVNULL, creationflags=WINDOWS_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, '无法启动本机执行器：' + str(exc)
    detail = ((result.stderr or '') + (result.stdout or '')).strip()
    if result.returncode == 0:
        _EXECUTOR_READY[binary] = True
        return True, detail
    if 'no complete local package' in detail.lower():
        return False, ('App 内置 CLI 没有完整本地包，起不了持久执行器；'
                       '现在发送只会留下一个被中断的轮次，已在发送前停止')
    return False, detail[:200] or '本机执行器启动失败'


def queue_continuation(app_path, home, thread_id, message, cwd=None, timeout=60):
    """Queue one continuation message through the official CLI, then try to resume."""
    ready, detail = ensure_executor(app_path, platform_name())
    if not ready:
        raise AppError(detail)
    if app_is_running():
        raise AppError('Codex App 正在运行：它会把外部发起的续跑轮次判为中断。'
                       '请先关闭 App 再托管，早上再打开查看结果')
    binary = codex_binary(app_path, platform_name())
    command = [str(binary), 'queue', '--thread', thread_id, '--message', message, '--resume']
    if cwd:
        command += ['-C', str(cwd)]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                                stdin=subprocess.DEVNULL,
                                creationflags=WINDOWS_NO_WINDOW if os.name == 'nt' else 0)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AppError('无法调用 codex queue：' + str(exc)) from exc
    if result.returncode:
        detail = (result.stderr or result.stdout or '').strip()[:300]
        raise AppError(detail or 'codex queue 未能排队续跑消息')
    return result


class PersistedDesktop:
    """Interface-compatible stand-in for `Desktop` without the desktop pipe."""

    def __init__(self, home, app_path, timeout=12, system=None,
                 verify_timeout=VERIFY_TIMEOUT, verify_interval=VERIFY_INTERVAL,
                 persistent=False):
        self.home, self.app_path, self.timeout = home, app_path, timeout
        self.system = system or platform_name()
        self.verify_timeout = verify_timeout
        self.verify_interval = verify_interval
        # A long-running watcher steps every 30s; spawning an engine per step
        # cost ~1.7s each time. persistent=True keeps one alive until close().
        self.persistent = persistent
        self.reader = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        if not self.persistent:
            self.close()
        return False

    def close(self):
        server, self.reader = self.reader, None
        if server is not None:
            try:
                server.__exit__(None, None, None)
            except Exception:
                pass

    def _open(self):
        server = ReadOnlyServer(codex_binary(self.app_path, self.system), self.home)
        server.__enter__()
        return server

    @contextlib.contextmanager
    def _connection(self):
        """Yield a usable engine, replacing it once if it has gone away."""
        if not self.persistent:
            with self._open() as server:
                yield server
            return
        if self.reader is None:
            self.reader = self._open()
        try:
            yield self.reader
        except Exception:
            self.close()
            raise

    def snapshot(self, thread_id):
        with self._connection() as server:
            return self._state(server, thread_id)

    def _state(self, server, thread_id):
        thread = read_stored_thread(server, thread_id)
        if not isinstance(thread, dict) or thread.get('id') != thread_id:
            raise AppError('读取结果与所选对话不匹配')
        # Persisted turns name their identifier "id"; the live desktop shape that
        # policy.decide() reads calls it "turnId". Normalise, do not invent.
        turns = thread.get('turns')
        if isinstance(turns, list):
            turns = [dict(turn, turnId=turn['id'])
                     if isinstance(turn, dict) and isinstance(turn.get('id'), str) else turn
                     for turn in turns]
        # Fields below are not observable outside the removed desktop channel.
        # They are reported as "nothing pending", which is the assumption this
        # degraded mode asks the operator to accept.
        return {
            'id': thread_id,
            'hostId': 'local',
            'ephemeral': thread.get('ephemeral'),
            'resumeState': 'resumed',
            'requests': [],
            'queuedFollowUps': [],
            'unconfirmedTurnSubmissions': [],
            'threadGoal': None,
            'threadRuntimeStatus': {'type': 'systemError', 'activeFlags': []},
            'cwd': thread.get('cwd'),
            'turns': turns,
            'turnHistory': thread.get('turnHistory'),
        }

    def resume(self, thread_id, baseline, message, dispatch_guard=None):
        """Queue the continuation, then require a new turn to actually appear.

        `codex queue` exits 0 even when the resume never runs, so a queued
        message is not a delivery. Watching the persisted store for a different
        latest turn turns that ambiguity into either a real turn id or an
        explicit failure the caller reports as "unconfirmed".
        """
        with self._connection() as server:
            current = self._state(server, thread_id)
            if fingerprint(current) != baseline:
                raise AppError('等待期间任务或执行设置改变；请重新选择是否接管')
            if dispatch_guard is not None and not dispatch_guard():
                raise AppError('监控已暂停、预算用尽或该轮次已有发送记录')
            before = _turn_id(current)
            queue_continuation(self.app_path, self.home, thread_id, CONTINUATION,
                               cwd=current.get('cwd'))
            deadline = time.monotonic() + self.verify_timeout
            while time.monotonic() < deadline:
                time.sleep(self.verify_interval)
                observed_state = self._state(server, thread_id)
                observed = _turn_id(observed_state)
                if observed and observed != before:
                    status = _last_turn(observed_state).get('status')
                    if status == 'interrupted':
                        # A new turn that is already dead means the queued message
                        # never found a durable executor. Reporting success here
                        # would claim a continuation that never happened.
                        raise AppError('新轮次启动后立即被中断；本次续跑未生效，请在 App 中检查原对话')
                    return observed
        raise AppError('排队请求已提交，但未观察到新一轮；请在 App 中确认原对话')
