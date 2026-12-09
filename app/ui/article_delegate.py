from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableWidget

from app.core.settings import SETTINGS
from app.core.typography import resolve_font_styles
from app.ui.theme import DEFAULT_ACCENT, selection_colors
from app.ui.typography import font_for_role

ARTICLE_UNREAD_ROLE = Qt.ItemDataRole.UserRole + 10
ARTICLE_TITLE_ROLE = Qt.ItemDataRole.UserRole + 11
ARTICLE_GROUP_ROLE = Qt.ItemDataRole.UserRole + 12
ARTICLE_SOURCE_ROLE = Qt.ItemDataRole.UserRole + 13


class ArticleItemDelegate(QStyledItemDelegate):
    def _styles(self) -> dict:
        return resolve_font_styles(SETTINGS.get("fonts", {}))

    def _selection_colors(self) -> tuple[str, str]:
        return selection_colors(
            str(SETTINGS.get("theme", "light")),
            str(SETTINGS.get("accent", DEFAULT_ACCENT)),
            str(SETTINGS.get("article_selection_color", "") or ""),
        )

    @staticmethod
    def _color(style: dict, fallback: QColor) -> QColor:
        return QColor(style.get("color") or fallback)

    @staticmethod
    def _row_rect(widget: QTableWidget | None, option, index) -> QRect:
        if widget is None or widget.columnCount() < 2:
            return option.rect
        visible_columns = [column for column in range(widget.columnCount())
                           if not widget.isColumnHidden(column)]
        if not visible_columns:
            return option.rect
        left = widget.columnViewportPosition(visible_columns[0])
        right_column = visible_columns[-1]
        right = widget.columnViewportPosition(right_column) + widget.columnWidth(right_column)
        return QRect(left, option.rect.top(), max(0, right - left), option.rect.height())

    @staticmethod
    def _role_value(index, role):
        return index.sibling(index.row(), 0).data(role)

    @staticmethod
    def _list_role(column: int, selected: bool = False) -> str:
        role = ("list_title" if column == 0 else "source_name" if column == 2
                else "list_meta")
        return f"{role}_selected" if selected else role

    def paint(self, painter, option, index) -> None:
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        styles = self._styles()
        row_rect = self._row_rect(option.widget, option, index)
        selected_bg, selected_fg = self._selection_colors()
        rect = option.rect.adjusted(7, 4, -7, -4)

        if self._role_value(index, ARTICLE_GROUP_ROLE):
            rect = row_rect.adjusted(7, 4, -7, -4)
            style = styles["list_group"]
            font = font_for_role("list_group", styles)
            color = self._color(
                style,
                QColor(selected_fg if selected else option.palette.text().color()),
            )
            painter.setFont(font)
            painter.setPen(color)
            metrics = painter.fontMetrics()
            text = metrics.elidedText(str(index.data() or ""), Qt.TextElideMode.ElideRight,
                                      rect.width())
            painter.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             text)
            painter.restore()
            return

        if selected:
            painter.save()
            painter.setClipRect(option.rect, Qt.ClipOperation.ReplaceClip)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(selected_bg))
            painter.drawRoundedRect(row_rect.adjusted(1, 1, -1, -1), 6, 6)
            painter.restore()

        role = self._list_role(index.column(), selected)
        if index.column() == 0:
            text = str(self._role_value(index, ARTICLE_TITLE_ROLE) or index.data() or "")
        elif index.column() == 2:
            text = str(self._role_value(index, ARTICLE_SOURCE_ROLE) or index.data() or "")
        else:
            text = str(index.data() or "")
        style = styles[role]
        font = font_for_role(role, styles)
        if index.column() == 0 and self._role_value(index, ARTICLE_UNREAD_ROLE):
            font.setBold(True)
        color = self._color(
            style,
            QColor(selected_fg if selected else option.palette.text().color()),
        )
        painter.setFont(font)
        painter.setPen(color)
        metrics = painter.fontMetrics()
        text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        painter.restore()

    def sizeHint(self, option, index) -> QSize:
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        styles = self._styles()
        if self._role_value(index, ARTICLE_GROUP_ROLE):
            font = font_for_role("list_group", styles)
            return QSize(option.rect.width(), QFontMetrics(font).height() + 16)
        role = self._list_role(index.column())
        selected_role = self._list_role(index.column(), True)
        font = font_for_role(role, styles)
        selected_font = font_for_role(selected_role, styles)
        if index.column() == 0 and self._role_value(index, ARTICLE_UNREAD_ROLE):
            font.setBold(True)
            selected_font.setBold(True)
        if index.column() == 0:
            text = str(self._role_value(index, ARTICLE_TITLE_ROLE) or index.data() or "")
        elif index.column() == 2:
            text = str(self._role_value(index, ARTICLE_SOURCE_ROLE) or index.data() or "")
        else:
            text = str(index.data() or "")
        metrics = QFontMetrics(font)
        selected_metrics = QFontMetrics(selected_font)
        width = max(metrics.horizontalAdvance(text), selected_metrics.horizontalAdvance(text)) + 22
        height = max(metrics.height(), selected_metrics.height()) + 14
        return QSize(min(width, 1200), height)
