"""Operating-system paths and process helpers for the Codex desktop app."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


WINDOWS_PIPE = r'\\.\pipe\codex-ipc'
WINDOWS_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
CODEX_EXE = 'codex.exe'
WINDOWS_ENGINE_DIR = Path('OpenAI', 'Codex', 'bin')
CODEX_PACKAGE_FAMILY = 'openai.codex_2p2nqsd0c76g0'
PACKAGE_PREFIX = 'openai.codex_'
APP_HOST_IMAGES = frozenset({'chatgpt.exe'})
PYTHON_IMAGES = frozenset({'python.exe', 'pythonw.exe', 'py.exe', 'pyw.exe'})


def windows_pipe_present(endpoint=WINDOWS_PIPE):
    """True when the App's named-pipe endpoint exists right now.

    Opening with no access rights only probes for existence and never talks to
    the App. Newer desktop builds drop the endpoint entirely, so callers use
    this to skip navigation that could not restore a live connection.
    """
    if platform_name() != 'windows':
        return True
    import _winapi
    try:
        handle = _winapi.CreateFile(endpoint, 0, 0, _winapi.NULL,
                                    _winapi.OPEN_EXISTING, 0, _winapi.NULL)
    except OSError as exc:
        # A busy endpoint exists. Access failures are not evidence it was removed.
        if getattr(exc, 'winerror', None) == _winapi.ERROR_PIPE_BUSY:
            return True
        if getattr(exc, 'winerror', None) in (2, 3):
            return False
        raise
    _winapi.CloseHandle(handle)
    return True


def platform_name():
    return 'windows' if sys.platform == 'win32' else 'macos' if sys.platform == 'darwin' else sys.platform


def _windows_local_app_data():
    return Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData' / 'Local'))


def default_app_path(system=None):
    system = system or platform_name()
    if system == 'windows':
        # The Store/MSIX app relocates its bundled CLI here so it remains
        # executable outside the protected WindowsApps directory.
        return _windows_local_app_data() / WINDOWS_ENGINE_DIR / CODEX_EXE
    return Path('/Applications/ChatGPT.app')


def codex_binary(app_path, system=None):
    """Resolve the App-bundled CLI without searching arbitrary PATH entries."""
    system = system or platform_name()
    path = Path(app_path)
    if system == 'windows':
        candidates = []
        if path.name.lower() == 'codex.exe':
            candidates.append(path)
        elif path.suffix.lower() == '.exe':
            candidates.extend((path.parent / 'resources' / 'codex.exe', path.parent / 'codex.exe'))
        else:
            candidates.extend((path / 'codex.exe', path / 'resources' / 'codex.exe',
                               path / 'OpenAI' / 'Codex' / 'bin' / 'codex.exe'))
        return next((candidate for candidate in candidates if candidate.is_file()), candidates[0])
    resources = path / 'Contents' / 'Resources'
    package = resources / 'codex-cli'
    manifest = package / 'codex-package.json'
    if manifest.is_file():
        try:
            entry = json.loads(manifest.read_text(encoding='utf-8'))['entrypoint']
            if not isinstance(entry, str) or not entry or Path(entry).is_absolute():
                raise ValueError('invalid relative entrypoint')
            binary = (package / entry).resolve()
            binary.relative_to(package.resolve())
            if not binary.is_file():
                raise ValueError('entrypoint missing')
            return binary
        except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
            raise RuntimeError('Codex 安装包声明的引擎入口无效') from exc
    # Newer macOS builds package the CLI as a versioned app resource bundle.
    candidates = (resources / 'codex-cli' / 'bin' / 'codex', resources / 'codex')
    return next((candidate for candidate in candidates if candidate.is_file()), candidates[0])


def discover_app_path(system=None):
    """Resolve the Windows engine path, preferring the copy the App is running.

    An explicitly supplied --app path never reaches this function. A running
    engine only counts once its process tree can be attributed to the desktop
    App, so the watcher's own ``app-server`` children and stale query processes
    are never mistaken for the current engine. Without that evidence only the
    documented install directory is searched: the legacy ``bin\\codex.exe``
    file and one level of hash subdirectories, both after links and junctions
    are resolved. Newer Store builds ship the engine inside the package itself
    (``app\\resources\\codex.exe``); a path there is trusted only while an App
    process running from that same package directory is present.
    """
    system = system or platform_name()
    if system != 'windows':
        return default_app_path(system)
    root = _resolved(_windows_local_app_data()) / WINDOWS_ENGINE_DIR
    default = root / CODEX_EXE
    if _resolved(root) != root:
        raise RuntimeError(f'引擎安装目录被链接重定向：{root}\n'
                           '请移除该链接或目录联接；或用 --app 显式指定 codex.exe 路径')
    package_roots = _app_package_roots()
    attributed, unattributed = _app_engine_paths()
    running = _trusted_binaries(attributed, root, *package_roots)
    if len(running) > 1:
        raise RuntimeError(_ambiguous_message(
            '检测到多个正在运行的 Codex 引擎', running, '请关闭多余的 Codex App 后再试'))
    if running:
        return running[0]
    installed = _trusted_binaries(_install_candidates(root), root)
    if len(installed) > 1:
        raise RuntimeError(_ambiguous_message(
            '安装目录中找到多个 codex.exe', installed, _install_hint(unattributed, root)))
    if installed:
        return installed[0]
    packaged = _packaged_engine(package_roots)
    if packaged is not None:
        return packaged
    # Nothing usable inside the install root. Keep the documented default so a
    # missing App still reports a real location, even if nothing is installed.
    if not _resolved(default).is_relative_to(root):
        raise RuntimeError(f'默认引擎路径指向安装目录之外：{default}\n'
                           '请移除该链接或目录联接；或用 --app 显式指定 codex.exe 路径')
    if default.is_symlink():
        raise RuntimeError(f'默认引擎链接未指向可用的 codex.exe：{default}')
    return default


def _resolved(path):
    """Absolute path with every link, junction and drive substitution resolved."""
    return Path(os.path.realpath(os.fspath(path)))


def _trusted_binaries(paths, *roots):
    """Return the checked targets themselves, without following aliases again."""
    allowed = tuple(Path(root) for root in roots)
    candidates, seen = [], set()
    for value in paths:
        path = Path(value)
        if path.name.lower() != CODEX_EXE:
            continue
        target = _resolved(path)
        if (target in seen or not any(target.is_relative_to(root) for root in allowed)
                or target.name.lower() != CODEX_EXE or not target.is_file()):
            continue
        seen.add(target)
        candidates.append(target)
    return candidates


def _install_candidates(root):
    """The bounded candidate list: the legacy file plus one directory level."""
    legacy = root / CODEX_EXE
    try:
        children = sorted(root.iterdir(), key=lambda item: os.path.normcase(item.name))
    except OSError:
        return [legacy]
    return [legacy, *[child / CODEX_EXE for child in children]]


def _package_root(image_path):
    """The App's MSIX package directory, or None for a path outside one."""
    if not image_path:
        return None
    parts = Path(image_path).parts
    for index, part in enumerate(parts):
        if part.lower().startswith(PACKAGE_PREFIX):
            return _resolved(Path(*parts[:index + 1]))
    return None


