from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import QPushButton


class ColorPreviewButton(QPushButton):
    """Button that paints its dynamic background without per-widget CSS."""

    def __init__(self, text: str = "", parent=None, *, swatch_only: bool = False) -> None:
        super().__init__(text, parent)
        self._color = QColor()
        self._swatch_only = swatch_only

    def setColor(self, color: QColor | str) -> None:
        self._color = QColor(color)
        self.update()

    def color(self) -> QColor:
        return QColor(self._color)

    def setColorName(self, name: str) -> None:
        self.setColor(QColor(name) if name else QColor())

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        checked = self.isChecked()
        border_role = QPalette.ColorRole.Highlight if checked else QPalette.ColorRole.Mid
        border = palette.color(border_role)
        painter.setPen(QPen(border, 2 if checked else 1))
        radius = 4.0
        if self._color.isValid():
            painter.setBrush(self._color)
        else:
            painter.setBrush(palette.color(QPalette.ColorRole.Button))
        if self._swatch_only:
            painter.drawRoundedRect(rect, radius, radius)
            painter.end()
            return
        painter.drawRoundedRect(rect, radius, radius)
        painter.setPen(palette.color(QPalette.ColorRole.ButtonText))
        if self._color.isValid():
            painter.setPen(QColor("#ffffff") if self._color.lightness() < 128 else QColor("#000000"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text())
        painter.end()
