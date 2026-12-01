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
import os
import subprocess
import time

from .app import AppError, CONTINUATION
from .policy import fingerprint
from .rpc import ReadOnlyServer
from .runtime import WINDOWS_NO_WINDOW, codex_binary, platform_name
from .tasks import read_stored_thread


def queue_continuation(app_path, home, thread_id, message, cwd=None, timeout=60):
    """Queue one continuation message through the official CLI, then try to resume."""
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

    def __init__(self, home, app_path, timeout=12, system=None):
        self.home, self.app_path, self.timeout = home, app_path, timeout
        self.system = system or platform_name()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def snapshot(self, thread_id):
        with ReadOnlyServer(codex_binary(self.app_path, self.system), self.home) as server:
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
        current = self.snapshot(thread_id)
        if fingerprint(current) != baseline:
            raise AppError('等待期间任务或执行设置改变；请重新选择是否接管')
        if dispatch_guard is not None and not dispatch_guard():
            raise AppError('监控已暂停、预算用尽或该轮次已有发送记录')
        queue_continuation(self.app_path, self.home, thread_id, CONTINUATION,
                           cwd=current.get('cwd'))
        # No receipt exists on this path; the ledger keeps the turn claimed.
        return 'queued:' + thread_id[:8] + ':' + str(int(time.time()))