def _app_package_roots():
    """Package directories of running App processes, sorted for stable output.

    Only the documented App host image is opened, and only a verified package
    identity counts, so the package directory is trusted solely when the App is
    actually running from it.
    """
    roots = set()
    for pid, _parent, name in _windows_process_table():
        if (name or '').lower() not in APP_HOST_IMAGES:
            continue
        if (_windows_package_family(pid) or '').lower() != CODEX_PACKAGE_FAMILY:
            continue
        root = _package_root(_windows_image_path(pid))
        if root is not None:
            roots.add(root)
    return sorted(roots)


def _packaged_engine(package_roots):
    """The engine shipped inside the trusted package, when that is all there is."""
    for root in package_roots:
        target = _resolved(Path(root, 'app', 'resources', CODEX_EXE))
        if target.name.lower() == CODEX_EXE and target.is_file():
            return target
    return None


def _ambiguous_message(summary, candidates, hint):
    listing = '\n'.join(f'  {candidate}' for candidate in candidates)
    return f'{summary}，无法可靠选择：\n{listing}\n{hint}；或用 --app 显式指定 codex.exe 路径'


def _install_hint(unattributed, root):
    """Explain how to disambiguate, naming unattributed engines when present."""
    if _trusted_binaries(unattributed, root):
        return '发现运行中的 codex.exe，但无法确认它属于 App；请从 App 打开目标任务后重试'
    return '请启动 Codex App 让正在运行的引擎可被识别'


def _app_engine_paths():
    """Running codex.exe images split by whether the App owns them.

    Look for the App's Windows package identity in the parent chain. Keep
    watcher children and processes without a verifiable chain separate so they
    can be reported when discovery is ambiguous.
    """
    table = _windows_process_table()
    if not table:
        return [], []
    parents = {pid: (parent, name) for pid, parent, name in table}
    attributed, unattributed = [], []
    for pid, _parent, name in table:
        if name.lower() != CODEX_EXE:
            continue
        path = _windows_image_path(pid)
        if path:
            (attributed if _app_hosted(pid, parents) else unattributed).append(path)
    return attributed, unattributed


def _app_hosted(pid, parents):
    """True when the parent chain of pid reaches an App package process."""
    seen = set()
    parent = parents.get(pid, (None, ''))[0]
    while parent and parent not in seen:
        seen.add(parent)
        entry = parents.get(parent)
        if entry is None:
            return False        # ancestor already gone: ownership is unknown
        if (entry[1] or '').lower() in PYTHON_IMAGES:
            return False        # our own watcher or CLI started it
        family = _windows_package_family(parent)
        if family and family.lower() == CODEX_PACKAGE_FAMILY:
            return True
        parent = entry[0]
    return False


