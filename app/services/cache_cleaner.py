"""Image cache cleanup: automatic and manual removal of outdated files (TZ 10.11)."""
from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from app.core.fs_utils import is_link
from app.core.logger import info
from app.core.paths import _safe_directory


def _safe_cache_root(directory: Path) -> Path | None:
    """Return a real directory only when every ancestor is link-free."""
    root = Path(os.path.abspath(directory))
    return root if _safe_directory(root) else None


def cleanup_image_cache(directory: Path, max_age_days: int) -> int:
    """Delete regular cache files older than max_age_days; return the deleted count.

    Never raises: a locked or unreadable file is kept until the next cleanup.
    """
    root = _safe_cache_root(directory)
    if root is None:
        return 0
    try:
        cutoff = time.time() - max(0, int(max_age_days)) * 86400
        entries = list(os.scandir(root))
    except OSError:
        return 0
    deleted = 0
    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                continue
            file_info = entry.stat(follow_symlinks=False)
            if is_link(file_info) or not stat.S_ISREG(file_info.st_mode):
                continue
            if file_info.st_mtime >= cutoff:
                continue
            os.unlink(entry.path)
            deleted += 1
        except OSError:
            continue
    if deleted:
        info("Image cache cleanup removed %d file(s)", deleted)
    return deleted


def cleanup_browser_cache(directory: Path, max_age_days: int) -> int:
    """Delete outdated browser (WebEngine) cache files recursively (TZ 10.11).

    Old files are removed at any depth, subdirectories emptied by the cleanup
    are pruned, the root itself is kept.  Never raises: locked files (e.g. a
    video playing while the cleanup runs) stay until the next cleanup."""
    deleted = 0
    root = _safe_cache_root(directory)
    if root is None:
        return 0
    try:
        cutoff = time.time() - max(0, int(max_age_days)) * 86400
    except OSError:
        return 0
    directories: list[tuple[Path, list[str]]] = []
    try:
        for current, subdirs, files in os.walk(root, topdown=True):
            current_path = Path(current)
            safe_subdirs = []
            for name in subdirs:
                try:
                    # os.walk follows Windows junctions even with followlinks=False.
                    if is_link((current_path / name).lstat()):
                        continue
                except OSError:
                    continue
                safe_subdirs.append(name)
            subdirs[:] = safe_subdirs
            directories.append((current_path, files))
    except OSError:
        pass
    for current_path, files in reversed(directories):
        for name in files:
            path = current_path / name
            try:
                file_info = path.stat(follow_symlinks=False)
                if is_link(file_info) or not stat.S_ISREG(file_info.st_mode):
                    continue
                if file_info.st_mtime >= cutoff:
                    continue
                path.unlink()
                deleted += 1
            except OSError:
                continue
        if current_path != root:
            try:
                if not any(current_path.iterdir()):
                    current_path.rmdir()
            except OSError:
                continue
    if deleted:
        info("Browser cache cleanup removed %d file(s)", deleted)
    return deleted


class CacheCleanWorker(QThread):
    done = Signal(int)

    def __init__(self, directory: Path, max_age_days: int, parent=None,
                 browser_directory: Path | None = None) -> None:
        super().__init__(parent)
        self.directory = Path(directory)
        self.max_age_days = int(max_age_days)
        self.browser_directory = (Path(browser_directory)
                                  if browser_directory is not None else None)

    def run(self) -> None:
        deleted = cleanup_image_cache(self.directory, self.max_age_days)
        if self.browser_directory is not None:
            deleted += cleanup_browser_cache(self.browser_directory, self.max_age_days)
        self.done.emit(deleted)
