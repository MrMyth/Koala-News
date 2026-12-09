from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QPlainTextEdit, QVBoxLayout,
)

from app.core.i18n import error_text, tr
from app.ui.viewer import format_date


class SourceDiagnostics(QDialog):
    def __init__(self, source: dict, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("sourceDiagnosticsDialog")
        self.setWindowTitle(tr("diag_title"))
        self.resize(520, 300)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(source["name"], self)
        self.name.setObjectName("diagnosticSourceName")
        self.name.setReadOnly(True)
        form.addRow(tr("diag_name"), self.name)
        checked = format_date(source["last_check"]) if source["last_check"] is not None else tr("diag_never")
        self.last_check = QLabel(checked or tr("diag_unavailable"), self)
        self.last_check.setObjectName("diagnosticLastCheck")
        form.addRow(tr("diag_last_check"), self.last_check)
        status = source["last_status"]
        self.status = QLabel(tr(f"status_{status}") if status in {"never", "ok", "error"}
                             else tr("diag_unavailable"), self)
        self.status.setObjectName("diagnosticStatus")
        form.addRow(tr("diag_result"), self.status)
        count = source["new_count"]
        self.new_count = QLabel(str(count) if count is not None else tr("diag_unavailable"), self)
        self.new_count.setObjectName("diagnosticNewCount")
        form.addRow(tr("diag_items"), self.new_count)
        layout.addLayout(form)
        layout.addWidget(QLabel(tr("diag_error"), self))
        self.error = QPlainTextEdit(self)
        self.error.setObjectName("diagnosticError")
        self.error.setReadOnly(True)
        self.error.setPlainText(error_text(source["last_error"]) or tr("diag_unavailable"))
        layout.addWidget(self.error, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(tr("btn_close"))
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
