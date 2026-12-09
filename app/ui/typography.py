from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase
from PySide6.QtWidgets import (
    QAbstractItemView, QColorDialog, QComboBox, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.core.i18n import tr
from app.ui.color_button import ColorPreviewButton
from app.ui.theme import DEFAULT_ACCENT
from app.core.typography import (
    DEFAULT_FONT_FAMILY, FONT_ROLE_KEYS, FONT_SIZE_RANGE, default_font_settings,
    resolve_font_styles,
)
from app.ui.tooltips import set_tooltip


def font_for_role(role: str, styles: dict | None = None, base: QFont | None = None) -> QFont:
    style = (styles if styles is not None else resolve_font_styles())[role]
    font = QFont(base) if base is not None else QFont()
    font.setFamily(str(style["family"]))
    font.setPixelSize(int(style["size"]))
    font.setBold(bool(style["bold"]))
    font.setItalic(bool(style["italic"]))
    return font


class TypographySettingsWidget(QWidget):
    def __init__(self, values: dict | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("typographySettingsWidget")
        self._controls: dict[str, dict] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        hint = QLabel(tr("typography_hint"), self)
        hint.setObjectName("typographyHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        actions = QHBoxLayout()
        self.reset_role_button = QPushButton(tr("typography_reset_role"), self)
        self.reset_role_button.setObjectName("typographyResetRoleButton")
        self.reset_role_button.setEnabled(False)
        self.reset_role_button.clicked.connect(self._reset_selected_role)
        self.reset_all_button = QPushButton(tr("typography_reset_all"), self)
        self.reset_all_button.setObjectName("typographyResetAllButton")
        self.reset_all_button.clicked.connect(self._reset_all)
        actions.addWidget(self.reset_role_button)
        actions.addWidget(self.reset_all_button)
        actions.addStretch()
        layout.addLayout(actions)

        self.table = QTableWidget(len(FONT_ROLE_KEYS), 6, self)
        self.table.setObjectName("typographyTable")
        self.table.setHorizontalHeaderLabels([
            tr("typography_column_role"), tr("typography_column_family"),
            tr("typography_column_size"), tr("typography_column_color"),
            tr("typography_column_bold"), tr("typography_column_italic"),
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMinimumHeight(420)

        families = set(QFontDatabase.families())
        families.update({DEFAULT_FONT_FAMILY, "Consolas"})
        configured = values if isinstance(values, dict) else {}
        for style in configured.values():
            if isinstance(style, dict) and isinstance(style.get("family"), str):
                families.add(style["family"])
        ordered_families = sorted((name for name in families if name), key=str.casefold)

        for row, role in enumerate(FONT_ROLE_KEYS):
            label = tr(f"font_role_{role}")
            role_item = QTableWidgetItem(label)
            role_item.setData(Qt.ItemDataRole.UserRole, role)
            self.table.setItem(row, 0, role_item)

            family = QComboBox(self)
            family.setObjectName(f"fontFamily_{role}")
            family.setAccessibleName(f"{label}: {tr('typography_column_family')}")
            family.addItem(tr("font_inherit"), "")
            for name in ordered_families:
                family.addItem(name, name)
            self.table.setCellWidget(row, 1, family)

            size = QSpinBox(self)
            size.setObjectName(f"fontSize_{role}")
            size.setAccessibleName(f"{label}: {tr('typography_column_size')}")
            size.setRange(*FONT_SIZE_RANGE)
            size.setSpecialValueText(tr("font_inherit"))
            size.setSuffix(tr("unit_px"))
            self.table.setCellWidget(row, 2, size)

            color_widget = QWidget(self)
            color_layout = QHBoxLayout(color_widget)
            color_layout.setContentsMargins(2, 2, 2, 2)
            color_layout.setSpacing(4)
            color_button = ColorPreviewButton(color_widget)
            color_button.setObjectName(f"fontColor_{role}")
            color_label = f"{label}: {tr('typography_column_color')}"
            color_button.setAccessibleName(color_label)
            set_tooltip(color_button, color_label)
            color_button.setFixedWidth(88)
            color_button.clicked.connect(lambda checked=False, key=role: self._pick_color(key))
            auto_button = QPushButton(tr("font_auto"), color_widget)
            auto_button.setObjectName(f"fontColorAuto_{role}")
            auto_button.clicked.connect(lambda checked=False, key=role: self._set_color(key, ""))
            color_layout.addWidget(color_button)
            color_layout.addWidget(auto_button)
            self.table.setCellWidget(row, 3, color_widget)

            bold = QComboBox(self)
            bold.setObjectName(f"fontBold_{role}")
            bold.setAccessibleName(f"{label}: {tr('typography_column_bold')}")
            italic = QComboBox(self)
            italic.setObjectName(f"fontItalic_{role}")
            italic.setAccessibleName(f"{label}: {tr('typography_column_italic')}")
            for combo in (bold, italic):
                combo.addItem(tr("font_inherit"), None)
                combo.addItem(tr("font_off"), False)
                combo.addItem(tr("font_on"), True)
            self.table.setCellWidget(row, 4, bold)
            self.table.setCellWidget(row, 5, italic)

            self._controls[role] = {
                "family": family, "size": size, "color": color_button,
                "bold": bold, "italic": italic,
            }
            self.set_role(role, configured.get(role, {}))
            self.table.setRowHeight(row, 34)

        self.table.currentCellChanged.connect(self._update_reset_button)
        layout.addWidget(self.table, 1)

    def _update_reset_button(self, *_args) -> None:
        self.reset_role_button.setEnabled(self.table.currentRow() >= 0)

    def set_role(self, role: str, value: object) -> None:
        if role not in self._controls:
            return
        defaults = default_font_settings()[role]
        raw = value if isinstance(value, dict) else {}
        controls = self._controls[role]
        family = raw.get("family", defaults["family"])
        if not isinstance(family, str):
            family = defaults["family"]
        index = controls["family"].findData(family)
        if index < 0 and family:
            controls["family"].addItem(family, family)
            index = controls["family"].findData(family)
        controls["family"].setCurrentIndex(max(0, index))
        size = raw.get("size", defaults["size"])
        controls["size"].setValue(size if type(size) is int else defaults["size"])
        self._set_color(role, raw.get("color", defaults["color"]))
        for name in ("bold", "italic"):
            value = raw.get(name, defaults[name])
            if value is not None and type(value) is not bool:
                value = defaults[name]
            index = controls[name].findData(value)
            controls[name].setCurrentIndex(max(0, index))

    def _set_color(self, role: str, value: object) -> None:
        button = self._controls[role]["color"]
        color = value.lower() if isinstance(value, str) and len(value) == 7 else ""
        button.setProperty("selectedColor", color)
        if color:
            button.setColorName(color)
            button.setText(color)
        else:
            button.setColorName("")
            button.setText(tr("font_auto"))

    def _pick_color(self, role: str) -> None:
        current = self._controls[role]["color"].property("selectedColor") or DEFAULT_ACCENT
        color = QColorDialog.getColor(QColor(current), self, tr("palette_custom_title"))
        if color.isValid():
            self._set_color(role, color.name())

    def _role_value(self, role: str) -> dict:
        controls = self._controls[role]
        return {
            "family": str(controls["family"].currentData() or ""),
            "size": controls["size"].value(),
            "color": str(controls["color"].property("selectedColor") or ""),
            "bold": controls["bold"].currentData(),
            "italic": controls["italic"].currentData(),
        }

    def role_value(self, role: str) -> dict:
        """Return one role's style; used by the settings field registry."""
        return self._role_value(role)

    def values(self) -> dict:
        return {f"fonts.{role}": self._role_value(role) for role in FONT_ROLE_KEYS}

    def _reset_selected_role(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            role = FONT_ROLE_KEYS[row]
            self.set_role(role, default_font_settings()[role])

    def _reset_all(self) -> None:
        defaults = default_font_settings()
        for role in FONT_ROLE_KEYS:
            self.set_role(role, defaults[role])
