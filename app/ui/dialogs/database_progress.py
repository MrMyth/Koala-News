from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QPushButton, QVBoxLayout

from app.core.i18n import tr


class DatabaseProgress(QDialog):
    cancelled = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("databaseProgressDialog")
        self.setWindowTitle(tr("tab_service"))
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setMinimumWidth(380)
        layout = QVBoxLayout(self)
        self.label = QLabel(tr("backup_busy"), self)
        self.label.setWordWrap(True)
        layout.addWidget(self.label)
        progress = QProgressBar(self)
        progress.setRange(0, 0)
        layout.addWidget(progress)
        self.cancel_button = QPushButton(tr("btn_cancel"), self)
        self.cancel_button.clicked.connect(self.reject)
        layout.addWidget(self.cancel_button)

    def reject(self) -> None:
        if self.cancel_button.isEnabled():
            self.cancel_button.setEnabled(False)
            self.label.setText(tr("backup_cancelling"))
            self.cancelled.emit()
