import os
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services.cache_cleaner import (
    CacheCleanWorker, cleanup_browser_cache, cleanup_image_cache,
)

_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

_info_patcher = patch("app.services.cache_cleaner.info")


def setUpModule():
    _info_patcher.start()


def tearDownModule():
    _info_patcher.stop()


def _make_file(directory: Path, name: str, *, age_days: float) -> Path:
    path = directory / name
    path.write_bytes(b"png")
    stamp = time.time() - age_days * 86400
    os.utime(path, (stamp, stamp))
    return path


def _link_directory(link: Path, target: Path) -> None:
    """Create a directory junction on Windows or a symlink elsewhere."""
    try:
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                           check=True, capture_output=True, text=True)
        else:
            os.symlink(target, link, target_is_directory=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise unittest.SkipTest(f"directory links are unavailable: {exc}") from exc


class CacheCleanerTests(unittest.TestCase):
    def test_old_files_are_removed_and_fresh_are_kept(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = _make_file(root, "old.png", age_days=40)
            fresh = _make_file(root, "fresh.png", age_days=1)
            deleted = cleanup_image_cache(root, max_age_days=30)
            self.assertEqual(deleted, 1)
            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists())

    def test_directories_and_links_are_never_touched(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_file(root, "plain.png", age_days=90)
            nested = root / "nested.png"
            nested.mkdir()
            link = None
            try:
                link = root / "linked.png"
                os.symlink(nested, link)
            except OSError as exc:
                self.skipTest(f"symlink privileges are unavailable: {exc}")
            deleted = cleanup_image_cache(root, max_age_days=30)
            self.assertEqual(deleted, 1)
            self.assertTrue(nested.is_dir())
            self.assertTrue(link.is_symlink())

    def test_missing_directory_returns_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(cleanup_image_cache(Path(directory) / "nope", 30), 0)

    def test_link_and_reparse_roots_are_rejected_before_scandir(self):
        link_info = SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_file_attributes=0)
        reparse_info = SimpleNamespace(
            st_mode=stat.S_IFDIR | 0o755,
            st_file_attributes=_REPARSE_POINT,
        )
        with tempfile.TemporaryDirectory() as directory:
            for info in (link_info, reparse_info):
                with self.subTest(mode=info.st_mode), \
                        patch.object(stat, "FILE_ATTRIBUTE_REPARSE_POINT", _REPARSE_POINT, create=True), \
                        patch.object(Path, "lstat", return_value=info), \
                        patch("app.services.cache_cleaner.os.scandir") as scandir:
                    self.assertEqual(cleanup_image_cache(Path(directory), 30), 0)
                    scandir.assert_not_called()

    def test_parent_directory_link_is_rejected_before_scandir(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            outside = base / "outside"
            cache = outside / "cache" / "images"
            cache.mkdir(parents=True)
            old = _make_file(cache, "keep.png", age_days=90)
            linked_parent = base / "linked-parent"
            _link_directory(linked_parent, outside)
            with patch("app.services.cache_cleaner.os.scandir") as scandir:
                self.assertEqual(cleanup_image_cache(linked_parent / "cache" / "images", 30), 0)
                scandir.assert_not_called()
            self.assertTrue(old.exists())

    def test_worker_reports_deleted_count(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_file(root, "old.png", age_days=90)
            worker = CacheCleanWorker(root, 30)
            results = []
            worker.done.connect(results.append)
            worker.run()
            self.assertEqual(results, [1])

    def test_cleanup_logs_removals(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _make_file(root, "old.png", age_days=90)
            with patch("app.services.cache_cleaner.info") as info_mock:
                cleanup_image_cache(root, 30)
            info_mock.assert_called_once()


class BrowserCacheCleanupTests(unittest.TestCase):
    def test_old_files_removed_recursively_and_dirs_pruned(self):
        from app.services.cache_cleaner import cleanup_browser_cache
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name) / "cache"
        pipeline = directory / "qtpipelinecache-x86_64-little_endian-llp64"
        pipeline.mkdir(parents=True)
        old_file = pipeline / "old.bin"
        old_file.write_bytes(b"old")
        fresh_file = directory / "fresh.bin"
        fresh_file.write_bytes(b"fresh")
        nested = directory / "nested" / "deep"
        nested.mkdir(parents=True)
        fresh_nested = nested / "fresh-deep.bin"
        fresh_nested.write_bytes(b"keep me")
        old_time = time.time() - 40 * 86400
        os.utime(old_file, (old_time, old_time))
        deleted = cleanup_browser_cache(directory, 30)
        self.assertEqual(deleted, 1)
        self.assertFalse(old_file.exists())
        self.assertFalse(pipeline.exists())          # emptied dir pruned
        self.assertTrue(fresh_file.exists())         # fresh files stay
        self.assertTrue(fresh_nested.exists())       # fresh files in nested dirs stay
        self.assertTrue(nested.exists())             # dirs with fresh files stay

    def test_cleanup_never_removes_the_root_or_new_files(self):
        from app.services.cache_cleaner import cleanup_browser_cache
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name) / "cache"
        directory.mkdir()
        (directory / "just-created.bin").write_bytes(b"now")
        self.assertEqual(cleanup_browser_cache(directory, 30), 0)
        self.assertTrue(directory.exists())
        self.assertTrue((directory / "just-created.bin").exists())

    def test_missing_directory_is_safe(self):
        from app.services.cache_cleaner import cleanup_browser_cache
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.assertEqual(cleanup_browser_cache(Path(temporary.name) / "absent", 30), 0)

    def test_link_and_reparse_roots_are_rejected_before_walk(self):
        link_info = SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_file_attributes=0)
        reparse_info = SimpleNamespace(
            st_mode=stat.S_IFDIR | 0o755,
            st_file_attributes=_REPARSE_POINT,
        )
        with tempfile.TemporaryDirectory() as directory:
            for info in (link_info, reparse_info):
                with self.subTest(mode=info.st_mode), \
                        patch.object(stat, "FILE_ATTRIBUTE_REPARSE_POINT", _REPARSE_POINT, create=True), \
                        patch.object(Path, "lstat", return_value=info), \
                        patch("app.services.cache_cleaner.os.walk") as walk:
                    self.assertEqual(cleanup_browser_cache(Path(directory), 30), 0)
                    walk.assert_not_called()

    def test_non_directory_root_is_rejected_before_walk(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "file"
            root.write_bytes(b"not a cache")
            with patch("app.services.cache_cleaner.os.walk") as walk:
                self.assertEqual(cleanup_browser_cache(root, 30), 0)
                walk.assert_not_called()
            self.assertEqual(root.read_bytes(), b"not a cache")

    def test_child_directory_links_are_not_followed(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "cache"
            root.mkdir()
            outside = base / "outside"
            outside.mkdir()
            old = _make_file(outside, "keep.bin", age_days=90)
            try:
                os.symlink(outside, root / "linked", target_is_directory=True)
            except OSError:
                self.skipTest("symlink privileges are unavailable")
            self.assertEqual(cleanup_browser_cache(root, 30), 0)
            self.assertTrue(old.exists())
            self.assertTrue((root / "linked").is_symlink())

    def test_parent_directory_link_is_rejected_before_walk(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            outside = base / "outside"
            cache = outside / "cache" / "webengine"
            cache.mkdir(parents=True)
            old = _make_file(cache, "keep.bin", age_days=90)
            linked_parent = base / "linked-parent"
            _link_directory(linked_parent, outside)
            with patch("app.services.cache_cleaner.os.walk") as walk:
                self.assertEqual(cleanup_browser_cache(linked_parent / "cache" / "webengine", 30), 0)
                walk.assert_not_called()
            self.assertTrue(old.exists())

    def test_parent_reparse_point_is_rejected_before_walk_on_any_platform(self):
        reparse_info = SimpleNamespace(
            st_mode=stat.S_IFDIR | 0o755,
            st_file_attributes=_REPARSE_POINT,
        )
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            parent = base / "parent"
            cache = parent / "cache" / "webengine"
            cache.mkdir(parents=True)
            old = _make_file(cache, "keep.bin", age_days=90)
            real_lstat = Path.lstat

            def lstat(path):
                if path == parent:
                    return reparse_info
                return real_lstat(path)

            with patch.object(stat, "FILE_ATTRIBUTE_REPARSE_POINT", _REPARSE_POINT, create=True), \
                    patch.object(Path, "lstat", lstat), \
                    patch("app.services.cache_cleaner.os.walk") as walk:
                self.assertEqual(cleanup_browser_cache(cache, 30), 0)
                walk.assert_not_called()
            self.assertTrue(old.exists())


if __name__ == "__main__":
    unittest.main()
