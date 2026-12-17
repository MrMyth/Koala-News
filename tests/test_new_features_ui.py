import logging
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import (QCoreApplication, QEvent, QPoint, QPointF, QRect, Qt, QThread,
                            QTimer)
from PySide6.QtGui import QAction, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QDialog, QPushButton,
                               QSystemTrayIcon, QWidget)

from app.core import logger, paths, settings
from app.core.i18n import tr
from app.database import repo
from app.ui.audio_player import AudioPlayerWidget, safe_media_url
from app.ui.article_delegate import ARTICLE_TITLE_ROLE, ARTICLE_UNREAD_ROLE
from app.database.db import Database
from app.ui.dialogs.article_collections import DigestDialog, SavedSearchDialog
from app.ui.dialogs.rules import ArticleRulesDialog
from app.ui.dialogs.source_options import SourceOptionsDialog
from app.ui.dialogs.tags import TagAssignDialog, TagsDialog
from app.ui.main_window import DAILY_DIGEST_META_KEY, MainWindow, SOURCE_ROLE
from tests import FakeNetMonitor, insert_new_items


class NewFeaturesUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        tray = patch("app.ui.main_window.QSystemTrayIcon.isSystemTrayAvailable",
                     return_value=False)
        tray.start()
        self.addCleanup(tray.stop)
        messages = patch.object(QSystemTrayIcon, "showMessage")
        messages.start()
        self.addCleanup(messages.stop)
        koala_logger = logging.getLogger("koala")
        original_handlers = list(koala_logger.handlers)
        koala_logger.handlers = [logging.NullHandler()]
        self.addCleanup(setattr, koala_logger, "handlers", original_handlers)

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        database = Database(directory / "test.db")
        self.addCleanup(database.close)
        for patcher in (patch.object(paths, "DATA_DIR", directory),
                        patch.object(paths, "DB_PATH", directory / "test.db"),
                        patch.object(paths, "BACKUPS_DIR", directory / "backups"),
                        patch.object(paths, "SOUNDS_DIR", directory / "sounds"),
                        patch.object(paths, "ICONS_DIR", directory),
                        patch.object(paths, "CACHE_DIR", directory / "cache"),
                        patch.object(paths, "IMAGES_CACHE", directory / "cache" / "images"),
                        patch.object(paths, "SETTINGS_DIR", directory),
                        patch.object(paths, "CONFIG_PATH", directory / "config.json"),
                        patch.object(paths, "LOGS_DIR", directory),
                        patch.object(settings.SETTINGS, "_data", {}),
                        patch.object(settings.SETTINGS, "_config_snapshot", None),
                        patch.object(settings.SETTINGS, "_load_failed", False),
                        patch.object(repo, "DB", database),
                        patch("app.ui.main_window.NetMonitor", FakeNetMonitor),
                        patch("app.database.db.info")):
            patcher.start()
            self.addCleanup(patcher.stop)
        settings.SETTINGS._data.update(settings.DEFAULTS)
        settings.SETTINGS._data["daily_digest_enabled"] = False
        self.window = MainWindow()
        self.addCleanup(self._dispose_window)
        self.window.show()
        self.app.processEvents()
        self.source = repo.add_source("rss", "https://example.test/feed")
        self.items = insert_new_items(self.source, [
            {"guid": "a", "title": "Alpha news", "published": 300.0},
            {"guid": "b", "title": "Beta story", "published": 200.0},
            {"guid": "c", "title": "Gamma", "published": 100.0},
        ])
        self.window._refresh_sources()
        self.window._reload_items()

    def _dispose_window(self):
        window = self.window
        worker_names = (
            "_worker", "_opml_worker", "_backup_worker", "_article_worker",
            "_rules_worker", "_prune_worker", "_favicon_worker", "_avatar_worker",
            "_cache_clean_worker", "_fav_words_worker",
        )
        timers = (
            window._schedule_timer, window._auto_backup_timer, window._network_timer,
            window._cache_cleanup_timer, window._log_cleanup_timer, window._refresh_timer,
            window._daily_digest_timer, window._daily_digest_startup_timer,
        )

        def workers_settled():
            return (window._net_monitor is None
                    and window._audio_player is None
                    and window._video_player is None
                    and not window.viewer.is_loading_images
                    and all(getattr(window, name, None) is None for name in worker_names))

        with patch.object(window, "_start_refresh"):
            try:
                window._quitting = True
                for timer in timers:
                    timer.stop()
                window._close_video_player()
                window._close_audio_player()
                if (window._video_player is not None
                        and not isinstance(window._video_player, QWidget)):
                    window._video_player = None
                if (window._audio_player is not None
                        and not isinstance(window._audio_player, QWidget)):
                    window._audio_player = None
                window.viewer.stop_images()
                if window._net_monitor is not None:
                    window._net_monitor.cancel()
                    if (isinstance(window._net_monitor, QThread)
                            and window._net_monitor.isRunning()):
                        self.assertTrue(window._net_monitor.wait(2000),
                                        "network monitor did not stop")
                for name in worker_names:
                    worker = getattr(window, name, None)
                    if not isinstance(worker, QThread):
                        continue
                    cancel = getattr(worker, "cancel", None)
                    if callable(cancel):
                        cancel()
                    else:
                        worker.requestInterruption()
                    if worker.isRunning():
                        self.assertTrue(worker.wait(2000), f"{name} did not stop")
                window._quit_application()
                deadline = time.monotonic() + 3
                while not workers_settled():
                    self.app.processEvents()
                    if workers_settled():
                        break
                    if time.monotonic() >= deadline:
                        self.fail("MainWindow workers or queued callbacks did not settle")
                    QTest.qWait(10)
            finally:
                for timer in timers:
                    timer.stop()
                window.close()
                if workers_settled():
                    window.deleteLater()
                self.app.processEvents()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                self.app.processEvents()

    def _ids(self):
        return [value for row in range(self.window.items.rowCount())
                if (value := self.window.items.item(row, 0).data(SOURCE_ROLE)) is not None]

    def test_article_search_filters_titles(self):
        self.window.article_search_edit.setText("Beta")
        self.window._search_timer.stop()
        self.window._reload_items()
        self.assertEqual(self._ids(), [self.items[1]["id"]])
        self.window.article_search_edit.setText("100%")
        self.window._reload_items()
        self.assertEqual(self._ids(), [])

    def test_article_search_and_digest_can_be_disabled_independently(self):
        self.assertTrue(self.window.advanced_search_action.isVisible())
        self.assertFalse(self.window.daily_digest_action.isVisible())
        self.assertFalse(self.window._daily_digest_timer.isActive())
        self.window._open_article_search()
        self.assertIsInstance(self.window._article_feature_dialog, SavedSearchDialog)

        settings.SETTINGS.set("daily_digest_enabled", True)
        self.window._sync_article_features()
        self.assertTrue(self.window.daily_digest_action.isVisible())
        self.assertTrue(self.window._daily_digest_timer.isActive())
        self.assertTrue(self.window.advanced_search_action.isVisible())
        self.window._open_daily_digest()
        self.assertIsInstance(self.window._article_feature_dialog, DigestDialog)

        settings.SETTINGS.set("daily_digest_enabled", False)
        self.window._sync_article_features()
        self.app.processEvents()
        self.assertIsNone(self.window._article_feature_dialog)
        self.assertFalse(self.window.daily_digest_action.isVisible())
        self.assertFalse(self.window._daily_digest_timer.isActive())
        self.assertTrue(self.window.advanced_search_action.isVisible())

        settings.SETTINGS.set("article_search_enabled", False)
        self.window._sync_article_features()
        self.assertFalse(self.window.advanced_search_action.isVisible())
        self.window._open_article_search()
        self.assertIsNone(self.window._article_feature_dialog)

    def test_advanced_search_opens_article_in_normal_viewer_and_marks_read(self):
        self.window._open_article_search()
        dialog = self.window._article_feature_dialog
        self.assertIsInstance(dialog, SavedSearchDialog)
        dialog.query_edit.setText("Beta")
        dialog._search()
        dialog.table.setCurrentCell(0, 0)
        dialog._open_selected()
        self.assertEqual(self.window._current_item["id"], self.items[1]["id"])
        self.assertTrue(repo.get_item(self.items[1]["id"])["is_read"])
        self.assertIn("Beta story", self.window.viewer.toPlainText())
        for column in range(dialog.table.columnCount()):
            self.assertFalse(dialog.table.item(0, column).data(ARTICLE_UNREAD_ROLE))

    def test_manual_digest_refreshes_after_open_without_using_daily_marker(self):
        settings.SETTINGS.set("daily_digest_enabled", True)
        self.window._sync_article_features()
        dialog = self.window._open_daily_digest()
        self.assertIsInstance(dialog, DigestDialog)
        self.assertEqual(dialog.table.rowCount(), 4)
        self.assertIsNone(repo.DB.get_meta(DAILY_DIGEST_META_KEY))
        dialog.table.setCurrentCell(2, 0)
        dialog._open_selected()
        self.assertEqual(self.window._current_item["id"], self.items[1]["id"])
        self.assertTrue(repo.get_item(self.items[1]["id"])["is_read"])
        self.assertEqual(dialog.table.rowCount(), 3)
        self.assertIsNone(repo.DB.get_meta(DAILY_DIGEST_META_KEY))

    def test_automatic_digest_respects_time_and_daily_marker(self):
        settings.SETTINGS.set("daily_digest_enabled", True)
        settings.SETTINGS.set("daily_digest_time", "08:00")
        self.window._sync_article_features()
        with patch("app.ui.main_window.time.localtime",
                   return_value=SimpleNamespace(tm_hour=7, tm_min=59)), \
                patch("app.ui.main_window.date") as date_class:
            date_class.today.return_value.isoformat.return_value = "2026-11-27"
            self.window._check_daily_digest()
        self.assertIsNone(self.window._article_feature_dialog)
        self.assertIsNone(repo.DB.get_meta(DAILY_DIGEST_META_KEY))

        with patch("app.ui.main_window.time.localtime",
                   return_value=SimpleNamespace(tm_hour=8, tm_min=0)), \
                patch("app.ui.main_window.date") as date_class:
            date_class.today.return_value.isoformat.return_value = "2026-11-27"
            self.window._check_daily_digest()
            dialog = self.window._article_feature_dialog
            self.assertIsInstance(dialog, DigestDialog)
            self.assertEqual(repo.DB.get_meta(DAILY_DIGEST_META_KEY), "2026-11-27")
            with patch.object(dialog, "generate") as generate:
                self.window._check_daily_digest()
            generate.assert_not_called()

    def test_automatic_digest_marks_empty_day_and_stays_disabled_when_switched_off(self):
        settings.SETTINGS.set("daily_digest_enabled", True)
        settings.SETTINGS.set("daily_digest_time", "08:00")
        self.window._sync_article_features()
        repo.mark_items_read([item["id"] for item in self.items])
        with patch("app.ui.main_window.time.localtime",
                   return_value=SimpleNamespace(tm_hour=8, tm_min=0)), \
                patch("app.ui.main_window.date") as date_class, \
                patch.object(self.window, "_open_daily_digest") as open_digest:
            date_class.today.return_value.isoformat.return_value = "2026-11-27"
            self.window._check_daily_digest()
        open_digest.assert_not_called()
        self.assertEqual(repo.DB.get_meta(DAILY_DIGEST_META_KEY), "2026-11-27")

        settings.SETTINGS.set("daily_digest_enabled", False)
        self.window._sync_article_features()
        repo.DB.set_meta(DAILY_DIGEST_META_KEY, "2026-11-26")
        with patch.object(self.window, "_open_daily_digest") as open_digest:
            self.window._check_daily_digest()
        open_digest.assert_not_called()
        self.assertEqual(repo.DB.get_meta(DAILY_DIGEST_META_KEY), "2026-11-26")

    def test_article_sort_combo_changes_order_and_persists(self):
        self.window.article_sort_combo.setCurrentIndex(
            self.window.article_sort_combo.findData("date_asc"))
        self.assertEqual(self._ids(), [item["id"] for item in reversed(self.items)])
        self.assertEqual(settings.SETTINGS.get("article_sort"), "date_asc")

    def test_typography_and_separator_apply_after_settings_save_without_restart(self):
        fonts = {
            "interface": {"family": "Courier New", "size": 19, "color": "#123456",
                          "bold": True, "italic": True},
            "list_title": {"family": "Segoe UI", "size": 17, "color": "#654321",
                           "bold": False, "italic": True},
            "list_meta": {"family": "Consolas", "size": 11, "color": "#456789",
                          "bold": None, "italic": None},
            "source_name": {"family": "Tahoma", "size": 15, "color": "#56789a",
                            "bold": True, "italic": True},
            "status": {"family": "Tahoma", "size": 15, "color": "#7c3aed",
                       "bold": True, "italic": False},
            "article_title": {"family": "Georgia", "size": 28, "color": "#112233",
                              "bold": True, "italic": None},
            "article_body": {"family": "Verdana", "size": 16, "color": "#223344",
                             "bold": False, "italic": False},
            "article_meta": {"family": "Consolas", "size": 11, "color": "#334455",
                             "bold": False, "italic": False},
        }

        def save():
            dialog = self.app.activeModalWidget()
            self.assertIsNotNone(dialog)
            for role, value in fonts.items():
                dialog.typography_editor.set_role(role, value)
            dialog.separator_palette.setColor("#abcdef")
            dialog.article_selection_palette.setColor("#123456")
            dialog.accept()

        with patch("app.ui.main_window.QMessageBox.information"), \
                patch.object(self.window, "_start_refresh"):
            QTimer.singleShot(0, save)
            self.window._open_settings()

        for role, value in fonts.items():
            self.assertEqual(settings.SETTINGS.get(f"fonts.{role}"), value)
        self.assertEqual(settings.SETTINGS.get("separator_color"), "#abcdef")
        self.assertEqual(settings.SETTINGS.get("article_selection_color"), "#123456")
        app_font = self.app.font()
        self.assertEqual(app_font.family(), "Courier New")
        self.assertEqual(app_font.pixelSize(), 19)
        self.assertTrue(app_font.bold())
        self.assertTrue(app_font.italic())
        sheet = self.app.styleSheet()
        self.assertIn('font-family: "Courier New"; font-size: 19px;', sheet)
        self.assertIn('QLabel#heading { font-family: "Courier New"; font-size: 21px;', sheet)
        self.assertIn('font-family: "Segoe UI"; font-size: 16px;', sheet)
        self.assertIn("QFrame#headerRowSeparator", sheet)
        self.assertIn("background: #abcdef;", sheet)
        selected = sheet.split("QTableWidget#itemsList::item:selected", 1)[1].split("}", 1)[0]
        self.assertIn("background: #123456;", selected)
        self.assertIn("color: #ffffff;", selected)
        self.assertIn("color: #7c3aed;", self.window.unread_label.text())
        self.assertEqual(self.window.sources.item(0, 1).font().family(), "Tahoma")
        self.assertEqual(self.window.sources.item(0, 1).font().pixelSize(), 15)
        self.assertTrue(self.window.sources.item(0, 1).font().bold())
        self.assertTrue(self.window.sources.item(0, 1).font().italic())

        row = self._ids().index(self.items[1]["id"])
        item = self.window.items.item(row, 0)
        self.assertEqual(item.data(ARTICLE_TITLE_ROLE), "Beta story")
        self.assertIn("example.test", self.window.items.item(row, 2).text())
        self.assertTrue(self.window.items.item(row, 3).text())
        self.assertTrue(item.data(ARTICLE_UNREAD_ROLE))
        self.assertEqual(item.font().bold(), app_font.bold())
        self.window.items.setCurrentCell(row, 0)
        self.app.processEvents()
        self.assertFalse(item.data(ARTICLE_UNREAD_ROLE))
        markup = self.window.viewer.toHtml()
        self.assertIn("font-family:'Georgia'", markup)
        self.assertIn("font-family:'Consolas'", markup)
        self.assertIn("color:#112233", markup)
        self.assertIn("color:#334455", markup)

    def test_bookmarks_scope_and_toggle_button(self):
        item_id = self.items[1]["id"]
        self.window.items.setCurrentCell(self._ids().index(item_id), 0)
        QTest.mouseClick(self.window.bookmark_button, Qt.MouseButton.LeftButton)
        self.assertTrue(repo.get_item(item_id)["is_bookmarked"])
        QTest.mouseClick(self.window.bookmarks_items_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self._ids(), [item_id])
        self.window.items.setCurrentCell(self._ids().index(item_id), 0)
        QTest.mouseClick(self.window.mark_unread_button, Qt.MouseButton.LeftButton)
        self.assertFalse(repo.get_item(item_id)["is_read"])

    def test_grouping_inserts_headers_without_breaking_article_rows(self):
        self.window.article_group_combo.setCurrentIndex(
            self.window.article_group_combo.findData("source"))
        source_name = repo.get_source(self.source)["name"]
        self.assertEqual(self.window.items.item(0, 0).text(), source_name)
        self.assertEqual(self.window.items.rowSpan(0, 0), 1)
        self.assertEqual(self.window.items.columnSpan(0, 0), 4)
        self.assertEqual(len(self._ids()), 3)
        self.assertIsNone(self.window.items.item(0, 0).data(SOURCE_ROLE))
        self.assertIn(source_name, self.window.items.item(1, 2).text())

    def test_keyboard_shortcut_actions_are_registered(self):
        self.assertEqual(self.window.search_action.shortcut().toString(), "Ctrl+F")
        self.assertEqual(self.window.next_item_action.shortcut().toString(), "Ctrl+Down")
        self.assertEqual(self.window.refresh_action.shortcut().toString(), "Ctrl+R")
        with patch.object(MainWindow, "_focus_article_search") as focus:
            self.window.search_action.trigger()
            focus.assert_called_once()

    def test_next_unread_action_skips_read_items(self):
        repo.mark_items_read([self.items[1]["id"]])
        self.window._reload_items()
        self.window.items.setCurrentCell(0, 0)
        self.window.next_unread_action.trigger()
        self.assertEqual(self.window._current_item["id"], self.items[2]["id"])

    def test_next_unread_action_wraps_to_an_earlier_unread_item(self):
        repo.mark_items_read([self.items[1]["id"], self.items[2]["id"]])
        self.window._reload_items()
        self.window.items.setCurrentCell(1, 0)
        self.window.next_unread_action.trigger()
        self.assertEqual(self.window._current_item["id"], self.items[0]["id"])

    def test_next_unread_action_without_selection_and_with_no_unread_items(self):
        self.window.next_unread_action.trigger()
        self.assertEqual(self.window._current_item["id"], self.items[0]["id"])
        repo.mark_items_read([item["id"] for item in self.items])
        self.window._reload_items()
        self.window.items.setCurrentCell(0, 0)
        current = self.window._current_item
        self.window.next_unread_action.trigger()
        self.assertIs(self.window._current_item, current)

    def test_next_unread_action_is_available_in_the_view_menu_and_under_article(self):
        action = self.window.next_unread_action
        self.assertIn(action, self.window.view_menu.actions())
        self.assertIsNone(self.window.findChild(QWidget, "nextUnreadHeaderButton"))
        self.assertEqual(self.window.next_unread_button.text(), action.text())
        self.assertIs(self.window.next_unread_button.parentWidget(), self.window._viewer_panel)
        self.window.resize(self.window.minimumWidth(), self.window.minimumHeight())
        self.app.processEvents()
        self.assertGreaterEqual(self.window.next_unread_button.width(),
                                self.window.next_unread_button.sizeHint().width())
        self.assertGreater(self.window.next_unread_button.y(), self.window.open_button.y())
        with patch.object(MainWindow, "_select_next_unread_item") as select:
            self.window.next_unread_button.click()
            select.assert_called_once()
        self.window.items.setCurrentCell(0, 0)
        action.trigger()
        self.assertEqual(self.window._current_item["id"], self.items[1]["id"])

    def test_next_unread_action_loads_more_pages_until_it_finds_an_unread_item(self):
        from app.ui.main_window import PAGE_SIZE
        entries = [{"guid": f"extra-{index}", "title": f"Extra {index}",
                    "published": float(1000 - index)} for index in range(PAGE_SIZE)]
        inserted = insert_new_items(self.source, entries)
        older_id = self.items[0]["id"]
        repo.mark_items_read([item["id"] for item in inserted])
        repo.mark_items_read([self.items[1]["id"], self.items[2]["id"]])
        self.window._reload_items()
        self.assertEqual(self.window.items.rowCount(), PAGE_SIZE)
        self.assertTrue(self.window.more_button.isVisible())
        self.window.items.setCurrentCell(self.window.items.rowCount() - 1, 0)
        self.window.next_unread_action.trigger()
        self.assertEqual(self.window._current_item["id"], older_id)
        self.assertFalse(self.window.more_button.isVisible())



    def test_header_has_no_more_or_overflow_menu(self):
        header = self.window.header_scroll.widget()
        hidden_names = {"Ещё", "More", "...", "…"}
        for button in header.findChildren(QPushButton):
            self.assertNotIn(button.text().strip(), hidden_names)
        for menu in (self.window.file_menu, self.window.view_menu, self.window.tools_menu):
            for action in menu.actions():
                self.assertNotIn(action.text().strip(), hidden_names)
        self.assertIsNone(header.findChild(QAction, "headerMoreAction"))

    def test_header_compact_mode_keeps_labels_names_icons_and_tooltips(self):
        self.window.resize(900, 600)
        self.app.processEvents()
        self.assertTrue(self.window._header_compact)
        for button in self.window._compact_header_buttons:
            with self.subTest(button=button.objectName()):
                full_text = str(button.property("headerFullText"))
                self.assertTrue(full_text)
                self.assertEqual(button.text(), full_text)
                self.assertEqual(button.accessibleName(), full_text)
                self.assertFalse(button.icon().isNull())
                self.assertTrue(button.toolTip())

        self.window.resize(1600, 600)
        self.app.processEvents()
        self.assertTrue(self.window._header_compact)
        self.assertEqual(self.window.header_scroll.horizontalScrollBar().maximum(), 0)
        self.assertEqual(self.window.header_scroll.verticalScrollBar().maximum(), 0)

        self.window.resize(1920, 600)
        self.app.processEvents()
        self.assertFalse(self.window._header_compact)
        for button in self.window._compact_header_buttons:
            with self.subTest(button=button.objectName()):
                full_text = str(button.property("headerFullText"))
                self.assertEqual(button.text(), full_text)
                self.assertEqual(button.accessibleName(), full_text)
                self.assertTrue(button.toolTip())

    def test_scope_buttons_show_the_selected_filter(self):
        cases = (
            ("all", self.window.all_items_button),
            ("unread", self.window.unread_button),
            ("priority", self.window.priority_items_button),
            ("favorites", self.window.favorite_items_button),
            ("bookmarks", self.window.bookmarks_items_button),
        )
        buttons = [button for _, button in cases]
        for scope, selected in cases:
            with self.subTest(scope=scope):
                selected.click()
                self.assertEqual([button.isChecked() for button in buttons],
                                 [button is selected for button in buttons])

    def test_network_label_shortens_without_losing_accessible_text(self):
        self.window.resize(900, 600)
        self.app.processEvents()
        self.assertTrue(self.window._header_compact)
        self.assertEqual(self.window.network_label.text(), tr("net_online_short"))
        self.assertNotEqual(self.window.network_label.accessibleName(),
                            self.window.network_label.text())

        self.window.resize(1920, 600)
        self.app.processEvents()
        self.assertFalse(self.window._header_compact)
        self.assertNotEqual(self.window.network_label.text(), tr("net_online_short"))
        self.assertEqual(self.window.network_label.accessibleName(),
                         self.window.network_label.text())

    def test_offline_mode_blocks_refresh_dispatch(self):
        with patch.object(self.window, "_close_video_player") as close_video, \
                patch.object(self.window, "_close_audio_player") as close_audio:
            self.window.offline_action.trigger()
            close_video.assert_called_once_with()
            close_audio.assert_called_once_with()
        self.assertTrue(settings.SETTINGS.get("offline_mode"))
        self.window._pending_refresh = {self.source: True}
        with patch("app.ui.main_window.RefreshWorker") as worker:
            self.window._network_online = True
            self.window._dispatch_refresh()
            worker.assert_not_called()
        self.window.offline_action.trigger()
        self.assertFalse(settings.SETTINGS.get("offline_mode"))

    def test_retention_prunes_after_refresh_in_background(self):
        settings.SETTINGS.set("retention_max_per_source", 1)
        with patch("app.ui.main_window.PruneWorker") as worker_type:
            self.window._refresh_finished()
            worker_type.assert_called_once_with(
                0, 1, self.window, preserve_bookmarks=True)
            worker_type.return_value.start.assert_called_once_with()
        self.window._prune_worker = None

    def test_retention_retries_when_requested_during_pruning(self):
        settings.SETTINGS.set("retention_days", 2)
        with patch("app.ui.main_window.PruneWorker") as worker_type:
            self.window._prune_if_configured()
            self.window._prune_if_configured()
            self.assertEqual(worker_type.call_count, 1)
            self.assertTrue(self.window._prune_retry)
            self.window._prune_worker_finished()
            self.app.processEvents()
            self.assertEqual(worker_type.call_count, 2)
            self.assertEqual(worker_type.return_value.start.call_count, 2)
            self.assertFalse(self.window._prune_retry)
        self.window._prune_worker = None

    def test_auto_mark_read_on_scroll_marks_visible_articles(self):
        settings.SETTINGS.set("auto_mark_read_on_scroll", True)
        self.window._mark_visible_items_read()
        self.assertTrue(all(repo.get_item(item["id"])["is_read"] for item in self.items))

    def test_auto_mark_read_ignores_rows_clipped_by_viewport(self):
        settings.SETTINGS.set("auto_mark_read_on_scroll", True)
        ids = self._ids()
        viewport = self.window.items.viewport().rect()
        visible = QRect(0, viewport.top(), 100, 20)
        clipped = QRect(0, viewport.bottom() - 5, 100, 20)

        def visible_rect(item):
            row = self.window.items.row(item)
            return clipped if row == 2 else visible

        with patch.object(self.window.items, "visualItemRect",
                          side_effect=visible_rect):
            self.window._mark_visible_items_read()
        self.assertTrue(repo.get_item(ids[0])["is_read"])
        self.assertTrue(repo.get_item(ids[1])["is_read"])
        self.assertFalse(repo.get_item(ids[2])["is_read"])

    def test_mouse_wheel_steps_through_articles_when_auto_read_enabled(self):
        settings.SETTINGS.set("auto_mark_read_on_scroll", True)
        ids = self._ids()
        self.assertGreaterEqual(len(ids), 2)
        self.window.items.setCurrentCell(0, 0)
        self.app.processEvents()
        self.assertTrue(repo.get_item(ids[0])["is_read"])

        def wheel(delta_y):
            event = QWheelEvent(
                QPointF(10, 10), QPointF(10, 10), QPoint(0, 0), QPoint(0, delta_y),
                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.ScrollUpdate, False)
            QApplication.sendEvent(self.window.items.viewport(), event)

        wheel(-120)
        self.app.processEvents()
        self.assertEqual(self.window.items.currentRow(), 1)
        self.assertTrue(repo.get_item(ids[1])["is_read"])
        wheel(120)
        self.app.processEvents()
        self.assertEqual(self.window.items.currentRow(), 0)

    def test_visible_mark_read_moves_selection_when_current_left_viewport(self):
        settings.SETTINGS.set("auto_mark_read_on_scroll", True)
        ids = self._ids()
        self.window.items.setCurrentCell(0, 0)
        self.app.processEvents()
        viewport = self.window.items.viewport().rect()

        def visible_rect(item):
            if self.window.items.row(item) == 2:
                return viewport
            return QRect(0, -1000, 10, 10)

        with patch.object(self.window.items, "visualItemRect", side_effect=visible_rect):
            self.window._mark_visible_items_read()
        self.assertEqual(self.window.items.currentRow(), 2)
        self.assertTrue(repo.get_item(ids[2])["is_read"])

    def test_rules_dialog_returns_normalized_values(self):
        dialog = ArticleRulesDialog([
            {"pattern": "Beta", "match_field": "title", "action": "bookmark", "enabled": 1},
        ], [{"id": self.source, "name": "Feed"}])
        self.addCleanup(dialog.close)
        values = dialog.values()
        self.assertEqual(len(values), 1)
        self.assertEqual(values[0]["action"], "bookmark")
        self.assertEqual(values[0]["match_field"], "title")
        self.assertEqual(values[0]["sort_order"], 0)

    def test_tags_dialogs_return_names_and_selected_ids(self):
        repo.replace_tags([{"name": "Work", "color": "#abcdef"}])
        tag_id = repo.list_tags()[0]["id"]
        dialog = TagsDialog([{"id": tag_id, "name": "Work", "color": "#abcdef"}])
        self.addCleanup(dialog.close)
        self.assertEqual(dialog.values()[0]["name"], "Work")
        assign = TagAssignDialog(repo.list_tags(), [tag_id])
        self.addCleanup(assign.close)
        self.assertEqual(assign.values(), [tag_id])

    def test_tag_filter_combo_filters_article_list(self):
        repo.replace_tags([{"name": "Work", "color": "#abcdef"}])
        tag_id = repo.list_tags()[0]["id"]
        repo.set_item_tags(self.items[0]["id"], [tag_id])
        self.window._refresh_tag_filter_combo()
        index = self.window.tag_filter_combo.findData(tag_id)
        self.assertGreaterEqual(index, 0)
        self.window.tag_filter_combo.setCurrentIndex(index)
        self.assertEqual(self._ids(), [self.items[0]["id"]])
        self.window.tag_filter_combo.setCurrentIndex(0)
        self.assertEqual(len(self._ids()), 3)

    def test_export_article_writes_html_file(self):
        self.window.items.setCurrentCell(0, 0)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "article.html"
            with patch("app.ui.main_window.QFileDialog.getSaveFileName",
                       return_value=(str(target), "")):
                self.window._export_article()
            self.assertIn("<html", target.read_text(encoding="utf-8"))

    def test_print_article_uses_print_dialog(self):
        self.window.items.setCurrentCell(0, 0)
        with patch("app.ui.main_window.QPrintDialog") as dialog, patch.object(
                self.window.viewer, "print_") as print_article:
            dialog.return_value.exec.return_value = QDialog.DialogCode.Accepted
            self.window._print_article()
            print_article.assert_called_once()

    def test_find_in_article_selects_match(self):
        with patch.object(self.window, "_request_full_text"):
            self.window.items.setCurrentCell(0, 0)
            self.app.processEvents()
        self.assertTrue(self.window.find_action.isEnabled())
        self.window.viewer.setPlainText("Alpha Beta Gamma")
        self.window.viewer_find_edit.setText("Beta")
        self.window._find_in_article()
        self.assertEqual(self.window.viewer.textCursor().selectedText(), "Beta")
        self.window.find_action.trigger()
        self.assertFalse(self.window.viewer_find_edit.isHidden())
        self.window.find_action.trigger()
        self.assertTrue(self.window.viewer_find_edit.isHidden())

    def test_auto_backup_timer_follows_saved_schedule(self):
        settings.SETTINGS.set("auto_backup_enabled", True)
        settings.SETTINGS.set("auto_backup_interval_days", 2)
        folder = paths.BACKUPS_DIR
        folder.mkdir(parents=True, exist_ok=True)
        recent = folder / "koala_auto_backup_20260101_000000.db"
        recent.write_bytes(b"backup")
        now = time.time()
        os.utime(recent, (now, now))
        self.window._schedule_auto_backup()
        self.addCleanup(self.window._auto_backup_timer.stop)
        self.assertTrue(self.window._auto_backup_timer.isActive())
        self.assertGreater(self.window._auto_backup_timer.remainingTime(), 0)
        settings.SETTINGS.set("auto_backup_enabled", False)
        self.window._schedule_auto_backup()
        self.assertFalse(self.window._auto_backup_timer.isActive())

    def test_auto_backup_starts_backup_with_generated_target(self):
        settings.SETTINGS.set("auto_backup_enabled", True)
        target = paths.BACKUPS_DIR / "koala_backup_next.db"
        def start_backup(mode, path, parent):
            self.window._backup_worker = object()

        with patch.object(paths, "copy_db_backup_target", return_value=target) as make_target, \
                patch.object(self.window, "_database_idle", return_value=True), \
                patch.object(self.window, "_start_backup", side_effect=start_backup) as start:
            self.window._run_auto_backup()
            make_target.assert_called_once_with("koala_auto_backup")
            start.assert_called_once_with("backup", target, self.window)
            self.assertTrue(self.window._auto_backup_in_progress)
        self.window._auto_backup_in_progress = False
        self.window._backup_worker = None

    def test_auto_backup_status_uses_localized_scheduled_messages(self):
        from PySide6.QtWidgets import QMessageBox

        for result, error, expected in ((paths.BACKUPS_DIR / "done.db", None, "backup_scheduled"),
                                        (None, "backup_failed", "backup_scheduled_error")):
            with self.subTest(expected=expected), \
                    patch.object(self.window, "_prune_auto_backups"), \
                    patch.object(QMessageBox, "critical"):
                worker = SimpleNamespace(mode="backup", result=result, error=error,
                                         cancelled=False, safety_path=None,
                                         deleteLater=MagicMock())
                progress = MagicMock()
                progress.parentWidget.return_value = self.window
                self.window._backup_worker = worker
                self.window._backup_progress = progress
                self.window._auto_backup_in_progress = True
                self.window._backup_finished()
                self.assertEqual(self.window.statusBar().currentMessage(), tr(expected))
        self.assertFalse(self.window._maintenance)

    def test_auto_backup_prunes_to_configured_count(self):
        folder = paths.BACKUPS_DIR
        folder.mkdir(parents=True, exist_ok=True)
        now = time.time()
        kept = []
        for index in range(5):
            path = folder / f"koala_auto_backup_2026010{index}_000000.db"
            path.write_bytes(b"backup")
            os.utime(path, (now + index, now + index))
            kept.append(path)
        manual = folder / "koala_backup_manual.db"
        manual.write_bytes(b"manual")
        settings.SETTINGS.set("auto_backup_keep", 2)
        self.window._prune_auto_backups()
        remaining = sorted(folder.glob("koala_auto_backup_*.db"))
        self.assertEqual(remaining, kept[-2:])
        self.assertTrue(manual.is_file())

    def test_podcast_player_uses_only_safe_http_enclosures(self):
        self.assertTrue(safe_media_url("https://cdn.example.com/a.mp3").isValid())
        self.assertIsNone(safe_media_url("file:///etc/passwd"))
        self.assertIsNone(safe_media_url("https://user:pass@cdn.example.com/a.mp3"))
        player = AudioPlayerWidget({
            "id": 1, "title": "Episode",
            "enclosure_url": "https://cdn.example.com/a.mp3",
        })
        self.addCleanup(player.close_player)
        self.assertEqual(player.objectName(), "podcastPlayerWidget")
        self.assertTrue(player.play_button.isEnabled())

    def test_play_podcast_embeds_player_and_close_stops_it(self):
        inserted = insert_new_items(self.source, [{
            "guid": "pod", "title": "Podcast episode",
            "enclosure_url": "https://cdn.example.com/a.mp3",
            "enclosure_type": "audio/mpeg",
        }])[0]
        self.window._current_item = repo.get_item(inserted["id"])
        with patch("app.ui.main_window.AudioPlayerWidget") as player_class, \
                patch.object(self.window.video_host_layout, "addWidget"):
            player = player_class.return_value
            player.item_id = inserted["id"]
            self.window._play_podcast()
            self.assertIs(self.window._audio_player, player)
            self.assertTrue(self.window.video_host.isVisible())
            self.window._close_audio_player()
            player.close_player.assert_called_once()

    def test_source_options_dialog_values_and_window_save(self):
        dialog = SourceOptionsDialog("interval", {"refresh_interval_min": 15})
        self.addCleanup(dialog.close)
        dialog.interval_spin.setValue(30)
        self.assertEqual(dialog.values(), {"refresh_interval_min": 30})
        self.window.sources.selectRow(0)
        with patch("app.ui.main_window.SourceOptionsDialog") as editor:
            editor.return_value.exec.return_value = QDialog.DialogCode.Accepted
            editor.return_value.values.return_value = {"refresh_interval_min": 45}
            self.window._edit_source_options("interval")
        self.assertEqual(repo.get_source_options(self.source)["refresh_interval_min"], 45)
        texts = [action.text() for action in self.window._build_sources_context_menu().actions()]
        self.assertIn(tr("ctx_interval"), texts)
        self.assertIn(tr("ctx_auth"), texts)

    def test_log_cleanup_runs_periodically_and_stops_on_shutdown(self):
        timer = self.window._log_cleanup_timer
        self.assertEqual(timer.interval(),
                         logger.LOG_CLEANUP_INTERVAL_DAYS * 24 * 60 * 60 * 1000)
        self.assertTrue(timer.isActive())
        with patch("app.ui.main_window.logger.cleanup_old_logs", return_value=2) as cleanup, \
                patch("app.ui.main_window.logger.info") as info:
            self.window._cleanup_old_logs()
        cleanup.assert_called_once_with()
        info.assert_called_once()
        self.window.shutdown()
        self.assertFalse(timer.isActive())

    def test_rule_editor_saves_through_window(self):
        rules = [{"pattern": "Alpha", "match_field": "title", "action": "mark_read",
                  "enabled": 1, "sort_order": 0}]
        with patch("app.ui.main_window.ArticleRulesDialog") as dialog, \
                patch("app.ui.main_window.RulesApplyWorker") as worker:
            dialog.return_value.exec.return_value = QDialog.DialogCode.Accepted
            dialog.return_value.values.return_value = rules
            self.window._edit_rules()
            worker.return_value.start.assert_called_once_with()
            self.assertIs(self.window._rules_worker, worker.return_value)
            self.assertEqual(self.window.statusBar().currentMessage(), tr("rules_applying"))
        self.window._rules_worker = None
        self.assertEqual(len(repo.list_rules()), 1)
        self.assertEqual(repo.list_rules()[0]["pattern"], "Alpha")


if __name__ == "__main__":
    unittest.main()
