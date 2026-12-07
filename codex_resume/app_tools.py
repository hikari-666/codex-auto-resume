"""Verified Windows App-tools bridge for an explicitly selected local chat.

The App owns execution. This adapter reads its live thread and local guard
stores; the independent codex CLI never starts a turn.
"""
import ctypes
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import struct
import time
import uuid

from .app import AppError, AppUpdatedBeforeDispatch, ConnectionUnavailable, ThreadUnavailable, WindowsPipe, check_version, continuation_message
from .policy import Decision, quota_failure
from .rpc import ReadOnlyServer
from .runtime import (CODEX_PACKAGE_FAMILY, _package_root, _windows_image_path,
                      _windows_package_family, _app_engine_paths, _app_package_roots,
                      _resolved, _trusted_binaries, _windows_local_app_data,
                      WINDOWS_ENGINE_DIR, codex_binary, platform_name)


PIPE_DIR = r'\\.\pipe' + '\\'
PIPE_PREFIX = 'codex-app-tools-'
MAX_FRAME = 8 * 1024 * 1024


def _installation_root(app_path):
    """Bind packaged or App-owned relocated engines to one verified installation."""
    binary = codex_binary(app_path, 'windows')
    package = _package_root(binary)
    if package is not None:
        return package
    root = _resolved(_windows_local_app_data()) / WINDOWS_ENGINE_DIR
    if _resolved(root) != root or not _trusted_binaries([binary], root):
        return None
    engines, _unattributed = _app_engine_paths()
    if _resolved(binary) not in _trusted_binaries(engines, root):
        return None
    packages = _app_package_roots()
    return packages[0] if len(packages) == 1 else None


def available(home, app_path):
    """Use only a verified App installation and the App's default account home."""
    if platform_name() != 'windows' or Path(home).resolve() != (Path.home() / '.codex').resolve():
        return False
    if _installation_root(app_path) is None:
        return False
    try:
        return len([name for name in os.listdir(PIPE_DIR) if name.startswith(PIPE_PREFIX)]) == 1
    except OSError:
        return False


