from __future__ import annotations

import re
from copy import deepcopy

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QColorDialog, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from app.core.i18n import tr
from app.ui.color_button import ColorPreviewButton
from app.ui.theme import DEFAULT_ACCENT
from app.ui.tooltips import set_tooltip


def _normalize(tag: dict) -> dict:
    return {
        "id": int(tag.get("id") or 0),
        "name": str(tag.get("name") or "").strip(),
        "color": str(tag.get("color") or "").strip(),
    }


class _TagEditor(QDialog):
    def __init__(self, tag: dict | None, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("tagEditor")
        self.setWindowTitle(tr("tags_edit" if tag is not None else "tags_add"))
        self.resize(360, 140)
        current = _normalize(tag or {})
        self.tag_id = current["id"]
        form = QFormLayout(self)
        self.name_edit = QLineEdit(current["name"], self)
        self.name_edit.setObjectName("tagNameEdit")
        form.addRow(tr("tag_name_label"), self.name_edit)
        self.color_edit = QLineEdit(current["color"], self)
        self.color_edit.setObjectName("tagColorEdit")
        self.color_button = ColorPreviewButton(tr("palette_custom_title"), self)
        self.color_button.setObjectName("tagColorButton")
        self.color_button.setAccessibleName(tr("palette_custom_title"))
        set_tooltip(self.color_button, tr("palette_custom_title"))
        self.color_button.clicked.connect(self._pick_color)
        color_row = QHBoxLayout()
        color_row.addWidget(self.color_edit)
        color_row.addWidget(self.color_button)
        form.addRow(tr("tag_color_label"), color_row)
        self.color_edit.textChanged.connect(self._update_color_button)
        self._update_color_button()
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self)
        self.buttons.setObjectName("tagEditorButtons")
        self.buttons.accepted.connect(self._accept_if_valid)
        self.buttons.rejected.connect(self.reject)
        form.addRow(self.buttons)

    def _update_color_button(self) -> None:
        color = self.color_edit.text().strip()
        valid = bool(re.fullmatch(r"#[0-9a-fA-F]{6}", color))
        self.color_button.setColorName(color if valid else "")

    def _pick_color(self) -> None:
        current = self.color_edit.text().strip()
        color = QColorDialog.getColor(
            QColor(current) if re.fullmatch(r"#[0-9a-fA-F]{6}", current) else QColor(DEFAULT_ACCENT),
            self, tr("tag_color_label"))
        if color.isValid():
            self.color_edit.setText(color.name().lower())

    def _accept_if_valid(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, tr("warning_title"), tr("tag_empty_name"))
            return
        color = self.color_edit.text().strip()
        if color and re.fullmatch(r"#[0-9a-fA-F]{6}", color) is None:
            QMessageBox.warning(self, tr("warning_title"), tr("tag_invalid_color"))
            return
        self.accept()

    def values(self) -> dict:
        return _normalize({
            "id": self.tag_id,
            "name": self.name_edit.text(),
            "color": self.color_edit.text(),
        })


class TagsDialog(QDialog):
    def __init__(self, tags: list[dict], parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("tagsDialog")
        self.setWindowTitle(tr("tags_title"))
        self.resize(480, 360)
        self._tags = [_normalize(tag) for tag in tags]
        hint = QLabel(tr("tags_hint"), self)
        hint.setObjectName("tagsHint")
        hint.setWordWrap(True)
        self.table = QTableWidget(0, 2, self)
        self.table.setObjectName("tagsTable")
        self.table.setHorizontalHeaderLabels([tr("tag_name_label"), tr("tag_color_label")])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update_actions)
        self.table.cellDoubleClicked.connect(self._edit_tag)

        self.add_button = QPushButton(tr("tag_add"), self)
        self.add_button.setObjectName("tagsAddButton")
        self.add_button.clicked.connect(self._add_tag)
        self.edit_button = QPushButton(tr("tag_edit"), self)
        self.edit_button.setObjectName("tagsEditButton")
        self.edit_button.clicked.connect(self._edit_tag)
        self.delete_button = QPushButton(tr("tag_remove"), self)
        self.delete_button.setObjectName("tagsDeleteButton")
        self.delete_button.clicked.connect(self._delete_tags)
        actions = QHBoxLayout()
        actions.addWidget(self.add_button)
        actions.addWidget(self.edit_button)
        actions.addWidget(self.delete_button)
        actions.addStretch()

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self)
        self.buttons.setObjectName("tagsButtons")
        self.buttons.accepted.connect(self._accept_if_valid)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(hint)
        layout.addWidget(self.table)
        layout.addLayout(actions)
        layout.addWidget(self.buttons)
        for row in range(len(self._tags)):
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
        tag = self._tags[row]
        for column, text in enumerate((tag["name"], tag["color"])):
            item = QTableWidgetItem(text)
            if column == 1 and re.fullmatch(r"#[0-9a-fA-F]{6}", tag["color"]):
                item.setForeground(QColor(tag["color"]))
            set_tooltip(item, text)
            self.table.setItem(row, column, item)

    def _add_tag(self) -> None:
        editor = _TagEditor(None, self)
        if editor.exec() == QDialog.DialogCode.Accepted:
            self._tags.append(editor.values())
            row = len(self._tags) - 1
            self.table.insertRow(row)
            self._update_row(row)
            self.table.selectRow(row)

    def _edit_tag(self, *_args) -> None:
        rows = self._selected_rows()
        if len(rows) != 1:
            return
        row = rows[0]
        editor = _TagEditor(self._tags[row], self)
        if editor.exec() == QDialog.DialogCode.Accepted:
            self._tags[row] = editor.values()
            self._update_row(row)

    def _delete_tags(self) -> None:
        for row in reversed(self._selected_rows()):
            del self._tags[row]
            self.table.removeRow(row)
        self._update_actions()

    def _accept_if_valid(self) -> None:
        names = [tag["name"] for tag in self._tags]
        if any(not name for name in names) or len(set(names)) != len(names):
            QMessageBox.warning(self, tr("warning_title"), tr("tag_duplicate_name"))
            return
        if any(tag["color"] and re.fullmatch(r"#[0-9a-fA-F]{6}", tag["color"]) is None
               for tag in self._tags):
            QMessageBox.warning(self, tr("warning_title"), tr("tag_invalid_color"))
            return
        self.accept()

    def values(self) -> list[dict]:
        return deepcopy(self._tags)


class TagAssignDialog(QDialog):
    def __init__(self, tags: list[dict], selected_ids: list[int], parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("tagAssignDialog")
        self.setWindowTitle(tr("tag_assign"))
        self.resize(320, 320)
        self.tags_list = QListWidget(self)
        self.tags_list.setObjectName("tagAssignList")
        for tag in tags:
            item = QListWidgetItem(str(tag["name"]), self.tags_list)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setData(Qt.ItemDataRole.UserRole, int(tag["id"]))
            item.setCheckState(Qt.CheckState.Checked
                               if int(tag["id"]) in selected_ids else Qt.CheckState.Unchecked)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self)
        self.buttons.setObjectName("tagAssignButtons")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tags_list)
        layout.addWidget(self.buttons)

    def values(self) -> list[int]:
        return [int(self.tags_list.item(row).data(Qt.ItemDataRole.UserRole))
                for row in range(self.tags_list.count())
                if self.tags_list.item(row).checkState() == Qt.CheckState.Checked]
