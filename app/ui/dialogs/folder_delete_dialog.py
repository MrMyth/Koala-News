from __future__ import annotations

from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout

from app.core.i18n import tr


class FolderDeleteDialog(QDialog):
    """TZ 4.6: delete only the folder or the folder with all its sources."""

    def __init__(self, name: str, count: int, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("folderDeleteDialog")
        self.setWindowTitle(tr("delete_folder_title"))
        self.setMinimumWidth(420)
        self.choice: bool | None = None
        layout = QVBoxLayout(self)
        text = QLabel(tr("folder_delete_confirm_text", name=name, n=count), self)
        text.setWordWrap(True)
        layout.addWidget(text)
        keep = QPushButton(tr("delete_folder_keep"), self)
        keep.setObjectName("folderDeleteKeepButton")
        keep.clicked.connect(lambda: self._choose(False))
        layout.addWidget(keep)
        delete_all = QPushButton(tr("delete_folder_all"), self)
        delete_all.setObjectName("folderDeleteAllButton")
        delete_all.clicked.connect(lambda: self._choose(True))
        layout.addWidget(delete_all)
        cancel = QPushButton(tr("btn_cancel"), self)
        cancel.setObjectName("folderDeleteCancelButton")
        cancel.clicked.connect(self.reject)
        layout.addWidget(cancel)

    def _choose(self, with_sources: bool) -> None:
        self.choice = with_sources
        self.accept()
