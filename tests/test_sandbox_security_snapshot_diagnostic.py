"""No real PowerShell, CIM queries, sockets or Sandbox execution on the host."""
from contextlib import ExitStack, redirect_stdout
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location('snapshot_diagnostic',
    Path(__file__).resolve().parents[1]/'config'/'diagnose_sandbox_security_snapshot.py')
diag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diag)


def events(stage, *, partial=False, error=False):
    rows = [dict(event='boot',pid=4321,startup_ms=12.5)]
    if stage != 'powershell_startup':
        rows.append(dict(event='begin',pid=4321,phase='module_import'))
        if partial:
            return rows
        rows.append(dict(event='end',pid=4321,phase='module_import',elapsed_ms=3.0))
    if stage in ('get_netadapter','get_netroute'):
        rows.append(dict(event='begin',pid=4321,phase='query'))
        if error:
            rows.append(dict(event='error',pid=4321,phase='query',message='CIM diagnostic error'))
            return rows
        rows.append(dict(event='end',pid=4321,phase='query',elapsed_ms=7.0,result_count=0,data=[]))
    rows.append(dict(event='complete',pid=4321))
    return rows


class Process:
    pid = 4321
    def __init__(self, waits, kill_error=None):
        self.waits,self.kill_error,self.returncode,self.kills,self.wait_timeouts = list(waits),kill_error,None,0,[]
    def wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        value = self.waits.pop(0)
        if value == 'timeout':
            raise subprocess.TimeoutExpired('owned powershell',timeout)
        if isinstance(value,Exception):
            raise value
        self.returncode = value
        return value
    def poll(self):
        return self.returncode
    def kill(self):
        self.kills += 1
        if self.kill_error:
            raise self.kill_error


class SnapshotDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        for name in ('socket.socket','socket.create_connection','socket.getaddrinfo','subprocess.Popen'):
            self.stack.enter_context(patch(name,side_effect=AssertionError('NO_REAL_PROCESS_OR_NETWORK')))

    def worker(self, stage, *, rows=None, waits=(0,), stderr=b'', kill_error=None):
        process = Process(waits,kill_error)
        emitted = events(stage) if rows is None else rows
        factory = Mock()
        def launch(args, **kwargs):
            payload = ''.join(diag.PREFIX+json.dumps(row)+'\n' for row in emitted).encode()
            kwargs['stdout'].write(payload)
            kwargs['stdout'].flush()
            kwargs['stderr'].write(stderr)
            kwargs['stderr'].flush()
            return process
        factory.side_effect = launch
        record = diag._run_stage(stage,self.root,Path('C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'),
                                 popen_factory=factory)
        return record,process,factory

    def test_all_five_stages_keep_separate_process_results_and_timings(self):
        stages = ('powershell_startup','netadapter_import','get_netadapter','nettcpip_import','get_netroute')
        for stage in stages:
            with self.subTest(stage=stage):
                row,process,factory = self.worker(stage)
                self.assertEqual(row['status'],'completed')
                self.assertEqual(row['pid'],4321)
                self.assertEqual(row['exit_code'],0)
                self.assertEqual(row['startup_ms'],12.5)
                self.assertTrue(row['termination']['confirmed_exited'])
                self.assertEqual(process.kills,0)
                self.assertEqual(process.wait_timeouts,[15])
                self.assertTrue(factory.call_args.kwargs['stdout'] is not subprocess.PIPE)
                if stage.startswith('get_'):
                    self.assertEqual(row['module_load_ms'],3.0)
                    self.assertEqual(row['duration_ms'],7.0)
                    self.assertEqual(row['result_count'],0)
                    self.assertEqual(row['result'],[])

    def test_module_timeout_keeps_partial_stdout_stderr_and_kills_only_owned_process(self):
        row,process,_ = self.worker('get_netadapter',rows=events('get_netadapter',partial=True),
            waits=('timeout',1),stderr=b'partial module error\n')
        self.assertEqual(row['status'],'timeout')
        self.assertTrue(row['timed_out'])
        self.assertEqual(row['exception']['type'],'TimeoutExpired')
        self.assertEqual(row['last_observed_phase'],'module_import')
        self.assertIsNone(row['duration_ms'])
        self.assertIsNone(row['result'])
        self.assertIn('partial module error',row['stderr'])
        self.assertIn('module_import',row['stdout'])
        self.assertEqual(process.kills,1)
        self.assertEqual(process.wait_timeouts,[15,3])
        self.assertTrue(row['termination']['confirmed_exited'])

    def test_query_timeout_is_distinct_from_module_import_timeout(self):
        rows = events('get_netroute')[:-2]
        row,_,_ = self.worker('get_netroute',rows=rows,waits=('timeout',1))
        self.assertEqual(row['last_observed_phase'],'query')
        self.assertEqual(row['module_load_ms'],3.0)
        self.assertIsNone(row['duration_ms'])
        self.assertIsNone(row['result'])

    def test_nonzero_exit_and_query_error_are_not_empty_success(self):
        row,_,_ = self.worker('get_netroute',rows=events('get_netroute',error=True),waits=(1,),
                              stderr=b'actual query error')
        self.assertEqual(row['status'],'failed')
        self.assertEqual(row['exit_code'],1)
        self.assertIsNone(row['result'])
        self.assertIsNone(row['duration_ms'])
        self.assertEqual(row['stderr'],'actual query error')

    def test_exit_zero_without_complete_protocol_is_not_success(self):
        row,_,_ = self.worker('netadapter_import',rows=events('netadapter_import',partial=True))
        self.assertEqual(row['status'],'protocol_error')
        self.assertIsNone(row['duration_ms'])

    def test_timeout_remains_failure_even_if_process_exits_zero_during_cleanup(self):
        row,process,_ = self.worker('netadapter_import',waits=('timeout',0))
        self.assertEqual(row['exit_code'],0)
        self.assertEqual(row['status'],'timeout')
        self.assertTrue(row['timed_out'])

    def test_kill_failure_and_cleanup_timeout_remain_explicit(self):
        row,process,_ = self.worker('nettcpip_import',rows=events('nettcpip_import',partial=True),
            waits=('timeout','timeout'),kill_error=PermissionError('termination denied'))
        self.assertEqual(row['status'],'cleanup_failed')
        self.assertFalse(row['termination']['confirmed_exited'])
        self.assertEqual(row['termination']['error']['type'],'PermissionError')
        self.assertIsNone(row['exit_code'])
        self.assertEqual(process.kills,1)

    def test_launch_failure_has_no_pid_or_fake_exit_code(self):
        row = diag._run_stage('powershell_startup',self.root,Path('C:/missing/powershell.exe'),
                             popen_factory=Mock(side_effect=FileNotFoundError('missing')))
        self.assertEqual(row['status'],'launch_failed')
        self.assertIsNone(row['pid'])
        self.assertIsNone(row['exit_code'])

    def test_capture_is_bounded_but_raw_logs_remain_available(self):
        row,_,_ = self.worker('powershell_startup',stderr=b'x'*(diag.CAPTURE_LIMIT+1))
        self.assertTrue(row['stderr_truncated'])
        self.assertEqual(Path(row['stderr_file']).stat().st_size,diag.CAPTURE_LIMIT+1)
        self.assertLessEqual(len(row['stderr']),diag.CAPTURE_LIMIT)

    def test_unknown_stage_never_starts_a_process(self):
        factory = Mock()
        with self.assertRaises(ValueError):
            diag._run_stage('arbitrary command',self.root,Path('C:/missing.exe'),popen_factory=factory)
        factory.assert_not_called()

    def test_worker_script_uses_only_fixed_read_queries_and_explicit_stock_modules(self):
        adapter = diag._script('get_netadapter')
        routes = diag._script('get_netroute')
        self.assertIn('Import-Module',adapter)
        self.assertIn('NetAdapter.psd1',adapter)
        self.assertIn('Get-NetAdapter -IncludeHidden',adapter)
        self.assertIn('NetTCPIP.psd1',routes)
        self.assertIn('Get-NetRoute -PolicyStore ActiveStore',routes)
        for script in (adapter,routes):
            self.assertIn('[Console]::Out.Flush()',script)
            for forbidden in ('Stop-Process','taskkill','Set-Net','Enable-Net','Invoke-WebRequest','http://','https://'):
                self.assertNotIn(forbidden,script)

    def test_host_cli_cannot_launch_or_write(self):
        before = set(self.root.iterdir())
        with patch.dict(os.environ,{'USERNAME':'ordinary_host_user','LOCALAPPDATA':str(self.root)}), \
             patch.object(diag,'_run_stage') as run,redirect_stdout(StringIO()):
            self.assertEqual(diag.main([]),1)
            self.assertEqual(diag.main(['--snapshot-diagnostics']),1)
        run.assert_not_called()
        self.assertEqual(before,set(self.root.iterdir()))

    def test_cleanup_failure_stops_remaining_workers(self):
        failed = dict(stage='powershell_startup',status='cleanup_failed',pid=4321,
                      termination=dict(confirmed_exited=False))
        with patch.dict(os.environ,{'USERNAME':'WDAGUtilityAccount','LOCALAPPDATA':str(self.root)}), \
             patch.object(diag,'_shell',return_value=Path('C:/Windows/powershell.exe')), \
             patch.object(diag,'_run_stage',return_value=failed) as run:
            report = diag.diagnose()
        self.assertFalse(report['ok'])
        self.assertEqual(run.call_count,1)
        self.assertEqual(len(report['stages']),5)
        self.assertTrue(all(row['status']=='not_run' for row in report['stages'][1:]))
        self.assertFalse(report['network_probe_executed'])
        self.assertEqual(report['security_verdict'],'not_evaluated')


if __name__ == '__main__':
    unittest.main()
