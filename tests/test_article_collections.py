import os
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from app.core import paths, settings
from app.core.i18n import tr
from app.database import repo
from app.database.db import Database
from app.ui.article_delegate import (
    ARTICLE_GROUP_ROLE, ARTICLE_SOURCE_ROLE, ARTICLE_TITLE_ROLE, ARTICLE_UNREAD_ROLE,
)
from app.ui.dialogs.article_collections import ARTICLE_ID_ROLE, DigestDialog, SavedSearchDialog
from tests import insert_new_items


class ArticleCollectionDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        database = Database(directory / "test.db")
        self.addCleanup(database.close)
        for patcher in (
            patch.object(paths, "DATA_DIR", directory),
            patch.object(settings.SETTINGS, "_data", deepcopy(settings.DEFAULTS)),
            patch.object(settings.SETTINGS, "_config_snapshot", None),
            patch.object(repo, "DB", database),
            patch("app.database.db.info"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.rss_source = repo.add_source(
            "rss", "https://example.test/feed", "RSS source")
        self.youtube_source = repo.add_source(
            "rss", "https://www.youtube.com/feeds/videos.xml?channel_id=UC" + "a" * 22,
            "YouTube source")
        self.alpha = insert_new_items(self.rss_source, [{
            "guid": "alpha", "title": "Alpha", "published": datetime(2026, 10, 15, 12).timestamp(),
            "summary": "Overview", "full_text": "Hidden body phrase",
        }])[0]
        self.gamma = insert_new_items(self.rss_source, [{
            "guid": "gamma", "title": "Gamma", "published": datetime(2026, 9, 1, 12).timestamp(),
            "summary": "Match term",
        }])[0]
        self.beta = insert_new_items(self.youtube_source, [{
            "guid": "beta", "title": "Beta", "published": datetime(2026, 11, 1, 12).timestamp(),
            "url": "https://example.test/shared-story", "summary": "Match term",
        }])[0]
        self.tag_id = database.write(lambda conn: int(conn.execute(
            "INSERT INTO tags(name) VALUES('Research')").lastrowid))
        repo.set_item_tags(self.alpha["id"], [self.tag_id])

    def dialog(self, dialog_type, *args):
        dialog = dialog_type(*args)
        self.addCleanup(dialog.close)
        return dialog

    def test_search_always_includes_full_text_and_combines_filters(self):
        settings.SETTINGS._data["search_full_text"] = False
        dialog = self.dialog(
            SavedSearchDialog, repo.list_sources(include_hidden=False), repo.list_tags())
        self.assertFalse(dialog.date_from_edit.edit.isEnabled())
        dialog.date_from_edit.setChecked(True)
        self.assertTrue(dialog.date_from_edit.edit.isEnabled())
        dialog.date_from_edit.setChecked(False)
        dialog.query_edit.setText("hidden body")
        dialog._search()
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog.table.item(0, 0).data(ARTICLE_ID_ROLE), self.alpha["id"])
        self.assertEqual(dialog.table.item(0, 0).data(ARTICLE_TITLE_ROLE), "Alpha")
        self.assertEqual(dialog.table.item(0, 2).data(ARTICLE_SOURCE_ROLE), "RSS source")

        dialog.query_edit.setText("match term")
        dialog._search()
        self.assertEqual(
            [dialog.table.item(row, 0).data(ARTICLE_ID_ROLE)
             for row in range(dialog.table.rowCount())],
            [self.beta["id"], self.gamma["id"]])

        dialog.date_from_edit.setDate(QDate(2026, 10, 1))
        dialog.date_from_edit.setChecked(True)
        dialog.date_to_edit.setDate(QDate(2026, 11, 30))
        dialog.date_to_edit.setChecked(True)
        dialog._search()
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog.table.item(0, 0).data(ARTICLE_ID_ROLE), self.beta["id"])

        dialog.type_combo.setCurrentIndex(dialog.type_combo.findData("youtube"))
        dialog._search()
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog.table.item(0, 1).text(), tr("source_type_youtube"))
        dialog.source_combo.setCurrentIndex(dialog.source_combo.findData(self.rss_source))
        dialog._search()
        self.assertEqual(dialog.table.rowCount(), 0)

        dialog.type_combo.setCurrentIndex(0)
        dialog.source_combo.setCurrentIndex(0)
        dialog.query_edit.setText("hidden body")
        dialog.tag_combo.setCurrentIndex(dialog.tag_combo.findData(self.tag_id))
        dialog._search()
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog.table.item(0, 0).data(ARTICLE_ID_ROLE), self.alpha["id"])

    def test_search_rejects_inverted_dates_and_emits_selected_article(self):
        dialog = self.dialog(
            SavedSearchDialog, repo.list_sources(include_hidden=False), repo.list_tags())
        dialog.query_edit.setText("Alpha")
        dialog._search()
        dialog.table.setCurrentCell(0, 0)
        self.assertTrue(dialog.open_button.isEnabled())
        dialog.date_from_edit.setDate(QDate(2026, 11, 2))
        dialog.date_from_edit.setChecked(True)
        dialog.date_to_edit.setDate(QDate(2026, 11, 1))
        dialog.date_to_edit.setChecked(True)
        dialog._search()
        self.assertEqual(dialog.table.rowCount(), 0)
        self.assertEqual(dialog.results_label.text(), tr("article_search_invalid_period"))
        self.assertFalse(dialog.open_button.isEnabled())

        dialog.date_from_edit.setChecked(False)
        dialog.date_to_edit.setChecked(False)
        dialog.query_edit.setText("Alpha")
        dialog._search()
        dialog.table.setCurrentCell(0, 0)
        opened = []
        dialog.article_open_requested.connect(opened.append)
        dialog._open_selected()
        self.assertEqual(opened, [self.alpha["id"]])
        dialog.mark_article_read(self.alpha["id"])
        for column in range(dialog.table.columnCount()):
            self.assertFalse(dialog.table.item(0, column).data(ARTICLE_UNREAD_ROLE))

    def test_digest_groups_sources_deduplicates_and_refreshes(self):
        insert_new_items(self.rss_source, [{
            "guid": "duplicate", "title": "Beta", "published": datetime(2026, 10, 20, 12).timestamp(),
            "url": "https://example.test/shared-story?utm_source=duplicate",
        }])
        read = insert_new_items(self.rss_source, [{
            "guid": "read", "title": "Read", "published": datetime(2026, 12, 1, 12).timestamp(),
        }])[0]
        repo.mark_items_read([read["id"]])
        dialog = self.dialog(DigestDialog)
        self.assertEqual(dialog.table.rowCount(), 5)
        self.assertTrue(dialog.table.item(0, 0).data(ARTICLE_GROUP_ROLE))
        self.assertEqual(dialog.table.item(1, 0).data(ARTICLE_ID_ROLE), self.beta["id"])
        self.assertTrue(dialog.table.item(2, 0).data(ARTICLE_GROUP_ROLE))
        self.assertEqual(
            [dialog.table.item(row, 0).data(ARTICLE_ID_ROLE) for row in (3, 4)],
            [self.alpha["id"], self.gamma["id"]])
        self.assertEqual(dialog.summary_label.text(), tr(
            "daily_digest_summary", articles=3, sources=2))

        opened = []
        dialog.article_open_requested.connect(opened.append)
        dialog.table.setCurrentItem(dialog.table.item(0, 0))
        dialog._open_selected()
        self.assertEqual(opened, [])
        dialog.table.setCurrentCell(1, 0)
        dialog._open_selected()
        self.assertEqual(opened, [self.beta["id"]])

        repo.mark_items_read([self.alpha["id"]])
        dialog.generate()
        self.assertEqual(dialog.table.rowCount(), 4)
        self.assertEqual(dialog.summary_label.text(), tr(
            "daily_digest_summary", articles=2, sources=2))
        self.assertEqual(
            [dialog.table.item(row, 0).data(ARTICLE_ID_ROLE)
             for row in range(dialog.table.rowCount())
             if not dialog.table.item(row, 0).data(ARTICLE_GROUP_ROLE)],
            [self.beta["id"], self.gamma["id"]])

    def test_empty_digest_has_no_article_rows(self):
        repo.mark_items_read([self.alpha["id"], self.gamma["id"], self.beta["id"]])
        dialog = self.dialog(DigestDialog)
        self.assertEqual(dialog.table.rowCount(), 0)
        self.assertEqual(dialog.summary_label.text(), tr(
            "daily_digest_summary", articles=0, sources=0))
        self.assertFalse(dialog.open_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
