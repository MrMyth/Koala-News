import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app.core import paths
from app.core.content_identity import content_hash
from app.database import repo
from app.database.db import Database
from app.database.schema import BASE_TABLES_SQL, SCHEMA_VERSION
from app.services.backup_worker import BackupCancelled, BackupWorker, TABLES
from tests import insert_new_items, integrity_check


class BackupWorkerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.database = Database(self.directory / "live.db")
        for patcher in (patch.object(paths, "DATA_DIR", self.directory),
                        patch.object(paths, "BACKUPS_DIR", self.directory / "backups"),
                        patch.object(repo, "DB", self.database),
                        patch("app.database.db.info"), patch("app.database.db.exception"),
                        patch("app.services.backup_worker.info"),
                        patch("app.services.backup_worker.exception")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.database.close)
        self.source = repo.add_source("rss", "https://example.test/feed", "Koala", priority=1)
        self.item = insert_new_items(self.source, [{"guid": "first", "title": "Koala",
                                                       "published": 123.0}])[0]
        repo.mark_items_read([self.item["id"]])
        self.database.write(lambda conn: conn.execute(
            "UPDATE items SET full_text=?, full_text_state=2, notified=1, favorite_hit=1",
            ("<p>Complete text</p>",)))
        self.database.write(lambda conn: conn.executescript(
            "INSERT INTO folders(id,name) VALUES(5,'Folder');"
            "UPDATE sources SET folder_id=5, etag='tag', last_status='ok';"
            "INSERT INTO favorite_words(id,word,scope) VALUES(6,'Koala','selected');"
            f"INSERT INTO favorite_word_sources VALUES(6,{self.source});"
            f"INSERT INTO check_history(source_id,ts,status,new_count) VALUES({self.source},123,'ok',1);"
            "INSERT INTO sources(id,url) VALUES(90,'https://example.test/deleted');"
            "DELETE FROM sources WHERE id=90;"))
        self.path = self.directory / "snapshot.db"

    def state(self, connection=None):
        def rows(conn):
            return {table: [tuple(row) for row in conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]
                    for table in TABLES}
        return rows(connection) if connection is not None else self.database.read(rows)

    def run_worker(self, mode="backup", path=None, **kwargs):
        worker = BackupWorker(mode, path or self.path, database=self.database, **kwargs)
        worker.run()
        return worker

    def snapshot(self):
        worker = self.run_worker()
        self.assertIsNone(worker.error)
        self.assertEqual(worker.result, self.path)
        return self.path

    def test_snapshot_captures_wal_and_is_standalone(self):
        before = self.state()
        self.assertTrue(Path(str(self.database.path) + "-wal").exists())
        self.snapshot()
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(self.state(connection), before)
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        self.assertEqual(list(self.directory.glob("snapshot.db-*")), [])
        self.assertEqual(self.state(), before)

    def test_roundtrip_preserves_all_tables_and_safety_copy(self):
        original = self.state()
        self.snapshot()
        source_bytes = self.path.read_bytes()
        repo.delete_sources([self.source])
        repo.add_source("rss", "https://example.test/new", "New data")
        changed = self.state()
        worker = self.run_worker("restore")
        self.assertIsNone(worker.error)
        self.assertIsNotNone(worker.result)
        self.assertEqual(self.state(), original)
        self.assertEqual(self.path.read_bytes(), source_bytes)
        with closing(sqlite3.connect(worker.safety_path)) as connection:
            self.assertEqual(self.state(connection), changed)
        self.assertEqual(repo.add_source("rss", "https://example.test/next"), 91)
        self.assertTrue(integrity_check(self.database))
        self.database.close()
        self.assertEqual(repo.get_item(self.item["id"])["is_read"], 1)
        self.assertEqual(list(paths.BACKUPS_DIR.glob(".koala-*")), [])

    def test_older_backup_is_rejected_without_changes(self):
        self.snapshot()
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
            connection.commit()
        source_bytes = self.path.read_bytes()
        before = self.state()
        worker = self.run_worker("restore")
        self.assertEqual(worker.error, "backup_incompatible")
        self.assertIsNone(worker.safety_path)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.path.read_bytes(), source_bytes)

    def test_existing_backup_is_never_overwritten(self):
        self.path.write_bytes(b"user file")
        worker = self.run_worker()
        self.assertEqual(worker.error, "backup_exists")
        self.assertEqual(self.path.read_bytes(), b"user file")
        self.assertEqual(list(self.directory.glob(".koala-*")), [])

    def test_publication_race_preserves_competing_file(self):
        from app.services.backup_worker import _publish
        def competing_file(temporary, target):
            target.write_bytes(b"other backup")
            _publish(temporary, target)
        with patch("app.services.backup_worker._publish", side_effect=competing_file):
            worker = self.run_worker()
        self.assertIsNotNone(worker.error)
        self.assertEqual(self.path.read_bytes(), b"other backup")
        self.assertEqual(list(self.directory.glob(".koala-*")), [])

    def test_rejects_corrupt_schema_versions_types_and_foreign_keys(self):
        self.snapshot()
        valid = self.path.read_bytes()
        before = self.state()
        cases = [
            ("UPDATE meta SET value='999' WHERE key='schema_version'", "backup_incompatible"),
            ("UPDATE meta SET value=' 3' WHERE key='schema_version'", "backup_incompatible"),
            ("UPDATE meta SET value='03' WHERE key='schema_version'", "backup_incompatible"),
            ("UPDATE meta SET value='3.0' WHERE key='schema_version'", "backup_incompatible"),
            ("CREATE TABLE unwanted(data TEXT)", "backup_incompatible"),
            ("CREATE VIEW unwanted AS SELECT * FROM sources", "backup_incompatible"),
            ("CREATE TRIGGER unwanted AFTER INSERT ON sources BEGIN DELETE FROM items; END", "backup_incompatible"),
            ("UPDATE sources SET priority='broken'", "backup_invalid"),
            ("UPDATE items SET source_id=9999", "backup_invalid"),
            ("UPDATE sqlite_sequence SET seq='broken'", "backup_invalid"),
            ("INSERT INTO sqlite_sequence VALUES('sources',99)", "backup_invalid"),
        ]
        for sql, error in cases:
            with self.subTest(sql=sql):
                self.path.write_bytes(valid)
                with closing(sqlite3.connect(self.path)) as connection:
                    connection.execute(sql)
                    connection.commit()
                incoming = self.path.read_bytes()
                worker = self.run_worker("restore")
                self.assertEqual(worker.error, error)
                self.assertIsNone(worker.safety_path)
                self.assertEqual(self.state(), before)
                self.assertEqual(self.path.read_bytes(), incoming)
        self.path.write_bytes(b"not a database")
        self.assertIsNotNone(self.run_worker("restore").error)
        self.assertEqual(self.state(), before)

    def test_rejects_active_database_sidecars_and_hardlinks(self):
        self.snapshot()
        before = self.state()
        self.assertEqual(self.run_worker("restore", self.database.path).error, "backup_unsafe_path")
        for suffix in ("-wal", "-journal"):
            sidecar = Path(str(self.path) + suffix)
            sidecar.write_bytes(b"")
            self.assertEqual(self.run_worker("restore").error, "backup_active_file")
            sidecar.unlink()
        alias = self.directory / "alias.db"
        os.link(self.path, alias)
        self.assertEqual(self.run_worker("restore", alias).error, "backup_unsafe_path")
        self.assertEqual(self.state(), before)

    def test_limits_and_timeout_do_not_publish_or_change_live_data(self):
        before = self.state()
        with patch("app.services.backup_worker.MAX_BACKUP_BYTES", 10):
            self.assertEqual(self.run_worker().error, "backup_too_large")
        self.assertFalse(self.path.exists())
        self.snapshot()
        with patch("app.services.backup_worker.MAX_BACKUP_BYTES", 10):
            self.assertEqual(self.run_worker("restore").error, "backup_too_large")
        with patch("app.services.backup_worker.OPERATION_TIMEOUT", 0):
            self.assertEqual(self.run_worker("restore").error, "backup_timeout")
        self.assertEqual(self.state(), before)

    def test_snapshot_failure_and_restore_safety_failure_leave_data_untouched(self):
        self.snapshot()
        before = self.state()
        with patch("app.services.backup_worker._publish", side_effect=PermissionError):
            worker = self.run_worker("restore")
        self.assertIsNotNone(worker.error)
        self.assertIsNone(worker.safety_path)
        self.assertEqual(self.state(), before)
        self.assertEqual(list(paths.BACKUPS_DIR.iterdir()), [])

    def test_cancel_after_deletes_rolls_back_and_keeps_safety_copy(self):
        self.snapshot()
        repo.update_source(self.source, name="Current data")
        before = self.state()
        worker = BackupWorker("restore", self.path, database=self.database)
        check = worker._check
        def cancel_after_delete():
            check()
            if self.database._conn.in_transaction:
                raise BackupCancelled()
        with patch.object(worker, "_check", side_effect=cancel_after_delete):
            worker.run()
        self.assertTrue(worker.cancelled)
        self.assertIsNone(worker.error)
        self.assertTrue(worker.safety_path.is_file())
        self.assertEqual(self.state(), before)
        self.database.set_meta("after", "ok")
        self.assertEqual(repo.get_source(self.source)["name"], "Current data")
        self.assertFalse(self.database._conn.in_transaction)

    def test_sql_failure_rolls_back_partially_inserted_data(self):
        self.snapshot()
        repo.update_source(self.source, name="Current data")
        before = self.state()
        worker = BackupWorker("restore", self.path, database=self.database)
        original = worker._snapshot
        def refuse_insert(connection, target):
            original(connection, target)
            connection.set_authorizer(lambda action, arg1, arg2, db, trigger:
                                      sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_INSERT
                                      and arg1 == "items" else sqlite3.SQLITE_OK)
        try:
            with patch.object(worker, "_snapshot", side_effect=refuse_insert):
                worker.run()
        finally:
            self.database._conn.set_authorizer(None)
        self.assertIsNotNone(worker.error)
        self.assertEqual(self.state(), before)
        self.assertTrue(worker.safety_path.is_file())

    def test_thread_cancellation_discards_partial_snapshot(self):
        worker = BackupWorker("backup", self.path, database=self.database)
        original = worker._snapshot
        def cancel(connection, target):
            worker.requestInterruption()
            original(connection, target)
        with patch.object(worker, "_snapshot", side_effect=cancel):
            worker.start()
            self.assertTrue(worker.wait(5000))
        self.assertTrue(worker.cancelled)
        self.assertFalse(self.path.exists())

    def test_non_sql_exception_rolls_back_database_write(self):
        before = self.state()
        def fail(connection):
            connection.execute("DELETE FROM items")
            raise ValueError("cancel transaction")
        with self.assertRaises(ValueError):
            self.database.write(fail)
        self.assertEqual(self.state(), before)
        self.assertFalse(self.database._conn.in_transaction)

    def test_source_change_during_copy_is_rejected(self):
        self.snapshot()
        worker = BackupWorker("restore", self.path, database=self.database)
        original = worker._check
        changed = False
        def change_source():
            nonlocal changed
            original()
            if not changed and list(paths.BACKUPS_DIR.glob(".koala-restore-*")):
                with self.path.open("ab") as stream:
                    stream.write(b"changed")
                changed = True
        with patch.object(worker, "_check", side_effect=change_source):
            worker.run()
        self.assertEqual(worker.error, "backup_changed")
        self.assertIsNone(worker.safety_path)


if __name__ == "__main__":
    unittest.main()
