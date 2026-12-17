import io
import json
import logging
import os
import sys
import tempfile
import threading
import time
import unittest
from copy import deepcopy
from datetime import date, datetime
from unittest.mock import call, patch

# Local test servers use loopback addresses; the production SSRF guard is
# exercised separately in test_http_client.py with an explicit override.
_private_http = patch.dict(os.environ, {"KOALA_ALLOW_PRIVATE_HTTP": "1"})


def setUpModule():
    _private_http.start()


def tearDownModule():
    _private_http.stop()
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlsplit

from aiohttp import ClientSession

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import (QBuffer, QIODevice, QItemSelectionModel, QMimeData, QPoint,
                            Qt, QThread, QTimer, QUrl, Signal)
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QImage, QPalette, QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QDialogButtonBox, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QLayout, QMenuBar, QMessageBox, QStyle, QStyleOptionViewItem, QSystemTrayIcon, QWidget,
)

from app.core import logger, paths

# Importing settings must not read the user's configuration during test collection.
with tempfile.TemporaryDirectory() as import_directory:
    with patch.object(paths, "SETTINGS_DIR", Path(import_directory)), \
            patch.object(paths, "CONFIG_PATH", Path(import_directory) / "config.json"):
        from app.core import settings
from app.core.article_columns import (
    ARTICLE_COLUMN_COUNT, DEFAULT_ARTICLE_COLUMNS, TITLE_COLUMN,
)
from app.core.i18n import error_text, tr
from app.core.source_columns import DEFAULT_SOURCE_COLUMNS, NAME_COLUMN
from app.database import repo
from app.database.db import Database, DatabaseError
from app.parsers.opml import build_opml, parse_opml
from app.parsers.platforms import (Candidate, CHEAPSHARK_DEALS_URL, GAME_DEALS_KIND,
                                   ITCH_SALES_URL, PLATFORMS, TWITCH_DROPS_KIND,
                                   TWITCH_DROPS_URL, convert_url)
from app.services.feed_updater import CheckResult
from app.ui.article_delegate import ARTICLE_UNREAD_ROLE, ArticleItemDelegate
from app.ui.dialogs.add_source import AddSourceDialog
from app.ui.main_window import (ARTICLE_GROUP_ROLE, MainWindow, PAGE_SIZE, SORT_ROLE,
                                SOURCE_ROLE, _NameDialog, _short_date)
from app.ui.settings import SettingsDialog
from app.ui.theme import status_colors
from app.ui.viewer import format_date
from tests import FakeNetMonitor, check_history, favorite_word, insert_new_items, source_total


class _DropEvent:
    """Minimal QDropEvent stand-in for window-level drop tests."""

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


FEED = b'''<rss version="2.0"><channel><title>Local feed</title>
<item><guid>first</guid><title>First article</title>
<link>https://example.test/article</link><description>Article body</description></item>
</channel></rss>'''


class FeedHandler(BaseHTTPRequestHandler):
    # Keep-alive HTTP/1.1 avoids closing the loopback socket right after the
    # response; an immediate close can reset/time out the client on Windows.
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.server.arrived.set()
        self.server.release.wait(timeout=5)
        self.server.requests.append(self.headers.get("If-None-Match"))
        if self.server.fail:
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.headers.get("If-None-Match") == '"v1"':
            self.send_response(304)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/rss+xml")
        self.send_header("ETag", '"v1"')
        self.send_header("Content-Length", str(len(FEED)))
        self.end_headers()
        try:
            self.wfile.write(FEED)
        except OSError:
            pass

    def log_message(self, format, *args):
        pass


ARTICLE_HTML = ('<html><head><meta charset="utf-8"><title>Complete article</title></head>'
                '<body><nav>Navigation menu</nav><article><h1>Complete article</h1>'
                '<p>' + 'Complete article body about a koala, with details and useful information. ' * 15
                + '</p></article><script>unsafe_script()</script></body></html>').encode('utf-8')


def image_bytes(color="blue", width=320, height=160):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "PNG")
    return bytes(buffer.data())


class ArticleHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.server.requests.append(self.path)
        if self.path in {"/slow", "/slow-image"}:
            self.server.arrived.set()
            self.server.release.wait(timeout=5)
        status, body, content_type = self.server.pages.get(self.path, (404, b"missing", "text/plain"))
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def log_message(self, format, *args):
        pass


def wait_until(predicate, timeout=5000):
    deadline = time.monotonic() + timeout / 1000
    while not predicate() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)  # Release the GIL for Python work in Qt threads.
    return bool(predicate())


class MainWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        tray_patcher = patch("app.ui.main_window.QSystemTrayIcon.isSystemTrayAvailable",
                             return_value=False)
        tray_patcher.start()
        self.addCleanup(tray_patcher.stop)
        message_patcher = patch.object(QSystemTrayIcon, "showMessage")
        self.tray_messages = message_patcher.start()
        self.addCleanup(message_patcher.stop)

        # Keep the process-wide "koala" logger from opening koala.log inside the
        # per-test temp directory (update_size_limit() -> logger._build()).  A
        # NullHandler short-circuits _build(), avoiding a locked file that would
        # break TemporaryDirectory.cleanup() on Windows (WinError 32).
        koala_logger = logging.getLogger("koala")
        original_handlers = list(koala_logger.handlers)
        koala_logger.handlers = [logging.NullHandler()]
        self.addCleanup(setattr, koala_logger, "handlers", original_handlers)

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        database = Database(directory / "test.db")
        self.database = database
        test_logger = logging.Logger("test_main_window")
        test_logger.addHandler(logging.NullHandler())
        original_request = ClientSession._request

        async def local_request(session, method, url, *args, **kwargs):
            address = urlsplit(str(url))
            if address.scheme != "http" or address.hostname != "127.0.0.1":
                raise AssertionError(f"External HTTP request blocked: {url}")
            return await original_request(session, method, url, *args, **kwargs)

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
                        patch.object(logger, "_log", test_logger),
                        patch.object(settings.SETTINGS, "_data", deepcopy(settings.DEFAULTS)),
                        patch.object(settings.SETTINGS, "_config_snapshot", None),
                        patch.object(settings.SETTINGS, "_load_failed", False),
                        patch.object(repo, "DB", database),
                        patch.object(ClientSession, "_request", new=local_request),
                        patch("app.ui.main_window.NetMonitor", FakeNetMonitor),
                        patch("app.database.db.info")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(database.close)
        settings.SETTINGS._data["daily_digest_enabled"] = False
        self.favicon_patcher = patch.object(MainWindow, "_request_favicons")
        self.favicon_patcher.start()
        self.addCleanup(self.favicon_patcher.stop)
        self.avatar_patcher = patch.object(MainWindow, "_request_avatars")
        self.avatar_patcher.start()
        self.addCleanup(self.avatar_patcher.stop)
        self.window = MainWindow()
        self.addCleanup(self._close_window)
        self.window.show()
        self.app.processEvents()

    def _close_window(self):
        self._dispose_window(self.window)

    def _new_window(self, *, show=True):
        window = MainWindow()
        self.addCleanup(self._dispose_window, window)
        if show:
            window.show()
            self.app.processEvents()
        return window

    def _dispose_window(self, window):
        # Drain queued startup callbacks before restoring the temporary repository.
        with patch.object(window, "_start_refresh"):
            window._quit_application()
            self.app.processEvents()
            self.assertTrue(wait_until(lambda: window._net_monitor is None
                                       and window._worker is None and window._opml_worker is None
                                       and window._backup_worker is None
                                       and window._article_worker is None and window._favicon_worker is None
                                       and not window.viewer.is_loading_images))
            window._schedule_timer.stop()
            self.app.processEvents()
            self.assertIsNone(window._worker)

    def _new_tray_window(self):
        # Keep a real Qt tray object and actions, but never display a native icon.
        for patcher in (patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True),
                        patch.object(QSystemTrayIcon, "supportsMessages", return_value=True),
                        patch.object(QSystemTrayIcon, "show"),
                        patch.object(QSystemTrayIcon, "setVisible"),
                        patch.object(QSystemTrayIcon, "isVisible", return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        window = self._new_window()
        self.assertIsNotNone(window._tray)
        return window

    def test_full_reset_closes_stale_settings_dialog(self):
        self.assertTrue(settings.SETTINGS.set("check_interval_min", 37))
        dialog = SettingsDialog(self.window)
        self.addCleanup(dialog.close)
        dialog.check_interval_min_spin.setValue(99)
        worker = Mock()
        worker.mode = "reset_all"
        worker.result = paths.BACKUPS_DIR / "before-reset.db"
        worker.error = None
        worker.cancelled = False
        worker.safety_path = None
        self.window._backup_worker = worker
        self.window._backup_progress = Mock()
        self.window._backup_progress.parentWidget.return_value = dialog
        with patch.object(QMessageBox, "information"), \
                patch.object(QMessageBox, "critical") as critical, \
                patch.object(self.window, "_apply_windows_autostart", return_value=(True, None)):
            self.window._backup_finished()
        critical.assert_not_called()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        self.assertEqual(settings.SETTINGS.get("check_interval_min"), 15)

    def test_language_change_retranslates_static_ui_rows_and_viewer(self):
        settings.SETTINGS._data["fetch_full_text"] = False
        source_id = repo.add_source("rss", "https://example.test/language", "Language")
        insert_new_items(source_id, [{
            "guid": "language", "title": "Language article",
            "published": datetime(2026, 1, 2, 12, 0).timestamp(),
        }])
        self.window._reload_items()
        self.window.items.setCurrentCell(0, 0)
        previous_date = self.window.items.item(0, 3).text()
        with patch.object(self.window, "_request_full_text"), \
                patch.object(QMessageBox, "information"):
            self.window._set_language("en")
        self.assertEqual(self.window.windowTitle(), tr("window_title"))
        self.assertEqual(self.window.file_menu.title(), tr("menu_file"))
        self.assertEqual(self.window.items.horizontalHeaderItem(0).text(),
                         tr("articles_column_title"))
        self.assertEqual(self.window.all_items_button.text(), tr("chip_all"))
        self.assertEqual(self.window.article_sort_combo.itemText(0), tr("sort_date_desc"))
        self.assertEqual(self.window._source_filter_label.text(), tr("source_filter_label"))
        self.assertEqual(self.window.main_tabs.tabText(1), tr("source_articles_title"))
        self.assertEqual(self.window.main_tabs.tabText(2), tr("articles_title"))
        self.assertEqual(self.window.main_tabs.tabText(2), "All articles")
        self.assertNotEqual(self.window.items.item(0, 3).text(), previous_date)
        self.assertIn(datetime(2026, 1, 2, 12, 0).strftime(tr("date_format")),
                      self.window.viewer.toHtml())

    def test_tray_menu_is_retranslated_without_replacing_theme_or_language_actions(self):
        window = self._new_tray_window()
        theme_actions = dict(window._theme_actions)
        language_actions = dict(window._language_actions)
        settings.SETTINGS.set("language", "en", autosave=False)
        window._retranslate_ui()
        self.assertEqual(window._tray_show_action.text(), tr("tray_show"))
        self.assertEqual(window._tray_theme_menu.title(), tr("tray_theme"))
        self.assertEqual(window._tray_language_menu.title(), tr("tray_language"))
        self.assertEqual(window._theme_actions, theme_actions)
        self.assertEqual(window._language_actions, language_actions)
        self.assertEqual(window._language_actions["en"].text(), tr("lang_en"))
        self.assertTrue(window._language_actions["en"].isChecked())

    def test_article_table_keeps_horizontal_scrollbar_available_at_minimum_width(self):
        self.window.resize(900, 600)
        self.window.show()
        self.app.processEvents()
        self.assertEqual(self.window.items.horizontalScrollBarPolicy(),
                         Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.assertGreater(self.window.items.horizontalScrollBar().maximum(), 0)

    def test_retry_notification_ids_survive_next_refresh_dispatch(self):
        source_id = repo.add_source("rss", "https://example.test/retry-ids")
        self.window._new_item_ids.add(12345)
        self.window._pending_refresh[source_id] = False
        with patch("app.ui.main_window.RefreshWorker"):
            self.window._dispatch_refresh()
        self.assertIn(12345, self.window._new_item_ids)
        self.window._worker = None
        self.window._active_refresh.clear()

    def test_native_toast_failure_during_shutdown_releases_item(self):
        source_id = repo.add_source("rss", "https://example.test/shutdown-toast")
        item = insert_new_items(source_id, [{"guid": "retry", "title": "Retry"}])[0]
        repo.claim_items_for_notification({item["id"]})
        callbacks = []

        def queue_toast(title, body, icon_path=None, on_failure=None, duration_ms=None):
            callbacks.append(on_failure)
            return True

        with patch.object(self.window._toast_dispatcher, "submit", side_effect=queue_toast):
            self.assertTrue(self.window._show_notification(
                "Retry", "Source", source_id, failure_ids={item["id"]}))
        self.window._quitting = True
        callbacks[0]()
        self.assertEqual(repo.get_item(item["id"])["notified"], 0)

    def test_backup_menu_roundtrip_clears_stale_ids_and_preserves_other_files(self):
        from app.services.backup_worker import BackupWorker
        settings.SETTINGS._data["fetch_full_text"] = False
        source = repo.add_source("rss", "https://example.test/original", "Original", priority=1)
        item = insert_new_items(source, [{"guid": "old", "title": "Saved article"}])[0]
        repo.mark_items_read([item["id"]])
        self.window._update_views()
        backup = paths.DATA_DIR / "copy.db"
        with patch("app.ui.main_window.QFileDialog.getSaveFileName", return_value=(str(backup.with_suffix("")), "")), \
                patch.object(QMessageBox, "information") as information:
            self.window.backup_action.trigger()
            self.assertIsNotNone(self.window._backup_worker)
            self.assertTrue(wait_until(lambda: self.window._backup_worker is None))
        self.assertTrue(backup.exists())
        self.assertIn(str(backup), information.call_args.args[2])
        repo.delete_sources([source])
        changed = repo.add_source("rss", "https://example.test/changed", "Changed")
        insert_new_items(changed, [{"guid": "new", "title": "New article"}])
        self.window._update_views()
        self.window.items.setCurrentCell(0, 0)
        self.window._pending_refresh[changed] = True
        self.window._retry_deadlines[changed] = time.monotonic() + 100
        self.window._new_item_ids.add(999)
        self.window._toggle_updates()
        before_settings = deepcopy(settings.SETTINGS._data)
        paths.CONFIG_PATH.write_bytes(b"configuration sentinel")
        paths.IMAGES_CACHE.mkdir(parents=True)
        image = paths.IMAGES_CACHE / "sentinel.png"
        image.write_bytes(b"cached sentinel")
        paths.SOUNDS_DIR.mkdir()
        sound = paths.SOUNDS_DIR / "sentinel.wav"
        sound.write_bytes(b"sound sentinel")
        original_copy = backup.read_bytes()
        with patch("app.ui.main_window.QFileDialog.getOpenFileName", return_value=(str(backup), "")), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
                patch.object(QMessageBox, "information"), patch.object(QMessageBox, "critical") as critical, \
                patch("app.ui.main_window.FirstRunDialog") as wizard:
            self.window.restore_action.trigger()
            self.assertIsNotNone(self.window._backup_worker)
            self.assertTrue(wait_until(lambda: self.window._backup_worker is None))
            critical.assert_not_called()
            wizard.assert_called_once_with(self.window, import_context=True)
        self.assertEqual([s["name"] for s in repo.list_sources()], ["Original"])
        self.assertEqual(repo.get_item(item["id"])["is_read"], 1)
        self.assertIn("Saved article", self.window.items.item(0, 0).text())
        self.assertIsNone(self.window._current_item)
        self.assertEqual(self.window._pending_refresh, {})
        self.assertEqual(self.window._retry_deadlines, {})
        self.assertEqual(self.window._new_item_ids, set())
        self.assertTrue(self.window._updates_paused)
        self.assertFalse(self.window._schedule_timer.isActive())
        self.assertTrue(self.window.centralWidget().isEnabled())
        self.assertEqual(backup.read_bytes(), original_copy)
        self.assertEqual(settings.SETTINGS._data, before_settings)
        self.assertEqual([self.window.items.horizontalHeaderItem(column).text()
                          for column in range(4)],
                         [tr("articles_column_title"), tr("articles_column_type"),
                          tr("articles_column_source"), tr("articles_column_date")])
        self.assertEqual(paths.CONFIG_PATH.read_bytes(), b"configuration sentinel")
        self.assertEqual(image.read_bytes(), b"cached sentinel")
        self.assertEqual(sound.read_bytes(), b"sound sentinel")
        safety = list(paths.BACKUPS_DIR.glob("koala_before_restore_*.db"))
        self.assertEqual(len(safety), 1)
        worker = BackupWorker("restore", safety[0], database=self.database)
        worker.run()
        self.assertIsNone(worker.error)
        self.assertEqual([s["name"] for s in repo.list_sources()], ["Changed"])

    def test_full_reset_applies_defaults_and_effects_and_keeps_table_headers(self):
        self.assertTrue(settings.SETTINGS.set("check_interval_min", 37))
        self.assertTrue(settings.SETTINGS.set("notify.new_records", False))
        settings.SETTINGS.set("language", "en", autosave=False)
        settings.SETTINGS.set("viewer_collapsed", True, autosave=False)
        self.window._apply_panel_state("viewer")
        self.assertFalse(self.window._viewer_panel.isVisible())
        source = repo.add_source("rss", "https://example.test/reset", "Reset me")
        insert_new_items(source, [{"guid": "reset", "title": "Reset article"}])
        self.window._update_views()
        self.assertEqual(self.window.items.rowCount(), 1)
        backup = paths.BACKUPS_DIR / "before-reset.db"
        config_backup = paths.BACKUPS_DIR / "before-reset-settings.json"
        worker = Mock()
        worker.mode = "reset_all"
        worker.result = backup
        worker.error = None
        worker.cancelled = False
        worker.safety_path = backup
        self.window._backup_worker = worker
        self.window._backup_progress = Mock()
        self.window._backup_progress.parentWidget.return_value = None
        self.window._settings_reset_backup = config_backup
        effects_observed = []
        original_effects = self.window._apply_settings_effects

        def apply_effects():
            effects_observed.append(self.window._maintenance)
            original_effects()

        with patch.object(self.window, "_apply_settings_effects", side_effect=apply_effects), \
                patch.object(self.window, "_apply_windows_autostart",
                             return_value=(True, None)) as autostart, \
                patch.object(QMessageBox, "information") as information, \
                patch.object(QMessageBox, "critical") as critical:
            self.window._backup_finished()
        critical.assert_not_called()
        self.assertEqual(settings.SETTINGS.get("check_interval_min"), 15)
        self.assertTrue(settings.SETTINGS.get("notify.new_records"))
        self.assertEqual(repo.list_sources(include_hidden=True), [])
        self.assertTrue(config_backup.exists())
        self.assertIn(str(config_backup), information.call_args.args[2])
        self.assertIn(tr("restart_required"), information.call_args.args[2])
        self.assertEqual(effects_observed, [False])
        self.assertTrue(self.window._viewer_panel.isVisible())
        if sys.platform == "win32":
            autostart.assert_called_once_with(False)
        else:
            autostart.assert_not_called()
        self.assertEqual([self.window.items.horizontalHeaderItem(column).text()
                          for column in range(4)],
                         [tr("articles_column_title"), tr("articles_column_type"),
                          tr("articles_column_source"), tr("articles_column_date")])

    def test_full_reset_does_not_wipe_database_when_settings_cannot_be_saved(self):
        source = repo.add_source("rss", "https://example.test/keep-reset", "Keep")
        worker = Mock()
        worker.mode = "reset_all"
        worker.result = paths.BACKUPS_DIR / "before-reset.db"
        worker.error = None
        worker.cancelled = False
        worker.safety_path = worker.result
        self.window._backup_worker = worker
        self.window._backup_progress = Mock()
        self.window._backup_progress.parentWidget.return_value = None
        with patch.object(settings.SETTINGS, "reset_to_defaults", return_value=False), \
                patch.object(QMessageBox, "information"), \
                patch.object(QMessageBox, "critical") as critical:
            self.window._backup_finished()
        critical.assert_called_once()
        self.assertIn(tr("settings_save_error"), critical.call_args.args[2])
        self.assertEqual([entry["id"] for entry in repo.list_sources()], [source])

    def test_maintenance_waits_for_retention_worker_and_pruning_waits_for_maintenance(self):
        self.window._prune_worker = Mock()
        self.assertFalse(self.window._database_idle())
        self.window._prune_worker = None
        self.assertTrue(self.window._database_idle())
        settings.SETTINGS.set("retention_days", 1, autosave=False)
        self.window._maintenance = True
        with patch("app.ui.main_window.PruneWorker") as worker:
            self.window._prune_if_configured()
            worker.assert_not_called()
        self.window._maintenance = False

    def test_restore_decline_and_busy_file_dialog_race_do_not_start_worker(self):
        path = paths.DATA_DIR / "not-opened.db"
        with patch("app.ui.main_window.QFileDialog.getOpenFileName", return_value=(str(path), "")), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as question, \
                patch("app.ui.main_window.BackupWorker") as worker:
            self.window._restore_database()
            worker.assert_not_called()
            self.assertEqual(question.call_args.args[-1], QMessageBox.StandardButton.No)
        from unittest.mock import Mock
        busy = Mock()
        def choose(*args, **kwargs):
            self.window._article_worker = busy
            return str(path), ""
        try:
            with patch("app.ui.main_window.QFileDialog.getSaveFileName", side_effect=choose), \
                    patch.object(QMessageBox, "information") as information, \
                    patch("app.ui.main_window.BackupWorker") as worker:
                self.window._backup_database()
                worker.assert_not_called()
                self.assertIn(tr("backup_wait_workers"), information.call_args.args)
        finally:
            self.window._article_worker = None

    def test_backup_progress_keeps_ui_responsive_blocks_database_callbacks_and_cancels(self):
        from app.services.backup_worker import BackupWorker
        arrived, release = threading.Event(), threading.Event()
        original = BackupWorker._snapshot
        def blocked(worker, connection, target):
            arrived.set()
            release.wait(5)
            original(worker, connection, target)
        target = paths.DATA_DIR / "cancel.db"
        with patch.object(BackupWorker, "_snapshot", blocked), \
                patch.object(QMessageBox, "information"), patch.object(QMessageBox, "critical") as critical:
            self.window._start_backup("backup", target)
            try:
                self.assertTrue(wait_until(arrived.is_set))
                progress = self.window._backup_progress
                self.assertTrue(progress.isVisible())
                self.assertEqual(progress.windowModality(), Qt.WindowModality.ApplicationModal)
                self.assertFalse(self.window.centralWidget().isEnabled())
                self.assertFalse(self.window.backup_action.isEnabled())
                self.assertFalse(self.window.import_opml_action.isEnabled())
                self.assertFalse(self.window._schedule_timer.isActive())
                with patch.object(repo, "list_sources", side_effect=AssertionError("GUI queried locked database")), \
                        patch.object(repo, "due_sources", side_effect=AssertionError("GUI queried locked database")), \
                        patch.object(repo, "list_items", side_effect=AssertionError("GUI queried locked database")):
                    self.window._network_checked(False)
                    self.window._network_checked(True)
                    self.window._check_due_sources()
                    self.window._refresh_all()
                    self.window._start_refresh([1])
                    self.window._dispatch_refresh()
                    self.window._update_views()
                    self.window._load_more()
                    self.window._request_full_text()
                    self.app.processEvents()
                QTest.mouseClick(progress.cancel_button, Qt.MouseButton.LeftButton)
                self.assertTrue(progress.isVisible())
                self.assertFalse(progress.cancel_button.isEnabled())
                self.assertTrue(self.window._backup_worker.isInterruptionRequested())
            finally:
                release.set()
            self.assertTrue(wait_until(lambda: self.window._backup_worker is None))
            critical.assert_not_called()
        self.assertFalse(target.exists())
        self.assertFalse(self.window._maintenance)
        self.assertTrue(self.window.centralWidget().isEnabled())
        self.assertTrue(self.window._schedule_timer.isActive())
        self.assertEqual(self.window.statusBar().currentMessage(), tr("backup_cancelled"))

    def test_existing_backup_and_invalid_restore_report_errors_without_changes(self):
        source = repo.add_source("rss", "https://example.test/keep", "Keep")
        self.window._update_views()
        target = paths.DATA_DIR / "user.db"
        target.write_bytes(b"user-owned invalid file")
        for mode, key in (("backup", "backup_exists"), ("restore", "backup_failed")):
            with self.subTest(mode=mode), patch.object(QMessageBox, "critical") as critical:
                self.window._start_backup(mode, target)
                self.assertTrue(wait_until(lambda: self.window._backup_worker is None))
                self.assertEqual(critical.call_args.args[2], tr(key))
            self.assertEqual(repo.get_source(source)["name"], "Keep")
            self.assertEqual(target.read_bytes(), b"user-owned invalid file")
            self.assertEqual(self.window.sources.item(0, 1).text(), "Keep")
            self.assertFalse(self.window._maintenance)

    def test_auto_backup_clamps_timer_and_reschedules_before_due(self):
        settings.SETTINGS.set("auto_backup_enabled", True, autosave=False)
        self.addCleanup(self.window._auto_backup_timer.stop)
        with patch.object(self.window, "_auto_backup_delay_ms",
                          side_effect=[2_000_000_001, 60_000]) as delay, \
                patch.object(self.window, "_start_backup") as start_backup:
            self.window._schedule_auto_backup()
            self.assertTrue(self.window._auto_backup_timer.isActive())
            self.assertEqual(self.window._auto_backup_timer.interval(), 2_000_000_000)

            # Simulate an early timeout (for example after a clock change).
            self.window._run_auto_backup()

        self.assertEqual(delay.call_count, 2)
        start_backup.assert_not_called()
        self.assertTrue(self.window._auto_backup_timer.isActive())
        self.assertEqual(self.window._auto_backup_timer.interval(), 60_000)
        self.assertFalse(self.window._auto_backup_in_progress)

    def test_quit_waits_for_cancelled_backup_thread(self):
        from app.services.backup_worker import BackupWorker
        arrived, release = threading.Event(), threading.Event()
        original = BackupWorker._snapshot
        def blocked(worker, connection, target):
            arrived.set()
            release.wait(5)
            original(worker, connection, target)
        target = paths.DATA_DIR / "cancel-on-exit.db"
        with patch.object(BackupWorker, "_snapshot", blocked), \
                patch.object(QMessageBox, "information") as information:
            self.window._start_backup("backup", target)
            try:
                self.assertTrue(wait_until(arrived.is_set))
                self.window._quit_application()
                self.assertTrue(self.window._closing)
                self.assertTrue(self.window._backup_worker.isInterruptionRequested())
            finally:
                release.set()
            self.assertTrue(wait_until(lambda: self.window._backup_worker is None
                                       and self.window._net_monitor is None and self.window._quit_emitted))
            information.assert_not_called()
        self.assertFalse(target.exists())

    def test_settings_service_buttons_use_main_window_handlers_without_saving(self):
        def use_service():
            dialog = self.window.findChild(SettingsDialog)
            self.assertIsNotNone(dialog)
            dialog.stack.setCurrentIndex(dialog.page_index(dialog.draft_hint))
            dialog.check_interval_min_spin.setValue(99)
            dialog.backup_button.click()
            dialog.restore_button.click()
            dialog.reject()
        before = deepcopy(settings.SETTINGS._data)
        with patch.object(self.window, "_backup_database") as backup, \
                patch.object(self.window, "_restore_database") as restore:
            QTimer.singleShot(0, use_service)
            self.window._open_settings()
            backup.assert_called_once()
            restore.assert_called_once()
        self.assertEqual(settings.SETTINGS._data, before)

    def _startup_appdata(self):
        """Temp APPDATA so autostart tests never touch the real Startup folder."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name)

    def test_autostart_toggle_creates_and_removes_startup_link(self):
        if sys.platform != "win32":
            self.skipTest("windows only")
        appdata = self._startup_appdata()
        self.addCleanup(settings.SETTINGS.set, "autostart", False)
        with patch.dict(os.environ, {"APPDATA": str(appdata)}), \
                patch.object(self.window, "_write_shortcut",
                             side_effect=lambda link, icon: link.write_bytes(b"lnk")):
            ok, error = self.window._apply_windows_autostart(True)
            self.assertTrue(ok)
            self.assertIsNone(error)
            link = self.window._startup_shortcut_path()
            self.assertTrue(link.is_file())
            self.assertIn("Programs", str(link.parent))
            self.assertIn("Startup", str(link.parent))
            ok, error = self.window._apply_windows_autostart(False)
            self.assertTrue(ok)
            self.assertIsNone(error)
            self.assertFalse(link.exists())
            ok, error = self.window._apply_windows_autostart(False)  # absent already
            self.assertTrue(ok)

    def test_autostart_sync_heals_startup_link_both_ways(self):
        if sys.platform != "win32":
            self.skipTest("windows only")
        appdata = self._startup_appdata()
        self.addCleanup(settings.SETTINGS.set, "autostart", False)
        with patch.dict(os.environ, {"APPDATA": str(appdata)}), \
                patch.object(self.window, "_write_shortcut",
                             side_effect=lambda link, icon: link.write_bytes(b"lnk")):
            settings.SETTINGS.set("autostart", True, autosave=False)
            link = self.window._startup_shortcut_path()
            self.assertFalse(link.exists())
            self.window._sync_windows_autostart()
            self.assertTrue(link.is_file())
            self.window._sync_windows_autostart()  # already in place: no rewrite
            self.assertTrue(link.is_file())
            settings.SETTINGS.set("autostart", False, autosave=False)
            self.window._sync_windows_autostart()
            self.assertFalse(link.exists())

    def test_write_shortcut_creates_real_lnk_via_powershell(self):
        if sys.platform != "win32":
            self.skipTest("windows only")
        appdata = self._startup_appdata()
        link = appdata / "Koala News.lnk"
        self.window._write_shortcut(link, self.window._shortcut_icon())
        self.assertTrue(link.is_file())
        self.assertGreater(link.stat().st_size, 0)

    def test_desktop_shortcut_uses_redirected_system_desktop(self):
        if sys.platform != "win32":
            self.skipTest("windows only")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        profile = root / "profile"
        desktop = root / "OneDrive" / "Рабочий стол"
        with patch("app.ui.main_window.QStandardPaths.writableLocation",
                   return_value=str(desktop)) as location, \
                patch.dict(os.environ, {"USERPROFILE": str(profile)}), \
                patch.object(self.window, "_write_shortcut",
                             side_effect=lambda link, icon: link.write_bytes(b"lnk")), \
                patch.object(QMessageBox, "information") as information:
            self.window._create_desktop_shortcut()
        link = desktop / "Koala News.lnk"
        self.assertTrue(link.is_file())
        self.assertFalse((profile / "Desktop" / "Koala News.lnk").exists())
        location.assert_called_once()
        information.assert_called_once_with(
            self.window, tr("set_shortcut"), tr("shortcut_done", path=link))

    def test_desktop_shortcut_does_not_report_success_when_link_is_missing(self):
        if sys.platform != "win32":
            self.skipTest("windows only")
        desktop = self._startup_appdata()
        completed = Mock(returncode=0, stdout="", stderr="")
        with patch("app.ui.main_window.QStandardPaths.writableLocation",
                   return_value=str(desktop)), \
                patch.object(self.window, "_run_powershell", return_value=completed), \
                patch.object(QMessageBox, "information") as information, \
                patch.object(QMessageBox, "warning") as warning:
            self.window._create_desktop_shortcut()
        information.assert_not_called()
        warning.assert_called_once_with(
            self.window, tr("set_shortcut"), tr("shortcut_fail_no_detail"))

    def _scheduled_sources(self):
        ids = {name: repo.add_source("rss", f"https://example.test/{name}")
               for name in ("new", "past", "hidden", "disabled", "future")}
        past = time.time() - 120
        repo.update_source(ids["past"], next_check=past)
        repo.update_source(ids["hidden"], hidden=1, next_check=past)
        repo.update_source(ids["disabled"], enabled=0, next_check=past)
        repo.update_source(ids["future"], next_check=time.time() + 86400)
        return ids

    def _add_source_through_dialog(self, url):
        # The dialog runs discovery on Ok; use a networkless fake so tests never
        # leave localhost. Known platform URLs convert; local feeds resolve to
        # the same candidate the real FeedHandler would produce.
        candidates = convert_url(url) or [Candidate("rss", url, "Local feed")]

        class OfflineDiscovery(QThread):
            done = Signal(list)
            failed = Signal(str)

            def __init__(self, target, parent=None):
                super().__init__(parent)
                self.target = target

            def run(self):
                self.done.emit(list(candidates))

        def fill():
            dialog = self.app.activeModalWidget()
            self.assertIsInstance(dialog, AddSourceDialog)
            dialog.url_input.setText(url)
            buttons = dialog.findChild(QDialogButtonBox)
            QTest.mouseClick(buttons.button(QDialogButtonBox.StandardButton.Ok), Qt.MouseButton.LeftButton)
        with patch("app.ui.dialogs.add_source.DiscoveryWorker", OfflineDiscovery):
            QTimer.singleShot(0, fill)
            QTest.mouseClick(self.window.add_button, Qt.MouseButton.LeftButton)

    def test_network_status_duration_is_monotonic_and_does_not_reset_on_probes(self):
        for language in ("ru", "en"):
            settings.SETTINGS.set("language", language, autosave=False)
            self.window._network_online = None
            self.window._update_network_status()
            self.assertEqual(self.window.network_label.accessibleName(), tr("net_checking"))
            expected_text = (tr("net_checking_short") if self.window._header_compact
                             else tr("net_checking"))
            self.assertEqual(self.window.network_label.text(), expected_text)
            with patch("app.ui.main_window.time.monotonic", return_value=100):
                self.window._network_checked(False)
            with patch("app.ui.main_window.time.monotonic", return_value=165):
                self.window._network_checked(False)
                self.assertIn(f"1 {tr('min_short')} 5 {tr('sec_short')}",
                              self.window.network_label.accessibleName())
                palette = self.window.network_label.palette()
                self.assertEqual(palette.color(QPalette.ColorRole.WindowText), QColor("#b42318"))
                self.window._network_checked(True)
                self.assertIn(tr("net_online", m=f"0 {tr('sec_short')}"),
                              self.window.network_label.accessibleName())
                palette = self.window.network_label.palette()
                self.assertEqual(palette.color(QPalette.ColorRole.WindowText), QColor("#187344"))
            settings.SETTINGS.set("show_tooltips", False, autosave=False)
            self.window._update_network_status()
            self.assertEqual(self.window.network_label.toolTip(), "")

    def test_quick_theme_switch_updates_settings_and_menu(self):
        self.assertEqual(settings.SETTINGS.get("theme", "light"), "light")
        self.assertTrue(self.window._theme_actions["light"].isChecked())
        self.window._theme_actions["dark"].trigger()
        self.assertEqual(settings.SETTINGS.get("theme", "light"), "dark")
        self.assertTrue(self.window._theme_actions["dark"].isChecked())
        self.assertFalse(self.window._theme_actions["light"].isChecked())
        settings.SETTINGS.set("theme", "light", autosave=False)
        self.window._sync_theme_actions()
        self.assertTrue(self.window._theme_actions["light"].isChecked())

    def test_tray_theme_switch_is_hidden_in_submenu(self):
        window = self._new_tray_window()
        menu = window._tray.contextMenu()
        for action in window._theme_actions.values():
            self.assertNotIn(action, menu.actions())
        theme_menu = next((action.menu() for action in menu.actions()
                           if action.menu() is not None
                           and action.menu().objectName() == "trayThemeMenu"), None)
        self.assertIsNotNone(theme_menu)
        self.assertEqual(theme_menu.actions(),
                         [window._theme_actions["light"], window._theme_actions["dark"],
                          window._theme_actions["color"]])

    def test_tray_language_submenu_switches_and_requires_restart(self):
        window = self._new_tray_window()
        menu = window._tray.contextMenu()
        language_menu = next((action.menu() for action in menu.actions()
                              if action.menu() is not None
                              and action.menu().objectName() == "trayLanguageMenu"), None)
        self.assertIsNotNone(language_menu)
        self.assertEqual(language_menu.actions(),
                         [window._language_actions["ru"], window._language_actions["en"]])
        self.assertTrue(window._language_actions["ru"].isChecked())
        with patch.object(QMessageBox, "information") as information:
            window._language_actions["en"].trigger()
        information.assert_called_once()
        self.assertEqual(settings.SETTINGS.get("language"), "en")
        self.assertTrue(window._language_actions["en"].isChecked())
        self.assertFalse(window._language_actions["ru"].isChecked())

    def test_refresh_progress_counts_completed_sources_and_hides_at_end(self):
        ids = [repo.add_source("rss", f"https://example.test/progress-{index}")
               for index in range(3)]
        with patch("app.ui.main_window.RefreshWorker") as worker_type:
            self.window._start_refresh(ids)
            worker_type.assert_called_once()
            self.assertTrue(self.window.refresh_progress_label.isVisible())
            self.assertEqual(self.window.refresh_progress_label.text(),
                             tr("refresh_progress", completed=0, total=3))

            self.window._source_started(ids[0])
            self.window._source_finished(CheckResult(ids[0], "ok"))
            self.assertEqual(self.window.refresh_progress_label.text(),
                             tr("refresh_progress", completed=1, total=3))
            self.window._source_finished(CheckResult(ids[1], "error", error="HTTP 500"))
            self.assertEqual(self.window.refresh_progress_label.text(),
                             tr("refresh_progress", completed=2, total=3))
            self.assertTrue(self.window.refresh_progress_label.isVisible())

            self.window._source_finished(CheckResult(ids[2], "ok"))
            self.window._refresh_finished()
            self.assertFalse(self.window.refresh_progress_label.isVisible())

    def test_refresh_waits_for_probe_even_when_previous_state_was_online(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        self.window._net_monitor.online = None
        with patch("app.ui.main_window.RefreshWorker") as worker_type:
            self.window._start_refresh([source_id])
            worker_type.assert_not_called()
            self.assertEqual(self.window._pending_refresh, {source_id: True})
            self.window._network_checked(True)
            worker_type.assert_called_once()
            self.assertEqual(worker_type.call_args.args[0], [source_id])
            self.window._network_checked(True)
            self.assertEqual(worker_type.call_count, 1)
            self.window._worker = None
            self.window._active_refresh.clear()

    def test_offline_requests_coalesce_without_changing_source_or_article_data(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        insert_new_items(source_id, [{"guid": "saved", "title": "Saved article"}])
        before = repo.get_source(source_id)
        items = repo.list_items(source_id=source_id)
        self.window._net_monitor.online = False
        with patch("app.ui.main_window.RefreshWorker") as worker_type:
            self.window._start_refresh([source_id, source_id])
            self.window._start_refresh([source_id], automatic=True)
            self.window._check_due_sources()
            worker_type.assert_not_called()
        self.assertEqual(self.window._pending_refresh, {source_id: True})
        self.assertEqual(repo.get_source(source_id), before)
        self.assertEqual(repo.list_items(source_id=source_id), items)
        self.assertNotIn(source_id, self.window._retry_deadlines)
        self.assertEqual(self.window.statusBar().currentMessage(), tr("net_waiting"))

    def test_offline_play_video_does_not_create_a_player(self):
        settings.SETTINGS.set("offline_mode", True, autosave=False)
        feed = "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22
        source_id = repo.add_source("youtube", feed)
        item = insert_new_items(source_id, [{
            "guid": "offline-video", "title": "Saved video",
            "url": "https://www.youtube.com/watch?v=M7lc1UVf-VE",
        }])[0]
        self.window._current_item = repo.get_item(item["id"])
        with patch("app.ui.main_window.VideoPlayerWidget") as player_type:
            self.window._play_video()
        player_type.assert_not_called()
        self.assertIsNone(self.window._video_player)

    def test_offline_full_text_request_does_not_start_a_worker(self):
        settings.SETTINGS.set("offline_mode", True, autosave=False)
        settings.SETTINGS.set("fetch_full_text", True, autosave=False)
        source_id = repo.add_source("rss", "https://example.test/feed")
        item = insert_new_items(source_id, [{
            "guid": "offline-article", "title": "Saved article",
            "url": "https://example.test/article", "summary": "Saved summary",
        }])[0]
        self.window._current_item = repo.get_item(item["id"])
        with patch("app.ui.main_window.ArticleWorker") as worker_type:
            self.window._request_full_text()
        worker_type.assert_not_called()
        self.assertIsNone(self.window._article_worker)
        self.assertEqual(repo.get_item(item["id"])["full_text_state"], 0)

    def test_offline_state_cancels_workers_media_and_pending_refresh(self):
        settings.SETTINGS.set("offline_mode", True, autosave=False)
        settings.SETTINGS.set("load_images", True, autosave=False)
        worker_names = ("_worker", "_article_worker", "_favicon_worker", "_avatar_worker")
        workers = {name: Mock() for name in worker_names}
        self.window._pending_refresh = {1: True}
        try:
            for name, worker in workers.items():
                setattr(self.window, name, worker)
            with patch.object(self.window, "_close_video_player") as close_video, \
                    patch.object(self.window, "_close_audio_player") as close_audio, \
                    patch.object(self.window.viewer, "set_images_enabled") as set_images, \
                    patch.object(self.window, "_update_network_status") as update_network:
                self.window._update_offline_state()
            for worker in workers.values():
                worker.cancel.assert_called_once_with()
            close_video.assert_called_once_with()
            close_audio.assert_called_once_with()
            set_images.assert_called_once_with(False)
            update_network.assert_called_once_with()
            self.assertEqual(self.window._pending_refresh, {})
            self.assertTrue(self.window.offline_action.isChecked())

            settings.SETTINGS.set("offline_mode", False, autosave=False)
            settings.SETTINGS.set("load_images", False, autosave=False)
            with patch.object(self.window.viewer, "set_images_enabled") as set_images, \
                    patch.object(self.window, "_update_network_status") as update_network:
                self.window._update_offline_state()
            set_images.assert_called_once_with(False)
            update_network.assert_called_once_with()
            self.assertFalse(self.window.offline_action.isChecked())
        finally:
            for name in worker_names:
                setattr(self.window, name, None)
            self.window._pending_refresh.clear()

    def test_offline_startup_never_keeps_original_wait_after_recovery(self):
        repo.add_source("rss", "https://example.test/feed")
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        with patch.object(FakeNetMonitor, "initial_state", False):
            window = self._new_window()
        self.assertTrue(window._startup_waiting)
        with patch("app.ui.main_window.RefreshWorker") as worker_type:
            window._net_monitor.online = True
            window._network_checked(True)
            worker_type.assert_not_called()
        self.assertTrue(window._startup_waiting)
        self.assertEqual(window._schedule_timer.interval(), 15 * 60_000)

    def test_offline_startup_always_retries_even_future_sources_after_recovery(self):
        source_id = repo.add_source("rss", "https://example.test/future")
        repo.update_source(source_id, next_check=time.time() + 86400)
        settings.SETTINGS.set("startup_check_mode", "always", autosave=False)
        with patch.object(FakeNetMonitor, "initial_state", False):
            window = self._new_window()
        self.assertEqual(window._pending_refresh, {source_id: False})
        with patch("app.ui.main_window.RefreshWorker") as worker_type:
            window._net_monitor.online = True
            window._network_checked(True)
            self.assertEqual(worker_type.call_args.args[0], [source_id])
            window._worker = None
            window._active_refresh.clear()

    def test_recovery_respects_manual_pause_but_allows_explicit_checks(self):
        first = repo.add_source("rss", "https://example.test/first")
        second = repo.add_source("rss", "https://example.test/second")
        self.window._net_monitor.online = False
        self.window._check_due_sources()
        self.window.pause_action.trigger()
        with patch("app.ui.main_window.RefreshWorker") as worker_type:
            self.window._net_monitor.online = True
            self.window._network_checked(True)
            worker_type.assert_not_called()
            self.assertTrue(self.window._updates_paused)
            self.assertFalse(self.window._schedule_timer.isActive())
            self.window._start_refresh([first])
            self.assertEqual(worker_type.call_args.args[0], [first])
            self.assertEqual(self.window._pending_refresh, {second: False})
            self.window._source_finished(CheckResult(first, "ok"))
            self.window._refresh_finished()
            self.assertEqual(worker_type.call_count, 1)
            self.window.pause_action.trigger()
            self.assertEqual(worker_type.call_count, 2)
            self.assertEqual(worker_type.call_args.args[0], [second])
            self.window._worker = None
            self.window._active_refresh.clear()

    def test_deleted_and_disabled_waiting_sources_are_not_refreshed(self):
        ids = [repo.add_source("rss", f"https://example.test/{i}") for i in range(3)]
        self.window._net_monitor.online = False
        self.window._start_refresh(ids)
        repo.delete_sources([ids[0]])
        repo.update_source(ids[1], enabled=0)
        with patch("app.ui.main_window.RefreshWorker") as worker_type:
            self.window._net_monitor.online = True
            self.window._network_checked(True)
            self.assertEqual(worker_type.call_args.args[0], [ids[2]])
            self.assertEqual(self.window._pending_refresh, {})
            self.window._worker = None
            self.window._active_refresh.clear()

    def test_connection_loss_resumes_only_unfinished_checks_without_duplicates(self):
        first_server = self._start_server()
        first_server.release.set()
        slow_server = self._start_server()
        first = repo.add_source("rss", f"http://127.0.0.1:{first_server.server_port}/first")
        slow = repo.add_source("rss", f"http://127.0.0.1:{slow_server.server_port}/slow")
        last = repo.add_source("rss", f"http://127.0.0.1:{first_server.server_port}/last")
        settings.SETTINGS.set("max_parallel_checks", 1, autosave=False)
        self.window._refresh_all()
        self.assertTrue(wait_until(slow_server.arrived.is_set))
        self.assertTrue(wait_until(lambda: first not in self.window._active_refresh))
        self.window._net_monitor.online = False
        self.window._network_checked(False)
        self.assertTrue(wait_until(lambda: self.window._worker is None))
        self.assertEqual(set(self.window._pending_refresh), {slow, last})
        self.assertIsNone(repo.get_source(slow)["last_check"])
        self.assertIsNone(repo.get_source(last)["last_check"])
        self.assertEqual(source_total(first), 1)
        slow_server.release.set()
        self.window._net_monitor.online = True
        self.window._network_checked(True)
        self.assertTrue(wait_until(lambda: self.window._worker is None))
        self.assertEqual([source_total(i) for i in (first, slow, last)], [1, 1, 1])
        self.assertEqual(len(first_server.requests), 2)
        self.assertEqual(self.window._pending_refresh, {})

    def test_recovery_before_worker_cleanup_waits_without_parallel_batch(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        with patch("app.ui.main_window.RefreshWorker") as worker_type:
            self.window._refresh_all()
            self.window._network_checked(False)
            worker_type.return_value.cancel.assert_called_once()
            self.window._network_checked(True)
            self.assertEqual(worker_type.call_count, 1)
            self.window._refresh_finished()
            self.assertEqual(worker_type.call_count, 2)
            self.assertEqual(worker_type.call_args.args[0], [source_id])
            self.window._worker = None
            self.window._active_refresh.clear()

    def test_individual_feed_error_does_not_change_network_state_or_cancel_batch(self):
        with patch("app.ui.main_window.RefreshWorker") as worker_type:
            source_id = repo.add_source("rss", "https://example.test/feed")
            self.window._refresh_all()
            self.window._source_finished(CheckResult(source_id, "error", error="HTTP 500"))
            self.assertTrue(self.window._network_online)
            worker_type.return_value.cancel.assert_not_called()
            self.window._worker = None
            self.window._active_refresh.clear()

    def test_network_notifications_only_on_transitions_and_respect_settings(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.net_lost", True, autosave=False)
        window = self._new_tray_window()
        self.tray_messages.assert_not_called()
        with patch.object(window._sound_player, "play") as play:
            window._network_checked(False)
            window._network_checked(False)
            self.assertEqual(self.tray_messages.call_count, 1)
            play.assert_called_once_with("sound6.wav", 70)
            window._updates_paused = True
            window._network_checked(True)
            self.assertEqual(self.tray_messages.call_count, 2)
            self.assertEqual(self.tray_messages.call_args.args[:2],
                             (tr("ntf_net_restored_title"), tr("ntf_net_restored_body")))
            self.assertEqual(play.call_args_list, [call("sound6.wav", 70),
                                                   call("sound2.wav", 70)])
            settings.SETTINGS.set("notify.net_lost", False, autosave=False)
            settings.SETTINGS.set("sounds.enabled", False, autosave=False)
            window._network_checked(False)
            window._network_checked(True)
            self.assertEqual(self.tray_messages.call_count, 3)
            self.assertEqual(play.call_count, 2)
            settings.SETTINGS.set("notify.net_restored", False, autosave=False)
            window._network_checked(False)
            window._network_checked(True)
            self.assertEqual(self.tray_messages.call_count, 3)

    def test_network_monitor_continues_in_tray_and_stops_on_exit(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        monitor = window._net_monitor
        window.close()
        self.assertFalse(monitor.cancelled)
        self.assertTrue(window._network_timer.isActive())
        window._quit_application()
        self.assertTrue(monitor.cancelled)
        self.assertFalse(window._network_timer.isActive())
        self.assertTrue(wait_until(lambda: window._quit_emitted))
        self.assertIsNone(window._net_monitor)
        with patch.object(window, "_dispatch_refresh") as dispatch:
            window._network_checked(True)
            dispatch.assert_not_called()

    def test_real_network_thread_gates_refresh_and_closes_with_window(self):
        from unittest.mock import AsyncMock
        from app.services.monitor import NetMonitor

        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        with patch("app.ui.main_window.NetMonitor", NetMonitor), \
                patch("app.services.monitor.HttpClient.reachable", new_callable=AsyncMock,
                      return_value=False) as reachable:
            window = self._new_window()
            self.assertTrue(wait_until(lambda: window._network_online is False))
            server = self._start_server()
            server.release.set()
            source_id = repo.add_source("rss", f"http://127.0.0.1:{server.server_port}/feed")
            window._refresh_all()
            self.assertIsNone(window._worker)
            reachable.return_value = True
            window._net_monitor.request_check()
            self.assertTrue(wait_until(lambda: source_total(source_id) == 1))
            self.assertTrue(wait_until(lambda: window._worker is None))
            finished = []
            window._net_monitor.finished.connect(lambda: finished.append(True))
            window._quit_application()
            self.assertTrue(wait_until(lambda: window._quit_emitted))
            self.assertEqual(finished, [True])
            self.assertIsNone(window._net_monitor)

    def test_source_refresh_reuses_unchanged_rows_and_updates_changed_status(self):
        source_id = repo.add_source("rss", "https://example.test/stable", "Stable")
        self.window._refresh_sources()
        row = next(row for row in range(self.window.sources.rowCount())
                   if self.window.sources.item(row, NAME_COLUMN).data(SOURCE_ROLE) == source_id)
        name_item = self.window.sources.item(row, NAME_COLUMN)
        self.window._refresh_sources()
        same_row = next(row for row in range(self.window.sources.rowCount())
                        if self.window.sources.item(row, NAME_COLUMN).data(SOURCE_ROLE) == source_id)
        self.assertIs(self.window.sources.item(same_row, NAME_COLUMN), name_item)
        repo.update_source(source_id, last_status="error", last_error="HTTP 500")
        self.window._refresh_sources()
        changed_row = next(row for row in range(self.window.sources.rowCount())
                           if self.window.sources.item(row, NAME_COLUMN).data(SOURCE_ROLE) == source_id)
        self.assertIsNot(self.window.sources.item(changed_row, NAME_COLUMN), name_item)
        self.assertEqual(self.window.sources.item(changed_row, 3).text(), "●")

    def test_source_refresh_updates_icon_without_other_source_changes(self):
        source_id = repo.add_source("rss", "https://example.test/icon", "Icon source")
        self.window._refresh_sources()
        icon_url = self.window._favicon_urls[source_id]
        icon = QIcon(self.window.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon))
        self.window._source_icons[icon_url] = icon
        self.window._refresh_sources()
        row = next(row for row in range(self.window.sources.rowCount())
                   if self.window.sources.item(row, NAME_COLUMN).data(SOURCE_ROLE) == source_id)
        self.assertEqual(self.window.sources.item(row, 0).icon().cacheKey(), icon.cacheKey())

        self.window._source_icons.pop(icon_url)
        self.window._refresh_sources()
        self.assertEqual(self.window.sources.item(row, 0).icon().cacheKey(),
                         self.window.windowIcon().cacheKey())

    def test_youtube_sources_get_kind_and_are_labeled_including_opml_imports(self):
        url = "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22
        self._add_source_through_dialog(url)
        source = repo.list_sources()[0]
        self.assertEqual(source["kind"], "youtube")
        self.assertEqual(self.window.sources.item(0, 6).text(), tr("source_type_youtube"))
        imported = "https://www.youtube.com/feeds/videos.xml?playlist_id=PL" + "b" * 32
        added, duplicates, _ = repo.import_opml_sources(
            [{"url": imported, "name": "Playlist", "folder": None}])
        self.assertEqual((added, duplicates), (1, 0))
        repo.add_source("rss", "https://example.test/feed", "News")
        self.window._refresh_sources()
        self.assertEqual(sorted(self.window.sources.item(row, 6).text() for row in range(3)),
                         sorted([tr("source_type_youtube"), tr("source_type_youtube"), tr("source_type_rss")]))
        exported, skipped = parse_opml(build_opml(repo.sources_for_opml()))
        self.assertEqual(skipped, 0)
        self.assertEqual({source["url"] for source in exported}, {url, imported, "https://example.test/feed"})
        self.assertEqual(sorted(source["kind"] for source in repo.list_sources()),
                         ["rss", "rss", "youtube"])

    def test_dropped_link_opens_add_source_dialog_with_that_url(self):
        mime = QMimeData()
        mime.setUrls([QUrl("https://github.com/owner/repo")])
        event = _DropEvent(mime)
        with patch("app.ui.main_window.AddSourceDialog") as dialog_type:
            dialog = dialog_type.return_value
            dialog.exec.return_value = QDialog.DialogCode.Rejected
            self.window.dragEnterEvent(event)
            self.assertTrue(event.accepted)
            self.window.dropEvent(event)
        dialog_type.assert_called_once_with(self.window, repo.list_folders(),
                                            initial_url="https://github.com/owner/repo")
        dialog.exec.assert_called_once_with()

    def test_add_source_dialog_can_subscribe_to_several_feeds_at_once(self):
        with patch("app.ui.main_window.AddSourceDialog") as dialog_type, \
             patch.object(self.window, "_refresh_sources") as refresh:
            dialog_type.DialogCode.Accepted = QDialog.DialogCode.Accepted
            dialog = dialog_type.return_value
            dialog.exec.return_value = QDialog.DialogCode.Accepted
            dialog.selected_values.return_value = [
                ("https://example.test/one", "One", None, "rss"),
                ("https://example.test/two", "Two", None, "rss"),
            ]
            self.window._add_source()
        dialog_type.assert_called_once_with(self.window, repo.list_folders(), initial_url=None)
        urls = {source["url"] for source in repo.list_sources()}
        self.assertEqual(urls, {"https://example.test/one", "https://example.test/two"})
        refresh.assert_called_once_with()

    def test_article_table_separates_title_type_source_and_date(self):
        source = repo.add_source("rss", "https://example.test/table", "Table Source")
        entry = insert_new_items(source, [{
            "guid": "table", "title": "Table title", "published": 946684800.0,
        }])[0]
        self.window._refresh_sources()
        self.window._reload_items()
        self.assertEqual(self.window.items.columnCount(), 4)
        self.assertEqual([self.window.items.horizontalHeaderItem(column).text()
                          for column in range(4)],
                         [tr("articles_column_title"), tr("articles_column_type"),
                          tr("articles_column_source"), tr("articles_column_date")])
        self.assertIn("Table title", self.window.items.item(0, 0).text())
        self.assertNotIn("Table Source", self.window.items.item(0, 0).text())
        self.assertEqual(self.window.items.item(0, 1).text(), tr("source_type_rss"))
        self.assertEqual(self.window.items.item(0, 2).text(), "Table Source")
        self.assertEqual(self.window.items.item(0, 3).text(), format_date(entry["published"]))
        self.assertEqual(self.window.items.selectionBehavior(),
                         QAbstractItemView.SelectionBehavior.SelectRows)
        self.assertGreater(self.window.items.columnWidth(0), 80)

    def test_article_type_column_identifies_platform_and_builtin_sources(self):
        youtube_url = "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22
        sources = (
            repo.add_source("rss", youtube_url, "Legacy YouTube RSS"),
            repo.add_source(TWITCH_DROPS_KIND, TWITCH_DROPS_URL, "Twitch Drops"),
            repo.add_source(GAME_DEALS_KIND, CHEAPSHARK_DEALS_URL, "CheapShark"),
        )
        entries = [insert_new_items(source, [{
            "guid": f"type-{index}", "title": f"Type {index}", "published": 3 - index,
        }])[0] for index, source in enumerate(sources)]
        self.window._refresh_sources()
        self.window._reload_items()
        rows = {self.window.items.item(row, 0).data(SOURCE_ROLE): row
                for row in range(self.window.items.rowCount())}
        self.assertEqual(self.window.items.item(rows[entries[0]["id"]], 1).text(),
                         tr("source_type_youtube"))
        self.assertEqual(self.window.items.item(rows[entries[1]["id"]], 1).text(),
                         tr("source_type_twitch_drops"))
        self.assertEqual(self.window.items.item(rows[entries[2]["id"]], 1).text(),
                         tr("source_type_game_deals"))

    def test_article_and_source_tables_show_grid_and_allow_column_resizing(self):
        for table in (self.window.items, self.window.sources):
            with self.subTest(table=table.objectName()):
                self.assertTrue(table.showGrid())
                header = table.horizontalHeader()
                for column in range(table.columnCount()):
                    self.assertIn(header.sectionResizeMode(column),
                                  (QHeaderView.ResizeMode.Interactive,
                                   QHeaderView.ResizeMode.Stretch))

    def test_youtube_source_filter_applies_to_articles_and_existing_scopes(self):
        yt = repo.add_source("youtube", "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22, "Channel", priority=1)
        other = repo.add_source("rss", "https://example.test/feed", "News")
        insert_new_items(yt, [{"guid": "video", "title": "RSS video", "published": 2}])
        insert_new_items(other, [{"guid": "news", "title": "Ordinary article", "published": 1}])
        self.window._refresh_sources()
        self.window._reload_items()
        self.assertEqual(self.window.items.rowCount(), 2)
        combo = self.window.source_type_combo
        combo.setCurrentIndex(combo.findData("youtube"))
        self.assertEqual(self.window.sources.rowCount(), 1)
        self.assertEqual(self.window.items.rowCount(), 1)
        self.assertIn("RSS video", self.window.items.item(0, 0).text())
        QTest.mouseClick(self.window.priority_items_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.items.rowCount(), 1)
        combo.setCurrentIndex(combo.findData("rss"))
        self.assertEqual(self.window.sources.rowCount(), 1)
        self.assertEqual(self.window.items.rowCount(), 0)
        QTest.mouseClick(self.window.all_items_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.items.rowCount(), 1)
        self.assertIn("Ordinary article", self.window.items.item(0, 0).text())
        combo.setCurrentIndex(combo.findData("all"))
        self.assertEqual(combo.currentData(), "all")
        self.assertEqual(self.window.sources.rowCount(), 2)
        self.assertEqual(self.window.items.rowCount(), 2)

    def test_empty_youtube_filter_keeps_global_refresh_available(self):
        repo.add_source("rss", "https://example.test/feed")
        self.window._refresh_sources()
        self.window.source_type_combo.setCurrentIndex(self.window.source_type_combo.findData("youtube"))
        self.assertEqual(self.window.sources.rowCount(), 0)
        self.assertEqual(self.window.items.rowCount(), 0)
        self.assertTrue(self.window.refresh_all_button.isEnabled())
        self.assertFalse(self.window.refresh_selected_button.isEnabled())

    def test_youtube_filtered_pagination_never_loses_or_leaks_other_sources(self):
        yt = repo.add_source("youtube", "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22)
        other = repo.add_source("rss", "https://example.test/feed")
        for source, title in ((yt, "Video"), (other, "News")):
            insert_new_items(source, [{"guid": str(index), "title": title + str(index), "published": float(index)}
                                          for index in range(105)])
        self.window._refresh_sources()
        self.window.source_type_combo.setCurrentIndex(self.window.source_type_combo.findData("youtube"))
        self.assertEqual(self.window.items.rowCount(), 100)
        self.assertTrue(self.window.more_button.isVisible())
        QTest.mouseClick(self.window.more_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.items.rowCount(), 105)
        self.assertTrue(all("Video" in self.window.items.item(index, 0).text() for index in range(105)))
        self.assertFalse(self.window.more_button.isVisible())

    def test_youtube_items_embed_the_player_and_skip_full_text(self):
        # TZ 7.x: a video item auto-embeds the player and shows only the title.
        feed = "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22
        yt = repo.add_source("youtube", feed)
        other = repo.add_source("rss", "https://example.test/feed")
        for source, guid, url in ((yt, "good", "https://www.youtube.com/watch?v=M7lc1UVf-VE"),
                                  (yt, "bad", "https://www.youtube.com/watch?v=invalid"),
                                  (other, "not-yt-feed", "https://www.youtube.com/watch?v=M7lc1UVf-VE")):
            insert_new_items(source, [{"guid": guid, "title": guid, "url": url, "summary": "RSS description"}])
        self.window._refresh_sources()
        self.window._reload_items()
        from PySide6.QtWebEngineWidgets import QWebEngineView
        with patch("app.ui.main_window.ArticleWorker") as worker_type,                 patch.object(QWebEngineView, "load"):
            for index in range(self.window.items.rowCount()):
                self.window._article_worker = None
                worker_type.reset_mock()
                self.window.items.setCurrentCell(index, 0)
                item = self.window._current_item
                video = item["title"] == "good"
                self.assertIs(self.window._video_player is not None, video)
                if video:
                    self.assertNotIn("RSS description", self.window.viewer.toPlainText())
                    self.assertIn("good", self.window.viewer.toPlainText())
                else:
                    self.assertIn("RSS description", self.window.viewer.toPlainText())
                self.assertEqual(repo.get_item(item["id"])["full_text_state"], 0)
                if item["source_id"] == yt:
                    worker_type.assert_not_called()
            self.window._article_worker = None
        self.window._close_video_player()
        self.window._pending_article_id = None

    def test_watch_button_embeds_one_player_in_article_pane_and_switching_closes_it(self):
        from PySide6.QtWebEngineWidgets import QWebEngineView
        yt = repo.add_source("youtube", "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22)
        insert_new_items(yt, [{"guid": str(index), "title": "Video " + str(index), "published": index,
                                   "url": "https://www.youtube.com/watch?v=M7lc1UVf-VE", "summary": "Description"}
                                  for index in range(2)])
        self.window._refresh_sources()
        self.window._reload_items()
        with patch.object(QWebEngineView, "load") as load:
            self.window.items.setCurrentCell(0, 0)
            player = self.window._video_player
            self.assertIsNotNone(player)
            self.assertTrue(player.isVisible())
            # The player lives inside the article pane: no tab and no extra window.
            self.assertFalse(player.isWindow())
            self.assertIs(player.window(), self.window)
            self.assertIs(player.parent(), self.window.video_host)
            self.assertTrue(self.window.video_host.isVisible())
            self.assertTrue(player._profile.isOffTheRecord())
            load.assert_called_once()
            self.window.items.setCurrentCell(1, 0)
            # The next item is a video too: the old player is disposed and a
            # fresh one is embedded for it right away.
            self.assertTrue(player._disposed)
            self.assertFalse(player.isVisible())
            self.assertIsNot(self.window._video_player, player)
            self.assertEqual(self.window._video_player.item_id,
                             self.window._current_item["id"])
            self.assertTrue(self.window.video_host.isVisible())
            self.assertEqual(load.call_count, 2)
            self.assertIsNone(self.window._article_worker)

    def test_windows_native_child_is_prepared_before_the_window_is_shown(self):
        window = self._new_window(show=False)
        anchor = window.findChild(QWidget, "nativeWindowAnchor")
        if sys.platform != "win32":
            self.assertIsNone(anchor)
            return
        self.assertIsNotNone(anchor)
        self.assertTrue(anchor.testAttribute(Qt.WidgetAttribute.WA_NativeWindow))
        self.assertFalse(anchor.isVisible())
        self.assertIs(anchor.parent(), window)
        window.show()
        self.app.processEvents()
        self.assertFalse(anchor.isVisible())

    def test_embedding_youtube_does_not_resize_or_raise_minimum_window_height(self):
        from PySide6.QtWebEngineWidgets import QWebEngineView

        source = repo.add_source(
            "youtube", "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22)
        insert_new_items(source, [{
            "guid": "video", "title": "Video",
            "url": "https://www.youtube.com/watch?v=M7lc1UVf-VE",
        }])
        self.window._refresh_sources()
        self.window._reload_items()
        self.window.resize(self.window.minimumWidth(), self.window.minimumHeight())
        self.app.processEvents()
        geometry = self.window.geometry()

        with patch.object(QWebEngineView, "load"):
            self.window.items.setCurrentCell(0, 0)
            self.app.processEvents()

        self.assertEqual(self.window.geometry(), geometry)
        self.assertLessEqual(self.window.minimumSizeHint().height(), self.window.minimumHeight())

    def test_background_reload_preserves_selected_podcast_and_scroll(self):
        settings.SETTINGS.set("fetch_full_text", False, autosave=False)
        source = repo.add_source("rss", "https://example.test/podcast")
        summary = "<p>" + "Long podcast description. " * 500 + "</p>"
        item = insert_new_items(source, [{
            "guid": "podcast", "title": "Podcast", "summary": summary,
            "enclosure_url": "https://cdn.example.test/episode.mp3",
        }])[0]
        self.window._refresh_sources()
        self.window._reload_items()
        self.window.items.setCurrentCell(0, 0)
        with patch("app.ui.main_window.AudioPlayerWidget") as player_type, \
                patch.object(self.window.video_host_layout, "addWidget"):
            player = player_type.return_value
            player.item_id = item["id"]
            self.window._play_podcast()
            self.app.processEvents()
            scrollbar = self.window.viewer.verticalScrollBar()
            self.assertGreater(scrollbar.maximum(), 0)
            scrollbar.setValue(120)

            self.window._reload_items(preserve_selection=True)

            self.assertEqual(self.window.items.currentItem().data(SOURCE_ROLE), item["id"])
            self.assertIs(self.window._audio_player, player)
            self.assertEqual(scrollbar.value(), 120)
            player.close_player.assert_not_called()
        self.window._audio_player = None

    def test_background_reload_preserves_embedded_youtube_player(self):
        source = repo.add_source(
            "youtube", "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22)
        item = insert_new_items(source, [{
            "guid": "video", "title": "Video",
            "url": "https://www.youtube.com/watch?v=M7lc1UVf-VE",
        }])[0]
        self.window._refresh_sources()
        self.window._reload_items()
        with patch("app.ui.main_window.VideoPlayerWidget") as player_type, \
                patch.object(self.window.video_host_layout, "addWidget"):
            player = player_type.return_value
            player.item_id = item["id"]
            self.window.items.setCurrentCell(0, 0)

            self.window._reload_items(preserve_selection=True)

            self.assertEqual(self.window.items.currentItem().data(SOURCE_ROLE), item["id"])
            self.assertIs(self.window._video_player, player)
            player.close_player.assert_not_called()
        self.window._video_player = None

    def test_source_without_articles_shows_empty_state_instead_of_blank_list(self):
        self.assertEqual(self.window.items.rowCount(), 0)
        self.assertIs(self.window.items_stack.currentWidget(), self.window.empty_items_label)
        self.assertTrue(self.window.empty_items_label.isVisible())

        source_id = repo.add_source("youtube",
                                    "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22)
        insert_new_items(source_id, [{"guid": "one", "title": "Video",
                                           "published": 1,
                                           "url": "https://www.youtube.com/watch?v=M7lc1UVf-VE"}])
        self.window._reload_items()
        self.assertIs(self.window.items_stack.currentWidget(), self.window.items)
        self.assertEqual(self.window.items.rowCount(), 1)

    def test_transient_hide_during_first_player_show_does_not_dispose_it(self):
        from PySide6.QtWebEngineWidgets import QWebEngineView

        yt = repo.add_source("youtube", "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22)
        insert_new_items(yt, [{"guid": "v", "url": "https://www.youtube.com/watch?v=M7lc1UVf-VE"}])
        self.window._refresh_sources()
        self.window._reload_items()
        with patch.object(QWebEngineView, "load") as load:
            self.window.items.setCurrentCell(0, 0)
            player = self.window._video_player
            self.assertIsNotNone(player)
            self.window.hide()
            self.window.show()
            self.app.processEvents()

        self.assertIs(self.window._video_player, player)
        self.assertFalse(player._disposed)
        self.assertTrue(self.window.video_host.isVisible())
        load.assert_called_once()

    def test_hiding_or_closing_main_window_disposes_the_video_player(self):
        from PySide6.QtWebEngineWidgets import QWebEngineView
        yt = repo.add_source("youtube", "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22)
        insert_new_items(yt, [{"guid": "v", "url": "https://www.youtube.com/watch?v=M7lc1UVf-VE"}])
        self.window._refresh_sources()
        self.window._reload_items()
        self.window.items.setCurrentCell(0, 0)
        with patch.object(QWebEngineView, "load"):
            for action in (self.window.hide, self.window._quit_application):
                self.window.show()
                self.window.items.setCurrentItem(None)
                self.window.items.setCurrentCell(0, 0)
                player = self.window._video_player
                self.assertIsNotNone(player)
                action()
                self.app.processEvents()
                self.assertIsNone(self.window._video_player)
                self.assertTrue(player._disposed)

    def _start_server(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FeedHandler)
        server.arrived = threading.Event()
        server.release = threading.Event()
        server.requests = []
        server.fail = False
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        def close_server():
            server.release.set()
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=5)
        self.addCleanup(close_server)
        return server

    def _start_article_server(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), ArticleHandler)
        server.arrived = threading.Event()
        server.release = threading.Event()
        server.requests = []
        server.pages = {"/article": (200, ARTICLE_HTML, "text/html; charset=utf-8"),
                        "/slow": (200, ARTICLE_HTML, "text/html; charset=utf-8"),
                        "/error": (500, b"error", "text/html"),
                        "/pdf": (200, b"not html", "application/pdf"),
                        "/large": (200, b"x" * (1024 * 1024 + 1), "text/html")}
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        def close_server():
            server.release.set()
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=5)
        self.addCleanup(close_server)
        return server

    def test_article_images_load_in_background_and_reuse_disk_cache(self):
        server = self._start_article_server()
        server.pages["/image"] = (200, image_bytes(), "image/png")
        base = f"http://127.0.0.1:{server.server_port}"
        source_id = repo.add_source("rss", base + "/feed")
        body = f'<p>Article body<img src="{base}/image" width="99999999" height="99999999"></p>'
        entry = insert_new_items(source_id, [{"guid": "image", "title": "Image article",
            "url": base + "/article", "summary": "RSS summary", "full_text": body}])[0]
        self.window._refresh_sources()
        self.window._reload_items()
        item = self.window.items.item(0, 0)
        QTest.mouseClick(self.window.items.viewport(), Qt.MouseButton.LeftButton,
                         pos=self.window.items.visualItemRect(item).center())
        self.assertTrue(wait_until(lambda: not self.window.viewer.is_loading_images))
        image = self.window.viewer.loadResource(QTextDocument.ResourceType.ImageResource, QUrl(base + "/image"))
        self.assertIsInstance(image, QImage)
        self.assertEqual(image.pixelColor(0, 0), QColor("blue"))
        self.assertNotIn("99999999", self.window.viewer.toHtml())
        self.assertIsNone(self.window.viewer.loadResource(QTextDocument.ResourceType.ImageResource, QUrl("file:///secret")))
        self.assertEqual(repo.get_item(entry["id"])["full_text"], body)
        self.assertEqual(repo.get_item(entry["id"])["summary"], "RSS summary")
        self.assertEqual(len(list(paths.IMAGES_CACHE.glob("*.png"))), 1)
        self.window.items.setCurrentItem(None)
        self.window.items.setCurrentCell(0, 0)
        self.assertTrue(wait_until(lambda: not self.window.viewer.is_loading_images))
        self.assertEqual(server.requests, ["/image"])
        self.window.resize(1000, 650)
        self.app.processEvents()
        self.assertIn("Article body", self.window.viewer.toPlainText())

    def test_switching_articles_cancels_slow_image_without_changing_current_view(self):
        server = self._start_article_server()
        server.pages["/slow-image"] = (200, image_bytes("red"), "image/png")
        server.pages["/image"] = (200, image_bytes("green"), "image/png")
        base = f"http://127.0.0.1:{server.server_port}"
        source_id = repo.add_source("rss", base + "/feed")
        insert_new_items(source_id, [
            {"guid": "old", "title": "Old article", "full_text": f'<p>Old body<img src="{base}/slow-image"></p>'},
            {"guid": "new", "title": "New article", "full_text": f'<p>New body<img src="{base}/image"></p>'}])
        self.window._reload_items()
        self.window.items.setCurrentCell(1, 0)
        self.assertTrue(wait_until(server.arrived.is_set))
        heartbeat = []
        QTimer.singleShot(0, lambda: heartbeat.append(True))
        self.assertTrue(wait_until(lambda: heartbeat))
        self.window.items.setCurrentCell(0, 0)
        self.assertTrue(wait_until(lambda: not self.window.viewer.is_loading_images))
        server.release.set()
        image = self.window.viewer.loadResource(QTextDocument.ResourceType.ImageResource, QUrl(base + "/image"))
        self.assertIsInstance(image, QImage)
        self.assertEqual(image.pixelColor(0, 0), QColor("green"))
        self.assertIsNone(self.window.viewer.loadResource(QTextDocument.ResourceType.ImageResource, QUrl(base + "/slow-image")))
        self.assertIn("New body", self.window.viewer.toPlainText())
        self.assertNotIn("Old body", self.window.viewer.toPlainText())

    def test_image_errors_leave_text_available_and_do_not_loop(self):
        server = self._start_article_server()
        base = f"http://127.0.0.1:{server.server_port}"
        server.pages["/svg"] = (200, b'<svg onload="bad()"></svg>', "image/svg+xml")
        server.pages["/large-image"] = (200, b"x" * (2 * 1024 * 1024 + 1), "image/png")
        source_id = repo.add_source("rss", base + "/feed")
        for path in ("/error", "/svg", "/large-image"):
            entry = insert_new_items(source_id, [{"guid": path, "title": path,
                "full_text": f'<p>Readable article<img src="{base}{path}"></p>'}])[0]
            self.window._reload_items()
            self.window.items.setCurrentCell(0, 0)
            self.assertTrue(wait_until(lambda: not self.window.viewer.is_loading_images))
            self.assertIn("Readable article", self.window.viewer.toPlainText())
            self.assertIsNone(self.window.viewer.loadResource(QTextDocument.ResourceType.ImageResource, QUrl(base + path)))
            before = list(server.requests)
            self.window.viewer.show_article(repo.get_item(entry["id"]))
            self.assertFalse(self.window.viewer.is_loading_images)
            self.assertEqual(server.requests, before)

    def test_favicons_are_shared_per_origin_and_cached_across_windows(self):
        server = self._start_article_server()
        server.pages["/favicon.ico"] = (200, image_bytes("orange", 32, 32), "image/png")
        base = f"http://127.0.0.1:{server.server_port}"
        repo.add_source("rss", base + "/feed1")
        repo.add_source("rss", base + "/feed2")
        self.favicon_patcher.stop()
        self.window._refresh_sources()
        self.assertTrue(wait_until(lambda: self.window._favicon_worker is None))
        self.assertEqual(server.requests, ["/favicon.ico"])
        keys = [self.window.sources.item(row, 0).icon().cacheKey() for row in range(2)]
        self.assertEqual(keys[0], keys[1])
        self.assertNotEqual(keys[0], self.window.windowIcon().cacheKey())
        self.window._refresh_sources()
        self.assertEqual(server.requests, ["/favicon.ico"])
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        other = self._new_window()
        other._updates_paused = True
        other._schedule_timer.stop()
        self.assertTrue(wait_until(lambda: other._favicon_worker is None))
        self.assertIn(base + "/favicon.ico", other._source_icons)
        self.assertEqual(server.requests, ["/favicon.ico"])

    def test_favicon_failures_keep_default_icon_and_disabled_sources_are_not_requested(self):
        server = self._start_article_server()
        base = f"http://127.0.0.1:{server.server_port}"
        source_id = repo.add_source("rss", base + "/feed")
        repo.update_source(source_id, enabled=0)
        self.favicon_patcher.stop()
        self.window._refresh_sources()
        self.assertIsNone(self.window._favicon_worker)
        self.assertEqual(server.requests, [])
        repo.update_source(source_id, enabled=1)
        self.window._refresh_sources()
        self.assertTrue(wait_until(lambda: self.window._favicon_worker is None))
        self.assertEqual(server.requests, ["/favicon.ico"])
        self.assertEqual(self.window.sources.item(0, 0).icon().cacheKey(), self.window.windowIcon().cacheKey())
        self.window._refresh_sources()
        self.assertEqual(server.requests, ["/favicon.ico"])

    def test_full_text_completion_loads_new_article_images(self):
        server = self._start_article_server()
        base = f"http://127.0.0.1:{server.server_port}"
        server.pages["/image"] = (200, image_bytes("purple"), "image/png")
        server.pages["/article"] = (200, ARTICLE_HTML.replace(b'</article>',
            f'<p><img src="{base}/image"></p></article>'.encode()), "text/html; charset=utf-8")
        source_id = repo.add_source("rss", base + "/feed")
        insert_new_items(source_id, [{"guid": "full", "title": "Article", "summary": "RSS announcement",
                                         "url": base + "/article"}])
        self.window._reload_items()
        self.window.items.setCurrentCell(0, 0)
        self.assertTrue(wait_until(lambda: self.window._article_worker is None
                                  and not self.window.viewer.is_loading_images))
        image = self.window.viewer.loadResource(QTextDocument.ResourceType.ImageResource, QUrl(base + "/image"))
        self.assertIsInstance(image, QImage)
        self.assertEqual(image.pixelColor(0, 0), QColor("purple"))
        self.assertEqual(server.requests, ["/article", "/image"])

    def test_disabled_images_prevent_favicon_and_article_network_requests(self):
        server = self._start_article_server()
        base = f"http://127.0.0.1:{server.server_port}"
        settings.SETTINGS.set("load_images", False, autosave=False)
        self.window.viewer.set_images_enabled(False)
        self.favicon_patcher.stop()
        source_id = repo.add_source("rss", base + "/feed")
        insert_new_items(source_id, [{"guid": "a", "title": "Article",
            "full_text": f'<p>Article text<img src="{base}/image"></p>'}])
        self.window._refresh_sources()
        self.window._reload_items()
        self.window.items.setCurrentCell(0, 0)
        self.assertIsNone(self.window._favicon_worker)
        self.assertFalse(self.window.viewer.is_loading_images)
        self.assertEqual(server.requests, [])
        self.assertIn("Article text", self.window.viewer.toPlainText())

    def test_disabling_images_in_settings_cancels_request_and_keeps_cache_setting(self):
        server = self._start_article_server()
        server.pages["/slow-image"] = (200, image_bytes(), "image/png")
        base = f"http://127.0.0.1:{server.server_port}"
        source_id = repo.add_source("rss", base + "/feed")
        insert_new_items(source_id, [{"guid": "slow", "title": "Article",
            "full_text": f'<p>Readable body<img src="{base}/slow-image"></p>'}])
        self.window._reload_items()
        self.window.items.setCurrentCell(0, 0)
        self.assertTrue(wait_until(server.arrived.is_set))
        def disable():
            dialog = self.app.activeModalWidget()
            self.assertIsInstance(dialog, SettingsDialog)
            dialog.stack.setCurrentIndex(dialog.page_index(dialog.load_images_check))
            QTest.mouseClick(dialog.load_images_check, Qt.MouseButton.LeftButton,
                             pos=QPoint(5, dialog.load_images_check.height() // 2))
            QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Save), Qt.MouseButton.LeftButton)
        QTimer.singleShot(0, disable)
        self.window.settings_action.trigger()
        self.assertTrue(wait_until(lambda: not self.window.viewer.is_loading_images))
        self.assertFalse(settings.SETTINGS.get("load_images"))
        self.assertFalse(json.loads(paths.CONFIG_PATH.read_text(encoding="utf-8"))["load_images"])
        before = list(server.requests)
        self.window.items.setCurrentItem(None)
        self.window.items.setCurrentCell(0, 0)
        self.assertFalse(self.window.viewer.is_loading_images)
        self.assertEqual(server.requests, before)
        self.assertIn("Readable body", self.window.viewer.toPlainText())
        server.release.set()

    def test_closing_cancels_image_worker_and_waits_for_cleanup(self):
        server = self._start_article_server()
        server.pages["/slow-image"] = (200, image_bytes(), "image/png")
        base = f"http://127.0.0.1:{server.server_port}"
        source_id = repo.add_source("rss", base + "/feed")
        insert_new_items(source_id, [{"guid": "slow", "title": "Article",
            "full_text": f'<p>Readable body<img src="{base}/slow-image"></p>'}])
        self.window._reload_items()
        self.window.items.setCurrentCell(0, 0)
        self.assertTrue(wait_until(server.arrived.is_set))
        self.assertFalse(self.window.close())
        self.assertTrue(wait_until(lambda: self.window._quit_emitted))
        self.assertFalse(self.window.viewer.is_loading_images)
        server.release.set()

    def test_article_open_fetches_in_background_and_reuses_cached_full_text(self):
        server = self._start_article_server()
        source_id = repo.add_source("rss", "https://example.test/feed", "Source")
        repo.replace_favorite_words([{"word": "koala", "scope": "all", "source_ids": [],
                                     "case_sensitive": False, "whole_word": True}], [])
        article = insert_new_items(source_id, [{"guid": "a", "title": "Article", "summary": "RSS announcement",
            "url": f"http://127.0.0.1:{server.server_port}/article"}])[0]
        self.window._refresh_sources()
        self.window._reload_items()
        item = self.window.items.item(0, 0)
        QTest.mouseClick(self.window.items.viewport(), Qt.MouseButton.LeftButton,
                         pos=self.window.items.visualItemRect(item).center())
        self.assertTrue(wait_until(lambda: self.window._article_worker is None))
        self.assertIn("Complete article body", self.window.viewer.toPlainText())
        self.assertNotIn("Navigation menu", self.window.viewer.toPlainText())
        self.assertNotIn("unsafe_script", self.window.viewer.toPlainText())
        self.assertTrue(item.text().startswith("● "))
        saved = repo.get_item(article["id"])
        self.assertEqual(saved["summary"], "RSS announcement")
        self.assertEqual((saved["full_text_state"], saved["favorite_hit"], saved["is_read"]), (2, 1, 1))
        self.window.items.setCurrentItem(None)
        self.window.items.setCurrentCell(0, 0)
        self.assertIsNone(self.window._article_worker)
        self.assertEqual(server.requests, ["/article"])
        self.assertIn("Complete article body", self.window.viewer.toPlainText())

    def test_article_rss_full_content_and_disabled_fetch_never_start_worker(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        insert_new_items(source_id, [{"guid": "a", "title": "RSS full", "url": "https://example.test/a",
                                         "summary": "Announcement", "full_text": "<p>Embedded full content</p>"}])
        self.window._reload_items()
        with patch("app.ui.main_window.ArticleWorker") as worker_type:
            self.window.items.setCurrentCell(0, 0)
            worker_type.assert_not_called()
        self.assertIn("Embedded full content", self.window.viewer.toPlainText())
        settings.SETTINGS.set("fetch_full_text", False, autosave=False)
        insert_new_items(source_id, [{"guid": "b", "title": "Summary only", "url": "https://example.test/b",
                                         "summary": "Announcement only"}])
        self.window._reload_items()
        with patch("app.ui.main_window.ArticleWorker") as worker_type:
            self.window.items.setCurrentCell(0, 0)
            worker_type.assert_not_called()
        self.assertIn("Announcement only", self.window.viewer.toPlainText())

    def test_failed_large_and_non_html_articles_keep_summary_without_repeated_requests(self):
        server = self._start_article_server()
        source_id = repo.add_source("rss", "https://example.test/feed")
        for path in ("/error", "/pdf", "/large"):
            article = insert_new_items(source_id, [{"guid": path, "title": path, "summary": "RSS fallback",
                "url": f"http://127.0.0.1:{server.server_port}{path}"}])[0]
            self.window._reload_items()
            self.window.items.setCurrentCell(0, 0)
            self.assertTrue(wait_until(lambda: self.window._article_worker is None))
            self.assertEqual(repo.get_item(article["id"])["full_text_state"], 3)
            self.assertIn("RSS fallback", self.window.viewer.toPlainText())
            self.assertIn(tr("article_failed"), self.window.viewer.toPlainText())
            self.window.items.setCurrentItem(None)
            self.window.items.setCurrentCell(0, 0)
            self.assertIsNone(self.window._article_worker)
        self.assertEqual(server.requests, ["/error", "/pdf", "/large"])

    def test_switching_articles_cancels_old_request_and_never_replaces_current_article(self):
        server = self._start_article_server()
        source_id = repo.add_source("rss", "https://example.test/feed")
        base = f"http://127.0.0.1:{server.server_port}"
        articles = insert_new_items(source_id, [
            {"guid": "slow", "title": "Slow old article", "url": base + "/slow", "summary": "Old summary"},
            {"guid": "new", "title": "New article", "url": base + "/article", "summary": "New summary"}])
        self.window._reload_items()
        self.window.items.setCurrentCell(1, 0)
        self.assertTrue(wait_until(server.arrived.is_set))
        self.assertIn(tr("article_loading"), self.window.viewer.toPlainText())
        self.assertIn("Old summary", self.window.viewer.toPlainText())
        heartbeat = []
        QTimer.singleShot(0, lambda: heartbeat.append(True))
        self.assertTrue(wait_until(lambda: heartbeat))
        self.window.items.setCurrentCell(0, 0)
        self.assertTrue(wait_until(lambda: self.window._article_worker is None
                                  and repo.get_item(articles[1]["id"])["full_text_state"] == 2))
        self.assertIn("New article", self.window.viewer.toPlainText())
        self.assertNotIn("Slow old article", self.window.viewer.toPlainText())
        self.assertEqual(repo.get_item(articles[0]["id"])["full_text_state"], 0)
        self.assertEqual(server.requests, ["/slow", "/article"])
        server.release.set()

    def test_disabling_full_text_in_real_settings_stops_active_request_and_saves_choice(self):
        server = self._start_article_server()
        source_id = repo.add_source("rss", "https://example.test/feed")
        article = insert_new_items(source_id, [{"guid": "slow", "title": "Article", "summary": "RSS fallback",
            "url": f"http://127.0.0.1:{server.server_port}/slow"}])[0]
        self.window._reload_items()
        self.window.items.setCurrentCell(0, 0)
        self.assertTrue(wait_until(server.arrived.is_set))

        def disable():
            dialog = self.app.activeModalWidget()
            self.assertIsInstance(dialog, SettingsDialog)
            dialog.stack.setCurrentIndex(dialog.page_index(dialog.fetch_full_text_check))
            QTest.mouseClick(dialog.fetch_full_text_check, Qt.MouseButton.LeftButton,
                             pos=QPoint(5, dialog.fetch_full_text_check.height() // 2))
            QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Save), Qt.MouseButton.LeftButton)

        QTimer.singleShot(0, disable)
        self.window.settings_action.trigger()
        self.assertTrue(wait_until(lambda: self.window._article_worker is None))
        self.assertFalse(settings.SETTINGS.get("fetch_full_text"))
        self.assertFalse(json.loads(paths.CONFIG_PATH.read_text(encoding="utf-8"))["fetch_full_text"])
        self.assertEqual(repo.get_item(article["id"])["full_text_state"], 0)
        self.assertIn("RSS fallback", self.window.viewer.toPlainText())
        self.assertNotIn(tr("article_loading"), self.window.viewer.toPlainText())
        server.release.set()

    def test_quitting_cancels_article_request_and_preserves_announcement(self):
        server = self._start_article_server()
        source_id = repo.add_source("rss", "https://example.test/feed")
        article = insert_new_items(source_id, [{"guid": "slow", "title": "Article", "summary": "RSS fallback",
            "url": f"http://127.0.0.1:{server.server_port}/slow"}])[0]
        self.window._reload_items()
        self.window.items.setCurrentCell(0, 0)
        self.assertTrue(wait_until(server.arrived.is_set))
        self.assertFalse(self.window.close())
        self.assertTrue(self.window._closing)
        self.assertFalse(self.window.isEnabled())
        self.assertTrue(wait_until(lambda: self.window._quit_emitted))
        self.assertIsNone(self.window._article_worker)
        self.assertEqual(repo.get_item(article["id"])["summary"], "RSS fallback")
        self.assertEqual(repo.get_item(article["id"])["full_text_state"], 0)
        server.release.set()

    def test_opml_actions_explain_rss_only_scope(self):
        for action in (self.window.import_opml_action, self.window.export_opml_action):
            with self.subTest(object_name=action.objectName()):
                self.assertEqual(action.toolTip(), tr("opml_hint"))
                self.assertEqual(action.statusTip(), tr("opml_hint"))

    def test_opml_menu_import_preserves_data_and_reports_duplicates_and_skips(self):
        source_id = repo.add_source("rss", "https://example.test/existing", "Original", priority=1)
        article = insert_new_items(source_id, [{"guid": "old", "title": "Old article"}])[0]
        repo.mark_items_read([article["id"]])
        original_source = repo.get_source(source_id)
        original_article = repo.get_item(article["id"])
        path = paths.DATA_DIR / "input.opml"
        body = b'''<opml><body><outline title="News">
          <outline text="Changed" xmlUrl="https://example.test/existing"/>
          <outline text="New" xmlUrl="https://example.test/new"/>
          <outline text="Bad" xmlUrl="file:///secret"/>
        </outline></body></opml>'''
        path.write_bytes(body)
        with patch("app.ui.main_window.QFileDialog.getOpenFileName",
                   return_value=(str(path), tr("opml_filter"))), \
                patch.object(QMessageBox, "information") as information, \
                patch.object(QMessageBox, "critical") as critical, \
                patch("app.ui.main_window.FirstRunDialog") as wizard:
            self.window.import_opml_action.trigger()
            self.assertTrue(wait_until(lambda: self.window._opml_worker is None))
            information.assert_called_once_with(self.window, tr("opml_import"),
                tr("opml_imported", n=1, duplicates=1, skipped=1))
            wizard.assert_called_once_with(self.window, import_context=True)
            information.reset_mock()
            wizard.reset_mock()
            self.window.import_opml_action.trigger()
            self.assertTrue(wait_until(lambda: self.window._opml_worker is None))
            information.assert_called_once_with(self.window, tr("opml_import"),
                tr("opml_imported", n=0, duplicates=2, skipped=1))
            critical.assert_not_called()
        self.assertEqual(self.window.sources.rowCount(), 2)
        self.assertEqual(repo.get_source(source_id), original_source)
        self.assertEqual(repo.get_item(article["id"]), original_article)
        self.assertEqual(path.read_bytes(), body)
        self.assertFalse(paths.CONFIG_PATH.exists())

    def test_opml_cancelled_file_dialogs_leave_data_unchanged(self):
        repo.add_source("rss", "https://example.test/feed")
        before = repo.list_sources()
        with patch("app.ui.main_window.QFileDialog.getOpenFileName", return_value=("", "")), \
                patch("app.ui.main_window.QFileDialog.getSaveFileName", return_value=("", "")), \
                patch.object(QMessageBox, "information") as information:
            self.window.import_opml_action.trigger()
            self.window.export_opml_action.trigger()
            self.assertIsNone(self.window._opml_worker)
            information.assert_not_called()
        self.assertEqual(repo.list_sources(), before)

    def test_first_app_start_does_not_ask_the_first_check_question(self):
        # TZ 10.3 reworked: the question belongs to imports only, a plain
        # first app start has nothing imported yet and must not ask.
        with patch("app.ui.main_window.FirstRunDialog") as wizard_cls:
            self.window._begin_automatic_updates()
        wizard_cls.assert_not_called()
        self.assertEqual(self.window._first_run_mark_read, set())

    def test_first_check_question_runs_after_opml_import_with_sources(self):
        worker = Mock()
        worker.mode = "import"
        worker.result = (2, 1, 0)
        worker.source_ids = [11, 12]
        worker.error = None
        self.window._opml_worker = worker
        with patch.object(QMessageBox, "information"), \
                patch("app.ui.main_window.FirstRunDialog") as wizard_cls:
            wizard_cls.return_value.choice.return_value = "notify"
            self.window._opml_finished()
        self.assertIsNone(self.window._opml_worker)
        wizard_cls.assert_called_once_with(self.window, import_context=True)
        self.assertEqual(self.window._first_run_mark_read, set())
        self.assertFalse(self.window._updates_paused)

    def test_first_check_question_skipped_for_empty_opml_import(self):
        worker = Mock()
        worker.mode = "import"
        worker.result = (0, 2, 1)
        worker.source_ids = []
        worker.error = None
        self.window._opml_worker = worker
        with patch.object(QMessageBox, "information"), \
                patch("app.ui.main_window.FirstRunDialog") as wizard_cls:
            self.window._opml_finished()
        wizard_cls.assert_not_called()
        self.assertEqual(self.window._first_run_mark_read, set())

    def test_first_check_question_after_database_restore_applies_choices(self):
        source_id = repo.add_source("rss", "https://example.test/restored")
        worker = Mock()
        worker.mode = "restore"
        worker.result = paths.DATA_DIR / "restored.db"
        worker.error = None
        worker.cancelled = False
        worker.safety_path = None
        self.window._backup_worker = worker
        progress = Mock()
        progress.parentWidget.return_value = None
        self.window._backup_progress = progress
        with patch.object(QMessageBox, "information"), \
                patch("app.ui.main_window.FirstRunDialog") as wizard_cls:
            wizard_cls.return_value.choice.return_value = "mark_read"
            self.window._backup_finished()
        wizard_cls.assert_called_once_with(self.window, import_context=True)
        self.assertEqual(self.window._first_run_mark_read, {source_id})

    def test_first_check_later_choice_after_import_pauses_updates(self):
        source_id = repo.add_source("rss", "https://example.test/later")
        with patch("app.ui.main_window.FirstRunDialog") as wizard_cls:
            wizard_cls.return_value.choice.return_value = "later"
            self.window._ask_first_check_after_import({source_id})
        self.assertTrue(self.window._updates_paused)
        self.assertTrue(self.window._startup_waiting)
        expected_text = tr("ctx_resume_updates")
        self.assertIn(self.window.pause_action, self.window.tools_menu.actions())
        self.assertEqual(self.window.pause_action.text(), expected_text)
        self.assertFalse(self.window.pause_action.icon().isNull())

    def test_first_check_mark_read_is_one_shot_and_source_scoped(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        imported = repo.add_source("rss", "https://example.test/imported", "Imported")
        unrelated = repo.add_source("rss", "https://example.test/unrelated", "Unrelated")
        imported_item = insert_new_items(
            imported, [{"guid": "imported-first", "title": "Imported first"}])[0]
        unrelated_item = insert_new_items(
            unrelated, [{"guid": "unrelated", "title": "Unrelated"}])[0]
        self.window._apply_first_check_choice("mark_read", {imported})

        with patch.object(self.window, "_tray_available", return_value=True), \
                patch.object(QSystemTrayIcon, "supportsMessages", return_value=True), \
                patch.object(self.window, "_show_notification", return_value=True) as show:
            self.window._source_finished(CheckResult(unrelated, "ok", [unrelated_item]))
            self.window._refresh_finished()
            self.assertEqual(self.window._first_run_mark_read, {imported})
            self.assertEqual(repo.get_item(unrelated_item["id"])["is_read"], 0)
            self.assertEqual(repo.get_item(unrelated_item["id"])["notified"], 1)
            self.assertEqual(repo.get_item(imported_item["id"])["is_read"], 0)
            self.assertEqual(repo.get_item(imported_item["id"])["notified"], 0)
            self.assertEqual(show.call_count, 1)

            self.window._source_finished(CheckResult(imported, "ok", [imported_item]))
            self.window._refresh_finished()
            self.assertEqual(self.window._first_run_mark_read, set())
            self.assertEqual(self.window._first_check_item_ids, set())
            self.assertEqual(repo.get_item(imported_item["id"])["is_read"], 1)
            self.assertEqual(repo.get_item(imported_item["id"])["notified"], 0)
            self.assertEqual(show.call_count, 1)

            later_item = insert_new_items(
                imported, [{"guid": "imported-later", "title": "Imported later"}])[0]
            self.window._source_finished(CheckResult(imported, "ok", [later_item]))
            self.window._refresh_finished()
            self.assertEqual(repo.get_item(later_item["id"])["is_read"], 0)
            self.assertEqual(repo.get_item(later_item["id"])["notified"], 1)
            self.assertEqual(show.call_count, 2)

    def test_avatar_request_passes_feed_urls_to_worker(self):
        # Regression (TZ 4.4): the worker receives feed URLs and derives the
        # channel page itself; passing channel page URLs silently did nothing.
        feed = "https://www.youtube.com/feeds/videos.xml?channel_id=UCBR8-60-B28hp2BmDPdntcQ"
        source_id = repo.add_source("youtube", feed, "YT")
        self.avatar_patcher.stop()
        try:
            with patch("app.ui.main_window.AvatarWorker") as worker_cls:
                self.window._refresh_sources()
            worker_cls.assert_called_once()
            self.assertEqual(list(worker_cls.call_args.args[0]), [feed])
            self.assertEqual(self.window._avatar_urls[source_id], feed)
            self.assertIn(feed, self.window._avatar_enabled)
        finally:
            self.avatar_patcher.start()

    def test_opml_export_menu_adds_extension_and_exports_rss_only(self):
        repo.add_source("rss", "https://example.test/feed", "Коала")
        repo.add_source("twitch", "https://example.test/channel", "Channel")
        path = paths.DATA_DIR / "output"
        with patch("app.ui.main_window.QFileDialog.getSaveFileName", return_value=(str(path), "")), \
                patch.object(QMessageBox, "information") as information, \
                patch.object(QMessageBox, "critical") as critical:
            self.window.export_opml_action.trigger()
            self.assertTrue(wait_until(lambda: self.window._opml_worker is None))
            information.assert_called_once_with(self.window, tr("opml_export"), tr("opml_exported", n=1))
            critical.assert_not_called()
        sources, skipped = parse_opml(path.with_suffix(".opml").read_bytes())
        self.assertEqual(sources, [{"url": "https://example.test/feed", "name": "Коала", "folder": None}])
        self.assertEqual(skipped, 0)
        self.assertFalse(path.exists())

    def test_opml_added_extension_does_not_overwrite_without_confirmation(self):
        path = paths.DATA_DIR / "output"
        target = path.with_suffix(".opml")
        target.write_bytes(b"existing user export")
        with patch("app.ui.main_window.QFileDialog.getSaveFileName", return_value=(str(path), "")), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as question:
            self.window.export_opml_action.trigger()
            self.assertIsNone(self.window._opml_worker)
            question.assert_called_once()
        self.assertEqual(target.read_bytes(), b"existing user export")

    def test_opml_invalid_file_reports_error_and_does_not_add_sources(self):
        path = paths.DATA_DIR / "bad.opml"
        path.write_bytes(b"<opml><body><outline xmlUrl='https://example.test/new'/>")
        with patch("app.ui.main_window.QFileDialog.getOpenFileName", return_value=(str(path), "")), \
                patch.object(QMessageBox, "critical") as critical, \
                patch.object(QMessageBox, "information") as information:
            self.window.import_opml_action.trigger()
            self.assertTrue(wait_until(lambda: self.window._opml_worker is None))
            critical.assert_called_once_with(self.window, tr("error_title"), tr("opml_failed"))
            information.assert_not_called()
        self.assertEqual(repo.list_sources(), [])
        self.assertTrue(self.window.import_opml_action.isEnabled())
        self.assertTrue(self.window.export_opml_action.isEnabled())

    def test_opml_background_work_keeps_ui_responsive_and_prevents_second_operation(self):
        path = paths.DATA_DIR / "input.opml"
        path.write_bytes(build_opml([]))
        arrived = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def blocked_parse(body):
            arrived.set()
            release.wait(5)
            return parse_opml(body)

        with patch("app.services.opml_worker.parse_opml", side_effect=blocked_parse), \
                patch.object(QMessageBox, "information"), \
                patch("app.ui.main_window.QFileDialog.getOpenFileName") as picker:
            self.window._start_opml("import", path)
            self.assertTrue(wait_until(arrived.is_set))
            self.assertFalse(self.window.import_opml_action.isEnabled())
            self.assertFalse(self.window.export_opml_action.isEnabled())
            self.window._import_opml()
            picker.assert_not_called()
            heartbeat = []
            QTimer.singleShot(0, lambda: heartbeat.append(True))
            self.assertTrue(wait_until(lambda: heartbeat))
            self.assertIsNotNone(self.window._opml_worker)
            release.set()
            self.assertTrue(wait_until(lambda: self.window._opml_worker is None))
        self.assertTrue(self.window.import_opml_action.isEnabled())

    def test_quitting_during_opml_waits_and_cancels_before_database_changes(self):
        path = paths.DATA_DIR / "input.opml"
        path.write_bytes(build_opml([{"url": "https://example.test/new", "name": "New", "folder": None}]))
        arrived = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def blocked_parse(body):
            arrived.set()
            release.wait(5)
            return parse_opml(body)

        with patch("app.services.opml_worker.parse_opml", side_effect=blocked_parse), \
                patch.object(QMessageBox, "information") as information:
            self.window._start_opml("import", path)
            self.assertTrue(wait_until(arrived.is_set))
            self.window._quit_application()
            self.assertTrue(self.window._closing)
            self.assertFalse(self.window.isEnabled())
            self.assertFalse(self.window._quit_emitted)
            release.set()
            self.assertTrue(wait_until(lambda: self.window._quit_emitted))
            self.assertIsNone(self.window._opml_worker)
            self.assertEqual(repo.list_sources(), [])
            information.assert_not_called()

    def test_settings_action_saves_changes_and_updates_schedule(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        repo.update_source(source_id, last_check=time.time() - 600)
        self.window._refresh_sources()
        old_deadline = time.monotonic() + 599
        self.window._retry_deadlines[source_id] = old_deadline
        changes = {"language": "en", "check_interval_min": 5, "max_parallel_checks": 7,
                   "startup_check_mode": "never", "minimize_to_tray": False,
                   "close_to_tray": False, "show_tooltips": False,
                   "notify.new_records": False}
        with patch("app.ui.main_window.SettingsDialog") as dialog_type, \
                patch.object(self.window, "_start_refresh") as refresh, \
                patch.object(QMessageBox, "information") as information:
            dialog = dialog_type.return_value
            dialog.backup_reason = None
            dialog.exec.return_value = QDialog.DialogCode.Accepted
            dialog.values.return_value = changes
            self.window.settings_action.trigger()
        self.assertEqual(settings.SETTINGS.get("language"), "en")
        self.assertEqual(settings.SETTINGS.get("notify.new_records"), False)
        saved = json.loads(paths.CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertEqual(saved["check_interval_min"], 5)
        self.assertEqual(saved["max_parallel_checks"], 7)
        self.assertEqual(saved["notify"]["new_records"], False)
        self.assertAlmostEqual(self.window._retry_deadlines[source_id], old_deadline - 600)
        refresh.assert_called_once_with([source_id], automatic=True)
        information.assert_called_once()
        self.assertEqual(self.window.sources.item(0, 1).toolTip(), "")

    def test_settings_import_save_applies_controls_creates_backup_and_preserves_pause(self):
        from app.core.settings import SETTINGS_FORMAT, SETTINGS_VERSION, read_settings_import
        self.assertTrue(settings.SETTINGS.apply_changes({"load_images": False,
                                                        "fetch_full_text": False}))
        source = repo.add_source("rss", "https://example.test/keep", "Keep")
        item = insert_new_items(source, [{"guid": "keep", "title": "Keep"}])[0]
        before = repo.get_item(item["id"])
        self.window._toggle_updates()
        document = {"format": SETTINGS_FORMAT, "version": SETTINGS_VERSION, "settings": {
            "check_interval_min": 31, "max_parallel_checks": 6, "notify": {"net_lost": True},
            "show_tooltips": False, "sounds": {"enabled": False, "priority_volume": 27}}}
        incoming = paths.DATA_DIR / "preferences.json"
        incoming.write_text(json.dumps(document), encoding="utf-8")
        original = incoming.read_bytes()
        def edit():
            dialog = self.app.activeModalWidget()
            self.assertIsInstance(dialog, SettingsDialog)
            dialog.stack.setCurrentIndex(dialog.page_index(dialog.draft_hint))
            with patch("app.ui.settings.QFileDialog.getOpenFileName", return_value=(str(incoming), "")), \
                    patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                dialog.import_settings_button.click()
            self.assertEqual(dialog.backup_reason, "import")
            self.assertEqual(settings.SETTINGS.get("check_interval_min"), 15)
            dialog.check_interval_min_spin.setValue(32)
            dialog.accept()
        with patch.object(QMessageBox, "information") as information, \
                patch.object(self.window, "_start_refresh") as refresh, \
                patch.object(self.window._sound_player, "stop") as stop:
            QTimer.singleShot(0, edit)
            self.window._open_settings()
        self.assertEqual(settings.SETTINGS.get("check_interval_min"), 32)
        self.assertEqual(settings.SETTINGS.get("max_parallel_checks"), 6)
        self.assertEqual(settings.SETTINGS.get("sounds.priority_volume"), 27)
        self.assertTrue(settings.SETTINGS.get("notify.net_lost"))
        self.assertEqual(self.window.network_label.toolTip(), "")
        self.assertTrue(self.window._updates_paused)
        self.assertFalse(self.window._schedule_timer.isActive())
        refresh.assert_not_called()
        stop.assert_called_once()
        self.assertEqual(repo.get_item(item["id"]), before)
        self.assertEqual(incoming.read_bytes(), original)
        backups = list(paths.BACKUPS_DIR.glob("koala_settings_before_import_*.json"))
        self.assertEqual(len(backups), 1)
        previous = read_settings_import(backups[0])
        self.assertEqual(previous["check_interval_min"], 15)
        self.assertTrue(previous["sounds.enabled"])
        self.assertIn(str(backups[0]), information.call_args.args[2])

    def test_settings_import_failed_backup_preserves_configuration_and_preview(self):
        original = deepcopy(settings.SETTINGS._data)
        with patch("app.ui.main_window.SettingsDialog") as dialog_type, \
                patch.object(settings.SETTINGS, "export_to", side_effect=ValueError("unwritable backup")), \
                patch.object(QMessageBox, "critical") as critical:
            dialog = dialog_type.return_value
            dialog.backup_reason = "import"
            dialog.exec.side_effect = [QDialog.DialogCode.Accepted, QDialog.DialogCode.Rejected]
            dialog.values.return_value = {"check_interval_min": 29}
            self.window._open_settings()
        self.assertEqual(dialog.exec.call_count, 2)
        self.assertEqual(dialog.backup_reason, "import")
        critical.assert_called_once()
        self.assertEqual(settings.SETTINGS._data, original)
        self.assertFalse(paths.CONFIG_PATH.exists())
        self.assertFalse(paths.BACKUPS_DIR.exists())

    def test_settings_reset_save_and_reimport_preserve_database_files_and_local_state(self):
        from app.core.settings import default_settings_values, read_settings_import
        initial = {"language": "en", "check_interval_min": 41, "theme": "dark",
                   "sounds.priority_volume": 19, "sounds.enabled": False,
                   "notify.priority": False, "load_images": False, "fetch_full_text": False,
                   "browser": "local-browser.exe", "window_geometry": "geometry",
                   "articles_splitter_state": "splitter"}
        self.assertTrue(settings.SETTINGS.apply_changes(initial))
        source = repo.add_source("rss", "https://example.test/reset", "Keep")
        item = insert_new_items(source, [{"guid": "keep", "title": "Keep"}])[0]
        original_item = repo.get_item(item["id"])
        paths.IMAGES_CACHE.mkdir(parents=True)
        image = paths.IMAGES_CACHE / "sentinel.png"
        image.write_bytes(b"image sentinel")
        paths.SOUNDS_DIR.mkdir()
        sound = paths.SOUNDS_DIR / "sentinel.wav"
        sound.write_bytes(b"sound sentinel")
        self.window._toggle_updates()

        def reset():
            dialog = self.app.activeModalWidget()
            self.assertIsInstance(dialog, SettingsDialog)
            dialog.stack.setCurrentIndex(dialog.page_index(dialog.draft_hint))
            dialog.check_interval_min_spin.setValue(99)
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                dialog.reset_settings_button.click()
            self.assertEqual(dialog.backup_reason, "reset")
            self.assertEqual({k: v for k, v in dialog.values().items()
                              if k not in ("browser", "autostart")}, default_settings_values())
            self.assertEqual(settings.SETTINGS.get("check_interval_min"), 41)
            dialog.accept()

        with patch.object(QMessageBox, "information") as information, \
                patch.object(self.window, "_start_refresh") as refresh:
            QTimer.singleShot(0, reset)
            self.window._open_settings()
        for key, value in default_settings_values().items():
            self.assertEqual(settings.SETTINGS.get(key), value)
        for key in ("browser", "window_geometry", "articles_splitter_state"):
            self.assertEqual(settings.SETTINGS.get(key), initial[key])
        self.assertEqual(repo.get_item(item["id"]), original_item)
        self.assertEqual(image.read_bytes(), b"image sentinel")
        self.assertEqual(sound.read_bytes(), b"sound sentinel")
        self.assertTrue(self.window._updates_paused)
        self.assertFalse(self.window._schedule_timer.isActive())
        refresh.assert_not_called()
        backups = list(paths.BACKUPS_DIR.glob("koala_settings_before_reset_*.json"))
        self.assertEqual(len(backups), 1)
        previous = read_settings_import(backups[0])
        self.assertEqual(previous["language"], "en")
        self.assertEqual(previous["check_interval_min"], 41)
        self.assertEqual(previous["sounds.priority_volume"], 19)
        self.assertIn(str(backups[0]), information.call_args.args[2])
        self.assertIn(tr("restart_required"), information.call_args.args[2])

        def restore():
            dialog = self.app.activeModalWidget()
            self.assertIsInstance(dialog, SettingsDialog)
            with patch("app.ui.settings.QFileDialog.getOpenFileName", return_value=(str(backups[0]), "")), \
                    patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                dialog.import_settings_button.click()
            dialog.accept()

        with patch.object(QMessageBox, "information"):
            QTimer.singleShot(0, restore)
            self.window._open_settings()
        for key in ("language", "check_interval_min", "theme", "sounds.priority_volume", "sounds.enabled",
                    "notify.priority", "browser", "window_geometry", "articles_splitter_state"):
            self.assertEqual(settings.SETTINGS.get(key), initial[key])
        self.assertEqual(repo.get_item(item["id"]), original_item)
        self.assertEqual(image.read_bytes(), b"image sentinel")
        self.assertEqual(sound.read_bytes(), b"sound sentinel")

    def test_settings_reset_backup_or_commit_failure_keeps_configuration_and_preview(self):
        self.assertTrue(settings.SETTINGS.apply_changes({"check_interval_min": 37}))
        original = deepcopy(settings.SETTINGS._data)
        config = paths.CONFIG_PATH.read_bytes()
        for failed_operation in ("backup", "commit"):
            with self.subTest(failed_operation=failed_operation):
                drafts = []
                before_backups = set(paths.BACKUPS_DIR.glob("*.json")) if paths.BACKUPS_DIR.exists() else set()

                def reset():
                    dialog = self.app.activeModalWidget()
                    self.assertIsInstance(dialog, SettingsDialog)
                    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                        dialog.reset_settings_button.click()
                    dialog.check_interval_min_spin.setValue(22)
                    drafts.append(dialog)
                    dialog.accept()

                def error(*args):
                    self.assertEqual(args[2], tr("settings_backup_save_error"))
                    self.assertEqual(settings.SETTINGS._data, original)
                    self.assertEqual(paths.CONFIG_PATH.read_bytes(), config)
                    self.assertEqual(drafts[0].backup_reason, "reset")
                    self.assertEqual(drafts[0].check_interval_min_spin.value(), 22)
                    QTimer.singleShot(0, drafts[0].reject)

                operation = (patch.object(settings.SETTINGS, "export_to", side_effect=ValueError("backup failed"))
                             if failed_operation == "backup" else
                             patch("app.core.settings.os.replace", side_effect=PermissionError("commit failed")))
                with operation, patch.object(QMessageBox, "critical", side_effect=error) as critical:
                    QTimer.singleShot(0, reset)
                    self.window._open_settings()
                critical.assert_called_once()
                self.assertEqual(settings.SETTINGS._data, original)
                self.assertEqual(paths.CONFIG_PATH.read_bytes(), config)
                after_backups = set(paths.BACKUPS_DIR.glob("*.json")) if paths.BACKUPS_DIR.exists() else set()
                self.assertEqual(len(after_backups - before_backups), 0 if failed_operation == "backup" else 1)

    def test_real_settings_dialog_saves_edited_controls(self):
        paths.SOUNDS_DIR.mkdir()
        (paths.SOUNDS_DIR / "custom.wav").write_bytes(b"test sound")

        def edit_dialog():
            dialog = self.app.activeModalWidget()
            self.assertIsInstance(dialog, SettingsDialog)
            dialog.stack.setCurrentIndex(dialog.page_index(dialog.check_interval_min_spin))
            dialog.check_interval_min_spin.setValue(23)
            dialog.max_parallel_checks_spin.setValue(4)
            dialog.stack.setCurrentIndex(dialog.page_index(dialog.notify_new_records_check))
            self.app.processEvents()
            for check in (dialog.notify_new_records_check, dialog.notify_priority_check,
                          dialog.notify_favorite_words_check):
                QTest.mouseClick(check, Qt.MouseButton.LeftButton,
                                 pos=QPoint(5, check.height() // 2))
            dialog.stack.setCurrentIndex(dialog.page_index(dialog.silent_mode_check))
            self.app.processEvents()
            combo = dialog.sound_combos["priority"]
            combo.setCurrentIndex(combo.findData("custom.wav"))
            dialog.sound_volume_spins["priority"].setValue(34)
            QTest.mouseClick(dialog.silent_mode_check, Qt.MouseButton.LeftButton,
                             pos=QPoint(5, dialog.silent_mode_check.height() // 2))
            QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Save),
                             Qt.MouseButton.LeftButton)

        QTimer.singleShot(0, edit_dialog)
        self.window.settings_action.trigger()
        saved = json.loads(paths.CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertEqual(saved["check_interval_min"], 23)
        self.assertEqual(saved["max_parallel_checks"], 4)
        self.assertFalse(saved["notify"]["new_records"])
        self.assertFalse(saved["notify"]["priority"])
        self.assertFalse(saved["notify"]["favorite_words"])
        self.assertFalse(saved["sounds"]["enabled"])
        self.assertEqual(saved["sounds"]["priority"], "custom.wav")
        self.assertEqual(saved["sounds"]["priority_volume"], 34)

    def test_cancelling_settings_does_not_save(self):
        with patch("app.ui.main_window.SettingsDialog") as dialog_type, \
                patch.object(settings.SETTINGS, "apply_changes") as apply:
            dialog_type.return_value.exec.return_value = QDialog.DialogCode.Rejected
            self.window.settings_action.trigger()
        apply.assert_not_called()
        self.assertFalse(paths.CONFIG_PATH.exists())

    def test_settings_save_failure_preserves_values_and_reopens_dialog(self):
        with patch("app.ui.main_window.SettingsDialog") as dialog_type, \
                patch.object(settings.SETTINGS, "apply_changes", return_value=False), \
                patch.object(QMessageBox, "critical") as critical:
            dialog = dialog_type.return_value
            dialog.backup_reason = None
            dialog.exec.side_effect = [QDialog.DialogCode.Accepted, QDialog.DialogCode.Rejected]
            dialog.values.return_value = {"language": "en"}
            self.window.settings_action.trigger()
        self.assertEqual(dialog.exec.call_count, 2)
        critical.assert_called_once_with(self.window, tr("error_title"), tr("settings_save_error"))
        self.assertEqual(settings.SETTINGS.get("language"), "ru")
        self.assertFalse(paths.CONFIG_PATH.exists())

    def test_changing_interval_preserves_startup_wait(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_window()
        self.assertTrue(window._startup_waiting)
        with patch("app.ui.main_window.SettingsDialog") as dialog_type, \
                patch.object(window, "_start_refresh") as refresh:
            dialog_type.return_value.backup_reason = None
            dialog_type.return_value.exec.return_value = QDialog.DialogCode.Accepted
            dialog_type.return_value.values.return_value = {"check_interval_min": 7}
            window.settings_action.trigger()
        self.assertTrue(window._startup_waiting)
        self.assertEqual(window._schedule_timer.interval(), 7 * 60_000)
        refresh.assert_not_called()

    def test_changing_interval_does_not_interrupt_active_refresh(self):
        server = self._start_server()
        repo.add_source("rss", f"http://127.0.0.1:{server.server_port}/feed")
        self.window._refresh_all()
        self.assertTrue(wait_until(server.arrived.is_set))
        worker = self.window._worker
        with patch("app.ui.main_window.SettingsDialog") as dialog_type:
            dialog_type.return_value.backup_reason = None
            dialog_type.return_value.exec.return_value = QDialog.DialogCode.Accepted
            dialog_type.return_value.values.return_value = {"check_interval_min": 5}
            self.window.settings_action.trigger()
        self.assertIs(self.window._worker, worker)
        self.assertTrue(worker.isRunning())
        server.release.set()
        self.assertTrue(wait_until(lambda: self.window._worker is None))

    def test_automatic_updates_begin_after_construction(self):
        with patch.object(MainWindow, "_begin_automatic_updates", autospec=True) as begin:
            window = self._new_window(show=False)
            self.assertTrue(window._schedule_timer.isSingleShot())
            begin.assert_not_called()
            self.assertTrue(wait_until(lambda: begin.call_count == 1))
            begin.assert_called_once_with(window)

    def test_startup_always_checks_all_enabled_sources(self):
        ids = self._scheduled_sources()
        settings.SETTINGS.set("startup_check_mode", "always", autosave=False)
        with patch.object(MainWindow, "_start_refresh", autospec=True) as refresh:
            window = self._new_window(show=False)
            refresh.assert_not_called()
            self.assertTrue(wait_until(lambda: refresh.call_count == 1))
            self.assertIs(refresh.call_args.args[0], window)
            self.assertCountEqual(refresh.call_args.args[1],
                                  [ids[name] for name in ("new", "past", "hidden", "future")])

    def test_startup_if_due_checks_hidden_but_not_disabled_or_future_sources(self):
        ids = self._scheduled_sources()
        settings.SETTINGS.set("startup_check_mode", "if_due", autosave=False)
        with patch.object(MainWindow, "_start_refresh", autospec=True) as refresh:
            window = self._new_window(show=False)
            refresh.assert_not_called()
            self.assertTrue(wait_until(lambda: refresh.call_count == 1))
            self.assertIs(refresh.call_args.args[0], window)
            self.assertCountEqual(refresh.call_args.args[1],
                                  [ids[name] for name in ("new", "past", "hidden")])
            self.assertTrue(window._schedule_timer.isActive())
            self.assertEqual(window._schedule_timer.interval(), 60_000)

    def test_changed_interval_is_applied_to_last_check_time(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        repo.update_source(source_id, last_check=time.time() - 600, next_check=None)
        with patch.object(self.window, "_start_refresh") as refresh:
            settings.SETTINGS.set("check_interval_min", 5, autosave=False)
            self.window._check_due_sources()
            refresh.assert_called_once_with([source_id], automatic=True)
            refresh.reset_mock()
            settings.SETTINGS.set("check_interval_min", 30, autosave=False)
            self.window._check_due_sources()
            refresh.assert_called_once_with([], automatic=True)

    def test_future_next_check_delays_even_checked_source(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        repo.update_source(source_id, last_check=time.time() - 7200,
                           next_check=time.time() + 600)
        with patch.object(self.window, "_start_refresh") as refresh:
            settings.SETTINGS.set("check_interval_min", 5, autosave=False)
            self.window._check_due_sources()
            refresh.assert_called_once_with([], automatic=True)

    def test_startup_never_waits_full_interval_before_checking(self):
        ids = self._scheduled_sources()
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("check_interval_min", 7, autosave=False)
        with patch.object(MainWindow, "_start_refresh", autospec=True) as refresh:
            window = self._new_window(show=False)
            QTest.qWait(30)
            refresh.assert_not_called()
            self.assertTrue(window._schedule_timer.isActive())
            self.assertEqual(window._schedule_timer.interval(), 7 * 60_000)
            window._schedule_timer.timeout.emit()
            refresh.assert_called_once()
            self.assertIs(refresh.call_args.args[0], window)
            self.assertCountEqual(refresh.call_args.args[1],
                                  [ids[name] for name in ("new", "past", "hidden")])
            self.assertTrue(window._schedule_timer.isActive())
            self.assertEqual(window._schedule_timer.interval(), 60_000)

    def test_no_due_sources_still_rearms_the_scheduler(self):
        source_id = repo.add_source("rss", "https://example.test/future")
        repo.update_source(source_id, next_check=time.time() + 86400)
        with patch.object(self.window, "_start_refresh") as refresh:
            self.window._check_due_sources()
            for invocation in refresh.call_args_list:
                self.assertFalse(invocation.args[0])
            self.assertTrue(self.window._schedule_timer.isActive())
            self.assertEqual(self.window._schedule_timer.interval(), 60_000)

    def test_pause_stops_scheduler_and_resume_checks_due_sources_immediately(self):
        ids = self._scheduled_sources()
        with patch.object(self.window, "_start_refresh") as refresh, \
                patch.object(repo, "due_sources", wraps=repo.due_sources) as due_sources:
            self.assertTrue(self.window._schedule_timer.isActive())
            self.window.pause_action.trigger()
            self.assertTrue(self.window._updates_paused)
            self.assertFalse(self.window._schedule_timer.isActive())
            self.window._check_due_sources()
            due_sources.assert_not_called()
            refresh.assert_not_called()
            self.assertFalse(self.window._schedule_timer.isActive())

            self.window.pause_action.trigger()
            self.assertFalse(self.window._updates_paused)
            self.assertTrue(wait_until(lambda: refresh.call_count == 1))
            self.assertCountEqual(refresh.call_args.args[0],
                                  [ids[name] for name in ("new", "past", "hidden")])
            self.assertTrue(self.window._schedule_timer.isActive())
            self.assertEqual(self.window._schedule_timer.interval(), 60_000)

    def test_active_batch_is_not_started_twice_and_schedule_survives_reopen(self):
        server = self._start_server()
        source_id = repo.add_source("rss", f"http://127.0.0.1:{server.server_port}/feed")
        repo.update_source(source_id, next_check=time.time() - 120)
        settings.SETTINGS.set("check_interval_min", 3, autosave=False)
        before = time.time()
        with patch.object(self.window, "_start_refresh", wraps=self.window._start_refresh) as refresh:
            self.window._check_due_sources()
            self.assertTrue(wait_until(server.arrived.is_set))
            worker = self.window._worker
            self.assertIsNotNone(worker)
            self.window._check_due_sources()
            self.assertIs(self.window._worker, worker)
            refresh.assert_called_once_with([source_id], automatic=True)
            self.assertTrue(self.window._schedule_timer.isActive())
            self.assertEqual(self.window._schedule_timer.interval(), 60_000)
            self.window.pause_action.trigger()
            self.assertTrue(self.window._updates_paused)
            self.assertFalse(self.window._schedule_timer.isActive())
            self.assertIs(self.window._worker, worker)
            self.window.pause_action.trigger()
            self.assertFalse(self.window._updates_paused)
            self.assertIs(self.window._worker, worker)
            refresh.assert_called_once_with([source_id], automatic=True)
            self.assertTrue(self.window._schedule_timer.isActive())
            server.release.set()
            self.assertTrue(wait_until(lambda: self.window._worker is None))
        after = time.time()
        source = repo.get_source(source_id)
        self.assertEqual(source["last_status"], "ok")
        self.assertIsNotNone(source["last_check"])
        self.assertGreaterEqual(source["next_check"], before + 180)
        self.assertLessEqual(source["next_check"], after + 180)
        self.assertEqual(server.requests, [None])

        self.database.close()
        self.assertEqual(repo.get_source(source_id)["next_check"], source["next_check"])
        self.assertEqual(repo.due_sources(), [])
        settings.SETTINGS.set("startup_check_mode", "if_due", autosave=False)
        with patch.object(MainWindow, "_start_refresh", autospec=True) as refresh:
            window = self._new_window(show=False)
            QTest.qWait(30)
            for invocation in refresh.call_args_list:
                self.assertIs(invocation.args[0], window)
                self.assertFalse(invocation.args[1])
            self.assertTrue(window._schedule_timer.isActive())

    def test_unrecorded_failure_waits_for_interval_before_automatic_retry(self):
        source_id = repo.add_source("rss", "https://example.test/broken")
        attempts = []

        class BrokenUpdater:
            def __init__(self, http):
                pass

            async def check(self, checked_id, *, next_check):
                attempts.append(checked_id)
                raise RuntimeError("unexpected error")

        with patch("app.services.refresh_worker.FeedUpdater", BrokenUpdater):
            self.window._check_due_sources()
            self.assertTrue(wait_until(lambda: self.window._worker is None))
            self.assertEqual(attempts, [source_id])
            self.assertIsNone(repo.get_source(source_id)["next_check"])
            self.window._check_due_sources()
            self.assertIsNone(self.window._worker)
            self.assertEqual(attempts, [source_id])
            self.window._retry_deadlines[source_id] = time.monotonic() - 1
            self.window._check_due_sources()
            self.assertTrue(wait_until(lambda: self.window._worker is None))
            self.assertEqual(attempts, [source_id, source_id])

    def test_quitting_before_queued_startup_cannot_start_a_refresh(self):
        repo.add_source("rss", "https://example.test/due")
        settings.SETTINGS.set("startup_check_mode", "always", autosave=False)
        with patch.object(MainWindow, "_start_refresh", autospec=True) as refresh:
            window = self._new_window(show=False)
            quits = []
            window.quit_requested.connect(lambda: quits.append(True))
            window._quit_application()
            QTest.qWait(30)
            self.assertEqual(quits, [True])
            self.assertFalse(window._schedule_timer.isActive())
            refresh.assert_not_called()

    def test_without_tray_close_quits_and_stops_scheduling(self):
        self.assertIsNone(self.window._tray)
        self.assertTrue(settings.SETTINGS.get("close_to_tray"))
        repo.add_source("rss", "https://example.test/due")
        with patch.object(self.window, "_start_refresh") as refresh:
            self.window.close()
            self.assertTrue(wait_until(lambda: not self.window.isVisible()))
            self.assertFalse(self.window._schedule_timer.isActive())
            self.window._check_due_sources()
            refresh.assert_not_called()

    def test_without_tray_minimize_does_not_hide_the_window(self):
        self.assertIsNone(self.window._tray)
        self.window.showMinimized()
        self.assertTrue(wait_until(lambda: bool(
            self.window.windowState() & Qt.WindowState.WindowMinimized)))
        self.assertTrue(self.window.isVisible())
        self.window.showNormal()

    def test_tray_close_and_minimize_hide_and_restore_without_quitting(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        quits = []
        window.quit_requested.connect(lambda: quits.append(True))
        window.close()
        self.assertTrue(wait_until(lambda: not window.isVisible()))
        self.assertEqual(quits, [])
        window._restore_window()
        self.assertTrue(wait_until(window.isVisible))
        self.assertFalse(window.windowState() & Qt.WindowState.WindowMinimized)

        window.showMinimized()
        self.assertTrue(wait_until(lambda: not window.isVisible()))
        self.assertEqual(quits, [])
        window._restore_window()
        self.assertTrue(wait_until(window.isVisible))
        self.assertFalse(window.windowState() & Qt.WindowState.WindowMinimized)

    def test_start_minimized_hides_window_only_when_a_tray_exists(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("start_minimized", True, autosave=False)
        self.window.apply_startup_view()
        self.assertTrue(self.window.isVisible())

        window = self._new_tray_window()
        window.apply_startup_view()
        self.assertTrue(wait_until(lambda: not window.isVisible()))
        window.restore_from_activation()
        self.assertTrue(wait_until(window.isVisible))

    def test_tray_respects_disabled_close_and_minimize_settings(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("minimize_to_tray", False, autosave=False)
        settings.SETTINGS.set("close_to_tray", False, autosave=False)
        window = self._new_tray_window()
        window.showMinimized()
        self.assertTrue(wait_until(lambda: bool(
            window.windowState() & Qt.WindowState.WindowMinimized)))
        self.assertTrue(window.isVisible())
        window.showNormal()
        self.assertTrue(wait_until(window.isVisible))
        window.close()
        self.assertTrue(wait_until(lambda: not window.isVisible()))
        self.assertFalse(window._schedule_timer.isActive())

    def test_tray_has_direct_settings_action(self):
        with patch.object(MainWindow, "_restore_window", autospec=True) as restore, \
                patch.object(MainWindow, "_open_settings", autospec=True) as open_settings:
            window = self._new_tray_window()
            action = next(action for action in window._tray.contextMenu().actions()
                          if action.text() == tr("tray_settings"))
            self.assertIsNone(action.menu())
            action.trigger()
            restore.assert_called_once_with(window)
            open_settings.assert_called_once_with(window)

    def test_tray_actions_share_pause_state_and_manual_check(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        with patch.object(MainWindow, "_refresh_all", autospec=True) as refresh:
            window = self._new_tray_window()
            self.assertIsNotNone(window._tray_pause_action)
            self.assertIsNotNone(window._tray_check_action)
            window._tray_pause_action.trigger()
            self.assertTrue(window._updates_paused)
            self.assertFalse(window._schedule_timer.isActive())
            window.pause_action.trigger()
            self.assertFalse(window._updates_paused)
            self.assertTrue(wait_until(window._schedule_timer.isActive))
            window._tray_check_action.trigger()
            refresh.assert_called_once_with(window)

    def test_tray_icon_tracks_unread_priority_network_and_source_errors(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        for filename, color in (("no-news.png", "#0055ff"), ("have-news.png", "#00aa00")):
            image = QImage(64, 64, QImage.Format.Format_RGB32)
            image.fill(QColor(color))
            self.assertTrue(image.save(str(paths.ICONS_DIR / filename)))
        ordinary = repo.add_source("rss", "https://example.test/ordinary", "Ordinary")
        priority = repo.add_source("rss", "https://example.test/priority", "Priority", priority=1)
        hidden = repo.add_source("rss", "https://example.test/hidden", "Hidden", priority=1)
        repo.update_source(hidden, hidden=1)
        hidden_source = repo.get_source(hidden)
        repo.record_source_check(hidden, "error", expected_url=hidden_source["url"],
                                 expected_kind=hidden_source["kind"], error="Hidden error")
        insert_new_items(hidden, [{"guid": "hidden", "title": "Hidden"}])
        window = self._new_tray_window()
        window._updates_paused = True
        _, error_color = status_colors("", "", str(settings.SETTINGS.get("theme", "light")))

        def check_icon(color, error, tooltip):
            image = window._tray.icon().pixmap(32, 32).toImage()
            self.assertEqual(image.pixelColor(4, 4), QColor(color))
            self.assertEqual(image.pixelColor(24, 24), QColor(error_color if error else color))
            self.assertEqual(window._tray.toolTip(), tooltip)
            window_image = window.windowIcon().pixmap(32, 32).toImage()
            self.assertEqual(window_image.pixelColor(4, 4), QColor(color))  # TZ 12.2

        check_icon("#0055ff", False, tr("tray_tooltip_no_news"))
        first = insert_new_items(ordinary, [{"guid": "normal", "title": "Normal",
                                                   "full_text": "Saved text"}])[0]
        window._refresh_sources()
        check_icon("#00aa00", False, tr("tray_tooltip_have_news"))
        second = insert_new_items(priority, [{"guid": "priority", "title": "Priority",
                                                    "full_text": "Saved text"}])[0]
        window._refresh_sources()
        check_icon("#00aa00", False, tr("tray_tooltip_priority"))
        window.source_type_combo.setCurrentIndex(window.source_type_combo.findData("youtube"))
        check_icon("#00aa00", False, tr("tray_tooltip_priority"))
        settings.SETTINGS.set("language", "en", autosave=False)
        window._refresh_sources()
        check_icon("#00aa00", False, tr("tray_tooltip_priority"))

        ordinary_source = repo.get_source(ordinary)
        repo.record_source_check(ordinary, "error", expected_url=ordinary_source["url"],
                                 expected_kind=ordinary_source["kind"], error="HTTP 500")
        window._refresh_sources()
        error_tip = tr("tray_tooltip_priority") + "\n" + tr("tray_tooltip_error")
        check_icon("#00aa00", True, error_tip)
        repo.update_source(ordinary, enabled=0)
        window._refresh_sources()
        check_icon("#00aa00", False, tr("tray_tooltip_priority"))
        repo.update_source(ordinary, enabled=1)
        window._refresh_sources()
        check_icon("#00aa00", True, error_tip)
        window._network_checked(False)
        repo.record_source_check(ordinary, "ok", expected_url=ordinary_source["url"],
                                 expected_kind=ordinary_source["kind"])
        window._refresh_sources()
        check_icon("#00aa00", True, error_tip)
        window._network_checked(True)
        check_icon("#00aa00", False, tr("tray_tooltip_priority"))
        repo.mark_items_read([second["id"]])
        window._refresh_sources()
        check_icon("#00aa00", False, tr("tray_tooltip_have_news"))
        window.source_type_combo.setCurrentIndex(window.source_type_combo.findData("all"))
        item = next(window.items.item(row, 0) for row in range(window.items.rowCount())
                    if window.items.item(row, 0).data(Qt.ItemDataRole.UserRole) == first["id"])
        window.items.setCurrentItem(item)
        self.assertEqual(repo.get_item(first["id"])["is_read"], 1)
        check_icon("#0055ff", False, tr("tray_tooltip_no_news"))
        window._network_checked(False)
        check_icon("#0055ff", True, tr("tray_tooltip_no_news") + "\n" + tr("tray_tooltip_error"))
        window._network_checked(True)
        check_icon("#0055ff", False, tr("tray_tooltip_no_news"))

    def test_tray_icon_uses_fallback_when_portable_icons_are_missing(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        self.assertFalse(window._tray.icon().isNull())
        window._network_checked(False)
        self.assertFalse(window._tray.icon().isNull())
        image = window._tray.icon().pixmap(32, 32).toImage()
        _, error_color = status_colors("", "", str(settings.SETTINGS.get("theme", "light")))
        self.assertEqual(image.pixelColor(24, 24), QColor(error_color))
        source = repo.add_source("rss", "https://example.test/fallback")
        insert_new_items(source, [{"guid": "fallback"}])
        window._refresh_sources()
        self.assertFalse(window._tray.icon().isNull())
        self.assertEqual(window._tray.toolTip(), tr("tray_tooltip_have_news") + "\n" + tr("tray_tooltip_error"))

    def test_tray_icon_updates_after_failed_and_successful_refresh(self):
        server = self._start_server()
        server.release.set()
        server.fail = True
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        source = repo.add_source("rss", f"http://127.0.0.1:{server.server_port}/feed")
        window = self._new_tray_window()
        window._refresh_all()
        self.assertIsNotNone(window._worker)
        self.assertTrue(wait_until(lambda: window._worker is None))
        self.assertEqual(repo.get_source(source)["last_status"], "error")
        self.assertEqual(window._tray.toolTip(), tr("tray_tooltip_no_news") + "\n" + tr("tray_tooltip_error"))
        server.fail = False
        window._refresh_all()
        self.assertIsNotNone(window._worker)
        self.assertTrue(wait_until(lambda: window._worker is None))
        self.assertEqual(repo.get_source(source)["last_status"], "ok")
        self.assertEqual(window._tray.toolTip(), tr("tray_tooltip_have_news"))
        window.items.setCurrentCell(0, 0)
        self.assertEqual(window._tray.toolTip(), tr("tray_tooltip_no_news"))

    def test_hidden_window_continues_automatic_updates(self):
        server = self._start_server()
        server.release.set()
        source_id = repo.add_source("rss", f"http://127.0.0.1:{server.server_port}/feed")
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        window.close()
        self.assertFalse(window.isVisible())
        window._schedule_timer.timeout.emit()
        self.assertTrue(wait_until(lambda: repo.get_source(source_id)["last_status"] == "ok"))
        self.assertTrue(wait_until(lambda: window._worker is None))
        self.assertFalse(window.isVisible())
        self.assertEqual(source_total(source_id), 1)
        window._tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
        self.assertTrue(wait_until(window.isVisible))

    def test_source_diagnostics_selection_plain_text_and_read_only_snapshot(self):
        first = repo.add_source("rss", "https://example.test/diagnostics", name="Source")
        repo.add_source("rss", "https://example.test/other", name="Other")
        self.window._refresh_sources()
        self.assertFalse(self.window.diagnostics_button.isEnabled())
        self.window.sources.selectRow(0)
        self.assertTrue(self.window.diagnostics_button.isEnabled())
        self.window.sources.selectionModel().select(
            self.window.sources.model().index(1, 0),
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        self.assertFalse(self.window.diagnostics_button.isEnabled())
        self.window.sources.clearSelection()
        row = next(row for row in range(self.window.sources.rowCount())
                   if self.window.sources.item(row, 1).data(Qt.ItemDataRole.UserRole) == first)
        self.window.sources.selectRow(row)
        repo.update_source(first, name="<b>Renamed</b>")
        error = '<img src="file:///secret"><script>do_not_execute()</script>'
        with patch.object(repo, "now", return_value=1234567890.0):
            repo.record_source_check(first, "error", expected_url="https://example.test/diagnostics",
                                     expected_kind="rss", error=error)
        source_before, history_before = repo.get_source(first), check_history(self.database, first)
        seen = []

        def inspect():
            dialog = self.app.activeModalWidget()
            try:
                self.assertEqual(dialog.objectName(), "sourceDiagnosticsDialog")
                self.assertEqual(dialog.name.text(), "<b>Renamed</b>")
                self.assertTrue(dialog.name.isReadOnly())
                self.assertEqual(dialog.status.text(), tr("status_error"))
                self.assertEqual(dialog.new_count.text(), "0")
                self.assertTrue(dialog.last_check.text())
                self.assertEqual(dialog.error.toPlainText(), error_text(error))
                self.assertTrue(dialog.error.isReadOnly())
                seen.append(True)
            finally:
                dialog.reject()

        with patch("app.ui.main_window.RefreshWorker") as refresh:
            QTimer.singleShot(0, inspect)
            QTest.mouseClick(self.window.diagnostics_button, Qt.MouseButton.LeftButton)
            refresh.assert_not_called()
        self.assertEqual(seen, [True])
        self.assertEqual(repo.get_source(first), source_before)
        self.assertEqual(check_history(self.database, first), history_before)
        self.assertIsNone(self.window._worker)

    def test_source_diagnostics_missing_and_database_errors_do_not_start_work(self):
        source = repo.add_source("rss", "https://example.test/diagnostics")
        self.window._refresh_sources()
        self.window.sources.selectRow(0)
        repo.delete_sources([source])
        with patch.object(QMessageBox, "information") as information, \
                patch("app.ui.main_window._SourceDiagnostics") as dialog:
            self.window.diagnostics_button.click()
        information.assert_called_once_with(self.window, tr("diag_title"), tr("diag_missing"))
        dialog.assert_not_called()
        with patch.object(repo, "get_source_diagnostics", side_effect=DatabaseError("test failure")), \
                patch.object(QMessageBox, "critical") as critical:
            self.window.diagnostics_button.click()
        critical.assert_called_once_with(self.window, tr("error_title"), tr("err_db", err="test failure"))
        self.window._maintenance = True
        try:
            with patch.object(repo, "get_source_diagnostics") as query:
                self.window._show_source_diagnostics()
            query.assert_not_called()
        finally:
            self.window._maintenance = False

    def test_source_diagnostics_never_checked_and_unavailable_history(self):
        source = repo.add_source("rss", "https://example.test/diagnostics")
        self.window._refresh_sources()
        self.window.sources.selectRow(0)
        snapshots = []

        def inspect():
            dialog = self.app.activeModalWidget()
            try:
                snapshots.append((dialog.last_check.text(), dialog.status.text(),
                                  dialog.new_count.text(), dialog.error.toPlainText()))
            finally:
                dialog.reject()

        QTimer.singleShot(0, inspect)
        self.window.diagnostics_button.click()
        self.assertEqual(snapshots[-1], (tr("diag_never"), tr("status_never"),
                                         tr("diag_unavailable"), tr("diag_unavailable")))
        repo.update_source(source, last_status="ok")
        QTimer.singleShot(0, inspect)
        self.window.diagnostics_button.click()
        self.assertEqual(snapshots[-1][1:], (tr("status_ok"), tr("diag_unavailable"), tr("diag_unavailable")))

    def test_source_diagnostics_during_refresh_is_snapshot_and_does_not_block_worker(self):
        server = self._start_server()
        source = repo.add_source("rss", f"http://127.0.0.1:{server.server_port}/feed", "Live")
        self.window._refresh_sources()
        self.window.sources.selectRow(0)
        self.window._refresh_all()
        self.assertTrue(wait_until(server.arrived.is_set))
        snapshots = []

        def inspect():
            dialog = self.app.activeModalWidget()
            try:
                snapshots.append((dialog.status.text(), dialog.new_count.text()))
                server.release.set()
                snapshots.append(wait_until(lambda: self.window._worker is None))
                snapshots.append((dialog.status.text(), dialog.new_count.text()))
            finally:
                server.release.set()
                dialog.reject()

        QTimer.singleShot(0, inspect)
        self.window.diagnostics_button.click()
        self.assertEqual(snapshots, [(tr("status_never"), tr("diag_unavailable")), True,
                                     (tr("status_never"), tr("diag_unavailable"))])
        self.assertEqual(repo.get_source_diagnostics(source)["new_count"], 1)
        self.assertEqual(repo.get_source(source)["last_status"], "ok")

    def test_priority_sources_are_first_in_refresh_queue(self):
        ordinary = repo.add_source("rss", "https://example.test/ordinary")
        priority = repo.add_source("rss", "https://example.test/priority", priority=1)
        with patch("app.ui.main_window.RefreshWorker") as worker_type:
            self.window._start_refresh([ordinary, priority])
            self.assertEqual(worker_type.call_args.args[0], [priority, ordinary])
            worker_type.return_value.start.assert_called_once()
            self.window._worker = None
        self.window._update_actions()

    def test_priority_button_updates_selected_sources_and_article_marks(self):
        first = repo.add_source("rss", "https://example.test/a", name="A")
        second = repo.add_source("rss", "https://example.test/b", name="B")
        insert_new_items(first, [{"guid": "a", "title": "First"}])
        insert_new_items(second, [{"guid": "b", "title": "Second"}])
        self.window._refresh_sources()
        self.assertFalse(self.window.priority_button.isEnabled())
        self.window.sources.selectRow(0)
        # The general "Articles" tab filters by the selected source.
        self.assertEqual(len(self.window._selected_source_ids()), 1)
        self.assertEqual(self.window.items.rowCount(), 1)
        QTest.mouseClick(self.window.priority_button, Qt.MouseButton.LeftButton)
        self.assertEqual(repo.get_source(first)["priority"], 1)
        self.assertEqual(repo.get_source(second)["priority"], 0)
        self.assertTrue(self.window.priority_button.isChecked())
        self.assertEqual(self.window.sources.item(0, 4).text(), "▲")
        self.assertTrue(self.window.items.item(0, 0).text().startswith("★ "))
        self.window.sources.selectionModel().select(
            self.window.sources.model().index(1, 0),
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        self.assertFalse(self.window.priority_button.isChecked())
        QTest.mouseClick(self.window.priority_button, Qt.MouseButton.LeftButton)
        self.assertEqual(repo.get_source(first)["priority"], 1)
        self.assertEqual(repo.get_source(second)["priority"], 1)
        QTest.mouseClick(self.window.priority_button, Qt.MouseButton.LeftButton)
        self.assertEqual(repo.get_source(first)["priority"], 0)
        self.assertEqual(repo.get_source(second)["priority"], 0)

    def test_real_favorite_dialog_then_refresh_and_notifications(self):
        server = self._start_server()
        server.release.set()
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        source_id = repo.add_source("rss", f"http://127.0.0.1:{server.server_port}/feed")
        window = self._new_tray_window()
        window.sources.selectRow(0)
        QTest.mouseClick(window.priority_button, Qt.MouseButton.LeftButton)
        errors = []

        def edit_rule():
            editor = self.app.activeModalWidget()
            try:
                self.assertEqual(editor.objectName(), "favoriteWordEditor")
                editor.word_input.setText("First")
                editor.scope_combo.setCurrentIndex(editor.scope_combo.findData("selected"))
                editor.sources_list.item(0).setCheckState(Qt.CheckState.Checked)
                QTest.mouseClick(editor.buttons.button(QDialogButtonBox.StandardButton.Save),
                                 Qt.MouseButton.LeftButton)
            except BaseException as exc:
                errors.append(exc)
                editor.reject()

        def edit_words():
            dialog = self.app.activeModalWidget()
            try:
                self.assertEqual(dialog.objectName(), "favoriteWordsDialog")
                QTimer.singleShot(0, edit_rule)
                QTest.mouseClick(dialog.add_button, Qt.MouseButton.LeftButton)
                if errors:
                    dialog.reject()
                else:
                    QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Save),
                                     Qt.MouseButton.LeftButton)
            except BaseException as exc:
                errors.append(exc)
                dialog.reject()

        QTimer.singleShot(0, edit_words)
        QTest.mouseClick(window.favorite_words_button, Qt.MouseButton.LeftButton)
        if errors:
            raise errors[0]
        self.assertTrue(wait_until(lambda: window._fav_words_worker is None))
        self.assertEqual(repo.list_words()[0]["source_ids"], [source_id])
        window._refresh_all()
        self.assertTrue(wait_until(lambda: window._worker is None))
        self.assertEqual(repo.list_items()[0]["favorite_hit"], 1)
        self.assertEqual([call.args[0] for call in self.tray_messages.call_args_list],
                         [tr("set_notify_new"), tr("set_notify_priority"), tr("set_notify_words")])
        self.assertTrue(window.items.item(0, 0).text().startswith("★ ● "))

    def test_favorite_words_button_applies_and_cancel_preserves_rules(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        item = insert_new_items(source_id, [{"guid": "1", "title": "Koala"}])[0]
        self.window._refresh_sources()
        words = [{"word": "koala", "scope": "selected", "source_ids": [source_id],
                  "case_sensitive": False, "whole_word": True}]
        with patch("app.ui.main_window.FavoriteWordsDialog") as dialog_type:
            dialog = dialog_type.return_value
            dialog.backup_reason = None
            dialog.exec.return_value = QDialog.DialogCode.Accepted
            dialog.values.return_value = words
            QTest.mouseClick(self.window.favorite_words_button, Qt.MouseButton.LeftButton)
        self.assertTrue(wait_until(lambda: self.window._fav_words_worker is None))
        self.assertEqual(repo.list_words()[0]["word"], "koala")
        self.assertEqual(repo.get_item(item["id"])["favorite_hit"], 1)
        self.assertEqual(self.window.sources.item(0, 5).text(), "●")
        self.assertTrue(self.window.sources.item(0, 5).toolTip(), tr("col_favwords"))
        self.assertTrue(self.window.items.item(0, 0).text().startswith("● "))
        with patch("app.ui.main_window.FavoriteWordsDialog") as dialog_type:
            dialog_type.return_value.exec.return_value = QDialog.DialogCode.Rejected
            QTest.mouseClick(self.window.favorite_words_button, Qt.MouseButton.LeftButton)
        self.assertEqual(repo.list_words()[0]["word"], "koala")

    def test_priority_and_favorite_filters_show_matching_articles(self):
        first = repo.add_source("rss", "https://example.test/priority", priority=1)
        second = repo.add_source("rss", "https://example.test/ordinary")
        self.assertTrue(repo.replace_favorite_words([favorite_word("koala")], []))
        insert_new_items(first, [{"guid": "1", "title": "Priority"}])
        insert_new_items(second, [{"guid": "2", "title": "Koala"},
                                       {"guid": "3", "title": "Ordinary"}])
        self.window._refresh_sources()
        self.window._reload_items()
        QTest.mouseClick(self.window.priority_items_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.items.rowCount(), 1)
        self.assertIn("Priority", self.window.items.item(0, 0).text())
        QTest.mouseClick(self.window.favorite_items_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.items.rowCount(), 1)
        self.assertIn("Koala", self.window.items.item(0, 0).text())
        QTest.mouseClick(self.window.all_items_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.items.rowCount(), 3)

    def test_favorite_words_conflict_does_not_overwrite_external_changes(self):
        words = [{"word": "koala", "scope": "all", "source_ids": [],
                  "case_sensitive": False, "whole_word": False}]
        with patch("app.ui.main_window.FavoriteWordsDialog") as dialog_type, \
                patch.object(QMessageBox, "warning") as warning:
            dialog = dialog_type.return_value
            dialog.backup_reason = None
            dialog.exec.side_effect = lambda: (
                repo.replace_favorite_words([favorite_word("external")], repo.list_words()),
                QDialog.DialogCode.Accepted,
            )[1]
            dialog.values.return_value = words
            QTest.mouseClick(self.window.favorite_words_button, Qt.MouseButton.LeftButton)
            # The conflict warning is raised by the async save slot: keep it patched.
            self.assertTrue(wait_until(lambda: not self.window._fav_words_saving))
        warning.assert_called_once()
        self.assertEqual([word["word"] for word in repo.list_words()], ["external"])

    def test_new_items_are_aggregated_once_per_completed_batch(self):
        server = self._start_server()
        server.release.set()
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        first = repo.add_source("rss", f"http://127.0.0.1:{server.server_port}/first")
        second = repo.add_source("rss", f"http://127.0.0.1:{server.server_port}/second")
        old = insert_new_items(first, [{"guid": "old", "title": "Old"}])[0]
        window = self._new_tray_window()
        window._refresh_all()
        self.assertTrue(wait_until(lambda: window._worker is None))
        self.tray_messages.assert_called_once_with(
            tr("set_notify_new"), tr("ntf_new_records", n=2, m=2),
            QSystemTrayIcon.MessageIcon.Information, 10_000)
        self.assertEqual(repo.get_item(old["id"])["notified"], 0)
        new_items = [item for item in repo.list_items() if item["id"] != old["id"]]
        self.assertEqual(len(new_items), 2)
        self.assertTrue(all(repo.get_item(item["id"])["notified"] for item in new_items))
        self.assertEqual({item["source_id"] for item in new_items}, {first, second})
        window._refresh_all()
        self.assertTrue(wait_until(lambda: window._worker is None))
        self.tray_messages.assert_called_once()

    def test_special_notifications_are_independent_and_not_repeated(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.new_records", False, autosave=False)
        window = self._new_tray_window()
        priority_source = repo.add_source("rss", "https://example.test/priority", priority=1)
        ordinary_source = repo.add_source("rss", "https://example.test/ordinary")
        self.assertTrue(repo.replace_favorite_words([favorite_word("koala")], []))
        priority_hit = insert_new_items(priority_source, [{"guid": "a", "title": "koala"}])[0]
        priority_only = insert_new_items(priority_source, [{"guid": "b", "title": "news"}])[0]
        hit_only = insert_new_items(ordinary_source, [{"guid": "c", "title": "koala"}])[0]
        plain = insert_new_items(ordinary_source, [{"guid": "d", "title": "news"}])[0]
        window._source_finished(CheckResult(priority_source, "ok", [priority_hit, priority_only]))
        window._source_finished(CheckResult(ordinary_source, "ok", [hit_only, plain]))
        window._refresh_finished()
        self.assertEqual(self.tray_messages.call_count, 2)
        self.assertEqual(self.tray_messages.call_args_list[0].args[:2],
                         (tr("set_notify_priority"), tr("ntf_new_records", n=2, m=1)))
        self.assertEqual(self.tray_messages.call_args_list[1].args[:2],
                         (tr("set_notify_words"), tr("ntf_new_records", n=2, m=2)))
        for item in (priority_hit, priority_only, hit_only):
            self.assertEqual(repo.get_item(item["id"])["notified"], 1)
        self.assertEqual(repo.get_item(plain["id"])["notified"], 0)
        window._source_finished(CheckResult(priority_source, "ok", [priority_hit, priority_only]))
        window._source_finished(CheckResult(ordinary_source, "ok", [hit_only, plain]))
        window._refresh_finished()
        self.assertEqual(self.tray_messages.call_count, 2)

    def test_disabled_special_notification_types_are_not_claimed(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.new_records", False, autosave=False)
        settings.SETTINGS.set("notify.priority", False, autosave=False)
        window = self._new_tray_window()
        source_id = repo.add_source("rss", "https://example.test/priority", priority=1)
        self.assertTrue(repo.replace_favorite_words([favorite_word("koala")], []))
        matching, other = insert_new_items(source_id, [
            {"guid": "a", "title": "koala"}, {"guid": "b", "title": "news"}])
        window._source_finished(CheckResult(source_id, "ok", [matching, other]))
        window._refresh_finished()
        self.tray_messages.assert_called_once_with(
            tr("set_notify_words"), tr("ntf_new_records", n=1, m=1),
            QSystemTrayIcon.MessageIcon.Information, 10_000)
        self.assertEqual(repo.get_item(matching["id"])["notified"], 1)
        self.assertEqual(repo.get_item(other["id"])["notified"], 0)

    def test_general_and_special_notifications_are_distinct(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        source_id = repo.add_source("rss", "https://example.test/priority", priority=1)
        self.assertTrue(repo.replace_favorite_words([favorite_word("koala")], []))
        item = insert_new_items(source_id, [{"guid": "a", "title": "koala"}])[0]
        window._source_finished(CheckResult(source_id, "ok", [item]))
        window._refresh_finished()
        self.assertEqual([call.args[0] for call in self.tray_messages.call_args_list],
                         [tr("set_notify_new"), tr("set_notify_priority"), tr("set_notify_words")])
        self.assertEqual(repo.get_item(item["id"])["notified"], 1)

    def test_settings_sync_only_selected_game_deal_sources(self):
        settings.SETTINGS.set("game_deals_import_mode", "recent", autosave=False)
        repo.sync_builtin_sources(twitch_drops=False, game_deals=True)
        with patch("app.ui.main_window.SettingsDialog") as dialog_type, \
                patch.object(repo, "sync_builtin_sources") as sync, \
                patch.object(self.window, "_apply_settings_effects"), \
                patch.object(self.window, "_request_full_text"):
            dialog = dialog_type.return_value
            dialog.backup_reason = None
            dialog.exec.return_value = QDialog.DialogCode.Accepted
            dialog.values.return_value = {
                "game_deals_import_mode": "new",
                "game_deals_providers": ["cheapshark", "ubisoft"],
                "game_deals_cheapshark_stores": ["1"],
            }
            self.window._open_settings()
        sync.assert_called_once_with(
            twitch_drops=False, game_deals=True,
            game_deal_providers=["cheapshark", "ubisoft"],
            cheapshark_stores=["1"], game_deals_import_mode="new")
        self.assertEqual(settings.SETTINGS.get("game_deals_import_mode"), "new")
        self.assertEqual(settings.SETTINGS.get("game_deals_providers"),
                         ["cheapshark", "ubisoft"])
        self.assertEqual(settings.SETTINGS.get("game_deals_cheapshark_stores"), ["1"])

    def test_builtin_source_sync_failure_restores_settings_and_reopens_dialog(self):
        previous = {
            "twitch_drops_enabled": False,
            "game_deals_enabled": False,
            "game_deals_import_mode": "recent",
            "game_deals_providers": ["cheapshark"],
            "game_deals_cheapshark_stores": ["1"],
        }
        self.assertTrue(settings.SETTINGS.apply_changes(previous))
        with patch("app.ui.main_window.SettingsDialog") as dialog_type, \
                patch.object(repo, "sync_builtin_sources", side_effect=DatabaseError("sync failed")), \
                patch.object(self.window, "_apply_settings_effects") as apply_effects, \
                patch.object(QMessageBox, "critical") as critical:
            dialog = dialog_type.return_value
            dialog.backup_reason = None
            dialog.exec.side_effect = [QDialog.DialogCode.Accepted, QDialog.DialogCode.Rejected]
            dialog.values.return_value = {
                "twitch_drops_enabled": True,
                "game_deals_enabled": True,
                "game_deals_import_mode": "new",
                "game_deals_providers": ["cheapshark", "ubisoft"],
                "game_deals_cheapshark_stores": ["2"],
            }
            self.window._open_settings()
        self.assertEqual(dialog.exec.call_count, 2)
        critical.assert_called_once()
        apply_effects.assert_not_called()
        for key, value in previous.items():
            self.assertEqual(settings.SETTINGS.get(key), value)
        dialog.deleteLater.assert_called_once()

    def test_builtin_notification_categories_are_disabled_by_default(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.new_records", False, autosave=False)
        window = self._new_tray_window()
        sources = repo.sync_builtin_sources(twitch_drops=True, game_deals=True)
        drop = insert_new_items(
            sources[TWITCH_DROPS_URL], [{"guid": "drop", "title": "Twitch drop"}])[0]
        deal = insert_new_items(
            sources[ITCH_SALES_URL], [{"guid": "deal", "title": "Game deal"}])[0]
        window._source_finished(CheckResult(sources[TWITCH_DROPS_URL], "ok", [drop]))
        window._source_finished(CheckResult(sources[ITCH_SALES_URL], "ok", [deal]))
        window._refresh_finished()
        self.tray_messages.assert_not_called()
        self.assertEqual(repo.get_item(drop["id"])["notified"], 0)
        self.assertEqual(repo.get_item(deal["id"])["notified"], 0)

    def test_game_deals_have_a_grouped_notification_and_dedicated_sound(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.new_records", False, autosave=False)
        settings.SETTINGS.set("notify.game_deals", True, autosave=False)
        window = self._new_tray_window()
        sources = repo.sync_builtin_sources(twitch_drops=False, game_deals=True)
        first = sources[ITCH_SALES_URL]
        second = sources[CHEAPSHARK_DEALS_URL]
        first_item = insert_new_items(first, [{"guid": "sale", "title": "Game sale"}])[0]
        second_item = insert_new_items(second, [{"guid": "free", "title": "Free game"}])[0]
        with patch.object(window._sound_player, "play", return_value=True) as play:
            window._source_finished(CheckResult(first, "ok", [first_item]))
            window._source_finished(CheckResult(second, "ok", [second_item]))
            window._refresh_finished()
        self.tray_messages.assert_called_once_with(
            tr("set_notify_game_deals"), tr("ntf_game_deals", n=2, m=2),
            QSystemTrayIcon.MessageIcon.Information, 10_000)
        play.assert_called_once_with("sound8.wav", 70)
        self.assertEqual(repo.get_item(first_item["id"])["notified"], 1)
        self.assertEqual(repo.get_item(second_item["id"])["notified"], 1)

    def test_individual_game_deal_notifications_follow_the_category_toggle(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.mode", "individual", autosave=False)
        settings.SETTINGS.set("notify.game_deals", True, autosave=False)
        window = self._new_tray_window()
        deals = repo.sync_builtin_sources(twitch_drops=False, game_deals=True)[ITCH_SALES_URL]
        ordinary = repo.add_source("rss", "https://example.test/feed", "News source")
        deal = insert_new_items(deals, [{"guid": "deal", "title": "Game deal"}])[0]
        news = insert_new_items(ordinary, [{"guid": "news", "title": "News"}])[0]
        with patch.object(window._sound_player, "play") as play:
            window._source_finished(CheckResult(deals, "ok", [deal]))
            window._source_finished(CheckResult(ordinary, "ok", [news]))
            window._refresh_finished()
            self.assertEqual({entry.args[0] for entry in self.tray_messages.call_args_list},
                             {"Game deal", "News"})
            play.assert_not_called()

        self.tray_messages.reset_mock()
        settings.SETTINGS.set("notify.game_deals", False, autosave=False)
        ignored = insert_new_items(deals, [{"guid": "ignored", "title": "Ignored deal"}])[0]
        window._source_finished(CheckResult(deals, "ok", [ignored]))
        window._refresh_finished()
        self.tray_messages.assert_not_called()
        self.assertEqual(repo.get_item(ignored["id"])["notified"], 1)
        self.assertEqual(repo.get_source(deals)["kind"], GAME_DEALS_KIND)

    def test_per_category_grouping_overrides_global_mode_independently(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.mode", "summary", autosave=False)
        settings.SETTINGS.set("notify.article_grouping", "individual", autosave=False)
        settings.SETTINGS.set("notify.game_deals_grouping", "summary", autosave=False)
        settings.SETTINGS.set("notify.game_deals", True, autosave=False)
        window = self._new_tray_window()
        deals = repo.sync_builtin_sources(twitch_drops=False, game_deals=True)[ITCH_SALES_URL]
        news_source = repo.add_source("rss", "https://example.test/feed", "News source")
        deal = insert_new_items(deals, [{"guid": "deal", "title": "Game deal"}])[0]
        news = insert_new_items(news_source, [{"guid": "news", "title": "News"}])[0]
        with patch.object(window._sound_player, "play"):
            window._source_finished(CheckResult(deals, "ok", [deal]))
            window._source_finished(CheckResult(news_source, "ok", [news]))
            window._refresh_finished()
        titles = [call.args[0] for call in self.tray_messages.call_args_list]
        self.assertIn("News", titles, "articles use their own individual grouping")
        self.assertIn(tr("set_notify_game_deals"), titles,
                      "game deals use their own summary grouping")
        self.assertEqual(repo.get_item(deal["id"])["notified"], 1)
        self.assertEqual(repo.get_item(news["id"])["notified"], 1)

    def test_game_deals_grouping_by_store_sends_one_notification_per_store(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.new_records", False, autosave=False)
        settings.SETTINGS.set("notify.game_deals", True, autosave=False)
        settings.SETTINGS.set("notify.game_deals_grouping", "by_store", autosave=False)
        window = self._new_tray_window()
        sources = repo.sync_builtin_sources(twitch_drops=False, game_deals=True)
        first = sources[ITCH_SALES_URL]
        second = sources[CHEAPSHARK_DEALS_URL]
        first_item = insert_new_items(first, [{"guid": "sale", "title": "Game sale"}])[0]
        second_item = insert_new_items(second, [{"guid": "free", "title": "Free game"}])[0]
        with patch.object(window._sound_player, "play") as play:
            window._source_finished(CheckResult(first, "ok", [first_item]))
            window._source_finished(CheckResult(second, "ok", [second_item]))
            window._refresh_finished()
        self.assertEqual(self.tray_messages.call_count, 2)
        expected = {
            repo.get_source(first)["name"]: tr("ntf_game_deals_by_store", n=1),
            repo.get_source(second)["name"]: tr("ntf_game_deals_by_store", n=1),
        }
        self.assertEqual(
            {(call.args[0], call.args[1])
             for call in self.tray_messages.call_args_list},
            set(expected.items()))
        self.assertEqual(play.call_count, 2)
        self.assertEqual(repo.get_item(first_item["id"])["notified"], 1)
        self.assertEqual(repo.get_item(second_item["id"])["notified"], 1)

    def test_individual_limit_is_per_category_and_overflow_uses_category_summary(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.mode", "individual", autosave=False)
        settings.SETTINGS.set("notify.individual_limit", 1, autosave=False)
        settings.SETTINGS.set("notify.game_deals", True, autosave=False)
        window = self._new_tray_window()
        deals = repo.sync_builtin_sources(twitch_drops=False, game_deals=True)[ITCH_SALES_URL]
        news_source = repo.add_source("rss", "https://example.test/feed", "News source")
        deal_items = insert_new_items(deals, [
            {"guid": "deal-a", "title": "Deal A"},
            {"guid": "deal-b", "title": "Deal B"}])
        news_items = insert_new_items(news_source, [
            {"guid": "news-a", "title": "News A"},
            {"guid": "news-b", "title": "News B"}])
        with patch.object(window, "_show_notification", return_value=True) as show, \
                patch.object(window._sound_player, "play") as play:
            window._source_finished(CheckResult(deals, "ok", deal_items))
            window._source_finished(CheckResult(news_source, "ok", news_items))
            window._refresh_finished()
        pairs = [(call.args[0], call.args[1]) for call in show.call_args_list]
        self.assertCountEqual(pairs, [
            ("News A", "News source"),
            (tr("set_notify_new"), tr("ntf_new_records", n=1, m=1)),
            ("Deal A", repo.get_source(deals)["name"]),
            (tr("set_notify_game_deals"), tr("ntf_game_deals", n=1, m=1)),
        ])
        self.assertEqual(
            [entry.args[0] for entry in play.call_args_list],
            [settings.SETTINGS.get("sounds.new_records"),
             settings.SETTINGS.get("sounds.game_deals")])

    def test_notification_sounds_use_category_settings_and_do_not_repeat(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("sounds.new_records_volume", 46, autosave=False)
        settings.SETTINGS.set("sounds.new_records", "general.wav", autosave=False)
        settings.SETTINGS.set("sounds.priority", "priority.wav", autosave=False)
        settings.SETTINGS.set("sounds.favorite_words", "words.wav", autosave=False)
        settings.SETTINGS.set("sounds.priority_volume", 23, autosave=False)
        settings.SETTINGS.set("sounds.favorite_words_volume", 88, autosave=False)
        window = self._new_tray_window()
        source_id = repo.add_source("rss", "https://example.test/feed", priority=1)
        self.assertTrue(repo.replace_favorite_words([favorite_word("koala")], []))
        item = insert_new_items(source_id, [{"guid": "a", "title": "koala"}])[0]
        with patch.object(window._sound_player, "play", return_value=True) as play:
            window._source_finished(CheckResult(source_id, "ok", [item]))
            window._refresh_finished()
            self.assertEqual([entry.args for entry in play.call_args_list],
                             [("general.wav", 46), ("priority.wav", 23), ("words.wav", 88)])
            self.assertEqual(self.tray_messages.call_count, 3)
            window._source_finished(CheckResult(source_id, "ok", [item]))
            window._refresh_finished()
            self.assertEqual(play.call_count, 3)
            self.assertEqual(self.tray_messages.call_count, 3)

    def test_silent_mode_keeps_notifications_and_stops_current_sound(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        with patch("app.ui.main_window.SettingsDialog") as dialog_type, \
                patch.object(window._sound_player, "stop") as stop:
            dialog_type.return_value.backup_reason = None
            dialog_type.return_value.exec.return_value = QDialog.DialogCode.Accepted
            dialog_type.return_value.values.return_value = {"sounds.enabled": False}
            window.settings_action.trigger()
            stop.assert_called_once()
            dialog_type.return_value.deleteLater.assert_called_once()
        source_id = repo.add_source("rss", "https://example.test/feed", priority=1)
        self.assertTrue(repo.replace_favorite_words([favorite_word("koala")], []))
        item = insert_new_items(source_id, [{"guid": "a", "title": "koala"}])[0]
        with patch.object(window._sound_player, "play") as play:
            window._source_finished(CheckResult(source_id, "ok", [item]))
            window._refresh_finished()
            play.assert_not_called()
        self.assertEqual(self.tray_messages.call_count, 3)
        self.assertEqual(repo.get_item(item["id"])["notified"], 1)

    def test_individual_notifications_use_article_source_and_favicon_without_sound(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.mode", "individual", autosave=False)
        window = self._new_tray_window()
        first = repo.add_source("rss", "https://first.example.test/feed", "First source", priority=1)
        second = repo.add_source("rss", "https://second.example.test/feed", "Second source")
        self.assertTrue(repo.replace_favorite_words([favorite_word("koala")], []))
        first_item = insert_new_items(first, [{"guid": "a", "title": "First article koala"}])[0]
        second_item = insert_new_items(first, [{"guid": "b", "title": "Second article"}])[0]
        third_item = insert_new_items(second, [{"guid": "c", "title": "Third article"}])[0]
        window._refresh_sources()
        icons = {
            first: QIcon(window.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)),
            second: QIcon(window.style().standardIcon(QStyle.StandardPixmap.SP_DriveHDIcon)),
        }
        for source_id, icon in icons.items():
            window._source_icons[window._favicon_urls[source_id]] = icon

        with patch.object(window._toast_dispatcher, "submit", return_value=False), \
                patch.object(window._sound_player, "play") as play:
            window._source_finished(CheckResult(first, "ok", [first_item, second_item]))
            window._source_finished(CheckResult(second, "ok", [third_item]))
            window._refresh_finished()
            play.assert_not_called()
            self.assertEqual(self.tray_messages.call_count, 3)
            by_title = {call.args[0]: call for call in self.tray_messages.call_args_list}
            for item, source_name in ((first_item, "First source"),
                                      (second_item, "First source"),
                                      (third_item, "Second source")):
                call = by_title[item["title"]]
                self.assertEqual(call.args[1], source_name)
                self.assertEqual(
                    call.args[2].cacheKey(), icons[item["source_id"]].cacheKey(),
                    item["title"])
                self.assertEqual(call.args[3], 10_000)
                self.assertEqual(repo.get_item(item["id"])["notified"], 1)

            window._source_finished(CheckResult(first, "ok", [first_item, second_item]))
            window._source_finished(CheckResult(second, "ok", [third_item]))
            window._refresh_finished()
            self.assertEqual(self.tray_messages.call_count, 3)
        self.assertTrue(settings.SETTINGS.get("sounds.enabled"))

    def test_individual_notification_passes_cached_favicon_to_native_toast(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.mode", "individual", autosave=False)
        window = self._new_tray_window()
        source_id = repo.add_source("rss", "https://example.test/feed", "Source")
        window._refresh_sources()
        icon_url = window._favicon_urls[source_id]
        icon_path = paths.IMAGES_CACHE / "source.png"
        with patch("app.ui.main_window.ImageCache.cached_path", return_value=icon_path) as cached, \
                patch.object(window._toast_dispatcher, "submit", return_value=True) as native:
            self.assertTrue(window._show_notification("Article", "Source", source_id))
        cached.assert_called_once_with(icon_url)
        self.assertEqual(native.call_args.args[:3], ("Article", "Source", icon_path))
        self.assertIn("on_failure", native.call_args.kwargs)

    def test_individual_notification_failure_releases_only_the_failed_article(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.mode", "individual", autosave=False)
        window = self._new_tray_window()
        source_id = repo.add_source("rss", "https://example.test/feed", "Source")
        delivered = insert_new_items(source_id, [{"guid": "ok", "title": "Delivered"}])[0]
        failed = insert_new_items(source_id, [{"guid": "retry", "title": "Retry"}])[0]

        def deliver(title, body, source_id=None, failure_ids=None):
            return title == "Delivered"

        with patch.object(window, "_show_notification", side_effect=deliver):
            window._source_finished(CheckResult(source_id, "ok", [delivered, failed]))
            window._refresh_finished()
        self.assertEqual(repo.get_item(delivered["id"])["notified"], 1)
        self.assertEqual(repo.get_item(failed["id"])["notified"], 0)

        with patch.object(window, "_show_notification", return_value=True) as show:
            window._source_finished(CheckResult(source_id, "ok", [failed]))
            window._refresh_finished()
        show.assert_called_once_with(
            "Retry", "Source", source_id=source_id, failure_ids={failed["id"]})
        self.assertEqual(repo.get_item(failed["id"])["notified"], 1)

    def test_eventual_native_toast_failure_releases_item_for_next_refresh(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        settings.SETTINGS.set("notify.mode", "individual", autosave=False)
        window = self._new_tray_window()
        source_id = repo.add_source("rss", "https://example.test/feed", "Source")
        item = insert_new_items(source_id, [{"guid": "retry", "title": "Retry"}])[0]
        callbacks = []

        def queue_toast(title, body, icon_path=None, on_failure=None, duration_ms=None):
            callbacks.append(on_failure)
            return True

        with patch.object(window._toast_dispatcher, "submit", side_effect=queue_toast), \
                patch.object(window, "_show_tray_notification", return_value=False):
            window._source_finished(CheckResult(source_id, "ok", [item]))
            window._refresh_finished()
            self.assertEqual(repo.get_item(item["id"])["notified"], 1)
            callbacks[0]()
            self.assertEqual(repo.get_item(item["id"])["notified"], 0)
            self.assertIn(item["id"], window._new_item_ids)
            with patch.object(window._toast_dispatcher, "submit", return_value=True):
                window._refresh_finished()
        self.assertEqual(repo.get_item(item["id"])["notified"], 1)
        self.assertNotIn(item["id"], window._new_item_ids)

    def test_startup_grouped_setting_forces_grouped_once_then_individual(self):
        # New setting: with notify.startup_grouped the startup check is always grouped;
        # subsequent checks are unaffected (individual mode applies again).
        settings.SETTINGS.set("notify.mode", "individual", autosave=False)
        settings.SETTINGS.set("notify.startup_grouped", True, autosave=False)
        settings.SETTINGS.set("notify.new_records", True, autosave=False)
        window = self._new_tray_window()
        source_id = repo.add_source("rss", "https://example.test/feed", "Source")
        first = insert_new_items(source_id, [
            {"guid": "a", "title": "A"}, {"guid": "b", "title": "B"}])
        window._startup_grouped_pending = True  # what _begin_automatic_updates sets at startup
        window._new_item_ids.update(item["id"] for item in first)
        with patch.object(window, "_show_notification", return_value=True) as show:
            window._notify_new_items()
            self.assertEqual(show.call_count, 1, "startup check must be a single grouped notification")
        self.assertFalse(window._startup_grouped_pending, "startup grouping is consumed once")

        second = insert_new_items(source_id, [
            {"guid": "c", "title": "C"}, {"guid": "d", "title": "D"}])
        window._new_item_ids.update(item["id"] for item in second)
        with patch.object(window, "_show_notification", return_value=True) as show:
            window._notify_new_items()
            self.assertEqual(show.call_count, 2, "later checks use individual mode again")

    def test_individual_notification_mode_silences_network_restored_sound(self):
        settings.SETTINGS.set("notify.mode", "individual", autosave=False)
        settings.SETTINGS.set("notify.net_lost", False, autosave=False)
        window = self._new_tray_window()
        with patch.object(window._sound_player, "play") as play:
            window._network_checked(False)
            window._network_checked(True)
        play.assert_not_called()
        self.tray_messages.assert_called_once_with(
            tr("ntf_net_restored_title"), tr("ntf_net_restored_body"),
            QSystemTrayIcon.MessageIcon.Information, 10_000)

    def test_switching_to_individual_notifications_stops_current_sound(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        with patch("app.ui.main_window.SettingsDialog") as dialog_type, \
                patch.object(window._sound_player, "stop") as stop:
            dialog_type.return_value.backup_reason = None
            dialog_type.return_value.exec.return_value = QDialog.DialogCode.Accepted
            dialog_type.return_value.values.return_value = {"notify.mode": "individual"}
            window.settings_action.trigger()
        stop.assert_called_once()
        self.assertTrue(settings.SETTINGS.get("sounds.enabled"))

    def test_notification_ignores_duplicate_claims_and_deleted_sources(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        first = repo.add_source("rss", "https://example.test/one")
        second = repo.add_source("rss", "https://example.test/two")
        a = insert_new_items(first, [{"guid": "a", "title": "A"}])[0]
        b = insert_new_items(second, [{"guid": "b", "title": "B"}])[0]
        window._source_finished(CheckResult(first, "ok", [a, a]))
        window._source_finished(CheckResult(second, "ok", [b]))
        repo.delete_sources([second])
        window._refresh_finished()
        self.tray_messages.assert_called_once_with(
            tr("set_notify_new"), tr("ntf_new_records", n=1, m=1),
            QSystemTrayIcon.MessageIcon.Information, 10_000)
        window._source_finished(CheckResult(first, "ok", [a]))
        window._refresh_finished()
        self.tray_messages.assert_called_once()
        self.assertEqual(repo.get_item(a["id"])["notified"], 1)

    def test_disabled_or_unavailable_notifications_do_not_mark_items(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        source_id = repo.add_source("rss", "https://example.test/feed")
        items = insert_new_items(source_id, [
            {"guid": str(index), "title": str(index)} for index in range(4)])
        settings.SETTINGS.set("notify.new_records", False, autosave=False)
        window._source_finished(CheckResult(source_id, "ok", [items[0]]))
        window._refresh_finished()
        settings.SETTINGS.set("notify.new_records", True, autosave=False)
        with patch.object(QSystemTrayIcon, "supportsMessages", return_value=False):
            window._source_finished(CheckResult(source_id, "ok", [items[1]]))
            window._refresh_finished()
        with patch.object(window, "_tray_available", return_value=False):
            window._source_finished(CheckResult(source_id, "ok", [items[2]]))
            window._refresh_finished()
        window._quitting = True
        window._source_finished(CheckResult(source_id, "ok", [items[3]]))
        window._refresh_finished()
        self.tray_messages.assert_not_called()
        self.assertTrue(all(repo.get_item(item["id"])["notified"] == 0 for item in items))
        window._quitting = False
        window._refresh_finished()
        self.tray_messages.assert_not_called()

    def test_auto_mark_read_updates_the_current_entry(self):
        settings.SETTINGS.set("auto_mark_read_on_scroll", True, autosave=False)
        source_id = repo.add_source("rss", "https://example.test/auto-read")
        item = insert_new_items(source_id, [{"guid": "auto", "title": "Visible article"}])[0]
        self.window._refresh_sources()
        self.window._reload_items()
        self.window._current_item = repo.get_item(item["id"])
        with patch.object(self.window.items, "visualItemRect",
                          return_value=self.window.items.viewport().rect()):
            self.window._mark_visible_items_read()
        self.assertEqual(self.window._current_item["is_read"], 1)
        self.assertEqual(repo.get_item(item["id"])["is_read"], 1)

    def test_manual_read_and_unread_sync_article_controls(self):
        source_id = repo.add_source("rss", "https://example.test/manual-read")
        item = insert_new_items(source_id, [{"guid": "manual", "title": "Article"}])[0]
        self.window._refresh_sources()
        self.window._reload_items()
        entry = repo.get_item(item["id"])
        self.window._current_item = entry

        self.window._mark_current_read()
        self.assertEqual(entry["is_read"], 1)
        self.assertEqual(repo.get_item(item["id"])["is_read"], 1)
        self.assertTrue(self.window.mark_unread_button.isEnabled())
        self.assertFalse(self.window.mark_read_action.isEnabled())

        self.window._mark_current_unread()
        self.assertEqual(entry["is_read"], 0)
        self.assertEqual(repo.get_item(item["id"])["is_read"], 0)
        self.assertFalse(self.window.mark_unread_button.isEnabled())
        self.assertTrue(self.window.mark_read_action.isEnabled())

    def test_mark_read_header_buttons_mark_selected_and_everything(self):
        # TZ 4.9: header buttons bulk-mark articles read, with confirmation
        # for the global one; the context menu keeps the per-source action.
        first = repo.add_source("rss", "https://example.test/a", name="A")
        second = repo.add_source("rss", "https://example.test/b", name="B")
        items = (insert_new_items(first, [{"guid": "a1", "title": "A1"},
                                               {"guid": "a2", "title": "A2"}])
                 + insert_new_items(second, [{"guid": "b1", "title": "B1"}]))
        self.window._refresh_sources()
        self.window._reload_items()
        self.assertFalse(self.window.mark_sources_read_button.isEnabled())

        self.window.sources.selectRow(0)
        self.assertTrue(self.window.mark_sources_read_button.isEnabled())
        self.window.mark_sources_read_button.click()
        self.assertTrue(all(repo.get_item(item["id"])["is_read"]
                            for item in items[:2]))
        self.assertEqual(repo.get_item(items[2]["id"])["is_read"], 0)

        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.No) as question:
            self.window.mark_all_button.click()
            question.assert_called_once()
            self.assertEqual(repo.get_item(items[2]["id"])["is_read"], 0)
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes):
            self.window.mark_all_button.click()
        self.assertTrue(all(repo.get_item(item["id"])["is_read"] for item in items))

    def test_ignored_shorts_stay_in_the_list_but_never_notify(self):
        # TZ 7.2: with youtube_ignore_shorts a Shorts item lives in the article
        # list yet is never claimed for notifications.
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        source_id = repo.add_source(
            "youtube", "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22)
        shorts_item, long_item = insert_new_items(source_id, [
            {"guid": "short", "title": "Short video",
             "url": "https://www.youtube.com/shorts/ABCdefGH123"},
            {"guid": "long", "title": "Long video",
             "url": "https://www.youtube.com/watch?v=M7lc1UVf-VE"}])
        settings.SETTINGS.set("youtube_ignore_shorts", True, autosave=False)
        window._source_finished(CheckResult(source_id, "ok", [shorts_item, long_item]))
        window._refresh_finished()
        self.assertEqual(repo.get_item(shorts_item["id"])["notified"], 0)
        self.assertEqual(repo.get_item(long_item["id"])["notified"], 1)
        self.assertEqual(self.tray_messages.call_count, 1)

        # With the flag off a Shorts item notifies like any other article.
        settings.SETTINGS.set("youtube_ignore_shorts", False, autosave=False)
        another_short = insert_new_items(source_id, [
            {"guid": "short-2", "title": "Another short",
             "url": "https://www.youtube.com/shorts/3mwmwKBb44c"}])[0]
        window._source_finished(CheckResult(source_id, "ok", [another_short]))
        window._refresh_finished()
        self.assertEqual(repo.get_item(another_short["id"])["notified"], 1)
        self.assertEqual(self.tray_messages.call_count, 2)

    def test_notification_claim_handles_large_batches(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        items = insert_new_items(source_id, [
            {"guid": str(index), "title": str(index)} for index in range(1100)])
        ids = {item["id"] for item in items}
        claimed = repo.claim_items_for_notification(ids)
        self.assertEqual(len(claimed), 1100)
        self.assertEqual({item["source_id"] for item in claimed}, {source_id})
        self.assertEqual(repo.claim_items_for_notification(ids), [])
        repo.release_items_for_notification(ids)
        self.assertTrue(all(repo.get_item(item["id"])["notified"] == 0 for item in items))
        self.assertEqual(len(repo.claim_items_for_notification(ids)), 1100)
        self.assertEqual(repo.claim_items_for_notification(set()), [])

    def test_failed_notification_delivery_releases_items_for_retry(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        source_id = repo.add_source("rss", "https://example.test/feed")
        item = insert_new_items(source_id, [{"guid": "retry", "title": "Retry"}])[0]
        window._source_finished(CheckResult(source_id, "ok", [item]))
        with patch.object(window, "_show_notification", return_value=False):
            window._refresh_finished()
        self.assertEqual(repo.get_item(item["id"])["notified"], 0)
        window._source_finished(CheckResult(source_id, "ok", [item]))
        window._refresh_finished()
        self.assertEqual(repo.get_item(item["id"])["notified"], 1)

    def test_notification_database_failure_is_reported_without_claiming(self):
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        source_id = repo.add_source("rss", "https://example.test/feed")
        item = insert_new_items(source_id, [{"guid": "a", "title": "A"}])[0]
        window._source_finished(CheckResult(source_id, "ok", [item]))
        with patch.object(repo, "claim_items_for_notification", side_effect=DatabaseError("test")):
            window._refresh_finished()
        self.tray_messages.assert_not_called()
        self.assertEqual(repo.get_item(item["id"])["notified"], 0)
        self.assertEqual(window.statusBar().currentMessage(), tr("err_db", err="test"))

    def test_quit_from_tray_cancels_active_worker_and_emits_signal(self):
        server = self._start_server()
        repo.add_source("rss", f"http://127.0.0.1:{server.server_port}/feed")
        settings.SETTINGS.set("startup_check_mode", "never", autosave=False)
        window = self._new_tray_window()
        quits = []
        window.quit_requested.connect(lambda: quits.append(True))
        window._check_due_sources()
        self.assertTrue(wait_until(server.arrived.is_set))
        worker = window._worker
        self.assertIsNotNone(worker)
        with patch.object(worker, "cancel", wraps=worker.cancel) as cancel:
            window.close()
            self.assertTrue(wait_until(lambda: not window.isVisible()))
            self.assertIs(window._worker, worker)
            cancel.assert_not_called()
            self.assertEqual(quits, [])
            window._quit_application()
            self.assertTrue(wait_until(lambda: window._worker is None))
            self.assertTrue(wait_until(lambda: len(quits) == 1))
            cancel.assert_called()
        self.assertFalse(window._schedule_timer.isActive())
        with patch.object(window, "_start_refresh") as refresh:
            window._check_due_sources()
            refresh.assert_not_called()

    def test_shutdown_waits_for_active_worker_before_database_close(self):
        server = self._start_server()
        source_id = repo.add_source("rss", f"http://127.0.0.1:{server.server_port}/feed")
        self.window._check_due_sources()
        self.assertTrue(wait_until(server.arrived.is_set))
        worker = self.window._worker
        with patch.object(self.window._toast_dispatcher, "shutdown",
                          wraps=self.window._toast_dispatcher.shutdown) as toast_shutdown:
            self.window.shutdown()
        toast_shutdown.assert_called_once_with()
        self.assertFalse(worker.isRunning())
        self.assertFalse(self.window._schedule_timer.isActive())
        self.assertIsNotNone(repo.get_source(source_id))

    def test_initial_layout_keeps_source_names_and_primary_button_visible(self):
        self.assertEqual(self.window.statusBar().currentMessage(), tr("ready"))
        self.assertGreaterEqual(self.window.sources.columnWidth(1), 80)
        image = self.window.add_button.grab().toImage()
        color = image.pixelColor(image.width() // 2, 4)
        self.assertGreater(color.blue(), color.red())
        self.assertGreater(color.blue(), color.green())

    def test_app_menus_use_visible_qmenu_bar_instead_of_header_buttons(self):
        self.window.resize(self.window.minimumWidth(), self.window.minimumHeight())
        self.app.processEvents()
        menu_bar = self.window.menuBar()
        self.assertIsInstance(menu_bar, QMenuBar)
        self.assertTrue(menu_bar.isVisible())
        self.assertGreater(menu_bar.height(), 0)
        self.assertGreaterEqual(self.window.centralWidget().y(), menu_bar.height())
        self.assertEqual([action.text() for action in menu_bar.actions()],
                         [tr("menu_file"), tr("menu_view"), tr("menu_tools")])
        self.assertIn(self.window.import_opml_action, self.window.file_menu.actions())
        self.assertIn(self.window.export_opml_action, self.window.file_menu.actions())
        self.assertIn(self.window.backup_action, self.window.file_menu.actions())
        self.assertIn(self.window.restore_action, self.window.file_menu.actions())
        self.assertIn(self.window.refresh_action, self.window.tools_menu.actions())
        self.assertIn(self.window.pause_action, self.window.tools_menu.actions())
        self.assertIn(self.window.settings_action, self.window.tools_menu.actions())
        self.assertIn(self.window._theme_actions["light"], self.window.view_menu.actions())
        self.assertIn(self.window._theme_actions["dark"], self.window.view_menu.actions())
        self.assertIn(self.window.offline_action, self.window.view_menu.actions())
        for name in ("fileMenuButton", "viewMenuButton", "nextUnreadHeaderButton",
                     "settingsButton", "pauseUpdatesButton", "offlineModeButton"):
            self.assertIsNone(self.window.findChild(QWidget, name))

    def test_source_filter_has_an_icon_for_every_platform(self):
        combo = self.window.source_type_combo
        platform_items = {combo.itemData(index) for index in range(combo.count())
                          if combo.itemData(index) in PLATFORMS}
        self.assertEqual(platform_items, set(PLATFORMS))
        self.assertEqual(set(self.window._platform_icons), set(PLATFORMS))
        for kind in PLATFORMS:
            with self.subTest(kind=kind):
                index = combo.findData(kind)
                self.assertGreaterEqual(index, 0)
                icon = combo.itemIcon(index)
                self.assertFalse(icon.isNull())
                self.assertFalse(icon.pixmap(16, 16).isNull())

    def test_source_filter_priority_and_regular_have_distinct_icons(self):
        combo = self.window.source_type_combo
        icons = {}
        for data, filename in (("priority", "priority.svg"),
                               ("non_priority", "regular.svg")):
            with self.subTest(filter=data):
                index = combo.findData(data)
                self.assertGreaterEqual(index, 0)
                icon = combo.itemIcon(index)
                expected = QIcon(str(paths.ASSETS_IMAGES / "platforms" / filename))
                self.assertFalse(icon.isNull())
                self.assertEqual(icon.pixmap(16, 16).toImage(),
                                 expected.pixmap(16, 16).toImage())
                icons[data] = icon.pixmap(16, 16).toImage()
        self.assertNotEqual(icons["priority"], icons["non_priority"])

    def test_source_filter_features_twitch_drops_and_game_deals(self):
        repo.add_source(TWITCH_DROPS_KIND, TWITCH_DROPS_URL, name="Drops")
        repo.add_source(GAME_DEALS_KIND, ITCH_SALES_URL, name="Deals")
        repo.add_source("rss", "https://example.test/feed", name="RSS")
        self.window._refresh_sources()
        combo = self.window.source_type_combo

        def rows() -> set[str]:
            return {self.window.sources.item(row, 1).text()
                    for row in range(self.window.sources.rowCount())}

        self.assertLess(combo.findData("non_priority"), combo.findData(TWITCH_DROPS_KIND))
        self.assertLess(combo.findData(TWITCH_DROPS_KIND), combo.findData(GAME_DEALS_KIND))
        self.assertLess(combo.findData(GAME_DEALS_KIND), combo.findData("youtube"))
        for kind, expected in ((TWITCH_DROPS_KIND, {"Drops"}),
                               (GAME_DEALS_KIND, {"Deals"})):
            with self.subTest(kind=kind):
                index = combo.findData(kind)
                self.assertGreaterEqual(index, 0)
                self.assertEqual(combo.itemText(index), tr(PLATFORMS[kind].i18n_key))
                self.assertFalse(combo.itemIcon(index).isNull())
                combo.setCurrentIndex(index)
                self.assertEqual(rows(), expected)

    def test_youtube_filter_uses_platform_icon_instead_of_channel_avatar(self):
        from PySide6.QtGui import QPixmap

        feed = "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22
        source_id = repo.add_source("youtube", feed, name="YT")
        self.window._refresh_sources()
        combo = self.window.source_type_combo
        youtube_index = combo.findData("youtube")
        platform_icon = QIcon(str(paths.ASSETS_IMAGES / "platforms" / "youtube.svg"))
        self.assertFalse(combo.itemIcon(youtube_index).isNull())
        self.assertEqual(combo.itemIcon(youtube_index).pixmap(16, 16).toImage(),
                         platform_icon.pixmap(16, 16).toImage())

        pixmap = QPixmap(8, 8)
        pixmap.fill(QColor("orange"))
        avatar_icon = QIcon(pixmap)
        self.window._source_icons[self.window._avatar_urls[source_id]] = avatar_icon
        self.window._refresh_sources()
        self.assertEqual(combo.itemIcon(youtube_index).pixmap(16, 16).toImage(),
                         platform_icon.pixmap(16, 16).toImage())
        self.assertNotEqual(combo.itemIcon(youtube_index).pixmap(16, 16).toImage(),
                            avatar_icon.pixmap(16, 16).toImage())

    def test_type_combo_grows_sites_with_two_sources_and_shrinks_back(self):
        # TZ 4.x: a plain-RSS site holding 2+ sources becomes a filter entry;
        # its icon comes from the loaded favicon of one of those sources.
        feed = "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22
        repo.add_source("youtube", feed, name="YT")
        first = repo.add_source("rss", "https://4pda.to/page/1", name="4PDA one")
        second = repo.add_source("rss", "https://4pda.to/page/2", name="4PDA two")
        repo.add_source("rss", "https://lenta.ru/rss", name="Lenta")
        self.window._refresh_sources()
        combo = self.window.source_type_combo

        def site_items() -> list[str]:
            return [combo.itemData(index) for index in range(combo.count())
                    if str(combo.itemData(index)).startswith("site:")]

        self.assertEqual(site_items(), ["site:4pda.to"])
        self.assertEqual(combo.itemText(combo.findData("site:4pda.to")), "4pda.to (2)")

        # the entry filters the table to that site only
        combo.setCurrentIndex(combo.findData("site:4pda.to"))
        self.assertEqual(self.window._source_filter, "site:4pda.to")
        self.assertEqual(self.window.sources.rowCount(), 2)

        # an icon picked up from the loaded favicon map
        from PySide6.QtGui import QIcon, QPixmap
        pixmap = QPixmap(8, 8)
        pixmap.fill(Qt.GlobalColor.blue)
        self.window._source_icons["https://4pda.to/favicon.ico"] = QIcon(pixmap)
        self.window._refresh_sources()
        self.assertFalse(combo.itemIcon(combo.findData("site:4pda.to")).isNull())

        # back to a single source: the auto entry disappears, filter resets
        repo.delete_sources([second])
        self.window._refresh_sources()
        self.assertEqual(site_items(), [])
        self.assertEqual(self.window._source_filter, "all")

    def test_source_filter_combo_priority_words_and_status(self):
        # TZ 4.x: the feeds combo doubles as the source filter - priority,
        # regular, favorite-words coverage and check status.
        priority = repo.add_source("rss", "https://example.test/a", name="A", priority=1)
        plain = repo.add_source("rss", "https://example.test/b", name="B")
        with_words = repo.add_source("rss", "https://example.test/c", name="C")
        broken = repo.add_source("rss", "https://example.test/d", name="D")
        for source_id, status, error in ((broken, "error", "boom"), (plain, "ok", None)):
            source = repo.get_source(source_id)
            repo.record_source_check(source_id, status, expected_url=source["url"],
                                     expected_kind=source["kind"], error=error)
        self.assertTrue(repo.replace_favorite_words([
            favorite_word("news", scope="selected", source_ids=[with_words]),
        ], []))
        combo = self.window.source_type_combo
        self.window._refresh_sources()

        def rows() -> set[str]:
            return {self.window.sources.item(row, 1).text()
                    for row in range(self.window.sources.rowCount())}

        for value, expected in (("all", {"A", "B", "C", "D"}),
                                ("priority", {"A"}),
                                ("non_priority", {"B", "C", "D"}),
                                ("fav_words", {"C"}),
                                ("no_fav_words", {"A", "B", "D"}),
                                ("status_ok", {"B"}),
                                ("status_error", {"D"})):
            with self.subTest(filter=value):
                combo.setCurrentIndex(combo.findData(value))
                self.assertEqual(rows(), expected)
        combo.setCurrentIndex(combo.findData("all"))

    def test_source_status_column_sorts_by_numeric_status(self):
        error_id = repo.add_source("rss", "https://example.test/error", "Error")
        ok_id = repo.add_source("rss", "https://example.test/ok", "OK")
        never_id = repo.add_source("rss", "https://example.test/never", "Never")
        disabled_id = repo.add_source("rss", "https://example.test/disabled", "Disabled")
        checking_id = repo.add_source("rss", "https://example.test/checking", "Checking")
        repo.update_source(error_id, last_status="error", last_error="HTTP 500")
        repo.update_source(ok_id, last_status="ok")
        repo.update_source(disabled_id, enabled=0)
        self.window._checking.add(checking_id)
        self.window._refresh_sources()

        self.window.sources.sortItems(3, Qt.SortOrder.AscendingOrder)
        self.assertEqual([self.window.sources.item(row, 3).data(SORT_ROLE)
                          for row in range(self.window.sources.rowCount())], [0, 1, 2, 3, 4])
        self.window.sources.sortItems(3, Qt.SortOrder.DescendingOrder)
        self.assertEqual([self.window.sources.item(row, 3).data(SORT_ROLE)
                          for row in range(self.window.sources.rowCount())], [4, 3, 2, 1, 0])

    def test_article_sort_options_have_icons(self):
        combo = self.window.article_sort_combo
        self.assertEqual([combo.itemData(index) for index in range(combo.count())],
                         ["date_desc", "date_asc", "source", "title", "unread_first"])
        images = []
        for index in range(combo.count()):
            with self.subTest(sort=combo.itemData(index)):
                icon = combo.itemIcon(index)
                self.assertFalse(icon.isNull())
                pixmap = icon.pixmap(16, 16)
                self.assertFalse(pixmap.isNull())
                images.append(pixmap.toImage())
        self.assertTrue(all(first != second
                            for index, first in enumerate(images)
                            for second in images[index + 1:]))

    def test_source_sort_options_have_distinct_icons(self):
        field_combo = self.window.sort_field_combo
        self.assertEqual([field_combo.itemData(index) for index in range(field_combo.count())],
                         list(range(1, 9)))
        field_images = []
        for index in range(field_combo.count()):
            with self.subTest(field=field_combo.itemData(index)):
                icon = field_combo.itemIcon(index)
                self.assertFalse(icon.isNull())
                pixmap = icon.pixmap(16, 16)
                self.assertFalse(pixmap.isNull())
                field_images.append(pixmap.toImage())
        self.assertTrue(all(first != second
                            for index, first in enumerate(field_images)
                            for second in field_images[index + 1:]))

        order_combo = self.window.sort_order_combo
        self.assertEqual([order_combo.itemData(index) for index in range(order_combo.count())],
                         [Qt.SortOrder.AscendingOrder.value,
                          Qt.SortOrder.DescendingOrder.value])
        order_images = []
        for index in range(order_combo.count()):
            with self.subTest(order=order_combo.itemData(index)):
                icon = order_combo.itemIcon(index)
                self.assertFalse(icon.isNull())
                pixmap = icon.pixmap(16, 16)
                self.assertFalse(pixmap.isNull())
                order_images.append(pixmap.toImage())
        self.assertNotEqual(order_images[0], order_images[1])

    def test_source_sort_combos_sync_with_header_clicks(self):
        # TZ 4.8: the panel dropdowns and the table header drive the same sort.
        combo = self.window.sort_field_combo
        order_combo = self.window.sort_order_combo
        self.assertEqual(combo.currentData(), 1)
        combo.setCurrentIndex(combo.findData(7))
        self.assertEqual(settings.SETTINGS.get("source_sort"), [7, 0])
        order_combo.setCurrentIndex(order_combo.findData(1))
        self.assertEqual(settings.SETTINGS.get("source_sort"), [7, 1])
        header = self.window.sources.horizontalHeader()
        self.assertEqual(header.sortIndicatorSection(), 7)
        self.assertEqual(header.sortIndicatorOrder(), Qt.SortOrder.DescendingOrder)
        self.window.sources.sortItems(2, Qt.SortOrder.AscendingOrder)
        self.assertEqual(combo.currentData(), 2)
        self.assertEqual(order_combo.currentData(), 0)
        self.assertEqual(settings.SETTINGS.get("source_sort"), [2, 0])

    def test_first_unread_source_button_selects_first_in_current_sort_order(self):
        zulu = repo.add_source("rss", "https://example.test/zulu", "Zulu")
        repo.add_source("rss", "https://example.test/alpha", "Alpha")
        mike = repo.add_source("rss", "https://example.test/mike", "Mike")
        insert_new_items(zulu, [{"guid": "zulu", "title": "Zulu article"}])
        insert_new_items(mike, [{"guid": "mike", "title": "Mike article"}])
        self.window._refresh_sources()
        button = self.window.first_unread_source_button

        self.assertEqual(button.objectName(), "firstUnreadSourceButton")
        self.assertEqual(button.text(), tr("first_unread_source_short"))
        self.assertFalse(button.icon().isNull())
        self.assertEqual(button.accessibleName(), tr("first_unread_source"))
        self.assertEqual(button.toolTip(), tr("first_unread_source"))
        self.assertTrue(button.isEnabled())

        self.window.sources.sortItems(NAME_COLUMN, Qt.SortOrder.AscendingOrder)
        button.click()
        self.assertEqual(self.window._selected_source_ids(), [mike])

        self.window.sources.sortItems(NAME_COLUMN, Qt.SortOrder.DescendingOrder)
        button.click()
        self.assertEqual(self.window._selected_source_ids(), [zulu])

    def test_first_unread_source_button_respects_filter_and_updates_after_read(self):
        rss = repo.add_source("rss", "https://example.test/rss", "RSS")
        feed = "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22
        youtube = repo.add_source("youtube", feed, "YouTube", priority=1)
        rss_item = insert_new_items(rss, [{"guid": "rss", "title": "RSS article"}])[0]
        insert_new_items(youtube, [{"guid": "video", "title": "Video article"}])
        self.window._refresh_sources()
        button = self.window.first_unread_source_button
        combo = self.window.source_type_combo

        combo.setCurrentIndex(combo.findData("youtube"))
        self.assertTrue(button.isEnabled())
        button.click()
        self.assertEqual(self.window._selected_source_ids(), [youtube])

        combo.setCurrentIndex(combo.findData("non_priority"))
        flags = list(DEFAULT_SOURCE_COLUMNS)
        flags[2] = False
        settings.SETTINGS.set("source_columns", flags)
        self.window._apply_source_columns()
        self.assertTrue(self.window.sources.isColumnHidden(2))
        self.assertTrue(button.isEnabled())
        button.click()
        self.assertEqual(self.window._selected_source_ids(), [rss])

        repo.mark_items_read([rss_item["id"]])
        self.window._update_source_read_state(rss)
        self.assertFalse(button.isEnabled())
        self.window.sources.clearSelection()
        button.click()
        self.assertEqual(self.window._selected_source_ids(), [])

        combo.setCurrentIndex(combo.findData("all"))
        self.assertTrue(button.isEnabled())

    def test_source_columns_can_be_hidden_and_restored(self):
        flags = list(DEFAULT_SOURCE_COLUMNS)
        flags[5] = False  # favorite words
        flags[7] = False  # added date
        settings.SETTINGS.set("source_columns", flags)
        self.window._apply_source_columns()
        self.assertTrue(self.window.sources.isColumnHidden(5))
        self.assertTrue(self.window.sources.isColumnHidden(7))
        self.assertFalse(self.window.sources.isColumnHidden(NAME_COLUMN))
        flags[5] = True
        settings.SETTINGS.set("source_columns", flags)
        self.window._apply_source_columns()
        self.assertFalse(self.window.sources.isColumnHidden(5))
        # A corrupt stored value falls back to "everything visible".
        with patch.dict(settings.SETTINGS._data, {"source_columns": [True]}):
            self.window._apply_source_columns()
            self.assertFalse(any(self.window.sources.isColumnHidden(index)
                                 for index in range(len(DEFAULT_SOURCE_COLUMNS))))

    def test_hiding_sorted_column_falls_back_to_name(self):
        settings.SETTINGS.set("source_sort", [7, 1])
        flags = list(DEFAULT_SOURCE_COLUMNS)
        flags[7] = False
        settings.SETTINGS.set("source_columns", flags)
        self.window._apply_source_columns()
        self.window._apply_source_sort()
        self.assertEqual(settings.SETTINGS.get("source_sort"), [NAME_COLUMN, 1])
        self.assertEqual(self.window.sort_field_combo.currentData(), NAME_COLUMN)
        self.assertEqual(self.window.sources.horizontalHeader().sortIndicatorSection(),
                         NAME_COLUMN)

    def test_startup_with_hidden_sorted_column_syncs_combos_without_slot_error(self):
        flags = list(DEFAULT_SOURCE_COLUMNS)
        flags[7] = False
        settings.SETTINGS.set("source_columns", flags)
        settings.SETTINGS.set("source_sort", [7, 1], autosave=False)
        stderr = io.StringIO()
        with patch("sys.stderr", stderr):
            window = MainWindow()
        self.addCleanup(window.shutdown)
        self.assertEqual(settings.SETTINGS.get("source_sort"), [NAME_COLUMN, 1])
        self.assertEqual(window.sort_field_combo.currentData(), NAME_COLUMN)
        self.assertEqual(window.sort_order_combo.currentData(), 1)
        self.assertTrue(window.sources.isColumnHidden(7))
        self.assertNotIn("AttributeError", stderr.getvalue())

    def test_toggling_favorite_words_column_in_settings_hides_it(self):
        def toggle():
            dialog = self.app.activeModalWidget()
            self.assertIsInstance(dialog, SettingsDialog)
            check = dialog.source_column_checks[5]
            dialog.stack.setCurrentIndex(dialog.page_index(check))
            QTest.mouseClick(check, Qt.MouseButton.LeftButton,
                             pos=QPoint(5, check.height() // 2))
            QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Save),
                             Qt.MouseButton.LeftButton)
        QTimer.singleShot(0, toggle)
        self.window.settings_action.trigger()
        self.assertFalse(settings.SETTINGS.get("source_columns")[5])
        self.assertTrue(self.window.sources.isColumnHidden(5))
        saved = json.loads(paths.CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertFalse(saved["source_columns"][5])

    def test_article_columns_can_be_hidden_and_restored(self):
        flags = list(DEFAULT_ARTICLE_COLUMNS)
        flags[1] = False
        flags[2] = False
        flags[3] = False
        settings.SETTINGS.set("article_columns", flags)
        self.window._apply_article_columns()
        self.assertTrue(self.window.items.isColumnHidden(1))
        self.assertTrue(self.window.items.isColumnHidden(2))
        self.assertTrue(self.window.items.isColumnHidden(3))
        self.assertFalse(self.window.items.isColumnHidden(TITLE_COLUMN))
        settings.SETTINGS.set("article_columns", list(DEFAULT_ARTICLE_COLUMNS))
        self.window._apply_article_columns()
        self.assertFalse(any(self.window.items.isColumnHidden(index)
                             for index in range(ARTICLE_COLUMN_COUNT)))
        with patch.dict(settings.SETTINGS._data, {"article_columns": [True]}):
            self.window._apply_article_columns()
            self.assertFalse(any(self.window.items.isColumnHidden(index)
                                 for index in range(ARTICLE_COLUMN_COUNT)))

    def test_article_column_visibility_is_applied_on_startup(self):
        settings.SETTINGS.set("article_columns", [True, False, False, True])
        window = self._new_window(show=False)
        self.assertFalse(window.items.isColumnHidden(TITLE_COLUMN))
        self.assertTrue(window.items.isColumnHidden(1))
        self.assertTrue(window.items.isColumnHidden(2))
        self.assertFalse(window.items.isColumnHidden(3))

    def test_hidden_article_columns_preserve_selection_read_state_and_row_painting(self):
        source_id = repo.add_source("rss", "https://example.test/columns", "Column source")
        item_id = insert_new_items(
            source_id, [{"guid": "columns", "title": "Column article",
                         "published": 946684800.0}])[0]["id"]
        self.window._reload_items()
        article = self.window.items.item(0, TITLE_COLUMN)
        self.assertIsNotNone(article)
        settings.SETTINGS.set("article_columns", [True, False, False, False])
        self.window._apply_article_columns()
        self.window.items.setCurrentCell(0, TITLE_COLUMN)
        self.assertEqual(self.window._current_item["id"], item_id)
        self.window._mark_current_read()
        self.assertTrue(repo.get_item(item_id)["is_read"])
        for column in range(ARTICLE_COLUMN_COUNT):
            self.assertFalse(self.window.items.item(0, column).data(ARTICLE_UNREAD_ROLE))
        option = QStyleOptionViewItem()
        option.widget = self.window.items
        option.rect = self.window.items.visualItemRect(article)
        row_rect = ArticleItemDelegate._row_rect(self.window.items, option, None)
        self.assertEqual(row_rect.right() + 1,
                         self.window.items.columnViewportPosition(TITLE_COLUMN)
                         + self.window.items.columnWidth(TITLE_COLUMN))
        settings.SETTINGS.set("article_columns", list(DEFAULT_ARTICLE_COLUMNS))
        self.window._apply_article_columns()
        self.assertEqual(self.window.items.item(0, 2).text(), "Column source")
        self.assertTrue(self.window.items.item(0, 3).text())

    def test_toggling_article_source_column_in_settings_hides_and_restores_it(self):
        def toggle(checked):
            def apply():
                dialog = self.app.activeModalWidget()
                self.assertIsInstance(dialog, SettingsDialog)
                check = dialog.article_column_checks[2]
                dialog.stack.setCurrentIndex(dialog.page_index(check))
                check.setChecked(checked)
                QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Save),
                                 Qt.MouseButton.LeftButton)
            QTimer.singleShot(0, apply)
            self.window.settings_action.trigger()

        toggle(False)
        self.assertFalse(settings.SETTINGS.get("article_columns")[2])
        self.assertTrue(self.window.items.isColumnHidden(2))
        saved = json.loads(paths.CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertFalse(saved["article_columns"][2])
        toggle(True)
        self.assertTrue(settings.SETTINGS.get("article_columns")[2])
        self.assertFalse(self.window.items.isColumnHidden(2))

    def test_network_status_lives_in_the_header(self):
        # The connection status moved from the status bar into the header row.
        header = self.window.header_scroll.widget()
        self.assertIs(self.window.network_label.parentWidget(), header)
        self.assertNotIn(self.window.network_label, self.window.statusBar().children())

    def test_header_counter_stays_next_to_network_status_on_wide_windows(self):
        # The source/article counters must not stretch into the empty middle of
        # the header; they stay right after the network status on the left.
        self.window.resize(1600, 900)
        self.window._set_unread_label(
            3, 1, [{"enabled": True, "last_status": "error"}])
        self.window.header_scroll.widget().layout().activate()
        self.app.processEvents()
        network = self.window.network_label.geometry()
        unread = self.window.unread_label.geometry()
        self.assertLess(unread.left() - network.right(), 80)
        self.assertLess(unread.width(), 200)
        header_width = self.window.header_scroll.widget().width()
        self.assertLess(unread.right(), header_width // 2)

    def test_toggling_tooltips_in_settings_refreshes_scope_buttons_and_items(self):
        source_id = repo.add_source("rss", "https://example.test/tooltips")
        insert_new_items(source_id, [{"guid": "tip", "title": "Tooltip article"}])
        self.window._reload_items()
        article = self.window.items.item(0, 0)
        self.assertIsNotNone(article)
        self.assertTrue(self.window.all_items_button.toolTip())
        self.assertTrue(article.toolTip())

        def toggle(checked):
            def apply():
                dialog = self.app.activeModalWidget()
                self.assertIsInstance(dialog, SettingsDialog)
                check = dialog.show_tooltips_check
                dialog.stack.setCurrentIndex(dialog.page_index(check))
                if check.isChecked() != checked:
                    QTest.mouseClick(check, Qt.MouseButton.LeftButton,
                                     pos=QPoint(5, check.height() // 2))
                QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Save),
                                 Qt.MouseButton.LeftButton)
            return apply

        QTimer.singleShot(0, toggle(False))
        self.window.settings_action.trigger()
        self.assertFalse(settings.SETTINGS.get("show_tooltips"))
        self.assertEqual(self.window.all_items_button.toolTip(), "")
        self.assertEqual(article.toolTip(), "")

        QTimer.singleShot(0, toggle(True))
        self.window.settings_action.trigger()
        self.assertTrue(settings.SETTINGS.get("show_tooltips"))
        self.assertEqual(self.window.all_items_button.toolTip(), tr("nav_all"))
        self.assertTrue(article.toolTip())

    def test_article_filters_share_the_header_row(self):
        row = self.window.findChild(QLayout, "articleControlsRow")
        column = self.window.findChild(QHBoxLayout, "articleFilterColumn")
        separator = self.window.findChild(QFrame, "headerSeparator")
        self.assertIsNotNone(row)
        self.assertIsInstance(column, QHBoxLayout)
        self.assertIsNotNone(separator)
        self.assertEqual(separator.frameShape(), QFrame.Shape.VLine)
        buttons = [column.itemAt(index).widget() for index in range(column.count())
                   if column.itemAt(index).widget() is not None]
        self.assertEqual(buttons, [
            self.window.all_items_button,
            self.window.unread_button,
            self.window.priority_items_button,
            self.window.favorite_items_button,
        ])
        # Filters and actions live on separate rows in a narrow column.
        self.assertIsNotNone(self.window.findChild(QHBoxLayout, "articleFiltersRow"))
        self.assertIsNotNone(self.window.findChild(QHBoxLayout, "articleActionsRow"))
        # The article list itself lives in its own column, not in the controls.
        self.assertIsNot(row, self.window._items_panel.layout().itemAt(1).layout())
        self.assertIsNot(self.window.items_stack.parentWidget(), None)

    def test_article_list_keeps_a_column_between_sources_and_viewer(self):
        # Three-tab layout: sources, one selected source and all articles.
        tabs = self.window.main_tabs
        self.assertEqual(tabs.count(), 3)
        self.assertIs(tabs.widget(0), self.window._sources_panel)
        self.assertIs(tabs.widget(1), self.window._source_articles_tab)
        self.assertIs(tabs.widget(2), self.window._all_articles_tab)
        self.assertEqual(tabs.tabText(0), tr("sources_title"))
        self.assertEqual(tabs.tabText(1), tr("source_articles_title"))
        self.assertEqual(tabs.tabText(2), tr("articles_title"))
        self.assertEqual(tabs.tabText(2), "Все статьи")
        self.assertFalse(tabs.isTabEnabled(1))
        self.assertEqual(tabs.currentIndex(), 2)
        splitter = self.window._articles_splitter
        self.assertIs(splitter.parentWidget(), self.window._all_articles_tab)
        self.assertEqual(splitter.orientation(), Qt.Orientation.Horizontal)
        self.assertEqual(splitter.count(), 2)
        self.assertIs(splitter.widget(0), self.window._items_panel)
        self.assertIs(splitter.widget(1), self.window._viewer_panel)
        sizes = splitter.sizes()
        self.assertGreater(sizes[0], 0)
        self.assertGreater(sizes[1], 0)
        self.assertIs(self.window.items_stack.parentWidget(), self.window._items_panel)
        self.assertEqual(self.window.items_stack.count(), 2)
        self.assertIs(self.window.items_stack.widget(0), self.window.items)
        self.assertIs(self.window.items_stack.widget(1), self.window.empty_items_label)

    def test_source_articles_tab_requires_exactly_one_selected_source(self):
        first = repo.add_source("rss", "https://example.test/first", "First")
        second = repo.add_source("rss", "https://example.test/second", "Second")
        insert_new_items(first, [{"guid": "first", "title": "First article", "published": 2}])
        insert_new_items(second, [{"guid": "second", "title": "Second article", "published": 1}])
        self.window._refresh_sources()
        self.window._reload_items()
        self.app.processEvents()

        tabs = self.window.main_tabs
        self.assertFalse(tabs.isTabEnabled(1))
        self.assertEqual(tabs.tabToolTip(1), tr("source_articles_disabled_hint"))

        def row_for(source_id):
            return next(row for row in range(self.window.sources.rowCount())
                        if self.window.sources.item(row, NAME_COLUMN).data(SOURCE_ROLE)
                        == source_id)

        first_row, second_row = row_for(first), row_for(second)
        self.window.sources.selectRow(first_row)
        self.app.processEvents()
        self.assertTrue(tabs.isTabEnabled(1))
        self.assertIn("First", tabs.tabToolTip(1))
        # Selecting a source filters the general "All articles" tab too.
        self.assertEqual(self.window.items.rowCount(), 1)
        self.assertIn("First article", self.window.items.item(0, 0).text())

        tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(tabs.currentIndex(), 1)
        self.assertIs(self.window._articles_splitter.parentWidget(),
                      self.window._source_articles_tab)
        self.assertEqual(self.window.items.rowCount(), 1)
        self.assertIn("First article", self.window.items.item(0, 0).text())

        tabs.setCurrentIndex(2)
        self.app.processEvents()
        splitter = self.window._articles_splitter
        self.assertIs(splitter.parentWidget(), self.window._all_articles_tab)
        self.assertEqual(self.window.items.rowCount(), 1)
        self.assertIn("First article", self.window.items.item(0, 0).text())

        # A second selected source disables the source tab and returns to all articles.
        tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.window.sources.selectionModel().select(
            self.window.sources.model().index(second_row, 0),
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        self.app.processEvents()
        self.assertFalse(tabs.isTabEnabled(1))
        self.assertEqual(tabs.currentIndex(), 2)
        self.assertEqual(self.window.items.rowCount(), 2)

        self.window.sources.clearSelection()
        self.app.processEvents()
        self.assertFalse(tabs.isTabEnabled(1))
        self.assertEqual(self.window.items.rowCount(), 2)
        self.window.sources.selectRow(second_row)
        self.app.processEvents()
        self.assertTrue(tabs.isTabEnabled(1))
        self.assertIn("Second", tabs.tabToolTip(1))
        self.assertEqual(self.window.items.rowCount(), 1)
        self.assertIn("Second article", self.window.items.item(0, 0).text())
        tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(self.window.items.rowCount(), 1)
        self.assertIn("Second article", self.window.items.item(0, 0).text())

    def test_minimum_layout_keeps_source_name_and_status_readable(self):
        if not QFontDatabase.families():
            self.skipTest("Text layout requires an available font database")
        repo.add_source("rss", "https://example.test/feed", "Пример источника")
        for number in range(30):
            repo.add_source("rss", f"https://example.test/{number}", f"Source {number:02}")
        for language in ("ru", "en"):
            with self.subTest(language=language):
                settings.SETTINGS._data["language"] = language
                with patch.object(MainWindow, "_begin_automatic_updates"):
                    window = self._new_window()
                window.resize(900, 600)
                self.app.processEvents()
                table = window.sources
                self.assertTrue(table.verticalScrollBar().isVisible())
                self.assertFalse(table.horizontalScrollBar().isVisible())
                row = next(row for row in range(table.rowCount())
                           if table.item(row, 1).text() == "Пример источника")
                for column in (1, 3):
                    index = table.model().index(row, column)
                    option = QStyleOptionViewItem()
                    option.rect = table.visualRect(index)
                    table.itemDelegate().initStyleOption(option, index)
                    rect = table.style().subElementRect(
                        QStyle.SubElement.SE_ItemViewItemText, option, table)
                    text = index.data()
                    self.assertEqual(table.fontMetrics().elidedText(
                        text, Qt.TextElideMode.ElideRight, rect.width() - 4), text)
                for column in (2, 3, 4, 5):
                    text = table.horizontalHeaderItem(column).text()
                    self.assertGreaterEqual(table.columnWidth(column),
                                            table.fontMetrics().horizontalAdvance(text) + 4)

    def test_failed_refresh_remains_visible_and_resets_on_success(self):
        server = self._start_server()
        server.release.set()
        server.fail = True
        self._add_source_through_dialog(f"http://127.0.0.1:{server.server_port}/feed")
        QTest.mouseClick(self.window.refresh_all_button, Qt.MouseButton.LeftButton)
        self.assertTrue(wait_until(lambda: self.window._worker is None))
        self.assertEqual(self.window.statusBar().currentMessage(), tr("refresh_errors", n=1))
        self.assertEqual(self.window.sources.item(0, 3).text(), "●")
        self.assertEqual(self.window.sources.item(0, 3).toolTip(),
                         tr("err_http", code="500"))
        self.assertEqual(repo.list_sources()[0]["last_status"], "error")

        server.fail = False
        QTest.mouseClick(self.window.refresh_all_button, Qt.MouseButton.LeftButton)
        self.assertTrue(wait_until(lambda: self.window._worker is None))
        self.assertEqual(self.window.statusBar().currentMessage(), tr("refresh_done"))
        self.assertEqual(repo.list_sources()[0]["last_status"], "ok")

    def test_deleted_current_article_clears_controls_find_and_media(self):
        settings.SETTINGS.set("fetch_full_text", False, autosave=False)
        source_id = repo.add_source("rss", "https://example.test/delete-current")
        item = insert_new_items(source_id, [{
            "guid": "delete", "title": "Deleted article",
            "url": "https://example.test/article",
            "enclosure_url": "https://example.test/episode.mp3",
        }])[0]
        self.window._refresh_sources()
        self.window._reload_items()
        self.window.items.setCurrentCell(0, 0)
        stale_item = self.window.items.currentItem()
        self.assertEqual(self.window._current_item["id"], item["id"])
        self.window._toggle_article_find()
        self.assertTrue(self.window.viewer_find_edit.isVisible())
        repo.delete_sources([source_id])

        with patch.object(self.window, "_close_video_player") as close_video, \
                patch.object(self.window, "_close_audio_player") as close_audio:
            self.window._show_item(stale_item, None)

        close_video.assert_called_once_with()
        close_audio.assert_called_once_with()
        self.assertIsNone(self.window._current_item)
        for button in (self.window.open_button, self.window.copy_link_button,
                       self.window.bookmark_button, self.window.mark_unread_button,
                       self.window.podcast_button):
            self.assertFalse(button.isEnabled())
        for action in (self.window.print_action, self.window.export_article_action,
                       self.window.find_action, self.window.mark_read_action):
            self.assertFalse(action.isEnabled())
        self.assertTrue(self.window.viewer_find_edit.isHidden())
        self.assertEqual(self.window.viewer_find_edit.text(), "")
        self.assertEqual(self.window.viewer.toPlainText(), tr("viewer_placeholder"))

    def test_add_refresh_read_and_delete(self):
        server = self._start_server()
        url = f"http://127.0.0.1:{server.server_port}/feed"
        self._add_source_through_dialog(url)
        self.assertEqual(self.window.sources.rowCount(), 1)
        self.assertEqual(self.window.sources.item(0, 1).toolTip(),
                         repo.list_sources()[0]["name"])
        self.assertEqual(self.window.sources.item(0, 3).text(), "○")
        self.assertEqual(self.window.sources.item(0, 3).toolTip(), tr("status_never"))

        QTest.mouseClick(self.window.refresh_all_button, Qt.MouseButton.LeftButton)
        self.assertTrue(wait_until(server.arrived.is_set))
        self.assertIsNotNone(self.window._worker)
        self.assertTrue(self.window.add_button.isEnabled())
        server.release.set()
        self.assertTrue(wait_until(lambda: self.window._worker is None))
        self.assertEqual(self.window.items.rowCount(), 1)
        source = repo.list_sources()[0]
        self.assertEqual(source["name"], "Local feed")
        self.assertEqual(source["last_status"], "ok")

        item = self.window.items.item(0, 0)
        point = self.window.items.visualItemRect(item).center()
        QTest.mouseClick(self.window.items.viewport(), Qt.MouseButton.LeftButton, pos=point)
        self.assertIn("First article", self.window.viewer.toPlainText())
        self.assertIn("Article body", self.window.viewer.toPlainText())
        self.assertEqual(repo.get_item(item.data(Qt.ItemDataRole.UserRole))["is_read"], 1)
        with patch("app.ui.viewer.QDesktopServices.openUrl") as open_url:
            QTest.mouseClick(self.window.open_button, Qt.MouseButton.LeftButton)
            open_url.assert_called_once()

        QTest.mouseClick(self.window.refresh_all_button, Qt.MouseButton.LeftButton)
        self.assertTrue(wait_until(lambda: self.window._worker is None))
        self.assertEqual(server.requests, [None, '"v1"'])
        self.assertEqual(source_total(source["id"]), 1)

        cell = self.window.sources.item(0, 1)
        QTest.mouseClick(self.window.sources.viewport(), Qt.MouseButton.LeftButton,
                         pos=self.window.sources.visualItemRect(cell).center())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            QTest.mouseClick(self.window.delete_button, Qt.MouseButton.LeftButton)
        self.assertEqual(len(repo.list_sources()), 1)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            QTest.mouseClick(self.window.delete_button, Qt.MouseButton.LeftButton)
        self.assertEqual(repo.list_sources(), [])
        self.assertEqual(self.window.items.rowCount(), 0)

    def test_close_cancels_active_request_without_destroying_worker(self):
        server = self._start_server()
        self._add_source_through_dialog(f"http://127.0.0.1:{server.server_port}/feed")
        QTest.mouseClick(self.window.refresh_all_button, Qt.MouseButton.LeftButton)
        self.assertTrue(wait_until(server.arrived.is_set))
        self.assertFalse(self.window.close())
        self.assertFalse(self.window.isEnabled())
        self.assertTrue(wait_until(lambda: self.window._worker is None))
        self.assertTrue(wait_until(lambda: not self.window.isVisible()))

    def test_load_more_includes_undated_items(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        insert_new_items(source_id, [
            {"guid": str(index), "title": f"Article {index}",
             "published": float(index) if index < 100 else None}
            for index in range(103)
        ])
        self.window._refresh_sources()
        self.window._reload_items()
        self.assertEqual(self.window.items.rowCount(), 100)
        self.assertTrue(self.window.more_button.isVisible())
        QTest.mouseClick(self.window.more_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.items.rowCount(), 103)
        self.assertFalse(self.window.more_button.isVisible())

    def test_load_more_does_not_repeat_group_header_at_page_boundary(self):
        settings.SETTINGS.set("article_group", "source", autosave=False)
        source_id = repo.add_source("rss", "https://example.test/feed", "Source")
        insert_new_items(source_id, [
            {"guid": str(index), "title": f"Article {index}", "published": float(index)}
            for index in range(PAGE_SIZE + 1)
        ])
        self.window._refresh_sources()
        self.window._reload_items()
        self.assertEqual(self.window.items.rowCount(), PAGE_SIZE + 1)
        QTest.mouseClick(self.window.more_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.items.rowCount(), PAGE_SIZE + 2)
        headers = [self.window.items.item(row, 0) for row in range(self.window.items.rowCount())
                   if self.window.items.item(row, 0).data(ARTICLE_GROUP_ROLE)]
        self.assertEqual(len(headers), 1)

    def test_pending_avatar_uses_loaded_favicon_as_source_icon(self):
        source_id = repo.add_source(
            "youtube", "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22)
        window = self.window
        window._refresh_sources()
        favicon = QIcon(window.style().standardIcon(QStyle.StandardPixmap.SP_DriveHDIcon))
        window._source_icons[window._favicon_urls[source_id]] = favicon
        window._refresh_sources()
        self.assertEqual(window._source_icon_key(source_id), window._favicon_urls[source_id])
        self.assertEqual(window.sources.item(0, 0).icon().cacheKey(), favicon.cacheKey())

    # -- Source context menu: enable/disable, hide, folders (TZ 4.5-4.7) ----

    def test_sources_table_has_context_menu_policy(self):
        self.assertEqual(self.window.sources.contextMenuPolicy(),
                         Qt.ContextMenuPolicy.CustomContextMenu)

    def test_context_menu_builds_for_empty_and_selected_rows(self):
        repo.add_source("rss", "https://example.test/feed")
        repo.add_folder("Games")
        self.window._refresh_sources()
        texts = [action.text() for action in self.window._build_sources_context_menu().actions()]
        self.assertIn(tr("ctx_add_source"), texts)
        self.assertIn(tr("ctx_show_hidden"), texts)
        self.assertNotIn(tr("ctx_rename"), texts)
        folder_menu = next(action.menu() for action in self.window._build_sources_context_menu().actions()
                           if action.menu())
        self.assertIn(tr("ctx_add_folder"), [a.text() for a in folder_menu.actions()])
        self.window.sources.selectRow(0)
        actions = self.window._build_sources_context_menu().actions()
        texts = [action.text() for action in actions]
        self.assertIn(tr("ctx_refresh"), texts)
        self.assertIn(tr("ctx_disable"), texts)
        self.assertIn(tr("ctx_rename"), texts)
        self.assertIn(tr("ctx_copy_link"), texts)
        self.assertIn(tr("ctx_mark_all_read"), texts)
        self.assertIn(tr("ctx_hide"), texts)
        self.assertIn(tr("ctx_hide_kind", kind=tr("source_type_rss")), texts)
        self.assertIn(tr("ctx_diagnostics"), texts)
        self.assertIn(tr("ctx_delete"), texts)
        self.assertIn(tr("nav_folders"), [action.text() for action in actions if action.menu()])

    def test_context_menu_refresh_is_disabled_while_busy(self):
        repo.add_source("rss", "https://example.test/feed")
        self.window._refresh_sources()
        self.window.sources.selectRow(0)
        menu = self.window._build_sources_context_menu()
        refresh = next(action for action in menu.actions() if action.text() == tr("ctx_refresh"))
        self.assertTrue(refresh.isEnabled())
        menu.deleteLater()

        for name, value in (("_worker", Mock()), ("_maintenance", True), ("_quitting", True)):
            with self.subTest(busy=name), patch.object(self.window, name, value):
                menu = self.window._build_sources_context_menu()
                refresh = next(action for action in menu.actions()
                               if action.text() == tr("ctx_refresh"))
                self.assertFalse(refresh.isEnabled())
                menu.deleteLater()

    def test_context_menu_disable_stops_checks_and_restores(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        self.window._refresh_sources()
        self.window.sources.selectRow(0)
        self.window._set_selected_enabled(False)
        self.assertEqual(repo.get_source(source_id)["enabled"], 0)
        self.assertEqual(self.window.sources.item(0, 3).text(), "○")
        self.assertEqual(self.window.sources.item(0, 3).toolTip(), tr("status_disabled"))
        self.assertEqual(repo.due_sources(), [])
        self.window._set_selected_enabled(True)
        self.assertEqual(repo.get_source(source_id)["enabled"], 1)
        self.assertEqual(len(repo.due_sources()), 1)

    def test_context_menu_hide_and_show_hidden_roundtrip(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        insert_new_items(source_id, [{"guid": "1", "title": "Koala"}])
        self.window._refresh_sources()
        self.assertEqual(self.window.sources.rowCount(), 1)
        self.window.sources.selectRow(0)
        self.window._hide_selected()
        self.assertEqual(repo.get_source(source_id)["hidden"], 1)
        self.assertEqual(self.window.sources.rowCount(), 0)
        # Hidden articles stay in the database (TZ 4.7): list_items always
        # excludes hidden sources, so count directly.
        self.assertEqual(source_total(source_id), 1)
        self.window._set_show_hidden(True)
        self.assertEqual(self.window.sources.rowCount(), 1)
        self.assertEqual(self.window.sources.item(0, 3).text(), "○")
        self.assertEqual(self.window.sources.item(0, 3).toolTip(), tr("status_hidden"))
        self.window.sources.selectRow(0)
        self.window._unhide_selected()
        self.assertEqual(repo.get_source(source_id)["hidden"], 0)
        self.window._set_show_hidden(False)
        self.assertEqual(self.window.sources.rowCount(), 1)

    def test_context_menu_hide_kind_hides_same_type_only(self):
        youtube_feed = "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "U" * 22
        first_youtube = repo.add_source("rss", youtube_feed)
        second_youtube = repo.add_source("rss", youtube_feed.replace("U" * 22, "V" * 22))
        plain_rss = repo.add_source("rss", "https://example.test/feed")
        self.window._refresh_sources()
        self.window.sources.selectRow(
            next(row for row in range(self.window.sources.rowCount())
                 if self.window.sources.item(row, 1).data(SOURCE_ROLE) == first_youtube))
        self.window._hide_selected_kind()
        self.assertEqual(repo.get_source(first_youtube)["hidden"], 1)
        self.assertEqual(repo.get_source(second_youtube)["hidden"], 1)
        self.assertEqual(repo.get_source(plain_rss)["hidden"], 0)

    def test_name_dialog_rejects_empty_and_whitespace_names(self):
        dialog = _NameDialog("Rename", "Name", parent=self.window)
        self.addCleanup(dialog.close)
        self.assertFalse(dialog.ok_button.isEnabled())
        for text in ("", "   ", "\t "):
            with self.subTest(text=text):
                dialog.input.setText(text)
                self.assertFalse(dialog.ok_button.isEnabled())
                dialog.accept()
                self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        dialog.input.setText("  Koala  ")
        self.assertTrue(dialog.ok_button.isEnabled())
        self.assertEqual(dialog.value(), "Koala")
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_context_menu_rename_source_updates_table_as_plain_text(self):
        source_id = repo.add_source("rss", "https://example.test/feed", "Old name")
        self.window._refresh_sources()
        self.window.sources.selectRow(0)
        with patch("app.ui.main_window._NameDialog") as dialog_type:
            dialog = dialog_type.return_value
            dialog.exec.return_value = QDialog.DialogCode.Accepted
            dialog.value.return_value = "<b>Renamed</b>"
            self.window._rename_selected()
        self.assertEqual(repo.get_source(source_id)["name"], "<b>Renamed</b>")
        self.assertEqual(self.window.sources.item(0, 1).text(), "<b>Renamed</b>")

    def test_context_menu_copy_link_and_open_browser(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        self.window._refresh_sources()
        self.window.sources.selectRow(0)
        with patch("app.ui.main_window.QGuiApplication.clipboard") as clipboard:
            self.window._copy_selected_link()
            clipboard.return_value.setText.assert_called_once_with("https://example.test/feed")
        with patch("app.ui.viewer.QDesktopServices.openUrl") as open_url:
            self.window._open_selected_in_browser()
            open_url.assert_called_once()
            self.assertEqual(open_url.call_args.args[0].toString(), "https://example.test/feed")

    def test_context_menu_mark_all_read_updates_counters(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        first, second = insert_new_items(source_id, [
            {"guid": "1", "title": "One"}, {"guid": "2", "title": "Two"}])
        self.window._refresh_sources()
        self.assertIn("(2)", self.window.sources.item(0, 2).text())
        self.window.sources.selectRow(0)
        self.window._mark_selected_read()
        self.assertEqual(repo.get_item(first["id"])["is_read"], 1)
        self.assertEqual(repo.get_item(second["id"])["is_read"], 1)
        self.assertEqual(self.window.sources.item(0, 2).text(), "2")

    def test_folder_create_move_filter_and_detach(self):
        source_id = repo.add_source("rss", "https://example.test/feed")
        insert_new_items(source_id, [{"guid": "1", "title": "Koala"}])
        self.window._refresh_sources()
        self.window.sources.selectRow(0)
        with patch("app.ui.main_window._NameDialog") as dialog_type:
            dialog = dialog_type.return_value
            dialog.exec.return_value = QDialog.DialogCode.Accepted
            dialog.value.return_value = "Games"
            self.window._create_folder()
        folders = repo.list_folders()
        self.assertEqual([folder["name"] for folder in folders], ["Games"])
        folder_id = folders[0]["id"]
        self.assertEqual(self.window.source_folder_combo.count(), 3)
        self.window._move_selected_to_folder(folder_id)
        self.assertEqual(repo.get_source(source_id)["folder_id"], folder_id)
        # The folder filter narrows the table and the article feed
        self.window.source_folder_combo.setCurrentIndex(
            self.window.source_folder_combo.findData(folder_id))
        self.assertEqual(self.window._source_folder_filter, folder_id)
        self.assertEqual(self.window.sources.rowCount(), 1)
        self.window.source_folder_combo.setCurrentIndex(
            self.window.source_folder_combo.findData("none"))
        self.assertEqual(self.window.sources.rowCount(), 0)
        self.window.source_folder_combo.setCurrentIndex(0)
        self.window.sources.selectRow(0)
        self.window._detach_selected_from_folder()
        self.assertIsNone(repo.get_source(source_id)["folder_id"])

    def test_delete_folder_keep_and_with_sources(self):
        folder_id = repo.add_folder("Games")
        inside = repo.add_source("rss", "https://example.test/inside", folder_id=folder_id)
        insert_new_items(inside, [{"guid": "1", "title": "Koala"}])
        outside = repo.add_source("rss", "https://example.test/outside")
        self.window._refresh_sources()
        # TZ 4.6: keep sources, drop only the folder
        self.window.sources.selectRow(0)
        with patch("app.ui.main_window._FolderDeleteDialog") as dialog_type:
            dialog = dialog_type.return_value
            dialog.exec.return_value = QDialog.DialogCode.Accepted
            dialog.choice = False
            self.window._delete_folder()
        self.assertEqual(repo.list_folders(), [])
        self.assertIsNone(repo.get_source(inside)["folder_id"])
        self.assertEqual(len(repo.list_items(source_id=inside)), 1)
        # TZ 4.6: drop the folder with all its sources and items
        other = repo.add_folder("Remove all")
        doomed = repo.add_source("rss", "https://example.test/doomed", folder_id=other)
        insert_new_items(doomed, [{"guid": "2", "title": "More"}])
        self.window._refresh_sources()
        self.window.sources.selectRow(
            next(row for row in range(self.window.sources.rowCount())
                 if self.window.sources.item(row, 1).data(SOURCE_ROLE) == doomed))
        with patch("app.ui.main_window._FolderDeleteDialog") as dialog_type:
            dialog = dialog_type.return_value
            dialog.exec.return_value = QDialog.DialogCode.Accepted
            dialog.choice = True
            self.window._delete_folder()
        self.assertIsNone(repo.get_source(doomed))
        self.assertEqual(repo.list_items(source_id=doomed), [])
        self.assertIsNotNone(repo.get_source(outside))


    def test_status_dot_keeps_color_on_current_source(self):
        source_id = repo.add_source("rss", "https://example.test/ok", "OK source")
        repo.update_source(source_id, last_status="ok")
        self.window._refresh_sources()
        self.window.main_tabs.setCurrentIndex(0)  # show the sources tab
        row = next(row for row in range(self.window.sources.rowCount())
                   if self.window.sources.item(row, NAME_COLUMN).data(SOURCE_ROLE) == source_id)
        self.window.sources.selectRow(row)
        self.app.processEvents()
        image = self.window.sources.viewport().grab().toImage()
        target = QColor(status_colors("", "", str(settings.SETTINGS.get("theme", "light")))[0])
        found = any(
            abs(image.pixelColor(x, y).red() - target.red()) <= 32
            and abs(image.pixelColor(x, y).green() - target.green()) <= 32
            and abs(image.pixelColor(x, y).blue() - target.blue()) <= 32
            for y in range(image.height()) for x in range(image.width()))
        self.assertTrue(found, "green status dot must stay green on the current source")

    def test_first_error_source_button_cycles_through_error_sources(self):
        ok_a = repo.add_source("rss", "https://example.test/oka", "A ok")
        err_b = repo.add_source("rss", "https://example.test/errb", "B err")
        err_c = repo.add_source("rss", "https://example.test/errc", "C err")
        ok_d = repo.add_source("rss", "https://example.test/okd", "D ok")
        repo.update_source(ok_a, last_status="ok")
        repo.update_source(err_b, last_status="error", last_error="HTTP 500")
        repo.update_source(err_c, last_status="error", last_error="boom")
        repo.update_source(ok_d, last_status="ok")
        window = self.window
        window.main_tabs.setCurrentIndex(0)
        window._refresh_sources()
        self.app.processEvents()
        window.sources.sortItems(NAME_COLUMN, Qt.SortOrder.AscendingOrder)
        self.app.processEvents()
        button = window.first_error_source_button
        self.assertTrue(button.text().strip(), "button must have a label")
        self.assertTrue(button.isEnabled())
        self.assertEqual(len(window._error_source_rows()), 2)
        window.sources.setCurrentCell(-1, 0)
        button.click(); self.app.processEvents()
        self.assertEqual(window.sources.item(window.sources.currentRow(), NAME_COLUMN).text(), "B err")
        button.click(); self.app.processEvents()
        self.assertEqual(window.sources.item(window.sources.currentRow(), NAME_COLUMN).text(), "C err")
        # A selection outside the error list starts again from the first error.
        row_d = next(row for row in range(window.sources.rowCount())
                     if window.sources.item(row, NAME_COLUMN).text() == "D ok")
        window.sources.setCurrentCell(row_d, NAME_COLUMN)
        button.click(); self.app.processEvents()
        self.assertEqual(window.sources.item(window.sources.currentRow(), NAME_COLUMN).text(), "B err")
        button.click(); self.app.processEvents()
        self.assertEqual(window.sources.item(window.sources.currentRow(), NAME_COLUMN).text(), "C err")
        button.click(); self.app.processEvents()  # wrap around to first error
        self.assertEqual(window.sources.item(window.sources.currentRow(), NAME_COLUMN).text(), "B err")

    def test_no_button_without_label(self):
        from PySide6.QtWidgets import QPushButton, QToolButton
        repo.add_source("rss", "https://example.test/labeled", "Labeled")
        self.window._refresh_sources()
        self.app.processEvents()
        buttons = (self.window.findChildren(QPushButton) + self.window.findChildren(QToolButton))
        from app.ui.qt_localization import _is_qt_internal_button
        unlabeled = [button.objectName() or type(button).__name__
                     for button in buttons
                     if not button.text().strip() and not _is_qt_internal_button(button)]
        self.assertEqual(unlabeled, [])

    def test_newest_item_button_jumps_to_freshest_entry_in_current_source(self):
        source_id = repo.add_source("rss", "https://example.test/newest", "Newest source")
        other_id = repo.add_source("rss", "https://example.test/other", "Other source")
        inserted = insert_new_items(source_id, [
            {"guid": "old", "title": "Old", "published": 1_000.0},
            {"guid": "new", "title": "New", "published": 3_000.0},
            {"guid": "mid", "title": "Mid", "published": 2_000.0},
        ])
        newest_id = next(item["id"] for item in inserted if item["guid"] == "new")
        insert_new_items(other_id, [{"guid": "other", "title": "Other", "published": 9_999.0}])
        self.window._refresh_sources()
        self.window._reload_items()
        self.window.sources.selectRow(next(
            row for row in range(self.window.sources.rowCount())
            if self.window.sources.item(row, NAME_COLUMN).data(SOURCE_ROLE) == source_id))
        self.app.processEvents()
        button = self.window.newest_item_button
        self.assertTrue(button.text().strip(), "newest button must have a label")
        button.click()
        self.app.processEvents()
        self.assertIsNotNone(self.window._current_item)
        self.assertEqual(self.window._current_item["id"], newest_id)
        self.assertEqual(self.window._current_item["source_id"], source_id)


class ShortDateTests(unittest.TestCase):
    def test_short_date_keeps_two_digit_year(self):
        language = settings.SETTINGS.get("language", "ru")
        settings.SETTINGS.set("language", "ru", autosave=False)
        try:
            stamp = datetime(2026, 11, 21, 12, 34).timestamp()
            self.assertEqual(_short_date(stamp), "21.11.26")
        finally:
            settings.SETTINGS.set("language", language, autosave=False)

    def test_yesterday_group_uses_dst_safe_calendar_date_arithmetic(self):
        # Convert "now" to a calendar date once; the previous local day is not
        # necessarily 86,400 seconds long across a DST boundary.
        now = datetime(2026, 3, 9, 23, 30).timestamp()
        with patch("app.ui.main_window.time.time", return_value=now), \
                patch("app.ui.main_window.date") as date_type:
            date_type.fromtimestamp.return_value = date(2026, 3, 9)
            label = MainWindow._article_group_label(None, ("date", "2026-03-08"), "date")
        self.assertEqual(label, tr("group_yesterday"))
        date_type.fromtimestamp.assert_called_once_with(now)



if __name__ == "__main__":
    unittest.main()

