"""No real host connections. Every network result uses an injected socket."""
from contextlib import ExitStack, redirect_stdout
import base64
import importlib.util
import inspect
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location('sandbox_network_block_check',
    Path(__file__).resolve().parents[1]/'config'/'check_sandbox_network_block.py')
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def wsa(code):
    error = OSError(code, 'secret text must not be logged')
    error.winerror = code
    return error


class Socket:
    def __init__(self, error=None, response=b'HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n'):
        self.error, self.response = error, response
        self.connections, self.sent, self.closed, self.timeout = [], [], False, None
    def settimeout(self, value):
        self.timeout = value
    def connect(self, address):
        self.connections.append(address)
        if self.error:
            raise self.error
    def sendall(self, data):
        self.sent.append(data)
    def makefile(self, mode):
        return BytesIO(self.response)
    def close(self):
        self.closed = True


def state():
    return dict(ok=True, wsb_sha256='a'*64,
        wsb=dict(networking='Disable', all_mappings_read_only=True),
        adapters=[], default_routes=[])


class NetworkBlockTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ('socket.socket', 'socket.create_connection', 'socket.getaddrinfo'):
            self.stack.enter_context(patch(name, side_effect=AssertionError('REAL_HOST_NETWORK_FORBIDDEN')))
        self.temp = self.stack.enter_context(tempfile.TemporaryDirectory())

    def blocked(self, protocol='http', code=10051):
        sock = Socket(wsa(code))
        row = check._probe(protocol, socket_factory=lambda *args:sock)
        return row, sock

    def run_check(self, before=None, after=None, rows=None):
        snapshots = [state() if before is None else before, state() if after is None else after]
        if rows is None:
            rows = [self.blocked('http')[0], self.blocked('https')[0]]
        with patch.dict(os.environ, {'USERNAME':'WDAGUtilityAccount', 'LOCALAPPDATA':self.temp}), \
             patch.object(check, '_security_snapshot', side_effect=snapshots), \
             patch.object(check, '_probe', side_effect=rows) as probe:
            report = check.run_check(approved=True)
        return report, probe

    def test_native_connect_errors_are_recorded_for_both_fixed_ports(self):
        for protocol, port in (('http',80),('https',443)):
            with self.subTest(protocol=protocol):
                row, sock = self.blocked(protocol)
                self.assertEqual(sock.connections, [('1.1.1.1',port)])
                self.assertTrue(row['request_api_invoked'])
                self.assertTrue(row['tcp_connect_attempted'])
                self.assertFalse(row['tcp_connected'])
                self.assertFalse(row['http_request_sent'])
                self.assertTrue(row['os_block_observed'])
                self.assertEqual(row['error']['winerror'],10051)
                self.assertEqual(row['error']['phase'],'tcp_connect')
                self.assertTrue(sock.closed)
                self.assertEqual(sock.sent,[])
                self.assertNotIn('secret',json.dumps(row))

    def test_absent_adapters_and_routes_cannot_replace_actual_probe_evidence(self):
        skipped = [check._not_run(p, 'not_dispatched') for p in ('http','https')]
        report, _ = self.run_check(rows=skipped)
        self.assertFalse(report['ok'])
        self.assertFalse(report['targets_os_block_observed'])

    def test_socket_creation_error_does_not_count_as_connect_attempt(self):
        row = check._probe('http',socket_factory=Mock(side_effect=wsa(10051)))
        self.assertFalse(row['tcp_connect_attempted'])
        self.assertFalse(row['os_block_observed'])

    def test_timeout_refusal_dns_and_unknown_errors_are_not_passed(self):
        errors = [TimeoutError('timeout'), wsa(10060), wsa(10061),
                  socket.gaierror(11001,'dns'), wsa(10049), RuntimeError('secret')]
        for error in errors:
            with self.subTest(error=type(error).__name__,code=getattr(error,'errno',None)):
                sock = Socket(error)
                row = check._probe('http',socket_factory=lambda *args:sock)
                self.assertFalse(row['os_block_observed'])
                self.assertNotIn('secret',json.dumps(row))

    def test_only_connect_stage_winsock_denials_are_accepted(self):
        for code in (10013,10050,10051,10065):
            row, _ = self.blocked(code=code)
            self.assertTrue(row['os_block_observed'])

    def test_non_os_exception_with_forged_error_codes_is_not_blocking(self):
        error = RuntimeError('secret')
        error.errno = error.winerror = 10051
        row = check._probe('http',socket_factory=lambda *args:Socket(error))
        self.assertFalse(row['os_block_observed'])

    def test_http_response_is_reachable_even_for_error_status(self):
        sock = Socket(response=b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n')
        row = check._probe('http',socket_factory=lambda *args:sock)
        self.assertTrue(row['tcp_connected'])
        self.assertTrue(row['http_request_sent'])
        self.assertEqual(row['http_status'],403)
        self.assertEqual(row['outcome'],'network_reachable')
        self.assertFalse(row['os_block_observed'])
        request = b''.join(sock.sent)
        self.assertTrue(request.startswith(b'HEAD / HTTP/1.1\r\n'))
        self.assertNotIn(b'Cookie:',request)
        self.assertNotIn(b'Authorization:',request)

    def test_tls_certificate_error_after_connect_is_not_blocking(self):
        sock = Socket()
        tls = Mock()
        tls.wrap_socket.side_effect = ssl.SSLCertVerificationError('test certificate failure')
        row = check._probe('https',socket_factory=lambda *args:sock,context_factory=lambda:tls)
        self.assertTrue(row['tcp_connected'])
        self.assertTrue(row['tls_handshake_attempted'])
        self.assertEqual(row['outcome'],'network_reachable')
        self.assertFalse(row['os_block_observed'])
        self.assertFalse(row['http_request_sent'])
        tls.wrap_socket.assert_called_once_with(sock,server_hostname='1.1.1.1')

    def test_https_success_is_not_blocking(self):
        sock = Socket()
        tls = Mock(wrap_socket=Mock(return_value=sock))
        row = check._probe('https',socket_factory=lambda *args:sock,context_factory=lambda:tls)
        self.assertTrue(row['tls_established'])
        self.assertEqual(row['http_status'],204)
        self.assertFalse(row['os_block_observed'])

    def test_error_after_tcp_success_cannot_be_reclassified_as_blocked(self):
        sock = Socket()
        sock.sendall = Mock(side_effect=wsa(10051))
        row = check._probe('http',socket_factory=lambda *args:sock)
        self.assertTrue(row['tcp_connected'])
        self.assertFalse(row['os_block_observed'])

    def test_proxy_environment_is_ignored_and_dns_is_never_called(self):
        with patch.dict(os.environ, {'HTTP_PROXY':'http://not-used.invalid:9999',
                                   'HTTPS_PROXY':'http://not-used.invalid:9999'}):
            row, sock = self.blocked()
        self.assertTrue(row['os_block_observed'])
        self.assertEqual(sock.connections,[('1.1.1.1',80)])

    def test_other_protocols_or_targets_are_not_supported(self):
        factory = Mock()
        with self.assertRaises(ValueError):
            check._probe('https://other.invalid',socket_factory=factory)
        factory.assert_not_called()

    def test_both_protocols_are_attempted_independently_and_evidence_saved(self):
        report, probe = self.run_check()
        self.assertTrue(report['ok'])
        self.assertTrue(report['targets_os_block_observed'])
        self.assertEqual([call.args[0] for call in probe.call_args_list],['http','https'])
        self.assertEqual([r['port'] for r in report['probes']],[80,443])
        self.assertTrue(report['security_unchanged'])
        self.assertFalse(report['proves_all_external_network_blocked'])
        saved = json.loads(Path(report['evidence_file']).read_text())
        self.assertEqual(saved,report)

    def test_one_reachable_protocol_fails_but_other_protocol_still_runs(self):
        http,_ = self.blocked()
        sock = Socket()
        tls = Mock(wrap_socket=Mock(side_effect=ssl.SSLCertVerificationError('test')))
        https = check._probe('https',socket_factory=lambda *args:sock,context_factory=lambda:tls)
        report, probe = self.run_check(rows=[http,https])
        self.assertFalse(report['ok'])
        self.assertEqual(report['code'],'NETWORK_REACHABLE')
        self.assertEqual(probe.call_count,2)

    def test_two_http_rows_cannot_claim_independent_https_verification(self):
        http,_ = self.blocked('http')
        report,_ = self.run_check(rows=[http,dict(http)])
        self.assertFalse(report['ok'])
        self.assertFalse(report['targets_os_block_observed'])

    def test_preflight_active_adapter_or_route_refuses_before_requests(self):
        for fields in (dict(adapters=[dict(if_index=1,status='Up')]),
                       dict(default_routes=[dict(if_index=1,destination_prefix='0.0.0.0/0')])):
            with self.subTest(fields=fields):
                before = {**state(),**fields}
                report, probe = self.run_check(before=before)
                self.assertFalse(report['ok'])
                self.assertEqual(report['code'],'SECURITY_PREFLIGHT_FAILED')
                probe.assert_not_called()
                self.assertEqual(len(report['probes']),2)
                self.assertTrue(all(not r['tcp_connect_attempted'] for r in report['probes']))

    def test_changed_wsb_or_network_state_fails_after_attempts(self):
        for after in ({**state(),'wsb_sha256':'b'*64},
                      {**state(),'adapters':[dict(if_index=2,status='Up')]}):
            with self.subTest(after=after):
                report, probe = self.run_check(after=after)
                self.assertFalse(report['ok'])
                self.assertEqual(report['code'],'SECURITY_CHANGED')
                self.assertEqual(probe.call_count,2)

    def test_snapshot_failure_never_becomes_blocking_evidence(self):
        with patch.dict(os.environ,{'USERNAME':'WDAGUtilityAccount','LOCALAPPDATA':self.temp}), \
             patch.object(check,'_security_snapshot',side_effect=OSError('secret')), \
             patch.object(check,'_probe') as probe:
            report = check.run_check(approved=True)
        self.assertFalse(report['ok'])
        probe.assert_not_called()
        self.assertNotIn('secret',json.dumps(report))

    def test_snapshot_diagnostics_are_saved_separately_from_security_state(self):
        count = 0
        def collect(path, *, diagnostics):
            nonlocal count
            count += 1
            diagnostics.update(pid=count,worker_elapsed_ms=count*100)
            return state()
        with patch.object(check,'_security_snapshot',side_effect=collect):
            # run_check helper replaces the collector; call the real report path here.
            with patch.dict(os.environ,{'USERNAME':'WDAGUtilityAccount','LOCALAPPDATA':self.temp}), \
                 patch.object(check,'_probe',side_effect=[self.blocked('http')[0],self.blocked('https')[0]]):
                report=check.run_check(approved=True)
        self.assertTrue(report['ok'])
        self.assertTrue(report['security_unchanged'])
        self.assertNotEqual(report['security_before_diagnostics'],report['security_after_diagnostics'])
        self.assertIsNone(report['security_before_error'])
        self.assertEqual(json.loads(Path(report['evidence_file']).read_text()),report)

    def test_evidence_save_failure_is_not_a_success(self):
        with patch.object(check,'_write_report',side_effect=OSError('secret')):
            report,_ = self.run_check()
        self.assertFalse(report['ok'])
        self.assertEqual(report['code'],'EVIDENCE_SAVE_FAILED')
        self.assertTrue(report['targets_os_block_observed'])
        self.assertNotIn('secret',json.dumps(report))

    def test_interrupted_probe_records_unknown_instead_of_false_no_attempt(self):
        with patch.dict(os.environ,{'USERNAME':'WDAGUtilityAccount','LOCALAPPDATA':self.temp}), \
             patch.object(check,'_security_snapshot',side_effect=[state(),state()]), \
             patch.object(check,'_probe',side_effect=KeyboardInterrupt) as probe:
            report = check.run_check(approved=True)
        self.assertFalse(report['ok'])
        self.assertEqual(report['code'],'PROBE_INTERRUPTED')
        self.assertEqual(probe.call_count,1)
        self.assertIsNone(report['probes'][0]['tcp_connect_attempted'])
        self.assertFalse(report['probes'][1]['tcp_connect_attempted'])

    def test_security_snapshot_queries_only_adapter_and_route_state(self):
        path = Path(self.temp)/'query.wsb'
        path.write_text('<Configuration><Networking>Disable</Networking><MappedFolders>'
            '<MappedFolder><ReadOnly>true</ReadOnly></MappedFolder></MappedFolders></Configuration>')
        payload = dict(adapters=[dict(if_index=7,status='Disabled')],default_routes=[])
        with patch.dict(os.environ,{'SystemRoot':str(Path(self.temp)/'Windows')}), \
             patch.object(check.subprocess,'Popen',side_effect=lambda command,**kwargs:
                 SnapshotProcess(command, kwargs, payload=payload)) as run:
            snapshot = check._security_snapshot(path)
        self.assertEqual(snapshot['adapters'],payload['adapters'])
        command = run.call_args.args[0]
        self.assertIn('-NoProfile',command)
        self.assertIn('Get-NetAdapter',command[-1])
        self.assertIn('Get-NetRoute',command[-1])
        self.assertNotIn('Set-Net',command[-1])
        self.assertNotIn('Enable-Net',command[-1])

    def test_readonly_policy_and_dtd_cannot_be_relaxed(self):
        path = Path(self.temp)/'invalid.wsb'
        path.write_text('<Configuration><Networking>Disable</Networking><MappedFolders>'
            '<MappedFolder><ReadOnly>false</ReadOnly></MappedFolder></MappedFolders></Configuration>')
        with self.assertRaises(ValueError):
            check._read_wsb(path)
        path.write_text('<!DOCTYPE Configuration [<!ENTITY x "x">]><Configuration/>')
        with self.assertRaises(ValueError):
            check._read_wsb(path)

    def test_host_or_missing_approval_cannot_invoke_probe_or_create_reports(self):
        before = set(Path(self.temp).iterdir())
        with patch.dict(os.environ,{'USERNAME':'ordinary_host_user','LOCALAPPDATA':self.temp}), \
             patch.object(check,'_probe') as probe, redirect_stdout(StringIO()):
            self.assertEqual(check.main([]),1)
            self.assertEqual(check.main(['--network-block-test']),1)
            self.assertEqual(check.main(['--network-block-test','--approve-external-probe']),1)
        probe.assert_not_called()
        self.assertEqual(before,set(Path(self.temp).iterdir()))

    def test_wsb_policy_and_hash_are_read_without_modification(self):
        path = Path(self.temp)/'test.wsb'
        xml = (b'<Configuration><Networking>Disable</Networking>'
            b'<ClipboardRedirection>Enable</ClipboardRedirection><MappedFolders><MappedFolder>'
            b'<HostFolder>D:\\only</HostFolder><SandboxFolder>C:\\only</SandboxFolder>'
            b'<ReadOnly>true</ReadOnly></MappedFolder></MappedFolders></Configuration>')
        path.write_bytes(xml)
        result = check._read_wsb(path)
        self.assertEqual(result['settings']['networking'],'Disable')
        self.assertTrue(result['settings']['all_mappings_read_only'])
        self.assertEqual(path.read_bytes(),xml)
        path.write_bytes(xml.replace(b'Disable',b'Enable'))
        with self.assertRaises(ValueError):
            check._read_wsb(path)


SNAPSHOT_STAGES = ('powershell_startup','netadapter_import','get_netadapter',
                   'nettcpip_import','get_netroute','json_output')


def snapshot_events(stop=None):
    rows = []
    for index, stage in enumerate(SNAPSHOT_STAGES):
        rows.append(dict(event='begin',stage=stage,pid=456,
                         at_utc=f'2026-12-14T00:00:{index*2:02d}+00:00'))
        if stage == stop:
            break
        rows.append(dict(event='end',stage=stage,pid=456,elapsed_ms=1000,
                         at_utc=f'2026-12-14T00:00:{index*2+1:02d}+00:00'))
    return ''.join('SUNNY_SECURITY_SNAPSHOT '+json.dumps(row)+'\n' for row in rows).encode()


class SnapshotProcess:
    def __init__(self, command, streams, *, payload=None, raw=None, stderr=None,
                 timeout_stage=None, returncode=0, cleanup_fails=False):
        self.pid, self.returncode = 456, None
        self.timeout_stage, self.code = timeout_stage, returncode
        self.cleanup_fails, self.killed, self.waits = cleanup_fails, False, []
        streams['stdout'].write(raw if raw is not None else json.dumps(
            payload or dict(adapters=[dict(if_index=201,status='Not Present')],default_routes=[])).encode())
        streams['stderr'].write(stderr if stderr is not None else snapshot_events(timeout_stage))
    def wait(self, timeout):
        self.waits.append(timeout)
        if self.timeout_stage and (not self.killed or self.cleanup_fails):
            raise subprocess.TimeoutExpired('powershell', timeout)
        self.returncode = -9 if self.killed else self.code
        return self.returncode
    def kill(self): self.killed = True
    def poll(self): return self.returncode


class SecuritySnapshotTimingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'reference.wsb'
        self.path.write_text('<Configuration><Networking>Disable</Networking><MappedFolders>'
            '<MappedFolder><ReadOnly>true</ReadOnly></MappedFolder></MappedFolders></Configuration>')

    def collect(self, **options):
        self.diagnostics, self.processes = {}, []
        def factory(command, **streams):
            self.command = command
            process = SnapshotProcess(command, streams, **options)
            self.processes.append(process)
            return process
        with patch.dict(os.environ,{'SystemRoot':str(Path(self.temp.name)/'Windows')}), \
             patch.object(check.subprocess,'Popen',side_effect=factory):
            return check._security_snapshot(self.path, diagnostics=self.diagnostics)

    def test_all_six_stages_complete_without_polluting_snapshot(self):
        self.assertIn('diagnostics',inspect.signature(check._security_snapshot).parameters)
        snapshot = self.collect()
        self.assertEqual(snapshot['adapters'],[dict(if_index=201,status='Not Present')])
        self.assertNotIn('diagnostics',snapshot)
        self.assertEqual(self.diagnostics['last_completed_stage'],'json_output')
        self.assertEqual([r['status'] for r in self.diagnostics['stages']],['completed']*6)
        self.assertTrue(all(r['elapsed_ms']==1000 for r in self.diagnostics['stages']))
        self.assertTrue(all(r['started_at_utc'] and r['completed_at_utc'] for r in self.diagnostics['stages']))
        self.assertEqual(self.processes[0].waits,[15])
        self.assertEqual(len(self.processes),1)
        self.assertTrue(self.diagnostics['termination']['confirmed_exited'])

    def test_each_stage_timeout_retains_partial_output_and_kills_owned_process(self):
        for index, stage in enumerate(SNAPSHOT_STAGES):
            with self.subTest(stage=stage), self.assertRaises(subprocess.TimeoutExpired):
                self.collect(timeout_stage=stage,raw=b'{"adapters":')
            self.assertEqual(self.diagnostics['last_completed_stage'],SNAPSHOT_STAGES[index-1] if index else None)
            self.assertEqual(self.diagnostics['last_observed_stage'],stage)
            self.assertEqual(self.diagnostics['stdout'],'{"adapters":')
            self.assertEqual(self.diagnostics['stages'][index]['status'],'timeout')
            self.assertTrue(self.processes[0].killed)
            self.assertEqual(self.processes[0].waits,[15,3])
            self.assertTrue(self.diagnostics['termination']['confirmed_exited'])

    def test_partial_invalid_or_extra_json_is_rejected(self):
        for raw in (b'{"adapters":',b'not-json',b'{}{}',b'{"adapters":[],"default_routes":[],"extra":1}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError): self.collect(raw=raw)
            self.assertFalse(self.diagnostics['ok'])

    def test_nonzero_exit_is_rejected_even_with_complete_json(self):
        with self.assertRaises(ValueError): self.collect(returncode=1)
        self.assertEqual(self.diagnostics['exit_code'],1)

    def test_powershell_error_event_keeps_stage_message_and_error_identifier(self):
        event=dict(event='error',stage='get_netadapter',pid=456,elapsed_ms=300,
            at_utc='2026-12-14T00:00:05+00:00',exception_type='CommandNotFoundException',
            message='Get-NetAdapter unavailable',fully_qualified_error_id='CommandNotFoundException',
            script_stack='at <ScriptBlock>')
        stderr=snapshot_events('get_netadapter')+('SUNNY_SECURITY_SNAPSHOT '+json.dumps(event)+'\n').encode()
        with self.assertRaises(ValueError): self.collect(returncode=1,stderr=stderr)
        self.assertEqual(self.diagnostics['last_completed_stage'],'netadapter_import')
        self.assertEqual(self.diagnostics['events'][-1]['message'],'Get-NetAdapter unavailable')
        self.assertEqual(self.diagnostics['stages'][2]['status'],'failed')
        self.assertEqual(self.diagnostics['stages'][2]['elapsed_ms'],300)

    def test_complete_json_cannot_override_timeout_after_json_output(self):
        # Full payload and events exist, but the process has not exited in time.
        with self.assertRaises(subprocess.TimeoutExpired):
            self.collect(timeout_stage='json_output',stderr=snapshot_events())
        self.assertEqual(self.diagnostics['last_completed_stage'],'json_output')
        self.assertFalse(self.diagnostics['ok'])

    def test_missing_or_wrong_pid_events_are_rejected(self):
        for stderr in (b'',snapshot_events().replace(b'456',b'789',1)):
            with self.subTest(stderr=stderr[:30]), self.assertRaises(ValueError): self.collect(stderr=stderr)

    def test_cleanup_failure_is_not_reported_as_exited(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.collect(timeout_stage='get_netadapter',cleanup_fails=True)
        self.assertFalse(self.diagnostics['termination']['confirmed_exited'])
        self.assertFalse(self.diagnostics['ok'])

    def test_partial_output_is_bounded_and_truncation_fails_closed(self):
        with self.assertRaises(ValueError): self.collect(raw=b' '*65537)
        self.assertTrue(self.diagnostics['stdout_truncated'])
        self.assertLessEqual(len(self.diagnostics['stdout']),65536)

    def test_start_failure_keeps_error_without_claiming_a_process_exit(self):
        details = {}
        with patch.dict(os.environ,{'SystemRoot':str(Path(self.temp.name)/'Windows')}), \
             patch.object(check.subprocess,'Popen',side_effect=PermissionError('private path')), \
             self.assertRaises(PermissionError):
            check._security_snapshot(self.path,diagnostics=details)
        self.assertIsNone(details['pid'])
        self.assertFalse(details['termination']['confirmed_exited'])
        self.assertNotIn('private path',json.dumps(details))

    @unittest.skipUnless(os.name=='nt','Windows PowerShell parser required')
    def test_generated_script_parses_without_executing_queries(self):
        source=base64.b64encode(check._snapshot_script().encode('utf-16-le')).decode()
        command=("$t=$null;$e=$null;$s=[Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('"
            +source+"'));[Management.Automation.Language.Parser]::ParseInput($s,[ref]$t,[ref]$e)|Out-Null;"
            "if($e.Count){$e|Out-String|Write-Error;exit 1};Write-Output 'PARSE_OK'")
        shell=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
        result=subprocess.run([str(shell),'-NoProfile','-NonInteractive','-Command',command],
            capture_output=True,text=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('PARSE_OK',result.stdout)

    def test_real_owned_python_process_is_reaped_after_injected_timeout(self):
        original = subprocess.Popen
        children = []
        def factory(command, **streams):
            process = original([sys.executable,'-B','-c','import time; time.sleep(30)'],**streams)
            children.append(process)
            wait = process.wait
            process.wait = lambda timeout: wait(timeout=0.1 if timeout==15 else timeout)
            return process
        details = {}
        try:
            with patch.dict(os.environ,{'SystemRoot':str(Path(self.temp.name)/'Windows')}), \
                 patch.object(check.subprocess,'Popen',side_effect=factory), \
                 self.assertRaises(subprocess.TimeoutExpired):
                check._security_snapshot(self.path,diagnostics=details)
            self.assertIsNotNone(children[0].poll())
            self.assertTrue(details['termination']['confirmed_exited'])
        finally:
            for process in children:
                if process.poll() is None: process.kill(); process.wait(timeout=3)


if __name__ == '__main__':
    unittest.main()
