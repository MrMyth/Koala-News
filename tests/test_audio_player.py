import asyncio
import os
import socket
import tempfile
import threading
import time
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from aiohttp import web
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QThread, Qt, QUrl, Slot
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QApplication

from app.core.i18n import tr
from app.parsers.platforms import _parts
from app.services.http_client import (
    MAX_MEDIA_BYTES, DownloadResult, HttpClient, _PublicResolver,
)
from app.services.media_worker import MediaDownloadWorker
from app.ui.audio_player import AudioPlayerWidget, safe_media_url

MEDIA_URL = "https://cdn.example.test/episode.mp3"
ITEM = {"id": 42, "title": "Episode", "enclosure_url": MEDIA_URL}


def _online_settings():
    settings = Mock()
    settings.get.side_effect = lambda key, default=None: default
    return settings


@asynccontextmanager
async def _local_server(handler):
    app = web.Application()
    app.router.add_get("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    finally:
        await runner.cleanup()


class _ChunkContent:
    def __init__(self, chunks):
        self.chunks = chunks

    def iter_chunked(self, _size):
        async def iterate():
            async for chunk in self.chunks:
                yield chunk
        return iterate()


class PlatformUrlParsingTests(unittest.TestCase):
    def test_safe_media_url_preserves_syntax_validation(self):
        self.assertEqual(safe_media_url(MEDIA_URL), QUrl(MEDIA_URL))
        # Address policy is deliberately applied later by HttpClient.
        self.assertTrue(safe_media_url("http://127.0.0.1:8000/audio").isValid())
        for value in (
            "file:///private.mp3", "javascript:bad()", "https:///missing",
            "https://user:pass@cdn.example.test/a.mp3",
            "https://@cdn.example.test/a.mp3",
            "https://cdn.example.test:99999/a.mp3",
            "https://cdn.example.test:bad/a.mp3",
            "https://[::1/a.mp3", "https://cdn.example.test/a b.mp3",
            "https://cdn.example.test/a\n.mp3",
        ):
            with self.subTest(value=value):
                self.assertIsNone(safe_media_url(value))

    def test_platform_parts_catches_lazy_url_property_errors(self):
        self.assertIsNotNone(_parts("https://example.test/feed"))
        for value in (
            "https://example.test:99999/feed",
            "https://example.test:not-a-port/feed",
            "https://[::1/feed",
        ):
            with self.subTest(value=value):
                self.assertIsNone(_parts(value))


class HttpClientDownloadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch("app.services.http_client.SETTINGS", _online_settings())
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_downloads_through_manual_relative_redirects_to_local_file(self):
        hits = []

        async def handler(request):
            hits.append(request.path)
            if request.path == "/start":
                raise web.HTTPFound(location="episode.mp3")
            return web.Response(body=b"ID3secure media", content_type="audio/mpeg")

        with tempfile.TemporaryDirectory() as directory:
            async with _local_server(handler) as base:
                http = HttpClient(allow_private_hosts=True)
                self.addAsyncCleanup(http.close)
                with patch("app.services.http_client.tempfile.tempdir", directory):
                    result = await http.download_to_temp(base + "/start")
                self.assertTrue(result.ok, result.error)
                self.assertEqual(result.url, base + "/episode.mp3")
                self.assertEqual(result.size, 15)
                self.assertEqual(result.path.suffix, ".mp3")
                self.assertEqual(result.path.read_bytes(), b"ID3secure media")
                result.path.unlink()
        self.assertEqual(hits, ["/start", "/episode.mp3"])

    async def test_offline_private_and_invalid_targets_never_open_a_session(self):
        cases = []
        offline = _online_settings()
        offline.get.side_effect = lambda key, default=None: (
            True if key == "offline_mode" else default)
        cases.append((HttpClient(allow_private_hosts=True), MEDIA_URL, offline, "offline mode"))
        cases.append((HttpClient(allow_private_hosts=False),
                      "http://127.0.0.1/private.mp3", _online_settings(),
                      "blocked or invalid URL"))
        cases.append((HttpClient(allow_private_hosts=False),
                      "file:///private.mp3", _online_settings(),
                      "blocked or invalid URL"))
        for http, url, settings, error in cases:
            with self.subTest(url=url, error=error), \
                    patch("app.services.http_client.SETTINGS", settings), \
                    patch.object(http, "session", new_callable=AsyncMock) as session:
                result = await http.download_to_temp(url)
                self.assertEqual(result.error, error)
                self.assertIsNone(result.path)
                session.assert_not_awaited()
            await http.close()

    async def test_redirect_to_private_address_is_validated_before_second_get(self):
        calls = []

        @asynccontextmanager
        async def get(url, **_kwargs):
            calls.append(url)
            yield SimpleNamespace(
                status=302, url=url,
                headers={"Location": "http://127.0.0.1/private.mp3"},
            )

        http = HttpClient(allow_private_hosts=False)
        self.addAsyncCleanup(http.close)
        with patch.object(http, "_url_allowed", new_callable=AsyncMock,
                          side_effect=[True, False]) as allowed, \
                patch.object(http, "session", new_callable=AsyncMock,
                             return_value=SimpleNamespace(get=get)):
            result = await http.download_to_temp("https://public.example.test/start")
        self.assertEqual(result.error, "blocked or invalid URL")
        self.assertEqual(allowed.await_count, 2)
        self.assertEqual(calls, ["https://public.example.test/start"])
        self.assertIsNone(result.path)

    async def test_redirect_count_is_bounded_without_creating_a_file(self):
        calls = []

        @asynccontextmanager
        async def get(url, **_kwargs):
            calls.append(url)
            yield SimpleNamespace(status=307, url=url, headers={"Location": "/loop"})

        http = HttpClient(allow_private_hosts=True)
        self.addAsyncCleanup(http.close)
        with patch.object(http, "_url_allowed", new_callable=AsyncMock,
                          return_value=True), \
                patch.object(http, "session", new_callable=AsyncMock,
                             return_value=SimpleNamespace(get=get)), \
                patch("app.services.http_client.tempfile.NamedTemporaryFile") as temporary:
            result = await http.download_to_temp("https://public.example.test/loop")
        self.assertEqual(result.error, "too many redirects")
        self.assertEqual(len(calls), 6)
        temporary.assert_not_called()

    async def test_connection_time_resolver_still_blocks_dns_rebinding(self):
        resolved = []

        class FakeResolver:
            async def resolve(self, host, port=0, family=socket.AF_INET):
                resolved.append(host)
                return [{"hostname": host, "host": "127.0.0.1", "port": port,
                         "family": family, "proto": socket.SOCK_STREAM, "flags": 0}]

            async def close(self):
                pass

        http = HttpClient(resolver=_PublicResolver(FakeResolver()),
                          allow_private_hosts=False)
        self.addAsyncCleanup(http.close)
        with patch.object(http, "_url_allowed", new_callable=AsyncMock, return_value=True):
            result = await http.download_to_temp("http://rebind.example.test/audio.mp3",
                                                 timeout=1)
        self.assertIsNone(result.path)
        self.assertTrue(result.error)
        self.assertEqual(resolved, ["rebind.example.test"])

    async def test_streamed_size_overflow_removes_partial_file(self):
        async def handler(request):
            response = web.StreamResponse(headers={"Content-Type": "audio/mpeg"})
            await response.prepare(request)
            await response.write(b"123456")
            await response.write_eof()
            return response

        with tempfile.TemporaryDirectory() as directory:
            async with _local_server(handler) as base:
                http = HttpClient(allow_private_hosts=True)
                self.addAsyncCleanup(http.close)
                with patch("app.services.http_client.tempfile.tempdir", directory):
                    result = await http.download_to_temp(base + "/large.mp3", max_bytes=5)
                self.assertEqual(result.error, "response too large")
                self.assertIsNone(result.path)
                self.assertEqual(list(Path(directory).iterdir()), [])

    async def test_cancellation_removes_partial_file(self):
        started = asyncio.Event()

        async def chunks():
            yield b"partial"
            started.set()
            await asyncio.Event().wait()

        @asynccontextmanager
        async def get(url, **_kwargs):
            yield SimpleNamespace(
                status=200, url=url, headers={"Content-Type": "audio/mpeg"},
                content=_ChunkContent(chunks()),
            )

        http = HttpClient(allow_private_hosts=True)
        self.addAsyncCleanup(http.close)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(http, "_url_allowed", new_callable=AsyncMock,
                             return_value=True), \
                patch.object(http, "session", new_callable=AsyncMock,
                             return_value=SimpleNamespace(get=get)), \
                patch("app.services.http_client.tempfile.tempdir", directory):
            task = asyncio.create_task(http.download_to_temp(MEDIA_URL))
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(list(Path(directory).iterdir()), [])

    async def test_cancellation_during_response_cleanup_removes_completed_file(self):
        async def chunks():
            yield b"complete media"

        @asynccontextmanager
        async def get(url, **_kwargs):
            try:
                yield SimpleNamespace(
                    status=200, url=url, headers={"Content-Type": "audio/mpeg"},
                    content=_ChunkContent(chunks()),
                )
            finally:
                raise asyncio.CancelledError

        http = HttpClient(allow_private_hosts=True)
        self.addAsyncCleanup(http.close)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(http, "_url_allowed", new_callable=AsyncMock,
                             return_value=True), \
                patch.object(http, "session", new_callable=AsyncMock,
                             return_value=SimpleNamespace(get=get)), \
                patch("app.services.http_client.tempfile.tempdir", directory):
            with self.assertRaises(asyncio.CancelledError):
                await http.download_to_temp(MEDIA_URL)
            self.assertEqual(list(Path(directory).iterdir()), [])

    async def test_playlist_payloads_are_rejected_and_removed(self):
        payloads = (
            b"#EXTM3U\nhttps://cdn.example.test/segment.mp3\n",
            b"https://cdn.example.test/segment.mp3\n",
            b"<?xml " + b"<!--" + b"x" * 5000 + b"--><MPD/>",
        )
        for payload in payloads:
            async def handler(request):
                # Deliberately mislabeled: content sniffing must still stop a
                # local Qt player from following remote manifest entries.
                return web.Response(body=payload, content_type="audio/mpeg")

            with self.subTest(payload=payload[:20]), tempfile.TemporaryDirectory() as directory:
                async with _local_server(handler) as base:
                    http = HttpClient(allow_private_hosts=True)
                    self.addAsyncCleanup(http.close)
                    with patch("app.services.http_client.tempfile.tempdir", directory):
                        result = await http.download_to_temp(base + "/episode.mp3")
                    self.assertEqual(result.error, "playlist media is not supported")
                    self.assertIsNone(result.path)
                    self.assertEqual(list(Path(directory).iterdir()), [])

    async def test_media_byte_ceiling_cannot_be_raised_by_caller(self):
        async def handler(request):
            return web.Response(body=b"123456", content_type="audio/mpeg")

        with patch("app.services.http_client.MAX_MEDIA_BYTES", 5):
            async with _local_server(handler) as base:
                http = HttpClient(allow_private_hosts=True)
                self.addAsyncCleanup(http.close)
                result = await http.download_to_temp(base + "/large.mp3",
                                                     max_bytes=MAX_MEDIA_BYTES)
        self.assertEqual(result.error, "response too large")
        self.assertIsNone(result.path)


class AudioPlayerWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    @classmethod
    def tearDownClass(cls):
        cls.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.source_patcher = patch.object(QMediaPlayer, "setSource")
        self.set_source = self.source_patcher.start()
        self.addCleanup(self.source_patcher.stop)
        self.play_patcher = patch.object(QMediaPlayer, "play")
        self.play = self.play_patcher.start()
        self.addCleanup(self.play_patcher.stop)
        self.stop_patcher = patch.object(QMediaPlayer, "stop")
        self.stop = self.stop_patcher.start()
        self.addCleanup(self.stop_patcher.stop)

    def player(self):
        player = AudioPlayerWidget(ITEM)
        self.addCleanup(player.close_player)
        return player

    def media_file(self):
        path = Path(self.directory.name) / "episode.mp3"
        path.write_bytes(b"ID3local media")
        return path

    def test_construction_does_not_load_or_play_remote_media(self):
        with patch("app.ui.audio_player.MediaDownloadWorker") as worker_class:
            player = self.player()
        self.assertEqual(player.objectName(), "podcastPlayerWidget")
        self.assertTrue(player.play_button.isEnabled())
        self.assertIsNone(player._worker)
        self.set_source.assert_not_called()
        self.play.assert_not_called()
        worker_class.assert_not_called()

    def test_offline_play_is_blocked_with_localized_status_and_no_worker(self):
        settings = _online_settings()
        settings.get.side_effect = lambda key, default=None: (
            True if key == "offline_mode" else default)
        with patch("app.ui.audio_player.SETTINGS", settings), \
                patch("app.ui.audio_player.MediaDownloadWorker") as worker_class:
            player = self.player()
            player.play_button.click()
        self.assertEqual(player.status.text(), tr("set_offline_mode"))
        self.assertTrue(player.play_button.isEnabled())
        worker_class.assert_not_called()
        self.set_source.assert_not_called()
        self.play.assert_not_called()

    def test_play_starts_one_worker_and_defers_qt_source_until_download(self):
        worker = MagicMock()
        with patch("app.ui.audio_player.MediaDownloadWorker", return_value=worker) as worker_class:
            player = self.player()
            player.play_button.click()
            player.play_button.click()
        worker_class.assert_called_once_with(MEDIA_URL)
        worker.start.assert_called_once_with()
        self.assertFalse(player.play_button.isEnabled())
        self.set_source.assert_not_called()
        self.play.assert_not_called()

    def test_offline_polling_stops_when_playback_is_paused_or_idle(self):
        player = self.player()
        self.assertFalse(player._offline_timer.isActive())
        player._offline_timer.start()
        with patch.object(QMediaPlayer, "isPlaying", return_value=False):
            player._update_play_button()
        self.assertFalse(player._offline_timer.isActive())
        self.assertEqual(player.play_button.text(), tr("podcast_play"))
        player._offline_timer.start()
        with patch.object(QMediaPlayer, "isPlaying", return_value=True):
            player._update_play_button()
        self.assertTrue(player._offline_timer.isActive())
        self.assertEqual(player.play_button.text(), tr("btn_pause"))
        with patch.object(QMediaPlayer, "isPlaying", return_value=False):
            player._update_play_button()
        self.assertFalse(player._offline_timer.isActive())

    def test_downloaded_file_is_the_only_qt_source_and_is_reused(self):
        path = self.media_file()
        worker = MagicMock()
        worker.take_path.return_value = path
        with patch("app.ui.audio_player.MediaDownloadWorker", return_value=worker) as worker_class:
            player = self.player()
            player.play_button.click()
            player._media_loaded(str(path))
            self.set_source.assert_called_once_with(QUrl.fromLocalFile(str(path)))
            self.play.assert_called_once_with()
            self.assertEqual(player._media_path, path)
            worker.take_path.assert_called_once_with()

            with patch.object(player, "sender", return_value=worker):
                player._download_finished()
            self.play.reset_mock()
            with patch.object(QMediaPlayer, "isPlaying", return_value=False):
                player.play_button.click()
            self.play.assert_called_once_with()
            self.assertEqual(worker_class.call_count, 1)
            self.assertEqual(self.set_source.call_count, 1)

    def test_offline_toggle_after_download_blocks_playback_and_removes_file(self):
        path = self.media_file()
        worker = MagicMock()
        worker.take_path.return_value = path
        settings = _online_settings()
        with patch("app.ui.audio_player.SETTINGS", settings), \
                patch("app.ui.audio_player.MediaDownloadWorker", return_value=worker):
            player = self.player()
            player.play_button.click()
            settings.get.side_effect = lambda key, default=None: (
                True if key == "offline_mode" else default)
            player._media_loaded(str(path))
        self.assertEqual(player.status.text(), tr("set_offline_mode"))
        self.assertFalse(path.exists())
        self.set_source.assert_not_called()
        self.play.assert_not_called()
        worker.cancel.assert_called_once_with()

    def test_offline_toggle_during_local_playback_unloads_and_cleans_file(self):
        path = self.media_file()
        worker = MagicMock()
        worker.take_path.return_value = path
        settings = _online_settings()
        with patch("app.ui.audio_player.SETTINGS", settings), \
                patch("app.ui.audio_player.MediaDownloadWorker", return_value=worker):
            player = self.player()
            player.play_button.click()
            player._media_loaded(str(path))
            settings.get.side_effect = lambda key, default=None: (
                True if key == "offline_mode" else default)
            player._enforce_offline()
        self.assertEqual(player.status.text(), tr("set_offline_mode"))
        self.assertFalse(path.exists())
        self.assertEqual(self.set_source.call_args.args[0], QUrl())

    def test_close_cancels_download_and_cleans_adopted_temp_file(self):
        worker = MagicMock()
        with patch("app.ui.audio_player.MediaDownloadWorker", return_value=worker):
            player = self.player()
            player.play_button.click()
            player.close_player()
            worker.cancel.assert_called_once_with()
            self.assertTrue(player._disposed)

        path = self.media_file()
        worker = MagicMock()
        worker.take_path.return_value = path
        with patch("app.ui.audio_player.MediaDownloadWorker", return_value=worker):
            player = self.player()
            player.play_button.click()
            player._media_loaded(str(path))
            player.close_player()
        self.assertFalse(path.exists())
        self.assertEqual(self.set_source.call_args.args[0], QUrl())

    def test_playback_error_unloads_and_removes_temp_file(self):
        path = self.media_file()
        worker = MagicMock()
        worker.take_path.return_value = path
        with patch("app.ui.audio_player.MediaDownloadWorker", return_value=worker):
            player = self.player()
            player.play_button.click()
            player._media_loaded(str(path))
            player._player.errorOccurred.emit(QMediaPlayer.Error.FormatError, "bad media")
        self.assertFalse(path.exists())
        self.assertEqual(player.status.text(), tr("err_request_failed"))
        self.assertEqual(self.set_source.call_args.args[0], QUrl())

    def test_download_errors_are_localized_and_do_not_expose_transport_details(self):
        player = self.player()
        player._download_failed("offline mode")
        self.assertEqual(player.status.text(), tr("set_offline_mode"))
        player._download_failed("blocked or invalid URL")
        self.assertEqual(player.status.text(), tr("add_source_invalid_url"))
        player._download_failed("https://user:secret@example.test failed")
        self.assertEqual(player.status.text(), tr("err_request_failed"))
        self.assertNotIn("secret", player.status.text())

    def test_open_original_uses_shared_browser_settings_and_remote_enclosure_url(self):
        player = self.player()
        settings = _online_settings()
        settings.get.side_effect = lambda key, default=None: (
            r"C:\Program Files\Koala Browser\browser.exe" if key == "browser" else default)
        with patch("app.ui.viewer.SETTINGS", settings), \
                patch("app.ui.viewer.subprocess.Popen") as popen, \
                patch("app.ui.viewer.QDesktopServices.openUrl") as open_url:
            player.open_button.click()
        popen.assert_called_once_with(
            [r"C:\Program Files\Koala Browser\browser.exe", MEDIA_URL])
        open_url.assert_not_called()
        self.set_source.assert_not_called()
        self.play.assert_not_called()

    def test_open_original_uses_system_browser_when_configured(self):
        player = self.player()
        with patch("app.ui.viewer.SETTINGS", _online_settings()), \
                patch("app.ui.viewer.QDesktopServices.openUrl") as open_url:
            player.open_button.click()
        open_url.assert_called_once_with(QUrl(MEDIA_URL))
        self.set_source.assert_not_called()
        self.play.assert_not_called()


class MediaDownloadWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def media_file(self):
        path = Path(self.directory.name) / "episode.mp3"
        path.write_bytes(b"ID3local media")
        return path

    def fake_http(self, result):
        http = MagicMock()
        http.download_to_temp = AsyncMock(return_value=result)
        http.close = AsyncMock()
        return http

    def test_success_hands_file_to_receiver_without_deleting_it(self):
        path = self.media_file()
        http = self.fake_http(DownloadResult(url=MEDIA_URL, path=path, status=200,
                                             size=path.stat().st_size))
        claimed = []
        worker = MediaDownloadWorker(MEDIA_URL)
        worker.loaded.connect(lambda _value: claimed.append(worker.take_path()))
        with patch("app.services.media_worker.HttpClient", return_value=http):
            worker.run()
        self.assertEqual(claimed, [path])
        self.assertTrue(path.exists())
        self.assertIsNone(worker._temp_path)
        http.download_to_temp.assert_awaited_once()
        http.close.assert_awaited_once()

    def test_queued_qthread_success_hands_file_to_ui_receiver_once(self):
        path = self.media_file()
        http = self.fake_http(DownloadResult(url=MEDIA_URL, path=path, status=200,
                                             size=path.stat().st_size))
        worker = MediaDownloadWorker(MEDIA_URL)

        class Receiver(QObject):
            def __init__(self):
                super().__init__()
                self.values = []
                self.paths = []
                self.threads = []
                self.running_on_entry = []

            @Slot(str)
            def accept(self, value):
                self.values.append(value)
                self.threads.append(QThread.currentThread())
                self.running_on_entry.append(worker.isRunning())
                self.paths.append(worker.take_path())

        receiver = Receiver()
        worker.loaded.connect(receiver.accept, Qt.ConnectionType.QueuedConnection)

        def cleanup_worker():
            if worker.isRunning():
                worker.cancel()
                worker.wait(2000)
            receiver.deleteLater()
            self.app.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        self.addCleanup(cleanup_worker)
        with patch("app.services.media_worker.HttpClient", return_value=http), \
                patch.object(worker, "take_path", wraps=worker.take_path) as take_path:
            worker.start()
            deadline = time.monotonic() + 3
            while worker.isRunning() and time.monotonic() < deadline:
                self.app.processEvents()
                worker.wait(10)
            self.assertTrue(worker.wait(1000), "media worker did not finish")

        self.assertEqual(receiver.values, [str(path)])
        self.assertEqual(receiver.paths, [path])
        self.assertEqual(receiver.running_on_entry, [True])
        self.assertIs(receiver.threads[0], self.app.thread())
        take_path.assert_called_once_with()
        self.assertIsNone(worker._temp_path)
        self.assertEqual(path.read_bytes(), b"ID3local media")
        http.download_to_temp.assert_awaited_once()
        http.close.assert_awaited_once()

    def test_unclaimed_success_file_is_removed(self):
        path = self.media_file()
        http = self.fake_http(DownloadResult(url=MEDIA_URL, path=path, status=200,
                                             size=path.stat().st_size))
        worker = MediaDownloadWorker(MEDIA_URL)
        with patch("app.services.media_worker.HttpClient", return_value=http), \
                patch("app.services.media_worker._HANDOFF_TIMEOUT", 0):
            worker.run()
        self.assertFalse(path.exists())
        self.assertIsNone(worker._temp_path)

    def test_cancel_during_handoff_removes_unclaimed_file(self):
        path = self.media_file()
        http = self.fake_http(DownloadResult(url=MEDIA_URL, path=path, status=200,
                                             size=path.stat().st_size))
        worker = MediaDownloadWorker(MEDIA_URL)
        worker.loaded.connect(lambda _value: worker.cancel())
        with patch("app.services.media_worker.HttpClient", return_value=http):
            worker.run()
        self.assertFalse(path.exists())

    def test_failure_emits_reason_and_never_leaves_a_temp_path(self):
        http = self.fake_http(DownloadResult(url=MEDIA_URL, error="offline mode"))
        errors = []
        worker = MediaDownloadWorker(MEDIA_URL)
        worker.failed.connect(errors.append)
        with patch("app.services.media_worker.HttpClient", return_value=http):
            worker.run()
        self.assertEqual(errors, ["offline mode"])
        self.assertIsNone(worker._temp_path)
        http.close.assert_awaited_once()

    def test_cancel_before_run_does_not_construct_http_client(self):
        worker = MediaDownloadWorker(MEDIA_URL)
        worker.cancel()
        with patch("app.services.media_worker.HttpClient") as http_class:
            worker.run()
        http_class.assert_not_called()

    def test_real_qthread_cancellation_closes_http_client(self):
        started = threading.Event()

        async def slow_download(*_args, **_kwargs):
            started.set()
            await asyncio.Event().wait()

        http = MagicMock()
        http.download_to_temp = AsyncMock(side_effect=slow_download)
        http.close = AsyncMock()
        worker = MediaDownloadWorker(MEDIA_URL)

        def cleanup_worker():
            if worker.isRunning():
                worker.cancel()
                worker.wait(2000)
            self.app.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        self.addCleanup(cleanup_worker)
        with patch("app.services.media_worker.HttpClient", return_value=http):
            worker.start()
            self.assertTrue(started.wait(2))
            worker.cancel()
            self.assertTrue(worker.wait(2000))
        http.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
