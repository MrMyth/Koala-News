import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core import paths
from app.database import repo
from app.database.db import Database
from tests import apply_rules, insert_new_items, source_total


class NewFeaturesDataTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        path = Path(self.temporary.name)
        self.database = Database(path / "test.db")
        patches = [
            patch.object(paths, "DATA_DIR", path),
            patch.object(repo, "DB", self.database),
            patch("app.database.db.info"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(self.database.close)
        self.source = repo.add_source("rss", "https://example.test/feed")
        self.other = repo.add_source("rss", "https://example.test/other")
        self.items = insert_new_items(self.source, [
            {"guid": "a", "title": "Alpha news", "url": "https://example.test/a",
             "summary": "Коала универсал", "published": 300.0},
            {"guid": "b", "title": "Beta story", "url": "https://example.test/b",
             "summary": "second", "published": 200.0},
            {"guid": "c", "title": "Gamma", "url": "https://example.test/c",
             "summary": "third", "published": 100.0},
        ])

    def test_v2_tables_are_present_on_fresh_database(self):
        names = {row[0] for row in self.database.read(
            lambda conn: conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall())}
        self.assertTrue({"item_extras", "source_options", "tags", "item_tags",
                         "article_rules"} <= names)

    def test_bookmarks_are_persisted_and_filterable(self):
        item_id = self.items[1]["id"]
        repo.set_bookmark(item_id, True)
        self.assertTrue(repo.get_item(item_id)["is_bookmarked"])
        self.assertEqual([row["id"] for row in repo.list_items(scope="bookmarks")], [item_id])
        repo.set_bookmark(item_id, False)
        self.assertEqual(repo.list_items(scope="bookmarks"), [])
        self.assertFalse(repo.get_item(item_id)["is_bookmarked"])

    def test_tags_can_be_assigned_and_used_as_filter(self):
        tag = {"name": "Работа", "color": "#00ff00"}
        repo.replace_tags([tag])
        tag_id = repo.list_tags()[0]["id"]
        with self.assertRaisesRegex(ValueError, "duplicate tag"):
            repo.replace_tags([tag, tag])
        self.assertEqual(repo.list_tags(), [{"id": tag_id, **tag, "item_count": 0}])
        repo.set_item_tags(self.items[0]["id"], [tag_id])
        self.assertEqual(repo.get_item_tags(self.items[0]["id"]), [tag_id])
        self.assertEqual([row["id"] for row in repo.list_items(tag_id=tag_id)],
                         [self.items[0]["id"]])
        repo.replace_tags([])
        self.assertEqual(repo.list_tags(), [])
        self.assertEqual(repo.get_item_tags(self.items[0]["id"]), [])

    def test_search_escapes_wildcards_and_honours_full_text_toggle(self):
        repo.update_full_text(self.items[0]["id"], "https://example.test/a",
                              "уникальный tokens", 2)
        self.assertEqual(len(repo.list_items(search="уникальный")), 1)
        self.assertEqual(repo.list_items(search="уникальный", include_full_text=False), [])
        self.assertEqual(len(repo.list_items(search="Alpha Beta")), 2)
        self.assertEqual(repo.list_items(search="100%"), [])
        insert_new_items(self.source, [
            {"guid": "percent", "title": "100% done", "published": 400.0}])
        self.assertEqual(len(repo.list_items(search="100%")), 1)

    def test_enclosure_fields_are_persisted(self):
        inserted = insert_new_items(self.source, [{
            "guid": "podcast", "title": "Episode",
            "enclosure_url": "https://cdn.example.com/episode.mp3",
            "enclosure_type": "audio/mpeg",
        }])[0]
        item = repo.get_item(inserted["id"])
        self.assertEqual(item["enclosure_url"], "https://cdn.example.com/episode.mp3")
        self.assertEqual(item["enclosure_type"], "audio/mpeg")

    def test_article_sort_orders_are_supported(self):
        descending = [row["id"] for row in repo.list_items()]
        self.assertEqual(descending, [row["id"] for row in self.items])
        self.assertEqual([row["id"] for row in repo.list_items(sort="date_asc")],
                         descending[::-1])
        self.assertEqual([row["id"] for row in repo.list_items(sort="title")],
                         [self.items[0]["id"], self.items[1]["id"], self.items[2]["id"]])

    def test_rules_apply_to_new_and_existing_items(self):
        repo.replace_rules([{"name": "read beta", "pattern": "Beta", "match_field": "title",
                             "action": "mark_read", "enabled": 1}])
        rule_id = repo.list_rules()[0]["id"]
        auto = insert_new_items(self.source, [
            {"guid": "auto", "title": "Beta automatic", "published": 500.0}])[0]
        self.assertTrue(repo.get_item(auto["id"])["is_read"])
        apply_rules([self.items[1]["id"]])
        self.assertTrue(repo.get_item(self.items[1]["id"])["is_read"])
        repo.replace_rules([*repo.list_rules(),
                            {"pattern": "Gamma", "match_field": "title", "action": "bookmark",
                             "enabled": 1},
                            {"pattern": "Alpha", "match_field": "title", "action": "tag",
                             "action_value": "TagFromRule", "enabled": 1}])
        applied = apply_rules([row["id"] for row in self.items])
        self.assertEqual(applied["bookmark"], 1)
        self.assertTrue(repo.get_item(self.items[2]["id"])["is_bookmarked"])
        tags = [tag["name"] for tag in repo.list_tags()]
        self.assertIn("TagFromRule", tags)
        repo.replace_rules([rule for rule in repo.list_rules() if rule["id"] != rule_id])
        self.assertEqual(len(repo.list_rules()), 2)

    def test_replace_rules_rejects_duplicate_ids_and_applies_safe_regex(self):
        valid = {"pattern": "safe", "match_field": "title", "action": "mark_read",
                 "enabled": 1}
        repo.replace_rules([valid])
        before = repo.list_rules()
        with self.assertRaisesRegex(ValueError, "duplicate rule id"):
            repo.replace_rules([before[0], before[0]])
        self.assertEqual(repo.list_rules(), before)

        repo.replace_rules([{**valid, "pattern": r"^Alpha\b", "use_regex": 1}])
        self.assertEqual(repo.apply_rules_to_all(), 1)
        self.assertTrue(repo.get_item(self.items[0]["id"])["is_read"])

    def test_apply_rules_to_all_uses_only_enabled_rules(self):
        repo.replace_rules([
            {"pattern": "Alpha", "match_field": "title", "action": "mark_read", "enabled": 1},
            {"pattern": "Gamma", "match_field": "title", "action": "bookmark", "enabled": 0},
        ])
        applied = repo.apply_rules_to_all()
        self.assertEqual(applied, 1)
        self.assertTrue(repo.get_item(self.items[0]["id"])["is_read"])
        self.assertFalse(repo.get_item(self.items[2]["id"])["is_bookmarked"])

    def test_replace_rules_and_tags_preserve_identities(self):
        repo.replace_rules([{"pattern": "old", "action": "mark_read", "enabled": 1}])
        rule_id = repo.list_rules()[0]["id"]
        repo.replace_rules([{"id": rule_id, "pattern": "new", "action": "bookmark", "enabled": 1},
                            {"pattern": "extra", "action": "tag", "action_value": "News",
                             "enabled": 1}])
        rules = repo.list_rules()
        self.assertEqual([rule["id"] for rule in rules][0], rule_id)
        self.assertEqual([rule["pattern"] for rule in rules], ["new", "extra"])
        repo.replace_tags([{"name": "Old", "color": "#000000"}])
        tag_id = repo.list_tags()[0]["id"]
        repo.replace_tags([{"id": tag_id, "name": "Renamed", "color": "#ffffff"}])
        self.assertEqual(repo.list_tags(), [{"id": tag_id, "name": "Renamed",
                                             "color": "#ffffff", "item_count": 0}])

    def test_retention_removes_old_and_excess_items(self):
        removed = repo.prune_items(0, 2)
        self.assertEqual(removed, 1)
        self.assertEqual(source_total(self.source), 2)
        def age(conn):
            conn.execute("UPDATE items SET created_at=?", (time.time() - 10 * 86400,))
        self.database.write(age)
        self.assertEqual(repo.prune_items(5, 0), 2)

    def test_retention_preserves_bookmarks_for_count_and_age_limits(self):
        bookmarked = self.items[2]["id"]
        repo.set_bookmark(bookmarked, True)
        self.assertEqual(repo.prune_items(0, 1), 1)
        self.assertEqual(source_total(self.source), 2)
        self.assertIsNotNone(repo.get_item(bookmarked))

        insert_new_items(self.source, [
            {"guid": "d", "title": "Delta", "url": "https://example.test/d", "published": 50.0},
        ])
        def age(conn):
            conn.execute("UPDATE items SET created_at=?", (time.time() - 10 * 86400,))
        self.database.write(age)
        self.assertEqual(repo.prune_items(5, 0), 2)
        self.assertIsNotNone(repo.get_item(bookmarked))
        self.assertEqual(source_total(self.source), 1)

    def test_retention_can_explicitly_delete_bookmarks(self):
        bookmarked = self.items[2]["id"]
        repo.set_bookmark(bookmarked, True)
        self.assertEqual(repo.prune_items(0, 1, preserve_bookmarks=False), 2)
        self.assertIsNone(repo.get_item(bookmarked))

    def test_cross_feed_dedup_skips_identical_story_from_another_source(self):
        first = repo.record_source_check(
            self.source, "ok", expected_url="https://example.test/feed",
            expected_kind="rss", items=[{"guid": "shared", "title": "Shared headline",
                                         "url": "https://news.test/shared?utm=x"}])
        self.assertEqual(len(first), 1)
        second = repo.record_source_check(
            self.other, "ok", expected_url="https://example.test/other",
            expected_kind="rss", cross_feed_dedup=True,
            items=[{"guid": "different", "title": "Shared headline",
                    "url": "https://news.test/shared?utm=y"}])
        self.assertEqual(second, [])
        self.assertEqual(source_total(self.other), 0)

    def test_cross_feed_dedup_skips_duplicates_within_one_batch(self):
        story = {"title": "Repeated headline", "url": "https://news.test/repeat"}
        inserted = insert_new_items(
            self.other,
            [{**story, "guid": "one"}, {**story, "guid": "two"}],
            cross_feed_dedup=True)
        self.assertEqual(len(inserted), 1)
        self.assertEqual(source_total(self.other), 1)

    def test_cross_feed_dedup_does_not_merge_items_without_title_or_url(self):
        inserted = insert_new_items(
            self.other,
            [{"guid": "empty-one"}, {"guid": "empty-two"}],
            cross_feed_dedup=True)
        self.assertEqual(len(inserted), 2)
        self.assertEqual([item["content_hash"] for item in inserted], ["", ""])
        self.assertEqual(source_total(self.other), 2)

    def test_per_source_interval_overrides_global_due_check(self):
        repo.update_source(self.source, last_check=time.time() - 3600)
        repo.update_source(self.other, last_check=time.time() - 3600)
        repo.set_source_options(self.source, refresh_interval_min=10)
        repo.set_source_options(self.other, refresh_interval_min=7200)
        due = [row["id"] for row in repo.due_sources(60)]
        self.assertEqual(due, [self.source])
        self.assertEqual(repo.get_source_options(self.source)["refresh_interval_min"], 10)

    def test_feed_credentials_are_decrypted_for_use_and_protected_on_windows(self):
        repo.set_source_options(self.source, username="user", password="secret")
        stored = self.database.read(lambda conn: conn.execute(
            "SELECT password FROM source_options WHERE source_id=?", (self.source,)).fetchone()[0])
        if sys.platform == "win32":
            self.assertTrue(stored.startswith("dpapi:"))
            self.assertNotIn("secret", stored)
        self.assertEqual(repo.get_source_options(self.source)["password"], "secret")
        repo.set_source_options(self.source, refresh_interval_min=10)
        options = repo.get_source_options(self.source)
        self.assertEqual(options["password"], "secret")
        self.assertEqual(options["refresh_interval_min"], 10)
        repo.set_source_options(self.source, username=None, password=None)
        self.assertFalse(repo.get_source_options(self.source)["password"])

    def test_global_interval_argument_is_minutes(self):
        repo.update_source(self.source, last_check=time.time() - 120)
        repo.update_source(self.other, last_check=time.time() - 120)
        self.assertEqual([row["id"] for row in repo.due_sources(5)], [])
        repo.update_source(self.source, last_check=time.time() - 400)
        self.assertEqual([row["id"] for row in repo.due_sources(5)], [self.source])

    def test_next_check_overrides_interval_for_checked_sources(self):
        now = time.time()
        repo.update_source(self.source, last_check=now - 7200, next_check=now + 600)
        repo.update_source(self.other, last_check=now - 7200, next_check=now - 60)
        self.assertEqual([row["id"] for row in repo.due_sources(60)], [self.other])


if __name__ == "__main__":
    unittest.main()
