import os
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QUrl, Qt
from PySide6.QtTest import QTest
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings, QWebEngineUrlRequestInfo
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication

from app.core import APP_ID, paths
from app.core.i18n import tr
from app.ui.video_player import VideoPlayerWidget, _PlayerRequests, player_request_allowed


RESOURCE = QWebEngineUrlRequestInfo.ResourceType
ITEM = {"id": 42, "title": "Video title", "source_kind": "youtube",
        "source_url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22,
        "url": "https://www.youtube.com/watch?v=M7lc1UVf-VE", "summary": "RSS description"}
EMBED = QUrl("https://www.youtube.com/embed/M7lc1UVf-VE?autoplay=0&playsinline=1&rel=0")


class PlayerRequestTests(unittest.TestCase):
    def test_main_frame_only_accepts_exact_generated_embed(self):
        self.assertTrue(player_request_allowed(EMBED, RESOURCE.ResourceTypeMainFrame, EMBED))
        for value in ("https://www.youtube.com/", "https://www.youtube.com/signin",
                      "https://www.youtube.com/embed/dQw4w9WgXcQ",
                      "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ", EMBED.toString() + "&evil=1",
                      "file:///private.html", "data:text/html,<script>bad()</script>", "about:blank"):
            with self.subTest(value=value):
                self.assertFalse(player_request_allowed(QUrl(value), RESOURCE.ResourceTypeMainFrame, EMBED))

    def test_media_cdn_and_player_resources_use_https_exact_domain_boundaries(self):
        for value in ("https://www.youtube.com/youtubei/v1/player", "https://www.youtube-nocookie.com/embed/M7lc1UVf-VE",
                      "https://rr1.sn-test.googlevideo.com/videoplayback", "https://i.ytimg.com/vi/M7lc1UVf-VE/default.jpg",
                      "https://www.gstatic.com/script.js", "https://jnn-pa.googleapis.com/api",
                      "https://googleads.g.doubleclick.net/pagead", "https://pagead2.googlesyndication.com/pagead"):
            with self.subTest(value=value):
                self.assertTrue(player_request_allowed(QUrl(value), RESOURCE.ResourceTypeXhr, EMBED))
        for value in ("http://www.youtube.com/script", "https://www.youtube.com:8443/x",
                      "https://user:secret@www.youtube.com/x", "https://@www.youtube.com/x",
                      "https://www.youtube.com.evil.test/script", "https://notgooglevideo.com/video",
                      "https://googlevideo.com.evil.test/video", "https://accounts.google.com/ServiceLogin",
                      "https://127.0.0.1/private", "file:///private", "qrc:/private", "ftp://i.ytimg.com/img"):
            with self.subTest(value=value):
                self.assertFalse(player_request_allowed(QUrl(value), RESOURCE.ResourceTypeScript, EMBED))

    def test_media_blobs_and_image_data_are_not_navigation_or_executable_resources(self):
        blob = QUrl("blob:https://www.youtube.com/1234")
        self.assertTrue(player_request_allowed(blob, RESOURCE.ResourceTypeMedia, EMBED))
        for kind in (RESOURCE.ResourceTypeScript, RESOURCE.ResourceTypeMainFrame, RESOURCE.ResourceTypeSubFrame):
            self.assertFalse(player_request_allowed(blob, kind, EMBED))
            self.assertFalse(player_request_allowed(QUrl("data:text/html,bad"), kind, EMBED))
        self.assertTrue(player_request_allowed(QUrl("data:image/png,AAA"), RESOURCE.ResourceTypeImage, EMBED))
        for value in ("blob:http://www.youtube.com/1234", "blob:https://www.youtube.com:8443/1234",
                      "blob:https://www.youtube-nocookie.com/1234",
                      "blob:https://evil.test/1234", "blob:file:///private"):
            self.assertFalse(player_request_allowed(QUrl(value), RESOURCE.ResourceTypeMedia, EMBED))

    def test_service_workers_websockets_and_signin_frames_are_rejected(self):
        for kind in (RESOURCE.ResourceTypeServiceWorker, RESOURCE.ResourceTypeWebSocket):
            self.assertFalse(player_request_allowed(QUrl("https://www.youtube.com/x"), kind, EMBED))
        self.assertFalse(player_request_allowed(QUrl("https://www.youtube.com/signin"),
                                               RESOURCE.ResourceTypeSubFrame, EMBED))
        self.assertTrue(player_request_allowed(EMBED, RESOURCE.ResourceTypeSubFrame, EMBED))

    def test_interceptor_blocks_unsafe_requests_and_sets_application_referer(self):
        interceptor = _PlayerRequests(EMBED)
        info = MagicMock()
        info.requestUrl.return_value = EMBED
        info.resourceType.return_value = RESOURCE.ResourceTypeMainFrame
        interceptor.interceptRequest(info)
        info.block.assert_called_once_with(False)
        info.setHttpHeader.assert_called_once_with(b"Referer", f"https://{APP_ID.lower()}/".encode("ascii"))
        info.reset_mock()
        info.requestUrl.return_value = QUrl("file:///private")
        interceptor.interceptRequest(info)
        info.block.assert_called_once_with(True)
        info.setHttpHeader.assert_not_called()


class VideoPlayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        patcher = patch.object(QWebEngineView, "load")
        self.load = patcher.start()
        self.addCleanup(patcher.stop)

    def dispose(self, dialog):
        dialog.close_player()
        dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def dialog(self):
        dialog = VideoPlayerWidget(ITEM)
        self.addCleanup(self.dispose, dialog)
        return dialog

    def test_invalid_item_cannot_construct_a_player(self):
        for changes in ({"source_kind": "rss"}, {"source_kind": None},
                        {"url": "file:///private"}, {"url": "https://www.youtube.com/watch?v=bad"}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    VideoPlayerWidget(dict(ITEM, **changes))
        self.load.assert_not_called()

    def test_profile_cache_path_is_configured_from_portable_paths(self):
        with patch.object(QWebEngineProfile, "setCachePath") as setter:
            self.dialog()
        setter.assert_called_once_with(str(paths.WEBENGINE_CACHE))

    def test_profile_is_ephemeral_and_sensitive_features_are_disabled(self):
        dialog = self.dialog()
        self.assertTrue(dialog._profile.isOffTheRecord())
        self.assertEqual(dialog._profile.httpCacheType(), QWebEngineProfile.HttpCacheType.MemoryHttpCache)
        self.assertEqual(dialog._profile.persistentCookiesPolicy(), QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
        self.assertEqual(dialog._profile.persistentPermissionsPolicy(), QWebEngineProfile.PersistentPermissionsPolicy.AskEveryTime)
        self.assertIsNot(dialog._profile, QWebEngineProfile.defaultProfile())
        attributes = dialog._page.settings()
        for name in ("JavascriptCanOpenWindows", "JavascriptCanAccessClipboard", "JavascriptCanPaste",
                     "LocalContentCanAccessFileUrls", "LocalContentCanAccessRemoteUrls", "PluginsEnabled",
                     "FullScreenSupportEnabled", "ScreenCaptureEnabled", "AllowRunningInsecureContent",
                     "AllowWindowActivationFromJavaScript", "HyperlinkAuditingEnabled", "PdfViewerEnabled",
                     "NavigateOnDropEnabled", "DnsPrefetchEnabled"):
            with self.subTest(attribute=name):
                self.assertFalse(attributes.testAttribute(getattr(QWebEngineSettings.WebAttribute, name)))
        self.assertTrue(attributes.testAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture))
        self.assertTrue(attributes.testAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled))
        self.assertEqual(dialog.view.contextMenuPolicy(), Qt.ContextMenuPolicy.NoContextMenu)
        self.load.assert_not_called()

    def test_hint_is_moved_to_info_button_and_status_starts_hidden(self):
        dialog = self.dialog()
        hint = tr("youtube_player_hint")
        self.assertEqual(dialog.info_button.toolTip(), hint)
        self.assertFalse(dialog.status.isVisible())
        self.assertEqual(dialog.status.text(), "")
        with patch("app.ui.video_player.QMessageBox.information") as information:
            QTest.mouseClick(dialog.info_button, Qt.MouseButton.LeftButton)
        information.assert_called_once_with(dialog, tr("tab_youtube"), hint)

    def test_only_showing_the_player_loads_the_embed_once_with_referer(self):
        dialog = self.dialog()
        self.load.assert_not_called()
        dialog.show()
        self.app.processEvents()
        self.load.assert_called_once()
        request = self.load.call_args.args[0]
        self.assertEqual(request.url(), EMBED)
        self.assertEqual(bytes(request.header(b"Referer")), f"https://{APP_ID.lower()}/".encode("ascii"))
        self.assertTrue(dialog._timeout.isActive())
        dialog.hide()
        dialog.show()
        self.assertEqual(self.load.call_count, 1)
        dialog.view.loadFinished.emit(True)
        self.assertFalse(dialog._timeout.isActive())
        self.assertEqual(dialog.status.text(), "")
        self.assertFalse(dialog.status.isVisible())

    def test_navigation_popups_file_selection_and_downloads_are_denied(self):
        dialog = self.dialog()
        page = dialog._page
        kind = QWebEnginePage.NavigationType.NavigationTypeLinkClicked
        self.assertTrue(page.acceptNavigationRequest(EMBED, kind, True))
        for value in ("file:///private", "https://www.youtube.com/signin", "https://evil.test/"):
            self.assertFalse(page.acceptNavigationRequest(QUrl(value), kind, True))
        self.assertIsNone(page.createWindow(QWebEnginePage.WebWindowType.WebBrowserTab))
        self.assertEqual(page.chooseFiles(QWebEnginePage.FileSelectionMode.FileSelectOpen,
                                         ["private"], ["text/plain"]), [])
        download = MagicMock()
        slot = None
        with patch.object(QWebEngineProfile, "downloadRequested") as signal:
            other = self.dialog()
            slot = signal.connect.call_args.args[0]
        slot(download)
        download.cancel.assert_called_once()

    def test_failed_load_and_timeout_preserve_original_button(self):
        dialog = self.dialog()
        dialog.show()
        dialog.view.loadFinished.emit(False)
        self.assertEqual(dialog.status.text(), tr("youtube_player_failed"))
        self.assertTrue(dialog.status.isVisible())
        self.assertTrue(dialog.open_button.isEnabled())
        self.assertFalse(dialog._timeout.isActive())
        with patch.object(dialog.view, "stop") as stop:
            dialog._load_timeout()
            stop.assert_called_once()
        self.assertEqual(dialog.status.text(), tr("youtube_player_failed"))
        with patch("app.ui.viewer.QDesktopServices.openUrl") as open_url:
            QTest.mouseClick(dialog.open_button, Qt.MouseButton.LeftButton)
            open_url.assert_called_once_with(QUrl(ITEM["url"]))

    def test_renderer_failure_handler_stops_timeout_and_preserves_original_button(self):
        dialog = self.dialog()
        dialog.show()
        self.assertTrue(dialog._timeout.isActive())
        dialog._load_failed()
        self.assertFalse(dialog._timeout.isActive())
        self.assertEqual(dialog.status.text(), tr("youtube_player_failed"))
        self.assertTrue(dialog.status.isVisible())
        self.assertTrue(dialog.open_button.isEnabled())

    def test_close_stops_load_and_disposes_page_then_profile(self):
        dialog = VideoPlayerWidget(ITEM)
        self.addCleanup(lambda: QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete))
        page_destroyed, profile_destroyed = [], []
        dialog._page.destroyed.connect(lambda: page_destroyed.append(True))
        dialog._profile.destroyed.connect(lambda: profile_destroyed.append(True))
        dialog.show()
        with patch.object(dialog.view, "stop") as stop:
            QTest.mouseClick(dialog.close_button, Qt.MouseButton.LeftButton)
            self.assertTrue(dialog._disposed)
            self.assertFalse(dialog._timeout.isActive())
            stop.assert_called_once()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(page_destroyed, [True])
        self.assertEqual(profile_destroyed, [True])


if __name__ == "__main__":
    unittest.main()
