from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QPushButton, QSpinBox,
    QVBoxLayout,
)

from app.core.i18n import tr


class SourceOptionsDialog(QDialog):
    """Local per-source refresh interval or feed credentials editor."""

    def __init__(self, mode: str, options: dict, parent=None) -> None:
        super().__init__(parent)
        if mode not in {"interval", "auth"}:
            raise ValueError(f"unknown source options mode: {mode}")
        self.setObjectName("sourceOptionsDialog")
        self.mode = mode
        self.setWindowTitle(tr("ctx_interval_title" if mode == "interval"
                               else "ctx_auth_title"))
        self.resize(400, 160)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self)
        self.buttons.setObjectName("sourceOptionsButtons")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        if mode == "interval":
            self.interval_spin = QSpinBox(self)
            self.interval_spin.setObjectName("sourceIntervalSpinBox")
            self.interval_spin.setRange(0, 10080)
            try:
                value = int(options.get("refresh_interval_min") or 0)
            except (TypeError, ValueError):
                value = 0
            self.interval_spin.setValue(max(0, min(10080, value)))
            form = QFormLayout(self)
            form.addRow(QLabel(tr("ctx_interval_text"), self), self.interval_spin)
            form.addRow(self.buttons)
        else:
            self.username_edit = QLineEdit(str(options.get("username") or ""), self)
            self.username_edit.setObjectName("sourceUsernameEdit")
            self.password_edit = QLineEdit(str(options.get("password") or ""), self)
            self.password_edit.setObjectName("sourcePasswordEdit")
            self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
            hint = QLabel(tr("set_feed_auth_hint"), self)
            hint.setWordWrap(True)
            clear = QPushButton(tr("ctx_clear_auth"), self)
            clear.setObjectName("sourceClearAuthButton")
            clear.clicked.connect(self._clear_auth)
            form = QFormLayout()
            form.addRow(tr("ctx_username"), self.username_edit)
            form.addRow(tr("ctx_password"), self.password_edit)
            layout = QVBoxLayout(self)
            layout.addWidget(hint)
            layout.addLayout(form)
            layout.addWidget(clear)
            layout.addWidget(self.buttons)

    def _clear_auth(self) -> None:
        self.username_edit.clear()
        self.password_edit.clear()

    def values(self) -> dict:
        if self.mode == "interval":
            return {"refresh_interval_min": self.interval_spin.value() or None}
        return {
            "username": self.username_edit.text().strip() or None,
            "password": self.password_edit.text() or None,
        }
