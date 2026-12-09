import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core import paths
from app.database import repo
from app.database.db import Database, DatabaseError
from app.database.schema import SCHEMA_VERSION
from tests import check_history, favorite_word, insert_new_items, integrity_check, source_total


class RepositoryTests(unittest.TestCase):
    def test_items_and_read_state_survive_reopening_without_duplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch.object(repo, "DB", database):
                try:
                    source_id = repo.add_source("rss", "https://example.test/feed")
                    item = {"guid": "entry-1", "title": "News", "published": 123.0}
                    inserted = insert_new_items(source_id, [item])
                    self.assertEqual(len(inserted), 1)
                    repo.mark_items_read([inserted[0]["id"]])
                    database.close()
                    self.assertEqual(database.get_meta("schema_version"), str(SCHEMA_VERSION))
                    self.assertTrue(integrity_check(database))
                    self.assertEqual(insert_new_items(source_id, [item]), [])
                    self.assertEqual(repo.get_item(inserted[0]["id"])["is_read"], 1)
                    self.assertEqual(source_total(source_id), 1)
                finally:
                    database.close()


    def test_source_diagnostics_matches_last_check_and_preserves_records(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch.object(repo, "DB", database):
                try:
                    source_id = repo.add_source("rss", "https://example.test/feed", "Source")
                    self.assertIsNone(repo.get_source_diagnostics(source_id)["new_count"])
                    self.assertIsNone(repo.get_source_diagnostics(99999))
                    with patch.object(repo, "now", return_value=1000.0):
                        inserted = repo.record_source_check(
                            source_id, "ok", expected_url="https://example.test/feed", expected_kind="rss",
                            items=[{"guid": "a"}, {"guid": "b"}])
                    self.assertEqual(len(inserted), 2)
                    first = repo.get_source_diagnostics(source_id)
                    self.assertEqual((first["last_check"], first["last_status"], first["new_count"]),
                                     (1000.0, "ok", 2))
                    with patch.object(repo, "now", return_value=1000.0):
                        repo.record_source_check(source_id, "not_modified",
                                                 expected_url="https://example.test/feed", expected_kind="rss")
                    self.assertEqual(repo.get_source_diagnostics(source_id)["new_count"], 0)
                    with patch.object(repo, "now", return_value=1001.0):
                        repo.record_source_check(source_id, "error", expected_url="https://example.test/feed",
                                                 expected_kind="rss", error="Connection failed")
                    failure = repo.get_source_diagnostics(source_id)
                    self.assertEqual((failure["last_status"], failure["last_error"], failure["new_count"]),
                                     ("error", "Connection failed", 0))
                    before_source = repo.get_source(source_id)
                    before_history = check_history(database, source_id)
                    before_diagnostics = repo.get_source_diagnostics(source_id)
                    with patch.object(repo, "now", return_value=1002.0):
                        discarded = repo.record_source_check(
                            source_id, "ok", expected_url="https://example.test/changed",
                            expected_kind="rss")
                    self.assertIsNone(discarded)
                    self.assertEqual(repo.get_source(source_id), before_source)
                    self.assertEqual(check_history(database, source_id), before_history)
                    self.assertEqual(repo.get_source_diagnostics(source_id), before_diagnostics)
                    repo.delete_sources([source_id])
                    self.assertIsNone(repo.get_source_diagnostics(source_id))
                finally:
                    database.close()

    def test_pagination_includes_items_without_publication_dates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch.object(repo, "DB", database):
                try:
                    source_id = repo.add_source("rss", "https://example.test/feed")
                    insert_new_items(source_id, [
                        {"guid": str(index), "title": str(index), "published": date}
                        for index, date in enumerate([1.0, 2.0, 2.0, None, None])
                    ])
                    loaded = []
                    cursor = None
                    while True:
                        page = repo.list_items(limit=2, before=cursor)
                        if not page:
                            break
                        loaded.extend(item["title"] for item in page)
                        cursor = page[-1]["published"], page[-1]["id"]
                    self.assertEqual(loaded, ["2", "1", "0", "4", "3"])
                finally:
                    database.close()

    def test_source_id_filter_combines_with_scope_and_pagination_without_changing_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch.object(repo, "DB", database):
                try:
                    one = repo.add_source("rss", "https://example.test/one", priority=1)
                    two = repo.add_source("rss", "https://example.test/two")
                    first = insert_new_items(one, [{"guid": str(i), "published": date}
                                                        for i, date in enumerate([2.0, 1.0, None])])
                    second = insert_new_items(two, [{"guid": "other", "published": 3.0}])[0]
                    before = repo.get_item(second["id"])
                    loaded, cursor = [], None
                    while True:
                        page = repo.list_items(source_ids=[one], before=cursor, limit=1)
                        if not page:
                            break
                        loaded.extend(item["id"] for item in page)
                        cursor = page[-1]["published"], page[-1]["id"]
                    self.assertEqual(loaded, [item["id"] for item in first])
                    self.assertEqual(repo.list_items(source_ids=[]), [])
                    self.assertEqual(repo.list_items(source_id=two, source_ids=[one]), [])
                    self.assertEqual(repo.list_items(scope="priority", source_ids=[two]), [])
                    self.assertEqual(repo.list_items(source_ids=["1 OR 1=1"]), [])
                    repo.mark_items_read([first[0]["id"]])
                    self.assertEqual(len(repo.list_items(scope="unread", source_ids=[one])), 2)
                    self.assertEqual(repo.get_item(second["id"]), before)
                finally:
                    database.close()

    def test_favorite_matching_scope_case_boundaries_and_existing_items(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch.object(repo, "DB", database):
                try:
                    one = repo.add_source("rss", "https://example.test/one")
                    two = repo.add_source("rss", "https://example.test/two")
                    old = insert_new_items(one, [{"guid": "old", "title": "Коала news"}])[0]
                    repo.mark_items_read([old["id"]])
                    words = [{"word": "коала", "scope": "selected", "source_ids": [one],
                              "case_sensitive": False, "whole_word": True},
                             {"word": "EXACT", "scope": "all", "source_ids": [],
                              "case_sensitive": True, "whole_word": False}]
                    self.assertTrue(repo.replace_favorite_words(words, []))
                    self.assertEqual(repo.get_item(old["id"])["favorite_hit"], 1)
                    inserted = insert_new_items(one, [
                        {"guid": "a", "title": "КОАЛА"},
                        {"guid": "b", "title": "коала123"},
                        {"guid": "c", "title": "exact"},
                        {"guid": "d", "summary": "<p>EXACT text</p>"},
                    ])
                    self.assertEqual([item["favorite_hit"] for item in inserted], [1, 0, 0, 1])
                    other = insert_new_items(two, [{"guid": "e", "title": "КОАЛА"}])[0]
                    self.assertEqual(repo.get_item(other["id"])["favorite_hit"], 0)
                    self.assertEqual(insert_new_items(one, [{"guid": "a", "title": "КОАЛА"}]), [])
                    self.assertTrue(repo.replace_favorite_words([], repo.list_words()))
                    self.assertFalse(repo.list_items(scope="favorites"))
                    self.assertEqual(repo.get_item(old["id"])["favorite_hit"], 0)
                finally:
                    database.close()

    def test_all_sources_scope_preserves_selection_for_later(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch.object(repo, "DB", database):
                try:
                    one = repo.add_source("rss", "https://example.test/one")
                    two = repo.add_source("rss", "https://example.test/two")
                    first = insert_new_items(one, [{"guid": "1", "title": "koala"}])[0]
                    second = insert_new_items(two, [{"guid": "2", "title": "koala"}])[0]
                    words = [{"word": "koala", "scope": "all", "source_ids": [one],
                              "case_sensitive": False, "whole_word": False}]
                    self.assertTrue(repo.replace_favorite_words(words, []))
                    self.assertEqual(repo.get_item(first["id"])["favorite_hit"], 1)
                    self.assertEqual(repo.get_item(second["id"])["favorite_hit"], 1)
                    database.close()
                    saved = repo.list_words()
                    self.assertEqual(saved[0]["source_ids"], [one])
                    words[0]["scope"] = "selected"
                    self.assertTrue(repo.replace_favorite_words(words, saved))
                    self.assertEqual(repo.list_words()[0]["source_ids"], [one])
                    self.assertEqual(repo.get_item(first["id"])["favorite_hit"], 1)
                    self.assertEqual(repo.get_item(second["id"])["favorite_hit"], 0)
                finally:
                    database.close()

    def test_notification_claim_selects_only_enabled_categories(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch.object(repo, "DB", database):
                try:
                    first = repo.add_source("rss", "https://example.test/priority", priority=1)
                    second = repo.add_source("rss", "https://example.test/ordinary")
                    self.assertTrue(repo.replace_favorite_words([favorite_word("koala")], []))
                    a, b = insert_new_items(first, [
                        {"guid": "a", "title": "news"}, {"guid": "b", "title": "koala"}])
                    c, d = insert_new_items(second, [
                        {"guid": "c", "title": "koala"}, {"guid": "d", "title": "news"}])
                    ids = {item["id"] for item in (a, b, c, d)}
                    self.assertEqual(repo.claim_items_for_notification(ids, new_records=False), [])
                    selected = repo.claim_items_for_notification(
                        ids, new_records=False, priority=False, favorite_words=True)
                    self.assertEqual({row["id"] for row in selected}, {b["id"], c["id"]})
                    selected = repo.claim_items_for_notification(
                        ids, new_records=False, priority=True, favorite_words=False)
                    self.assertEqual({row["id"] for row in selected}, {a["id"]})
                    self.assertEqual(repo.get_item(d["id"])["notified"], 0)
                finally:
                    database.close()

    def test_favorite_rule_replacement_rolls_back_and_detects_conflicts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch("app.database.db.exception"), patch.object(repo, "DB", database):
                try:
                    source_id = repo.add_source("rss", "https://example.test/feed")
                    self.assertTrue(repo.replace_favorite_words([favorite_word("old")], []))
                    before = repo.list_words()
                    item = insert_new_items(source_id, [{"guid": "1", "title": "old"}])[0]
                    bad = [{"word": "new", "scope": "selected", "source_ids": [9999],
                            "case_sensitive": False, "whole_word": False}]
                    with self.assertRaises(DatabaseError):
                        repo.replace_favorite_words(bad, before)
                    self.assertEqual(repo.list_words(), before)
                    self.assertEqual(repo.get_item(item["id"])["favorite_hit"], 1)
                    self.assertTrue(repo.replace_favorite_words(
                        [*before, favorite_word("external")], before))
                    self.assertFalse(repo.replace_favorite_words([], before))
                    self.assertEqual([word["word"] for word in repo.list_words()], ["old", "external"])
                    self.assertEqual(repo.get_item(item["id"])["favorite_hit"], 1)
                finally:
                    database.close()

    def test_update_source_rejects_unknown_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch("app.database.db.exception"), patch.object(repo, "DB", database):
                try:
                    source_id = repo.add_source("rss", "https://example.test/feed")
                    with self.assertRaises(ValueError):
                        repo.update_source(source_id, **{"name; DROP TABLE sources": "x"})
                    with self.assertRaises(ValueError):
                        repo.update_source(source_id, nonexistent_column=1)
                    repo.update_source(source_id, name="Renamed", priority=1, enabled=0)
                    source = repo.get_source(source_id)
                    self.assertEqual((source["name"], source["priority"], source["enabled"]),
                                     ("Renamed", 1, 0))
                finally:
                    database.close()

    def test_update_source_cannot_bypass_builtin_source_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch.object(repo, "DB", database):
                try:
                    repo.sync_builtin_sources(twitch_drops=True, game_deals=False)
                    source = next(source for source in repo.list_sources()
                                  if source["kind"] == repo.TWITCH_DROPS_KIND)
                    for fields in ({"enabled": 0}, {"kind": "rss"},
                                   {"url": "https://example.test/replacement"}):
                        with self.subTest(fields=fields), self.assertRaises(ValueError):
                            repo.update_source(source["id"], **fields)
                    repo.update_source(source["id"], name="Custom label")
                    self.assertEqual(repo.get_source(source["id"])["name"], "Custom label")
                finally:
                    database.close()

    def test_folders_crud_and_delete_variants(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch("app.database.db.exception"), patch.object(repo, "DB", database):
                try:
                    folder_id = repo.add_folder("Games")
                    repo.rename_folder(folder_id, "Games 2026")
                    inside = repo.add_source("rss", "https://example.test/inside", folder_id=folder_id)
                    outside = repo.add_source("rss", "https://example.test/outside")
                    insert_new_items(inside, [{"guid": "1", "title": "News"}])
                    folders = repo.list_folders()
                    self.assertEqual(len(folders), 1)
                    self.assertEqual((folders[0]["name"], folders[0]["source_count"]),
                                     ("Games 2026", 1))
                    # TZ 4.6: delete only the folder, keep the sources
                    repo.delete_folder(folder_id, with_sources=False)
                    self.assertEqual(repo.list_folders(), [])
                    self.assertIsNone(repo.get_source(inside)["folder_id"])
                    self.assertEqual(len(repo.list_items(source_id=inside)), 1)
                    # TZ 4.6: delete the folder with all its sources and items
                    other = repo.add_folder("To remove")
                    second = repo.add_source("rss", "https://example.test/second", folder_id=other)
                    insert_new_items(second, [{"guid": "2", "title": "More"}])
                    repo.delete_folder(other, with_sources=True)
                    self.assertEqual(repo.list_folders(), [])
                    self.assertIsNone(repo.get_source(second))
                    self.assertEqual(repo.list_items(source_id=second), [])
                    self.assertIsNotNone(repo.get_source(outside))
                finally:
                    database.close()

    def test_saved_article_search_combines_text_tags_sources_and_date_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch.object(repo, "DB", database):
                try:
                    first = repo.add_source("rss", "https://example.test/first")
                    second = repo.add_source("rss", "https://example.test/second")
                    entries = insert_new_items(first, [
                        {"guid": "full", "title": "Quarterly 100% report", "published": 100.0,
                         "summary": "Overview", "full_text": "Unique needle in the body"},
                        {"guid": "summary", "title": "Summary match", "published": 200.0,
                         "summary": "Needle in the summary"},
                        {"guid": "title", "title": "Needle title", "published": 300.0},
                        {"guid": "literal", "title": "Underscore_name", "published": 400.0},
                    ])
                    other = insert_new_items(second, [
                        {"guid": "other", "title": "Other source", "published": 500.0,
                         "full_text": "Unique needle"},
                    ])[0]
                    tag_id = database.write(lambda conn: int(conn.execute(
                        "INSERT INTO tags(name) VALUES('Research')").lastrowid))
                    repo.set_item_tags(entries[0]["id"], [tag_id])

                    self.assertEqual(
                        [item["id"] for item in repo.list_items(
                            search="unique needle", include_full_text=True)],
                        [other["id"], entries[2]["id"], entries[1]["id"], entries[0]["id"]])
                    self.assertEqual(
                        [item["id"] for item in repo.list_items(
                            search="unique needle", include_full_text=False)],
                        [entries[2]["id"], entries[1]["id"]])
                    self.assertEqual(
                        [item["id"] for item in repo.list_items(search="100%")],
                        [entries[0]["id"]])
                    self.assertEqual(
                        [item["id"] for item in repo.list_items(search="_")],
                        [entries[3]["id"]])
                    self.assertEqual(
                        [item["id"] for item in repo.list_items(
                            published_after=100.0, published_before=300.0)],
                        [entries[1]["id"], entries[0]["id"]])
                    self.assertEqual(
                        [item["id"] for item in repo.list_items(
                            search="needle", source_id=first, tag_id=tag_id)],
                        [entries[0]["id"]])
                    self.assertEqual(repo.list_items(source_ids=[]), [])
                finally:
                    database.close()

    def test_unread_digest_deduplicates_visible_unread_stories(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch.object(repo, "DB", database):
                try:
                    first = repo.add_source("rss", "https://example.test/first")
                    second = repo.add_source("rss", "https://example.test/second")
                    hidden = repo.add_source("rss", "https://example.test/hidden")
                    old = insert_new_items(first, [{
                        "guid": "old", "title": "Shared story", "published": 100.0,
                        "url": "https://example.test/story?utm_source=one",
                    }])[0]
                    newest = insert_new_items(second, [{
                        "guid": "new", "title": "Shared story", "published": 200.0,
                        "url": "https://example.test/story",
                    }, {
                        "guid": "unique", "title": "Unique story", "published": 300.0,
                    }])
                    read_copy = insert_new_items(first, [{
                        "guid": "read", "title": "Shared story", "published": 400.0,
                        "url": "https://example.test/story",
                    }])[0]
                    repo.mark_items_read([read_copy["id"]])
                    insert_new_items(hidden, [{
                        "guid": "hidden", "title": "Hidden story", "published": 500.0,
                    }])
                    repo.set_sources_hidden([hidden], True)

                    self.assertEqual(
                        [item["id"] for item in repo.unread_digest()],
                        [newest[1]["id"], newest[0]["id"]])
                    self.assertEqual(repo.unread_digest(limit=1), [
                        item for item in repo.unread_digest() if item["id"] == newest[1]["id"]])
                finally:
                    database.close()

    def test_set_sources_enabled_and_hidden_batches(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch("app.database.db.exception"), patch.object(repo, "DB", database):
                try:
                    first = repo.add_source("rss", "https://example.test/first")
                    second = repo.add_source("rss", "https://example.test/second")
                    repo.set_sources_enabled([first, second], False)
                    self.assertEqual((repo.get_source(first)["enabled"],
                                      repo.get_source(second)["enabled"]), (0, 0))
                    self.assertEqual([s["id"] for s in repo.due_sources()], [])
                    repo.set_sources_enabled([first], True)
                    self.assertEqual(repo.get_source(first)["enabled"], 1)
                    repo.set_sources_hidden([first, second], True)
                    self.assertEqual((repo.get_source(first)["hidden"],
                                      repo.get_source(second)["hidden"]), (1, 1))
                    # Hidden sources stay out of every article listing (TZ 4.7)
                    insert_new_items(first, [{"guid": "1", "title": "News"}])
                    self.assertEqual(repo.list_items(), [])
                    self.assertEqual(repo.list_items(source_id=first), [])
                    repo.set_sources_hidden([first], False)
                    self.assertEqual(len(repo.list_items(source_id=first)), 1)
                finally:
                    database.close()

    def test_search_index_tracks_edits_substrings_and_full_text_toggle(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            database = Database(path / "test.db")
            with patch.object(paths, "DATA_DIR", path), patch("app.database.db.info"), \
                    patch("app.database.db.exception"), \
                    patch.object(repo, "DB", database):
                try:
                    source_id = repo.add_source("rss", "https://example.test/feed")
                    item = insert_new_items(source_id, [{
                        "guid": "1",
                        "title": "Koala conservation",
                        "published": 100.0,
                    }])[0]
                    # Substring search inside a word is handled by trigram FTS.
                    self.assertEqual(
                        [entry["id"] for entry in repo.list_items(search="servation")],
                        [item["id"]])
                    self.assertTrue(database.fts_enabled)
                    # Two-character terms fall back to LIKE and keep working.
                    self.assertEqual(
                        [entry["id"] for entry in repo.list_items(search="Ko")],
                        [item["id"]])
                    # The index follows title/full-text updates made by workers.
                    database.write(lambda conn: conn.execute(
                        "UPDATE items SET title=?, full_text=? WHERE id=?",
                        ("Panda report", "unique needle", item["id"])))
                    self.assertEqual(repo.list_items(search="Koala"), [])
                    self.assertEqual(
                        [entry["id"] for entry in repo.list_items(search="Pand")],
                        [item["id"]])
                    self.assertEqual(
                        [entry["id"] for entry in repo.list_items(
                            search="needle", include_full_text=True)],
                        [item["id"]])
                    self.assertEqual(
                        repo.list_items(search="needle", include_full_text=False), [])
                    repo.delete_sources([source_id])
                    self.assertEqual(
                        repo.list_items(search="Pand", include_full_text=True), [])
                finally:
                    database.close()


if __name__ == "__main__":
    unittest.main()
