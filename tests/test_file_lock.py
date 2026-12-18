"""Native lock contracts and injected I/O errors; synthetic temporary files only."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from app.flow.state_store import file_lock, StoreBusy
from app.planner.reel_plan import JOBS_ROOT


class FileLockTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=JOBS_ROOT))).resolve()
        self.path = self.root / 'store.lock'
        for name in ('socket.socket', 'socket.create_connection', 'socket.getaddrinfo', 'urllib.request.urlopen'):
            self.stack.enter_context(patch(name, side_effect=AssertionError('NO_NETWORK')))
        self.events = []
        self.streams = []

    def native_patch(self, callback):
        if os.name == 'nt':
            import msvcrt
            return patch.object(msvcrt, 'locking', side_effect=callback)
        import fcntl
        return patch.object(fcntl, 'flock', side_effect=callback)

    def native_function(self):
        if os.name == 'nt':
            import msvcrt
            return msvcrt.locking
        import fcntl
        return fcntl.flock

    def acquisition(self, mode):
        if os.name == 'nt':
            import msvcrt
            return mode == msvcrt.LK_NBLCK
        import fcntl
        return bool(mode & fcntl.LOCK_NB)

    def proxy_open(self, *, write_error=None, flush_error=None, short_write=False):
        original = Path.open
        test = self
        class Proxy:
            def __init__(self, stream): self.stream = stream
            def __getattr__(self, key): return getattr(self.stream, key)
            def write(self, raw):
                test.events.append('write')
                if write_error is not None: raise write_error
                if short_write: return 0
                return self.stream.write(raw)
            def flush(self):
                test.events.append('flush')
                if flush_error is not None: raise flush_error
                return self.stream.flush()
            def close(self):
                test.events.append('close')
                return self.stream.close()
        def opened(path, *args, **kwargs):
            stream = original(path, *args, **kwargs)
            self.stack.callback(stream.close)
            proxy = Proxy(stream)
            self.streams.append(proxy)
            self.events.append(('open_buffering', kwargs.get('buffering', -1)))
            return proxy
        return patch.object(Path, 'open', new=opened)

    def test_empty_file_initialized_after_native_lock_with_unbuffered_io(self):
        native = self.native_function()
        def observe(fd, mode, *args):
            if self.acquisition(mode):
                self.events.append('acquire')
                self.assertEqual(os.fstat(fd).st_size, 0)
            else:
                self.events.append('unlock')
                self.assertEqual(os.lseek(fd, 0, os.SEEK_CUR), 0)
            return native(fd, mode, *args)
        with self.proxy_open(), self.native_patch(observe):
            with file_lock(self.path): self.events.append('body')
        self.assertEqual(self.events[0], ('open_buffering', 0))
        self.assertLess(self.events.index('acquire'), self.events.index('write'))
        self.assertLess(self.events.index('flush'), self.events.index('body'))
        self.assertLess(self.events.index('unlock'), self.events.index('close'))
        self.assertTrue(self.streams[0].closed)
        self.assertEqual(self.path.read_bytes(), b'0')

    def test_nonempty_file_preserves_bytes_inode_and_mtime(self):
        self.path.write_bytes(b'existing-lock-content')
        before = self.path.stat()
        for _ in range(2):
            with file_lock(self.path, root=self.root): pass
        after = self.path.stat()
        self.assertEqual(self.path.read_bytes(), b'existing-lock-content')
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))

    def test_real_thread_contention_is_busy(self):
        def attempt():
            with self.assertRaises(StoreBusy):
                with file_lock(self.path): self.fail('overlapping critical section')
        with file_lock(self.path):
            with ThreadPoolExecutor(max_workers=1) as pool: pool.submit(attempt).result(timeout=10)
        with file_lock(self.path): pass

    def child(self, script, *args):
        return subprocess.run([sys.executable, '-B', '-c', script, str(self.path), *map(str, args)],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)

    def test_real_process_contention_is_busy(self):
        script = '''
import sys
from pathlib import Path
from app.flow.state_store import file_lock, StoreBusy
try:
    with file_lock(Path(sys.argv[1])): raise SystemExit('OVERLAP')
except StoreBusy:
    print('BUSY')
'''
        with file_lock(self.path): result = self.child(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'BUSY')
        with file_lock(self.path): pass

    def test_process_exit_releases_native_lock(self):
        script = '''
import sys,os
from pathlib import Path
from app.flow.state_store import file_lock
context=file_lock(Path(sys.argv[1]))
context.__enter__()
os._exit(0)
'''
        result = self.child(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.path.read_bytes(), b'0')
        with file_lock(self.path): pass

    def test_open_permission_failure_is_not_busy(self):
        error = PermissionError(errno.EACCES, 'synthetic open denial')
        with patch.object(Path, 'open', side_effect=error):
            with self.assertRaises(PermissionError) as raised:
                with file_lock(self.path): self.fail('open must fail')
        self.assertIs(raised.exception, error)

    def test_write_permission_failure_is_not_busy_and_closes(self):
        error = PermissionError(errno.EACCES, 'synthetic write denial')
        with self.proxy_open(write_error=error):
            with self.assertRaises(PermissionError) as raised:
                with file_lock(self.path): self.fail('write must fail')
        self.assertIs(raised.exception, error)
        self.assertTrue(self.streams[0].closed)
        with file_lock(self.path): pass

    def test_flush_permission_failure_is_not_busy_and_closes(self):
        error = PermissionError(errno.EACCES, 'synthetic flush denial')
        with self.proxy_open(flush_error=error):
            with self.assertRaises(PermissionError) as raised:
                with file_lock(self.path): self.fail('flush must fail')
        self.assertIs(raised.exception, error)
        self.assertTrue(self.streams[0].closed)
        with file_lock(self.path): pass

    def test_short_initialization_write_is_storage_error(self):
        with self.proxy_open(short_write=True):
            with self.assertRaises(OSError) as raised:
                with file_lock(self.path): self.fail('short write must fail')
        self.assertEqual(raised.exception.errno, errno.EIO)
        self.assertTrue(self.streams[0].closed)

    def test_native_resource_and_argument_errors_are_not_busy(self):
        for code in (errno.EBADF, errno.EINVAL, errno.ENOLCK, errno.ENOMEM, errno.EIO):
            error = OSError(code, 'synthetic native failure')
            with self.subTest(code=code), self.native_patch(lambda *args, e=error: (_ for _ in ()).throw(e)):
                with self.assertRaises(OSError) as raised:
                    with file_lock(self.path): self.fail('native operation must fail')
                self.assertIs(raised.exception, error)

    @unittest.skipUnless(os.name == 'nt', 'Windows CRT error mapping')
    def test_native_access_denied_winerror_is_not_lock_contention(self):
        for winerror in (5, 32):
            error = PermissionError(errno.EACCES, 'synthetic native access denial')
            error.winerror = winerror
            with self.subTest(winerror=winerror), self.native_patch(lambda *args: (_ for _ in ()).throw(error)):
                with self.assertRaises(PermissionError) as raised:
                    with file_lock(self.path): self.fail('access denied must fail')
                self.assertIs(raised.exception, error)

    def test_unlock_failure_always_closes_file_and_releases_lock(self):
        native = self.native_function()
        error = OSError(errno.EBADF, 'synthetic unlock failure')
        def broken_unlock(fd, mode, *args):
            if not self.acquisition(mode): raise error
            return native(fd, mode, *args)
        with self.proxy_open(), self.native_patch(broken_unlock):
            with self.assertRaises(OSError) as raised:
                with file_lock(self.path): pass
        self.assertIs(raised.exception, error)
        self.assertTrue(self.streams[0].closed)
        with file_lock(self.path): pass

    def test_body_and_unlock_failure_preserves_error_context_and_closes(self):
        native = self.native_function()
        body = ValueError('synthetic body failure')
        error = OSError(errno.EIO, 'synthetic unlock failure')
        def broken_unlock(fd, mode, *args):
            if not self.acquisition(mode): raise error
            return native(fd, mode, *args)
        with self.proxy_open(), self.native_patch(broken_unlock):
            with self.assertRaises(OSError) as raised:
                with file_lock(self.path): raise body
        self.assertIs(raised.exception, error)
        self.assertIs(error.__context__, body)
        self.assertTrue(self.streams[0].closed)

    def test_body_error_without_cleanup_error_propagates_unchanged(self):
        error = ValueError('synthetic body failure')
        with self.assertRaises(ValueError) as raised:
            with file_lock(self.path): raise error
        self.assertIs(raised.exception, error)
        with file_lock(self.path): pass


@unittest.skipUnless(os.name == 'nt', 'Windows native byte-range semantics')
class WindowsLockSemanticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'empty.lock'

    def test_empty_file_lock_requires_no_initialization(self):
        import msvcrt
        with self.path.open('a+b', buffering=0) as stream:
            self.assertEqual(self.path.stat().st_size, 0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                self.assertEqual(self.path.stat().st_size, 0)
                self.assertEqual(stream.tell(), 0)
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)

    def test_pointer_selects_range_and_wrong_unlock_is_not_contention(self):
        import msvcrt
        with self.path.open('a+b', buffering=0) as owner, self.path.open('a+b', buffering=0) as other:
            msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                with self.assertRaises(OSError) as raised: msvcrt.locking(other.fileno(), msvcrt.LK_NBLCK, 1)
                self.assertEqual(raised.exception.errno, errno.EACCES)
                other.seek(1)
                msvcrt.locking(other.fileno(), msvcrt.LK_NBLCK, 1)
                msvcrt.locking(other.fileno(), msvcrt.LK_UNLCK, 1)
                owner.seek(2)
                with self.assertRaises(OSError): msvcrt.locking(owner.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                owner.seek(0)
                msvcrt.locking(owner.fileno(), msvcrt.LK_UNLCK, 1)

    def test_writing_locked_empty_byte_requires_ownership(self):
        import msvcrt
        with self.path.open('a+b', buffering=0) as owner, self.path.open('a+b', buffering=0) as other:
            msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                with self.assertRaises(PermissionError): other.write(b'0')
                self.assertEqual(owner.write(b'0'), 1)
                owner.flush()
            finally:
                owner.seek(0)
                msvcrt.locking(owner.fileno(), msvcrt.LK_UNLCK, 1)
        self.assertEqual(self.path.read_bytes(), b'0')
