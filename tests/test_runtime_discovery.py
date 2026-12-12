"""Offline Windows engine-discovery regressions; never reads the real machine."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from codex_resume.__main__ import main, parser
from codex_resume.runtime import (_windows_package_family, codex_binary, default_app_path,
                                  discover_app_path, windows_pipe_present)
from codex_resume.web import APIError, Backend
from codex_resume.app import AppError
from codex_resume.app_tools import AppToolsDesktop, _installation_root, available

THREAD = '11111111-1111-4111-8111-111111111111'
# The App is an MSIX package: its processes run from the package directory and
# it starts the engine from there, while the engine binary itself lives under
# %LOCALAPPDATA%\OpenAI\Codex\bin, which discovery treats as the install root.
APP_HOST = 4000
APP_HOST_IMAGE = (r'C:\Program Files\WindowsApps\OpenAI.Codex_26.1103.4239.0_x64__'
                  r'2p2nqsd0c76g0\app\ChatGPT.exe')
PYTHON_IMAGE = r'C:\Python312\python.exe'
GONE_PARENT = 9000


class PipePresenceTests(unittest.TestCase):
    def probe(self, error=None):
        api = Mock(ERROR_PIPE_BUSY=231)
        api.CreateFile.return_value = 123
        api.CreateFile.side_effect = error
        with patch('codex_resume.runtime.platform_name', return_value='windows'), \
             patch.dict(sys.modules, {'_winapi': api}):
            result = windows_pipe_present()
        return result, api

    def test_present_pipe_is_closed_and_busy_pipe_is_still_present(self):
        present, api = self.probe()
        self.assertTrue(present)
        api.CloseHandle.assert_called_once_with(123)
        busy = OSError(); busy.winerror = 231
        self.assertTrue(self.probe(busy)[0])

    def test_only_missing_endpoints_are_reported_absent(self):
        for code in (2, 3):
            missing = FileNotFoundError(); missing.winerror = code
            present, api = self.probe(missing)
            self.assertFalse(present)
            api.CloseHandle.assert_not_called()

    def test_access_and_unknown_errors_are_not_misreported_as_absence(self):
        for error in (PermissionError('denied'), OSError('probe failed')):
            error.winerror = 5 if isinstance(error, PermissionError) else 87
            with self.assertRaises(type(error)):
                self.probe(error)


class PackageVersionTests(unittest.TestCase):
    def test_native_single_package_is_read_fresh_ambiguous_or_invalid_uses_powershell(self):
        from codex_resume.runtime import windows_package_version, CODEX_PACKAGE_FAMILY
        def query(family, count, name, size, buffer):
            self.assertEqual(family, CODEX_PACKAGE_FAMILY)
            count._obj.value = number
            size._obj.value = 128
            if name is None:
                return 122
            name._obj.value = full_name
            return 0
        with patch('ctypes.WinDLL', create=True) as dll, \
                patch('codex_resume.runtime.shutil.which', return_value='powershell.exe'), \
                patch('codex_resume.runtime.subprocess.run',
                      return_value=Mock(stdout='fallback', returncode=0)) as shell:
            dll.return_value.GetPackagesByPackageFamily.side_effect = query
            number = 1
            for version in ('26.1201.5006.0', '26.1209.2770.0'):
                full_name = 'OpenAI.Codex_' + version + '_x64__2p2nqsd0c76g0'
                self.assertEqual(windows_package_version(), version)
            shell.assert_not_called()
            for number, full_name in ((2, full_name), (1, 'OpenAI.Codex_1.2.3.4_x64__other'),
                                      (1, 'OpenAI.Codex_bad_x64__2p2nqsd0c76g0')):
                self.assertEqual(windows_package_version(), 'fallback')
            dll.side_effect = OSError()
            self.assertEqual(windows_package_version(), 'fallback')
            self.assertEqual(shell.call_count, 4)


class ProcessTable:
    """Synthetic Toolhelp32 snapshot; discovery never reads the real machine."""

    def __init__(self):
        self.rows = [(APP_HOST, 1, 'ChatGPT.exe')]
        self.images = {APP_HOST: APP_HOST_IMAGE}
        self.families = {APP_HOST: 'OpenAI.Codex_2p2nqsd0c76g0'}
        self.next_pid = 5000

    def add(self, name, parent, image):
        pid = self.next_pid
        self.next_pid += 1
        self.rows.append((pid, parent, name))
        self.images[pid] = str(image)
        return pid

    def engine(self, path, parent=APP_HOST):
        return self.add('codex.exe', parent, path)

    def python(self):
        return self.add('python.exe', 1, PYTHON_IMAGE)

    def image(self, pid):
        return self.images.get(pid)

    def apply(self):
        stack = contextlib.ExitStack()
        stack.enter_context(patch('codex_resume.runtime._windows_process_table',
                                  return_value=list(self.rows)))
        stack.enter_context(patch('codex_resume.runtime._windows_image_path',
                                  side_effect=self.image))
        stack.enter_context(patch('codex_resume.runtime._windows_package_family',
                                  side_effect=self.families.get))
        return stack


def directory_link(link, target):
    """Create a directory symlink or junction; False when the OS refuses."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if os.name != 'nt':
        return False
    created = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                             capture_output=True, text=True)
    return created.returncode == 0


