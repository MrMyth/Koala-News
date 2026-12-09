"""Localize common Qt dialog controls without shipping Qt translation files."""
from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFileDialog, QLabel, QLineEdit, QPushButton,
    QToolButton, QWidget,
)

from app.core.i18n import tr

_DEFAULT_TEXTS = frozenset({
    "OK", "&OK", "Open", "&Open", "Cancel", "&Cancel", "Yes", "&Yes", "No", "&No",
    "Save", "&Save", "Close", "&Close",
})
_BUTTON_KEYS = {
    QDialogButtonBox.StandardButton.Ok: "btn_ok",
    QDialogButtonBox.StandardButton.Open: "btn_open",
    QDialogButtonBox.StandardButton.Cancel: "btn_cancel",
    QDialogButtonBox.StandardButton.Yes: "btn_yes",
    QDialogButtonBox.StandardButton.No: "btn_no",
    QDialogButtonBox.StandardButton.Save: "btn_save",
    QDialogButtonBox.StandardButton.Close: "btn_close",
}
def _is_qt_internal_button(button) -> bool:
    """True for Qt-created chrome buttons we must not relabel."""
    if button.objectName().startswith("qt_"):
        return True
    # Qt embeds an unnamed clear button inside QLineEdit.
    if isinstance(button, QToolButton) and isinstance(button.parentWidget(), QLineEdit):
        return True
    # Unnamed QToolButtons created by Qt itself (menubar overflow, ...).
    if isinstance(button, QToolButton) and not button.objectName():
        return True
    # QTabWidget/QTabBar scroll chevrons.
    return button.objectName() in {"ScrollLeftButton", "ScrollRightButton"}


def _derive_label(object_name: str) -> str:
    """Human-readable fallback label derived from a camelCase objectName."""
    name = re.sub(r"(?i)(button|btn|action)$", "", object_name or "").strip("_- ")
    if not name:
        return ""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else ""


_FILE_LABELS = {
    "lookInLabel": ("dialog_look_in", frozenset({"&Look in:", "Look in:"})),
    "fileNameLabel": ("dialog_file_name", frozenset({
        "File &name:", "File name:", "&File name:",
    })),
    "fileTypeLabel": ("dialog_files_of_type", frozenset({
        "Files of &type:", "Files of type:", "&Files of type:",
    })),
}


class _ButtonLocalizer(QObject):
    def eventFilter(self, obj, event) -> bool:
        if event.type() != QEvent.Type.Show:
            return False
        if isinstance(obj, QDialogButtonBox):
            boxes = [obj]
            for standard, key in _BUTTON_KEYS.items():
                button = obj.button(standard)
                if button is not None and button.text() in _DEFAULT_TEXTS:
                    button.setText(tr(key))
        elif isinstance(obj, QDialog):
            boxes = obj.findChildren(QDialogButtonBox)
            for box in boxes:
                for standard, key in _BUTTON_KEYS.items():
                    button = box.button(standard)
                    if button is not None and button.text() in _DEFAULT_TEXTS:
                        button.setText(tr(key))
        if isinstance(obj, QFileDialog):
            for name, (key, defaults) in _FILE_LABELS.items():
                label = obj.findChild(QLabel, name)
                if label is not None and label.text() in defaults:
                    label.setText(tr(key))
        self._ensure_button_labels(obj)
        return False

    @staticmethod
    def _ensure_button_labels(obj: QObject) -> None:
        """No button is left without a visible label (arrows/icons alone don't count)."""
        if not isinstance(obj, QWidget):
            return
        widgets = [obj] if isinstance(obj, (QPushButton, QToolButton)) else []
        widgets += obj.findChildren(QPushButton) + obj.findChildren(QToolButton)
        for button in widgets:
            if button.text().strip():
                continue
            if _is_qt_internal_button(button):
                continue  # Qt-internal chrome (menu overflow, line-edit clear, ...)
            label = (button.accessibleName().strip() or button.toolTip().strip()
                     or _derive_label(button.objectName()))
            button.setText(label or tr("btn_action"))


def install_button_localizer(app: QApplication) -> _ButtonLocalizer:
    """Install once; explicit app titles and custom control labels are preserved."""
    localizer = _ButtonLocalizer(app)
    app.installEventFilter(localizer)
    app._koala_button_localizer = localizer  # keep the filter alive
    return localizer