def _windows_process_table():
    """(pid, parent pid, image name) for every process; empty when unreadable.

    Best-effort: an unreadable process list yields no entries, which lets the
    caller fall back to searching the install directory.
    """
    import ctypes
    kernel32, entry_type = _process_api()
    if kernel32 is None:
        return []
    TH32CS_SNAPPROCESS = 0x00000002
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot in (None, ctypes.c_void_p(-1).value):
        return []
    entries = []
    try:
        entry = entry_type()
        entry.dwSize = ctypes.sizeof(entry)
        found = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            entries.append((entry.th32ProcessID, entry.th32ParentProcessID, entry.szExeFile))
            found = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return entries


def _windows_image_path(pid):
    """Full executable path of one process, or None when it cannot be read."""
    import ctypes
    from ctypes import wintypes
    kernel32, _entry_type = _process_api()
    if kernel32 is None:
        return None
    process_query_limited_information = 0x1000
    handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value
    finally:
        kernel32.CloseHandle(handle)


def _windows_package_family(pid):
    """Read the MSIX package identity assigned by Windows to this process."""
    import ctypes
    from ctypes import wintypes
    kernel32, _entry_type = _process_api()
    if kernel32 is None:
        return None
    process_query_limited_information = 0x1000
    handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
    if not handle:
        return None
    try:
        # PACKAGE_FAMILY_NAME_MAX_LENGTH is 64, plus the terminating NUL.
        buffer = ctypes.create_unicode_buffer(65)
        size = wintypes.UINT(len(buffer))
        if kernel32.GetPackageFamilyName(handle, ctypes.byref(size), buffer) == 0:
            return buffer.value
        return None
    finally:
        kernel32.CloseHandle(handle)


def _process_api():
    """Configured kernel32 and PROCESSENTRY32W, or (None, None) off Windows."""
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ('dwSize', wintypes.DWORD),
            ('cntUsage', wintypes.DWORD),
            ('th32ProcessID', wintypes.DWORD),
            ('th32DefaultHeapID', ctypes.c_size_t),
            ('th32ModuleID', wintypes.DWORD),
            ('cntThreads', wintypes.DWORD),
            ('th32ParentProcessID', wintypes.DWORD),
            ('pcPriClassBase', wintypes.LONG),
            ('dwFlags', wintypes.DWORD),
            ('szExeFile', wintypes.WCHAR * 260),
        ]

    try:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = kernel32.Process32FirstW.argtypes
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.GetPackageFamilyName.argtypes = (
            wintypes.HANDLE, ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR)
        kernel32.GetPackageFamilyName.restype = wintypes.LONG
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
    except (AttributeError, OSError):
        return None, None
    return kernel32, PROCESSENTRY32W


def _registered_package_version():
    """Fast path for a single current-user main package, never a cached version."""
    import ctypes
    import re
    from ctypes import wintypes
    query = ctypes.WinDLL('kernel32').GetPackagesByPackageFamily
    uint_ptr = ctypes.POINTER(wintypes.UINT)
    query.argtypes = (wintypes.LPCWSTR, uint_ptr, ctypes.POINTER(wintypes.LPWSTR),
                      uint_ptr, wintypes.LPWSTR)
    query.restype = wintypes.LONG
    count, size = wintypes.UINT(), wintypes.UINT()
    byref = ctypes.byref
    # ERROR_INSUFFICIENT_BUFFER supplies the exact size, in wide characters.
    if (query(CODEX_PACKAGE_FAMILY, byref(count), None, byref(size), None) != 122
            or count.value != 1 or not 0 < size.value <= 512):
        return None
    name = wintypes.LPWSTR()
    buffer = ctypes.create_unicode_buffer(size.value)
    if query(CODEX_PACKAGE_FAMILY, byref(count), byref(name), byref(size), buffer) or count.value != 1:
        return None
    parts = (name.value or '').lower().split('_')
    if (len(parts) == 5 and parts[0] + '_' + parts[4] == CODEX_PACKAGE_FAMILY
            and parts[2] and not parts[3] and re.fullmatch(r'[0-9]+(?:\.[0-9]+){3}', parts[1])):
        return parts[1]
    return None


def windows_package_version():
    """Read the current user's Store/MSIX package version without changing it."""
    try:
        version = _registered_package_version()
        if version:
            return version
    except (AttributeError, OSError):
        pass  # Unsupported API: keep the original PowerShell check.
    shell = shutil.which('powershell.exe') or shutil.which('pwsh.exe')
    if not shell:
        raise RuntimeError('未找到 PowerShell，无法核验 Windows Codex App 版本')
    script = ("$p=Get-AppxPackage -Name OpenAI.Codex | Sort-Object Version -Descending | "
              "Select-Object -First 1; if ($null -eq $p) { exit 3 }; $p.Version.ToString()")
    result = subprocess.run([shell, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, text=True, timeout=10,
                            creationflags=WINDOWS_NO_WINDOW)
    value = result.stdout.strip()
    if result.returncode or not value:
        raise RuntimeError('找不到当前用户安装的 Windows Codex App')
    return value


def process_exists(pid):
    if platform_name() != 'windows':
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
    import ctypes
    query_limited_information = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(query_limited_information, False, int(pid))
    if not handle:
        return False
    ctypes.windll.kernel32.CloseHandle(handle)
    return True