def file_link(link, target):
    """Create a file symlink; False when the OS refuses (Windows needs a privilege)."""
    try:
        os.symlink(target, link)
        return True
    except (OSError, NotImplementedError):
        return False


class WindowsDiscoveryTests(unittest.TestCase):
    """Run discovery against a temporary install tree instead of a real App."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.local = Path(self.temp.name).resolve()
        self.root = self.local / 'OpenAI' / 'Codex' / 'bin'
        environment = patch.dict(os.environ, {'LOCALAPPDATA': str(self.local)})
        environment.start()
        self.addCleanup(environment.stop)

    def binary(self, *parts):
        path = self.root.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def discover(self, table=None):
        with (table or ProcessTable()).apply():
            return discover_app_path('windows')

    def test_legacy_layout_is_used_when_nothing_else_exists(self):
        legacy = self.binary('codex.exe')
        self.assertEqual(self.discover(), legacy)

    def test_hash_subdirectory_layout_is_used(self):
        current = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        self.assertEqual(self.discover(), current)

    def test_discovered_hash_binary_is_used_directly(self):
        current = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        self.assertEqual(codex_binary(self.discover(), 'windows'), current)

    def test_search_stays_inside_the_install_directory(self):
        outside = self.local / 'other' / 'codex.exe'
        outside.parent.mkdir()
        outside.touch()
        self.assertEqual(self.discover(), self.root / 'codex.exe')

    def test_search_does_not_recurse_below_one_subdirectory(self):
        self.binary('parent', 'nested', 'codex.exe')
        self.assertEqual(self.discover(), self.root / 'codex.exe')

    def test_running_engine_wins_over_legacy_copy(self):
        legacy = self.binary('codex.exe')
        current = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        table = ProcessTable()
        table.engine(current)
        self.assertEqual(self.discover(table), current)
        table = ProcessTable()
        table.engine(legacy)
        self.assertEqual(self.discover(table), legacy)

    def test_same_file_from_multiple_processes_is_deduplicated(self):
        current = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        table = ProcessTable()
        table.engine(current)
        table.engine(current)
        self.assertEqual(self.discover(table), current)

    @unittest.skipUnless(os.name == 'nt', 'Windows paths are case-insensitive')
    def test_same_file_with_different_case_is_deduplicated(self):
        current = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        table = ProcessTable()
        table.engine(current)
        table.engine(str(current).lower())
        self.assertEqual(self.discover(table), current)

    def test_running_engine_outside_install_directory_is_ignored(self):
        installed = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        outside = self.local / 'other' / 'codex.exe'
        outside.parent.mkdir()
        outside.touch()
        table = ProcessTable()
        table.engine(outside)
        self.assertEqual(self.discover(table), installed)

    def test_engine_shipped_inside_the_app_package_is_used(self):
        """Store builds since 26.1120 ship codex.exe in the package itself."""
        package = (self.local / 'WindowsApps'
                   / 'OpenAI.Codex_26.1120.6357.0_x64__2p2nqsd0c76g0')
        host = package / 'app' / 'ChatGPT.exe'
        host.parent.mkdir(parents=True)
        host.touch()
        engine = package / 'app' / 'resources' / 'codex.exe'
        engine.parent.mkdir(parents=True)
        engine.touch()
        table = ProcessTable()
        table.images[APP_HOST] = str(host)
        table.engine(engine)
        self.assertEqual(self.discover(table), engine.resolve())
        self.assertEqual(codex_binary(self.discover(table), 'windows'), engine.resolve())

    def test_packaged_engine_is_ignored_without_a_matching_app_process(self):
        package = (self.local / 'WindowsApps'
                   / 'OpenAI.Codex_26.1120.6357.0_x64__2p2nqsd0c76g0')
        engine = package / 'app' / 'resources' / 'codex.exe'
        engine.parent.mkdir(parents=True)
        engine.touch()
        self.assertEqual(self.discover(), self.root / 'codex.exe')

    def test_stale_process_path_falls_back_to_installed_binary(self):
        installed = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        table = ProcessTable()
        table.engine(self.root / 'gone' / 'codex.exe')
        self.assertEqual(self.discover(table), installed)

    def test_multiple_running_engines_raise_instead_of_guessing(self):
        first = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        second = self.binary('c0ffee', 'codex.exe')
        table = ProcessTable()
        table.engine(first)
        table.engine(second)
        with self.assertRaisesRegex(RuntimeError, '多个正在运行'):
            self.discover(table)

    def test_watcher_app_server_is_not_engine_evidence(self):
        """The bug from review: our own app-server must not look like the App."""
        legacy = self.binary('codex.exe')
        current = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        table = ProcessTable()
        python = table.python()
        table.engine(legacy, parent=python)
        table.engine(current)
        self.assertEqual(self.discover(table), current)

    def test_orphaned_query_process_is_not_engine_evidence(self):
        installed = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        table = ProcessTable()
        table.engine(self.root / 'old-hash' / 'codex.exe', parent=GONE_PARENT)
        self.assertEqual(self.discover(table), installed)

    def test_engine_started_by_an_unrelated_process_is_not_evidence(self):
        installed = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        table = ProcessTable()
        explorer = table.add('explorer.exe', 1, r'C:\Windows\explorer.exe')
        table.engine(self.root / 'manual' / 'codex.exe', parent=explorer)
        self.assertEqual(self.discover(table), installed)

    def test_package_like_path_does_not_resolve_an_ambiguous_install(self):
        legacy = self.binary('codex.exe')
        self.binary('current', 'codex.exe')
        table = ProcessTable()
        launcher = table.add('launcher.exe', 1,
                             r'C:\Users\Alice\Downloads\WindowsApps\OpenAI.CodexFake\launcher.exe')
        table.engine(legacy, parent=launcher)
        with self.assertRaisesRegex(RuntimeError, '无法确认它属于 App'):
            self.discover(table)
        table.families[launcher] = 'OpenAI.Codex_0000000000000'
        with self.assertRaisesRegex(RuntimeError, '无法确认它属于 App'):
            self.discover(table)

    def test_attributed_engine_resolves_an_ambiguous_install(self):
        self.binary('codex.exe')
        current = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        table = ProcessTable()
        table.engine(current)
        self.assertEqual(self.discover(table), current)

    def test_legacy_and_hash_candidates_are_ambiguous(self):
        self.binary('codex.exe')
        self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        with self.assertRaisesRegex(RuntimeError, '多个 codex.exe'):
            self.discover()

    def test_unattributed_process_is_named_in_the_ambiguity_hint(self):
        legacy = self.binary('codex.exe')
        self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        table = ProcessTable()
        table.engine(legacy, parent=table.python())
        with self.assertRaisesRegex(RuntimeError, '无法确认它属于 App'):
            self.discover(table)

    def test_two_hash_candidates_are_ambiguous(self):
        self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        self.binary('c0ffee', 'codex.exe')
        with self.assertRaisesRegex(RuntimeError, '多个 codex.exe'):
            self.discover()

    def test_no_candidate_keeps_the_legacy_default(self):
        self.assertEqual(self.discover(), self.root / 'codex.exe')

    def test_web_recovers_when_the_engine_appears_and_then_changes(self):
        args = parser().parse_args(['--home', str(self.local), '--state-dir', str(self.local), 'web'])
        backend = Backend(args)
        clock = [100.0]

        def invoke_cli(argv, **_):
            stream = io.StringIO()
            try:
                with contextlib.redirect_stdout(stream):
                    main(argv[3:])
            except RuntimeError as exc:
                return subprocess.CompletedProcess(argv, 1, stdout='', stderr=str(exc))
            return subprocess.CompletedProcess(argv, 0, stdout=stream.getvalue(), stderr='')

        def check_version(path):
            if not path.is_file():
                raise RuntimeError('engine missing')

        with patch('codex_resume.web.time.monotonic', side_effect=lambda: clock[0]), \
                patch('codex_resume.web.subprocess.run', side_effect=invoke_cli), \
                patch('codex_resume.__main__.discover_app_path', side_effect=self.discover), \
                patch('codex_resume.__main__.check_version', side_effect=check_version), \
                patch('codex_resume.__main__.codex_binary',
                      side_effect=lambda path: codex_binary(path, 'windows')), \
                patch('codex_resume.__main__.ReadOnlyServer') as reader:
            reader.return_value.__enter__.return_value.query.return_value = {
                'data': [], 'nextCursor': None}
            with self.assertRaisesRegex(APIError, 'engine missing'):
                backend.threads()
            first = self.binary('first', 'codex.exe')
            self.assertEqual(backend.threads(), [])
            reader.assert_called_once_with(first, self.local)
            reader.reset_mock()
            first.unlink()
            second = self.binary('second', 'codex.exe')
            self.assertEqual(backend.threads(), [])
            reader.assert_not_called()  # Display metadata stays cached briefly.
            clock[0] += backend.THREADS_TTL
            self.assertEqual(backend.threads(), [])
            reader.assert_called_once_with(second, self.local)

    def test_macos_keeps_the_fixed_app_bundle(self):
        with patch('codex_resume.runtime._windows_process_table',
                   side_effect=AssertionError('Windows only')):
            self.assertEqual(discover_app_path('macos'), default_app_path('macos'))


class LinkEscapeTests(unittest.TestCase):
    """Links and junctions must never carry discovery outside the install root."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.local = Path(self.temp.name).resolve()
        self.root = self.local / 'OpenAI' / 'Codex' / 'bin'
        self.root.mkdir(parents=True)
        self.outside = self.local / 'outside'
        self.outside.mkdir()
        environment = patch.dict(os.environ, {'LOCALAPPDATA': str(self.local)})
        environment.start()
        self.addCleanup(environment.stop)

    def binary(self, *parts):
        path = self.root.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def discover(self, table=None):
        with (table or ProcessTable()).apply():
            return discover_app_path('windows')

    def test_linked_hash_directory_outside_the_root_is_not_searched(self):
        (self.outside / 'codex.exe').touch()
        if not directory_link(self.root / 'linked', self.outside):
            self.skipTest('cannot create a directory link here')
        self.assertEqual(self.discover(), self.root / 'codex.exe')

    def test_running_engine_behind_an_escaping_link_is_ignored(self):
        installed = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        (self.outside / 'codex.exe').touch()
        if not directory_link(self.root / 'linked', self.outside):
            self.skipTest('cannot create a directory link here')
        table = ProcessTable()
        table.engine(self.root / 'linked' / 'codex.exe')
        self.assertEqual(self.discover(table), installed)

    def test_link_that_stays_inside_the_root_is_accepted(self):
        target = self.binary('0a1b2c3d4e5f6a7b', 'codex.exe')
        legacy = self.root / 'codex.exe'
        if not file_link(legacy, target):
            self.skipTest('cannot create a file link here')
        self.assertEqual(self.discover(), target)

    def test_retargeted_directory_alias_cannot_change_the_returned_binary(self):
        target = self.binary('original', 'codex.exe')
        outside_binary = self.outside / 'codex.exe'
        outside_binary.touch()
        alias = self.root / 'alias'
        if not directory_link(alias, target.parent):
            self.skipTest('cannot create a directory link here')
        selected = self.discover()
        table = ProcessTable()
        table.engine(alias / 'codex.exe')
        running = self.discover(table)
        if alias.is_symlink():
            alias.unlink()
        else:
            alias.rmdir()  # Windows directory junction
        if not directory_link(alias, self.outside):
            self.skipTest('cannot retarget the directory link here')
        self.assertEqual(selected.resolve(), target)
        self.assertEqual(running.resolve(), target)
        self.assertEqual(self.discover(), target)

    def test_redirected_install_root_is_refused(self):
        (self.outside / 'codex.exe').touch()
        self.root.rmdir()
        if not directory_link(self.root, self.outside):
            self.skipTest('cannot create a directory link here')
        with self.assertRaisesRegex(RuntimeError, '安装目录被链接重定向'):
            self.discover()

    def test_legacy_default_linking_outside_the_root_is_refused(self):
        outside = self.local / 'elsewhere.exe'
        outside.touch()
        legacy = self.root / 'codex.exe'
        if not file_link(legacy, outside):
            self.skipTest('cannot create a file link here')
        with self.assertRaisesRegex(RuntimeError, '安装目录之外'):
            self.discover()


