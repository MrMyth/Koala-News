import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core import paths


class PycacheCleanupTests(unittest.TestCase):
    def test_removes_nested_caches_and_keeps_source_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app_cache = root / "app" / "__pycache__"
            venv_cache = root / ".venv" / "Lib" / "site-packages" / "dep" / "__pycache__"
            for cache in (app_cache, venv_cache):
                cache.mkdir(parents=True)
                (cache / "module.pyc").write_bytes(b"bytecode")
            source = root / "app" / "module.py"
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text("value = 1", encoding="utf-8")

            with patch.object(paths, "BASE_DIR", root):
                self.assertEqual(paths.cleanup_pycache(), 1)
                self.assertFalse(app_cache.exists())
                # Dependency caches are deliberately left untouched.
                self.assertTrue(venv_cache.exists())
                self.assertTrue(source.is_file())
                self.assertEqual(paths.cleanup_pycache(), 0)

    def test_locked_cache_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / "app" / "__pycache__"
            cache.mkdir(parents=True)
            with patch.object(paths, "BASE_DIR", root), \
                    patch("shutil.rmtree", side_effect=OSError("in use")):
                self.assertEqual(paths.cleanup_pycache(), 0)
            self.assertTrue(cache.is_dir())

    def test_scan_failure_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(paths, "BASE_DIR", Path(directory)), \
                    patch("os.walk", side_effect=OSError("gone")):
                self.assertEqual(paths.cleanup_pycache(), 0)


class ResourceRefreshTests(unittest.TestCase):
    def test_stale_bundles_are_refreshed_but_newer_user_files_survive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            asset_sounds = root / "assets" / "sounds"
            asset_images = root / "assets" / "images"
            sounds = root / "sounds"
            icons = root / "icons"
            for folder in (asset_sounds, asset_images, sounds, icons):
                folder.mkdir(parents=True)

            (asset_sounds / "sound1.wav").write_bytes(b"new bundle")
            (sounds / "sound1.wav").write_bytes(b"old copy")
            os.utime(sounds / "sound1.wav", (1_000, 1_000))
            os.utime(asset_sounds / "sound1.wav", (2_000, 2_000))

            (asset_images / "koala.png").write_bytes(b"old bundle")
            (icons / "koala.png").write_bytes(b"user file")
            os.utime(asset_images / "koala.png", (1_000, 1_000))
            os.utime(icons / "koala.png", (2_000, 2_000))

            with patch.object(paths, "ASSETS_SOUNDS", asset_sounds), \
                    patch.object(paths, "ASSETS_IMAGES", asset_images), \
                    patch.object(paths, "SOUNDS_DIR", sounds), \
                    patch.object(paths, "ICONS_DIR", icons):
                paths.ensure_resources()

            self.assertEqual((sounds / "sound1.wav").read_bytes(), b"new bundle")
            self.assertEqual((icons / "koala.png").read_bytes(), b"user file")


class BackupNameTests(unittest.TestCase):
    def test_backup_target_never_reuses_an_existing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backups = root / "backups"
            backups.mkdir()
            with patch.object(paths, "BACKUPS_DIR", backups), \
                    patch("time.strftime", return_value="20260101_000000"):
                first = paths.copy_db_backup_target()
                first.touch()
                second = paths.copy_db_backup_target()
                scheduled = paths.copy_db_backup_target("koala_auto_backup")
            self.assertEqual(first.name, "koala_backup_20260101_000000.db")
            self.assertEqual(second.name, "koala_backup_20260101_000000_1.db")
            self.assertEqual(scheduled.name, "koala_auto_backup_20260101_000000.db")


if __name__ == "__main__":
    unittest.main()
