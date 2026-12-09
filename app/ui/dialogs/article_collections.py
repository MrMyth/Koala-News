from __future__ import annotations

import time
from collections import OrderedDict
from datetime import datetime, time as day_time

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.core.i18n import tr
from app.database import repo
from app.parsers.platforms import PLATFORMS, detect_platform
from app.ui.article_delegate import (
    ARTICLE_GROUP_ROLE, ARTICLE_SOURCE_ROLE, ARTICLE_TITLE_ROLE, ARTICLE_UNREAD_ROLE,
    ArticleItemDelegate,
)
from app.ui.tooltips import set_tooltip
from app.ui.viewer import format_date

ARTICLE_ID_ROLE = Qt.ItemDataRole.UserRole + 20
SEARCH_RESULT_LIMIT = 200


def _source_type(source: dict) -> str:
    kind = source.get("kind") or "rss"
    return detect_platform(source.get("url") or "") if kind == "rss" else kind


def _prepare_table(table: QTableWidget) -> None:
    table.setObjectName("articleCollectionTable")
    table.setColumnCount(4)
    table.setHorizontalHeaderLabels([tr("articles_column_title"), tr("col_type"),
                                     tr("articles_column_source"), tr("articles_column_date")])
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.verticalHeader().setVisible(False)
    table.setItemDelegate(ArticleItemDelegate(table))
    table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)


def _add_article_row(table: QTableWidget, entry: dict) -> int:
    title = str(entry.get("title") or tr("untitled"))
    kind = _source_type({"kind": entry.get("source_kind"), "url": entry.get("source_url")})
    type_text = tr(PLATFORMS.get(kind, PLATFORMS["rss"]).i18n_key)
    source_text = str(entry.get("source_name") or "")
    date_text = format_date(entry.get("published"))
    row = table.rowCount()
    table.setRowCount(row + 1)
    for column, text in enumerate((title, type_text, source_text, date_text)):
        item = QTableWidgetItem(text)
        item.setData(ARTICLE_ID_ROLE, int(entry["id"]))
        item.setData(ARTICLE_TITLE_ROLE, title)
        item.setData(ARTICLE_SOURCE_ROLE, source_text)
        item.setData(ARTICLE_UNREAD_ROLE, not bool(entry.get("is_read")))
        table.setItem(row, column, item)
        set_tooltip(item, text)
    return row


def _selected_article_id(table: QTableWidget) -> int | None:
    item = table.currentItem()
    item_id = item.data(ARTICLE_ID_ROLE) if item is not None else None
    return int(item_id) if item_id is not None else None


class _CheckableDateEdit(QWidget):
    def __init__(self, value: QDate) -> None:
        super().__init__()
        self.check_box = QCheckBox(self)
        self.edit = QDateEdit(value, self)
        self.edit.setCalendarPopup(True)
        self.edit.setObjectName("dateEditor")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.check_box)
        layout.addWidget(self.edit, 1)
        self.check_box.toggled.connect(self.edit.setEnabled)
        self.setChecked(False)

    def isChecked(self) -> bool:
        return self.check_box.isChecked()

    def setChecked(self, checked: bool) -> None:
        self.check_box.setChecked(checked)
        self.edit.setEnabled(checked)

    def date(self) -> QDate:
        return self.edit.date()

    def setDate(self, value: QDate) -> None:
        self.edit.setDate(value)


