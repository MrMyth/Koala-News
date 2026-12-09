from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from app.core.i18n import tr
from app.ui.tooltips import set_tooltip


def _copy_word(word: dict) -> dict:
    return {
        "word": word.get("word", "").strip(),
        "scope": word.get("scope", "all"),
        "case_sensitive": bool(word.get("case_sensitive", False)),
        "whole_word": bool(word.get("whole_word", False)),
        "source_ids": list(dict.fromkeys(int(source_id) for source_id in
                                         (word.get("source_ids") or []))),
    }


def _source_text(source: dict) -> str:
    name = (source.get("name") or "").strip()
    url = (source.get("url") or "").strip()
    if name and url and name != url:
        return f"{name} — {url}"
    return name or url or str(source["id"])


def _validation_key(word: dict, available_ids: set[int]) -> str | None:
    if not word["word"].strip():
        return "fav_empty_word"
    if word["scope"] not in ("all", "selected"):
        return "fav_invalid_scope"
    if set(word["source_ids"]) - available_ids:
        return "fav_missing_selected"
    if word["scope"] == "selected" and not available_ids.intersection(word["source_ids"]):
        return "fav_empty_sources"
    return None


class _FavoriteWordEditor(QDialog):
    def __init__(self, word: dict | None, sources: list[dict], parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("favoriteWordEditor")
        self.setWindowTitle(tr("fav_entry_edit_title" if word is not None
                               else "fav_entry_add_title"))
        self.resize(520, 420)
        current = _copy_word(word or {})

        self.word_input = QLineEdit(current["word"], self)
        self.word_input.setObjectName("favoriteWordInput")
        self.scope_combo = QComboBox(self)
        self.scope_combo.setObjectName("favoriteWordScopeComboBox")
        self.scope_combo.addItem(tr("fav_scope_all"), "all")
        self.scope_combo.addItem(tr("fav_scope_selected"), "selected")
        index = self.scope_combo.findData(current["scope"])
        self.scope_combo.setCurrentIndex(index if index >= 0 else 0)

        self.sources_list = QListWidget(self)
        self.sources_list.setObjectName("favoriteWordSourcesList")
        self.sources_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        selected = set(current["source_ids"])
        known = set()
        for source in sources:
            source_id = int(source["id"])
            if source_id in known:
                continue
            known.add(source_id)
            self._add_source_item(_source_text(source), source_id, source_id in selected)
        self._available_ids = known
        for source_id in current["source_ids"]:
            if source_id not in known:
                self._add_source_item(tr("fav_missing_source", id=source_id), source_id, True)

        self.sources_label = QLabel(tr("fav_sources_label"), self)
        self.sources_label.setObjectName("favoriteWordSourcesLabel")
        self.sources_label.setBuddy(self.sources_list)
        self.no_sources_label = QLabel(tr("fav_no_sources"), self)
        self.no_sources_label.setObjectName("favoriteWordNoSourcesLabel")
        self.no_sources_label.setVisible(not sources)
        self.no_sources_label.setWordWrap(True)

        self.case_check = QCheckBox(tr("fav_case"), self)
        self.case_check.setObjectName("favoriteWordCaseCheckBox")
        self.case_check.setChecked(current["case_sensitive"])
        self.whole_check = QCheckBox(tr("fav_whole"), self)
        self.whole_check.setObjectName("favoriteWordWholeCheckBox")
        self.whole_check.setChecked(current["whole_word"])

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        self.buttons.setObjectName("favoriteWordEditorButtons")
        save = self.buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setObjectName("favoriteWordEditorSaveButton")
        save.setText(tr("btn_save"))
        cancel = self.buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel.setObjectName("favoriteWordEditorCancelButton")
        cancel.setText(tr("btn_cancel"))
        self.buttons.accepted.connect(self._accept_if_valid)
        self.buttons.rejected.connect(self.reject)
        self.scope_combo.currentIndexChanged.connect(self._update_scope)

        form = QFormLayout()
        form.addRow(tr("fav_word_label"), self.word_input)
        form.addRow(tr("fav_scope"), self.scope_combo)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.sources_label)
        layout.addWidget(self.no_sources_label)
        layout.addWidget(self.sources_list)
        layout.addWidget(self.case_check)
        layout.addWidget(self.whole_check)
        layout.addWidget(self.buttons)
        self._update_scope()
        self.word_input.setFocus()

    def _add_source_item(self, text: str, source_id: int, checked: bool) -> None:
        item = QListWidgetItem(text, self.sources_list)
        item.setData(Qt.ItemDataRole.UserRole, source_id)
        set_tooltip(item, tr("source_id_tooltip", id=source_id))
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def _update_scope(self) -> None:
        self.sources_list.setEnabled(self.scope_combo.currentData() == "selected")

    def values(self) -> dict:
        return {
            "word": self.word_input.text().strip(),
            "scope": self.scope_combo.currentData(),
            "case_sensitive": self.case_check.isChecked(),
            "whole_word": self.whole_check.isChecked(),
            "source_ids": [
                int(item.data(Qt.ItemDataRole.UserRole))
                for index in range(self.sources_list.count())
                if (item := self.sources_list.item(index)).checkState() == Qt.CheckState.Checked
            ],
        }

    def _accept_if_valid(self) -> None:
        error = _validation_key(self.values(), self._available_ids)
        if error:
            QMessageBox.warning(self, tr("warning_title"), tr(error))
            if error == "fav_empty_word":
                self.word_input.setFocus()
            else:
                self.sources_list.setFocus()
            return
        self.accept()


