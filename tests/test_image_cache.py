import asyncio
import base64
import hashlib
import logging
import os
import struct
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from app.core import logger
from app.services import image_cache
from app.services.http_client import FetchResult, HttpClient
from app.services.image_cache import (DISPLAY_IMAGE_SIDE, MAX_IMAGE_BYTES,
                                      MAX_IMAGE_PIXELS, MAX_IMAGE_SIDE,
                                      ImageCache, safe_image_url)
from tests import raster_bytes


URL = "https://example.test/image.png?token=private"


def png_dimensions(body, width, height):
    data = struct.pack(">II", width, height) + body[24:29]
    return body[:16] + data + struct.pack(">I", zlib.crc32(b"IHDR" + data)) + body[33:]


class ImageCacheTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "images"
        self.cache = ImageCache(self.root)
        self.body = raster_bytes()
        self.http = AsyncMock()
        self.http.fetch_text.return_value = FetchResult(
            url=URL, status=200, body=self.body, headers={"content-type": "image/png"})
        silent = logging.Logger("image_cache_test")
        silent.addHandler(logging.NullHandler())
        for patcher in (patch.object(logger, "_log", silent),
                        patch("aiohttp.ClientSession", side_effect=AssertionError("Real HTTP prohibited"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def cache_path(self, url=URL):
        return self.root / (hashlib.sha256(url.encode()).hexdigest() + ".png")

    def symlink(self, link, target, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("Symlinks unavailable: " + type(exc).__name__)

    async def test_constants_and_url_validation_match_http_client(self):
        self.assertEqual((MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS, MAX_IMAGE_SIDE, DISPLAY_IMAGE_SIDE),
                         (2 * 1024 * 1024, 8_000_000, 8192, 1280))
        valid = (URL, "HTTP://example.test/x", "http://example.test:1/x",
                 "https://example.test:65535/x", "https://[::1]:443/image",
                 "https://example.test/a%20b", "https://example.test/коала")
        invalid = ("", "file:///secret.png", "data:image/png;base64,abc", "qrc:/icon.png",
                   "javascript:bad()", "/tmp/a.png", "C:/private.png", "//example.test/x",
                   "https://", "https://user:secret@example.test/x", "https://@example.test/x",
                   "http://example.test:0/x", "http://example.test:-1/x",
                   "http://example.test:65536/x", "http://example.test:abc/x",
                   "https://[bad/x", "https://example.test/a b", "https://example.test/\timg",
                   "\nhttps://example.test/x", "https://example.test/\x00x",
                   "https://example.test/\x1fx", "https://example.test/\x7fx",
                   "https://example.test/\u00a0x")
        http = HttpClient()
        self.addAsyncCleanup(http.close)
        for expected, urls in ((True, valid), (False, invalid)):
            for url in urls:
                with self.subTest(url=url), patch.object(http, "fetch", new_callable=AsyncMock) as fetch:
                    fetch.return_value = FetchResult(url=url, status=200)
                    self.assertEqual(safe_image_url(url), expected)
                    await http.fetch_text(url)
                    self.assertEqual(bool(fetch.await_count), expected)
        self.assertFalse(safe_image_url(None))

    def test_cached_path_uses_the_alias_without_touching_disk(self):
        self.assertEqual(self.cache.cached_path(URL), self.cache_path())
        self.assertFalse(self.root.exists())
        self.assertIsNone(self.cache.cached_path(None))

    async def test_channel_avatar_alias_cache_survives_url_rotation(self):
        alias = "https://www.youtube.com/feeds/videos.xml?channel_id=UCabcdefghijklmnopqrstuvwx"
        old_avatar = "https://yt3.ggpht.com/old/s88-c-k-c0x00ffffff-no-rj"
        new_avatar = "https://yt3.googleusercontent.com/new/s88-c-k-c0x00ffffff-no-rj"
        self.http.fetch_text.return_value = FetchResult(
            url=old_avatar, status=200, body=self.body, headers={"content-type": "image/png"})
        first = await self.cache.load_aliased(self.http, alias, old_avatar)
        self.assertIsNotNone(first)
        self.assertTrue(self.cache_path(alias).is_file())
        self.assertIsNotNone(await self.cache.read_alias(alias))
        self.assertEqual(self.http.fetch_text.await_count, 1)
        # The real avatar URL rotates; the feed alias still hits the disk cache.
        self.http.fetch_text.return_value = FetchResult(url=new_avatar, status=500)
        second = await self.cache.load_aliased(self.http, alias, new_avatar)
        self.assertIsNotNone(second)
        self.assertEqual(self.http.fetch_text.await_count, 1)

    async def test_unsafe_urls_never_touch_cache_or_network_even_with_cached_png(self):
        self.root.mkdir()
        for url in ("file:///secret.png", "https://user:secret@example.test/x", "https://example.test/a\n"):
            self.cache_path(url).write_bytes(self.body)
            with patch.object(self.cache, "_read", side_effect=AssertionError("Unsafe cache read")):
                self.assertIsNone(await self.cache.load(self.http, url))
        self.http.fetch_text.assert_not_awaited()

    async def test_store_falls_back_to_rename_when_hardlinks_unavailable(self):
        # FAT32/exFAT have no hard links; the image must still be cached.
        def no_hard_links(*args, **kwargs):
            raise OSError("no hard links on this filesystem")

        with patch("app.services.image_cache.os.link", side_effect=no_hard_links):
            image = await self.cache.load(self.http, URL)
        self.assertIsInstance(image, QImage)
        self.assertTrue(self.cache_path().is_file())
        # No temporary files may be left behind by the rename fallback.
        self.assertEqual([p.name for p in self.root.iterdir()], [self.cache_path().name])

    async def test_good_raster_cache_hit_and_new_instance_avoid_all_http(self):
        self.assertFalse(self.root.exists())
        image = await self.cache.load(self.http, URL)
        self.assertIsInstance(image, QImage)
        self.assertEqual((image.width(), image.height()), (32, 16))
        self.http.fetch_text.assert_awaited_once_with(URL, max_bytes=MAX_IMAGE_BYTES, timeout=10)
        self.assertEqual([p.name for p in self.root.iterdir()], [self.cache_path().name])
        self.assertTrue(self.cache_path().read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        self.http.fetch_text.reset_mock()
        for cache in (self.cache, ImageCache(self.root)):
            hit = await cache.load(self.http, URL)
            self.assertEqual(hit.pixelColor(0, 0), QColor("red"))
        self.http.fetch_text.assert_not_awaited()

    async def test_download_and_cache_file_io_and_decode_are_off_event_loop_thread(self):
        ids = []
        original_read = self.cache._read
        original_decode = self.cache._decode_and_store

        def read(name):
            ids.append(threading.get_ident())
            return original_read(name)

        def decode(name, body):
            ids.append(threading.get_ident())
            return original_decode(name, body)

        with patch.object(self.cache, "_read", side_effect=read), \
             patch.object(self.cache, "_decode_and_store", side_effect=decode):
            await self.cache.load(self.http, URL)
            await self.cache.load(self.http, URL)
        self.assertEqual(len(ids), 3)
        self.assertTrue(all(ident != threading.get_ident() for ident in ids))

    async def test_mime_absent_or_image_accepted_but_svg_and_html_rejected(self):
        for index, mime in enumerate((None, "image/png", "IMAGE/JPEG; extra=1", "image/x-icon")):
            self.http.fetch_text.return_value.headers = {} if mime is None else {"Content-Type": mime}
            self.assertIsInstance(await self.cache.load(self.http, URL + str(index)), QImage)
        for mime in ("text/html", "application/octet-stream", "image/svg+xml", "IMAGE/SVG; charset=utf-8"):
            self.http.fetch_text.return_value.headers = {"content-type": mime}
            self.assertIsNone(await self.cache.load(self.http, URL + mime))

    async def test_actual_svg_html_malformed_and_unsupported_content_rejected(self):
        bodies = (b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
                  b'<image href="file:///private.png"/></svg>',
                  b'<html><img src="https://example.test/private"></html>',
                  b"not an image", b"", self.body[:33], b"%PDF-1.7", b"<script>alert(1)</script>")
        self.http.fetch_text.return_value.headers = {}
        for index, body in enumerate(bodies):
            with self.subTest(index=index):
                self.http.fetch_text.return_value.body = body
                self.assertIsNone(await self.cache.load(self.http, URL + str(index)))
        self.assertFalse(self.root.exists())

    async def test_http_errors_and_oversized_download_never_decode(self):
        for response in (FetchResult(url=URL, status=404, body=self.body),
                         FetchResult(url=URL, error="private failure"),
                         FetchResult(url=URL, status=200, body=b"x" * (MAX_IMAGE_BYTES + 1))):
            self.http.fetch_text.return_value = response
            with patch.object(image_cache, "_decode", side_effect=AssertionError("Invalid decode")):
                self.assertIsNone(await self.cache.load(self.http, URL))
        self.assertFalse(self.root.exists())

    async def test_metadata_limits_reject_before_reader_read(self):
        for width, height in ((0, 16), (16, 0), (8193, 1), (1, 8193), (4000, 2001)):
            self.http.fetch_text.return_value.body = png_dimensions(self.body, width, height)
            with self.subTest(size=(width, height)), \
                 patch.object(QImageReaderProxy, "unexpected_read", side_effect=AssertionError("Decode before bounds")):
                original = image_cache.QImageReader
                with patch.object(image_cache, "QImageReader", side_effect=lambda buffer: QImageReaderProxy(original(buffer))):
                    self.assertIsNone(await self.cache.load(self.http, URL))
        self.assertFalse(self.root.exists())

    async def test_large_valid_image_scales_preserving_aspect_and_normalizes_jpeg_to_png(self):
        self.http.fetch_text.return_value.body = raster_bytes(2000, 1000, "JPEG")
        self.http.fetch_text.return_value.headers = {"content-type": "image/jpeg"}
        image = await self.cache.load(self.http, URL)
        self.assertEqual((image.width(), image.height()), (1280, 640))
        cached = self.cache_path().read_bytes()
        self.assertLessEqual(len(cached), 5 * 1024 * 1024)
        self.assertTrue(cached.startswith(b"\x89PNG"))
        self.assertEqual(QImage.fromData(cached).size(), image.size())

    async def test_bmp_and_gif_are_raster_not_html(self):
        gif = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
        for index, body in enumerate((raster_bytes(image_format="BMP"), gif)):
            self.http.fetch_text.return_value.body = body
            self.http.fetch_text.return_value.headers = {}
            image = await self.cache.load(self.http, URL + str(index))
            self.assertIsInstance(image, QImage)
            self.assertTrue(self.cache_path(URL + str(index)).read_bytes().startswith(b"\x89PNG"))

    async def test_ico_and_webp_normalize_to_png_and_other_qt_rasters_are_rejected(self):
        for image_format in ("ICO", "WEBP"):
            self.http.fetch_text.return_value.body = raster_bytes(image_format=image_format)
            self.http.fetch_text.return_value.headers = {}
            url = URL + image_format
            self.assertIsInstance(await self.cache.load(self.http, url), QImage)
            self.assertTrue(self.cache_path(url).read_bytes().startswith(b"\x89PNG"))
        self.http.fetch_text.return_value.body = raster_bytes(image_format="PPM")
        self.assertIsNone(await self.cache.load(self.http, URL + "unsupported"))

    async def test_animated_gif_only_decodes_and_caches_first_frame(self):
        header = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff"
        descriptor = b"\x2c\x00\x00\x00\x00\x01\x00\x01\x00\x00"
        black_frame = descriptor + b"\x02\x02\x44\x01\x00"
        white_frame = descriptor + b"\x02\x02\x4c\x01\x00"
        self.http.fetch_text.return_value.body = header + black_frame + white_frame + b"\x3b"
        self.http.fetch_text.return_value.headers = {"content-type": "image/gif"}
        image = await self.cache.load(self.http, URL)
        self.assertEqual(image.pixelColor(0, 0), QColor("black"))
        cached = QImage.fromData(self.cache_path().read_bytes())
        self.assertEqual(cached.pixelColor(0, 0), QColor("black"))

    async def test_oversized_normalized_png_is_not_written_but_image_is_returned(self):
        def oversized_save(buffer, image_format):
            self.assertEqual(image_format, "PNG")
            buffer.write(b"x" * (5 * 1024 * 1024 + 1))
            return True

        with patch.object(QImage, "save", side_effect=oversized_save):
            self.assertIsInstance(await self.cache.load(self.http, URL), QImage)
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_cache_load_cancellation_propagates_and_never_stores(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def slow_fetch(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        self.http.fetch_text.side_effect = slow_fetch
        task = asyncio.create_task(self.cache.load(self.http, URL))
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(cancelled.is_set())
        self.assertFalse(self.root.exists())

    async def test_invalid_cached_raster_is_revalidated_and_existing_data_preserved(self):
        self.root.mkdir()
        for body in (b"user data", raster_bytes(image_format="JPEG"), raster_bytes(1281, 1),
                     png_dimensions(self.body, 8193, 1), b"x" * (5 * 1024 * 1024 + 1)):
            self.cache_path().write_bytes(body)
            self.http.fetch_text.reset_mock()
            image = await self.cache.load(self.http, URL)
            self.assertIsInstance(image, QImage)
            self.http.fetch_text.assert_awaited_once()
            self.assertEqual(self.cache_path().read_bytes(), body)

    async def test_cache_file_read_is_bounded(self):
        self.root.mkdir()
        self.cache_path().write_bytes(b"x" * (5 * 1024 * 1024 + 1))
        with patch("app.services.image_cache.os.open", side_effect=AssertionError("Oversized cache opened")):
            # Avoid attempting storage: an invalid HTTP response is sufficient here.
            self.http.fetch_text.return_value.status = 404
            self.assertIsNone(await self.cache.load(self.http, URL))

    async def test_invalid_root_nonregular_target_and_unwritable_cache_fall_back(self):
        self.root.write_bytes(b"root user data")
        self.assertIsInstance(await self.cache.load(self.http, URL), QImage)
        self.assertEqual(self.root.read_bytes(), b"root user data")
        other = self.base / "other"
        target = other / self.cache_path().name
        target.mkdir(parents=True)
        sentinel = target / "user.txt"
        sentinel.write_bytes(b"preserve")
        self.assertIsInstance(await ImageCache(other).load(self.http, URL), QImage)
        self.assertEqual(sentinel.read_bytes(), b"preserve")
        unavailable = self.base / "unavailable"
        with patch("app.services.image_cache.tempfile.NamedTemporaryFile", side_effect=PermissionError):
            self.assertIsInstance(await ImageCache(unavailable).load(self.http, URL), QImage)
        self.assertEqual(list(unavailable.iterdir()), [])

    async def test_atomic_publication_does_not_replace_concurrently_created_data(self):
        original_link = os.link

        def race(source, target, **kwargs):
            Path(target).write_bytes(b"concurrent user data")
            return original_link(source, target, **kwargs)

        with patch("app.services.image_cache.os.link", side_effect=race):
            self.assertIsInstance(await self.cache.load(self.http, URL), QImage)
        self.assertEqual(self.cache_path().read_bytes(), b"concurrent user data")
        self.assertEqual(list(self.root.iterdir()), [self.cache_path()])

    async def test_failed_atomic_publication_cleans_only_its_temporary_file(self):
        # No hard links AND no rename fallback: nothing may be published.
        with patch("app.services.image_cache.os.link", side_effect=PermissionError), \
                patch("app.services.image_cache.os.rename", side_effect=PermissionError):
            self.assertIsInstance(await self.cache.load(self.http, URL), QImage)
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_symlink_target_is_neither_read_nor_replaced(self):
        self.root.mkdir()
        outside = self.base / "outside.png"
        blue = raster_bytes(color="blue")
        outside.write_bytes(blue)
        self.symlink(self.cache_path(), outside)
        image = await self.cache.load(self.http, URL)
        self.assertEqual(image.pixelColor(0, 0), QColor("red"))
        self.http.fetch_text.assert_awaited_once()
        self.assertTrue(self.cache_path().is_symlink())
        self.assertEqual(outside.read_bytes(), blue)

    async def test_symlink_root_is_not_followed(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / self.cache_path().name).write_bytes(raster_bytes(color="blue"))
        self.symlink(self.root, outside, directory=True)
        before = {p.name: p.read_bytes() for p in outside.iterdir()}
        image = await self.cache.load(self.http, URL)
        self.assertEqual(image.pixelColor(0, 0), QColor("red"))
        self.http.fetch_text.assert_awaited_once()
        self.assertEqual({p.name: p.read_bytes() for p in outside.iterdir()}, before)

    async def test_symlink_ancestor_cannot_escape_directory(self):
        outside = self.base / "outside"
        outside.mkdir()
        ancestor = self.base / "linked-parent"
        self.symlink(ancestor, outside, directory=True)
        cache = ImageCache(ancestor / "images")
        self.assertIsInstance(await cache.load(self.http, URL), QImage)
        self.assertEqual(list(outside.iterdir()), [])

    async def test_http_redirect_validation_is_reused_without_real_requests(self):
        http = HttpClient()
        self.addAsyncCleanup(http.close)
        for location in ("file:///private.png", "https://user:secret@example.test/x",
                         "http://example.test:0/x", "https://example.test/x\x7f"):
            with patch.object(http, "fetch", new_callable=AsyncMock) as fetch:
                fetch.return_value = FetchResult(url=URL, status=302, headers={"location": location})
                self.assertIsNone(await self.cache.load(http, URL))
                self.assertEqual(fetch.await_count, 1)
                self.assertEqual(fetch.call_args.kwargs,
                                 {"max_bytes": MAX_IMAGE_BYTES, "timeout": 10, "follow_redirects": False})


class QImageReaderProxy:
    """Keep real metadata sniffing, and fail if forbidden decode is attempted."""
    def __init__(self, reader):
        self.reader = reader

    def __getattr__(self, name):
        return getattr(self.reader, name)

    def read(self):
        return self.unexpected_read()

    def unexpected_read(self):
        raise AssertionError("Unexpected decode")


if __name__ == "__main__":
    unittest.main()