class SavedSearchDialog(QDialog):
    article_open_requested = Signal(int)

    def __init__(self, sources: list[dict], tags: list[dict], parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("savedSearchDialog")
        self.setWindowTitle(tr("article_search_title"))
        self.setModal(False)
        self.resize(920, 620)
        self._sources = list(sources)
        layout = QVBoxLayout(self)
        filters = QFormLayout()
        self.query_edit = QLineEdit(self)
        self.query_edit.setObjectName("articleSearchQuery")
        self.query_edit.setPlaceholderText(tr("article_search_placeholder"))
        self.query_edit.returnPressed.connect(self._search)
        filters.addRow(tr("article_search_query"), self.query_edit)
        self.source_combo = QComboBox(self)
        self.source_combo.setObjectName("articleSearchSource")
        self.source_combo.addItem(tr("all_sources"), None)
        for source in self._sources:
            self.source_combo.addItem(str(source["name"] or source["url"]), int(source["id"]))
        filters.addRow(tr("articles_column_source"), self.source_combo)
        self.type_combo = QComboBox(self)
        self.type_combo.setObjectName("articleSearchType")
        self.type_combo.addItem(tr("article_search_all_types"), None)
        for kind, platform in PLATFORMS.items():
            self.type_combo.addItem(tr(platform.i18n_key), kind)
        filters.addRow(tr("col_type"), self.type_combo)
        self.tag_combo = QComboBox(self)
        self.tag_combo.setObjectName("articleSearchTag")
        self.tag_combo.addItem(tr("article_search_all_tags"), None)
        for tag in tags:
            self.tag_combo.addItem(str(tag["name"]), int(tag["id"]))
        filters.addRow(tr("tag_name_label"), self.tag_combo)
        self.date_from_edit = self._date_edit(QDate.currentDate().addMonths(-1))
        self.date_from_edit.setObjectName("articleSearchDateFrom")
        self.date_to_edit = self._date_edit(QDate.currentDate())
        self.date_to_edit.setObjectName("articleSearchDateTo")
        filters.addRow(tr("article_search_date_from"), self.date_from_edit)
        filters.addRow(tr("article_search_date_to"), self.date_to_edit)
        layout.addLayout(filters)

        actions = QHBoxLayout()
        self.search_button = QPushButton(tr("article_search_button"), self)
        self.search_button.setObjectName("articleSearchButton")
        self.search_button.clicked.connect(self._search)
        self.open_button = QPushButton(tr("btn_open"), self)
        self.open_button.setObjectName("articleSearchOpenButton")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self._open_selected)
        actions.addWidget(self.search_button)
        actions.addWidget(self.open_button)
        actions.addStretch()
        self.results_label = QLabel(self)
        self.results_label.setObjectName("articleSearchResultsLabel")
        actions.addWidget(self.results_label)
        layout.addLayout(actions)

        self.table = QTableWidget(self)
        _prepare_table(self.table)
        self.table.itemSelectionChanged.connect(
            lambda: self.open_button.setEnabled(_selected_article_id(self.table) is not None))
        self.table.itemDoubleClicked.connect(lambda *_: self._open_selected())
        layout.addWidget(self.table, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.setObjectName("articleSearchButtons")
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(tr("btn_close"))
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.query_edit.setFocus()
        self._search()

    @staticmethod
    def _date_edit(value: QDate) -> _CheckableDateEdit:
        return _CheckableDateEdit(value)

    @staticmethod
    def _day_start(value: QDate) -> float:
        return datetime.combine(value.toPython(), day_time.min).timestamp()

    def _search(self) -> None:
        source_id = self.source_combo.currentData()
        source_ids = None
        if source_id is not None:
            source_ids = [int(source_id)]
        kind = self.type_combo.currentData()
        if kind is not None:
            matching = [int(source["id"]) for source in self._sources
                        if _source_type(source) == kind]
            source_ids = matching if source_ids is None else [
                source_id for source_id in source_ids if source_id in matching]
        after = self._day_start(self.date_from_edit.date()) if self.date_from_edit.isChecked() else None
        before = None
        if self.date_to_edit.isChecked():
            before = self._day_start(self.date_to_edit.date().addDays(1))
        if after is not None and before is not None and after >= before:
            self.results_label.setText(tr("article_search_invalid_period"))
            self.table.setRowCount(0)
            self.open_button.setEnabled(False)
            return
        entries = repo.list_items(
            search=self.query_edit.text(), source_ids=source_ids,
            tag_id=self.tag_combo.currentData(), published_after=after,
            published_before=before, limit=SEARCH_RESULT_LIMIT, include_full_text=True)
        self.table.setRowCount(0)
        for entry in entries:
            _add_article_row(self.table, entry)
        key = "article_search_results_limited" if len(entries) == SEARCH_RESULT_LIMIT else "article_search_results"
        self.results_label.setText(tr(key, n=len(entries)))
        self.open_button.setEnabled(False)

    def _open_selected(self) -> None:
        item_id = _selected_article_id(self.table)
        if item_id is not None:
            self.article_open_requested.emit(item_id)

    def mark_article_read(self, item_id: int) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is None or item.data(ARTICLE_ID_ROLE) != item_id:
                continue
            for column in range(self.table.columnCount()):
                cell = self.table.item(row, column)
                if cell is not None:
                    cell.setData(ARTICLE_UNREAD_ROLE, False)
            break


class DigestDialog(QDialog):
    article_open_requested = Signal(int)
    refresh_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("dailyDigestDialog")
        self.setWindowTitle(tr("daily_digest_title"))
        self.setModal(False)
        self.resize(920, 620)
        layout = QVBoxLayout(self)
        self.summary_label = QLabel(self)
        self.summary_label.setObjectName("dailyDigestSummary")
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)
        actions = QHBoxLayout()
        self.refresh_button = QPushButton(tr("daily_digest_refresh"), self)
        self.refresh_button.setObjectName("dailyDigestRefreshButton")
        self.refresh_button.clicked.connect(self.refresh_requested)
        self.open_button = QPushButton(tr("btn_open"), self)
        self.open_button.setObjectName("dailyDigestOpenButton")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self._open_selected)
        actions.addWidget(self.refresh_button)
        actions.addWidget(self.open_button)
        actions.addStretch()
        self.generated_label = QLabel(self)
        self.generated_label.setObjectName("dailyDigestGenerated")
        actions.addWidget(self.generated_label)
        layout.addLayout(actions)
        self.table = QTableWidget(self)
        _prepare_table(self.table)
        self.table.itemSelectionChanged.connect(
            lambda: self.open_button.setEnabled(_selected_article_id(self.table) is not None))
        self.table.itemDoubleClicked.connect(lambda *_: self._open_selected())
        layout.addWidget(self.table, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.setObjectName("dailyDigestButtons")
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(tr("btn_close"))
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.generate()

    def generate(self) -> None:
        entries = repo.unread_digest()
        grouped: OrderedDict[int, list[dict]] = OrderedDict()
        for entry in entries:
            grouped.setdefault(int(entry["source_id"]), []).append(entry)
        self.table.clearSpans()
        self.table.setRowCount(0)
        for source_entries in grouped.values():
            source_name = str(source_entries[0].get("source_name") or "")
            header = QTableWidgetItem(tr("daily_digest_group", name=source_name,
                                         n=len(source_entries)))
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            header.setData(ARTICLE_GROUP_ROLE, True)
            row = self.table.rowCount()
            self.table.setRowCount(row + 1)
            self.table.setItem(row, 0, header)
            self.table.setSpan(row, 0, 1, 4)
            for entry in source_entries:
                _add_article_row(self.table, entry)
        self.summary_label.setText(tr("daily_digest_summary", articles=len(entries),
                                      sources=len(grouped)))
        self.generated_label.setText(tr("daily_digest_generated", time=time.strftime("%H:%M")))
        self.open_button.setEnabled(False)

    def _open_selected(self) -> None:
        item_id = _selected_article_id(self.table)
        if item_id is not None:
            self.article_open_requested.emit(item_id)
