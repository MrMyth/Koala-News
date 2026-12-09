"""Portable path management for Koala News.

All user data lives next to the project (or next to the EXE when frozen),
never in the registry or system folders (TZ 3.1-3.3).
"""
from __future__ import annotations

import os
import stat
import sys
import tempfile
from pathlib import Path

from app.core.fs_utils import is_link


def app_dir() -> Path:
    """Base directory: folder of the EXE when frozen, project root otherwise."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


BASE_DIR = app_dir()

DATA_DIR = BASE_DIR / "data"
SETTINGS_DIR = BASE_DIR / "settings"
SOUNDS_DIR = BASE_DIR / "sounds"
ICONS_DIR = BASE_DIR / "icons"
CACHE_DIR = BASE_DIR / "cache"
IMAGES_CACHE = CACHE_DIR / "images"
WEBENGINE_CACHE = CACHE_DIR / "webengine"
LOGS_DIR = BASE_DIR / "logs"
BACKUPS_DIR = BASE_DIR / "backups"

DB_PATH = DATA_DIR / "koala.db"
CONFIG_PATH = SETTINGS_DIR / "config.json"

# Bundled read-only resources shipped with the project (TZ 18.8: use assets already in the folder)
ASSETS_DIR = BASE_DIR / "assets"
ASSETS_SOUNDS = ASSETS_DIR / "sounds"
ASSETS_IMAGES = ASSETS_DIR / "images"

_SKIP_TREES = {".git", ".venv", "venv", "node_modules", ".tox", ".pytest_cache",
               "build", "dist"}


def all_dirs() -> list[Path]:
    return [DATA_DIR, SETTINGS_DIR, SOUNDS_DIR, ICONS_DIR, CACHE_DIR,
            IMAGES_CACHE, WEBENGINE_CACHE, LOGS_DIR, BACKUPS_DIR]


def _safe_directory(path: Path, *, create: bool = False) -> bool:
    """Reject links/junctions in a portable directory and all its ancestors."""
    path = Path(os.path.abspath(path))
    for candidate in (*reversed(path.parents), path):
        try:
            entry = candidate.lstat()
        except FileNotFoundError:
            if not create:
                return False
            try:
                candidate.mkdir(exist_ok=True)
            except OSError:
                return False
            try:
                entry = candidate.lstat()
            except OSError:
                return False
        except OSError:
            return False
        if is_link(entry) or not stat.S_ISDIR(entry.st_mode):
            return False
    return True


def ensure_dirs() -> list[str]:
    """Create the folder layout; return names of unsafe or unwritable directories."""
    unwritable: list[str] = []
    for d in all_dirs():
        if not _safe_directory(d, create=True):
            unwritable.append(d.name)
            continue
        try:
            with tempfile.TemporaryFile(dir=d) as probe:
                probe.write(b"ok")
                probe.flush()
        except OSError:
            unwritable.append(d.name)
    return unwritable


def ensure_resources() -> None:
    """Copy bundled sounds/images into the writable folders on first run (TZ 8.1, 8.2)."""
    import shutil

    def safe_target(directory: Path, name: str) -> Path | None:
        if not _safe_directory(directory):
            return None
        target = directory / name
        try:
            entry = target.lstat()
        except FileNotFoundError:
            return target
        except OSError:
            return None
        if is_link(entry) or not stat.S_ISREG(entry.st_mode):
            return None
        return target

    def copy_stale(src: Path, dst: Path) -> None:
        """Update bundled resources without overwriting a newer user file."""
        try:
            if dst.exists() and src.stat().st_mtime_ns <= dst.stat().st_mtime_ns:
                return
            shutil.copy2(src, dst)
        except OSError:
            # A resource may be locked by another copy of the application.
            pass

    if ASSETS_SOUNDS.is_dir():
        for src in ASSETS_SOUNDS.glob("*.wav"):
            dst = safe_target(SOUNDS_DIR, src.name)
            if dst is not None:
                copy_stale(src, dst)
    for img_name in ("have-news.png", "no-news.png", "koala.ico", "koala.png"):
        src = ASSETS_IMAGES / img_name
        dst = safe_target(ICONS_DIR, img_name) if src.is_file() else None
        if dst is not None:
            copy_stale(src, dst)


def cleanup_pycache() -> int:
    """Remove Python bytecode caches from the portable folder.

    Bytecode is a disposable artefact: Python recreates it on demand. Cleaning
    on startup removes leftovers after an interrupted run, cleaning on exit
    keeps the application folder small. Returns the number of removed folders.
    """
    import shutil

    if not BASE_DIR.is_dir():
        return 0
    caches: list[Path] = []
    try:
        for current, dirs, _ in os.walk(BASE_DIR, topdown=True):
            safe_dirs = []
            for name in dirs:
                if name in _SKIP_TREES:
                    continue
                try:
                    # Windows junctions are not symlinks for os.walk; check
                    # lstat explicitly before descending into them.
                    if is_link((Path(current) / name).lstat()):
                        continue
                except OSError:
                    continue
                safe_dirs.append(name)
            dirs[:] = safe_dirs
            found = [name for name in dirs if name == "__pycache__"]
            caches.extend(Path(current) / name for name in found)
            dirs[:] = [name for name in dirs if name != "__pycache__"]
    except OSError:
        return 0
    removed = 0
    for cache in caches:
        try:
            shutil.rmtree(cache)
        except OSError:
            # A cache may still be in use by another process; ignore it.
            continue
        removed += 1
    return removed


def copy_db_backup_target(prefix: str = "koala_backup") -> Path:
    """Default file name for a new database backup (never overwrite one)."""
    import time

    stamp = time.strftime("%Y%m%d_%H%M%S")
    candidate = BACKUPS_DIR / f"{prefix}_{stamp}.db"
    index = 1
    while candidate.exists():
        candidate = BACKUPS_DIR / f"{prefix}_{stamp}_{index}.db"
        index += 1
    return candidate
