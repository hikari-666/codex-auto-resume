"""Run the launch script with fake listeners, HTTP, browser, and task commands."""
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
import subprocess
import tempfile
import threading
import time
import unittest
import uuid


ROOT = Path(__file__).resolve().parent.parent
SHELL = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
TOKEN = 'fixture_connection_token'


@unittest.skipUnless(os.name == 'nt', 'Windows PowerShell launch reference')
class WindowsConsoleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / 'repo'
        examples = self.repo / 'examples/windows'
        examples.mkdir(parents=True)
        state = self.root / '.codex-auto-resume'
        state.mkdir()
        self.log = state / 'web-console.log'
        self.browser = self.root / 'browser.txt'
        self.popup = self.root / 'popup.txt'
        self.task = self.root / 'task.txt'
        self.started = self.root / 'started.txt'
        self.listener_reads = self.root / 'listener-count.txt'
        self.prefix = 'Codex-Auto-Resume-Test-' + uuid.uuid4().hex + '-'
        source = (ROOT / 'examples/windows/web-control.ps1').read_text(encoding='utf-8-sig')
        # Isolate mutex names and replace only the native launcher with a fake script.
        source = source.replace('Codex-Auto-Resume-Web-', self.prefix).replace("'resume.cmd'", "'resume-fixture.ps1'")
        source = source.replace('[Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()',
                                '(Get-FixtureListeners)')
        self.script = examples / 'web-control.ps1'
        self.script.write_text(source, encoding='utf-8-sig')
        (self.repo / 'resume-fixture.ps1').write_text(
            "[IO.File]::WriteAllText('" + str(self.started) + "','started'); "
            "Write-Output '连接凭据：" + TOKEN + "'; $global:LASTEXITCODE=0\n", encoding='utf-8-sig')

    def run_script(self, mode, listener=True, authenticated=True, response='[]', task_failure=False):
        wrapper = self.root / 'wrapper.ps1'
        wrapper.write_text(r'''
$ErrorActionPreference='Stop'
$env:USERPROFILE=$PSScriptRoot
function Get-FixtureListeners {
    [IO.File]::AppendAllText((Join-Path $PSScriptRoot 'listener-count.txt'),'.')
    if (LISTENER -or $script:fixtureStarted) { [pscustomobject]@{Address=[Net.IPAddress]::Loopback;Port=8765} }
}
function Invoke-WebRequest {
    if (AUTHENTICATED) { return [pscustomobject]@{StatusCode=200;Content='RESPONSE'} }
    throw 'rejected fixture_connection_token'
}
function Start-ScheduledTask {
    throw 'ScheduledTasks module must not be loaded'
}
function Start-Process { param($FilePath) [IO.File]::WriteAllText((Join-Path $PSScriptRoot 'browser.txt'),$FilePath) }
function New-Object {
    param($ComObject)
    if ($ComObject -eq 'Schedule.Service') {
        $scheduler=[pscustomobject]@{}
        $scheduler | Add-Member -MemberType ScriptMethod -Name Connect -Value {}
        $scheduler | Add-Member -MemberType ScriptMethod -Name GetFolder -Value {
            param($Path) if ($Path -ne '\') { throw 'Unexpected task folder' }; return $this
        }
        $scheduler | Add-Member -MemberType ScriptMethod -Name GetTask -Value {
            param($Name) if ($Name -ne 'Codex-Auto-Resume-Web') { throw 'Unexpected task name' }; return $this
        }
        $scheduler | Add-Member -MemberType ScriptMethod -Name Run -Value {
            param($Parameters)
            if (TASK_FAILURE) { throw 'fixture scheduler failure' }
            if ($null -ne $Parameters) { throw 'Unexpected task arguments' }
            [IO.File]::WriteAllText((Join-Path $PSScriptRoot 'task.txt'),'started')
            [IO.File]::WriteAllText((Join-Path $PSScriptRoot '.codex-auto-resume/web-console.log'),'连接凭据：fixture_connection_token')
            $script:fixtureStarted=$true
        }
        return $scheduler
    }
    if ($ComObject -ne 'WScript.Shell') { throw 'Unexpected COM object' }
    $result=[pscustomobject]@{}
    $result | Add-Member -MemberType ScriptMethod -Name Popup -Value {
        param($Message) [IO.File]::WriteAllText((Join-Path $env:USERPROFILE 'popup.txt'),$Message); return 0
    }
    return $result
}
& (Join-Path $PSScriptRoot 'repo/examples/windows/web-control.ps1') -MODE
exit $LASTEXITCODE
'''.replace('LISTENER', '$true' if listener else '$false')
              .replace('AUTHENTICATED', '$true' if authenticated else '$false')
              .replace('RESPONSE', response.replace("'", "''"))
              .replace('TASK_FAILURE', '$true' if task_failure else '$false')
              .replace('-MODE', '-' + mode), encoding='utf-8-sig')
        return subprocess.run([str(SHELL), '-NoLogo', '-NoProfile', '-NonInteractive',
                               '-ExecutionPolicy', 'RemoteSigned', '-File', str(wrapper)],
                              encoding='utf-8', errors='replace', capture_output=True, timeout=15,
                              creationflags=subprocess.CREATE_NO_WINDOW)

    def test_existing_authenticated_service_keeps_credential_log(self):
        self.log.write_text('连接凭据：' + TOKEN + '\n', encoding='utf-8-sig')
        before = self.log.read_bytes()
        result = self.run_script('Serve')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_bytes(), before)
        self.assertFalse(self.started.exists())

    def test_unknown_listener_does_not_overwrite_log(self):
        self.log.write_text('unrelated original log\n', encoding='utf-8-sig')
        before = self.log.read_bytes()
        result = self.run_script('Serve')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.log.read_bytes(), before)
        self.assertFalse(self.started.exists())

    def test_occupied_port_with_rejected_token_does_not_start_second_server(self):
        self.log.write_text('连接凭据：' + TOKEN + '\n', encoding='utf-8-sig')
        before = self.log.read_bytes()
        result = self.run_script('Serve', authenticated=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.log.read_bytes(), before)
        self.assertNotIn(TOKEN, result.stdout + result.stderr)
        self.assertFalse(self.started.exists())

    def test_normal_start_still_calls_original_launch_path(self):
        self.log.write_text('old inactive credential\n', encoding='utf-8-sig')
        result = self.run_script('Serve', listener=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.started.exists())
        self.assertIn(TOKEN, self.log.read_text(encoding='utf-8-sig'))

    def test_another_launcher_holding_mutex_cannot_erase_log(self):
        self.log.write_text('untouched log\n', encoding='utf-8-sig')
        before = self.log.read_bytes()
        holder_script = ("$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
                         "$m=[Threading.Mutex]::new($true,('Local\\" + self.prefix + "'+$sid)); "
                         "Write-Output 'locked'; $null=[Console]::In.ReadLine(); $m.ReleaseMutex(); $m.Dispose()")
        holder = subprocess.Popen([str(SHELL), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', holder_script],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  encoding='utf-8', errors='replace', creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            self.assertEqual(holder.stdout.readline().strip(), 'locked')
            result = self.run_script('Serve', listener=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.log.read_bytes(), before)
            self.assertFalse(self.started.exists())
        finally:
            holder.communicate('\n', timeout=10)

    def test_open_uses_current_credential_without_starting_a_task(self):
        self.log.write_text('连接凭据：' + TOKEN + '\n', encoding='utf-8-sig')
        result = self.run_script('Open')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.browser.read_text(), 'http://127.0.0.1:8765/#token=' + TOKEN)
        self.assertFalse(self.task.exists())
        self.assertEqual(self.listener_reads.read_text(), '.')

    def test_open_waits_for_a_new_service_and_uses_its_credential(self):
        result = self.run_script('Open', listener=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.task.exists())
        self.assertEqual(self.browser.read_text(), 'http://127.0.0.1:8765/#token=' + TOKEN)

    def test_task_start_failure_reports_error_without_opening_or_overwriting_log(self):
        self.log.write_text('original inactive log\n', encoding='utf-8-sig')
        before = self.log.read_bytes()
        result = self.run_script('Open', listener=False, task_failure=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('fixture scheduler failure', self.popup.read_text(encoding='utf-8-sig'))
        self.assertEqual(self.log.read_bytes(), before)
        self.assertFalse(self.browser.exists())
        self.assertFalse(self.task.exists())

    def test_open_missing_credential_fails_early_with_specific_reason(self):
        result = self.run_script('Open')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('缺少连接凭据', self.popup.read_text(encoding='utf-8-sig'))
        self.assertFalse(self.browser.exists())
        self.assertFalse(self.task.exists())

    def test_open_rejected_credential_redacts_it_from_failure(self):
        self.log.write_text('连接凭据：' + TOKEN + '\n', encoding='utf-8-sig')
        result = self.run_script('Open', authenticated=False)
        self.assertNotEqual(result.returncode, 0)
        message = self.popup.read_text(encoding='utf-8-sig')
        self.assertIn('凭据验证失败', message)
        self.assertNotIn(TOKEN, message)
        self.assertFalse(self.task.exists())

    def test_http_200_with_unrelated_or_invalid_content_cannot_reuse_service(self):
        invalid = (
            '<html>unrelated application</html>', '{}', '[', '[null]', '[[]]',
            '[0]', '[true]', '["not a record"]',
            '[[{"thread_id":"11111111-1111-4111-8111-111111111111","enabled":1,"status":"watching"}]]',
            '[{"thread_id":"not-a-uuid","enabled":1,"status":"watching"}]',
            '[{"thread_id":"11111111-1111-4111-8111-111111111111","enabled":2,"status":"watching"}]',
            '[{"thread_id":"11111111-1111-4111-8111-111111111111","enabled":true,"status":42}]',
        )
        for mode in ('Serve', 'Open'):
            for response in invalid:
                with self.subTest(mode=mode, response=response):
                    self.log.write_text('连接凭据：' + TOKEN + '\n', encoding='utf-8-sig')
                    before = self.log.read_bytes()
                    result = self.run_script(mode, response=response)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(self.log.read_bytes(), before)
                    self.assertFalse(self.started.exists())
                    self.assertFalse(self.browser.exists())
                    if mode == 'Open':
                        self.assertIn('凭据验证失败', self.popup.read_text(encoding='utf-8-sig'))

    def test_valid_records_allow_boolean_and_integer_enabled_values(self):
        for enabled in ('true', 'false', '0', '1'):
            with self.subTest(enabled=enabled):
                self.log.write_text('连接凭据：' + TOKEN + '\n', encoding='utf-8-sig')
                response = ('[{"thread_id":"11111111-1111-4111-8111-111111111111",'
                            '"enabled":' + enabled + ',"status":"watching"}]')
                result = self.run_script('Open', response=response)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.browser.read_text(), 'http://127.0.0.1:8765/#token=' + TOKEN)

    def test_multiple_valid_records_are_validated_individually(self):
        import json
        rows = [
            {'thread_id': '11111111-1111-4111-8111-111111111111',
             'enabled': 0, 'status': 'stopped', 'attempts': 1},
            {'thread_id': '22222222-2222-4222-8222-222222222222',
             'enabled': True, 'status': 'watching', 'attempts': 0},
            {'thread_id': '33333333-3333-4333-8333-333333333333',
             'enabled': False, 'status': 'paused', 'attempts': 2},
        ]
        for mode in ('Serve', 'Open'):
            with self.subTest(mode=mode):
                self.log.write_text('连接凭据：' + TOKEN + '\n', encoding='utf-8-sig')
                before = self.log.read_bytes()
                result = self.run_script(mode, response=json.dumps(rows))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.log.read_bytes(), before)
                self.assertFalse(self.started.exists())
                self.assertFalse(self.task.exists())
                if mode == 'Open':
                    self.assertEqual(self.browser.read_text(), 'http://127.0.0.1:8765/#token=' + TOKEN)


