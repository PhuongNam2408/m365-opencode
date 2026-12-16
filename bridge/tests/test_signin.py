"""Sign-in: an expired session must end fast with NotSignedIn, and `serve` then signs in (visible Edge) by itself.
(15/12: the user's profile had expired; the sign-in page waited for an email, the bridge waited 2 minutes silently.)"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

BRIDGE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BRIDGE))

from m365_cli.backends import edge  # noqa: E402
from m365_cli.backends.base import NotSignedIn  # noqa: E402


class _Loc:
    def count(self):
        return 0

    @property
    def first(self):
        return self


class _Page:
    url = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize?x=1"

    def locator(self, _sel):
        return _Loc()

    def get_by_text(self, *_a, **_k):
        return _Loc()


def _backend(account=""):
    be = edge.EdgeBackend.__new__(edge.EdgeBackend)
    be.page = _Page()
    be.sel = {"login_hosts": ["login.microsoftonline.com"], "input": []}
    be.account = account
    be.debug_dir = ""
    be.login_log = []
    return be


class StillSignInPage(unittest.TestCase):
    def setUp(self):
        self.old = edge.LOGIN_STILL_SEC
        edge.LOGIN_STILL_SEC = 1

    def tearDown(self):
        edge.LOGIN_STILL_SEC = self.old

    def test_email_page_ends_fast_with_not_signed_in(self):
        t0 = time.time()
        with self.assertRaises(NotSignedIn) as cm:
            _backend()._pass_account_picker(timeout=60)
        self.assertLess(time.time() - t0, 10)
        self.assertIn("m365-opencode login", str(cm.exception))

    def test_unknown_account_ends_fast_too(self):
        with self.assertRaises(NotSignedIn):
            _backend("someone@example.com")._pass_account_picker(timeout=60)

    def test_default_is_short(self):
        self.assertLessEqual(self.old, 20)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ServeSignsIn(unittest.TestCase):
    def _serve(self, cfg: dict, script: dict):
        tmp = Path(tempfile.mkdtemp())
        trace = tmp / "trace"
        (tmp / "bridge.json").write_text(json.dumps(cfg), encoding="utf-8")
        (tmp / "fake.json").write_text(json.dumps(dict(script, trace_dir=str(trace))), encoding="utf-8")
        port = _free_port()
        env = dict(os.environ, M365_BRIDGE_FAKE_BACKEND=str(tmp / "fake.json"), M365_HOME=str(tmp / "home"),
                   PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        p = subprocess.Popen([sys.executable, "-m", "m365_bridge", "serve", "--port", str(port),
                              "--config", str(tmp / "bridge.json")], cwd=BRIDGE, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        return p, port, trace

    def test_expired_session_signs_in_then_serves(self):
        p, port, trace = self._serve({}, {"replies": ["hi"], "not_signed_in": 1})
        try:
            ok = False
            for _ in range(100):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                        ok = r.status == 200
                        break
                except OSError:
                    time.sleep(0.1)
            self.assertTrue(ok, "bridge did not come up after signing in")
            self.assertTrue((trace / "login").exists(), "login() was not called")
        finally:
            p.kill()
            out = p.communicate()[0]
        self.assertIn("Opening an Edge window so you can sign in", out)

    def test_auto_login_off_fails_fast(self):
        p, _port, trace = self._serve({"auto_login": False}, {"replies": ["hi"], "not_signed_in": 1})
        out = p.communicate(timeout=30)[0]
        self.assertEqual(p.returncode, 1)
        self.assertIn("m365-opencode login", out)
        self.assertFalse((trace / "login").exists())


class LeftoverBrowser(unittest.TestCase):
    """16/12 r17: an Edge left behind by a killed bridge held the profile; every later start failed at once."""

    def _fake_playwright(self, fails):
        import types
        calls = []

        class Ctx:
            pages = []

            def add_init_script(self, _s):
                pass

            def new_page(self):
                return object()

        class Chromium:
            def launch_persistent_context(self, *a, **k):
                calls.append(1)
                if len(calls) <= fails:
                    raise RuntimeError("Target page, context or browser has been closed (profile in use)")
                return Ctx()

        class PW:
            chromium = Chromium()

            def stop(self):
                pass

        mod = types.ModuleType("playwright.sync_api")
        mod.sync_playwright = lambda: types.SimpleNamespace(start=lambda: PW())
        return mod, calls

    def _start(self, fails, killed):
        from m365_cli import procinfo
        mod, calls = self._fake_playwright(fails)
        saved = sys.modules.get("playwright.sync_api"), procinfo.kill_browsers_using, edge.time.sleep
        sys.modules["playwright.sync_api"] = mod
        procinfo.kill_browsers_using = lambda p: killed
        edge.time.sleep = lambda s: None
        try:
            be = edge.EdgeBackend("https://x", "C:/p", True, "", _sel={})
            be.start()
            return be, calls
        finally:
            if saved[0] is not None:
                sys.modules["playwright.sync_api"] = saved[0]
            else:
                sys.modules.pop("playwright.sync_api", None)
            procinfo.kill_browsers_using, edge.time.sleep = saved[1], saved[2]

    def test_leftover_is_ended_and_start_retried(self):
        be, calls = self._start(fails=1, killed=2)
        self.assertEqual(len(calls), 2)
        self.assertIsNotNone(be.page)

    def test_nothing_to_end_reports_the_error(self):
        from m365_cli.backends.base import BackendError
        with self.assertRaises(BackendError):
            self._start(fails=1, killed=0)

    def test_never_touches_other_profiles_off_windows(self):
        from m365_cli import procinfo
        if os.name != "nt":
            self.assertEqual(procinfo.kill_browsers_using("C:/p"), 0)


class LauncherTellsTheUser(unittest.TestCase):
    """The bridge runs in its own minimized console: what it needs from the user must reach the user's terminal."""

    def _env(self, cfg: dict, script: dict):
        import contextlib
        import io
        tmp = Path(tempfile.mkdtemp())
        (tmp / "home").mkdir()
        (tmp / "home" / "bridge.json").write_text(json.dumps(cfg), encoding="utf-8")
        (tmp / "fake.json").write_text(json.dumps(dict(script, trace_dir=str(tmp / "trace"))), encoding="utf-8")
        saved = dict(os.environ)
        os.environ.update(M365_BRIDGE_FAKE_BACKEND=str(tmp / "fake.json"), M365_HOME=str(tmp / "home"),
                          PYTHONPATH=str(BRIDGE), PYTHONIOENCODING="utf-8")
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        out = io.StringIO()
        return out, contextlib.redirect_stdout(out)

    def _kill(self, port):
        from m365_bridge import state
        pid = state.read(port).get("pid")
        if pid:
            try:
                os.kill(pid, 9)
            except OSError:
                pass

    def test_why_the_bridge_stopped_is_shown(self):
        from m365_bridge import launcher
        out, redirect = self._env({"auto_login": False}, {"replies": ["hi"], "not_signed_in": 1})
        port = _free_port()
        with redirect:
            ok = launcher.start_bridge(port)
        self.assertFalse(ok)
        self.assertIn("Not signed in", out.getvalue())

    def test_sign_in_is_announced_and_waited_for(self):
        from m365_bridge import launcher
        out, redirect = self._env({}, {"replies": ["hi"], "not_signed_in": 1, "login_sleep": 4})
        port = _free_port()
        old = launcher.READY_WAIT
        launcher.READY_WAIT = 3                     # shorter than the sign-in: only the sign-in wait can save it
        try:
            with redirect:
                ok = launcher.start_bridge(port)
        finally:
            launcher.READY_WAIT = old
            self._kill(port)
        self.assertTrue(ok, out.getvalue())
        self.assertIn("Sign in to Microsoft in the Edge window", out.getvalue())


if __name__ == "__main__":
    unittest.main()
