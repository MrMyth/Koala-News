import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.core import paths
from app.core.settings import SETTINGS
from app.ui.main_window import MainWindow


class OpmlBackupTests(unittest.TestCase):
    def test_schedule_disabled_then_due_uses_only_opml_backups(self):
        window = MainWindow.__new__(MainWindow)
        window._opml_backup_timer = Mock()
        window._quitting = False
        window._maintenance = False
        with patch.object(SETTINGS, "get", return_value=False):
            window._schedule_opml_backup()
        window._opml_backup_timer.stop.assert_called_once()
        window._opml_backup_timer.start.assert_not_called()

        window._opml_backup_timer.reset_mock()
        with patch.object(SETTINGS, "get", return_value=True), \
                patch.object(window, "_opml_backup_delay_ms", return_value=12345):
            window._schedule_opml_backup()
        window._opml_backup_timer.start.assert_called_once_with(12345)

    def test_delay_ignores_database_backups_and_uses_opml_mtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "koala_auto_backup_20990101_000000.db").write_bytes(b"db")
            (root / "unrelated.opml").write_text("", encoding="utf-8")
            with patch.object(paths, "BACKUPS_DIR", root), \
                    patch("app.ui.main_window._integer_setting", return_value=1):
                window = MainWindow.__new__(MainWindow)
                self.assertEqual(window._opml_backup_delay_ms(), 0)
                opml = root / "koala_opml_auto_backup_20200101_000000.opml"
                opml.write_text("<opml/>", encoding="utf-8")
                due = time.time() + 86400 - 30
                past = time.time() - 86400
                # Make OPML old, proving DB backups don't affect delay.
                os_utime(opml, past)
                self.assertEqual(window._opml_backup_delay_ms(), 0)
                os_utime(opml, time.time())
                self.assertGreater(window._opml_backup_delay_ms(), 0)
                self.assertLessEqual(window._opml_backup_delay_ms(), 86400000)

    def test_run_starts_opml_export_when_due(self):
        window = MainWindow.__new__(MainWindow)
        window._quitting = False
        window._maintenance = False
        window._opml_backup_in_progress = False
        window._opml_backup_worker = None
        window._opml_backup_timer = Mock()
        target = Path("scheduled.opml")
        with patch.object(SETTINGS, "get", return_value=True), \
                patch.object(window, "_opml_backup_delay_ms", return_value=0), \
                patch.object(window, "_opml_backup_target", return_value=target), \
                patch.object(paths, "BACKUPS_DIR", Path(tempfile.gettempdir())), \
                patch("app.ui.main_window.OpmlWorker") as worker_type:
            worker = worker_type.return_value
            window._run_opml_backup()
        worker_type.assert_called_once_with("export", target, window)
        worker.start.assert_called_once()
        self.assertIs(window._opml_backup_worker, worker)
        self.assertTrue(window._opml_backup_in_progress)

    def test_finished_success_prunes_and_reschedules(self):
        window = MainWindow.__new__(MainWindow)
        window._quitting = False
        window._maintenance = False
        window._opml_backup_in_progress = True
        window._opml_backup_worker = SimpleNamespace(
            error=None, database_error=None, result=1, path=Path("x.opml"))
        with patch.object(SETTINGS, "get", return_value=True), \
                patch.object(window, "_prune_opml_backups") as prune, \
                patch.object(window, "_schedule_opml_backup") as schedule:
            window._opml_backup_finished()
        prune.assert_called_once()
        schedule.assert_called_once()
        self.assertFalse(window._opml_backup_in_progress)
        self.assertIsNone(window._opml_backup_worker)

    def test_prune_keeps_newest_opml_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index in range(4):
                path = root / f"koala_opml_auto_backup_2020010{index}_000000.opml"
                path.write_text(str(index), encoding="utf-8")
                os_utime(path, time.time() + index)
            (root / "koala_auto_backup_20990101_000000.db").write_bytes(b"db")
            window = MainWindow.__new__(MainWindow)
            with patch.object(paths, "BACKUPS_DIR", root), \
                    patch("app.ui.main_window._integer_setting", return_value=2):
                window._prune_opml_backups()
            remaining = sorted(path.name for path in root.glob("koala_opml_auto_backup_*.opml"))
            self.assertEqual(len(remaining), 2)
            self.assertTrue(any("20200103" in name for name in remaining))
            self.assertTrue((root / "koala_auto_backup_20990101_000000.db").exists())

    def test_target_is_opml_and_never_reuses_existing(self):
        window = MainWindow.__new__(MainWindow)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(paths, "BACKUPS_DIR", Path(directory)), \
                patch("app.ui.main_window.time.strftime", return_value="20260101_120000"):
            first = window._opml_backup_target()
            first.touch()
            second = window._opml_backup_target()
        self.assertEqual(first.suffix, ".opml")
        self.assertEqual(second.suffix, ".opml")
        self.assertNotEqual(first, second)


def os_utime(path: Path, timestamp: float) -> None:
    import os
    os.utime(path, (timestamp, timestamp))


if __name__ == "__main__":
    unittest.main()
