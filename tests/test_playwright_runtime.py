"""Unit drivers only. Real Chromium is never launched by test discovery."""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import struct
import tempfile
from unittest.mock import Mock, patch
import unittest
import zlib

import test_online_browser_port as fixtures
from app.flow.playwright_runtime import LocalPlaywrightRuntime, LocalRuntimeConfig, LocalRuntimeError, FIXTURE_TITLE, FIXTURE_TEXT


def png():
    def chunk(kind,data):return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',360,640,8,2,0,0,0))
            +chunk(b'IDAT',zlib.compress((b'\x00'+b'\x00'*1080)*640))+chunk(b'IEND',b''))


class Page:
    def __init__(self):self.url='about:blank';self.closed=False;self.calls=[];self.content=''
    def is_closed(self):return self.closed
    def goto(self,url,**kwargs):self.calls.append(url);self.url=url
    def set_content(self,html,**kwargs):self.content=html
    def title(self):return FIXTURE_TITLE
    def locator(self,selector):
        if selector!='#result':raise AssertionError('arbitrary selector')
        return Mock(inner_text=lambda **kwargs:FIXTURE_TEXT)
    def screenshot(self,**kwargs):return png()


class Context:
    def __init__(self):self.page=Page();self.closed=False;self.routes=[];self.sockets=[];self.events={}
    def route(self,pattern,callback):self.routes.append((pattern,callback))
    def route_web_socket(self,pattern,callback):self.sockets.append((pattern,callback))
    def on(self,event,callback):self.events[event]=callback
    def new_page(self):return self.page
    def close(self):self.closed=True;self.page.closed=True


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name).resolve()
        root=self.base/'session';root.mkdir()
        binary=self.base/'chromium'/'chrome.exe';binary.parent.mkdir();binary.touch()
        self.config=LocalRuntimeConfig(root,binary,'runtime_test_001')
        self.context=Context()
        self.driver=Mock()
        self.driver.chromium.launch_persistent_context.return_value=self.context
        self.factory=Mock(return_value=self.driver)
        self.runtime=LocalPlaywrightRuntime(self.config,_driver_factory=self.factory)
        self.addCleanup(self.runtime.close)
        self.guard=patch('app.flow.playwright_runtime._sandbox_guard',return_value=None)
        self.guard.start();self.addCleanup(self.guard.stop)

    def test_requires_explicit_launch_approval(self):
        with self.assertRaises(LocalRuntimeError):self.runtime.start()
        self.factory.assert_not_called()
        self.assertFalse(self.config.profile_path.exists())

    def test_offline_launch_fixed_fixture_dom_png_and_close(self):
        self.runtime.start(approved=True)
        self.assertTrue(self.runtime.page_active())
        args,kwargs=self.driver.chromium.launch_persistent_context.call_args
        self.assertEqual(args[0],str(self.config.profile_path))
        self.assertTrue(kwargs['offline'])
        self.assertFalse(kwargs['accept_downloads'])
        self.assertEqual(kwargs['service_workers'],'block')
        evidence=self.runtime.check_local_fixture()
        self.assertEqual(evidence.title,FIXTURE_TITLE)
        self.assertEqual(evidence.text,FIXTURE_TEXT)
        path=Path(evidence.screenshot_path)
        self.assertTrue(path.is_relative_to(self.config.temporary_path))
        self.assertEqual(evidence.sha256,hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual((evidence.width,evidence.height),(360,640))
        self.assertEqual(self.context.page.calls,['about:blank','about:blank'])
        self.runtime.close()
        self.assertTrue(self.context.closed)
        self.driver.stop.assert_called_once()
        self.assertFalse(self.runtime.page_active())

    def test_routes_always_abort_and_socket_never_connects(self):
        self.runtime.start(approved=True)
        route=Mock();self.context.routes[0][1](route)
        route.abort.assert_called_once_with()
        socket=Mock();self.context.sockets[0][1](socket)
        socket.close.assert_called_once_with()
        socket.connect_to_server.assert_not_called()

    def test_no_personal_profile_or_reuse(self):
        self.config.profile_path.mkdir(parents=True)
        with self.assertRaises(LocalRuntimeError):self.runtime.start(approved=True)
        self.factory.assert_not_called()

    def test_duplicate_start_rejected_without_second_launch(self):
        self.runtime.start(approved=True)
        with self.assertRaises(LocalRuntimeError):self.runtime.start(approved=True)
        self.assertEqual(self.factory.call_count,1)

    def test_launch_exception_stops_driver_and_releases_lock(self):
        self.driver.chromium.launch_persistent_context.side_effect=RuntimeError('secret')
        with self.assertRaisesRegex(LocalRuntimeError,'LOCAL_RUNTIME_START_FAILED'):
            self.runtime.start(approved=True)
        self.driver.stop.assert_called_once()
        self.assertTrue(self.runtime.closed)
        from app.flow.state_store import file_lock
        with file_lock(self.config.lock_path,root=self.config.session_root):pass

    def test_dom_exception_closes_owned_resources(self):
        self.runtime.start(approved=True)
        self.context.page.title=lambda:'unexpected private content'
        with self.assertRaises(LocalRuntimeError) as error:self.runtime.check_local_fixture()
        self.assertNotIn('private',str(error.exception))
        self.assertTrue(self.context.closed)
        self.driver.stop.assert_called_once()

    def test_screenshot_exception_closes_owned_resources(self):
        self.runtime.start(approved=True)
        self.context.page.screenshot=lambda **kwargs:b'invalid'
        with self.assertRaises(LocalRuntimeError):self.runtime.check_local_fixture()
        self.assertTrue(self.runtime.closed)

    def test_close_failure_keeps_profile_lock_for_retry(self):
        self.runtime.start(approved=True)
        from app.flow.state_store import file_lock,StoreBusy
        with patch.object(self.context,'close',side_effect=RuntimeError('busy')):
            with self.assertRaises(LocalRuntimeError):self.runtime.close()
            with self.assertRaises(StoreBusy):
                with file_lock(self.config.lock_path,root=self.config.session_root):pass
        self.runtime.close()
        with file_lock(self.config.lock_path,root=self.config.session_root):pass

    def test_host_guard_denies_before_driver_or_profile(self):
        self.guard.stop()
        with patch.dict('os.environ',{'USERNAME':'ordinary_host_user'}):
            with self.assertRaises(LocalRuntimeError):self.runtime.start(approved=True)
        self.factory.assert_not_called()
        self.assertFalse(self.config.profile_path.exists())

    def test_runtime_rejects_remote_actions_and_exposes_no_raw_page(self):
        self.runtime.start(approved=True)
        for action in ('navigate','fill_prompt','upload_references','login_status','download','evaluate'):
            with self.assertRaises(LocalRuntimeError):self.runtime.request(action,{})
        for name in ('page','context','browser','evaluate','locator'):self.assertFalse(hasattr(self.runtime,name))

    def test_unexpected_context_close_still_stops_driver_and_unlocks(self):
        self.runtime.start(approved=True)
        self.context.closed=True
        self.context.page.closed=True
        self.context.events['close']()
        self.assertFalse(self.runtime.page_active())
        self.runtime.close()
        self.driver.stop.assert_called_once()
        from app.flow.state_store import file_lock
        with file_lock(self.config.lock_path,root=self.config.session_root):pass

    def test_missing_websocket_hook_fails_closed(self):
        self.context.route_web_socket=None
        with self.assertRaises(LocalRuntimeError):self.runtime.start(approved=True)
        self.assertTrue(self.context.closed)
        self.driver.stop.assert_called_once()

    def test_png_publication_failure_leaves_no_partial_png(self):
        self.runtime.start(approved=True)
        with patch('app.flow.playwright_runtime.os.link',side_effect=OSError('disk')):
            with self.assertRaises(LocalRuntimeError):self.runtime.check_local_fixture()
        self.assertEqual(list(self.config.temporary_path.iterdir()),[])
        self.assertTrue(self.context.closed)

    def test_readonly_executable_may_be_a_system_hardlink(self):
        os.link(self.config.executable_path,self.base/'binary_alias.exe')
        self.assertEqual(replace(self.config).executable_path,self.config.executable_path)

    @unittest.skipUnless(os.name=='nt','Windows adapter command contract')
    def test_network_and_existing_browser_guards_fail_closed(self):
        self.guard.stop()
        from app.flow.playwright_runtime import _sandbox_guard
        local=self.base/'local'
        root=local/'SunnyAIReels';root.mkdir(parents=True)
        cfg=replace(self.config,session_root=root)
        shell_root=self.base/'Windows'
        shell=shell_root/'System32/WindowsPowerShell/v1.0/powershell.exe'
        shell.parent.mkdir(parents=True);shell.touch()
        os.link(shell,self.base/'system_alias.exe')
        environment={'USERNAME':'WDAGUtilityAccount','LOCALAPPDATA':str(local),'SystemRoot':str(shell_root),
                     'TEMP':str(cfg.temporary_path),'TMP':str(cfg.temporary_path),'TMPDIR':str(cfg.temporary_path)}
        with patch.dict('os.environ',environment),patch('app.flow.playwright_runtime.subprocess.run') as run:
            run.return_value.returncode=0
            _sandbox_guard(cfg)
            for status,code in ((10,'NETWORK_NOT_DISABLED'),(11,'BROWSER_ALREADY_RUNNING'),(20,'GUARD_FAILED')):
                run.return_value.returncode=status
                with self.assertRaisesRegex(LocalRuntimeError,code):_sandbox_guard(cfg)

    def test_sync_runtime_rejects_cross_thread_page_access(self):
        from concurrent.futures import ThreadPoolExecutor
        self.runtime.start(approved=True)
        with ThreadPoolExecutor(1) as pool:
            with self.assertRaisesRegex(LocalRuntimeError,'OWNER_THREAD_REQUIRED'):
                pool.submit(self.runtime.page_active).result(timeout=10)
        self.assertTrue(self.runtime.page_active())


class PortRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.c=fixtures.OnlineBrowserPortTests();self.c.setUp();self.addCleanup(self.c.doCleanups)
        root=self.c.root/'local';root.mkdir()
        binary=self.c.root/'chromium'/'chrome.exe';binary.parent.mkdir();binary.touch()
        self.cfg=LocalRuntimeConfig(root,binary,'runtime_port_001')
        self.ctx=Context();self.driver=Mock()
        self.driver.chromium.launch_persistent_context.return_value=self.ctx
        self.factory=Mock(return_value=self.driver)
        self.runtime=LocalPlaywrightRuntime(self.cfg,_driver_factory=self.factory)
        self.port=self.c.make_port(runtime_factory=lambda:self.runtime)
        self.addCleanup(self.port.close)
        self.guard=patch('app.flow.playwright_runtime._sandbox_guard',return_value=None)
        self.guard.start();self.addCleanup(self.guard.stop)

    def test_port_drives_local_runtime_and_returns_honest_mode(self):
        result=self.port.start()
        self.assertTrue(result.ok,result.code)
        self.assertFalse(result.simulated_only)
        self.assertTrue(result.executed)
        result=self.port.check_local_fixture()
        self.assertTrue(result.ok,result.code)
        self.assertEqual(result.local_evidence.text,FIXTURE_TEXT)
        self.assertTrue(Path(result.local_evidence.screenshot_path).is_file())
        self.assertTrue(self.port.close().ok)

    def test_approval_failure_never_starts_real_driver(self):
        self.c.approvals.revoke('approval_1',expected_revision=1)
        self.assertFalse(self.port.start().ok)
        self.factory.assert_not_called()

    def test_live_port_external_actions_are_never_forwarded(self):
        self.assertTrue(self.port.start().ok)
        with patch.object(self.runtime,'request',side_effect=AssertionError('remote')):
            for result in (self.port.navigate('https://example.test'),self.port.fill_prompt(fixtures.TEXT),
                           self.port.upload_references((fixtures.ITEM,)),self.port.request_manual_login()):
                self.assertFalse(result.ok)
        self.assertEqual(self.ctx.page.calls,['about:blank'])

    def test_fixture_failure_cleans_runtime_and_session_lease(self):
        self.assertTrue(self.port.start().ok)
        self.ctx.page.screenshot=Mock(side_effect=RuntimeError('capture'))
        self.assertFalse(self.port.check_local_fixture().ok)
        self.assertTrue(self.ctx.closed)
        with self.c.runs.session_lock('job_1'):pass

    def test_revocation_blocks_local_dom_and_screenshot(self):
        self.assertTrue(self.port.start().ok)
        self.c.approvals.revoke('approval_1',expected_revision=1)
        with patch.object(self.runtime,'check_local_fixture',side_effect=AssertionError('fixture')):
            self.assertEqual(self.port.check_local_fixture().code,'ONLINE_APPROVAL_REVOKED')
        self.assertTrue(self.ctx.closed)

    def test_closed_local_page_cleans_session_owner(self):
        self.assertTrue(self.port.start().ok)
        self.ctx.page.closed=True
        self.assertEqual(self.port.check_local_fixture().code,'ONLINE_PORT_LOCAL_PAGE_CLOSED')
        self.assertTrue(self.ctx.closed)
        with self.c.runs.session_lock('job_1'):pass


class CliGuardsTests(unittest.TestCase):
    def test_no_flags_or_approval_never_start_runtime(self):
        from app.flow.playwright_runtime_check import main
        with patch.object(LocalPlaywrightRuntime,'start',side_effect=AssertionError('launch')):
            self.assertEqual(main([]),1)
            self.assertEqual(main(['--local-runtime-test']),1)

    def test_host_is_rejected_even_with_both_explicit_flags(self):
        from app.flow.playwright_runtime_check import main
        with patch.dict('os.environ',{'USERNAME':'host_user'}),\
             patch.object(LocalPlaywrightRuntime,'start',side_effect=AssertionError('launch')):
            self.assertEqual(main(['--local-runtime-test','--approve-browser-launch']),1)


if __name__=='__main__':unittest.main()
