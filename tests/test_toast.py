import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core import AUMID, APP_ID
from app.notifications import toast


def wait_for_dispatcher(dispatcher, timeout=2):
    deadline = time.monotonic() + timeout
    while not dispatcher.is_idle():
        if time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    return dispatcher.is_idle()


class ToastTests(unittest.TestCase):
    def test_one_aumid_is_shared_with_the_process(self):
        self.assertEqual(AUMID, APP_ID)
        source = (Path(__file__).resolve().parents[1] / "app" / "notifications" / "toast.py")
        self.assertNotIn("KoalaNews.App", source.read_text(encoding="utf-8"))

    def test_notifier_uses_the_shared_aumid(self):
        with patch.object(toast.sys, "platform", "win32"), \
                patch.dict(os.environ, {"QT_QPA_PLATFORM": "minimal"}), \
                patch.object(toast.subprocess, "Popen") as popen:
            popen.return_value.wait.return_value = 0
            self.assertTrue(toast.show_native_toast("Title", "Body"))
        popen.return_value.wait.assert_called_once_with(timeout=5)
        script = popen.call_args.args[0][-1]
        self.assertIn(f"CreateToastNotifier('{AUMID}')", script)
        self.assertIn(f"SetCurrentProcessExplicitAppUserModelID('{AUMID}')", script)
        self.assertNotIn("1AC14E77", script)
        self.assertNotIn("WindowsPowerShell", script)
        self.assertNotIn("KoalaNews.App", script)

    def test_custom_favicon_is_used_and_missing_icon_falls_back_to_app_icon(self):
        with tempfile.TemporaryDirectory() as td:
            icons = Path(td)
            app_icon = icons / "koala.png"
            favicon = icons / "source favicon.png"
            app_icon.write_bytes(b"app png")
            favicon.write_bytes(b"favicon png")
            with patch.object(toast.sys, "platform", "win32"), \
                    patch.dict(os.environ, {"QT_QPA_PLATFORM": "minimal"}), \
                    patch.object(toast.paths, "ICONS_DIR", icons), \
                    patch.object(toast.subprocess, "Popen") as popen:
                popen.return_value.wait.return_value = 0
                self.assertTrue(toast.show_native_toast("Title", "Body", favicon))
                script = popen.call_args.args[0][-1]
                self.assertIn(favicon.as_uri(), script)
                self.assertNotIn(app_icon.as_uri(), script)
                self.assertIn('<audio silent="true"/>', script)

                self.assertTrue(toast.show_native_toast("Title", "Body", icons / "missing.png"))
                script = popen.call_args.args[0][-1]
                self.assertIn(app_icon.as_uri(), script)

    def test_registers_aumid_with_display_name_and_icon(self):
        icons = Path(__file__).resolve().parents[1] / "icons"
        with patch.object(toast.sys, "platform", "win32"), \
                patch.object(toast, "winreg", create=True) as winreg, \
                patch.object(toast, "ctypes"), \
                patch.object(toast.paths, "ICONS_DIR", icons), \
                patch.object(toast, "_aumid_registered", False):
            toast.register_aumid()
        key = winreg.CreateKeyEx.call_args.args
        self.assertEqual(key[0], winreg.HKEY_CURRENT_USER)
        self.assertEqual(key[1], f"Software\\Classes\\AppUserModelId\\{AUMID}")
        values = [call.args for call in winreg.SetValueEx.call_args_list]
        self.assertTrue(any(v[1:3] == ("DisplayName", 0) and v[4] == "Koala News"
                            for v in values))
        self.assertTrue(any(v[1:3] == ("IconUri", 0)
                            and str(v[4]) == str(icons / "koala.png")
                            for v in values))

    def test_registration_is_best_effort_when_registry_fails(self):
        with patch.object(toast.sys, "platform", "win32"), \
                patch.object(toast, "winreg", create=True) as winreg, \
                patch.object(toast, "_aumid_registered", False):
            winreg.CreateKeyEx.side_effect = OSError("denied")
            toast.register_aumid()

    def test_aumid_failures_remain_retryable(self):
        with patch.object(toast.sys, "platform", "win32"), \
                patch.object(toast, "ctypes") as ctypes, \
                patch.object(toast, "_aumid_set", False):
            shell = ctypes.windll.shell32
            shell.SetCurrentProcessExplicitAppUserModelID.side_effect = OSError("denied")
            toast._ensure_aumid()
            self.assertFalse(toast._aumid_set)
            shell.SetCurrentProcessExplicitAppUserModelID.side_effect = None
            toast._ensure_aumid()
            self.assertTrue(toast._aumid_set)
            self.assertEqual(shell.SetCurrentProcessExplicitAppUserModelID.call_count, 2)

        with patch.object(toast.sys, "platform", "win32"), \
                patch.object(toast, "winreg", create=True) as winreg, \
                patch.object(toast, "ctypes") as ctypes, \
                patch.object(toast, "_aumid_registered", False), \
                patch.object(toast, "_aumid_set", True):
            winreg.CreateKeyEx.side_effect = OSError("denied")
            toast.register_aumid()
            self.assertFalse(toast._aumid_registered)
            winreg.CreateKeyEx.side_effect = None
            ctypes.windll.shell32.SHChangeNotify.side_effect = OSError("denied")
            toast.register_aumid()
            self.assertFalse(toast._aumid_registered)
            ctypes.windll.shell32.SHChangeNotify.side_effect = None
            toast.register_aumid()
            self.assertTrue(toast._aumid_registered)
            self.assertEqual(winreg.CreateKeyEx.call_count, 3)

    def test_toast_markup_survives_the_powershell_quoting(self):
        # The markup is embedded into a single-quoted PowerShell string: any
        # raw single quote inside it would end the string and kill the script
        # (the toast then silently never showed, TZ 7.1).
        with tempfile.TemporaryDirectory() as td:
            icons = Path(td)
            (icons / "koala.png").write_bytes(b"png")
            with patch.object(toast.sys, "platform", "win32"), \
                    patch.dict(os.environ, {"QT_QPA_PLATFORM": "minimal"}), \
                    patch.object(toast.paths, "ICONS_DIR", icons), \
                    patch.object(toast.subprocess, "Popen") as popen:
                popen.return_value.wait.return_value = 0
                self.assertTrue(toast.show_native_toast(
                    "Заголовок 'с кавычкой' и <тегами>", "Тело & \"текст\""))
        script = popen.call_args.args[0][-1]
        markup = script[script.find("$xml.LoadXml('") + len("$xml.LoadXml('"):
                        script.rfind("');")]
        self.assertNotIn("'", markup)
        self.assertIn('template="ToastGeneric"', markup)
        self.assertIn('placement="appLogoOverride"', markup)
        self.assertIn("file:///", markup)
        self.assertTrue(markup.split('src="', 1)[1].split('"', 1)[0].lower().endswith("koala.png"))
        self.assertIn("<text>Заголовок &#x27;с кавычкой&#x27; и &lt;тегами&gt;</text>", markup)
        self.assertIn("<text>Тело &amp; &quot;текст&quot;</text>", markup)
        self.assertTrue(markup.startswith("<toast"))
        self.assertIn('duration="short"', markup)
        self.assertTrue(markup.endswith("</toast>"))

    def test_powershell_failure_is_reported(self):
        with patch.object(toast.sys, "platform", "win32"), \
                patch.dict(os.environ, {"QT_QPA_PLATFORM": "minimal"}), \
                patch.object(toast.subprocess, "Popen") as popen:
            popen.return_value.wait.return_value = 1
            self.assertFalse(toast.show_native_toast("Title", "Body"))

    def test_timed_out_toast_is_stopped_and_reported_as_failed(self):
        with patch.object(toast.sys, "platform", "win32"), \
                patch.dict(os.environ, {"QT_QPA_PLATFORM": "minimal"}), \
                patch.object(toast.subprocess, "Popen") as popen:
            popen.return_value.wait.side_effect = [toast.subprocess.TimeoutExpired("powershell", 5), 0]
            self.assertFalse(toast.show_native_toast("Title", "Body"))
        popen.return_value.kill.assert_called_once_with()
        self.assertEqual(popen.return_value.wait.call_count, 2)

    def test_dispatcher_returns_while_native_toast_is_blocked(self):
        started = threading.Event()
        release = threading.Event()
        failed = threading.Event()

        def blocked(*args):
            started.set()
            release.wait(5)
            return True

        dispatcher = toast.ToastDispatcher()
        with patch.object(toast.sys, "platform", "win32"), \
                patch.dict(os.environ, {"QT_QPA_PLATFORM": "minimal"}), \
                patch.object(toast, "show_native_toast", side_effect=blocked):
            try:
                before = time.monotonic()
                self.assertTrue(dispatcher.submit("Title", "Body", on_failure=failed.set))
                self.assertLess(time.monotonic() - before, 0.5)
                self.assertTrue(started.wait(2))
            finally:
                release.set()
            self.assertTrue(wait_for_dispatcher(dispatcher))
        self.assertFalse(failed.is_set())

    def test_dispatcher_survives_unexpected_toast_exception(self):
        failed = threading.Event()
        attempted = threading.Event()
        calls = 0

        def flaky(*args):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("unexpected")
            attempted.set()
            return False

        dispatcher = toast.ToastDispatcher()
        with patch.object(toast.sys, "platform", "win32"), \
                patch.dict(os.environ, {"QT_QPA_PLATFORM": "minimal"}), \
                patch.object(toast, "show_native_toast", side_effect=flaky):
            dispatcher.submit("First", "Body")
            dispatcher.submit("Second", "Body", on_failure=failed.set)
            self.assertTrue(failed.wait(2))
            self.assertTrue(attempted.is_set())
            self.assertTrue(wait_for_dispatcher(dispatcher))
        self.assertEqual(calls, 2)

    def test_dispatcher_shutdown_drains_queue_and_rejects_new_tasks(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        def blocked(title, body, icon_path=None):
            calls.append(title)
            started.set()
            release.wait(2)
            return True

        dispatcher = toast.ToastDispatcher()
        with patch.object(toast.sys, "platform", "win32"), \
                patch.dict(os.environ, {"QT_QPA_PLATFORM": "minimal"}), \
                patch.object(toast, "show_native_toast", side_effect=blocked):
            self.assertTrue(dispatcher.submit("First", "Body"))
            self.assertTrue(dispatcher.submit("Second", "Body"))
            self.assertTrue(started.wait(2))
            timer = threading.Timer(0.05, release.set)
            timer.start()
            try:
                self.assertTrue(dispatcher.shutdown(timeout=2))
            finally:
                release.set()
                timer.join()
        self.assertEqual(calls, ["First", "Second"])
        self.assertFalse(dispatcher._thread.is_alive())
        self.assertFalse(dispatcher.submit("Third", "Body"))

    def test_dispatcher_shutdown_timeout_fails_pending_tasks(self):
        started = threading.Event()
        release = threading.Event()
        active_failed = threading.Event()
        pending_failed = threading.Event()

        def blocked(*args):
            started.set()
            release.wait(2)
            return False

        dispatcher = toast.ToastDispatcher()
        with patch.object(toast.sys, "platform", "win32"), \
                patch.dict(os.environ, {"QT_QPA_PLATFORM": "minimal"}), \
                patch.object(toast, "show_native_toast", side_effect=blocked):
            dispatcher.submit("Active", "Body", on_failure=active_failed.set)
            dispatcher.submit("Pending", "Body", on_failure=pending_failed.set)
            self.assertTrue(started.wait(2))
            try:
                self.assertFalse(dispatcher.shutdown(timeout=0.02))
                self.assertTrue(pending_failed.is_set())
                self.assertFalse(active_failed.is_set())
            finally:
                release.set()
            self.assertTrue(active_failed.wait(2))
            dispatcher._thread.join(2)
        self.assertFalse(dispatcher._thread.is_alive())
        self.assertFalse(dispatcher.submit("Later", "Body"))

    def test_offscreen_runs_do_not_spawn_toast_processes(self):
        with patch.object(toast.sys, "platform", "win32"), \
                patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}), \
                patch.object(toast.subprocess, "Popen") as popen:
            self.assertFalse(toast.show_native_toast("Title", "Body"))
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
