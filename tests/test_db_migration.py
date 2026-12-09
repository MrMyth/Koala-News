import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app.core import paths
from app.database import schema
from app.database.db import Database, DatabaseError, DatabaseSchemaTooNew


def _prepare_versioned_database(path: Path, version: int) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO meta VALUES('schema_version', ?)", (str(version),))
        conn.execute("CREATE TABLE sources(id INTEGER PRIMARY KEY)")
        conn.commit()
    finally:
        conn.close()


class SchemaCompatibilityTests(unittest.TestCase):
    def test_older_and_corrupt_schema_versions_are_rejected_without_changes(self):
        for version in ("0", "1", "2", "3", "invalid", " "):
            with self.subTest(version=version):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    path = root / "test.db"
                    conn = sqlite3.connect(path)
                    try:
                        conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
                        conn.execute("INSERT INTO meta VALUES('schema_version', ?)", (version,))
                        conn.execute("CREATE TABLE sources(id INTEGER PRIMARY KEY)")
                        conn.commit()
                    finally:
                        conn.close()
                    def snapshot() -> list[tuple]:
                        with closing(sqlite3.connect(path)) as conn:
                            return conn.execute("SELECT key,value FROM meta").fetchall() + \
                                conn.execute("SELECT id FROM sources").fetchall()
                    before = snapshot()
                    with patch("app.database.db.exception"), patch("app.database.db.info"):
                        database = Database(path)
                        with self.assertRaises(DatabaseError):
                            database.connect()
                        database.close()
                    self.assertEqual(snapshot(), before)

    def test_newer_schema_is_never_downgraded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "test.db"
            future = schema.SCHEMA_VERSION + 1
            _prepare_versioned_database(path, future)
            database = Database(path)
            with self.assertRaises(DatabaseSchemaTooNew) as caught:
                database.connect()
            database.close()
            self.assertEqual(caught.exception.found, future)
            self.assertEqual(caught.exception.expected, schema.SCHEMA_VERSION)
            with closing(sqlite3.connect(path)) as conn:
                version = conn.execute(
                    "SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
            self.assertEqual(version, str(future))

    def test_fresh_database_initializes_current_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.db"
            with patch("app.database.db.info"):
                database = Database(path)
                database.connect()
                try:
                    version = database.get_meta("schema_version")
                finally:
                    database.close()
            self.assertEqual(version, str(schema.SCHEMA_VERSION))

    def test_current_schema_is_reopened_without_changes_to_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.db"
            with patch("app.database.db.info"):
                database = Database(path)
                database.connect()
                database.write(lambda conn: conn.execute(
                    "INSERT INTO meta(key,value) VALUES('test_marker','keep')"))
                database.close()
                database = Database(path)
                database.connect()
                try:
                    value = database.get_meta("test_marker")
                finally:
                    database.close()
            self.assertEqual(value, "keep")

    def test_failed_connect_is_retried_as_failure_not_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "test.db"
            _prepare_versioned_database(path, 0)
            with patch("app.database.db.exception"), patch("app.database.db.info"):
                database = Database(path)
                with self.assertRaises(DatabaseError):
                    database.connect()
                with self.assertRaises(DatabaseError):
                    database.connect()
                database.close()

    def test_data_directory_failure_is_wrapped_as_database_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            blocked = root / "not-a-directory"
            blocked.write_text("keep", encoding="utf-8")
            database = Database(root / "test.db")
            with patch.object(paths, "DATA_DIR", blocked), \
                    patch("app.database.db.exception"):
                with self.assertRaises(DatabaseError):
                    database.connect()
            self.assertIsNone(database._conn)
            self.assertEqual(blocked.read_text(encoding="utf-8"), "keep")

    def test_corrupt_database_error_does_not_escape_as_sqlite_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "corrupt.db"
            path.write_bytes(b"not a sqlite database")
            database = Database(path)
            with patch("app.database.db.exception"):
                with self.assertRaises(DatabaseError) as caught:
                    database.connect()
            self.assertIsInstance(caught.exception.__cause__, sqlite3.DatabaseError)
            self.assertIsNone(database._conn)
            database.close()


if __name__ == "__main__":
    unittest.main()
