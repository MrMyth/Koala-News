import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core import paths, settings
from app.core.settings import Settings
from app.database.db import Database
from app.database import repo
from app.parsers.handlers import twitch_drops
from app.parsers.platforms import TWITCH_DROPS_URL
from app.services.http_client import FetchResult
from tests import insert_new_items


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.urls = []

    async def fetch(self, url, **kwargs):
        self.urls.append(url)
        if not self.responses:
            raise AssertionError(f"unexpected fetch: {url}")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def run(coro):
    return asyncio.run(coro)


class TwitchDropsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.db = Database(base / "test.db")
        self.db.connect()
        self.addCleanup(self.db.close)
        self.paths_patchers = [
            patch.object(paths, "DATA_DIR", base),
            patch.object(paths, "DB_PATH", base / "test.db"),
            patch.object(paths, "CONFIG_PATH", base / "config.json"),
            patch.object(paths, "LOGS_DIR", base / "logs"),
            patch.object(paths, "CACHE_DIR", base / "cache"),
            patch.object(paths, "IMAGES_CACHE", base / "cache" / "images"),
        ]
        for patcher in self.paths_patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.settings = Settings()
        self.settings_patch = patch.object(settings, "SETTINGS", self.settings)
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        self.repo_patch = patch.object(repo, "DB", self.db)
        self.repo_patch.start()
        self.addCleanup(self.repo_patch.stop)
        self.old_delay = twitch_drops._API_DELAY
        twitch_drops._API_DELAY = 0
        self.addCleanup(setattr, twitch_drops, "_API_DELAY", self.old_delay)

    def test_sync_creates_enabled_source_and_disables_without_delete(self):
        source_id = repo.sync_builtin_sources(twitch_drops=True, game_deals=False)[TWITCH_DROPS_URL]
        self.assertIsNotNone(source_id)
        source = repo.get_source(source_id)
        self.assertEqual(source["kind"], "twitch_drops")
        self.assertEqual(source["enabled"], 1)

        repo.delete_sources([source_id])
        self.assertIsNotNone(repo.get_source(source_id))

        repo.sync_builtin_sources(twitch_drops=False, game_deals=False)
        source = repo.get_source(source_id)
        self.assertEqual(source["enabled"], 0)
        self.assertIsNotNone(repo.get_source(source_id))

    def test_sync_restores_a_legacy_builtin_row_without_creating_a_duplicate(self):
        source_id = repo.add_source("twitch_drops", "https://example.test/legacy-drops")
        synced = repo.sync_builtin_sources(twitch_drops=True, game_deals=False)
        self.assertEqual(synced[TWITCH_DROPS_URL], source_id)
        self.assertEqual(repo.get_source(source_id)["url"], TWITCH_DROPS_URL)
        self.assertEqual(len(repo.list_sources()), 1)

    def test_handler_reports_new_campaigns(self):
        source_id = repo.sync_builtin_sources(twitch_drops=True, game_deals=False)[TWITCH_DROPS_URL]
        self.db.write(lambda conn: conn.execute(
            "UPDATE sources SET added_at=? WHERE id=?", (1000, source_id)))
        payload = {
            "total": 1, "page": 1, "page_size": 100,
            "items": [{
                "twitch_id": "camp1",
                "name": "Drop Week",
                "description": "Watch and earn",
                "status": "active",
                "details_url": "https://example.com/drops",
                "start_at": "2026-11-22T00:00:00Z",
                "added_at": "2026-11-22T01:00:00Z",
                "game": {"display_name": "Game"},
            }],
        }
        http = FakeHttp([FetchResult(
            twitch_drops._CAMPAIGNS_URL, 200,
            body=json.dumps(payload).encode("utf-8"))])
        feed = run(twitch_drops.fetch(http, TWITCH_DROPS_URL))
        self.assertEqual(len(feed.items), 1)
        item = feed.items[0]
        self.assertEqual(item["guid"], "twitch_drops:campaign:camp1")
        self.assertEqual(item["title"], "Game: Drop Week")
        self.assertEqual(item["url"], "https://example.com/drops")

    def test_campaign_catalog_failure_does_not_hide_live_drops(self):
        live = {"guid": "twitch_drops:live:1:camp1", "title": "Live drop"}
        with patch.object(twitch_drops, "_new_campaigns", AsyncMock(
                side_effect=twitch_drops.HandlerError("catalog unavailable"))), \
                patch.object(twitch_drops, "_live_drop_items", AsyncMock(
                    return_value=[live])):
            feed = run(twitch_drops.fetch(object(), TWITCH_DROPS_URL))
        self.assertEqual(feed.items, [live])

    def test_catalog_and_live_failures_report_source_error(self):
        with patch.object(twitch_drops, "_new_campaigns", AsyncMock(
                side_effect=twitch_drops.HandlerError("catalog unavailable"))), \
                patch.object(twitch_drops, "_live_drop_items", AsyncMock(
                    side_effect=twitch_drops.HandlerError("live unavailable"))):
            with self.assertRaisesRegex(twitch_drops.HandlerError, "catalog unavailable"):
                run(twitch_drops.fetch(object(), TWITCH_DROPS_URL))

    def test_claim_notification_supports_twitch_drops_category(self):
        drops_id = repo.sync_builtin_sources(twitch_drops=True, game_deals=False)[TWITCH_DROPS_URL]
        normal_id = repo.add_source("rss", "https://example.com/feed.xml", "Feed")
        drops_items = insert_new_items(drops_id, [{
            "guid": "d1", "url": "https://example.com/d1", "title": "Drop",
            "published": 1.0, "summary": "", "full_text": "",
        }])
        normal_items = insert_new_items(normal_id, [{
            "guid": "n1", "url": "https://example.com/n1", "title": "News",
            "published": 1.0, "summary": "", "full_text": "",
        }])
        ids = {drops_items[0]["id"], normal_items[0]["id"]}
        claimed = repo.claim_items_for_notification(
            ids, new_records=False, twitch_drops=True)
        self.assertEqual({item["id"] for item in claimed}, {drops_items[0]["id"]})


if __name__ == "__main__":
    unittest.main()