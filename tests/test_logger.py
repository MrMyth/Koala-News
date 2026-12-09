import logging
import os
import tempfile
import time
import unittest
from logging.handlers import RotatingFileHandler
from pathlib import Path
from unittest.mock import patch

from app.core import logger, paths


class LoggerLimitTests(unittest.TestCase):
    def test_update_size_limit_applies_and_is_robust_to_bad_values(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(paths, "LOGS_DIR", Path(directory) / "logs"), \
                patch.object(logger, "_log", None):
            koala_logger = logging.getLogger("koala")
            with patch.object(koala_logger, "handlers", []), \
                    patch.object(koala_logger, "level", koala_logger.level), \
                    patch.object(koala_logger, "propagate", koala_logger.propagate):
                try:
                    built = logger.setup()
                    handler = next(h for h in built.handlers
                                   if isinstance(h, RotatingFileHandler))
                    logger.update_size_limit(5)
                    self.assertEqual(handler.maxBytes, 5 * 1024 * 1024)
                    applied = handler.maxBytes
                    logger.update_size_limit("not-a-number")
                    self.assertEqual(handler.maxBytes, applied)
                    logger.update_size_limit(0)
                    self.assertEqual(handler.maxBytes, 256 * 1024)
                finally:
                    # Windows cannot remove the temp directory while its log file
                    # is open, so close every handler created by this test first.
                    for created in koala_logger.handlers[:]:
                        koala_logger.removeHandler(created)
                        created.close()


class LoggerCleanupTests(unittest.TestCase):
    def test_cleanup_removes_only_old_rotated_logs(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(paths, "LOGS_DIR", Path(directory)):
            folder = Path(directory)
            now = time.time()
            names_and_ages = {
                logger.LOG_FILE_NAME: 90,
                f"{logger.LOG_FILE_NAME}.1": logger.LOG_MAX_AGE_DAYS + 1,
                f"{logger.LOG_FILE_NAME}.2": logger.LOG_MAX_AGE_DAYS - 1,
                f"{logger.LOG_FILE_NAME}.10": 90,
                f"{logger.LOG_FILE_NAME}.old": 90,
                "other.log.1": 90,
            }
            for name, age_days in names_and_ages.items():
                path = folder / name
                path.write_text(name, encoding="utf-8")
                timestamp = now - age_days * 24 * 60 * 60
                os.utime(path, (timestamp, timestamp))
            matching_directory = folder / f"{logger.LOG_FILE_NAME}.3"
            matching_directory.mkdir()

            self.assertEqual(logger.cleanup_old_logs(), 2)
            self.assertFalse((folder / f"{logger.LOG_FILE_NAME}.1").exists())
            self.assertFalse((folder / f"{logger.LOG_FILE_NAME}.10").exists())
            for name in names_and_ages:
                if name not in {f"{logger.LOG_FILE_NAME}.1", f"{logger.LOG_FILE_NAME}.10"}:
                    self.assertTrue((folder / name).is_file(), name)
            self.assertTrue(matching_directory.is_dir())

    def test_cleanup_handles_missing_or_unreadable_log_directory(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(paths, "LOGS_DIR", Path(directory) / "missing"):
            self.assertEqual(logger.cleanup_old_logs(), 0)
        with patch.object(Path, "iterdir", side_effect=OSError("unreadable")):
            self.assertEqual(logger.cleanup_old_logs(), 0)


if __name__ == "__main__":
    unittest.main()
