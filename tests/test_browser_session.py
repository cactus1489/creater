"""Session preparation contracts; the fake runtime never launches a browser."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.planner.reel_plan import JOBS_ROOT


class SessionTests(unittest.TestCase):
    def setUp(self):
        from app.flow import browser_session as module
        self.module = module
        self.temp = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(module, "PROFILES_ROOT", self.root / "browser_profiles"))
        self.calls = []
        def forbidden(*args, **kwargs):
            self.calls.append(True)
            raise AssertionError("NETWORK_OR_CREDENTIAL_ACCESS_FORBIDDEN")
        for name in ("socket.socket", "socket.create_connection", "socket.getaddrinfo", "urllib.request.urlopen"):
            self.stack.enter_context(patch(name, side_effect=forbidden))
        self.trace = []
        self.failure = None
        self.status = module.LoginState.UNKNOWN
        owner = self

        class FakePage:
            def goto(page, url, **kwargs):
                owner.trace.append(("goto", url))
                if url != "about:blank":
                    raise AssertionError("REMOTE_NAVIGATION_FORBIDDEN")

        class FakeContext:
            def __init__(context):
                context.closed = False
                context.handlers = {}

            def route(context, pattern, handler):
                owner.trace.append(("route", pattern))
                context.route_handler = handler
                if owner.failure == "route":
                    raise RuntimeError("cookie=secret; token=secret; password=secret")

            def on(context, event, handler):
                context.handlers[event] = handler

            def new_page(context):
                return FakePage()

            def close(context):
                context.closed = True
                owner.trace.append(("close",))
                if owner.failure == "close":
                    raise RuntimeError("token=secret")
                if "close" in context.handlers:
                    context.handlers["close"]()

            cookies = storage_state = add_cookies = forbidden

        class FakeChromium:
            def launch_persistent_context(chromium, user_data_dir, **settings):
                owner.trace.append(("launch", user_data_dir, settings))
                if owner.failure == "launch":
                    raise RuntimeError("password=secret; token=secret")
                return owner.context

        class FakeRuntime:
            chromium = FakeChromium()
            def stop(runtime):
                owner.trace.append(("stop",))

        self.context = FakeContext()
        self.runtime = FakeRuntime()
        self.session = module.BrowserSession(module.SessionConfig("sunny_test"),
                                             runtime_factory=lambda: self.runtime,
                                             login_probe=lambda page: self.status)
        self.addCleanup(self.safe_close)

    def safe_close(self):
        try:
            self.session.close()
        except self.module.SessionError:
            pass

    def tearDown(self):
        if hasattr(self, "calls"):
            self.assertEqual(self.calls, [])

    def test_prepare_is_read_only_and_reports_no_login_claim(self):
        info = self.session.prepare()
        self.assertEqual(info["login_state"], "unknown")
        self.assertFalse(info["flow_navigation_enabled"])
        self.assertFalse(self.module.PROFILES_ROOT.exists())
        self.assertEqual(self.trace, [])

    def test_profile_is_dedicated_and_rejects_default_external_and_url_names(self):
        path = self.module.SessionConfig("sunny_test").profile_path
        self.assertEqual(path, self.root / "browser_profiles" / "sunny_test")
        for name in ("Default", "default", "Profile 1", "../outside", "C:/Users/user/Chrome", "https://example.com", ""):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.module.SessionConfig(name)

    def test_root_escape_is_rejected_without_launch(self):
        with patch.object(self.module, "PROFILES_ROOT", self.root.parent.parent / "not_jobs"):
            with self.assertRaises(ValueError):
                self.session.prepare()
        self.assertEqual(self.trace, [])

    def test_profile_filesystem_redirect_is_rejected(self):
        original = Path.resolve
        target = self.module.PROFILES_ROOT
        def redirected(path, *args, **kwargs):
            return self.root.parent.parent if path == target else original(path, *args, **kwargs)
        with patch.object(Path, "resolve", redirected):
            with self.assertRaisesRegex(ValueError, "PROFILE_REDIRECT_DISABLED"):
                self.session.prepare()
        self.assertEqual(self.trace, [])

    def test_launch_requires_explicit_boolean_approval(self):
        for value in (False, None, 1, "yes"):
            with self.subTest(value=value), self.assertRaisesRegex(self.module.SessionError, "BROWSER_LAUNCH_APPROVAL_REQUIRED"):
                self.session.start(approved=value)
        self.assertFalse(self.module.PROFILES_ROOT.exists())
        self.assertEqual(self.trace, [])

    def test_safe_launch_options_and_blank_navigation_only(self):
        self.session.start(approved=True)
        launch = next(row for row in self.trace if row[0] == "launch")
        self.assertEqual(Path(launch[1]), self.session.config.profile_path)
        self.assertEqual(launch[2], {"headless": False, "offline": True, "service_workers": "block",
                                     "accept_downloads": False, "timeout": 15000})
        self.assertEqual([row for row in self.trace if row[0] == "goto"], [("goto", "about:blank")])
        self.assertTrue(self.session.session_active())
        aborted = []
        class Route:
            def abort(route):
                aborted.append(True)
        self.context.route_handler(Route())
        self.assertEqual(aborted, [True])
        for url in ("https://labs.google/", "http://localhost", "file:///secret", "javascript:alert(1)"):
            with self.assertRaisesRegex(self.module.SessionError, "REMOTE_NAVIGATION_DISABLED"):
                self.session.navigate(url)

    def test_existing_profile_is_not_read_or_reused(self):
        self.session.config.profile_path.mkdir(parents=True)
        secret = self.session.config.profile_path / "Cookies"
        secret.write_bytes(b"synthetic secret fixture")
        with patch.object(Path, "read_bytes", side_effect=AssertionError("NO_PROFILE_READ")):
            with self.assertRaisesRegex(self.module.SessionError, "PROFILE_REUSE_DISABLED"):
                self.session.start(approved=True)
        self.assertEqual(self.trace, [])

    def test_login_states_are_explicit_and_unknown_is_not_authenticated(self):
        self.session.start(approved=True)
        for state in (self.module.LoginState.UNKNOWN, self.module.LoginState.NEEDS_LOGIN,
                      self.module.LoginState.EXPIRED, self.module.LoginState.AUTH_REQUIRED,
                      self.module.LoginState.AUTHENTICATED):
            self.status = state
            with self.subTest(state=state):
                self.assertEqual(self.session.login_status(), state)
                self.assertEqual(self.session.is_logged_in(), state == self.module.LoginState.AUTHENTICATED)

    def test_default_probe_does_not_guess_login_or_access_credentials(self):
        self.session = self.module.BrowserSession(self.module.SessionConfig("default_probe"),
                                                  runtime_factory=lambda: self.runtime)
        self.session.start(approved=True)
        self.assertEqual(self.session.login_status(), self.module.LoginState.UNKNOWN)
        self.assertFalse(self.session.is_logged_in())

    def test_manual_login_requests_user_action_without_navigation(self):
        self.session.start(approved=True)
        before = list(self.trace)
        self.assertEqual(self.session.request_manual_login(), self.module.LoginState.NEEDS_LOGIN)
        self.assertEqual(self.trace, before)
        with self.assertRaisesRegex(self.module.SessionError, "FLOW_NAVIGATION_DISABLED"):
            self.session.open_flow()

    def test_close_is_idempotent_and_stops_runtime(self):
        self.session.start(approved=True)
        self.session.close()
        self.session.close()
        self.assertFalse(self.session.session_active())
        self.assertEqual(self.session.login_status(), self.module.LoginState.CLOSED)
        self.assertEqual(self.trace.count(("close",)), 1)
        self.assertEqual(self.trace.count(("stop",)), 1)

    def test_user_closed_window_is_reflected(self):
        self.session.start(approved=True)
        self.context.close()
        self.assertFalse(self.session.session_active())
        self.assertEqual(self.session.login_status(), self.module.LoginState.CLOSED)

    def test_launch_and_setup_errors_cleanup_and_hide_secrets(self):
        for failure in ("launch", "route"):
            self.failure = failure
            self.session = self.module.BrowserSession(self.module.SessionConfig("failure_" + failure),
                                                       runtime_factory=lambda: self.runtime)
            with self.subTest(failure=failure), self.assertRaisesRegex(self.module.SessionError, "BROWSER_START_FAILED") as caught:
                self.session.start(approved=True)
            self.assertNotIn("secret", str(caught.exception))
            self.assertFalse(self.session.session_active())
            self.assertEqual(self.trace[-1], ("stop",))
        self.assertTrue(self.context.closed)

    def test_close_error_still_stops_runtime_and_is_redacted(self):
        self.session.start(approved=True)
        self.failure = "close"
        with self.assertRaisesRegex(self.module.SessionError, "BROWSER_CLOSE_FAILED") as caught:
            self.session.close()
        self.assertNotIn("secret", str(caught.exception))
        self.assertEqual(self.trace[-1], ("stop",))

    def test_double_shutdown_failure_preserves_handles_and_lock_for_retry(self):
        self.session.start(approved=True)
        self.failure = "close"
        with patch.object(self.runtime, "stop", side_effect=RuntimeError("token=secret")):
            with self.assertRaisesRegex(self.module.SessionError, "BROWSER_CLOSE_FAILED"):
                self.session.close()
        self.assertEqual(self.session.login_status(), self.module.LoginState.ERROR)
        other = self.module.BrowserSession(self.module.SessionConfig("sunny_test"), runtime_factory=lambda: self.runtime)
        with self.assertRaisesRegex(self.module.SessionError, "PROFILE_BUSY"):
            other.start(approved=True)
        self.failure = None
        self.session.close()
        self.assertEqual(self.session.login_status(), self.module.LoginState.CLOSED)
        self.assertTrue(self.context.closed)

    def test_probe_error_or_bad_value_requires_auth_instead_of_false_success(self):
        self.session.start(approved=True)
        self.session.login_probe = lambda page: "authenticated"
        self.assertEqual(self.session.login_status(), self.module.LoginState.ERROR)
        self.assertFalse(self.session.is_logged_in())
        def broken(page):
            raise RuntimeError("cookie=secret")
        self.session.login_probe = broken
        self.assertEqual(self.session.login_status(), self.module.LoginState.ERROR)
        self.assertNotIn("secret", self.session.last_error)

    def test_profile_lock_blocks_a_second_owner(self):
        self.session.start(approved=True)
        other = self.module.BrowserSession(self.module.SessionConfig("sunny_test"), runtime_factory=lambda: self.runtime)
        with self.assertRaisesRegex(self.module.SessionError, "PROFILE_BUSY"):
            other.start(approved=True)
        self.assertEqual(sum(row[0] == "launch" for row in self.trace), 1)

    def test_missing_playwright_is_safe_and_never_installs_anything(self):
        with patch.object(self.module, "_start_runtime", side_effect=self.module.SessionError("PLAYWRIGHT_NOT_INSTALLED")):
            session = self.module.BrowserSession(self.module.SessionConfig("missing"))
            with self.assertRaisesRegex(self.module.SessionError, "PLAYWRIGHT_NOT_INSTALLED"):
                session.start(approved=True)
        self.assertFalse(session.config.profile_path.exists())

    def test_cli_default_prepare_and_manual_mode_do_not_launch(self):
        out = StringIO()
        with redirect_stdout(out), patch.object(self.module, "_start_runtime", side_effect=AssertionError("NO_LAUNCH")):
            self.assertEqual(self.module.main(["prepare", "--profile-name", "cli_test", "--manual-login"]), 0)
        info = json.loads(out.getvalue())
        self.assertEqual(info["mode"], "prepare_only")
        self.assertEqual(info["login_state"], "unknown")
        self.assertFalse(self.module.PROFILES_ROOT.exists())

    def test_cli_launch_denial_does_not_expose_exception_or_secret(self):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(self.module.main(["open-blank"]), 1)
        self.assertIn("BROWSER_LAUNCH_APPROVAL_REQUIRED", err.getvalue())
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(self.trace, [])

    def test_cli_reports_close_failure_as_nonzero_without_secret(self):
        self.failure = "close"
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch("builtins.input", return_value=""), \
                patch.object(self.module, "BrowserSession", return_value=self.session):
            self.assertEqual(self.module.main(["open-blank", "--approve-browser-launch"]), 1)
        self.assertIn("BROWSER_CLOSE_FAILED", err.getvalue())
        self.assertNotIn("secret", out.getvalue() + err.getvalue())

    def test_cli_redacts_launch_exception_output(self):
        self.failure = "launch"
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                patch.object(self.module, "BrowserSession", return_value=self.session):
            self.assertEqual(self.module.main(["open-blank", "--approve-browser-launch"]), 1)
        self.assertIn("BROWSER_START_FAILED", err.getvalue())
        self.assertNotIn("secret", out.getvalue() + err.getvalue())


if __name__ == "__main__":
    unittest.main()