class FavoriteWordsDialog(QDialog):
    def __init__(self, words: list[dict], sources: list[dict], parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("favoriteWordsDialog")
        self.setWindowTitle(tr("fav_words_title"))
        self.resize(760, 440)
        self._words = [_copy_word(word) for word in words]
        self._sources = deepcopy(sources)
        self._source_names = {int(source["id"]): _source_text(source)
                              for source in self._sources}

        hint = QLabel(tr("fav_words_hint"), self)
        hint.setObjectName("favoriteWordsHint")
        hint.setWordWrap(True)
        self.table = QTableWidget(0, 4, self)
        self.table.setObjectName("favoriteWordsTable")
        self.table.setHorizontalHeaderLabels([
            tr("fav_word_column"), tr("fav_sources_column"), tr("fav_case"), tr("fav_whole"),
        ])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._update_actions)
        self.table.cellDoubleClicked.connect(self._edit_word)

        self.add_button = QPushButton(tr("fav_add"), self)
        self.add_button.setObjectName("favoriteWordsAddButton")
        self.add_button.clicked.connect(self._add_word)
        self.edit_button = QPushButton(tr("fav_edit"), self)
        self.edit_button.setObjectName("favoriteWordsEditButton")
        self.edit_button.clicked.connect(self._edit_word)
        self.delete_button = QPushButton(tr("fav_remove"), self)
        self.delete_button.setObjectName("favoriteWordsDeleteButton")
        self.delete_button.clicked.connect(self._delete_words)
        actions = QHBoxLayout()
        actions.addWidget(self.add_button)
        actions.addWidget(self.edit_button)
        actions.addWidget(self.delete_button)
        actions.addStretch()

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        self.buttons.setObjectName("favoriteWordsButtons")
        save = self.buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setObjectName("favoriteWordsSaveButton")
        save.setText(tr("btn_save"))
        cancel = self.buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel.setObjectName("favoriteWordsCancelButton")
        cancel.setText(tr("btn_cancel"))
        self.buttons.accepted.connect(self._accept_if_valid)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(hint)
        layout.addWidget(self.table)
        layout.addLayout(actions)
        layout.addWidget(self.buttons)
        for row in range(len(self._words)):
            self.table.insertRow(row)
            self._update_row(row)
        self._update_actions()

    def _selected_rows(self) -> list[int]:
        return sorted(index.row() for index in self.table.selectionModel().selectedRows())

    def _update_actions(self) -> None:
        count = len(self._selected_rows())
        self.edit_button.setEnabled(count == 1)
        self.delete_button.setEnabled(count > 0)

    def _update_row(self, row: int) -> None:
        word = self._words[row]
        names = [self._source_names.get(source_id) or tr("fav_missing_source", id=source_id)
                 for source_id in word["source_ids"]]
        scope = tr("fav_scope_all") if word["scope"] == "all" else ", ".join(names)
        for column, text in enumerate((word["word"], scope,
                                       tr("btn_yes" if word["case_sensitive"] else "btn_no"),
                                       tr("btn_yes" if word["whole_word"] else "btn_no"))):
            item = QTableWidgetItem(text)
            set_tooltip(item, "\n".join(names) if column == 1 and names else text)
            self.table.setItem(row, column, item)

    def _add_word(self) -> None:
        editor = _FavoriteWordEditor(None, self._sources, self)
        if editor.exec() == QDialog.DialogCode.Accepted:
            self._words.append(editor.values())
            row = len(self._words) - 1
            self.table.insertRow(row)
            self._update_row(row)
            self.table.selectRow(row)

    def _edit_word(self, *_args) -> None:
        rows = self._selected_rows()
        if len(rows) != 1:
            return
        row = rows[0]
        editor = _FavoriteWordEditor(self._words[row], self._sources, self)
        if editor.exec() == QDialog.DialogCode.Accepted:
            self._words[row] = editor.values()
            self._update_row(row)

    def _delete_words(self) -> None:
        for row in reversed(self._selected_rows()):
            del self._words[row]
            self.table.removeRow(row)
        self._update_actions()

    def _accept_if_valid(self) -> None:
        available_ids = set(self._source_names)
        for row, word in enumerate(self._words):
            error = _validation_key(word, available_ids)
            if error:
                self.table.selectRow(row)
                QMessageBox.warning(self, tr("warning_title"), tr(error))
                return
        self.accept()

    def values(self) -> list[dict]:
        return deepcopy(self._words)
