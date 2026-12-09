import asyncio
import logging
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.core import logger, paths
from app.database import repo
from app.database.db import Database
from app.services.article_worker import ArticleWorker
from app.services.http_client import FetchResult
from tests import insert_new_items


FULL_TEXT = '<p>' + 'Detailed article text with a koala and useful information. ' * 8 + '</p>'


class ArticleWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        self.database = Database(directory / "test.db")
        silent_logger = logging.Logger("article_test")
        silent_logger.addHandler(logging.NullHandler())
        for patcher in (patch.object(paths, "DATA_DIR", directory),
                        patch.object(repo, "DB", self.database),
                        patch.object(logger, "_log", silent_logger),
                        patch("app.database.db.info")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.database.close)
        self.source_id = repo.add_source("rss", "https://example.test/feed")
        self.item_id = insert_new_items(self.source_id, [{"guid": "one", "title": "Article",
            "url": "https://example.test/article", "summary": "<p>RSS announcement</p>"}])[0]["id"]
        self.requests = []
        self.clients = []
        self.response = FetchResult(url="https://example.test/final", status=200, body=b"<html>body</html>",
                                    headers={"content-type": "text/html; charset=utf-8"})
        owner = self

        class FakeHttp:
            def __init__(self):
                self.closed = False
                owner.clients.append(self)

            async def fetch_text(self, url, **kwargs):
                owner.requests.append((url, kwargs, threading.get_ident()))
                return owner.response

            async def close(self):
                self.closed = True

        self.http_type = FakeHttp
        for patcher in (patch("app.services.article_worker.HttpClient", FakeHttp),
                        patch("app.services.article_worker.extract_article", return_value=FULL_TEXT)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_worker(self, item_id=None):
        worker = ArticleWorker(self.item_id if item_id is None else item_id)
        self.addCleanup(worker.wait, 5000)
        self.addCleanup(worker.cancel)
        worker.start()
        self.assertTrue(worker.wait(5000))
        self.assertTrue(all(client.closed for client in self.clients))
        return worker

    def test_saves_full_text_preserves_summary_and_caches_after_reopen(self):
        worker = self.run_worker()
        self.assertTrue(worker.changed)
        item = repo.get_item(self.item_id)
        self.assertEqual(item["summary"], "<p>RSS announcement</p>")
        self.assertEqual(item["full_text"], FULL_TEXT)
        self.assertEqual(item["full_text_state"], 2)
        self.assertEqual(self.requests[0][1],
                         {"max_bytes": 1024 * 1024, "timeout": 15, "headers": {}})
        self.assertNotEqual(self.requests[0][2], threading.get_ident())
        self.database.close()
        self.assertFalse(self.run_worker().changed)
        self.assertEqual(len(self.requests), 1)

    def test_decryption_failure_leaves_full_text_retryable_without_http(self):
        with patch.object(repo, "get_source_options", return_value={
                "username": "user", "password": None, "credential_error": True}):
            self.assertTrue(self.run_worker().changed)
        self.assertEqual(self.requests, [])
        item = repo.get_item(self.item_id)
        self.assertEqual(item["full_text_state"], 0)
        self.assertIsNone(item["full_text"])

    def test_saving_repaired_credentials_resets_only_source_failures(self):
        self.database.write(lambda conn: conn.execute(
            "UPDATE items SET full_text_state=3 WHERE id=?", (self.item_id,)))
        cached_id = insert_new_items(self.source_id, [{"guid": "cached", "title": "Cached",
            "url": "https://example.test/cached", "full_text": FULL_TEXT}])[0]["id"]
        other_id = repo.add_source("rss", "https://example.test/other")
        other_item = insert_new_items(other_id, [{"guid": "other", "title": "Other"}])[0]["id"]
        self.database.write(lambda conn: conn.executemany(
            "UPDATE items SET full_text_state=? WHERE id=?",
            [(2, cached_id), (3, other_item)]))
        repo.reset_full_text_failures(self.source_id)
        self.assertEqual(repo.get_item(self.item_id)["full_text_state"], 0)
        self.assertEqual(repo.get_item(cached_id)["full_text_state"], 2)
        self.assertEqual(repo.get_item(other_item)["full_text_state"], 3)
        self.assertTrue(self.run_worker().changed)
        self.assertEqual(repo.get_item(self.item_id)["full_text_state"], 2)

    def test_embedded_rss_content_is_cached_without_any_request(self):
        item_id = insert_new_items(self.source_id, [{"guid": "rss-full", "title": "RSS full",
            "url": "https://example.test/full", "summary": FULL_TEXT, "full_text": FULL_TEXT}])[0]["id"]
        self.assertFalse(self.run_worker(item_id).changed)
        self.assertEqual(self.requests, [])
        self.assertEqual(repo.get_item(item_id)["full_text_state"], 2)

    def test_youtube_source_kind_never_fetches_watch_page_or_marks_full_text_failed(self):
        feed_url = "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22
        repo.update_source(self.source_id, url=feed_url)
        self.database.write(lambda conn: conn.execute(
            "UPDATE sources SET kind='youtube' WHERE id=?", (self.source_id,)))
        self.database.write(lambda conn: conn.execute(
            "UPDATE items SET url=? WHERE id=?", ("https://www.youtube.com/watch?v=M7lc1UVf-VE", self.item_id)))
        before = repo.get_item(self.item_id)
        self.assertFalse(self.run_worker().changed)
        self.assertEqual(self.requests, [])
        self.assertEqual(repo.get_item(self.item_id), before)

    def test_failed_request_is_cached_and_preserves_read_and_notified_state(self):
        repo.mark_items_read([self.item_id])
        self.database.write(lambda conn: conn.execute("UPDATE items SET notified=1 WHERE id=?", (self.item_id,)))
        self.response = FetchResult(url="https://example.test/article", error="timeout")
        self.assertTrue(self.run_worker().changed)
        self.database.close()
        self.assertFalse(self.run_worker().changed)
        self.assertEqual(len(self.requests), 1)
        item = repo.get_item(self.item_id)
        self.assertEqual(item["summary"], "<p>RSS announcement</p>")
        self.assertIsNone(item["full_text"])
        self.assertEqual((item["full_text_state"], item["is_read"], item["notified"]), (3, 1, 1))

    def test_non_html_or_shorter_content_does_not_replace_summary(self):
        for guid, content_type in (("pdf", "application/pdf"), ("short", "text/html")):
            item_id = insert_new_items(self.source_id, [{"guid": guid,
                "url": "https://example.test/" + guid, "summary": "An existing long announcement"}])[0]["id"]
            self.response.headers = {"content-type": content_type}
            with patch("app.services.article_worker.extract_article", return_value="<p>Short</p>"):
                self.run_worker(item_id)
            self.assertEqual(repo.get_item(item_id)["full_text_state"], 3)
            self.assertIsNone(repo.get_item(item_id)["full_text"])

    def test_full_text_recomputes_favorite_words_without_repeat_notification(self):
        repo.replace_favorite_words([{"word": "koala", "scope": "all", "source_ids": [],
                                     "case_sensitive": False, "whole_word": True}], [])
        self.database.write(lambda conn: conn.execute("UPDATE items SET notified=1 WHERE id=?", (self.item_id,)))
        repo.mark_items_read([self.item_id])
        self.assertEqual(repo.get_item(self.item_id)["favorite_hit"], 0)
        self.run_worker()
        item = repo.get_item(self.item_id)
        self.assertEqual((item["favorite_hit"], item["is_read"], item["notified"]), (1, 1, 1))
        self.assertEqual(repo.claim_items_for_notification({self.item_id}), [])

    def test_deleted_or_changed_article_discards_result(self):
        self.assertFalse(repo.update_full_text(self.item_id, "https://example.test/changed", FULL_TEXT, 2))
        repo.delete_sources([self.source_id])
        self.assertFalse(self.run_worker().changed)
        self.assertEqual(self.requests, [])
        self.assertFalse(repo.update_full_text(self.item_id, "https://example.test/article", FULL_TEXT, 2))

    def test_cancel_during_http_closes_session_and_leaves_request_retryable(self):
        started = threading.Event()
        owner = self

        class SlowHttp(self.http_type):
            async def fetch_text(self, url, **kwargs):
                owner.requests.append((url, kwargs, threading.get_ident()))
                started.set()
                await asyncio.sleep(100)

        worker = ArticleWorker(self.item_id)
        self.addCleanup(worker.wait, 5000)
        self.addCleanup(worker.cancel)
        with patch("app.services.article_worker.HttpClient", SlowHttp):
            worker.start()
            self.assertTrue(started.wait(5))
            worker.cancel()
            worker.cancel()
            self.assertTrue(worker.wait(5000))
        self.assertTrue(worker.cancelled)
        self.assertFalse(worker.changed)
        self.assertTrue(self.clients[0].closed)
        self.assertEqual(repo.get_item(self.item_id)["full_text_state"], 0)
        self.assertTrue(self.run_worker().changed)

    def test_stale_fetching_state_is_recovered_without_resetting_other_data(self):
        self.database.write(lambda conn: conn.execute("UPDATE items SET full_text_state=1 WHERE id=?", (self.item_id,)))
        self.assertTrue(self.run_worker().changed)
        self.assertEqual(repo.get_item(self.item_id)["full_text_state"], 2)

    def test_cancel_before_start_never_reads_article_or_fetches(self):
        worker = ArticleWorker(self.item_id)
        worker.cancel()
        with patch.object(repo, "get_item") as get_item:
            worker.start()
            self.assertTrue(worker.wait(5000))
            get_item.assert_not_called()
        self.assertEqual(self.requests, [])
        self.assertEqual(repo.get_item(self.item_id)["full_text_state"], 0)


if __name__ == "__main__":
    unittest.main()
