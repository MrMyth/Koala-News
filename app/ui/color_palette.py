"""TZ 9.4: a color palette picker - swatch grid plus a custom color dialog.

One widget per color role (accent, app base color, status colors).  The
palette covers the everyday choices; the "custom" button opens the system
color dialog for everything else."""
from __future__ import annotations

from PySide6.QtWidgets import (QColorDialog, QGridLayout, QHBoxLayout,
                               QPushButton, QWidget)

from app.core.i18n import tr
from app.ui.color_button import ColorPreviewButton
from app.ui.theme import DEFAULT_ACCENT, PALETTE_COLORS, normalize_hex
from app.ui.tooltips import set_tooltip

_COLUMNS = 12


class ColorPalettePicker(QWidget):
    def __init__(self, colors: list[str] | None = None, current: str = "",
                 parent=None, *, allow_empty: bool = False,
                 empty_text: str | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("colorPalettePicker")
        self._current = ""
        self._swatches: dict[str, QPushButton] = {}
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        grid = QGridLayout()
        grid.setSpacing(4)
        outer.addLayout(grid, 1)
        colors = colors or PALETTE_COLORS
        for position, color in enumerate(colors):
            button = ColorPreviewButton(parent=self, swatch_only=True)
            button.setCheckable(True)
            button.setFixedSize(22, 22)
            button.setAccessibleName(color)
            set_tooltip(button, color)
            button.setColorName(color)
            button.clicked.connect(lambda checked=False, value=color: self.setColor(value))
            grid.addWidget(button, position // _COLUMNS, position % _COLUMNS)
            self._swatches[color.lower()] = button
        self.custom_button = QPushButton(tr("palette_custom"), self)
        self.custom_button.setObjectName("paletteCustomButton")
        self.custom_button.clicked.connect(self._pick_custom)
        outer.addWidget(self.custom_button, 0)
        self.empty_button = None
        if allow_empty:
            self.empty_button = QPushButton(empty_text or tr("palette_follow_accent"), self)
            self.empty_button.setObjectName("paletteFollowAccentButton")
            self.empty_button.setCheckable(True)
            self.empty_button.clicked.connect(lambda: self.setColor(""))
            outer.addWidget(self.empty_button, 0)
        self.setColor(current)

    def color(self) -> str:
        return self._current

    def setColor(self, value: str) -> None:
        color = normalize_hex(value, "") if value else ""
        self._current = color
        for hex_value, button in self._swatches.items():
            button.setChecked(hex_value == color)
        if self.empty_button is not None:
            self.empty_button.setChecked(not color)

    def _pick_custom(self) -> None:
        color = QColorDialog.getColor(
            self._current or DEFAULT_ACCENT, self, tr("palette_custom_title"))
        if color.isValid():
            self.setColor(color.name())
