"""Conversation discovery and enrollment, separate from permission to send."""
import contextlib
import socket
import time
import uuid

from .app import ConnectionUnavailable, Desktop, open_selected_thread
from .app_tools import AppToolsDesktop, available as app_tools_available
from .policy import decide, interrupted_context_picker, quota_failure
from .rpc import QueryError, ReadOnlyServer
from .runtime import codex_binary, windows_pipe_present

SOURCES = ['cli', 'vscode', 'exec', 'appServer', 'subAgent', 'subAgentReview',
           'subAgentCompact', 'subAgentThreadSpawn', 'subAgentOther', 'unknown']
# Only these mean "this conversation is not on disk"; everything else must keep
# failing loudly so a dead login is never reported as an unknown task state.
ABSENT_THREAD_MARKERS = ('no rollout found', 'thread not loaded')
LIVE_REOPEN_ATTEMPTS = 9
LIVE_REOPEN_RETRY_INTERVAL = 0.25
LIVE_REOPEN_TIMEOUT = 5.0
LIVE_REOPEN_ATTEMPT_TIMEOUT = 0.75


def list_conversations(server, archive_filters=(False, True), timeout=55, index_only=False):
    """Consume all pages, including archives; don't silently return only page one.

    timeout: total seconds allowed for all pages across all archive filters.
    Callers with large accounts can raise this via --list-timeout.
    index_only: display metadata without scanning rollout files for repairs.
    """
    rows, ids = [], set()
    deadline = time.monotonic() + timeout
    for archived in archive_filters:
        cursor, seen = None, set()
        while True:
            if time.monotonic() >= deadline:
                raise RuntimeError('对话列表尚未读取完整，请稍后重试')
            params = {'limit': 100, 'archived': archived, 'sourceKinds': SOURCES,
                      'sortKey': 'updated_at', 'modelProviders': []}
            if index_only:
                params['useStateDbOnly'] = True
            if cursor is not None:
                params['cursor'] = cursor
            page = server.query('thread/list', params)
            if not isinstance(page, dict) or not isinstance(page.get('data'), list) or 'nextCursor' not in page:
                raise RuntimeError('对话列表不完整，无法确认后续分页')
            for row in page['data']:
                if not isinstance(row, dict) or not isinstance(row.get('id'), str):
                    raise RuntimeError('对话列表格式不受支持')
                if row['id'] not in ids:
                    ids.add(row['id'])
                    rows.append({key: row.get(key) for key in ('id', 'name', 'preview', 'cwd', 'updatedAt')})
                    rows[-1]['archived'] = archived
            cursor = page['nextCursor']
            if cursor is None:
                break
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise RuntimeError('对话分页游标异常，未返回不完整列表')
            seen.add(cursor)
    return rows


@contextlib.contextmanager
def _reader(shared, app_path, home):
    """Reuse a caller-provided read-only engine, else open a short-lived one."""
    if shared is not None:
        yield shared
        return
    with ReadOnlyServer(codex_binary(app_path), home) as opened:
        yield opened


def _require_selected_thread(thread, thread_id):
    if not isinstance(thread, dict) or thread.get('id') != thread_id:
        raise RuntimeError('读取结果与所选对话不匹配')


def read_stored_thread(server, thread_id):
    """Read the newest persisted turn using the thread's declared history mode."""
    params = {'threadId': thread_id}
    try:
        thread = server.query('thread/read', params).get('thread')
    except QueryError as exc:
        # Only a genuinely absent rollout may degrade to "unknown". A dead
        # login or an incompatible protocol must keep failing loudly.
        detail = (exc.detail or '').lower()
        if not any(marker in detail for marker in ABSENT_THREAD_MARKERS):
            raise
        return {'id': thread_id, 'turns': None}
    _require_selected_thread(thread, thread_id)
    if thread.get('ephemeral') is not False:
        return thread
    mode = thread.get('historyMode', 'legacy')
    if mode == 'legacy':
        thread = server.query('thread/read', dict(params, includeTurns=True)).get('thread')
        _require_selected_thread(thread, thread_id)
        return thread
    if mode != 'paginated':
        return dict(thread, turns=None)
    page = server.query('thread/turns/list', dict(params, limit=1, sortDirection='desc',
                                                   itemsView='notLoaded'))
    turns = page.get('data') if isinstance(page, dict) else None
    if not isinstance(turns, list) or len(turns) > 1 or (not turns and page.get('nextCursor') is not None):
        return dict(thread, turns=None)
    return dict(thread, turns=turns)


def stored_assessment(thread, thread_id):
    """Persisted turns may qualify for enrollment, NEVER for dispatch."""
    _require_selected_thread(thread, thread_id)
    result = {'threadId': thread_id, 'title': thread.get('name') or thread.get('preview'),
              'source': 'history', 'connection': 'waiting', 'decision': 'stop',
              'canMonitor': False, 'taskState': 'unknown',
              'reason': '暂时无法确认任务状态，不会自动续跑', 'checkedAt': time.time()}
    if thread.get('ephemeral') is not False:
        return result
    turns = thread.get('turns')
    if not isinstance(turns, list):
        return result
    if not turns:
        return dict(result, taskState='empty', reason='这个对话还没有任务，无需加入托管')
    turn = turns[-1]
    if not isinstance(turn, dict) or not isinstance(turn.get('id'), str) or not turn['id']:
        return result
    status = turn.get('status')
    if status == 'completed':
        return dict(result, taskState='idle', reason='最近一轮已结束，未发现执行中的任务，无需加入托管')
    if status == 'interrupted':
        return dict(result, taskState='interrupted', reason='最近一轮被停止，不会自动重启')
    if status == 'inProgress' or (status == 'failed' and quota_failure(turn)):
        return dict(result, taskState='running' if status == 'inProgress' else 'quota_limited',
                    decision='wait', canMonitor=True,
                    reason='历史记录显示任务尚在执行' if status == 'inProgress' else '历史记录显示任务因额度耗尽暂停')
    if status == 'failed':
        return dict(result, taskState='other_failure', reason='任务因其他错误停止，不属于额度恢复续跑范围')
    return result


