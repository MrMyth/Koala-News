import ctypes
from ctypes import wintypes
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from copy import deepcopy
from pathlib import Path

from PySide6.QtNetwork import QLocalSocket

from app.core import AUMID, APP_ID
from app.core.settings import DEFAULTS
from app.database.schema import SCHEMA_VERSION


FROZEN_EXE = os.environ.get("KOALA_FROZEN_EXE")
_WINDOW_CLOSE = 0x0010


@unittest.skipUnless(
    sys.platform == "win32" and FROZEN_EXE,
    "Set KOALA_FROZEN_EXE to a built Koala News.exe to run the frozen smoke test",
)
class FrozenSmokeTests(unittest.TestCase):
    def test_built_app_starts_creates_portable_data_and_closes(self):
        source = Path(FROZEN_EXE).resolve()
        self.assertTrue(source.is_file(), source)

        probe = QLocalSocket()
        probe.connectToServer(f"{APP_ID}.single-instance")
        if probe.waitForConnected(500):
            probe.abort()
            self.skipTest("Koala News is already running")
        probe.abort()

        with tempfile.TemporaryDirectory(prefix="koala-frozen-smoke-") as directory:
            app_dir = Path(directory) / "Koala News"
            user_dirs = {"data", "settings", "logs", "cache", "backups", "sounds", "icons"}

            def ignore_user_data(current, names):
                if Path(current) == source.parent:
                    return user_dirs.intersection(names)
                return set()

            shutil.copytree(source.parent, app_dir, ignore=ignore_user_data)
            settings_dir = app_dir / "settings"
            settings_dir.mkdir()
            config = deepcopy(DEFAULTS)
            config.update({
                "offline_mode": True,
                "startup_check_mode": "never",
                "start_minimized": False,
                "minimize_to_tray": False,
                "close_to_tray": False,
                "daily_digest_enabled": False,
                "load_images": False,
                "fetch_full_text": False,
                "game_deals_enabled": False,
                "notify": {**DEFAULTS["notify"], **{
                    key: False for key in DEFAULTS["notify"] if key != "mode"
                }},
                "sounds": {**DEFAULTS["sounds"], "enabled": False},
            })
            (settings_dir / "config.json").write_text(
                json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

            import winreg

            original_aumid = self._snapshot_aumid()
            self.addCleanup(self._restore_aumid, original_aumid)
            env = os.environ.copy()
            for name in ("QT_QPA_PLATFORM", "PYTHONHOME", "PYTHONPATH"):
                env.pop(name, None)
            process = subprocess.Popen(
                [str(app_dir / source.name)], cwd=app_dir, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                window = self._wait_for_window(process, 45)
                self.assertIsNotNone(
                    window, self._process_output(process, "No application window appeared"))
                post_message = ctypes.windll.user32.PostMessageW
                post_message.argtypes = [
                    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
                post_message.restype = wintypes.BOOL
                self.assertTrue(post_message(window, _WINDOW_CLOSE, 0, 0))
                stdout, stderr = process.communicate(timeout=45)
                self.assertEqual(process.returncode, 0, stdout + stderr)
            finally:
                if process.poll() is None:
                    subprocess.run(
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        capture_output=True, timeout=15,
                    )
                    process.communicate(timeout=15)

            self.assertTrue((app_dir / "logs" / "koala.log").is_file())
            for number in range(1, 10):
                self.assertTrue((app_dir / "sounds" / f"sound{number}.wav").is_file())
            for name in ("have-news.png", "no-news.png", "koala.png", "koala.ico"):
                self.assertTrue((app_dir / "icons" / name).is_file(), name)
            with sqlite3.connect(app_dir / "data" / "koala.db") as database:
                self.assertEqual(database.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                version = database.execute(
                    "SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
                self.assertEqual(version, str(SCHEMA_VERSION))

    def _snapshot_aumid(self):
        import winreg

        key_path = rf"Software\Classes\AppUserModelId\{AUMID}"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                values = {}
                for name in ("DisplayName", "IconUri"):
                    try:
                        values[name] = winreg.QueryValueEx(key, name)
                    except FileNotFoundError:
                        pass
                return True, values
        except FileNotFoundError:
            return False, {}
        except OSError as exc:
            self.skipTest(f"Cannot snapshot the current AUMID registration: {exc}")

    def _restore_aumid(self, snapshot):
        import winreg

        existed, values = snapshot
        key_path = rf"Software\Classes\AppUserModelId\{AUMID}"
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path) as key:
            for name in ("DisplayName", "IconUri"):
                if name in values:
                    value, value_type = values[name]
                    winreg.SetValueEx(key, name, 0, value_type, value)
                else:
                    try:
                        winreg.DeleteValue(key, name)
                    except FileNotFoundError:
                        pass
        if not existed:
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key_path)
            except FileNotFoundError:
                pass
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)

    def _wait_for_window(self, process, timeout):
        user32 = ctypes.windll.user32
        enum_proc = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if process.poll() is not None:
                return None
            windows = []

            def collect_window(window, _):
                process_id = wintypes.DWORD()
                user32.GetWindowThreadProcessId(window, ctypes.byref(process_id))
                if process_id.value == process.pid and user32.IsWindowVisible(window):
                    windows.append(window)
                return True

            user32.EnumWindows(enum_proc(collect_window), 0)
            if windows:
                return windows[0]
            time.sleep(0.1)
        return None

    def _process_output(self, process, fallback):
        if process.poll() is None:
            return fallback
        stdout, stderr = process.communicate(timeout=5)
        return stdout + stderr or fallback


if __name__ == "__main__":
    unittest.main()
