"""Application logger with size-limited rotating file (TZ 13.6)."""
from __future__ import annotations

import logging
import re
import stat
import time
from logging.handlers import RotatingFileHandler

from app.core import paths

_log: logging.Logger | None = None

LOG_FILE_NAME = "koala.log"
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 3
MIN_MAX_BYTES = 256 * 1024
LOG_MAX_AGE_DAYS = 30
LOG_CLEANUP_INTERVAL_DAYS = 14
LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
CONSOLE_FORMAT = "%(levelname)-7s %(name)s: %(message)s"
_ROTATED_LOG_NAME = re.compile(rf"{re.escape(LOG_FILE_NAME)}\.[0-9]+")


def _build() -> logging.Logger:
    logger = logging.getLogger("koala")
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return logger
    try:
        paths.LOGS_DIR.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            paths.LOGS_DIR / LOG_FILE_NAME,
            maxBytes=DEFAULT_MAX_BYTES,
            backupCount=DEFAULT_BACKUP_COUNT,
            encoding="utf-8")
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        logger.addHandler(handler)
    except OSError:
        pass  # logs unavailable - still log to console
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter(CONSOLE_FORMAT))
    logger.addHandler(console)
    logger.propagate = False
    return logger


def setup() -> logging.Logger:
    global _log
    _log = _build()
    return _log


def update_size_limit(max_size_mb: int) -> None:
    """Apply the user-configured log size limit (TZ 13.6)."""
    try:
        limit = max(MIN_MAX_BYTES, int(max_size_mb) * 1024 * 1024)
    except (TypeError, ValueError):
        return
    logger = _build()
    for h in logger.handlers:
        if isinstance(h, RotatingFileHandler):
            h.maxBytes = limit


def cleanup_old_logs(max_age_days: int = LOG_MAX_AGE_DAYS) -> int:
    cutoff = time.time() - max(0, max_age_days) * 24 * 60 * 60
    try:
        entries = list(paths.LOGS_DIR.iterdir())
    except OSError:
        return 0
    removed = 0
    for path in entries:
        if _ROTATED_LOG_NAME.fullmatch(path.name) is None:
            continue
        try:
            entry = path.lstat()
            if not stat.S_ISREG(entry.st_mode) or entry.st_mtime >= cutoff:
                continue
            path.unlink()
        except OSError:
            continue
        removed += 1
    return removed


def log() -> logging.Logger:
    return _log if _log is not None else _build()


def info(msg: str, *args) -> None:
    log().info(msg, *args)


def warning(msg: str, *args) -> None:
    log().warning(msg, *args)


def error(msg: str, *args) -> None:
    log().error(msg, *args)


def exception(msg: str, *args) -> None:
    log().exception(msg, *args)
