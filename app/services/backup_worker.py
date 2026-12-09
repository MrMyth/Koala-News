from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import QThread

from app.core import paths
from app.core.fs_utils import is_link
from app.core.logger import exception, info
from app.database import repo
from app.database.db import Database
from app.database.schema import BASELINE_SQL, SCHEMA_VERSION

MAX_BACKUP_BYTES = 1024 * 1024 * 1024
OPERATION_TIMEOUT = 180
TABLES = ("folders", "sources", "items", "item_extras", "source_options", "tags",
          "item_tags", "article_rules", "favorite_words", "favorite_word_sources",
          "check_history", "meta", "sqlite_sequence")


class BackupError(Exception):
    pass


class BackupCancelled(Exception):
    pass


def _directory(path: Path, *, create=False) -> None:
    for parent in (*reversed(path.parents), path):
        try:
            entry = parent.lstat()
        except FileNotFoundError:
            if not create:
                raise
            parent.mkdir(exist_ok=True)
            entry = parent.lstat()
        if is_link(entry) or not stat.S_ISDIR(entry.st_mode):
            raise BackupError("backup_unsafe_path")


def _publish(temporary: Path, target: Path) -> None:
    _directory(target.parent)
    if os.name == "nt":
        os.rename(temporary, target)
    else:
        os.link(temporary, target)
        temporary.unlink()


