import os
import sqlite3
from contextlib import closing
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from app.database.schema import SCHEMA_VERSION
from app.parsers.platforms import GAME_DEALS_KIND, GAME_DEALS_URLS


PREAMBLE = r'''
import os
import sys
from pathlib import Path
from app.core import paths
root = Path(sys.argv[1])
paths.BASE_DIR = root
paths.DATA_DIR = root / "data"
paths.SETTINGS_DIR = root / "settings"
paths.SOUNDS_DIR = root / "sounds"
paths.ICONS_DIR = root / "icons"
paths.CACHE_DIR = root / "cache"
paths.IMAGES_CACHE = paths.CACHE_DIR / "images"
paths.WEBENGINE_CACHE = paths.CACHE_DIR / "webengine"
paths.LOGS_DIR = root / "logs"
paths.BACKUPS_DIR = root / "backups"
paths.DB_PATH = paths.DATA_DIR / "koala.db"
paths.CONFIG_PATH = paths.SETTINGS_DIR / "config.json"
paths.ensure_dirs()
stale_cache = root / "app" / "__pycache__"
stale_cache.mkdir(parents=True)
(stale_cache / "old.pyc").write_bytes(b"stale")
paths.SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
paths.CONFIG_PATH.write_text('{}', encoding='utf-8')
import app.core.single_instance as single
single.SERVER_NAME = "koala-startup-test-" + os.urandom(6).hex()
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
import main
from app.services.http_client import HttpClient
async def offline_probe(self, timeout=6):
    return False
HttpClient.reachable = offline_probe
class TestApplication(QApplication):
    def __init__(self, args):
        super().__init__(args)
        QTimer.singleShot(250, self.close_window)
    def close_window(self):
        next(widget for widget in self.topLevelWidgets()
             if isinstance(widget, main.MainWindow)).close()
main.QApplication = TestApplication
'''

TAIL = r'''raise SystemExit(main.main())
'''


class StartupTests(unittest.TestCase):
    def run_main(self, extra_setup=""):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        result = subprocess.run([sys.executable, "-c", PREAMBLE + extra_setup + TAIL,
                                 directory.name], env=env, capture_output=True,
                                text=True, timeout=20)
        return result, Path(directory.name)

    def test_main_starts_and_creates_portable_data(self):
        result, root = self.run_main()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((root / "app" / "__pycache__").exists())
        for number in range(1, 10):
            self.assertTrue((root / "sounds" / f"sound{number}.wav").is_file())
        for name in ("have-news.png", "no-news.png", "koala.png"):
            image = root / "icons" / name
            self.assertTrue(image.is_file(), name)
            self.assertEqual(image.read_bytes()[:8], b"\x89PNG\r\n\x1a\n",
                             f"{name} is not a PNG")
        for name in ("koala.ico",):
            ico = root / "icons" / name
            self.assertTrue(ico.is_file(), name)
            with ico.open("rb") as handle:
                header = handle.read(4)
            self.assertEqual(header, b"\x00\x00\x01\x00", f"{name} is not an ICO")
        with closing(sqlite3.connect(root / "data" / "koala.db")) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0],
                             str(SCHEMA_VERSION))
            self.assertEqual({row[0] for row in db.execute(
                "SELECT url FROM sources WHERE kind=?", (GAME_DEALS_KIND,))},
                set(GAME_DEALS_URLS))
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM sources WHERE kind='twitch_drops'").fetchone()[0], 0)

    def test_startup_removes_only_old_rotated_logs(self):
        extra = '''
import time
def aged_log(name, age_days):
    path = paths.LOGS_DIR / name
    path.write_text(name, encoding="utf-8")
    timestamp = time.time() - age_days * 24 * 60 * 60
    os.utime(path, (timestamp, timestamp))
aged_log("koala.log", 90)
aged_log("koala.log.9", 90)
aged_log("koala.log.1", 1)
aged_log("other.log.1", 90)
'''
        result, root = self.run_main(extra)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((root / "logs" / "koala.log").is_file())
        self.assertTrue((root / "logs" / "koala.log.1").is_file())
        self.assertTrue((root / "logs" / "other.log.1").is_file())
        self.assertFalse((root / "logs" / "koala.log.9").exists())

    def test_second_launch_notifies_and_exits_without_opening_database(self):
        extra = '''
from app.core.single_instance import SingleInstance
holder = SingleInstance()
assert holder.acquire()
main.QMessageBox.information = lambda parent, title, text: print("ALREADY:" + title)
'''
        result, root = self.run_main(extra)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ALREADY:", result.stdout)
        self.assertFalse((root / "data" / "koala.db").exists())


if __name__ == "__main__":
    unittest.main()
