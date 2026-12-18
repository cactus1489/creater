"""Diagnostic policy/fixture tests; no real ACL changes, network or Chromium."""
import importlib.util
import base64
from contextlib import ExitStack
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

SCRIPT = Path(__file__).resolve().parents[1]/'config/check_sandbox_security_recovery.py'


def module():
    spec = importlib.util.spec_from_file_location('security_recovery_check', SCRIPT)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


class SandboxSecurityRecoveryTests(unittest.TestCase):
    def snapshot_run(self, first_error=None, second_error=None):
        check = module()
        snapshot=dict(ok=True,wsb_sha256='a'*64,
            wsb=dict(networking='Disable',all_mappings_read_only=True),adapters=[],default_routes=[])
        calls=[]
        def collect(path, *, diagnostics=None):
            calls.append(path)
            error = first_error if len(calls)==1 else second_error
            if diagnostics is not None:
                diagnostics.update(pid=len(calls),ok=error is None,last_completed_stage='json_output')
            if error: raise error
            return dict(snapshot)
        def seed(root, **kwargs):
            target=root/'seed.json'; target.write_bytes(b'fixed')
            return SimpleNamespace(store=SimpleNamespace(path=target))
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ,{'LOCALAPPDATA':directory}))
            stack.enter_context(patch.object(check,'identity'))
            stack.enter_context(patch.object(check.NET,'_security_snapshot',side_effect=collect))
            for name in ('acl_check','integration_check','path_checks','raw_checks'):
                stack.enter_context(patch.object(check,name,return_value={'name':name,'status':'passed'}))
            stack.enter_context(patch.object(check,'fixture',side_effect=seed))
            stack.enter_context(patch.object(check,'PHASES',()))
            stack.enter_context(patch('socket.socket',side_effect=AssertionError('network')))
            stack.enter_context(patch('subprocess.Popen',side_effect=AssertionError('process')))
            stack.enter_context(patch('sys.stdout',new_callable=StringIO))
            report=check.run()
            saved=json.loads(Path(report['evidence_file']).read_text())
            self.assertEqual(report,saved)
        return report,calls

    def test_first_snapshot_timeout_stays_null_after_second_success(self):
        report,calls=self.snapshot_run(subprocess.TimeoutExpired('powershell',15))
        self.assertIsNone(report['security_before'])
        self.assertIn('security_before_error',report)
        self.assertEqual(report['security_before_error']['type'],'TimeoutExpired')
        self.assertEqual(report['security_before_error']['timeout_seconds'],15)
        self.assertTrue(report['security_after']['ok'])
        self.assertEqual(len(calls),2)
        self.assertFalse(report['security_unchanged'])
        self.assertEqual(report['exit_code'],1)
        self.assertEqual([r['name'] for r in report['results']],['preflight_or_setup'])

    def test_different_timing_and_pid_do_not_change_security_comparison(self):
        report,_=self.snapshot_run()
        self.assertIn('security_before_diagnostics',report)
        self.assertNotEqual(report['security_before_diagnostics'],report['security_after_diagnostics'])
        self.assertTrue(report['security_unchanged'])
        self.assertEqual(report['exit_code'],0)
        self.assertIsNone(report['security_before_error'])

    def test_second_snapshot_failure_cannot_preserve_success(self):
        report,_=self.snapshot_run(second_error=PermissionError('private path'))
        self.assertTrue(report['security_before']['ok'])
        self.assertIsNone(report['security_after'])
        self.assertEqual(report['security_after_error']['type'],'PermissionError')
        self.assertFalse(report['security_unchanged'])
        self.assertEqual(report['exit_code'],1)
        self.assertNotIn('private path',json.dumps(report))

    def test_host_invocation_is_denied_without_creating_work(self):
        with tempfile.TemporaryDirectory() as directory:
            run = subprocess.run([sys.executable, '-B', str(SCRIPT), '--security-recovery-test',
                '--approve-local-diagnostics'], cwd=directory, capture_output=True, text=True, timeout=15)
            self.assertEqual(run.returncode, 1)
            self.assertEqual(json.loads(run.stdout)['code'], 'SANDBOX_REQUIRED')
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_reference_read_has_no_network_or_process_side_effect(self):
        check = module()
        with patch('socket.socket', side_effect=AssertionError('network')), \
             patch('subprocess.Popen', side_effect=AssertionError('process')):
            reference = check.read_reference(SCRIPT.with_name('chromium-offline-project.wsb'))
        self.assertEqual(reference['settings']['Networking'], 'Disable')
        self.assertEqual(reference['settings']['MemoryInMB'], '4096')
        self.assertTrue(reference['all_read_only'])
        self.assertEqual(len(reference['sha256']), 64)

    def test_settings_mismatch_rejected_without_changing_file(self):
        check = module()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'test.wsb'
            raw = b'<Configuration><Networking>Enable</Networking></Configuration>'
            path.write_bytes(raw)
            with self.assertRaises(ValueError): check.read_reference(path)
            self.assertEqual(path.read_bytes(), raw)

    def test_exposure_and_skipped_are_not_security_success(self):
        check = module()
        for status, expected in (('failed',1), ('exposure_observed',2), ('not_performed',3),
                                 ('inconclusive',3), ('passed',0)):
            with self.subTest(status=status):
                self.assertEqual(check.result_code([{'status':status}], unchanged=True), expected)
        self.assertEqual(check.result_code([{'status':'passed'}], unchanged=False), 1)
        self.assertEqual(check.result_code([], unchanged=True), 3)

    def test_acl_query_failure_is_not_empty_success(self):
        check = module()
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(check, 'powershell', side_effect=PermissionError(5,'denied')):
                result = check.acl_check(Path(directory))
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['error_type'], 'PermissionError')

    def test_anonymous_identity_is_not_claimed_as_another_local_account(self):
        check = module()
        payload = dict(applied=True, protected=True, inherited=True, allowed_read=True,
            allowed_write=True, anonymous_sid='S-1-5-7', anonymous_read_error=5,
            anonymous_write_error=5, fail_closed_observed=True)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(check, 'powershell', return_value=payload):
            result = check.acl_check(Path(directory))
        self.assertEqual(result['status'], 'passed')
        self.assertFalse(result['different_authenticated_account_tested'])
        payload['anonymous_read_error'] = 0
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(check, 'powershell', return_value=payload):
            self.assertEqual(check.acl_check(Path(directory))['status'], 'failed')

    def test_anonymous_probe_unavailable_is_not_a_pass(self):
        check = module()
        payload = dict(applied=True, protected=True, inherited=True, allowed_read=True,
            allowed_write=True, anonymous_unavailable=True, fail_closed_observed=True)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(check, 'powershell', return_value=payload):
            self.assertEqual(check.acl_check(Path(directory))['status'], 'not_performed')

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell parser/compiler required')
    def test_acl_powershell_and_csharp_compile_without_running_acl_actions(self):
        check = module()
        csharp = check.ACL_SCRIPT.split("Add-Type -TypeDefinition @'\n",1)[1].split("\n'@",1)[0]
        source = base64.b64encode(check.ACL_SCRIPT.encode('utf-16-le')).decode()
        code = base64.b64encode(csharp.encode('utf-16-le')).decode()
        command = ("$ErrorActionPreference='Stop'; $t=$null;$e=$null;"
            "$s=[Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('"+source+"'));"
            "[Management.Automation.Language.Parser]::ParseInput($s,[ref]$t,[ref]$e)|Out-Null;"
            "if($e.Count){throw 'SCRIPT_PARSE_FAILED'};"
            "Add-Type -TypeDefinition ([Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('"+code+"')));"
            "Write-Output 'PARSE_COMPILE_OK'")
        shell = Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
        with tempfile.TemporaryDirectory() as directory:
            run = subprocess.run([str(shell),'-NoProfile','-NonInteractive','-Command',command],
                capture_output=True,text=True,timeout=25,creationflags=subprocess.CREATE_NO_WINDOW,
                env=dict(os.environ,TEMP=directory,TMP=directory))
        self.assertEqual(run.returncode,0,run.stderr)
        self.assertIn('PARSE_COMPILE_OK',run.stdout)

    def test_fixture_uses_real_public_internal_contract_only(self):
        check = module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch('socket.socket', side_effect=AssertionError('network')), \
                 patch('subprocess.Popen', side_effect=AssertionError('process')):
                fixture = check.fixture(root, create=True)
                result = fixture.controller.execute(fixture.request)
                self.assertEqual(result.status, 'internal_consumed')
                self.assertFalse(result.executed); self.assertFalse(result.submission_allowed)
                reopened = check.fixture(root, create=False)
                self.assertEqual(reopened.controller.execute(reopened.request).status, 'already_consumed')
                self.assertEqual(reopened.store.verify_integrity().consumption_count, 1)

    def test_port_and_controller_state_contract_is_preserved(self):
        check = module()
        with tempfile.TemporaryDirectory() as directory, \
             patch('socket.socket', side_effect=AssertionError('network')), \
             patch('subprocess.Popen', side_effect=AssertionError('process')):
            result = check.integration_check(Path(directory).resolve()/'integration')
        self.assertEqual(result['status'], 'passed')
        self.assertTrue(result['port_blocked_after_consumption'])
        self.assertFalse(result['browser_executed'])
        self.assertEqual(result['consumption_count'], 1)

    def test_unconsumed_recovery_does_not_consume(self):
        check = module()
        with tempfile.TemporaryDirectory() as directory:
            fixture = check.fixture(Path(directory).resolve(), create=True)
            with patch.object(fixture.store, 'consume_attempt', side_effect=OSError('before commit')):
                fixture.controller.execute(fixture.request)
            with patch.object(fixture.store, 'consume_attempt', side_effect=AssertionError('reconsume')):
                result = check.recover_observation(fixture, 'during_write')
            self.assertEqual(result['status'], 'passed')
            self.assertFalse(result['attempt_consumed'])
            self.assertEqual(fixture.ledger.balance().reserved, '2')

    def test_consumed_recovery_repairs_link_without_reconsume(self):
        check = module()
        with tempfile.TemporaryDirectory() as directory:
            fixture = check.fixture(Path(directory).resolve(), create=True)
            with patch.object(fixture.coordinator, 'mark_execution_consumed', side_effect=OSError('lost ack')):
                fixture.controller.execute(fixture.request)
            with patch.object(fixture.store, 'consume_attempt', side_effect=AssertionError('reconsume')):
                result = check.recover_observation(fixture, 'after_commit')
            self.assertEqual(result['status'], 'passed')
            self.assertTrue(result['attempt_consumed'])
            self.assertEqual(result['consumption_count'], 1)


if __name__ == '__main__': unittest.main()
