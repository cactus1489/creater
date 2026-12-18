"""Host-only launcher simulations. Never start Windows Sandbox or Chromium."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

PROJECT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT / 'config' / 'run-sandbox-session.ps1'
POWERSHELL = shutil.which('pwsh') or shutil.which('powershell')


class SandboxMappingTests(unittest.TestCase):
    def test_copy_preserves_settings_and_adds_only_selected_code_folders(self):
        original = ET.parse(PROJECT / 'config' / 'chromium-offline.wsb').getroot()
        project = ET.parse(PROJECT / 'config' / 'chromium-offline-project.wsb').getroot()
        self.assertEqual([(x.tag, x.text) for x in original if x.tag != 'MappedFolders'],
                         [(x.tag, x.text) for x in project if x.tag != 'MappedFolders'])
        def mappings(root):
            return [{x.tag: x.text for x in mapping} for mapping in root.findall('./MappedFolders/MappedFolder')]
        old, new = mappings(original), mappings(project)
        self.assertEqual(new[:len(old)], old)
        self.assertEqual(new[len(old):], [
            {'HostFolder': str(PROJECT / 'app'), 'SandboxFolder': r'C:\SunnyAIReels\app', 'ReadOnly': 'true'},
            {'HostFolder': str(PROJECT / 'config'), 'SandboxFolder': r'C:\SunnyAIReels\config', 'ReadOnly': 'true'},
        ])
        self.assertTrue(all(row['ReadOnly'] == 'true' for row in new))
        self.assertFalse(any(row['HostFolder'] == str(PROJECT) for row in new))
        self.assertIsNone(project.find('LogonCommand'))
        self.assertEqual(project.findtext('Networking'), 'Disable')


@unittest.skipUnless(os.name == 'nt' and POWERSHELL, 'Requires installed Windows PowerShell')
class SandboxLauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.chrome = self.base / 'browser' / 'chrome.exe'
        self.chrome.parent.mkdir()
        self.chrome.write_bytes(b'not executable; must never launch')
        self.local = self.base / 'local'
        self.local.mkdir()
        self.session = self.local / 'SunnyAIReels'
        self.environment = dict(os.environ, USERNAME='WDAGUtilityAccount', LOCALAPPDATA=str(self.local))
        self.packages = Path(sys.executable).resolve().parents[1] / 'Lib' / 'site-packages'

    def run_script(self, *options, packages=None):
        self.assertTrue(SCRIPT.is_file(), 'Launcher must exist before execution')
        return subprocess.run([
            POWERSHELL, '-NoProfile', '-NonInteractive', '-File', str(SCRIPT),
            '-ProjectRoot', str(PROJECT), '-PythonExecutable', sys.executable,
            '-PackagesRoot', str(packages or self.packages), '-ChromiumExecutable', str(self.chrome),
            '-SessionRoot', str(self.session), *options,
        ], env=self.environment, capture_output=True, text=True, encoding='utf-8', timeout=40)

    def test_powershell_parser_accepts_script(self):
        self.assertTrue(SCRIPT.is_file())
        code = '$errorsFound=$null; $tokens=$null; [void][System.Management.Automation.Language.Parser]::ParseFile($args[0],[ref]$tokens,[ref]$errorsFound); if ($errorsFound.Count) { exit 1 }'
        # A positional path is passed as data through the environment, not shell source.
        code = code.replace('$args[0]', '$env:SUNNY_TEST_SCRIPT')
        result = subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-Command', code],
                                env=dict(self.environment, SUNNY_TEST_SCRIPT=str(SCRIPT)),
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_host_prepare_imports_modules_and_creates_no_storage_or_bytecode(self):
        def snapshot():
            return {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                    for folder in (PROJECT / 'app', PROJECT / 'config')
                    for path in folder.rglob('*') if path.is_file()}
        before = snapshot()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout)
        self.assertEqual(info['mode'], 'prepare_only')
        self.assertEqual(info['profile_root'], 'sandbox_local')
        self.assertTrue(info['playwright_installed'])
        self.assertEqual(info['launch_settings']['executable_path'], str(self.chrome))
        self.assertFalse(info['browser_started'])
        self.assertFalse(self.session.exists())
        self.assertEqual(snapshot(), before)

    def test_open_blank_requires_separate_explicit_approval(self):
        result = self.run_script('-OpenBlank')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('BROWSER_LAUNCH_APPROVAL_REQUIRED', result.stdout + result.stderr)
        self.assertFalse(self.session.exists())

    def test_approval_switch_alone_never_launches(self):
        result = self.run_script('-ApproveBrowserLaunch')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('OPEN_BLANK_REQUIRED', result.stdout + result.stderr)
        self.assertFalse(self.session.exists())

    def test_host_identity_is_refused(self):
        self.environment['USERNAME'] = 'host_user'
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SANDBOX_SESSION_REQUIRED', result.stdout + result.stderr)
        self.assertFalse(self.session.exists())

    def test_missing_chromium_is_refused(self):
        self.chrome.unlink()
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('CHROMIUM_EXECUTABLE_INVALID', result.stdout + result.stderr)
        self.assertFalse(self.session.exists())

    def test_import_failure_returns_child_exit_code_without_traceback(self):
        packages = self.base / 'empty_packages'
        node = packages / 'playwright' / 'driver' / 'node.exe'
        node.parent.mkdir(parents=True)
        node.write_bytes(b'not executable')
        result = self.run_script(packages=packages)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('SANDBOX_IMPORT_CHECK_FAILED', result.stdout + result.stderr)
        self.assertNotIn('Traceback', result.stdout + result.stderr)
        self.assertFalse(self.session.exists())

    def test_nonlocal_inputs_are_rejected_before_any_filesystem_probe(self):
        # Mock filesystem commands so synthetic UNC values cannot be touched,
        # even if the launcher regresses. Parameters are JSON data, not code.
        code = '''
function global:Test-Path { throw 'FILESYSTEM_PROBED' }
function global:Get-Item { throw 'FILESYSTEM_PROBED' }
$parameters = @{}
($env:SUNNY_TEST_PARAMETERS | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $parameters[$_.Name] = $_.Value }
& $env:SUNNY_TEST_SCRIPT @parameters
exit $LASTEXITCODE
'''
        defaults = dict(ProjectRoot=str(PROJECT), PythonExecutable=sys.executable,
                        PackagesRoot=str(self.packages), ChromiumExecutable=str(self.chrome),
                        SessionRoot=str(self.session))
        cases = [(name, r'\\invalid.example\share\runtime') for name in defaults]
        cases += [('ProjectRoot', 'relative'), ('PythonExecutable', r'\\?\C:\runtime\python.exe'),
                  ('SessionRoot', str(self.local / 'SunnyAIReels' / '..' / 'escape'))]
        for name, value in cases:
            with self.subTest(name=name, value=value):
                parameters = dict(defaults, **{name: value})
                environment = dict(self.environment, SUNNY_TEST_SCRIPT=str(SCRIPT),
                                   SUNNY_TEST_PARAMETERS=json.dumps(parameters))
                result = subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-Command', code],
                                        env=environment, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('SANDBOX_LOCAL_PATH_REQUIRED', result.stdout + result.stderr)
        self.assertFalse(self.session.exists())

    def test_redirected_source_is_rejected_before_python_execution(self):
        link = self.base / 'source_link'
        code = 'New-Item -ItemType Junction -Path $env:SUNNY_TEST_LINK -Value $env:SUNNY_TEST_TARGET | Out-Null'
        result = subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-Command', code],
                                env=dict(self.environment, SUNNY_TEST_LINK=str(link), SUNNY_TEST_TARGET=str(PROJECT)),
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Point Python at the non-executable fixture: executing it must fail
        # differently, so a redirect error proves validation happened first.
        parameters = dict(ProjectRoot=str(link), PythonExecutable=str(self.chrome),
                          PackagesRoot=str(self.packages), ChromiumExecutable=str(self.chrome),
                          SessionRoot=str(self.session))
        invoke = '''
$parameters = @{}
($env:SUNNY_TEST_PARAMETERS | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $parameters[$_.Name] = $_.Value }
& $env:SUNNY_TEST_SCRIPT @parameters
exit $LASTEXITCODE
'''
        result = subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-Command', invoke],
                                env=dict(self.environment, SUNNY_TEST_SCRIPT=str(SCRIPT),
                                         SUNNY_TEST_PARAMETERS=json.dumps(parameters)),
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SANDBOX_PATH_REDIRECT_DISABLED', result.stdout + result.stderr)
        self.assertFalse(self.session.exists())


if __name__ == '__main__':
    unittest.main()
