import asyncio
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

# Local test servers use loopback addresses; the production SSRF guard is
# exercised separately in test_http_client.py with an explicit override.
_private_http = patch.dict(os.environ, {"KOALA_ALLOW_PRIVATE_HTTP": "1"})


def setUpModule():
    _private_http.start()


def tearDownModule():
    _private_http.stop()


from aiohttp import web

from app.core import paths, settings
from app.database import repo
from app.database.db import Database, DatabaseError
from app.services.feed_updater import FeedUpdater
from app.services.http_client import FetchResult, HttpClient
from tests import check_history, favorite_word, insert_new_items, source_total, youtube_atom


RSS = b'''<?xml version="1.0"?>
<rss version="2.0"><channel><title>Example feed</title><link>https://example.test/</link>
<description>News</description><item><guid>one</guid><title>First item</title>
<link>https://example.test/one</link><description>Summary</description></item>
</channel></rss>'''


class FakeHttp:
    def __init__(self, *responses, post_response=None):
        self.responses = list(responses)
        self.post_response = post_response
        self.requests = []

    async def fetch(self, url, **kwargs):
        self.requests.append((url, kwargs))
        return self.responses.pop(0)

    async def post_json(self, url, payload, *, headers=None, **kwargs):
        self.requests.append((url, payload, headers))
        return self.post_response


class FeedUpdaterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        for patcher in (patch.object(paths, "DATA_DIR", directory),
                        patch("app.database.db.info"),
                        patch("app.database.db.exception")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.db = Database(directory / "test.db")
        patcher = patch.object(repo, "DB", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.db.close)
        self.source_id = repo.add_source("rss", "https://example.test/feed")

    async def test_refresh_deduplicates_and_preserves_validators_on_304(self):
        url = "https://example.test/feed"
        http = FakeHttp(
            FetchResult(url, 200, RSS, etag='"v1"', last_modified="last"),
            FetchResult(url, 304, not_modified=True),
            FetchResult(url, 200, RSS),
        )
        updater = FeedUpdater(http)

        first = await updater.check(self.source_id, next_check=123456.0)
        self.assertEqual(first.status, "ok")
        self.assertEqual(len(first.new_items), 1)
        source = repo.get_source(self.source_id)
        self.assertEqual(source["name"], "Example feed")
        self.assertEqual(source["etag"], '"v1"')
        self.assertEqual(source["next_check"], 123456.0)
        self.assertEqual(source_total(self.source_id), 1)

        second = await updater.check(self.source_id)
        self.assertEqual(second.status, "not_modified")
        self.assertEqual(http.requests[1][1], {"etag": '"v1"', "last_modified": "last"})
        self.assertEqual(repo.get_source(self.source_id)["etag"], '"v1"')

        third = await updater.check(self.source_id)
        self.assertEqual(third.new_items, [])
        self.assertEqual(source_total(self.source_id), 1)
        self.assertIsNone(repo.get_source(self.source_id)["etag"])
        self.assertEqual(len(check_history(self.db, self.source_id)), 3)

    async def test_youtube_uses_only_existing_rss_url_with_normal_dedup_and_validators(self):
        url = "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22
        repo.update_source(self.source_id, url=url)
        body = youtube_atom({"description": "Koala video description"})
        self.assertTrue(repo.replace_favorite_words([favorite_word("koala")], []))
        http = FakeHttp(FetchResult(url, 200, body, etag='"youtube"'),
                        FetchResult(url, 304, not_modified=True), FetchResult(url, 200, body))
        updater = FeedUpdater(http)
        first = await updater.check(self.source_id)
        self.assertEqual(first.status, "ok")
        self.assertEqual(len(first.new_items), 1)
        item = repo.get_item(first.new_items[0]["id"])
        self.assertEqual(item["source_kind"], "rss")
        self.assertEqual(item["full_text_state"], 0)
        self.assertEqual(item["favorite_hit"], 1)
        self.assertIn("Koala video description", item["summary"])
        repo.mark_items_read([item["id"]])
        self.assertEqual((await updater.check(self.source_id)).status, "not_modified")
        self.assertEqual((await updater.check(self.source_id)).new_items, [])
        self.assertTrue(all(request[0] == url for request in http.requests))
        self.assertEqual(http.requests[1][1], {"etag": '"youtube"', "last_modified": None})
        self.assertEqual(repo.get_item(item["id"])["is_read"], 1)
        self.assertEqual(repo.get_source(self.source_id)["kind"], "rss")

    async def test_new_feed_items_are_matched_and_deduplicated(self):
        self.assertTrue(repo.replace_favorite_words([
            favorite_word("summary", scope="selected", source_ids=[self.source_id], whole_word=True),
        ], []))
        http = FakeHttp(FetchResult("https://example.test/feed", 200, RSS),
                        FetchResult("https://example.test/feed", 200, RSS))
        updater = FeedUpdater(http)
        first = await updater.check(self.source_id)
        self.assertEqual(len(first.new_items), 1)
        self.assertEqual(first.new_items[0]["favorite_hit"], 1)
        self.assertEqual(repo.get_item(first.new_items[0]["id"])["favorite_hit"], 1)
        self.assertEqual((await updater.check(self.source_id)).new_items, [])

    async def test_failure_preserves_validators_and_records_history(self):
        repo.update_source(self.source_id, etag='"old"', last_modified="old date")
        http = FakeHttp(FetchResult("https://example.test/feed", 200, b"<html>oops</html>",
                                    etag='"bad"'))
        result = await FeedUpdater(http).check(self.source_id, next_check=42)
        self.assertEqual(result.status, "error")
        source = repo.get_source(self.source_id)
        self.assertEqual(source["etag"], '"old"')
        self.assertEqual(source["last_modified"], "old date")
        self.assertEqual(source["last_status"], "error")
        self.assertIsNotNone(source["last_error_time"])
        self.assertEqual(source["next_check"], 42)
        self.assertEqual(check_history(self.db, self.source_id)[0]["status"], "error")
        self.assertEqual(source_total(self.source_id), 0)

    async def test_http_failure_does_not_store_response_validators(self):
        repo.update_source(self.source_id, etag='"old"')
        http = FakeHttp(FetchResult("https://example.test/feed", 404, etag='"error-page"'))
        result = await FeedUpdater(http).check(self.source_id)
        self.assertEqual(result.error, "HTTP 404")
        self.assertEqual(repo.get_source(self.source_id)["etag"], '"old"')
        self.assertEqual(check_history(self.db, self.source_id)[0]["error"], "HTTP 404")

    async def test_network_error_is_recorded_without_changing_validators(self):
        repo.update_source(self.source_id, etag='"old"')
        http = FakeHttp(FetchResult("https://example.test/feed", error="timeout"))
        result = await FeedUpdater(http).check(self.source_id)
        self.assertEqual(result.error, "timeout")
        self.assertEqual(repo.get_source(self.source_id)["etag"], '"old"')
        self.assertEqual(check_history(self.db, self.source_id)[0]["error"], "timeout")

    async def test_check_transaction_rolls_back_on_database_error(self):
        with self.assertRaises(DatabaseError):
            repo.record_source_check(
                self.source_id, "ok", expected_url="https://example.test/feed",
                expected_kind="rss", etag='"new"', items=[
                    {"guid": "one", "title": "Valid"},
                    {"guid": "two", "title": object()},
                ])
        self.assertEqual(source_total(self.source_id), 0)
        self.assertEqual(repo.get_source(self.source_id)["last_status"], "never")
        self.assertEqual(check_history(self.db, self.source_id), [])

    async def test_missing_source_during_request_is_not_recreated(self):
        class DeletingHttp:
            async def fetch(inner_self, url, **kwargs):
                repo.delete_sources([self.source_id])
                return FetchResult(url, 200, RSS)

        result = await FeedUpdater(DeletingHttp()).check(self.source_id)
        self.assertEqual(result.status, "discarded")
        self.assertIsNone(repo.get_source(self.source_id))

    async def test_result_is_discarded_if_source_url_changes_during_request(self):
        class ChangingHttp:
            async def fetch(inner_self, url, **kwargs):
                repo.update_source(self.source_id, url="https://example.test/other")
                return FetchResult(url, 200, RSS, etag='"old-feed"')

        result = await FeedUpdater(ChangingHttp()).check(self.source_id)
        self.assertEqual(result.status, "discarded")
        self.assertEqual(repo.get_source(self.source_id)["last_status"], "never")
        self.assertEqual(source_total(self.source_id), 0)
        self.assertEqual(check_history(self.db, self.source_id), [])

    async def test_result_is_discarded_if_source_is_disabled_and_reenabled_during_request(self):
        class TogglingHttp:
            async def fetch(inner_self, url, **kwargs):
                repo.set_sources_enabled([self.source_id], False)
                repo.set_sources_enabled([self.source_id], True)
                return FetchResult(url, 200, RSS, etag='"stale"')

        result = await FeedUpdater(TogglingHttp()).check(self.source_id)
        self.assertEqual(result.status, "discarded")
        self.assertEqual(source_total(self.source_id), 0)
        self.assertEqual(repo.get_source(self.source_id)["last_status"], "never")
        self.assertEqual(check_history(self.db, self.source_id), [])

    async def test_cancellation_waits_for_committed_check_and_returns_its_items(self):
        started = threading.Event()
        release = threading.Event()
        original = repo.record_source_check

        def blocked_record(*args, **kwargs):
            started.set()
            release.wait(5)
            return original(*args, **kwargs)

        http = FakeHttp(FetchResult("https://example.test/feed", 200, RSS))
        with patch.object(repo, "record_source_check", side_effect=blocked_record):
            task = asyncio.create_task(FeedUpdater(http).check(self.source_id))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
            finally:
                release.set()
            result = await asyncio.wait_for(task, 2)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.new_items), 1)
        self.assertEqual(source_total(self.source_id), 1)

    async def test_decryption_failure_does_not_send_empty_basic_password(self):
        http = FakeHttp()
        with patch.object(repo, "get_source_options", return_value={
                "username": "user", "password": None, "credential_error": True}):
            result = await FeedUpdater(http).check(self.source_id)
        self.assertEqual(result.status, "error")
        self.assertEqual(result.error, "invalid feed credentials")
        self.assertEqual(http.requests, [])
        self.assertEqual(repo.get_source(self.source_id)["last_error"],
                         "invalid feed credentials")

    async def test_hidden_source_remains_due_and_disabled_source_does_not(self):
        repo.update_source(self.source_id, hidden=1)
        self.assertIn(self.source_id, [source["id"] for source in repo.due_sources()])
        repo.update_source(self.source_id, enabled=0)
        self.assertNotIn(self.source_id, [source["id"] for source in repo.due_sources()])

    async def test_invalid_url_and_unsupported_kind_do_not_send_requests(self):
        http = FakeHttp()
        updater = FeedUpdater(http)
        repo.update_source(self.source_id, url="file:///local/feed")
        self.assertEqual((await updater.check(self.source_id)).status, "error")
        repo.update_source(self.source_id, kind="unknown", url="https://example.test/feed")
        self.assertEqual((await updater.check(self.source_id)).status, "error")
        self.assertEqual(http.requests, [])

    async def test_json_platform_dispatches_to_handler_and_stores_stream(self):
        twitch_id = repo.add_source("twitch", "https://twitch.tv/shroud")
        body = json.dumps({"data": {"user": {"displayName": "shroud", "stream": {
            "id": "9", "title": "Live", "createdAt": "2026-11-19T10:00:00Z",
            "game": {"name": "FPS"}}}}}).encode()
        http = FakeHttp(post_response=FetchResult("https://gql.twitch.tv/gql", 200, body))
        result = await FeedUpdater(http).check(twitch_id, next_check=777.0)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(result.new_items), 1)
        url, payload, headers = http.requests[0]
        self.assertEqual(url, "https://gql.twitch.tv/gql")
        self.assertEqual(payload["variables"]["login"], "shroud")
        self.assertEqual(headers["Client-ID"], "kimne78kx3ncx6brgo4mv6wki5h1ko")
        source = repo.get_source(twitch_id)
        self.assertEqual(source["last_status"], "ok")
        self.assertEqual(source["etag"], None)
        items = repo.list_items("streams", source_id=twitch_id)
        self.assertEqual(len(items), 1)
        stored = repo.get_item(items[0]["id"])
        self.assertEqual(stored["url"], "https://twitch.tv/shroud")
        self.assertEqual(stored["title"], "Live")
        self.assertEqual(stored["is_stream"], 1)

    async def test_json_platform_does_not_forward_feed_credentials(self):
        twitch_id = repo.add_source("twitch", "https://twitch.tv/shroud")
        repo.set_source_options(twitch_id, username="user", password="secret")
        body = json.dumps({"data": {"user": {"displayName": "shroud", "stream": None}}}).encode()
        http = FakeHttp(post_response=FetchResult("https://gql.twitch.tv/gql", 200, body))
        result = await FeedUpdater(http).check(twitch_id)
        self.assertEqual(result.status, "ok")
        self.assertNotIn("Authorization", http.requests[0][2])

    async def test_http_source_does_not_send_basic_credentials(self):
        repo.update_source(self.source_id, url="http://example.test/feed")
        repo.set_source_options(self.source_id, username="user", password="secret")
        http = FakeHttp(FetchResult("http://example.test/feed", 200, RSS))
        result = await FeedUpdater(http).check(self.source_id)
        self.assertEqual(result.status, "ok")
        self.assertNotIn("Authorization", http.requests[0][1].get("headers", {}))

    async def test_json_platform_handler_error_is_recorded_as_source_error(self):
        twitch_id = repo.add_source("twitch", "https://twitch.tv/gone")
        body = json.dumps({"data": {"user": None}}).encode()
        http = FakeHttp(post_response=FetchResult("https://gql.twitch.tv/gql", 200, body))
        result = await FeedUpdater(http).check(twitch_id)
        self.assertEqual(result.status, "error")
        self.assertIn("not found", result.error)
        self.assertEqual(repo.get_source(twitch_id)["last_status"], "error")

    async def test_simultaneous_checks_of_source_do_not_overlap(self):
        class BlockingHttp:
            def __init__(inner_self):
                inner_self.started = asyncio.Event()
                inner_self.release = asyncio.Event()
                inner_self.active = 0
                inner_self.max_active = 0

            async def fetch(inner_self, url, **kwargs):
                inner_self.active += 1
                inner_self.max_active = max(inner_self.max_active, inner_self.active)
                inner_self.started.set()
                await inner_self.release.wait()
                inner_self.active -= 1
                return FetchResult(url, 200, RSS)

        http = BlockingHttp()
        updater = FeedUpdater(http)
        first = asyncio.create_task(updater.check(self.source_id))
        await http.started.wait()
        second = asyncio.create_task(updater.check(self.source_id))
        await asyncio.sleep(0)
        http.release.set()
        results = await asyncio.gather(first, second)
        self.assertEqual(http.max_active, 1)
        self.assertEqual(sum(len(result.new_items) for result in results), 1)

    async def test_real_http_conditional_request(self):
        requests = []

        async def feed(request):
            requests.append(request.headers.get("If-None-Match"))
            if requests[-1] == '"v1"':
                return web.Response(status=304)
            return web.Response(body=RSS, headers={"ETag": '"v1"'},
                                content_type="application/rss+xml")

        app = web.Application()
        app.router.add_get("/feed", feed)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        repo.update_source(self.source_id, url=f"http://127.0.0.1:{port}/feed", name="")
        http = HttpClient()
        self.addAsyncCleanup(http.close)
        updater = FeedUpdater(http)
        self.assertEqual((await updater.check(self.source_id)).status, "ok")
        self.assertEqual((await updater.check(self.source_id)).status, "not_modified")
        self.assertEqual(requests, [None, '"v1"'])
        self.assertEqual(source_total(self.source_id), 1)

    async def test_youtube_shorts_stay_in_the_article_list(self):
        shorts_feed = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<feed xmlns="http://www.w3.org/2005/Atom">'
            '<title>Channel</title><id>chan</id>'
            '<entry><title>Short</title><id>s1</id>'
            '<link rel="alternate" href="https://www.youtube.com/shorts/ABCdefGH123"/>'
            '<published>2026-11-21T10:00:00Z</published></entry>'
            '<entry><title>Long</title><id>v1</id>'
            '<link rel="alternate" href="https://www.youtube.com/watch?v=M7lc1UVf-VE"/>'
            '<published>2026-11-21T09:00:00Z</published></entry>'
            '</feed>').encode()

        async def feed(request):
            return web.Response(body=shorts_feed, content_type="application/atom+xml")

        async def feed2(request):
            return web.Response(body=shorts_feed, content_type="application/atom+xml")

        app = web.Application()
        app.router.add_get("/feed", feed)
        app.router.add_get("/feed2", feed2)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        http = HttpClient()
        self.addAsyncCleanup(http.close)
        updater = FeedUpdater(http)
        self.addAsyncCleanup(lambda: settings.SETTINGS.set(
            "youtube_ignore_shorts", False, autosave=False))
        yt_all = repo.add_source("youtube", f"http://127.0.0.1:{port}/feed")
        settings.SETTINGS.set("youtube_ignore_shorts", True, autosave=False)
        result = await updater.check(yt_all)
        self.assertEqual(result.status, "ok")
        # Shorts stay in the article list even with the flag on (TZ 7.2):
        # only the notification stage skips them.
        self.assertEqual(len(result.new_items), 2)
        self.assertEqual({item["url"] for item in result.new_items},
                         {"https://www.youtube.com/shorts/ABCdefGH123",
                          "https://www.youtube.com/watch?v=M7lc1UVf-VE"})

    async def test_auth_header_and_cross_feed_dedup_are_applied(self):
        repo.set_source_options(self.source_id, username="user", password="secret")
        other = repo.add_source("rss", "https://example.test/other-feed")
        insert_new_items(other, [{
            "guid": "duplicate", "title": "First item",
            "url": "https://example.test/one",
        }])
        settings = Mock()
        settings.get.side_effect = lambda key, default=None: (
            True if key == "cross_feed_dedup" else default)
        http = FakeHttp(FetchResult("https://example.test/feed", 200, RSS))
        with patch("app.services.feed_updater.SETTINGS", settings):
            result = await FeedUpdater(http).check(self.source_id)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.new_items, [])
        headers = http.requests[0][1]["headers"]
        self.assertEqual(headers["Authorization"], "Basic dXNlcjpzZWNyZXQ=")


if __name__ == "__main__":
    unittest.main()
