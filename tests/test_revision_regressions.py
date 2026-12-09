import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core import paths
from app.core.settings import Settings
from app.database import repo
from app.database.db import Database
from app.services.http_client import FetchResult
from app.services.matcher import compile_safe_regex, safe_regex_search
from tests import insert_new_items

_log_handlers_patcher = patch.object(
    logging.getLogger("koala"), "handlers", [logging.NullHandler()])


def setUpModule():
    _log_handlers_patcher.start()


def tearDownModule():
    _log_handlers_patcher.stop()


class MatcherSafetyTests(unittest.TestCase):
    def test_unsafe_regex_patterns_are_rejected(self):
        patterns = (
            "(a+)+$", "(a|aa)+$", "(a|aa)(a|aa)(a|aa)$", "(a*)(a*)(a*)$",
            "a+b", ".*a", "(a)\\1", "(?=a)a", "(?!a)b", "a{1001}", "x" * 251,
        )
        for pattern in patterns:
            with self.subTest(pattern=pattern):
                with self.assertRaises((ValueError, OverflowError, RecursionError)):
                    compile_safe_regex(pattern)
                self.assertFalse(safe_regex_search(pattern, "a" * 5000 + "b"))

    def test_simple_bounded_regex_still_matches(self):
        self.assertTrue(safe_regex_search(r"koala\s{1,3}42", "koala 42"))
        self.assertTrue(safe_regex_search(r"koala\s+", "koala "))
        self.assertFalse(safe_regex_search("[", "Koala"))


class ContentIdentityTests(unittest.TestCase):
    def test_empty_identity_is_not_deduplicated(self):
        self.assertEqual(repo.content_hash("", ""), "")
        self.assertEqual(repo.content_hash("  ", "not a url"), "")
        self.assertNotEqual(repo.content_hash("", ""), repo.content_hash("News", ""))

    def test_malformed_url_does_not_escape_hashing(self):
        self.assertTrue(repo.content_hash("News", "http://[invalid"))
        self.assertNotEqual(repo.content_hash("News", "http://[invalid"),
                            repo.content_hash("Other", "http://[invalid"))

    def test_meaningful_query_parameters_remain_part_of_identity(self):
        first = repo.content_hash("News", "https://example.test/article?id=1")
        second = repo.content_hash("News", "https://example.test/article?id=2")
        self.assertNotEqual(first, second)
        self.assertEqual(
            repo.content_hash("News", "https://example.test/article?a=1&b=2"),
            repo.content_hash("News", "https://example.test/article?b=2&a=1"))

    def test_path_and_query_case_remain_part_of_identity(self):
        self.assertEqual(
            repo.content_hash("News", "HTTPS://EXAMPLE.TEST/Article?ID=One"),
            repo.content_hash("news", "https://example.test/Article?ID=One"))
        self.assertNotEqual(
            repo.content_hash("News", "https://example.test/Article"),
            repo.content_hash("News", "https://example.test/article"))
        self.assertNotEqual(
            repo.content_hash("News", "https://example.test/article?ID=One"),
            repo.content_hash("News", "https://example.test/article?id=One"))
        self.assertNotEqual(
            repo.content_hash("News", "https://example.test/article?token=AbC"),
            repo.content_hash("News", "https://example.test/article?token=abc"))

    def test_only_known_tracking_parameters_are_ignored(self):
        plain = repo.content_hash("News", "https://example.test/article?id=1")
        tracked = repo.content_hash(
            "News", "https://example.test/article?id=1&utm_source=feed&utm=legacy&fbclid=abc")
        self.assertEqual(plain, tracked)
        self.assertNotEqual(
            plain, repo.content_hash("News", "https://example.test/article?id=1&ref=feed"))


class CatalogIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.database = Database(root / "test.db")
        for patcher in (patch.object(paths, "DATA_DIR", root),
                        patch("app.database.db.info"),
                        patch.object(repo, "DB", self.database)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.database.close)

    def test_tag_edits_preserve_identity_and_item_associations(self):
        repo.replace_tags([{"id": 0, "name": "Important", "color": "#112233"}])
        tag_id = repo.list_tags()[0]["id"]
        source_id = repo.add_source("rss", "https://example.test/feed")
        item_id = insert_new_items(source_id, [{"guid": "one", "title": "One"}])[0]["id"]
        repo.set_item_tags(item_id, [tag_id])

        repo.replace_tags([{"id": tag_id, "name": "Renamed", "color": "#445566"}])

        self.assertEqual(repo.list_tags(), [
            {"id": tag_id, "name": "Renamed", "color": "#445566", "item_count": 1},
        ])
        self.assertEqual(repo.get_item_tags(item_id), [tag_id])

    def test_tag_conflict_rolls_back_without_losing_associations(self):
        repo.replace_tags([{"id": 0, "name": "One", "color": ""},
                           {"id": 0, "name": "Two", "color": ""}])
        tags = repo.list_tags()
        source_id = repo.add_source("rss", "https://example.test/feed")
        item_id = insert_new_items(source_id, [{"guid": "one", "title": "One"}])[0]["id"]
        repo.set_item_tags(item_id, [tags[0]["id"]])
        before = repo.list_tags()

        with self.assertRaises(ValueError):
            repo.replace_tags([{"id": tags[1]["id"], "name": "One", "color": "#fff000"}])
        self.assertEqual(repo.list_tags(), before)
        self.assertEqual(repo.get_item_tags(item_id), [tags[0]["id"]])

    def test_rule_edits_preserve_identity_and_order(self):
        repo.replace_rules([
            {"id": 0, "name": "First", "pattern": "one", "action": "bookmark"},
            {"id": 0, "name": "Second", "pattern": "two", "action": "mark_read"},
        ])
        first, second = repo.list_rules()
        repo.replace_rules([
            {**second, "pattern": "updated"},
            {**first, "pattern": "one"},
        ])
        rules = repo.list_rules()
        self.assertEqual([rule["id"] for rule in rules], [second["id"], first["id"]])
        self.assertEqual([rule["sort_order"] for rule in rules], [0, 1])
        self.assertEqual(rules[0]["pattern"], "updated")

    def test_unsafe_rule_is_rejected_and_existing_rules_survive(self):
        repo.replace_rules([{"id": 0, "name": "Safe", "pattern": "one", "action": "bookmark"}])
        before = repo.list_rules()
        with self.assertRaises(ValueError):
            repo.replace_rules([{**before[0], "use_regex": True, "pattern": "(a+)+$"}])
        self.assertEqual(repo.list_rules(), before)


class SettingsRevisionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = Path(self.directory.name) / "config.json"
        self.config.write_text("{}", encoding="utf-8")
        patcher = patch.object(paths, "CONFIG_PATH", self.config)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.settings = Settings()

    def test_failed_autosave_does_not_mutate_memory(self):
        with patch("app.core.settings.os.replace", side_effect=OSError("read-only")):
            self.assertFalse(self.settings.set("language", "en"))
        self.assertEqual(self.settings.get("language"), "ru")
        self.assertEqual(self.config.read_text(encoding="utf-8"), "{}")

    def test_deeply_nested_json_does_not_crash_loading(self):
        self.config.write_text("[" * 2000 + "]" * 2000, encoding="utf-8")
        loaded = Settings()
        self.assertEqual(loaded.get("language"), "ru")
        self.assertFalse(loaded.apply_changes({"language": "en"}))

    def test_legacy_sound_volume_is_not_a_supported_setting(self):
        self.assertNotIn("volume", self.settings.get("sounds"))
        self.assertFalse(self.settings.set("sounds.volume", 40, autosave=False))
        self.config.write_text(json.dumps({"sounds": {"volume": 40}}), encoding="utf-8")
        self.assertNotIn("volume", Settings().get("sounds"))

    def test_test_package_isolates_config_before_settings_import(self):
        script = """
from app.core import paths
original = paths.CONFIG_PATH
import tests
from app.core.settings import DEFAULTS, SETTINGS
assert paths.CONFIG_PATH != original
assert paths.CONFIG_PATH.parent.name.startswith('koala-news-tests-')
assert SETTINGS.get('start_minimized') == DEFAULTS['start_minimized']
"""
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class FakePaginationHttp:
    def __init__(self, responses):
        self.responses = responses
        self.urls = []

    async def fetch(self, url, **kwargs):
        self.urls.append(url)
        body = self.responses[url]
        return FetchResult(url=url, status=200, body=body)


class HandlerPaginationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from app.parsers.handlers import bluesky, rutube, telegram
        except ModuleNotFoundError as exc:
            if exc.name != "feedparser":
                raise
            raise RuntimeError(
                "Required dependency 'feedparser' is missing; install Koala News "
                "dependencies to run handler pagination tests"
            ) from exc
        cls.bluesky = bluesky
        cls.rutube = rutube
        cls.telegram = telegram

    def test_bluesky_follows_cursor_until_feed_ends(self):
        def post(rkey):
            return {"post": {"uri": f"at://did:plc:test/app.bsky.feed.post/{rkey}",
                             "author": {"handle": "alice.test"},
                             "record": {"text": rkey}}}
        first = json.dumps({"feed": [post("one")], "cursor": "next"}).encode()
        second = json.dumps({"feed": [post("two")]}).encode()
        http = FakePaginationHttp({
            "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"
            "?actor=alice.test&limit=40": first,
            "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"
            "?actor=alice.test&limit=40&cursor=next": second,
        })
        feed = asyncio.run(self.bluesky.fetch(http, "https://bsky.app/profile/alice.test"))
        self.assertEqual([item["guid"].rsplit("/", 1)[-1] for item in feed.items], ["one", "two"])
        self.assertEqual(len(http.urls), 2)

    def test_rutube_cycle_detection_publication_epoch_zero_and_format_json(self):
        first_url = "https://rutube.ru/api/video/person/123/?format=json"
        first = json.dumps({"results": [], "next": first_url}).encode()
        http = FakePaginationHttp({first_url: first})
        asyncio.run(self.rutube.fetch(http, "https://rutube.ru/channel/123"))
        self.assertEqual(http.urls, [first_url])

        self.assertEqual(self.rutube._published({
            "publication_ts": "1970-01-01T00:00:00Z",
            "created_ts": "2026-01-01T00:00:00Z",
        }), 0.0)
        self.assertEqual(self.rutube._published({
            "publication_ts": "1970-01-01T00:00:00Z",
        }), 0.0)

        next_url = self.rutube._next_url(
            "https://rutube.ru/api/video/person/123/?page=2", first_url)
        self.assertIn("format=json", next_url or "")
        self.assertIn("page=2", next_url or "")

    def test_rutube_follows_safe_next_page_and_skips_unsafe_next_page(self):
        first_url = "https://rutube.ru/api/video/person/123/?format=json"
        first = json.dumps({"results": [{"id": "one"}], "next": 2}).encode()
        second = json.dumps({"results": [{"id": "two"}],
                             "next": "https://example.test/steal"}).encode()
        http = FakePaginationHttp({first_url: first, first_url + "&page=2": second})
        feed = asyncio.run(self.rutube.fetch(http, "https://rutube.ru/channel/123/"))
        self.assertEqual([item["guid"] for item in feed.items], ["rutube:one", "rutube:two"])
        self.assertEqual(len(http.urls), 2)

    def test_telegram_loads_older_messages_for_a_full_preview_page(self):
        def page(start):
            wraps = []
            for message_id in range(start, start - 20, -1):
                wraps.append(
                    f'<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" '
                    f'data-post="koala/{message_id}"><a class="tgme_widget_message_date" '
                    f'href="https://t.me/koala/{message_id}"><time datetime="2026-11-20T10:00:00Z">'
                    f'</time></a><div class="tgme_widget_message_text">Post {message_id}</div>'
                    f'</div></div>')
            return ('<html><div class="tgme_page_title">Koala</div>' + "".join(wraps)
                    + '</html>').encode()
        http = FakePaginationHttp({
            "https://t.me/s/koala": page(100),
            # A short final page stops pagination after the requested older item.
            "https://t.me/s/koala?before=81":
                b'<html><div class="tgme_page_title">Koala</div>'
                b'<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" '
                b'data-post="koala/79"><a class="tgme_widget_message_date" href="/koala/79">'
                b'<time datetime="2026-11-20T09:00:00Z"></time></a>'
                b'<div class="tgme_widget_message_text">Older</div></div></div></html>',
        })
        feed = asyncio.run(self.telegram.fetch(http, "https://t.me/koala"))
        self.assertEqual(len(feed.items), 21)
        self.assertEqual(feed.items[-1]["guid"], "telegram:koala:79")
        self.assertEqual(len(http.urls), 2)


if __name__ == "__main__":
    unittest.main()