class AppToolsDesktop:
    def __init__(self, home, app_path, timeout=12, read_only=False):
        self.home, self.app_path, self.timeout = Path(home), Path(app_path), timeout
        self.read_only = read_only
        self.pipe = None
        self.endpoint = None
        self.owner_pid = None
        self.app_info = None
        self.counter = 0

    def __enter__(self):
        if not available(self.home, self.app_path):
            raise ConnectionUnavailable('新版 App 工具桥不可用或账户目录不匹配')
        names = [name for name in os.listdir(PIPE_DIR) if name.startswith(PIPE_PREFIX)]
        if len(names) != 1:
            raise ConnectionUnavailable('无法确定唯一的 App 工具桥')
        self.endpoint = PIPE_DIR + names[0]
        self.pipe = WindowsPipe(self.endpoint, self.timeout)
        try:
            self.owner_pid = self._verify_owner()
            if not self.read_only:
                self.app_info = check_version(self.app_path, 'windows')
            catalog = self._request('tools/list', {'threadStartKind': 'all'})
            tools = catalog.get('tools') if isinstance(catalog, dict) else None
            if not isinstance(tools, list) or not {'read_thread', 'send_message_to_thread'}.issubset({
                    row.get('name') for row in tools if isinstance(row, dict) and row.get('namespace') == 'codex_app'}):
                raise AppError('新版 App 工具桥缺少必要接口')
            return self
        except Exception:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_args):
        if self.pipe is not None:
            self.pipe.close()
            self.pipe = None

    def _verify_owner(self):
        pid = ctypes.c_ulong()
        handle = ctypes.c_void_p(int(self.pipe.handle))
        if not ctypes.windll.kernel32.GetNamedPipeServerProcessId(handle, ctypes.byref(pid)):
            raise ConnectionUnavailable('无法核验 App 工具桥所属进程')
        image = _windows_image_path(pid.value)
        actual_root = _package_root(image)
        expected_root = _installation_root(self.app_path)
        if (not image or Path(image).name.lower() != 'chatgpt.exe'
                or (_windows_package_family(pid.value) or '').lower() != CODEX_PACKAGE_FAMILY
                or actual_root is None or actual_root != expected_root):
            raise AppError('App 工具桥不属于当前 Codex 安装包')
        return pid.value

    def _exact(self, count):
        data = bytearray()
        while len(data) < count:
            chunk = self.pipe.recv(count - len(data))
            if not chunk:
                raise ConnectionUnavailable('App 工具桥已断开')
            data.extend(chunk)
        return bytes(data)

    def _request(self, method, params):
        self.counter += 1
        body = json.dumps({'id': self.counter, 'jsonrpc': '2.0', 'method': method,
                           'params': params}, ensure_ascii=False).encode('utf-8')
        if not 0 < len(body) <= MAX_FRAME:
            raise AppError('App 工具桥请求过大')
        self.pipe.sendall(struct.pack('<I', len(body)) + body)
        size = struct.unpack('<I', self._exact(4))[0]
        if not 0 < size <= MAX_FRAME:
            raise AppError('App 工具桥响应长度异常')
        reply = json.loads(self._exact(size))
        if not isinstance(reply, dict) or reply.get('id') != self.counter:
            raise AppError('App 工具桥响应不匹配')
        if 'error' in reply or not isinstance(reply.get('result'), dict):
            raise AppError('App 工具桥拒绝请求；不会自动重试发送')
        return reply['result']

    def _tool(self, name, thread_id, arguments, call_id=None):
        if self.read_only and name != 'read_thread':
            raise AppError('只读 App 连接禁止发送消息')
        result = self._request('tools/call', {
            'arguments': arguments, 'callerSource': 'codex',
            'callId': call_id or str(uuid.uuid4()), 'namespace': 'codex_app',
            'threadId': thread_id, 'tool': name, 'turnId': 'relay-' + str(uuid.uuid4())})
        content = result.get('contentItems')
        if result.get('success') is not True or not isinstance(content, list) or len(content) != 1:
            raise AppError('App 工具调用失败或结果不确定；不会自动重试发送')
        item = content[0]
        if not isinstance(item, dict) or item.get('type') != 'inputText' or not isinstance(item.get('text'), str):
            raise AppError('App 工具响应格式不受支持')
        value = json.loads(item['text'])
        if not isinstance(value, dict):
            raise AppError('App 工具响应格式不受支持')
        return value

    def _read_thread(self, thread_id, outputs=False):
        args = {'threadId': thread_id, 'turnLimit': 1, 'itemLimit': 100 if outputs else 4}
        if outputs:
            args.update(includeOutputs=True, maxOutputCharsPerItem=4000)
        value = self._tool('read_thread', thread_id, args)
        thread, page, turns = value.get('thread'), value.get('page'), value.get('turns')
        if (value.get('schemaVersion') != 1 or not isinstance(thread, dict)
                or thread.get('id') != thread_id or thread.get('kind') != 'codex'
                or thread.get('hostId') != 'local' or not isinstance(thread.get('status'), dict)
                or not isinstance(thread.get('cwd'), str) or not thread['cwd']
                or not isinstance(page, dict) or page.get('order') != 'newest_first'
                or not isinstance(turns, list) or len(turns) != 1 or not isinstance(turns[0], dict)
                or not isinstance(turns[0].get('id'), str)):
            raise AppError('App 实时会话状态不完整或与所选聊天不符')
        return thread, turns[0]

    def _database(self, name):
        path = self.home / name
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise AppError('App 状态文件不受支持')
        return sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)

    def _guards(self, thread_id):
        try:
            with closing(self._database('state_5.sqlite')) as db:
                row = db.execute('SELECT archived FROM threads WHERE id=?', (thread_id,)).fetchone()
            if row is None or row[0] not in (0, 1):
                raise AppError('无法确认聊天归档状态')
            with closing(self._database('goals_1.sqlite')) as db:
                goals = db.execute('SELECT status FROM thread_goals WHERE thread_id=?', (thread_id,)).fetchall()
                deferrals = db.execute('SELECT count(*) FROM thread_goal_continuation_deferrals WHERE thread_id=?',
                                       (thread_id,)).fetchone()[0]
            if len(goals) > 1 or any(not isinstance(item[0], str) for item in goals):
                raise AppError('任务目标状态不完整')
            with closing(self._database('queue_1.sqlite')) as db:
                queued = db.execute('SELECT count(*) FROM queued_items WHERE thread_id=?', (thread_id,)).fetchone()[0]
            global_state = self.home / '.codex-global-state.json'
            if not stat.S_ISREG(global_state.lstat().st_mode):
                raise AppError('App 排队消息状态文件不受支持')
            saved = json.loads(global_state.read_text(encoding='utf-8'))
            followups = saved.get('queued-follow-ups') if isinstance(saved, dict) else None
            if not isinstance(followups, dict):
                raise AppError('无法核验 App 排队消息')
            return {'archived': bool(row[0]), 'goal': goals[0][0] if goals else None,
                    'deferrals': deferrals, 'queued': queued, 'followups': bool(followups)}
        except (OSError, sqlite3.DatabaseError, ValueError, TypeError) as exc:
            raise AppError('无法安全读取 App 状态和排队消息') from exc

    def _structured_failure(self, thread_id, turn_id):
        # The App tool omits codexErrorInfo. Match its exact latest turn to the official read-only record.
        from .tasks import read_stored_thread
        try:
            with ReadOnlyServer(codex_binary(self.app_path), self.home) as server:
                saved = read_stored_thread(server, thread_id)
        except (OSError, RuntimeError, ValueError, TimeoutError):
            return None
        turns = saved.get('turns') if isinstance(saved, dict) and saved.get('ephemeral') is False else None
        if not isinstance(turns, list) or not turns:
            return None
        latest = turns[-1]
        if not isinstance(latest, dict) or latest.get('id') != turn_id or latest.get('status') != 'failed':
            return None
        error = latest.get('error')
        if not isinstance(error, dict) or not isinstance(error.get('codexErrorInfo'), str):
            return None
        return quota_failure(latest)

    def snapshot(self, thread_id):
        thread_id = str(uuid.UUID(thread_id))
        thread, turn = self._read_thread(thread_id)
        if not self.read_only and thread['status'].get('type') == 'notLoaded':
            raise ThreadUnavailable('所选聊天尚未加载到 App 实时引擎')
        return {'id': thread_id, 'title': thread.get('title'), 'cwd': thread['cwd'],
                'runtime': thread['status'],
                'turn': turn, 'updatedAt': thread.get('updatedAt'),
                'guards': self._guards(thread_id),
                'structuredQuotaFailure': (self._structured_failure(thread_id, turn['id'])
                                           if turn.get('status') == 'failed' else None)}

    def load_selected(self, thread_id, enabled):
        """Restore only an enrolled unloaded chat; navigation never authorizes a send.

        True confirms navigation, None keeps waiting, and False rejects the task.
        """
        thread_id = str(uuid.UUID(thread_id))
        thread, turn = self._read_thread(thread_id)
        guards = self._guards(thread_id)
        if (guards['archived'] or guards['goal'] not in (None, 'active')
                or guards['deferrals'] or guards['queued'] or guards['followups']):
            return False
        status = turn.get('status')
        if status == 'failed':
            quota = self._structured_failure(thread_id, turn['id'])
            if quota is not True:
                return False if quota is False else None
        elif status == 'inProgress' or (status == 'completed' and guards['goal'] == 'active'):
            return None  # Healthy work needs no foreground navigation merely to watch quota.
        else:
            return False
        if thread['status'].get('type') == 'notLoaded' and enabled():
            self._tool('navigate_to_codex_page', thread_id, {'threadId': thread_id})
            return True
        return None

    @staticmethod
    def decide(state):
        guard, runtime, turn = state['guards'], state['runtime'], state['turn']
        tid, status = turn.get('id'), turn.get('status')
        if guard['archived']:
            return Decision('stop', '这个聊天已归档', tid, 'archived')
        if guard['deferrals'] or guard['goal'] not in (None, 'active'):
            return Decision('stop', '任务目标需要你确认或已停止', tid, 'needs_attention')
        if guard['queued'] or guard['followups']:
            return Decision('stop', 'App 已有排队消息', tid, 'needs_attention')
        # App status folds pending approvals and user input into activeFlags.
        kind = runtime.get('type')
        if runtime.get('activeFlags', []) != []:
            return Decision('stop', '任务等待审批或其他前置条件', tid, 'needs_attention')
        if kind == 'active':
            if 'activeFlags' not in runtime:
                return Decision('stop', '任务等待审批或其他前置条件', tid, 'needs_attention')
            return Decision('wait', '任务正在执行；额度耗尽后等待恢复', tid, 'running')
        if kind not in ('idle', 'systemError'):
            return Decision('wait', '等待 App 加载实时状态', tid, 'connecting')
        if status == 'inProgress':
            return Decision('wait', '本轮状态仍在同步', tid, 'running')
        if status == 'completed' and guard['goal'] == 'active':
            return Decision('wait', '任务目标仍在执行，等待下一步', tid, 'running')
        if status == 'completed':
            return Decision('stop', '最近一轮已完成', tid, 'idle')
        if status == 'interrupted':
            return Decision('stop', '最近一轮被手动停止', tid, 'interrupted')
        if status == 'failed':
            if state['structuredQuotaFailure'] is True:
                return Decision('resume', '有结构化额度错误；等待额度恢复后在原聊天继续', tid, 'quota_limited')
            if state['structuredQuotaFailure'] is None:
                return Decision('wait', '等待官方记录核验本轮额度错误', tid, 'connecting')
        return Decision('stop', '没有可续跑的额度失败轮次', tid, 'other_failure')

    @staticmethod
    def fingerprint(state):
        # idle and systemError both permit a terminal quota turn; either may change after reset.
        relevant = {key: state[key] for key in ('id', 'cwd', 'turn', 'guards', 'structuredQuotaFailure')}
        return hashlib.sha256(json.dumps(relevant, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def resume(self, thread_id, expected_fingerprint, message_id, dispatch_guard=None):
        if self.read_only:
            raise AppError('只读 App 连接禁止发送消息')
        try:
            current_owner = self._verify_owner()
            current_app = check_version(self.app_path, 'windows')
        except (AppError, OSError) as exc:
            raise AppUpdatedBeforeDispatch('Codex App 连接已变化，等待重新核验') from exc
        if current_owner != self.owner_pid or current_app != self.app_info:
            raise AppUpdatedBeforeDispatch('Codex App 已更换，等待重新核验')
        current = self.snapshot(thread_id)
        if self.decide(current).action != 'resume' or self.fingerprint(current) != expected_fingerprint:
            raise AppError('发送前任务状态已改变；取消本次续跑')
        before = current['turn']['id']
        if dispatch_guard is not None and not dispatch_guard():
            raise AppError('托管已停止或次数预算改变；取消本次续跑')
        message = continuation_message()
        result = self._tool('send_message_to_thread', thread_id,
                            {'threadId': thread_id, 'prompt': message}, call_id=message_id)
        if result.get('threadId') != thread_id:
            raise AppError('App 发送结果与所选聊天不符；不会自动重发')
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            thread, turn = self._read_thread(thread_id, outputs=True)
            if turn['id'] != before:
                for item in turn.get('items', []):
                    output = item.get('output') if isinstance(item, dict) else None
                    if (isinstance(item, dict) and item.get('type') == 'functionCallOutput'
                            and item.get('name') == 'send_message_to_thread'
                            and isinstance(output, dict) and output.get('truncated') is False
                            and message in (output.get('text') or '')):
                        return turn['id']
            time.sleep(0.5)
        raise AppError('App 已接受请求，但未核实新轮次；不会自动重发')