@unittest.skipUnless(os.name == 'nt', 'Windows Script Host fast open')
class WindowsFastOpenTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        state = self.root / '.codex-auto-resume'
        state.mkdir()
        self.log = state / 'web-console.log'
        self.browser = self.root / 'opened.txt'
        self.log.write_text('连接凭据：' + TOKEN + '\r\nResume-Token: ' + TOKEN + '\r\n', encoding='utf-8-sig')
        self.requests = []
        self.status, self.body = 200, b'{"service": "codex-auto-resume"}'
        self.response_delay = 0
        fixture = self

        class HealthHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                fixture.requests.append((self.path, self.headers.get('X-Resume-Token')))
                time.sleep(fixture.response_delay)
                try:
                    self.send_response(fixture.status)
                    self.send_header('Content-Length', str(len(fixture.body)))
                    if fixture.status == 302:
                        self.send_header('Location', '/redirected')
                    self.end_headers()
                    self.wfile.write(fixture.body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # The timed-out probe has already been aborted.

        self.server = HTTPServer(('127.0.0.1', 0), HealthHandler)
        self.worker = threading.Thread(target=self.server.serve_forever,
                                       kwargs={'poll_interval': 0.05}, daemon=True)
        self.worker.start()
        self.addCleanup(self.close_server)
        self.base_url = 'http://127.0.0.1:' + str(self.server.server_port) + '/'

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join()

    def run_launcher(self):
        source = (ROOT / 'examples/windows/web-open.vbs').read_text(encoding='ascii')
        source = source.replace('http://127.0.0.1:8765/', self.base_url)
        # Execute the real parsing and HTTP; intercept only browser/PowerShell launch.
        source = source.replace('shell.Run', 'FixtureRun')
        source += '\nFunction FixtureRun(command, style, wait)\n' \
                  '    Dim output\n' \
                  '    Set output = files.CreateTextFile("' + str(self.browser) + '", True)\n' \
                  '    output.Write command\n' \
                  '    output.Close\n' \
                  '    FixtureRun = 0\n' \
                  'End Function\n'
        script = self.root / 'web-open.vbs'
        script.write_text(source, encoding='ascii')
        host = Path(os.environ['SystemRoot']) / 'System32/cscript.exe'
        result = subprocess.run([str(host), '//Nologo', str(script)],
                                env=dict(os.environ, USERPROFILE=str(self.root)),
                                capture_output=True, encoding='utf-8', errors='replace',
                                timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return self.browser.read_text()

    def test_valid_service_opens_directly_with_current_credential(self):
        self.log.write_text('Resume-Token: stale_token\r\nResume-Token: ' + TOKEN + '\r\n', encoding='utf-8-sig')
        before = self.log.read_bytes()
        self.assertEqual(self.run_launcher(), self.base_url + '#token=' + TOKEN)
        self.assertEqual(self.requests, [('/api/health', TOKEN)])
        self.assertEqual(self.log.read_bytes(), before)

    def test_active_log_writer_does_not_force_powershell_fallback(self):
        with self.log.open('a', encoding='utf-8') as writer:
            writer.flush()
            self.assertEqual(self.run_launcher(), self.base_url + '#token=' + TOKEN)
        self.assertEqual(self.requests, [('/api/health', TOKEN)])

    def test_rejected_credential_uses_existing_powershell_fallback(self):
        self.status = 401
        command = self.run_launcher()
        self.assertIn('web-control.ps1" -Open', command)
        self.assertNotIn(TOKEN, command)
        self.assertEqual(self.requests, [('/api/health', TOKEN)])

    def test_unexpected_success_body_cannot_open_the_browser(self):
        for body in (b'{}', b'<html>unrelated application</html>'):
            with self.subTest(body=body):
                self.body = body
                self.assertIn('web-control.ps1" -Open', self.run_launcher())

    def test_redirect_is_not_followed_and_uses_fallback(self):
        self.status = 302
        self.assertIn('web-control.ps1" -Open', self.run_launcher())
        self.assertEqual(self.requests, [('/api/health', TOKEN)])

    def test_missing_log_or_credential_uses_fallback_without_http(self):
        self.log.unlink()
        self.assertIn('web-control.ps1" -Open', self.run_launcher())
        self.log.write_text('unrelated log', encoding='utf-8-sig')
        self.assertIn('web-control.ps1" -Open', self.run_launcher())
        self.assertEqual(self.requests, [])

    def test_stopped_service_uses_existing_startup_flow(self):
        self.close_server()
        started = time.monotonic()
        self.assertIn('web-control.ps1" -Open', self.run_launcher())
        self.assertLess(time.monotonic() - started, 2)

    def test_slow_probe_falls_back_instead_of_opening_from_a_late_response(self):
        self.response_delay = 0.8
        started = time.monotonic()
        self.assertIn('web-control.ps1" -Open', self.run_launcher())
        self.assertLess(time.monotonic() - started, 2)


if __name__ == '__main__':
    unittest.main()
