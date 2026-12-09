"""SQLite connection management: WAL, busy timeout, migrations (TZ 10.12).

One shared connection guarded by an RLock. ``read()`` and ``write()`` use the
same lock, so operations are serialized inside this process; WAL only helps
external readers. Every method in repo.py goes through ``Database.write`` /
``Database.read``.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, TypeVar

from app.core import paths
from app.core.logger import info, warning, exception
from app.database.schema import BASELINE_SQL, SCHEMA_VERSION

T = TypeVar("T")

SQLITE_TIMEOUT = 10.0

# Connection-local search index. TEMP objects are invisible to backups and to
# the schema checks performed when restoring somebody else's database.
_SEARCH_INDEX_SQL = """
DROP TRIGGER IF EXISTS temp.items_fts_ai;
DROP TRIGGER IF EXISTS temp.items_fts_ad;
DROP TRIGGER IF EXISTS temp.items_fts_au;
DROP TABLE IF EXISTS temp.items_fts;
CREATE VIRTUAL TABLE temp.items_fts USING fts5(
    title, summary, full_text, content='', contentless_delete=1,
    tokenize='trigram');
CREATE TEMP TRIGGER items_fts_ai AFTER INSERT ON items BEGIN
    INSERT INTO items_fts(rowid, title, summary, full_text)
    VALUES (new.id, new.title, new.summary, new.full_text);
END;
CREATE TEMP TRIGGER items_fts_ad AFTER DELETE ON items BEGIN
    DELETE FROM items_fts WHERE rowid = old.id;
END;
CREATE TEMP TRIGGER items_fts_au AFTER UPDATE OF title, summary, full_text ON items BEGIN
    DELETE FROM items_fts WHERE rowid = old.id;
    INSERT INTO items_fts(rowid, title, summary, full_text)
    VALUES (new.id, new.title, new.summary, new.full_text);
END;
INSERT INTO items_fts(rowid, title, summary, full_text)
SELECT id, title, summary, full_text FROM items;
"""


class DatabaseError(RuntimeError):
    pass


class DatabaseSchemaTooNew(DatabaseError):
    """The file was created by a newer application version; never downgrade it."""

    def __init__(self, found: int, expected: int) -> None:
        self.found = found
        self.expected = expected
        super().__init__(
            f"database schema v{found} is newer than supported v{expected}")


class Database:
    def __init__(self, db_path: str | Path | None = None) -> None:
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._path = str(db_path) if db_path else str(paths.DB_PATH)
        self._fts_state = "uninitialized"

    @property
    def path(self) -> Path:
        return Path(self._path)

    @property
    def fts_enabled(self) -> bool:
        return self._fts_state == "ready"

    def ensure_search_index(self) -> None:
        """Build the connection-local FTS index lazily on the first search."""
        with self._lock:
            self.connect()
            if self._fts_state != "uninitialized":
                return
            try:
                self._require_conn().executescript(_SEARCH_INDEX_SQL)
            except sqlite3.Error as exc:
                self._fts_state = "unavailable"
                warning("Full-text search index unavailable; using LIKE fallback: %s", exc)
            else:
                self._fts_state = "ready"

    # -- connection ------------------------------------------------------
    def connect(self) -> None:
        with self._lock:
            if self._conn is not None:
                return
            try:
                paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
                self._conn = sqlite3.connect(
                    self._path, timeout=SQLITE_TIMEOUT, check_same_thread=False)
                self._conn.row_factory = sqlite3.Row
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
                self._conn.execute("PRAGMA foreign_keys=ON")
                self._conn.execute(
                    f"PRAGMA busy_timeout={int(SQLITE_TIMEOUT * 1000)}")
                self._migrate()
            except BaseException as exc:
                # A half-open broken connection must not look "connected" later.
                try:
                    self._conn.close()
                except (sqlite3.Error, AttributeError):
                    pass
                self._conn = None
                if isinstance(exc, DatabaseSchemaTooNew):
                    raise
                if isinstance(exc, (OSError, sqlite3.Error)):
                    exception("Database failed to open")
                    raise DatabaseError("database failed to open") from exc
                raise

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.commit()
                except sqlite3.Error:
                    exception("Failed to commit database on close")
                    try:
                        self._conn.rollback()
                    except sqlite3.Error:
                        pass
                try:
                    self._conn.close()
                except sqlite3.Error:
                    exception("Failed to close database connection")
                self._conn = None
                self._fts_state = "uninitialized"

    # -- schema / migrations ----------------------------------------------
    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise DatabaseError("database is not connected")
        return self._conn

    def _migrate(self) -> None:
        conn = self._require_conn()
        cur = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'")
        version = 0
        if cur.fetchone() is not None:
            row = conn.execute(
                "SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if row is not None:
                try:
                    version = int(row["value"])
                except (TypeError, ValueError):
                    version = 0
        if version > SCHEMA_VERSION:
            raise DatabaseSchemaTooNew(version, SCHEMA_VERSION)
        if version == 0 and not self._has_sources_table():
            # fresh database
            try:
                conn.executescript(BASELINE_SQL)
            except sqlite3.Error as exc:
                exception("Database initialization failed")
                raise DatabaseError("database initialization failed") from exc
        elif version != SCHEMA_VERSION:
            raise DatabaseError(
                f"database schema v{version} is not supported; expected v{SCHEMA_VERSION}")
        self._set_schema_version(SCHEMA_VERSION)
        conn.commit()
        info("Database ready (schema v%s)", SCHEMA_VERSION)

    def _set_schema_version(self, value: int) -> None:
        conn = self._require_conn()
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("schema_version", str(value)))

    def _has_sources_table(self) -> bool:
        cur = self._require_conn().execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='sources'")
        return cur.fetchone() is not None

    # -- execution helpers -------------------------------------------------
    def write(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Run fn inside a transaction; commit on success, rollback on error."""
        with self._lock:
            self.connect()
            conn = self._require_conn()
            try:
                result = fn(conn)
                conn.commit()
                return result
            except BaseException as exc:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                if isinstance(exc, sqlite3.Error):
                    exception("DB write failed")
                    raise DatabaseError(str(exc)) from exc
                raise

    def read(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        with self._lock:
            self.connect()
            conn = self._require_conn()
            try:
                return fn(conn)
            except sqlite3.Error as exc:
                exception("DB read failed")
                raise DatabaseError(str(exc)) from exc

    # -- meta ---------------------------------------------------------------
    def get_meta(self, key: str) -> str | None:
        def q(conn: sqlite3.Connection) -> str | None:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else None
        return self.read(q)

    def set_meta(self, key: str, value: str) -> None:
        def q(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))
        self.write(q)

    # -- maintenance ----------------------------------------------------------
    def wipe_all(self) -> None:
        """TZ 10.10: drop contents but keep schema and user files."""
        def q(conn: sqlite3.Connection) -> None:
            for table in ("check_history", "favorite_word_sources", "favorite_words",
                          "item_tags", "tags", "item_extras", "article_rules",
                          "source_options", "items", "sources", "folders"):
                conn.execute(f"DELETE FROM {table}")
            conn.execute("DELETE FROM meta WHERE substr(key, 1, ?)=?",
                         (len("game_deals_baseline:"), "game_deals_baseline:"))
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("schema_version", str(SCHEMA_VERSION)))
        self.write(q)

DB = Database()


def now() -> float:
    return time.time()
