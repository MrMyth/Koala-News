import asyncio
import logging
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from app.core import logger, paths
from app.services.http_client import FetchResult
from app.services.image_cache import MAX_IMAGE_BYTES
from app.services.image_worker import ImageWorker
from tests import raster_bytes


class ImageWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "images"
        self.body = raster_bytes()
        self.clients = []
        self.requests = []
        self.active = 0
        self.peak = 0
        self.cancelled_requests = 0
        self.block = False
        self.all_started = threading.Event()
        self.emitted = []
        self.finished = []
        self.response_for = lambda url: FetchResult(
            url=url, status=200, body=self.body, headers={"content-type": "image/png"})
        owner = self

        class FakeHttp:
            def __init__(self):
                self.closed = False
                self.gate = asyncio.Event()
                owner.clients.append(self)

            async def fetch_text(self, url, **kwargs):
                owner.requests.append((url, kwargs, threading.get_ident()))
                owner.active += 1
                owner.peak = max(owner.peak, owner.active)
                if owner.active == 3:
                    owner.all_started.set()
                    self.gate.set()
                try:
                    if owner.block:
                        await asyncio.Event().wait()
                    # Synchronize consumers without timing guesses.
                    if len(owner.expected_urls) >= 3:
                        await self.gate.wait()
                    return owner.response_for(url)
                except asyncio.CancelledError:
                    owner.cancelled_requests += 1
                    raise
                finally:
                    owner.active -= 1

            async def close(self):
                self.closed = True

        self.expected_urls = []
        silent = logging.Logger("image_worker_test")
        silent.addHandler(logging.NullHandler())
        for patcher in (patch.object(logger, "_log", silent),
                        patch("app.services.image_worker.HttpClient", FakeHttp),
                        patch("aiohttp.ClientSession", side_effect=AssertionError("Real HTTP prohibited"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def worker(self, urls, **kwargs):
        self.expected_urls = list(dict.fromkeys(urls))[:64]
        worker = ImageWorker(urls, directory=kwargs.pop("directory", self.root), **kwargs)
        self.addCleanup(worker.wait, 5000)
        self.addCleanup(worker.cancel)
        worker.loaded.connect(lambda url, image: self.emitted.append((url, image)),
                              Qt.ConnectionType.DirectConnection)
        worker.finished.connect(lambda: self.finished.append(True), Qt.ConnectionType.DirectConnection)
        return worker

    def finish(self, worker):
        self.assertTrue(worker.wait(5000), "Worker did not finish")
        self.app.processEvents()
        self.assertTrue(all(client.closed for client in self.clients))
        self.assertIsNone(worker._loop)
        self.assertIsNone(worker._task)
        self.assertEqual(self.active, 0)

    def test_dedupe_stable_order_max64_and_concurrency3_shared_client(self):
        unique = ["https://example.test/" + str(index) for index in range(80)]
        urls = [unique[0], unique[0], unique[1], unique[0]] + unique[2:]
        worker = self.worker(urls)
        urls.clear()
        self.assertEqual(worker.urls, unique[:64])
        worker.start()
        self.finish(worker)
        self.assertEqual(len(self.clients), 1)
        self.assertEqual(self.peak, 3)
        self.assertEqual(len(self.requests), 64)
        self.assertEqual({r[0] for r in self.requests}, set(unique[:64]))
        self.assertTrue(all(r[1] == {"max_bytes": MAX_IMAGE_BYTES, "timeout": 10} for r in self.requests))
        self.assertTrue(all(r[2] != threading.get_ident() for r in self.requests))
        self.assertEqual(set(worker.images), set(unique[:64]))
        self.assertEqual(len(self.emitted), 64)
        self.assertTrue(all(isinstance(image, QImage) and not image.isNull() for _, image in self.emitted))
        self.assertEqual(self.finished, [True])

    def test_only_qimage_success_emitted_bad_image_does_not_stop_other_urls(self):
        urls = ["https://example.test/" + suffix for suffix in ("good", "html", "broken", "exception", "other")]

        def respond(url):
            if url.endswith("exception"):
                raise OSError("secret URL must not be logged")
            if url.endswith("html"):
                return FetchResult(url=url, status=200, body=b"<html>bad</html>",
                                   headers={"content-type": "text/html"})
            if url.endswith("broken"):
                return FetchResult(url=url, status=200, body=b"broken", headers={"content-type": "image/png"})
            return FetchResult(url=url, status=200, body=self.body)

        self.response_for = respond
        worker = self.worker(urls)
        worker.start()
        self.finish(worker)
        self.assertEqual(set(worker.images), {urls[0], urls[-1]})
        self.assertEqual({url for url, _ in self.emitted}, set(worker.images))
        self.assertEqual(len(self.requests), 5)
        self.assertEqual(self.finished, [True])

    def test_icon_worker_keeps_only_small_images_in_results_and_signals(self):
        self.body = raster_bytes(1200, 600)
        worker = self.worker(["https://example.test/favicon.ico"], icon=True)
        worker.start()
        self.finish(worker)
        image = next(iter(worker.images.values()))
        self.assertEqual((image.width(), image.height()), (64, 32))
        self.assertEqual(self.emitted[0][1].size(), image.size())
        self.assertTrue(self.root.is_dir())

    def test_runtime_default_directory_is_captured_at_init(self):
        chosen = self.root
        with patch.object(paths, "IMAGES_CACHE", chosen):
            worker = ImageWorker(["https://example.test/default"])
        self.addCleanup(worker.wait, 5000)
        self.addCleanup(worker.cancel)
        self.expected_urls = worker.urls
        with patch.object(paths, "IMAGES_CACHE", self.root.parent / "wrong"):
            worker.start()
            self.finish(worker)
        self.assertEqual(worker.directory, chosen)
        self.assertTrue(chosen.is_dir())
        self.assertFalse((self.root.parent / "wrong").exists())

    def test_prestart_cancel_does_not_construct_cache_mkdir_or_request(self):
        worker = self.worker(["https://example.test/prestart"])
        worker.cancel()
        worker.cancel()
        with patch("app.services.image_worker.ImageCache", side_effect=AssertionError("Prestart cache created")):
            worker.start()
            self.finish(worker)
        self.assertTrue(worker.cancelled)
        self.assertFalse(self.root.exists())
        self.assertEqual(self.requests, [])
        self.assertEqual(worker.images, {})
        self.assertEqual(self.emitted, [])
        self.assertEqual(self.finished, [True])

    def test_cancel_during_http_closes_shared_client_and_stops_pending_urls(self):
        self.block = True
        urls = ["https://example.test/" + str(index) for index in range(20)]
        worker = self.worker(urls)
        worker.start()
        self.assertTrue(self.all_started.wait(5))
        worker.cancel()
        worker.cancel()
        self.finish(worker)
        self.assertTrue(worker.cancelled)
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.cancelled_requests, 3)
        self.assertEqual(worker.images, {})
        self.assertEqual(self.emitted, [])
        self.assertFalse(self.root.exists())
        self.assertEqual(self.finished, [True])

    def test_cancel_from_direct_loaded_slot_is_safe_and_prevents_later_emissions(self):
        worker = self.worker(["https://example.test/" + str(index) for index in range(10)])
        worker.loaded.connect(lambda url, image: worker.cancel(), Qt.ConnectionType.DirectConnection)
        worker.start()
        self.finish(worker)
        self.assertTrue(worker.cancelled)
        self.assertEqual(len(self.emitted), 1)
        self.assertEqual(len(worker.images), 1)
        self.assertLessEqual(len(self.requests), 3)

    def test_new_worker_cache_reuse_does_not_fetch(self):
        url = "https://example.test/cache"
        first = self.worker([url])
        first.start()
        self.finish(first)
        self.requests.clear()
        second = self.worker([url])
        second.start()
        self.finish(second)
        self.assertEqual(self.requests, [])
        self.assertEqual(list(second.images), [url])
        self.assertEqual(len(self.clients), 2)

    def test_empty_and_unsafe_urls_never_create_cache_or_make_requests(self):
        for urls in ([], ["file:///private.png", "https://user:secret@example.test/img", "qrc:/img"]):
            worker = self.worker(urls)
            worker.start()
            self.finish(worker)
            self.assertEqual(worker.images, {})
        self.assertEqual(self.requests, [])
        self.assertFalse(self.root.exists())
        self.assertEqual(self.emitted, [])

    def test_unwritable_cache_still_emits_validated_images(self):
        self.root.write_bytes(b"user file")
        worker = self.worker(["https://example.test/good"])
        worker.start()
        self.finish(worker)
        self.assertEqual(len(self.emitted), 1)
        self.assertEqual(self.root.read_bytes(), b"user file")

    def test_unexpected_error_closes_client_and_logs_no_url_or_exception(self):
        worker = self.worker(["https://example.test/?token=private"])
        with patch("app.services.image_worker.ImageCache", side_effect=RuntimeError("secret")), \
             patch("app.services.image_worker.warning") as warning:
            worker.start()
            self.finish(worker)
        warning.assert_called_once_with("Image loading failed")
        self.assertEqual(self.emitted, [])
        self.assertEqual(self.finished, [True])

    def test_cancel_after_finish_is_idempotent_and_does_not_use_closed_loop(self):
        worker = self.worker(["https://example.test/done"])
        worker.start()
        self.finish(worker)
        worker.cancel()
        worker.cancel()
        self.assertTrue(worker.cancelled)
        self.assertEqual(len(self.emitted), 1)


if __name__ == "__main__":
    unittest.main()