def _schema(connection):
    return [(kind, name, table, " ".join((sql or "").split()))
            for kind, name, table, sql in connection.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name")]


def _quote_ident(name: object) -> str:
    """Quote an SQLite identifier, including names read from an untrusted DB."""
    return '"' + str(name).replace('"', '""') + '"'


class BackupWorker(QThread):
    def __init__(self, mode: str, path: Path, parent=None, *, database: Database | None = None):
        super().__init__(parent)
        if mode not in {"backup", "restore", "reset_db", "reset_all"}:
            raise ValueError("Unsupported database operation")
        self.mode = mode
        self.path = Path(os.path.abspath(path))
        self.database = database if database is not None else repo.DB
        self.result: Path | None = None
        self.safety_path: Path | None = None
        self.error: str | None = None
        self.cancelled = False
        self._deadline = 0.0

    def _check(self) -> None:
        if self.isInterruptionRequested():
            raise BackupCancelled()
        if time.monotonic() >= self._deadline:
            raise BackupError("backup_timeout")

    def _sql_interrupted(self) -> bool:
        return self.isInterruptionRequested() or time.monotonic() >= self._deadline

    def run(self) -> None:
        self._deadline = time.monotonic() + OPERATION_TIMEOUT
        try:
            self._check()
            if self.mode in {"backup", "reset_db", "reset_all"}:
                self.database.read(lambda connection: self._snapshot(connection, self.path))
                self.result = self.path
            else:
                self._restore()
            info("Database %s completed", self.mode)
        except BackupCancelled:
            self.cancelled = True
        except BackupError as exc:
            self.error = str(exc)
        except Exception:
            if self.isInterruptionRequested():
                self.cancelled = True
            elif time.monotonic() >= self._deadline:
                self.error = "backup_timeout"
            else:
                self.error = "backup_failed"
                exception("Database %s failed", self.mode)

    def _snapshot(self, connection, target: Path) -> None:
        self._check()
        _directory(target.parent, create=True)
        if os.path.lexists(target):
            raise BackupError("backup_exists")
        descriptor, name = tempfile.mkstemp(prefix=".koala-backup-", suffix=".db", dir=target.parent)
        os.close(descriptor)
        temporary = Path(name)
        try:
            def progress(status, remaining, total):
                self._check()
                if total * page_size > MAX_BACKUP_BYTES:
                    raise BackupError("backup_too_large")

            page_size = connection.execute("PRAGMA page_size").fetchone()[0]
            with closing(sqlite3.connect(temporary)) as destination:
                connection.backup(destination, pages=128, progress=progress, sleep=0.05)
                destination.execute("PRAGMA journal_mode=DELETE")
                destination.commit()
            self._check()
            if temporary.stat().st_size > MAX_BACKUP_BYTES:
                raise BackupError("backup_too_large")
            with temporary.open("rb+") as stream:
                os.fsync(stream.fileno())
            _publish(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    def _copy_input(self, staged: Path) -> None:
        _directory(self.path.parent)
        original = self.path.lstat()
        if (is_link(original) or not stat.S_ISREG(original.st_mode) or original.st_nlink != 1
                or self.path == Path(os.path.abspath(self.database.path))
                or (self.database.path.exists() and self.path.samefile(self.database.path))):
            raise BackupError("backup_unsafe_path")
        if not 0 < original.st_size <= MAX_BACKUP_BYTES:
            raise BackupError("backup_too_large")
        for suffix in ("-wal", "-journal"):
            if os.path.lexists(str(self.path) + suffix):
                raise BackupError("backup_active_file")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(self.path, flags), "rb") as source, staged.open("wb") as output:
            opened = os.fstat(source.fileno())
            if (is_link(opened) or not stat.S_ISREG(opened.st_mode)
                    or (original.st_dev, original.st_ino) != (opened.st_dev, opened.st_ino)):
                raise BackupError("backup_unsafe_path")
            copied = 0
            while True:
                self._check()
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > MAX_BACKUP_BYTES:
                    raise BackupError("backup_too_large")
                output.write(chunk)
            after = os.fstat(source.fileno())
        current = self.path.lstat()
        if (copied != original.st_size or after.st_size != original.st_size
                or after.st_mtime_ns != original.st_mtime_ns
                or (current.st_dev, current.st_ino, current.st_mtime_ns) !=
                (original.st_dev, original.st_ino, original.st_mtime_ns)):
            raise BackupError("backup_changed")
        for suffix in ("-wal", "-journal"):
            if os.path.lexists(str(self.path) + suffix):
                raise BackupError("backup_active_file")

    def _validate(self, source) -> int:
        source.execute("PRAGMA trusted_schema=OFF")
        source.execute("PRAGMA query_only=ON")
        source.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 16 * 1024 * 1024)
        source.set_progress_handler(self._sql_interrupted, 1000)
        row = source.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        version_text = row[0] if row is not None else None
        if version_text != str(SCHEMA_VERSION):
            raise BackupError("backup_incompatible")
        version = int(version_text)
        with closing(sqlite3.connect(":memory:")) as expected:
            expected.executescript(BASELINE_SQL)
            if _schema(source) != _schema(expected):
                raise BackupError("backup_incompatible")
        if source.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise BackupError("backup_invalid")
        if source.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise BackupError("backup_invalid")
        sequences = source.execute('SELECT name, seq FROM sqlite_sequence').fetchall()
        names = set()
        for name, sequence in sequences:
            if (name not in {"folders", "sources", "items", "tags", "article_rules",
                             "favorite_words", "check_history"}
                    or name in names or not isinstance(sequence, int) or sequence < 0):
                raise BackupError("backup_invalid")
            names.add(name)
        tables = [name for kind, name, _, _ in _schema(source)
                  if kind == "table" and name != "sqlite_sequence"]
        for table in tables:
            self._check()
            table_sql = _quote_ident(table)
            for _, column, datatype, not_null, _, _ in source.execute(
                    f"PRAGMA table_info({table_sql})"):
                types = {"INTEGER": "'integer'", "REAL": "'integer','real'", "TEXT": "'text'"}[datatype]
                if not not_null:
                    types += ",'null'"
                column_sql = _quote_ident(column)
                if source.execute(
                        f"SELECT 1 FROM {table_sql} WHERE typeof({column_sql}) "
                        f"NOT IN ({types}) LIMIT 1").fetchone():
                    raise BackupError("backup_invalid")
        return version

    def _restore(self) -> None:
        directory = Path(os.path.abspath(paths.BACKUPS_DIR))
        _directory(directory, create=True)
        with tempfile.TemporaryDirectory(prefix=".koala-restore-", dir=directory) as work:
            staged = Path(work) / "incoming.db"
            self._copy_input(staged)
            with closing(sqlite3.connect(staged.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
                self._validate(source)
            with closing(sqlite3.connect(staged.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
                target = directory / ("koala_before_restore_" + time.strftime("%Y%m%d_%H%M%S")
                                      + "_" + uuid.uuid4().hex[:8] + ".db")

                def restore(connection):
                    self._snapshot(connection, target)
                    self.safety_path = target
                    self._check()
                    connection.set_progress_handler(self._sql_interrupted, 1000)
                    try:
                        connection.execute("BEGIN IMMEDIATE")
                        connection.execute("PRAGMA defer_foreign_keys=ON")
                        for table in reversed(TABLES):
                            connection.execute(f'DELETE FROM "{table}"')
                        for table in TABLES:
                            if table == "sqlite_sequence":
                                connection.execute('DELETE FROM sqlite_sequence')
                            cursor = source.execute(f'SELECT * FROM "{table}"')
                            columns = ",".join('"' + entry[0] + '"' for entry in cursor.description)
                            placeholders = ",".join("?" for _ in cursor.description)
                            while batch := cursor.fetchmany(256):
                                self._check()
                                connection.executemany(f'INSERT INTO "{table}" ({columns}) VALUES ({placeholders})', batch)
                        self._check()
                    finally:
                        connection.set_progress_handler(None, 0)

                self.database.write(restore)
                self.result = self.safety_path