class PackageIdentityTests(unittest.TestCase):
    @patch('codex_resume.runtime._process_api')
    def test_reads_windows_package_identity_and_closes_the_handle(self, process_api):
        kernel = Mock()
        process_api.return_value = (kernel, None)
        kernel.OpenProcess.return_value = 42

        def get_family(handle, length, buffer):
            self.assertEqual(handle, 42)
            self.assertEqual(length._obj.value, len(buffer))
            buffer.value = 'OpenAI.Codex_2p2nqsd0c76g0'
            return 0

        kernel.GetPackageFamilyName.side_effect = get_family
        self.assertEqual(_windows_package_family(APP_HOST), 'OpenAI.Codex_2p2nqsd0c76g0')
        kernel.OpenProcess.assert_called_once_with(0x1000, False, APP_HOST)
        kernel.CloseHandle.assert_called_once_with(42)

        kernel.CloseHandle.reset_mock()
        kernel.GetPackageFamilyName.side_effect = None
        kernel.GetPackageFamilyName.return_value = 15700  # APPMODEL_ERROR_NO_PACKAGE
        self.assertIsNone(_windows_package_family(APP_HOST))
        kernel.CloseHandle.assert_called_once_with(42)


class CommandWiringTests(unittest.TestCase):
    """Every command resolves the engine once, and --app always comes first."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = self.temp.name

    def invoke(self, *args):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            main(['--home', self.state, '--state-dir', self.state, *args])
        value = stream.getvalue()
        return json.loads(value) if value.strip() else None

    def test_parser_defers_discovery_until_a_command_runs(self):
        self.assertIsNone(parser().parse_args(['status']).app)

    @patch('codex_resume.__main__.discover_app_path', side_effect=RuntimeError('ambiguous'))
    def test_status_is_not_blocked_by_ambiguous_discovery(self, discover):
        self.assertEqual(self.invoke('status'), [])
        discover.assert_not_called()

    @patch('codex_resume.__main__.ReadOnlyServer')
    @patch('codex_resume.__main__.Desktop')
    @patch('codex_resume.__main__.check_version', return_value={'platform': 'windows'})
    @patch('codex_resume.__main__.discover_app_path', return_value=Path('/detected/codex.exe'))
    def test_doctor_uses_the_discovered_engine(self, discover, version, desktop, server):
        server.return_value.__enter__.return_value.query.return_value = {}
        self.invoke('doctor')
        discover.assert_called_once_with()
        version.assert_called_once_with(Path('/detected/codex.exe').expanduser().absolute())

    @patch('codex_resume.__main__.inspect_task')
    @patch('codex_resume.__main__.check_version', return_value={'platform': 'windows'})
    @patch('codex_resume.__main__.discover_app_path', return_value=Path('/detected/codex.exe'))
    def test_check_uses_the_discovered_engine(self, discover, version, inspect):
        inspect.return_value = {'canMonitor': False, 'decision': 'stop', 'reason': 'no'}
        self.invoke('check', THREAD)
        inspect.assert_called_once_with(Path(self.state).expanduser().absolute(),
                                        Path('/detected/codex.exe').expanduser().absolute(),
                                        THREAD, list_timeout=55, allow_navigation=False)

    @patch('codex_resume.__main__.ReadOnlyServer')
    @patch('codex_resume.__main__.check_version', return_value={'platform': 'windows'})
    @patch('codex_resume.__main__.discover_app_path', return_value=Path('/detected/codex.exe'))
    def test_list_uses_the_discovered_engine(self, discover, version, server):
        server.return_value.__enter__.return_value.query.return_value = {
            'data': [], 'nextCursor': None}
        self.assertEqual(self.invoke('list'), [])
        discover.assert_called_once_with()

    @patch('codex_resume.web.serve')
    @patch('codex_resume.__main__.discover_app_path', side_effect=RuntimeError('ambiguous'))
    def test_web_starts_without_resolving_the_engine(self, discover, serve):
        self.invoke('web')
        serve.assert_called_once()
        self.assertIsNone(serve.call_args.args[0].app)
        discover.assert_not_called()

    @patch('codex_resume.__main__.ReadOnlyServer')
    @patch('codex_resume.__main__.Desktop')
    @patch('codex_resume.__main__.check_version', return_value={'platform': 'windows'})
    @patch('codex_resume.__main__.discover_app_path',
           side_effect=AssertionError('explicit --app must not discover'))
    def test_explicit_app_path_has_priority(self, discover, version, desktop, server):
        server.return_value.__enter__.return_value.query.return_value = {}
        chosen = Path(self.state) / 'chosen' / 'codex.exe'
        self.invoke('--app', str(chosen), 'doctor')
        discover.assert_not_called()
        version.assert_called_once_with(chosen.expanduser().absolute())


class AppToolsInstallationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.local = Path(self.temp.name).resolve()
        environment = patch.dict(os.environ, {'LOCALAPPDATA': str(self.local)})
        environment.start()
        self.addCleanup(environment.stop)
        self.package = self.local / 'WindowsApps' / 'OpenAI.Codex_test_x64__2p2nqsd0c76g0'
        self.host = self.package / 'app' / 'ChatGPT.exe'
        self.host.parent.mkdir(parents=True)
        self.host.touch()
        self.engine = self.local / 'OpenAI' / 'Codex' / 'bin' / 'hash' / 'codex.exe'
        self.engine.parent.mkdir(parents=True)
        self.engine.touch()
        self.table = ProcessTable()
        self.table.images[APP_HOST] = str(self.host)
        self.table.engine(self.engine)

    def test_app_owned_relocated_engine_maps_to_verified_package(self):
        with self.table.apply(), \
                patch('codex_resume.app_tools.platform_name', return_value='windows'), \
                patch('codex_resume.app_tools.os.listdir', return_value=['codex-app-tools-test']):
            self.assertEqual(_installation_root(self.engine), self.package)
            self.assertTrue(available(Path.home() / '.codex', self.engine))
            self.assertFalse(available(self.local / 'other-home', self.engine))

    def test_packaged_layout_remains_supported(self):
        engine = self.package / 'app' / 'resources' / 'codex.exe'
        engine.parent.mkdir()
        engine.touch()
        with self.table.apply():
            self.assertEqual(_installation_root(engine), self.package)

    def test_query_process_is_not_evidence_for_a_relocated_engine(self):
        self.table.rows = self.table.rows[:1]
        self.table.engine(self.engine, parent=self.table.python())
        with self.table.apply():
            self.assertIsNone(_installation_root(self.engine))

    def test_relocated_engine_outside_install_root_is_rejected(self):
        outside = self.local / 'outside' / 'codex.exe'
        outside.parent.mkdir()
        outside.touch()
        self.table.engine(outside)
        with self.table.apply():
            self.assertIsNone(_installation_root(outside))

    def test_multiple_verified_app_packages_are_ambiguous(self):
        second = self.table.add('ChatGPT.exe', 1,
            self.local / 'WindowsApps' / 'OpenAI.Codex_other' / 'app' / 'ChatGPT.exe')
        self.table.families[second] = 'OpenAI.Codex_2p2nqsd0c76g0'
        with self.table.apply():
            self.assertIsNone(_installation_root(self.engine))

    def test_relocated_directory_link_cannot_escape_install_root(self):
        redirected = self.local / 'redirected'
        redirected.mkdir()
        (redirected / 'codex.exe').touch()
        link = self.engine.parent.parent / 'redirect'
        if not directory_link(link, redirected):
            self.skipTest('directory links unavailable')
        self.table.engine(link / 'codex.exe')
        with self.table.apply():
            self.assertIsNone(_installation_root(link / 'codex.exe'))

    def test_pipe_owner_must_match_package_identity_and_installation(self):
        desk = AppToolsDesktop(Path.home() / '.codex', self.engine, read_only=True)
        desk.pipe = Mock(handle=123)
        def owner(_handle, pointer):
            pointer._obj.value = APP_HOST
            return 1
        api = Mock()
        api.kernel32.GetNamedPipeServerProcessId.side_effect = owner
        with self.table.apply(), \
                patch('codex_resume.app_tools.ctypes.windll', api, create=True), \
                patch('codex_resume.app_tools._windows_image_path', return_value=str(self.host)) as image, \
                patch('codex_resume.app_tools._windows_package_family',
                      return_value='OpenAI.Codex_2p2nqsd0c76g0') as family:
            self.assertEqual(desk._verify_owner(), APP_HOST)
            family.return_value = 'unrelated_package'
            with self.assertRaises(AppError):
                desk._verify_owner()
            family.return_value = 'OpenAI.Codex_2p2nqsd0c76g0'
            image.return_value = str(self.local / 'OpenAI.Codex_other' / 'app' / 'ChatGPT.exe')
            with self.assertRaises(AppError):
                desk._verify_owner()


if __name__ == '__main__':
    unittest.main()