def live_assessment(home, app_path, thread_id, timeout=None):
    desktop_type = (AppToolsDesktop if app_tools_available(home, app_path)
                    and not windows_pipe_present() else Desktop)
    options = {'read_only': True} if desktop_type is AppToolsDesktop else {}
    if timeout is None:
        desktop = desktop_type(home, app_path, **options)
    else:
        desktop = desktop_type(home, app_path, timeout=timeout, **options)
    return _assess_desktop(desktop, thread_id)


def _assess_desktop(desktop, thread_id):
    with desktop as client:
        state = client.snapshot(thread_id)
        decision = client.decide(state) if isinstance(client, AppToolsDesktop) else decide(state)
    if decision.task_state == 'connecting':
        return None
    return {'threadId': thread_id, 'title': state.get('title'),
            'decision': decision.action, 'reason': decision.reason,
            'taskState': decision.task_state,
            'canMonitor': decision.task_state in ('running', 'quota_limited'),
            'source': 'live', 'connection': 'connected', 'checkedAt': time.time(),
            'runtime': state.get('threadRuntimeStatus') or state.get('runtime'),
            'model': state.get('latestModel'),
            'ignoredInterruptedPickerRequests': sum(interrupted_context_picker(state, r)
                for r in state.get('requests', [])) if isinstance(state.get('requests'), list) else 0}


def inspect_task(home, app_path, thread_id, list_timeout=55, server=None, allow_navigation=True):
    thread_id = str(uuid.UUID(thread_id))
    transient = (ConnectionUnavailable, ConnectionError, FileNotFoundError, TimeoutError, socket.timeout)
    # Like the Web check, the native snapshot verifies this exact local UUID's archive
    # flag and guards. Pin the adapter: legacy IPC alone cannot establish archive state.
    native_first = (not allow_navigation and server is None and app_tools_available(home, app_path)
                    and not windows_pipe_present())
    if native_first:
        try:
            result = _assess_desktop(AppToolsDesktop(home, app_path, read_only=True), thread_id)
            if result is not None:
                return result
        except transient:
            pass
    # Archiving is a user stop signal, even if the last persisted turn was still
    # in progress. Never navigate to or enroll an archived conversation.
    with _reader(server, app_path, home) as reader:
        archived = next((r for r in list_conversations(reader, (True,), timeout=list_timeout) if r['id'] == thread_id), None)
        if archived:
            return {'threadId': thread_id, 'title': archived.get('name') or archived.get('preview'),
                    'decision': 'stop', 'canMonitor': False, 'taskState': 'archived',
                    'source': 'history', 'connection': 'not_checked', 'checkedAt': time.time(),
                    'reason': '这个对话已归档，不会加入托管或自动打开'}
        if not native_first:
            try:
                result = live_assessment(home, app_path, thread_id)
                if result is not None:
                    return result
            except transient:
                pass
        if not allow_navigation:
            result = stored_assessment(read_stored_thread(reader, thread_id), thread_id)
            return dict(result, connection='waiting', reason=result['reason'] +
                        '；后台检查不会打开聊天，发送前仍需核验实时状态与额度')
    # A selected thread can be active in the App while the read-only index
    # still reports it as notLoaded and the persisted turn tail is stale.
    # Opening the exact UUID is navigation only; fresh live state is still
    # required before enrollment. App loading is asynchronous, so poll briefly
    # rather than making one timing-sensitive snapshot attempt.
    navigation_skipped = False
    navigation_requested = False
    try:
        navigation_skipped = open_selected_thread(app_path, thread_id) is False
    except transient:
        pass
    else:
        navigation_requested = not navigation_skipped
    if navigation_requested:
        deadline = time.monotonic() + LIVE_REOPEN_TIMEOUT
        for attempt in range(LIVE_REOPEN_ATTEMPTS):
            remaining = deadline - time.monotonic()
            if remaining <= 0.05:
                break
            # Snapshot uses one App request and one stream wait; halve the
            # remaining budget so a slow attempt cannot overrun the whole poll.
            timeout = min(LIVE_REOPEN_ATTEMPT_TIMEOUT, remaining / 2)
            try:
                result = live_assessment(home, app_path, thread_id, timeout=timeout)
            except transient:
                result = None
            if result is not None:
                return dict(result, openedSelectedThread=True)
            remaining = deadline - time.monotonic()
            if attempt + 1 < LIVE_REOPEN_ATTEMPTS and remaining > 0:
                time.sleep(min(LIVE_REOPEN_RETRY_INTERVAL, remaining))
    with _reader(server, app_path, home) as reader:
        result = stored_assessment(read_stored_thread(reader, thread_id), thread_id)
    if navigation_skipped:
        if app_tools_available(home, app_path):
            return dict(result, connection='waiting', reason=result['reason'] +
                        '；App 通道可用，发送前仍需加载并核验所选聊天的实时状态')
        # A saved running turn cannot repair a missing desktop transport,
        # but enrollment still lets the watcher wait for quota resets.
        return dict(result, connection='unavailable',
                    reason=result['reason'] + '；桌面通道不可用时只能等待额度恢复，不能保证在原对话自动续跑')
    return result
