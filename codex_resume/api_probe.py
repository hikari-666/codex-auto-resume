"""In-process equivalents of the CLI's read-only diagnostics.

The console used to shell out to `python -m codex_resume doctor` on every cache
miss, paying python startup, an engine start and a PowerShell package query.
These helpers reuse the console's pooled engine and a short version cache.
"""
import time

from .app import Desktop, check_version
from .app_tools import AppToolsDesktop, available as app_tools_available
from .policy import quota_status
from .runtime import windows_pipe_present

NOTE = '握手与额度诊断不代表所选任务通过了实时续跑检查'
# The installation version only changes on an App update; re-reading it
# costs a PowerShell package query.
VERSION_TTL = 3600


def cached_version(backend):
    """Read the installation metadata at most once every VERSION_TTL seconds."""
    now = time.monotonic()
    if backend.version_cache is None or now - backend.version_cache_at >= VERSION_TTL:
        backend.version_cache = check_version(backend._engine())
        backend.version_cache_at = now
    return backend.version_cache


def diagnose_in_process(app_path, home, backend):
    """Mirror `doctor`'s answer without leaving this process for the quota read."""
    result = {'app': cached_version(backend), 'ipc': 'unavailable', 'quotaRead': 'unavailable',
              'autoResumeAllowed': False, 'ready': False, 'nextCheck': None,
              'rateLimits': None, 'note': NOTE}
    reason = '无法读取真实额度；请检查只读查询进程、目录权限、登录和网络'
    try:
        with backend._read_only() as server:
            quota = server.query('account/rateLimits/read')
        if not isinstance(quota, dict):
            raise RuntimeError('额度回复格式不受支持')
        ready, next_check, reason = quota_status(quota, time.time())
        result.update(quotaRead='ok', ready=ready, nextCheck=next_check,
                      rateLimits=quota.get('rateLimits'))
    except TimeoutError:
        reason = '额度查询超时'
    except PermissionError:
        reason = '额度查询进程或账户目录访问被拒绝'
    except (OSError, RuntimeError, ValueError):
        reason = '无法读取真实额度；请检查只读查询进程、目录权限、登录和网络'
    result.update(reason=reason, quotaReason=reason)
    try:
        if app_tools_available(home, app_path) and not windows_pipe_present():
            with AppToolsDesktop(home, app_path, read_only=True):
                pass
            result.update(ipc='app_tools', ipcReason='新版 App 工具桥可连接；所选任务仍需实时核验')
        else:
            with Desktop(home, app_path, read_only=True):
                pass
            result.update(ipc='connected', ipcReason='旧版桌面接口握手成功，所选任务的实时协议尚未核验')
    except PermissionError:
        result['ipcReason'] = '桌面套接字或管道访问被拒绝'
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        result['ipcReason'] = '旧版桌面接口握手未完成；请检查应用是否运行以及协议是否兼容'
    return result
