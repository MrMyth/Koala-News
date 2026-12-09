import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QItemSelectionModel, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QMessageBox, QStyle, QStyleOptionViewItem,
)

from app.core import paths

with tempfile.TemporaryDirectory() as import_directory:
    with patch.object(paths, "SETTINGS_DIR", Path(import_directory)), \
         patch.object(paths, "CONFIG_PATH", Path(import_directory) / "config.json"):
        from app.core.i18n import EN, RU, tr
        from app.ui.dialogs.favorite_words import FavoriteWordsDialog


SOURCES = [
    {"id": 1, "name": "News", "url": "https://one.example/feed", "hidden": False},
    {"id": 2, "name": "News", "url": "https://two.example/feed", "hidden": True},
    {"id": 3, "name": "", "url": "https://three.example/feed", "hidden": False},
]


class FavoriteWordsDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.settings_patch = patch("app.core.i18n.SETTINGS")
        self.settings = self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        self.settings.get.return_value = "ru"
        self.connect_patch = patch("sqlite3.connect", side_effect=AssertionError("database access"))
        self.connect = self.connect_patch.start()
        self.addCleanup(self.connect_patch.stop)
        self.network_patch = patch("socket.create_connection", side_effect=AssertionError("network access"))
        self.network = self.network_patch.start()
        self.addCleanup(self.network_patch.stop)

    def show_dialog(self, words, sources):
        dialog = FavoriteWordsDialog(words, sources)
        self.addCleanup(dialog.close)
        dialog.show()
        self.app.processEvents()
        return dialog

    def open_editor(self, dialog, button, callback):
        errors = []

        def interact():
            editor = QApplication.activeModalWidget()
            try:
                self.assertIsNotNone(editor)
                self.assertEqual(editor.objectName(), "favoriteWordEditor")
                callback(editor)
            except BaseException as error:
                errors.append(error)
                if editor is not None:
                    editor.reject()

        QTimer.singleShot(0, interact)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        if errors:
            raise errors[0]

    def click_standard(self, dialog, button):
        QTest.mouseClick(dialog.buttons.button(button), Qt.MouseButton.LeftButton)

    def source_item(self, editor, source_id):
        for index in range(editor.sources_list.count()):
            item = editor.sources_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == source_id:
                return item
        self.fail(f"Missing source {source_id}")

    def test_localized_add_preserves_options_and_hidden_sources(self):
        for language, expected_title in (("ru", "Любимые слова и фразы"),
                                         ("en", "Favorite words and phrases")):
            with self.subTest(language=language):
                self.settings.get.return_value = language
                words = []
                sources = deepcopy(SOURCES)
                before_sources = deepcopy(sources)
                dialog = self.show_dialog(words, sources)
                self.assertEqual(dialog.objectName(), "favoriteWordsDialog")
                self.assertEqual(dialog.windowTitle(), expected_title)
                self.assertEqual(dialog.table.objectName(), "favoriteWordsTable")
                self.assertEqual(dialog.add_button.text(), tr("fav_add"))
                self.assertEqual(dialog.edit_button.text(), tr("fav_edit"))
                self.assertEqual(dialog.delete_button.text(), tr("fav_remove"))
                self.assertFalse(dialog.edit_button.isEnabled())
                self.assertFalse(dialog.delete_button.isEnabled())

                def add(editor):
                    self.assertEqual(editor.windowTitle(), tr("fav_entry_add_title"))
                    self.assertEqual(editor.word_input.objectName(), "favoriteWordInput")
                    self.assertEqual(editor.scope_combo.objectName(), "favoriteWordScopeComboBox")
                    self.assertEqual(editor.sources_list.objectName(), "favoriteWordSourcesList")
                    self.assertEqual(editor.case_check.text(), tr("fav_case"))
                    self.assertEqual(editor.whole_check.text(), tr("fav_whole"))
                    self.assertEqual(editor.sources_list.count(), 3)
                    self.assertIn("https://two.example/feed", self.source_item(editor, 2).text())
                    self.assertEqual(self.source_item(editor, 3).text(), "https://three.example/feed")
                    self.assertFalse(editor.sources_list.isEnabled())
                    editor.word_input.setText("  Deep Space  ")
                    editor.scope_combo.setCurrentIndex(editor.scope_combo.findData("selected"))
                    self.assertTrue(editor.sources_list.isEnabled())
                    self.source_item(editor, 2).setCheckState(Qt.CheckState.Checked)
                    self.source_item(editor, 3).setCheckState(Qt.CheckState.Checked)
                    editor.scope_combo.setCurrentIndex(editor.scope_combo.findData("all"))
                    self.assertFalse(editor.sources_list.isEnabled())
                    editor.scope_combo.setCurrentIndex(editor.scope_combo.findData("selected"))
                    self.assertEqual(self.source_item(editor, 2).checkState(), Qt.CheckState.Checked)
                    editor.case_check.setChecked(True)
                    editor.whole_check.setChecked(True)
                    self.click_standard(editor, QDialogButtonBox.StandardButton.Save)
                    self.assertEqual(editor.result(), QDialog.DialogCode.Accepted)

                self.open_editor(dialog, dialog.add_button, add)
                expected = [{"word": "Deep Space", "scope": "selected", "case_sensitive": True,
                             "whole_word": True, "source_ids": [2, 3]}]
                self.assertEqual(dialog.values(), expected)
                self.assertIn("https://two.example/feed", dialog.table.item(0, 1).text())
                self.assertTrue(dialog.edit_button.isEnabled())
                self.assertTrue(dialog.delete_button.isEnabled())
                returned = dialog.values()
                returned[0]["source_ids"].append(9)
                returned[0]["word"] = "changed"
                self.assertEqual(dialog.values(), expected)
                self.click_standard(dialog, QDialogButtonBox.StandardButton.Save)
                self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
                self.assertEqual(words, [])
                self.assertEqual(sources, before_sources)
                self.settings.save.assert_not_called()
                self.settings.apply_changes.assert_not_called()
                self.connect.assert_not_called()
                self.network.assert_not_called()
                dialog.close()

    def test_edit_cancel_then_save_existing_and_unavailable_sources(self):
        for language in ("ru", "en"):
            with self.subTest(language=language):
                self.settings.get.return_value = language
                words = [{"id": 40, "word": "  galaxies  ", "scope": "selected",
                          "case_sensitive": 0, "whole_word": 1, "source_ids": [2, 99]}]
                original = deepcopy(words)
                dialog = self.show_dialog(words, SOURCES)
                dialog.table.selectRow(0)
                self.assertIn(tr("fav_missing_source", id=99), dialog.table.item(0, 1).text())
                initial = [{"word": "galaxies", "scope": "selected", "case_sensitive": False,
                            "whole_word": True, "source_ids": [2, 99]}]

                def cancel(editor):
                    self.assertEqual(editor.windowTitle(), tr("fav_entry_edit_title"))
                    self.assertEqual(self.source_item(editor, 2).checkState(), Qt.CheckState.Checked)
                    self.assertEqual(self.source_item(editor, 99).text(),
                                     tr("fav_missing_source", id=99))
                    self.assertEqual(self.source_item(editor, 99).checkState(), Qt.CheckState.Checked)
                    editor.word_input.setText("discarded")
                    self.source_item(editor, 2).setCheckState(Qt.CheckState.Unchecked)
                    self.click_standard(editor, QDialogButtonBox.StandardButton.Cancel)
                    self.assertEqual(editor.result(), QDialog.DialogCode.Rejected)

                self.open_editor(dialog, dialog.edit_button, cancel)
                self.assertEqual(dialog.values(), initial)

                def edit(editor):
                    editor.word_input.setText("  black holes  ")
                    self.source_item(editor, 1).setCheckState(Qt.CheckState.Checked)
                    self.source_item(editor, 2).setCheckState(Qt.CheckState.Unchecked)
                    self.source_item(editor, 99).setCheckState(Qt.CheckState.Unchecked)
                    editor.case_check.setChecked(True)
                    editor.whole_check.setChecked(False)
                    self.click_standard(editor, QDialogButtonBox.StandardButton.Save)

                self.open_editor(dialog, dialog.edit_button, edit)
                expected = [{"word": "black holes", "scope": "selected", "case_sensitive": True,
                             "whole_word": False, "source_ids": [1]}]
                self.assertEqual(dialog.values(), expected)
                self.assertEqual(dialog.table.item(0, 0).text(), "black holes")
                self.click_standard(dialog, QDialogButtonBox.StandardButton.Save)
                self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
                self.assertEqual(words, original)
                dialog.close()

    def test_delete_multiple_then_cancel_outer_dialog(self):
        for language in ("ru", "en"):
            with self.subTest(language=language):
                self.settings.get.return_value = language
                words = [{"word": text, "scope": "all", "case_sensitive": False,
                          "whole_word": False, "source_ids": []}
                         for text in ("first", "second", "third")]
                original = deepcopy(words)
                sources = deepcopy(SOURCES)
                original_sources = deepcopy(sources)
                dialog = self.show_dialog(words, sources)
                words[1]["word"] = "outside change"
                sources[0]["name"] = "outside change"
                self.assertEqual(dialog.values(), original)
                selection = dialog.table.selectionModel()
                for row in (0, 2):
                    selection.select(dialog.table.model().index(row, 0),
                                     QItemSelectionModel.SelectionFlag.Select |
                                     QItemSelectionModel.SelectionFlag.Rows)
                self.assertFalse(dialog.edit_button.isEnabled())
                self.assertTrue(dialog.delete_button.isEnabled())
                QTest.mouseClick(dialog.delete_button, Qt.MouseButton.LeftButton)
                self.assertEqual([word["word"] for word in dialog.values()], ["second"])

                def add(editor):
                    editor.word_input.setText("new word")
                    self.click_standard(editor, QDialogButtonBox.StandardButton.Save)

                self.open_editor(dialog, dialog.add_button, add)
                self.click_standard(dialog, QDialogButtonBox.StandardButton.Cancel)
                self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
                self.assertEqual(words[0], original[0])
                self.assertEqual(words[1]["word"], "outside change")
                self.assertEqual(words[2], original[2])
                self.assertEqual(sources[1:], original_sources[1:])
                self.settings.save.assert_not_called()
                self.settings.apply_changes.assert_not_called()
                self.connect.assert_not_called()
                self.network.assert_not_called()
                dialog.close()

    def test_validation_and_empty_sources_in_both_languages(self):
        for language in ("ru", "en"):
            with self.subTest(language=language):
                self.settings.get.return_value = language
                dialog = self.show_dialog([], [])
                with patch.object(QMessageBox, "warning") as warning:
                    def add(editor):
                        self.assertTrue(editor.no_sources_label.isVisible())
                        self.assertEqual(editor.no_sources_label.text(), tr("fav_no_sources"))
                        editor.word_input.setText("   ")
                        self.click_standard(editor, QDialogButtonBox.StandardButton.Save)
                        self.assertNotEqual(editor.result(), QDialog.DialogCode.Accepted)
                        warning.assert_called_with(editor, tr("warning_title"), tr("fav_empty_word"))
                        editor.word_input.setText("  valid phrase  ")
                        editor.scope_combo.setCurrentIndex(editor.scope_combo.findData("selected"))
                        self.click_standard(editor, QDialogButtonBox.StandardButton.Save)
                        self.assertNotEqual(editor.result(), QDialog.DialogCode.Accepted)
                        warning.assert_called_with(editor, tr("warning_title"), tr("fav_empty_sources"))
                        self.assertEqual(warning.call_count, 2)
                        editor.scope_combo.setCurrentIndex(editor.scope_combo.findData("all"))
                        self.click_standard(editor, QDialogButtonBox.StandardButton.Save)
                        self.assertEqual(editor.result(), QDialog.DialogCode.Accepted)

                    self.open_editor(dialog, dialog.add_button, add)
                self.assertEqual(dialog.values(), [{"word": "valid phrase", "scope": "all",
                                                    "case_sensitive": False, "whole_word": False,
                                                    "source_ids": []}])
                self.click_standard(dialog, QDialogButtonBox.StandardButton.Save)
                self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
                dialog.close()

    def test_source_checkbox_and_all_scope_preserve_selection(self):
        for language in ("ru", "en"):
            with self.subTest(language=language):
                self.settings.get.return_value = language
                dialog = self.show_dialog([], SOURCES)
                with patch.object(QMessageBox, "warning") as warning:
                    def add(editor):
                        editor.word_input.setText("word")
                        editor.scope_combo.setCurrentIndex(editor.scope_combo.findData("selected"))
                        self.click_standard(editor, QDialogButtonBox.StandardButton.Save)
                        warning.assert_called_once_with(editor, tr("warning_title"),
                                                        tr("fav_empty_sources"))
                        item = self.source_item(editor, 2)
                        source_list = editor.sources_list
                        index = source_list.indexFromItem(item)
                        option = QStyleOptionViewItem()
                        option.rect = source_list.visualItemRect(item)
                        source_list.itemDelegate().initStyleOption(option, index)
                        indicator = source_list.style().subElementRect(
                            QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, source_list)
                        QTest.mouseClick(source_list.viewport(), Qt.MouseButton.LeftButton,
                                         pos=indicator.center())
                        self.assertEqual(item.checkState(), Qt.CheckState.Checked)
                        editor.scope_combo.setCurrentIndex(editor.scope_combo.findData("all"))
                        self.click_standard(editor, QDialogButtonBox.StandardButton.Save)

                    self.open_editor(dialog, dialog.add_button, add)
                self.assertEqual(dialog.values(), [{"word": "word", "scope": "all",
                                                    "case_sensitive": False, "whole_word": False,
                                                    "source_ids": [2]}])
                self.assertEqual(dialog.table.item(0, 1).text(), tr("fav_scope_all"))
                self.assertIn("https://two.example/feed", dialog.table.item(0, 1).toolTip())
                dialog.close()

    def test_unavailable_source_alone_does_not_satisfy_selection(self):
        for language in ("ru", "en"):
            with self.subTest(language=language):
                self.settings.get.return_value = language
                words = [{"word": "word", "scope": "selected", "source_ids": [99]}]
                dialog = self.show_dialog(words, [])
                with patch.object(QMessageBox, "warning") as warning:
                    self.click_standard(dialog, QDialogButtonBox.StandardButton.Save)
                    warning.assert_called_with(dialog, tr("warning_title"), tr("fav_missing_selected"))
                    self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)

                    def edit(editor):
                        missing = self.source_item(editor, 99)
                        self.assertEqual(missing.text(), tr("fav_missing_source", id=99))
                        self.assertEqual(missing.checkState(), Qt.CheckState.Checked)
                        self.click_standard(editor, QDialogButtonBox.StandardButton.Save)
                        warning.assert_called_with(editor, tr("warning_title"), tr("fav_missing_selected"))
                        self.assertNotEqual(editor.result(), QDialog.DialogCode.Accepted)
                        missing.setCheckState(Qt.CheckState.Unchecked)
                        editor.scope_combo.setCurrentIndex(editor.scope_combo.findData("all"))
                        self.click_standard(editor, QDialogButtonBox.StandardButton.Save)

                    self.open_editor(dialog, dialog.edit_button, edit)
                self.click_standard(dialog, QDialogButtonBox.StandardButton.Save)
                self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
                self.assertEqual(dialog.values()[0]["source_ids"], [])
                self.assertEqual(words[0]["scope"], "selected")
                dialog.close()

    def test_invalid_existing_entries_cannot_be_saved(self):
        for language in ("ru", "en"):
            for bad_word, error_key in (
                ({"word": "  ", "scope": "all", "source_ids": []}, "fav_empty_word"),
                ({"word": "word", "scope": "selected", "source_ids": []}, "fav_empty_sources"),
                ({"word": "word", "scope": "wrong", "source_ids": []}, "fav_invalid_scope"),
            ):
                with self.subTest(language=language, error=error_key):
                    self.settings.get.return_value = language
                    dialog = self.show_dialog([bad_word], [])
                    with patch.object(QMessageBox, "warning") as warning:
                        self.click_standard(dialog, QDialogButtonBox.StandardButton.Save)
                        self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)
                        warning.assert_called_once_with(dialog, tr("warning_title"), tr(error_key))
                    QTest.mouseClick(dialog.delete_button, Qt.MouseButton.LeftButton)
                    self.click_standard(dialog, QDialogButtonBox.StandardButton.Save)
                    self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
                    self.assertEqual(dialog.values(), [])
                    dialog.close()

    def test_translation_keys_exist_in_both_languages(self):
        keys = ("fav_edit", "fav_entry_add_title", "fav_entry_edit_title", "fav_word_column",
                "fav_sources_column", "fav_sources_label", "fav_no_sources", "fav_missing_source",
                "fav_empty_word", "fav_invalid_scope", "fav_empty_sources")
        for key in keys:
            self.assertIn(key, RU)
            self.assertIn(key, EN)
            self.assertTrue(RU[key])
            self.assertTrue(EN[key])


if __name__ == "__main__":
    unittest.main()
