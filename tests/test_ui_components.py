import json
import os
import tempfile
import threading
import time
import unittest
import wave
from copy import deepcopy
from unittest.mock import patch

# Local test servers use loopback addresses; the production SSRF guard is
# exercised separately in test_http_client.py with an explicit override.
_private_http = patch.dict(os.environ, {"KOALA_ALLOW_PRIVATE_HTTP": "1"})


def setUpModule():
    _private_http.start()


def tearDownModule():
    _private_http.stop()


from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, call

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMimeData, QObject, QTime, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox,
                               QLabel, QMessageBox, QPushButton, QSpinBox)

from app.core import paths

# Import the singleton against a temporary path rather than the user's config.
with tempfile.TemporaryDirectory() as import_directory:
    with patch.object(paths, "SETTINGS_DIR", Path(import_directory)), \
         patch.object(paths, "CONFIG_PATH", Path(import_directory) / "config.json"):
        from app.core.i18n import EN, RU, tr
        from app.core.settings import DEFAULTS, Settings
        from app.ui.settings import SettingsDialog
from app.core.article_columns import (
    ARTICLE_COLUMN_COUNT, DEFAULT_ARTICLE_COLUMNS, TITLE_COLUMN,
)
from app.core.typography import FONT_ROLE_KEYS

from app.core.source_columns import DEFAULT_SOURCE_COLUMNS, NAME_COLUMN, SOURCE_COLUMN_COUNT
from app.parsers.platforms import Candidate, PLATFORMS
from app.ui.dialogs.add_source import AddSourceDialog
from app.ui.dialogs.rules import ArticleRulesDialog
from app.ui.dialogs.tags import _TagEditor
from app.ui.typography import TypographySettingsWidget
from app.ui.viewer import ArticleViewer, open_http_url


class _DropEvent:
    """Minimal QDropEvent stand-in for drag-and-drop unit tests."""

    def __init__(self, mime):
        self._mime = mime
        self.accepted = False
        self.ignored = False

    def mimeData(self):
        return self._mime

    def setDropAction(self, action):
        self.action = action

    def acceptProposedAction(self):
        self.accepted = True

    def ignore(self):
        self.ignored = True


DISCOVERY_FEED = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>Discovery feed</title>'
                  b'<item><guid>one</guid><title>One</title></item></channel></rss>')
DISCOVERY_HTML = (b'<html><head><link rel="alternate" type="application/rss+xml"'
                  b' href="/feed" title="Discovery feed"></head><body>page</body></html>')


class _IdleDiscoveryWorker(QObject):
    done = Signal(list)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, url, parent=None):
        super().__init__(parent)
        self.url = url
        self.cancelled = False

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True


class UIComponentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def settle(self, predicate, timeout=5):
        """Process events until a deferred dialog action completes or time runs out."""
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
        return predicate()

    def test_empty_translation_remains_empty_in_both_languages(self):
        for language in ("ru", "en"):
            with patch("app.core.i18n.SETTINGS.get", return_value=language):
                self.assertEqual(tr("col_icon"), "")

    def test_game_deal_settings_translations_exist_in_both_languages(self):
        keys = ("articles_column_type", "set_game_deals_import_mode",
                "set_game_deals_mode_recent", "set_game_deals_mode_new",
                "set_game_deals_mode_hint", "set_game_deals_all_stores",
                "set_game_deals_stores_hint", "set_game_deals_load_stores",
                "set_game_deals_stores_loading", "set_game_deals_stores_loaded",
                "set_game_deals_stores_error", "set_game_deals_store_unknown")
        for key in keys:
            with self.subTest(key=key):
                self.assertIn(key, RU)
                self.assertIn(key, EN)
                self.assertTrue(RU[key])
                self.assertTrue(EN[key])

    def test_notification_grouping_translations_exist_in_both_languages(self):
        keys = ("notify_article_grouping", "notify_game_deals_grouping",
                "notify_twitch_drops_grouping", "notify_grouping_hint",
                "notify_grouping_inherit", "notify_grouping_summary",
                "notify_grouping_individual", "notify_grouping_by_store",
                "ntf_game_deals_by_store")
        for key in keys:
            with self.subTest(key=key):
                self.assertIn(key, RU)
                self.assertIn(key, EN)
                self.assertTrue(RU[key])
                self.assertTrue(EN[key])

    def test_article_column_settings_translations_exist_in_both_languages(self):
        keys = ("tab_article_columns", "set_article_columns_hint",
                "set_article_title_required", "articles_column_title",
                "articles_column_type", "articles_column_source", "articles_column_date")
        for key in keys:
            with self.subTest(key=key):
                self.assertIn(key, RU)
                self.assertIn(key, EN)
                self.assertTrue(RU[key])
                self.assertTrue(EN[key])

    def test_article_search_and_digest_translations_exist_in_both_languages(self):
        keys = (
            "set_article_search", "set_daily_digest", "set_daily_digest_time",
            "article_search_title", "article_search_placeholder", "article_search_query",
            "article_search_all_types", "article_search_all_tags", "article_search_date_from",
            "article_search_date_to", "article_search_button", "article_search_results",
            "article_search_results_limited", "article_search_invalid_period",
            "daily_digest_title", "daily_digest_refresh", "daily_digest_summary",
            "daily_digest_group", "daily_digest_generated",
        )
        for key in keys:
            with self.subTest(key=key):
                self.assertIn(key, RU)
                self.assertIn(key, EN)
                self.assertTrue(RU[key])
                self.assertTrue(EN[key])

    def test_add_source_validates_urls_before_accepting(self):
        dialog = AddSourceDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        buttons = dialog.findChild(QDialogButtonBox)
        add = buttons.button(QDialogButtonBox.StandardButton.Ok)
        with patch.object(QMessageBox, "warning") as warning:
            for value in ("file:///secret", "not-a-url", "https://user:pass@example.test/",
                          "http://example.test:99999/feed"):
                dialog.url_input.setText(value)
                QTest.mouseClick(add, Qt.MouseButton.LeftButton)
                self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)
            self.assertEqual(warning.call_count, 4)

    def test_add_source_escape_during_discovery_cannot_defer_accept(self):
        dialog = AddSourceDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        dialog.url_input.setText("https://example.test/slow")
        worker = _IdleDiscoveryWorker(dialog.url_input.text(), dialog)
        with patch("app.ui.dialogs.add_source.DiscoveryWorker", return_value=worker):
            QTimer.singleShot(0, lambda: QTest.keyClick(dialog, Qt.Key.Key_Escape))
            dialog._accept_if_valid()
            self.assertTrue(dialog._reject_requested)
            self.assertTrue(worker.cancelled)
            self.assertEqual(dialog._pending_action, "reject")
            dialog._accept_if_valid()
            self.assertEqual(dialog._pending_action, "reject")
            worker.finished.emit()
            self.app.processEvents()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)

    def test_add_source_rechecks_url_changed_during_discovery(self):
        class CompletingWorker(_IdleDiscoveryWorker):
            def start(self):
                QTimer.singleShot(0, lambda: self.done.emit([
                    Candidate("rss", self.url, self.url)]))
                QTimer.singleShot(0, self.finished.emit)

        dialog = AddSourceDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        dialog.url_input.setText("https://example.test/first")
        workers = [_IdleDiscoveryWorker("https://example.test/first", dialog),
                   CompletingWorker("https://example.test/second", dialog)]
        with patch("app.ui.dialogs.add_source.DiscoveryWorker", side_effect=workers) as factory:
            dialog._start_check()
            first = dialog._worker
            dialog.url_input.setText("https://example.test/second")
            dialog._accept_if_valid()
            self.assertTrue(first.cancelled)
            self.assertEqual(dialog._pending_action, "accept_restart")
            self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)
            self.assertEqual(factory.call_count, 1)
            first.finished.emit()
            self.app.processEvents()
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(workers[1].url, "https://example.test/second")
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.selected_values(),
                         [("https://example.test/second", "https://example.test/second", None, "rss")])

    def test_symbolic_controls_have_accessible_names_and_tooltips(self):
        with patch("app.ui.tooltips.SETTINGS") as tooltip_settings:
            tooltip_settings.get.return_value = True
            tag_editor = _TagEditor(None)
            rules_dialog = ArticleRulesDialog([], [])
            typography = TypographySettingsWidget()
            for dialog in (tag_editor, rules_dialog, typography):
                self.addCleanup(dialog.close)
            cases = (
                (tag_editor.color_button, tr("palette_custom_title")),
                (rules_dialog.up_button, tr("rules_move_up")),
                (rules_dialog.down_button, tr("rules_move_down")),
                (typography.findChild(QPushButton, "fontColor_interface"),
                 f"{tr('font_role_interface')}: {tr('typography_column_color')}"),
            )
            for control, label in cases:
                with self.subTest(object_name=control.objectName()):
                    self.assertEqual(control.accessibleName(), label)
                    self.assertEqual(control.toolTip(), label)

    def test_add_source_dialog_offers_folders_and_returns_selection(self):
        dialog = AddSourceDialog(folders=[{"id": 3, "name": "News", "source_count": 2},
                                          {"id": 7, "name": "Games", "source_count": 0}])
        self.addCleanup(dialog.close)
        self.assertEqual(dialog.folder_combo.count(), 3)
        self.assertEqual(dialog.folder_combo.itemText(0), tr("add_source_no_folder"))
        self.assertIsNone(dialog.selected_values()[0][2])
        dialog.folder_combo.setCurrentIndex(dialog.folder_combo.findData(7))
        dialog.url_input.setText("https://example.test/feed")
        dialog.name_input.setText("Feed")
        self.assertEqual(dialog.selected_values(),
                         [("https://example.test/feed", "Feed", 7, "rss")])

    def _start_discovery_server(self):
        class DiscoveryHandler(BaseHTTPRequestHandler):
            # Keep-alive HTTP/1.1 avoids closing the loopback socket right
            # after the response, which can reset the client on Windows.
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                if self.path == "/feed":
                    body = DISCOVERY_FEED
                    content_type = "application/rss+xml"
                elif self.path == "/plain":
                    body = b"<html><body>no feeds here</body></html>"
                    content_type = "text/html"
                else:
                    body = DISCOVERY_HTML
                    content_type = "text/html"
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), DiscoveryHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        # LIFO: stop the serve_forever thread before closing its socket.
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def test_add_source_discovery_finds_link_candidate_and_returns_kind(self):
        server = self._start_discovery_server()
        dialog = AddSourceDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        page_url = f"http://127.0.0.1:{server.server_port}/page"
        dialog.url_input.setText(page_url)
        with patch.object(QMessageBox, "question") as question:
            dialog._accept_if_valid()
            self.assertTrue(self.settle(
                lambda: dialog.result() == QDialog.DialogCode.Accepted))
        question.assert_not_called()
        self.assertEqual(dialog.candidate_list.count(), 1)
        item = dialog.candidate_list.item(0)
        self.assertIn(tr("add_source_found", name="Discovery feed"), dialog.status_label.text())
        feed_url = f"http://127.0.0.1:{server.server_port}/feed"
        self.assertEqual(dialog.selected_values(), [(feed_url, "Discovery feed", None, "rss")])
        self.assertEqual(item.toolTip(), feed_url)

    def test_add_source_discovery_without_feeds_asks_before_adding_as_rss(self):
        server = self._start_discovery_server()
        dialog = AddSourceDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        dialog.url_input.setText(f"http://127.0.0.1:{server.server_port}/plain")
        dialog.name_input.setText("Just a page")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as question:
            dialog._accept_if_valid()
            self.assertTrue(self.settle(lambda: question.called))
            self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)
            question.assert_called_once()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            dialog._accept_if_valid()
            self.assertTrue(self.settle(
                lambda: dialog.result() == QDialog.DialogCode.Accepted))
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.selected_values(),
                         [(f"http://127.0.0.1:{server.server_port}/plain", "Just a page", None, "rss")])

    def test_add_source_does_not_special_case_unknown_platforms(self):
        dialog = AddSourceDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        dialog.url_input.setText("https://unknown.test/page")
        self.assertFalse(dialog.status_label.isVisible())
        self.assertEqual(dialog.status_label.text(), "")
        with patch.object(QMessageBox, "warning") as warning, \
             patch("app.ui.dialogs.add_source.DiscoveryWorker") as worker:
            dialog.check_button.click()
            warning.assert_not_called()
            worker.assert_called_once()
            self.assertEqual(worker.call_args.args[0], "https://unknown.test/page")
            dialog._worker_finished()

    def test_add_source_values_use_selected_candidate(self):
        dialog = AddSourceDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        dialog.url_input.setText("https://twitch.tv/shroud")
        dialog._show_candidates([Candidate("twitch", "https://twitch.tv/shroud", "shroud")])
        self.assertEqual(dialog.candidate_list.count(), 1)
        self.assertEqual(dialog.status_label.text(), tr("add_source_found", name="shroud"))
        self.assertEqual(dialog.selected_values(),
                         [("https://twitch.tv/shroud", "shroud", None, "twitch")])

    def test_add_source_explains_a_feed_with_no_entries(self):
        dialog = AddSourceDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        dialog._show_candidates([
            Candidate("rss", "https://example.test/empty", "Empty", (), True),
        ])
        self.assertIn(tr("add_source_feed_empty"), dialog.preview_label.text())

    def test_add_source_values_keep_telegram_kind(self):
        dialog = AddSourceDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        dialog._show_candidates([Candidate("telegram", "https://t.me/s/koala", "Koala")])
        self.assertEqual(dialog.selected_values(),
                         [("https://t.me/s/koala", "Koala", None, "telegram")])

    def test_add_source_drag_and_drop_accepts_a_link_and_starts_discovery(self):
        dialog = AddSourceDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        mime = QMimeData()
        mime.setUrls([QUrl("https://www.youtube.com/@Koala")])
        event = _DropEvent(mime)
        with patch("app.ui.dialogs.add_source.DiscoveryWorker") as worker:
            dialog.dragEnterEvent(event)
            self.assertTrue(event.accepted)
            dialog.dropEvent(event)
        self.assertEqual(dialog.url_input.text(), "https://www.youtube.com/@Koala")
        worker.assert_called_once()
        self.assertEqual(worker.call_args.args[0], "https://www.youtube.com/@Koala")
        # the mock never emits finished(), so clear the worker before close()
        dialog._worker_finished()

        text_only = QMimeData()
        text_only.setText("See https://example.test/feed.xml please")
        self.assertEqual(AddSourceDialog._dropped_url(text_only),
                         "https://example.test/feed.xml")
        bad = _DropEvent(QMimeData())
        dialog.dragEnterEvent(bad)
        self.assertTrue(bad.ignored)
        self.assertFalse(bad.accepted)

    def test_add_source_preview_lists_recent_titles(self):
        dialog = AddSourceDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        dialog._show_candidates([
            Candidate("rss", "https://example.test/feed", "Feed", ("First", "Second")),
        ])
        self.assertTrue(dialog.preview_label.isVisible())
        self.assertIn(tr("add_source_preview"), dialog.preview_label.text())
        self.assertIn("First", dialog.preview_label.text())
        self.assertIn("Second", dialog.preview_label.text())

    def test_add_source_selected_values_returns_every_checked_feed(self):
        dialog = AddSourceDialog()
        dialog.show()
        self.addCleanup(dialog.close)
        dialog._show_candidates([
            Candidate("rss", "https://example.test/one", "First"),
            Candidate("rss", "https://example.test/two", "Second"),
        ])
        dialog.candidate_list.item(0).setSelected(True)
        dialog.candidate_list.item(1).setSelected(True)
        self.assertEqual(dialog.selected_values(), [
            ("https://example.test/one", "First", None, "rss"),
            ("https://example.test/two", "Second", None, "rss"),
        ])
        self.assertIn(tr("add_source_selected", n=2), dialog.status_label.text())

    def test_youtube_article_does_not_show_a_stale_full_text_failure(self):
        viewer = ArticleViewer()
        self.addCleanup(viewer.close)
        viewer.show_article({"title": "Video", "summary": "RSS description", "full_text_state": 3,
                             "source_kind": "youtube",
                             "source_url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22})
        self.assertIn("RSS description", viewer.toPlainText())
        self.assertNotIn(tr("article_failed"), viewer.toPlainText())

    def test_viewer_rejects_local_resources_and_unsafe_links(self):
        viewer = ArticleViewer()
        viewer.show_article({"title": "<script>title</script>", "source_name": "Example",
                             "summary": '<p>Text<img src="file:///secret">'
                                        '<a href="javascript:bad()">bad</a></p>'})
        self.assertIn("<script>title</script>", viewer.toPlainText())
        self.assertNotIn("file:///secret", viewer.toHtml())
        self.assertNotIn("javascript:", viewer.toHtml())
        self.assertIsNone(viewer.loadResource(QTextDocument.ResourceType.ImageResource,
                                               QUrl("file:///secret")))
        with patch("app.ui.viewer.QDesktopServices.openUrl") as open_url:
            open_http_url(QUrl("file:///secret"))
            open_http_url(QUrl("javascript:bad()"))
            open_url.assert_not_called()
            open_http_url(QUrl("https://example.test/article"))
            open_url.assert_called_once()
        viewer.close()

    def test_viewer_omits_only_a_leading_full_text_heading_matching_the_title(self):
        viewer = ArticleViewer()
        self.addCleanup(viewer.close)
        full_text = '<div><h1>  Coastal <em>research</em> &amp; news </h1><p>Article body.</p></div>'
        entry = {"title": "Coastal research & news", "full_text": full_text}
        viewer.show_article(entry)
        self.assertEqual(viewer.toPlainText().count("Coastal research & news"), 1)
        self.assertIn("Article body.", viewer.toPlainText())
        self.assertEqual(entry["full_text"], full_text)

    def test_viewer_preserves_distinct_later_and_summary_headings(self):
        viewer = ArticleViewer()
        self.addCleanup(viewer.close)
        for key, body, count in (
            ("full_text", '<h1>Different heading</h1><p>Article body.</p><h2>Article title</h2>', 2),
            ("full_text", '<p>Opening paragraph.</p><h1>Article title</h1>', 2),
            ("summary", '<h1>Article title</h1><p>RSS body.</p>', 2),
        ):
            with self.subTest(key=key, body=body):
                viewer.show_article({"title": "Article title", key: body})
                self.assertEqual(viewer.toPlainText().count("Article title"), count)
                if "Different heading" in body:
                    self.assertIn("Different heading", viewer.toPlainText())

    def test_viewer_limits_images_and_rejects_local_or_authenticated_resources(self):
        viewer = ArticleViewer()
        self.addCleanup(viewer.close)
        body = ('<p>Safe text.</p><img src="file:///secret"><img src="https://user:pass@example.test/a">'
                '<img src="data:image/png,bad">' + ''.join(
                    f'<img src="https://example.test/{index}.png" width="999999999" height="999999999">'
                    for index in range(20)))
        with patch("app.ui.viewer.ImageWorker") as worker_type:
            worker_type.return_value.urls = []
            viewer.show_article({"id": 1, "summary": body})
            self.assertEqual(len(viewer.image_urls), 12)
            self.assertEqual(len(worker_type.call_args.args[0]), 12)
            self.assertNotIn("999999999", viewer.toHtml())
            self.assertNotIn("user:pass", viewer.toHtml())
            self.assertIsNone(viewer.loadResource(QTextDocument.ResourceType.ImageResource,
                                                  QUrl("https://example.test/19.png")))
            self.assertIsNone(viewer.loadResource(QTextDocument.ResourceType.StyleSheetResource,
                                                  QUrl("https://example.test/0.png")))
            viewer.stop_images()
            viewer._image_worker = None

    def test_viewer_disabled_images_do_not_create_a_worker(self):
        viewer = ArticleViewer()
        self.addCleanup(viewer.close)
        viewer.set_images_enabled(False)
        with patch("app.ui.viewer.ImageWorker") as worker_type:
            viewer.show_article({"id": 1, "summary": '<p>Text<img src="https://example.test/a.png"></p>'})
            worker_type.assert_not_called()
        self.assertIn("Text", viewer.toPlainText())
        self.assertFalse(viewer.is_loading_images)

    def test_writability_probe_does_not_overwrite_existing_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            existing = path / ".write_test"
            existing.write_text("user data", encoding="utf-8")
            with patch.object(paths, "all_dirs", return_value=[path]):
                self.assertEqual(paths.ensure_dirs(), [])
            self.assertEqual(existing.read_text(encoding="utf-8"), "user data")
            self.assertEqual(list(path.iterdir()), [existing])


class SettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.config = self.directory / "config.json"
        self.sounds_dir = self.directory / "sounds"
        for patcher in (patch.object(paths, "SETTINGS_DIR", self.directory),
                        patch.object(paths, "CONFIG_PATH", self.config),
                        patch.object(paths, "SOUNDS_DIR", self.sounds_dir)):
            patcher.start()
            self.addCleanup(patcher.stop)
        player_patcher = patch("app.ui.settings.SoundPlayer", autospec=True)
        self.player = player_patcher.start().return_value
        self.player.failed = MagicMock(name="failed")
        self.player.play.return_value = True
        self.addCleanup(player_patcher.stop)

    def bind_dialog_settings(self, settings):
        for patcher in (patch("app.ui.settings.SETTINGS", settings),
                        patch("app.core.i18n.SETTINGS", settings)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_settings_tab_bar_fits_and_can_switch_to_vertical(self):
        settings = Settings()
        settings.set("settings_tab_position", "top", autosave=False)
        self.bind_dialog_settings(settings)
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        dialog.show()
        self.app.processEvents()
        self.assertEqual(dialog.tabs_list.count(), 8)
        self.assertEqual(dialog.stack.count(), 8)
        self.assertLessEqual(dialog.width(), 1100)
        self.assertFalse(dialog.tabs_list.property("left"))
        self.assertEqual(dialog.tabs_list.width(), dialog.stack.width())
        dialog.tab_position_combo.setCurrentIndex(
            dialog.tab_position_combo.findData("left"))
        self.app.processEvents()
        self.assertTrue(dialog.tabs_list.property("left"))
        self.assertLess(dialog.tabs_list.width(), dialog.stack.width())
        widest = max(
            dialog.tabs_list.sizeHintForIndex(
                dialog.tabs_list.model().index(row, 0)).width()
            for row in range(dialog.tabs_list.count())
        )
        self.assertGreaterEqual(dialog.tabs_list.viewport().width(), widest)
        dialog.tab_position_combo.setCurrentIndex(
            dialog.tab_position_combo.findData("top"))
        self.app.processEvents()
        self.assertFalse(dialog.tabs_list.property("left"))
        self.assertEqual(dialog.tabs_list.width(), dialog.stack.width())

    def test_selecting_a_settings_section_switches_the_visible_page(self):
        settings = Settings()
        settings.set("settings_tab_position", "top", autosave=False)
        self.bind_dialog_settings(settings)
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        self.assertEqual(dialog.tabs_list.currentRow(), 0)
        self.assertEqual(dialog.stack.currentIndex(), 0)
        with patch.object(dialog, "_load_game_deal_stores") as load_stores:
            for row in range(dialog.tabs_list.count()):
                dialog.tabs_list.setCurrentRow(row)
                self.assertEqual(dialog.stack.currentIndex(), row)
                self.assertIs(dialog.stack.currentWidget(), dialog.stack.widget(row))
            load_stores.assert_called_once_with()

    def test_contact_and_about_settings_pages(self):
        settings = Settings()
        self.bind_dialog_settings(settings)
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        about_index = dialog.stack.count() - 1
        scroll = dialog.stack.widget(about_index)
        page = scroll.widget()
        self.assertEqual(page.objectName(), "aboutSettingsPage")
        self.assertEqual(dialog.tabs_list.item(about_index).text(), tr("tab_about"))
        self.assertTrue(page.isAncestorOf(dialog.author_site_button))
        self.assertTrue(page.isAncestorOf(dialog.source_code_button))
        self.assertTrue(page.isAncestorOf(dialog.about_description))

        dialog.tabs_list.setCurrentRow(about_index)
        self.assertIs(dialog.stack.currentWidget(), scroll)
        self.assertEqual(dialog.author_site_button.text(),
                         "https://mrmyth92-contacts.ai.studio/")
        with patch("app.ui.settings.open_http_url") as open_url:
            dialog.author_site_button.click()
            open_url.assert_called_once()
            self.assertEqual(open_url.call_args.args[0].toString(),
                             "https://mrmyth92-contacts.ai.studio/")
        self.assertEqual(dialog.source_code_button.text(),
                         "https://github.com/MrMyth/Koala-News")
        with patch("app.ui.settings.open_http_url") as open_url:
            dialog.source_code_button.click()
            open_url.assert_called_once()
            self.assertEqual(open_url.call_args.args[0].toString(),
                             "https://github.com/MrMyth/Koala-News")

        self.assertEqual(dialog.about_description.text(), tr("about_description"))
        self.assertEqual(dialog.about_version_label.text(),
                         tr("about_version", version="1.0.0"))
        for key in ("tab_contact", "contact_text", "tab_about",
                    "source_code_title", "source_code_text",
                    "about_description", "about_version"):
            with self.subTest(key=key):
                self.assertTrue(RU[key])
                self.assertTrue(EN[key])

    def test_article_search_and_digest_settings_are_independent_and_keep_time(self):
        settings = Settings()
        settings.set("article_search_enabled", False, autosave=False)
        settings.set("daily_digest_enabled", False, autosave=False)
        settings.set("daily_digest_time", "21:45", autosave=False)
        self.bind_dialog_settings(settings)
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        self.assertFalse(dialog.article_search_check.isChecked())
        self.assertFalse(dialog.daily_digest_check.isChecked())
        self.assertFalse(dialog.daily_digest_time_edit.isEnabled())
        self.assertEqual(dialog.daily_digest_time_edit.time(), QTime(21, 45))
        self.assertFalse(dialog.values()["article_search_enabled"])
        self.assertFalse(dialog.values()["daily_digest_enabled"])
        self.assertEqual(dialog.values()["daily_digest_time"], "21:45")

        dialog.article_search_check.setChecked(True)
        self.assertTrue(dialog.values()["article_search_enabled"])
        self.assertFalse(dialog.values()["daily_digest_enabled"])
        dialog.daily_digest_check.setChecked(True)
        self.assertTrue(dialog.daily_digest_time_edit.isEnabled())
        dialog.daily_digest_time_edit.setTime(QTime(6, 30))
        dialog._preview_values(
            {"daily_digest_time": "23:59", "daily_digest_enabled": False}, "import")
        self.assertEqual(dialog.daily_digest_time_edit.time(), QTime(23, 59))
        self.assertFalse(dialog.daily_digest_time_edit.isEnabled())
        self.assertTrue(dialog.values()["article_search_enabled"])

    def test_game_deal_providers_and_cheapshark_stores_are_selected_lazily(self):
        settings = Settings()
        settings.set("game_deals_providers", ["itch", "cheapshark"], autosave=False)
        settings.set("game_deals_cheapshark_stores", ["99"], autosave=False)
        settings.set("game_deals_import_mode", "new", autosave=False)
        self.bind_dialog_settings(settings)
        with patch("app.ui.settings._GameDealStoresWorker") as worker_type:
            dialog = SettingsDialog()
            self.addCleanup(dialog.close)
            worker_type.assert_not_called()
            self.assertEqual(dialog.values()["game_deals_providers"], ["itch", "cheapshark"])
            self.assertEqual(dialog.values()["game_deals_cheapshark_stores"], ["99"])
            self.assertEqual(dialog.values()["game_deals_import_mode"], "new")
            self.assertFalse(dialog.cheapshark_all_stores_check.isChecked())
            dialog.game_deals_mode_combo.setCurrentIndex(
                dialog.game_deals_mode_combo.findData("recent"))
            self.assertEqual(dialog.values()["game_deals_import_mode"], "recent")

            dialog.tabs_list.setCurrentRow(dialog._sources_page_index)
            worker_type.assert_called_once_with(dialog)
            worker_type.return_value.start.assert_called_once_with()
            dialog._populate_game_deal_stores({"1": "Steam", "2": "GOG"})
            self.assertEqual(dialog.cheapshark_stores_list.count(), 3)
            self.assertEqual(dialog.values()["game_deals_cheapshark_stores"], ["99"])
            self.assertTrue(dialog.cheapshark_stores_list.isEnabled())

            stores = {dialog.cheapshark_stores_list.item(index).data(Qt.ItemDataRole.UserRole):
                      dialog.cheapshark_stores_list.item(index)
                      for index in range(dialog.cheapshark_stores_list.count())}
            self.assertEqual(stores["99"].text(), tr("set_game_deals_store_unknown", id="99"))
            for item in stores.values():
                item.setCheckState(Qt.CheckState.Unchecked)
            stores["2"].setCheckState(Qt.CheckState.Checked)
            self.assertEqual(dialog.values()["game_deals_cheapshark_stores"], ["2"])

            dialog.cheapshark_all_stores_check.setChecked(True)
            self.assertIsNone(dialog.values()["game_deals_cheapshark_stores"])
            self.assertFalse(dialog.cheapshark_stores_list.isEnabled())
            dialog.cheapshark_all_stores_check.setChecked(False)
            self.assertEqual(dialog.values()["game_deals_cheapshark_stores"], ["2"])

            dialog._preview_values({"game_deals_providers": ["ubisoft"],
                                    "game_deals_cheapshark_stores": ["1", "100"],
                                    "game_deals_import_mode": "new"}, "import")
            self.assertEqual(dialog.values()["game_deals_providers"], ["ubisoft"])
            self.assertEqual(dialog.values()["game_deals_cheapshark_stores"], ["1", "100"])
            self.assertEqual(dialog.values()["game_deals_import_mode"], "new")
            stores = {dialog.cheapshark_stores_list.item(index).data(Qt.ItemDataRole.UserRole):
                      dialog.cheapshark_stores_list.item(index)
                      for index in range(dialog.cheapshark_stores_list.count())}
            self.assertEqual(stores["100"].text(),
                             tr("set_game_deals_store_unknown", id="100"))
            self.assertEqual(stores["100"].checkState(), Qt.CheckState.Checked)

            dialog.tabs_list.setCurrentRow(0)
            dialog.tabs_list.setCurrentRow(dialog._sources_page_index)
            worker_type.assert_called_once_with(dialog)
            worker_type.return_value.start.assert_called_once_with()

    def test_cheapshark_catalog_waits_until_game_deals_and_provider_are_enabled(self):
        settings = Settings()
        settings.set("game_deals_enabled", False, autosave=False)
        settings.set("game_deals_providers", ["itch"], autosave=False)
        self.bind_dialog_settings(settings)
        with patch("app.ui.settings._GameDealStoresWorker") as worker_type:
            dialog = SettingsDialog()
            self.addCleanup(dialog.close)
            dialog.tabs_list.setCurrentRow(dialog._sources_page_index)
            worker_type.assert_not_called()

            dialog.game_deals_check.setChecked(True)
            worker_type.assert_not_called()
            dialog.game_deal_provider_checks["cheapshark"].setChecked(True)
            worker_type.assert_called_once_with(dialog)
            worker_type.return_value.start.assert_called_once_with()

    def test_cheapshark_catalog_waits_until_offline_is_disabled_everywhere(self):
        settings = Settings()
        settings.set("game_deals_enabled", True, autosave=False)
        settings.set("game_deals_providers", ["cheapshark"], autosave=False)
        settings.set("offline_mode", True, autosave=False)
        self.bind_dialog_settings(settings)
        with patch("app.ui.settings._GameDealStoresWorker") as worker_type:
            dialog = SettingsDialog()
            self.addCleanup(dialog.close)
            dialog.tabs_list.setCurrentRow(dialog._sources_page_index)
            dialog.offline_mode_check.setChecked(False)
            worker_type.assert_not_called()
            self.assertFalse(dialog.cheapshark_stores_reload.isEnabled())

            settings.set("offline_mode", False, autosave=False)
            dialog._update_game_deals_controls()
            worker_type.assert_called_once_with(dialog)
            worker_type.return_value.start.assert_called_once_with()

    def test_source_column_checkboxes_reflect_and_return_visibility(self):
        settings = Settings()
        flags = list(DEFAULT_SOURCE_COLUMNS)
        flags[5] = False  # favorite words
        settings.set("source_columns", flags)
        self.bind_dialog_settings(settings)
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        self.assertEqual(len(dialog.source_column_checks), SOURCE_COLUMN_COUNT)
        self.assertEqual([check.isChecked() for check in dialog.source_column_checks], flags)
        self.assertFalse(dialog.source_column_checks[5].isChecked())
        self.assertTrue(dialog.source_column_checks[NAME_COLUMN].isChecked())
        self.assertFalse(dialog.source_column_checks[NAME_COLUMN].isEnabled())
        self.assertEqual(dialog.source_column_checks[5].objectName(),
                         "sourceColumnFavwordsCheck")
        dialog.source_column_checks[3].setChecked(False)
        self.assertEqual(dialog.values()["source_columns"],
                         [True, True, True, False, True, False, True, True, True])

    def test_source_column_visibility_preview_updates_checkboxes(self):
        settings = Settings()
        self.bind_dialog_settings(settings)
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        flags = list(DEFAULT_SOURCE_COLUMNS)
        flags[7] = False
        dialog._preview_values({"source_columns": flags}, "import")
        self.assertFalse(dialog.source_column_checks[7].isChecked())
        self.assertTrue(dialog.source_column_checks[NAME_COLUMN].isChecked())
        self.assertEqual(dialog.values()["source_columns"], flags)

    def test_article_column_checkboxes_reflect_and_return_visibility(self):
        settings = Settings()
        flags = list(DEFAULT_ARTICLE_COLUMNS)
        flags[2] = False
        settings.set("article_columns", flags)
        self.bind_dialog_settings(settings)
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        self.assertEqual(len(dialog.article_column_checks), ARTICLE_COLUMN_COUNT)
        self.assertEqual([check.isChecked() for check in dialog.article_column_checks], flags)
        self.assertFalse(dialog.article_column_checks[2].isChecked())
        self.assertTrue(dialog.article_column_checks[TITLE_COLUMN].isChecked())
        self.assertFalse(dialog.article_column_checks[TITLE_COLUMN].isEnabled())
        self.assertEqual(dialog.article_column_checks[2].objectName(),
                         "articleColumnSourceCheck")
        dialog.article_column_checks[3].setChecked(False)
        self.assertEqual(dialog.values()["article_columns"],
                         [True, True, False, False])

    def test_article_column_visibility_preview_updates_checkboxes(self):
        settings = Settings()
        self.bind_dialog_settings(settings)
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        flags = list(DEFAULT_ARTICLE_COLUMNS)
        flags[1] = False
        dialog._preview_values({"article_columns": flags}, "import")
        self.assertFalse(dialog.article_column_checks[1].isChecked())
        self.assertTrue(dialog.article_column_checks[TITLE_COLUMN].isChecked())
        self.assertEqual(dialog.values()["article_columns"], flags)

    def test_dialog_populates_translated_controls_and_returns_values(self):
        original = {
            "language": "en", "check_interval_min": 42, "max_parallel_checks": 7,
            "startup_check_mode": "never", "minimize_to_tray": False,
            "close_to_tray": True, "show_tooltips": False,
            "notify": {"new_records": False, "other": "preserve"},
        }
        self.config.write_text(json.dumps(original), encoding="utf-8")
        before_bytes = self.config.read_bytes()
        settings = Settings()
        before_data = deepcopy(settings._data)
        self.bind_dialog_settings(settings)
        with patch.object(settings, "apply_changes") as apply, \
             patch.object(settings, "save") as save, \
             patch("app.core.settings.os.replace") as replace:
            dialog = SettingsDialog()
            self.addCleanup(dialog.close)
            dialog.show()
            self.app.processEvents()
            self.assertEqual(dialog.objectName(), "settingsDialog")
            self.assertEqual([dialog.tabs_list.item(i).text() for i in range(dialog.tabs_list.count())],
                             [tr("tab_general"), tr("tab_interface"),
                              tr("tab_notifications"), tr("tab_sources"),
                              tr("tab_network"), tr("tab_articles"),
                              tr("tab_service"), tr("tab_about")])
            self.assertEqual(dialog._sources_page_index, 3)
            self.assertTrue(dialog.stack.widget(1).isAncestorOf(dialog.theme_combo))
            self.assertTrue(dialog.stack.widget(1).isAncestorOf(dialog.typography_editor))
            self.assertTrue(dialog.stack.widget(2).isAncestorOf(dialog.notify_mode_combo))
            self.assertTrue(dialog.stack.widget(2).isAncestorOf(
                dialog.sound_combos["new_records"]))
            self.assertTrue(dialog.stack.widget(3).isAncestorOf(dialog.fetch_full_text_check))
            platforms_label = dialog.findChild(QLabel, "platformsListLabel")
            self.assertTrue(dialog.stack.widget(3).isAncestorOf(platforms_label))
            self.assertTrue(dialog.stack.widget(3).isAncestorOf(
                dialog.source_column_checks[0]))
            self.assertTrue(dialog.stack.widget(5).isAncestorOf(
                dialog.article_column_checks[0]))
            self.assertEqual(platforms_label.text(),
                             ", ".join(tr(platform.i18n_key) for platform in PLATFORMS.values()))
            self.assertEqual(dialog.language_restart_hint.text(), tr("set_language_restart_hint"))
            requests = []
            dialog.backup_requested.connect(lambda: requests.append("backup"))
            dialog.restore_requested.connect(lambda: requests.append("restore"))
            dialog.backup_button.click()
            dialog.restore_button.click()
            self.assertEqual(requests, ["backup", "restore"])
            self.assertEqual(dialog.backup_hint.text(), tr("backup_hint"))
            self.assertEqual(dialog.sound_folder_hint.text(), tr("snd_hint"))
            self.assertEqual(dialog.silent_mode_check.text(), tr("set_sounds_enabled"))
            self.assertEqual(dialog.buttons.button(QDialogButtonBox.StandardButton.Save).text(),
                             tr("btn_save"))
            self.assertEqual(dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel).text(),
                             tr("btn_cancel"))
            for widget, name in (
                (dialog.language_combo, "languageComboBox"),
                (dialog.check_interval_min_spin, "checkIntervalMinSpinBox"),
                (dialog.max_parallel_checks_spin, "maxParallelChecksSpinBox"),
                (dialog.startup_check_mode_combo, "startupCheckModeComboBox"),
                (dialog.fetch_full_text_check, "fetchFullTextCheckBox"),
                (dialog.full_text_hint, "fullTextHint"),
                (dialog.load_images_check, "loadImagesCheckBox"),
                (dialog.images_hint, "imagesHint"),
                (dialog.minimize_to_tray_check, "minimizeToTrayCheckBox"),
                (dialog.close_to_tray_check, "closeToTrayCheckBox"),
                (dialog.start_minimized_check, "startMinimizedCheckBox"),
                (dialog.ignore_shorts_check, "ignoreShortsCheckBox"),
                (dialog.search_full_text_check, "searchFullTextCheckBox"),
                (dialog.article_search_check, "articleSearchCheckBox"),
                (dialog.daily_digest_check, "dailyDigestCheckBox"),
                (dialog.daily_digest_time_edit, "dailyDigestTimeEdit"),
                (dialog.tab_position_combo, "tabPositionComboBox"),
                (dialog.show_tooltips_check, "showTooltipsCheckBox"),
                (dialog.notify_mode_combo, "notificationModeComboBox"),
                (dialog.notify_mode_hint, "notificationModeHint"),
                (dialog.article_grouping_combo, "articleGroupingComboBox"),
                (dialog.game_deals_grouping_combo, "gameDealsGroupingComboBox"),
                (dialog.twitch_drops_grouping_combo, "twitchDropsGroupingComboBox"),
                (dialog.notify_grouping_hint, "notificationGroupingHint"),
                (dialog.twitch_drops_check, "twitchDropsCheckBox"),
                (dialog.twitch_drops_hint, "twitchDropsHint"),
                (dialog.game_deals_check, "gameDealsCheckBox"),
                (dialog.game_deals_hint, "gameDealsHint"),
                (dialog.game_deals_mode_label, "gameDealsModeLabel"),
                (dialog.game_deals_mode_combo, "gameDealsModeComboBox"),
                (dialog.game_deals_mode_hint, "gameDealsModeHint"),
                (dialog.notify_new_records_check, "notifyNewRecordsCheckBox"),
                (dialog.notify_streams_check, "notifyStreamsCheckBox"),
                (dialog.notify_priority_check, "notifyPriorityCheckBox"),
                (dialog.notify_favorite_words_check, "notifyFavoriteWordsCheckBox"),
                (dialog.notify_twitch_drops_check, "notifyTwitchDropsCheckBox"),
                (dialog.notify_game_deals_check, "notifyGameDealsCheckBox"),
                (dialog.notify_net_lost_check, "notifyNetLostCheckBox"),
                (dialog.notify_net_restored_check, "notifyNetRestoredCheckBox"),
                (dialog.silent_mode_check, "silentModeCheckBox"),
                (dialog.sound_folder_hint, "soundFolderHint"),
                (dialog.browser_combo, "browserComboBox"),
                (dialog.autostart_check, "autostartCheckBox"),
                (dialog.theme_combo, "themeComboBox"),
                (dialog.accent_palette, "accentPalette"),
                (dialog.base_palette, "basePalette"),
                (dialog.ok_palette, "okPalette"),
                (dialog.error_palette, "errorPalette"),
                (dialog.separator_palette, "separatorPalette"),
                (dialog.article_selection_palette, "articleSelectionPalette"),
                (dialog.typography_editor, "typographySettingsWidget"),
                (dialog.typography_editor.table, "typographyTable"),
                (dialog.unread_counter_combo, "unreadCounterModeComboBox"),
            ):
                self.assertEqual(widget.objectName(), name)
                self.assertIs(dialog.findChild(type(widget), name), widget)
            for category, object_part in (("new_records", "NewRecords"),
                                          ("streams", "Streams"),
                                          ("priority", "Priority"),
                                          ("favorite_words", "FavoriteWords"),
                                          ("twitch_drops", "TwitchDrops"),
                                          ("game_deals", "GameDeals"),
                                          ("net_lost", "NetLost"),
                                          ("net_restored", "NetRestored")):
                for widget, name in (
                    (dialog.sound_combos[category], f"sound{object_part}ComboBox"),
                    (dialog.sound_volume_spins[category], f"sound{object_part}VolumeSpinBox"),
                    (dialog.sound_preview_buttons[category], f"sound{object_part}PreviewButton"),
                ):
                    self.assertEqual(widget.objectName(), name)
                    self.assertIs(dialog.findChild(type(widget), name), widget)
                spin = dialog.sound_volume_spins[category]
                self.assertEqual((spin.minimum(), spin.maximum(), spin.suffix()), (1, 100, " %"))
            self.assertGreaterEqual(len(dialog.findChildren(QCheckBox)), 11)
            expected = {
                "language": "en", "theme": "light", "accent": "#0067c0",
                "base_color": "", "ok_color": "#187344", "error_color": "#b42318",
                "separator_color": "", "article_selection_color": "",
                "unread_counter_mode": "articles",
                "check_interval_min": 42, "max_parallel_checks": 7,
                "startup_check_mode": "never", "fetch_full_text": True, "load_images": True,
                "browser": "system", "autostart": False,
                "minimize_to_tray": False, "close_to_tray": True, "show_tooltips": False,
                "start_minimized": False, "settings_tab_position": "top",
                "youtube_ignore_shorts": False,
                "article_sort": "date_desc", "article_group": "none",
                "search_full_text": True,
                "article_search_enabled": True,
                "daily_digest_enabled": True,
                "daily_digest_time": "08:00",
                "auto_mark_read_on_scroll": False,
                "cross_feed_dedup": False, "twitch_drops_enabled": False,
                "game_deals_enabled": True,
                "game_deals_import_mode": "recent",
                "game_deals_providers": list(DEFAULTS["game_deals_providers"]),
                "game_deals_cheapshark_stores": None,
                "retention_days": 0,
                "retention_max_per_source": 0, "retention_preserve_bookmarks": True,
                "auto_backup_enabled": False,
                "auto_backup_interval_days": 7, "auto_backup_keep": 3,
                "opml_backup_enabled": False, "opml_backup_interval_days": 7,
                "opml_backup_keep": 3,
                "cache_max_age_days": 30, "log_max_size_mb": 2,
                "offline_mode": False, "proxy_enabled": False,
                "proxy_url": "", "proxy_username": "", "proxy_password": "",
                "custom_user_agent": "",
                "source_columns": list(DEFAULT_SOURCE_COLUMNS),
                "article_columns": list(DEFAULT_ARTICLE_COLUMNS),
                "notify.mode": "summary",
                "notify.article_grouping": "inherit",
                "notify.game_deals_grouping": "inherit",
                "notify.twitch_drops_grouping": "inherit",
                "notify.duration_ms": DEFAULTS["notify"].get("duration_ms", 10_000),
                "notify.throttle_ms": DEFAULTS["notify"].get("throttle_ms", 800),
                "notify.individual_limit": DEFAULTS["notify"].get("individual_limit", 0),
                "notify.startup_grouped": DEFAULTS["notify"].get("startup_grouped", False),
                "notify.new_records": False, "notify.streams": True,
                "notify.priority": True, "notify.favorite_words": True,
                "notify.twitch_drops": False, "notify.game_deals": False,
                "notify.net_lost": False, "notify.net_restored": True,
                "sounds.enabled": True,
                "sounds.new_records": "sound3.wav", "sounds.streams": "sound4.wav",
                "sounds.priority": "sound1.wav", "sounds.favorite_words": "sound5.wav",
                "sounds.twitch_drops": "sound7.wav", "sounds.game_deals": "sound8.wav",
                "sounds.net_lost": "sound6.wav", "sounds.net_restored": "sound2.wav",
                "sounds.new_records_volume": 70, "sounds.streams_volume": 70,
                "sounds.priority_volume": 70, "sounds.favorite_words_volume": 70,
                "sounds.twitch_drops_volume": 70, "sounds.game_deals_volume": 70,
                "sounds.net_lost_volume": 70, "sounds.net_restored_volume": 70,
            }
            expected.update({f"fonts.{role}": DEFAULTS["fonts"][role]
                             for role in FONT_ROLE_KEYS})
            self.assertEqual(dialog.values(), expected)
            self.assertEqual(dialog.base_palette.color(), "")
            self.assertTrue(dialog.base_palette.empty_button.isChecked())
            dialog.base_palette.setColor("#123456")
            self.assertFalse(dialog.base_palette.empty_button.isChecked())
            dialog.base_palette.empty_button.click()
            self.assertEqual(dialog.values()["base_color"], "")
            self.assertTrue(dialog.base_palette.empty_button.isChecked())
            self.assertIs(dialog.findChild(QSpinBox, "checkIntervalMinSpinBox"),
                          dialog.check_interval_min_spin)
            self.assertEqual((dialog.check_interval_min_spin.minimum(),
                              dialog.check_interval_min_spin.maximum()), (1, 10080))
            self.assertEqual((dialog.max_parallel_checks_spin.minimum(),
                              dialog.max_parallel_checks_spin.maximum()), (1, 20))
            self.assertEqual([dialog.startup_check_mode_combo.itemData(i) for i in range(3)],
                             ["always", "if_due", "never"])
            dialog.language_combo.setCurrentIndex(dialog.language_combo.findData("ru"))
            dialog.check_interval_min_spin.setValue(10080)
            dialog.max_parallel_checks_spin.setValue(1)
            dialog.startup_check_mode_combo.setCurrentIndex(
                dialog.startup_check_mode_combo.findData("always"))
            dialog.minimize_to_tray_check.setChecked(True)
            dialog.close_to_tray_check.setChecked(False)
            dialog.start_minimized_check.setChecked(True)
            dialog.ignore_shorts_check.setChecked(True)
            dialog.tab_position_combo.setCurrentIndex(
                dialog.tab_position_combo.findData("left"))
            dialog.show_tooltips_check.setChecked(True)
            dialog.notify_mode_combo.setCurrentIndex(
                dialog.notify_mode_combo.findData("individual"))
            dialog.article_grouping_combo.setCurrentIndex(
                dialog.article_grouping_combo.findData("individual"))
            dialog.game_deals_grouping_combo.setCurrentIndex(
                dialog.game_deals_grouping_combo.findData("by_store"))
            dialog.twitch_drops_grouping_combo.setCurrentIndex(
                dialog.twitch_drops_grouping_combo.findData("individual"))
            dialog.notify_new_records_check.setChecked(True)
            dialog.notify_streams_check.setChecked(False)
            dialog.notify_priority_check.setChecked(False)
            dialog.notify_favorite_words_check.setChecked(False)
            dialog.notify_game_deals_check.setChecked(False)
            dialog.game_deals_check.setChecked(False)
            dialog.notify_net_lost_check.setChecked(True)
            dialog.notify_net_restored_check.setChecked(False)
            dialog.sound_volume_spins["net_lost"].setValue(45)
            dialog.sound_volume_spins["net_restored"].setValue(35)
            dialog.silent_mode_check.setChecked(True)
            dialog.fetch_full_text_check.setChecked(False)
            dialog.load_images_check.setChecked(False)
            dialog.autostart_check.setChecked(True)
            dialog.sound_volume_spins["new_records"].setValue(1)
            dialog.sound_volume_spins["priority"].setValue(50)
            dialog.sound_volume_spins["favorite_words"].setValue(100)
            changed = dialog.values()
            self.assertEqual(changed["language"], "ru")
            self.assertEqual(changed["check_interval_min"], 10080)
            self.assertEqual(changed["max_parallel_checks"], 1)
            self.assertEqual(changed["startup_check_mode"], "always")
            self.assertEqual(changed["minimize_to_tray"], True)
            self.assertEqual(changed["close_to_tray"], False)
            self.assertEqual(changed["start_minimized"], True)
            self.assertEqual(changed["youtube_ignore_shorts"], True)
            self.assertEqual(changed["settings_tab_position"], "left")
            self.assertEqual(changed["show_tooltips"], True)
            self.assertEqual(changed["notify.mode"], "individual")
            self.assertEqual(changed["notify.article_grouping"], "individual")
            self.assertEqual(changed["notify.game_deals_grouping"], "by_store")
            self.assertEqual(changed["notify.twitch_drops_grouping"], "individual")
            self.assertEqual(changed["notify.new_records"], True)
            self.assertEqual(changed["notify.streams"], False)
            self.assertEqual(changed["notify.priority"], False)
            self.assertEqual(changed["notify.favorite_words"], False)
            self.assertEqual(changed["notify.game_deals"], False)
            self.assertEqual(changed["game_deals_enabled"], False)
            self.assertEqual(changed["notify.net_lost"], True)
            self.assertEqual(changed["notify.net_restored"], False)
            self.assertEqual(changed["sounds.net_lost"], "sound6.wav")
            self.assertEqual(changed["sounds.net_lost_volume"], 45)
            self.assertEqual(changed["sounds.net_restored"], "sound2.wav")
            self.assertEqual(changed["sounds.net_restored_volume"], 35)
            self.assertEqual(changed["sounds.enabled"], False)
            self.assertEqual(changed["fetch_full_text"], False)
            self.assertEqual(changed["load_images"], False)
            self.assertEqual(changed["autostart"], True)
            self.assertEqual(changed["sounds.new_records_volume"], 1)
            self.assertEqual(changed["sounds.priority_volume"], 50)
            self.assertEqual(changed["sounds.favorite_words_volume"], 100)
            QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Save),
                             Qt.MouseButton.LeftButton)
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            apply.assert_not_called()
            save.assert_not_called()
            replace.assert_not_called()
        self.assertEqual(settings._data, before_data)
        self.assertEqual(self.config.read_bytes(), before_bytes)

    def test_dialog_selects_every_language_and_startup_mode(self):
        settings = Settings()
        self.bind_dialog_settings(settings)
        for language in ("ru", "en"):
            for mode in ("always", "if_due", "never"):
                with self.subTest(language=language, mode=mode):
                    settings.set("language", language, autosave=False)
                    settings.set("startup_check_mode", mode, autosave=False)
                    dialog = SettingsDialog()
                    self.assertEqual(dialog.values()["language"], language)
                    self.assertEqual(dialog.values()["startup_check_mode"], mode)
                    self.assertEqual(dialog.startup_check_mode_combo.currentText(),
                                     tr(f"startup_{mode}"))
                    self.assertEqual(dialog.language_restart_hint.text(), tr("set_language_restart_hint"))
                    dialog.close()
        self.assertFalse(self.config.exists())

    def test_dialog_cancel_does_not_write_or_change_settings(self):
        settings = Settings()
        before = deepcopy(settings._data)
        self.bind_dialog_settings(settings)
        with patch.object(settings, "apply_changes") as apply, \
             patch.object(settings, "save") as save, \
             patch("app.core.settings.os.replace") as replace:
            dialog = SettingsDialog()
            self.addCleanup(dialog.close)
            dialog.show()
            dialog.check_interval_min_spin.setValue(1)
            dialog.notify_new_records_check.setChecked(False)
            dialog.silent_mode_check.setChecked(True)
            dialog.sound_volume_spins["new_records"].setValue(8)
            dialog.sound_combos["new_records"].addItem("other.wav", "other.wav")
            dialog.sound_combos["new_records"].setCurrentIndex(
                dialog.sound_combos["new_records"].findData("other.wav"))
            dialog.sound_preview_buttons["new_records"].click()
            self.assertEqual(dialog.values()["check_interval_min"], 1)
            self.assertEqual(dialog.values()["sounds.new_records"], "other.wav")
            self.assertEqual(dialog.values()["sounds.new_records_volume"], 8)
            self.assertFalse(dialog.values()["sounds.enabled"])
            self.assertEqual(self.player.method_calls, [call.stop(), call.play("other.wav", 8)])
            QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Cancel),
                             Qt.MouseButton.LeftButton)
            self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
            self.assertEqual(self.player.method_calls[-1], call.stop())
            apply.assert_not_called()
            save.assert_not_called()
            replace.assert_not_called()
        self.assertEqual(settings._data, before)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_sound_choices_keep_unavailable_files_and_use_only_available_names(self):
        self.sounds_dir.mkdir()
        for name in ("sound1.wav", "other.wav"):
            with wave.open(str(self.sounds_dir / name), "wb") as wav:
                wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                wav.writeframes(b"\0\0" * 80)
        (self.sounds_dir / "notes.txt").write_text("user data", encoding="utf-8")
        before_files = {path.name: path.read_bytes() for path in self.sounds_dir.iterdir()}
        settings = Settings()
        settings.set("sounds.new_records", "sound1.wav", autosave=False)
        # Simulate a manually edited config: writes are validated, but the UI
        # must still keep already stored unavailable filenames untouched.
        settings._data["sounds"]["priority"] = "../private.wav"
        settings.set("sounds.favorite_words", "missing.wav", autosave=False)
        before_settings = deepcopy(settings._data)
        self.bind_dialog_settings(settings)

        for language in ("ru", "en"):
            with self.subTest(language=language):
                settings.set("language", language, autosave=False)
                dialog = SettingsDialog()
                self.assertEqual(dialog.sound_folder_hint.text(), tr("snd_hint"))
                self.assertEqual(dialog.silent_mode_check.text(), tr("set_sounds_enabled"))
                for category in ("new_records", "priority", "favorite_words"):
                    self.assertEqual(dialog.sound_preview_buttons[category].text(), tr("btn_preview"))
                    self.assertEqual(dialog.sound_volume_spins[category].toolTip(), tr("snd_volume"))
                    combo = dialog.sound_combos[category]
                    self.assertNotEqual(combo.findData("sound1.wav"), -1)
                    self.assertNotEqual(combo.findData("other.wav"), -1)
                    self.assertEqual(combo.findData("notes.txt"), -1)
                self.assertEqual(dialog.sound_combos["new_records"].currentText(), "sound1.wav")
                for category, filename in (("priority", "../private.wav"),
                                           ("favorite_words", "missing.wav")):
                    combo = dialog.sound_combos[category]
                    self.assertEqual(combo.currentData(), filename)
                    self.assertEqual(combo.currentText(), tr("snd_unavailable", name=filename))
                    self.assertEqual(dialog.values()[f"sounds.{category}"], filename)
                    combo.setCurrentIndex(combo.findData("other.wav"))
                    self.assertEqual(dialog.values()[f"sounds.{category}"], "other.wav")
                    combo.setCurrentIndex(combo.findData(filename))
                    self.assertEqual(dialog.values()[f"sounds.{category}"], filename)
                dialog.close()
        settings.set("language", before_settings["language"], autosave=False)
        self.assertEqual(settings._data, before_settings)
        self.assertFalse(self.config.exists())
        self.assertEqual({path.name: path.read_bytes() for path in self.sounds_dir.iterdir()},
                         before_files)

    def test_cache_cleaning_targets_portable_webengine_cache(self):
        settings = Settings()
        self.bind_dialog_settings(settings)
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        with patch("app.ui.settings.CacheCleanWorker") as worker_type:
            dialog._clear_cache()
        worker_type.assert_called_once()
        self.assertEqual(worker_type.call_args.args[:2],
                         (paths.IMAGES_CACHE, settings.get("cache_max_age_days")))
        self.assertEqual(worker_type.call_args.kwargs["browser_directory"],
                         paths.WEBENGINE_CACHE)

    def test_clear_cache_button_cleans_images_and_reports_count(self):
        images = self.directory / "images"
        images.mkdir()
        stale = images / "stale.png"
        stale.write_bytes(b"png")
        stamp = time.time() - 90 * 86400
        os.utime(stale, (stamp, stamp))
        fresh = images / "fresh.png"
        fresh.write_bytes(b"png")
        settings = Settings()
        self.bind_dialog_settings(settings)
        with patch.object(paths, "IMAGES_CACHE", images):
            dialog = SettingsDialog()
            self.addCleanup(dialog.close)
            dialog.show()
            self.app.processEvents()
            with patch("app.ui.settings.QMessageBox.information") as info:
                QTest.mouseClick(dialog.clear_cache_button, Qt.MouseButton.LeftButton)
                self.assertFalse(dialog.clear_cache_button.isEnabled())
                deadline = time.monotonic() + 5
                while dialog._cache_cleaning and time.monotonic() < deadline:
                    self.app.processEvents()
                self.assertFalse(dialog._cache_cleaning)
            info.assert_called_once()
            self.assertTrue(dialog.clear_cache_button.isEnabled())
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())

    def test_empty_sound_directory_keeps_configured_filenames(self):
        settings = Settings()
        self.bind_dialog_settings(settings)
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        for category, filename in (("new_records", "sound3.wav"),
                                   ("priority", "sound1.wav"),
                                   ("favorite_words", "sound5.wav")):
            combo = dialog.sound_combos[category]
            self.assertEqual(combo.count(), 1)
            self.assertEqual(combo.currentText(), tr("snd_unavailable", name=filename))
            self.assertEqual(dialog.values()[f"sounds.{category}"], filename)
        self.assertFalse(self.sounds_dir.exists())

    def test_individual_sound_volumes_fallback_and_clamping(self):
        settings = Settings()
        settings.set("sounds.enabled", False, autosave=False)
        settings.set("sounds.new_records_volume", 37, autosave=False)
        settings.set("sounds.streams_volume", 37, autosave=False)
        settings.set("sounds.priority_volume", 23, autosave=False)
        settings._data["sounds"]["favorite_words_volume"] = 120
        self.bind_dialog_settings(settings)
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        self.assertTrue(dialog.silent_mode_check.isChecked())
        self.assertFalse(dialog.values()["sounds.enabled"])
        self.assertEqual([dialog.values()[f"sounds.{category}_volume"]
                          for category in ("new_records", "priority", "favorite_words")],
                         [37, 23, 100])
        self.assertEqual(dialog.values()["sounds.streams_volume"], 37)
        dialog.silent_mode_check.setChecked(False)
        dialog.sound_volume_spins["new_records"].setValue(1)
        dialog.sound_volume_spins["priority"].setValue(100)
        self.assertTrue(dialog.values()["sounds.enabled"])
        self.assertEqual(dialog.values()["sounds.new_records_volume"], 1)
        self.assertEqual(dialog.values()["sounds.priority_volume"], 100)
        self.assertEqual(dialog.values()["sounds.favorite_words_volume"], 100)
        dialog.close()

        settings._data["sounds"].pop("new_records_volume", None)
        settings._data["sounds"].pop("streams_volume", None)
        for legacy in (None, "invalid", -10, 50):
            with self.subTest(legacy=legacy):
                if legacy is None:
                    settings._data["sounds"].pop("volume", None)
                else:
                    # Removed global volume values must not override category defaults.
                    settings._data["sounds"]["volume"] = legacy
                fallback = SettingsDialog()
                self.addCleanup(fallback.close)
                self.assertEqual(fallback.values()["sounds.new_records_volume"], 70)
                self.assertEqual(fallback.values()["sounds.streams_volume"], 70)
                self.assertEqual(fallback.values()["sounds.priority_volume"], 23)
                fallback.close()

    def test_sound_preview_ignores_silent_mode_stops_first_and_warns_on_failure(self):
        settings = Settings()
        settings.set("sounds.enabled", False, autosave=False)
        self.bind_dialog_settings(settings)
        with patch("app.ui.settings.available_sounds",
                   return_value=["one.wav", "two.wav", "three.wav"]):
            dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        self.assertTrue(dialog.silent_mode_check.isChecked())
        with patch.object(QMessageBox, "warning") as warning:
            self.player.failed.connect.call_args.args[0]("broken.wav")
            warning.assert_called_once_with(dialog, tr("warning_title"), tr("snd_preview_error"))
        for category, filename, volume in (("new_records", "one.wav", 1),
                                           ("priority", "two.wav", 53),
                                           ("favorite_words", "three.wav", 100)):
            combo = dialog.sound_combos[category]
            combo.setCurrentIndex(combo.findData(filename))
            dialog.sound_volume_spins[category].setValue(volume)
            self.player.reset_mock()
            with patch.object(QMessageBox, "warning") as warning:
                dialog.sound_preview_buttons[category].click()
            self.assertEqual(self.player.method_calls, [call.stop(), call.play(filename, volume)])
            warning.assert_not_called()

        self.player.play.return_value = False
        for language, filename in (("ru", "two.wav"), ("en", "sound1.wav")):
            with self.subTest(language=language, filename=filename):
                settings.set("language", language, autosave=False)
                combo = dialog.sound_combos["priority"]
                combo.setCurrentIndex(combo.findData(filename))
                self.player.reset_mock()
                with patch.object(QMessageBox, "warning") as warning:
                    dialog.sound_preview_buttons["priority"].click()
                self.assertEqual(self.player.method_calls,
                                 [call.stop(), call.play(filename, 53)])
                warning.assert_called_once_with(dialog, tr("warning_title"),
                                                tr("snd_preview_error"))
                self.assertEqual(dialog.values()["sounds.priority"], filename)
        self.assertFalse(self.config.exists())

    def test_sound_preview_stops_on_done_and_window_close(self):
        settings = Settings()
        self.bind_dialog_settings(settings)
        for action in ("accept", "reject", "done", "close"):
            with self.subTest(action=action):
                dialog = SettingsDialog()
                dialog.show()
                self.player.reset_mock()
                if action == "done":
                    dialog.done(QDialog.DialogCode.Rejected)
                else:
                    getattr(dialog, action)()
                self.assertTrue(self.player.stop.called)
                self.assertEqual(self.player.method_calls[-1], call.stop())
                dialog.close()

    def test_cancelled_browser_chooser_restores_exact_previous_custom_browser(self):
        browser = r"C:\Program Files\Koala Browser\browser.exe"
        settings = Settings()
        settings.set("browser", browser, autosave=False)
        self.bind_dialog_settings(settings)
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        previous_index = dialog.browser_combo.findData(browser)
        self.assertGreaterEqual(previous_index, 0)
        choose_index = dialog.browser_combo.findData("__choose__")
        dialog.browser_combo.setCurrentIndex(choose_index)
        with patch("app.ui.settings.QFileDialog.getOpenFileName", return_value=("", "")):
            dialog._on_browser_activated(choose_index)
        self.assertEqual(dialog.browser_combo.currentIndex(), previous_index)
        self.assertEqual(dialog._browser_value(), browser)

    def test_apply_changes_preserves_other_values_and_replaces_atomically(self):
        original = {
            "language": "ru", "theme": "light", "check_interval_min": 30,
            "notify": {"new_records": True, "streams": False},
            "source_sort": [5, 0],
        }
        self.config.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
        settings = Settings()
        expected = deepcopy(settings._data)
        expected["language"] = "en"
        expected["check_interval_min"] = 25
        expected["notify"]["new_records"] = False
        new_value = ["value"]
        real_replace = os.replace
        temporary_names = []

        def replace_file(source, target):
            source = Path(source)
            self.assertEqual(source.parent, self.directory)
            self.assertNotEqual(source, self.config)
            self.assertTrue(source.is_file())
            self.assertEqual(Path(target), self.config)
            temporary_names.append(source)
            real_replace(source, target)

        with patch("app.core.settings.os.replace", side_effect=replace_file):
            self.assertTrue(settings.apply_changes({
                "language": "en", "check_interval_min": 25,
                "notify.new_records": False,
            }))
        new_value.append("not shared")
        self.assertEqual(settings._data, expected)
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8")), expected)
        self.assertEqual(len(temporary_names), 1)
        self.assertEqual(list(self.directory.iterdir()), [self.config])

    def test_apply_changes_creates_missing_config(self):
        settings = Settings()
        self.assertFalse(self.config.exists())
        self.assertTrue(settings.apply_changes({"language": "en"}))
        self.assertEqual(settings.get("language"), "en")
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["language"], "en")
        self.assertEqual(list(self.directory.iterdir()), [self.config])

    def test_replace_failure_keeps_original_and_only_cleans_own_temporary_file(self):
        self.config.write_text('{"language":"ru", "custom":{"x":1}}', encoding="utf-8")
        other_temp = self.directory / ".config.json.someone-else.tmp"
        other_temp.write_text("keep", encoding="utf-8")
        settings = Settings()
        before_bytes = self.config.read_bytes()
        before_data = deepcopy(settings._data)
        with patch("app.core.settings.os.replace", side_effect=PermissionError("locked")) as replace:
            self.assertFalse(settings.apply_changes({"language": "en", "notify.new_records": False}))
            self.assertFalse(settings.apply_changes({"language": "en"}))
        self.assertEqual(replace.call_count, 2)
        temporary_names = [Path(call.args[0]) for call in replace.call_args_list]
        self.assertEqual(len(set(temporary_names)), 2)
        for temp_path in temporary_names:
            self.assertEqual(temp_path.parent, self.directory)
            self.assertFalse(temp_path.exists())
        self.assertEqual(settings._data, before_data)
        self.assertEqual(self.config.read_bytes(), before_bytes)
        self.assertEqual(other_temp.read_text(encoding="utf-8"), "keep")
        self.assertCountEqual(self.directory.iterdir(), [self.config, other_temp])

    def test_legacy_accent_name_is_replaced_by_the_default_color(self):
        self.config.write_text('{"accent":"pink"}', encoding="utf-8")
        settings = Settings()
        self.assertEqual(settings.get("accent"), DEFAULTS["accent"])
        self.assertFalse(settings.set("accent", "blue", autosave=False))
        self.assertEqual(settings.get("accent"), DEFAULTS["accent"])

    def test_default_collections_are_independent_between_instances(self):
        defaults_before = deepcopy(DEFAULTS)
        first, second = Settings(), Settings()
        first.set("notify.new_records", False, autosave=False)
        first.set("sounds.new_records", "changed.wav", autosave=False)
        first.get("source_sort").append(9)
        self.assertTrue(second.get("notify.new_records"))
        self.assertEqual(second.get("sounds.new_records"), defaults_before["sounds"]["new_records"])
        self.assertEqual(second.get("source_sort"), defaults_before["source_sort"])
        self.assertEqual(DEFAULTS, defaults_before)
        self.assertFalse(self.config.exists())

        self.config.write_text('{"notify":{"new_records":false}}', encoding="utf-8")
        partial, another = Settings(), Settings()
        partial.get("notify")["streams"] = False
        self.assertTrue(another.get("notify.streams"))
        self.assertEqual(DEFAULTS, defaults_before)

    def test_invalid_or_unreadable_existing_config_is_not_overwritten(self):
        for content in (b'{"language":', b'[]', b'null', b'\xff',
                        b'{"language":"ru", "custom":NaN}', b'{"custom":Infinity}'):
            with self.subTest(content=content):
                self.config.write_bytes(content)
                settings = Settings()
                before = deepcopy(settings._data)
                with patch("app.core.settings.os.replace") as replace:
                    self.assertFalse(settings.apply_changes({"language": "en"}))
                    replace.assert_not_called()
                self.assertEqual(settings._data, before)
                self.assertEqual(self.config.read_bytes(), content)
                self.assertEqual(list(self.directory.iterdir()), [self.config])

        valid = b'{"language":"ru", "custom":"keep"}'
        self.config.write_bytes(valid)
        with patch.object(Path, "read_text", side_effect=PermissionError("locked")):
            settings = Settings()
        before = deepcopy(settings._data)
        with patch("app.core.settings.os.replace") as replace:
            self.assertFalse(settings.apply_changes({"language": "en"}))
            replace.assert_not_called()
        self.assertEqual(settings._data, before)
        self.assertEqual(self.config.read_bytes(), valid)
        with patch.object(Path, "read_text", side_effect=FileNotFoundError):
            raced_settings = Settings()
        self.assertFalse(raced_settings.apply_changes({"language": "en"}))
        self.assertEqual(self.config.read_bytes(), valid)
        settings.load()  # An explicit successful reload enables saving again.
        self.assertTrue(settings.apply_changes({"language": "en"}))
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertNotIn("custom", saved)

    def test_external_config_changes_are_not_overwritten(self):
        self.config.write_text('{"language":"ru", "unknown":"original"}', encoding="utf-8")
        settings = Settings()
        externally_changed = '{"language":"ru", "unknown":"external"}'
        self.config.write_text(externally_changed, encoding="utf-8")
        self.assertFalse(settings.apply_changes({"language": "en"}))
        self.assertEqual(settings.get("language"), "ru")
        self.assertEqual(self.config.read_text(encoding="utf-8"), externally_changed)
        settings.load()
        self.assertTrue(settings.apply_changes({"language": "en"}))
        self.assertNotIn("unknown", json.loads(self.config.read_text(encoding="utf-8")))
        self.config.unlink()
        self.assertFalse(settings.apply_changes({"language": "ru"}))
        self.assertFalse(self.config.exists())

    def test_external_write_immediately_before_replace_is_not_overwritten_without_backup(self):
        self.config.write_text('{"language":"ru", "custom":"original"}', encoding="utf-8")
        settings = Settings()
        before = deepcopy(settings._data)
        externally_changed = '{"language":"ru", "custom":"external"}'

        def external_write(_fileno):
            self.config.write_text(externally_changed, encoding="utf-8")

        with patch("app.core.settings.os.fsync", side_effect=external_write), \
             patch("app.core.settings.os.replace") as replace:
            self.assertFalse(settings.apply_changes({"language": "en"}))
            replace.assert_not_called()
        self.assertEqual(settings._data, before)
        self.assertEqual(self.config.read_text(encoding="utf-8"), externally_changed)
        self.assertEqual(list(self.directory.iterdir()), [self.config])

    def test_config_created_after_load_is_not_overwritten(self):
        settings = Settings()
        self.config.write_text('{"external":true}', encoding="utf-8")
        self.assertFalse(settings.apply_changes({"language": "en"}))
        self.assertEqual(self.config.read_text(encoding="utf-8"), '{"external":true}')
        self.assertEqual(settings.get("language"), "ru")

    def test_settings_instances_do_not_overwrite_each_others_changes(self):
        self.config.write_text('{"language":"ru", "custom":true}', encoding="utf-8")
        first, second = Settings(), Settings()
        self.assertTrue(first.apply_changes({"language": "en"}))
        self.assertFalse(second.apply_changes({"notify.new_records": False}))
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(saved["language"], "en")
        self.assertNotIn("custom", saved)
        self.assertTrue(saved["notify"]["new_records"])

    def test_invalid_dotted_path_and_unserializable_value_do_not_change_data(self):
        original = b'{"notify":"custom value", "custom":true}'
        self.config.write_bytes(original)
        settings = Settings()
        before = deepcopy(settings._data)
        with patch("app.core.settings.os.replace") as replace:
            self.assertFalse(settings.apply_changes({"notify.new_records": False}))
            self.assertFalse(settings.apply_changes({"language": "en", "bad": object()}))
            self.assertFalse(settings.apply_changes({"bad": float("nan")}))
            self.assertFalse(settings.apply_changes({"custom..bad": 1}))
            replace.assert_not_called()
        self.assertEqual(settings._data, before)
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual(list(self.directory.iterdir()), [self.config])


if __name__ == "__main__":
    unittest.main()
