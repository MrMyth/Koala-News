from __future__ import annotations

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QRadioButton, QVBoxLayout

from app.core.i18n import tr


class FirstRunDialog(QDialog):
    """TZ 10.3: choose what happens to publications found during the first
    check of an imported source set.

    Asked only after an import (a restored database or an imported OPML file):
    that is when a source set is effectively created anew, so its first check
    needs a decision (notify / mark read / decide later). A plain first app
    start has nothing imported yet and does not ask.
    """

    def __init__(self, parent=None, *, import_context: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("firstRunDialog")
        self.setWindowTitle(tr("fr_import_title" if import_context else "fr_title"))
        self.setModal(True)
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        heading = QLabel(tr("fr_import_heading" if import_context else "fr_heading"), self)
        heading.setObjectName("heading")
        layout.addWidget(heading)

        text = QLabel(tr("fr_text"), self)
        text.setWordWrap(True)
        layout.addWidget(text)

        self.notify_radio = QRadioButton(tr("fr_notify"), self)
        self.notify_radio.setObjectName("firstRunNotifyRadio")
        self.notify_radio.setChecked(True)
        layout.addWidget(self.notify_radio)

        self.mark_read_radio = QRadioButton(tr("fr_mark_read"), self)
        self.mark_read_radio.setObjectName("firstRunMarkReadRadio")
        layout.addWidget(self.mark_read_radio)

        self.later_radio = QRadioButton(tr("fr_later"), self)
        self.later_radio.setObjectName("firstRunLaterRadio")
        layout.addWidget(self.later_radio)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok, parent=self)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

    def choice(self) -> str:
        if self.mark_read_radio.isChecked():
            return "mark_read"
        if self.later_radio.isChecked():
            return "later"
        return "notify"
