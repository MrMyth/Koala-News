from __future__ import annotations

import re
from urllib.parse import urlsplit

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout,
)

from app.core.i18n import error_text, tr
from app.services.discovery_worker import DiscoveryWorker
from app.ui.tooltips import set_tooltip


DISCOVERY_WAIT_MS = 20_000


def _valid_url(value: str) -> bool:
    try:
        parts = urlsplit(value)
        return (parts.scheme in {"http", "https"} and bool(parts.hostname)
                and not parts.username and not parts.password
                and (parts.port is None or parts.port > 0)
                and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value))
    except ValueError:
        return False


def dropped_url(mime) -> str:
    """Extract the first HTTP(S) link from dragged URLs or plain text."""
    for qurl in mime.urls():
        url = qurl.toString().strip()
        if _valid_url(url):
            return url
    text = mime.text().strip()
    if _valid_url(text):
        return text
    match = re.search(r"https?://[^\s<>\"']+", text)
    return match.group(0) if match and _valid_url(match.group(0)) else ""


class AddSourceDialog(QDialog):
    def __init__(self, parent=None, folders: list[dict] | None = None,
                 initial_url: str | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("add_source_title"))
        self.setObjectName("addSourceDialog")
        self.setAcceptDrops(True)
        self.resize(520, 0)

        self._worker: DiscoveryWorker | None = None
        self._checked_url: str | None = None
        self._candidates: list = []
        self._waiting = False
        self._wait_loop: QEventLoop | None = None
        self._reject_requested = False
        self._pending_action: str | None = None

        self.url_input = QLineEdit(self)
        self.url_input.setObjectName("sourceUrlInput")
        self.name_input = QLineEdit(self)
        self.name_input.setObjectName("sourceNameInput")
        self.folder_combo = QComboBox(self)
        self.folder_combo.setObjectName("sourceFolderInput")
        self.folder_combo.addItem(tr("add_source_no_folder"), None)
        for folder in folders or []:
            self.folder_combo.addItem(folder["name"], folder["id"])

        self.check_button = QPushButton(tr("btn_check"), self)
        self.check_button.setObjectName("checkSourceButton")
        self.check_button.clicked.connect(self._start_check)

        self.candidate_list = QListWidget(self)
        self.candidate_list.setObjectName("candidateList")
        self.candidate_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.candidate_list.itemSelectionChanged.connect(self._candidate_selected)

        self.preview_label = QLabel(self)
        self.preview_label.setObjectName("addSourcePreviewLabel")
        self.preview_label.setWordWrap(True)
        self.preview_label.hide()

        self.status_label = QLabel(self)
        self.status_label.setObjectName("addSourceStatusLabel")
        self.status_label.setWordWrap(True)
        self.status_label.hide()

        form = QFormLayout()
        form.addRow(tr("add_source_url"), self.url_input)
        form.addRow(self.check_button)
        form.addRow(tr("add_source_name"), self.name_input)
        form.addRow(tr("add_source_folder"), self.folder_combo)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel, parent=self)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("btn_add"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("btn_cancel"))
        buttons.accepted.connect(self._accept_if_valid)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        self.url_hint = QLabel(tr("add_source_url_hint"), self)
        self.url_hint.setObjectName("addSourceUrlHint")
        self.url_hint.setWordWrap(True)
        layout.addWidget(self.url_hint)
        layout.addWidget(self.candidate_list)
        layout.addWidget(self.preview_label)
        layout.addWidget(self.status_label)
        layout.addWidget(buttons)
        self.candidate_list.hide()
        if initial_url:
            self.url_input.setText(initial_url)
            QTimer.singleShot(0, self._start_check)
        else:
            self.url_input.setFocus()

    # -- drag and drop --------------------------------------------------------

    _dropped_url = staticmethod(dropped_url)

    def dragEnterEvent(self, event) -> None:
        if dropped_url(event.mimeData()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        self.dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        url = dropped_url(event.mimeData())
        if not url:
            event.ignore()
            return
        self.url_input.setText(url)
        event.acceptProposedAction()
        self._start_check()

    # -- discovery ------------------------------------------------------------

    def _start_check(self) -> None:
        if self._worker is not None:
            return
        url = self.url_input.text().strip()
        if self._checked_url == url and self._candidates:
            return   # already verified for this exact URL
        if not _valid_url(url):
            QMessageBox.warning(self, tr("warning_title"), tr("add_source_invalid_url"))
            return
        worker = DiscoveryWorker(url, self)
        worker.done.connect(self._discovery_done)
        worker.failed.connect(self._discovery_failed)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        self._checked_url = url
        self._candidates = []
        self.candidate_list.clear()
        self.candidate_list.hide()
        self.status_label.setText(tr("add_source_checking"))
        self.status_label.show()
        self.check_button.setEnabled(False)
        worker.start()

    def _worker_finished(self) -> None:
        self._worker = None
        self.check_button.setEnabled(True)
        action, self._pending_action = self._pending_action, None
        if action in {"accept", "accept_restart"}:
            self._accept_if_valid()
        elif action == "reject":
            super().reject()

    def _show_candidates(self, candidates: list) -> None:
        self._candidates = candidates
        self.candidate_list.clear()
        for candidate in candidates:
            title = candidate.title or candidate.url
            item = QListWidgetItem(f"{title}  ·  {tr(f'source_type_{candidate.kind}')}")
            item.setData(Qt.ItemDataRole.UserRole, candidate)
            set_tooltip(item, candidate.url)
            self.candidate_list.addItem(item)
        if self._candidates:
            self.candidate_list.setCurrentRow(0)
            self.candidate_list.show()
            only = self._candidates[0] if len(self._candidates) == 1 else None
            self.status_label.setText(tr("add_source_found", name=only.title or only.url)
                                      if only is not None
                                      else tr("add_source_selected", n=1))
            self.status_label.show()
        else:
            self.candidate_list.hide()
            self.preview_label.hide()
            self.status_label.hide()

    def _discovery_done(self, candidates: list) -> None:
        url = self.url_input.text().strip()
        if url != self._checked_url:
            return   # the user changed the URL while the worker was running
        self._show_candidates(candidates)

    def _discovery_failed(self, error: str) -> None:
        if self.url_input.text().strip() != self._checked_url:
            return
        self.status_label.setText(error_text(error))
        self.status_label.show()

    def _candidate_selected(self) -> None:
        selected = self.candidate_list.selectedItems()
        if not selected:
            self.preview_label.hide()
            return
        if len(selected) == 1:
            candidate = selected[0].data(Qt.ItemDataRole.UserRole)
            self.status_label.setText(tr("add_source_found", name=candidate.title or candidate.url)
                                      if candidate is not None else "")
            if candidate is not None and candidate.title and not self.name_input.text().strip():
                self.name_input.setText(candidate.title)
        else:
            self.status_label.setText(tr("add_source_selected", n=len(selected)))
            candidate = selected[-1].data(Qt.ItemDataRole.UserRole)

        if candidate is None:
            self.preview_label.hide()
            return
        if candidate.preview:
            lines = "\n".join(f"• {title}" for title in candidate.preview)
            self.preview_label.setText(f"{tr('add_source_preview')}\n{lines}")
        elif getattr(candidate, "empty", False):
            self.preview_label.setText(tr("add_source_feed_empty"))
        else:
            self.preview_label.setText(tr("add_source_preview_empty"))
        self.preview_label.show()

    # -- acceptance -----------------------------------------------------------

    def _check_if_needed(self) -> bool:
        """Wait for discovery with a bounded nested event loop, never a busy loop.

        Returns True only when the check has finished; on timeout the worker is
        cancelled and the caller can defer its action until ``_worker_finished``.
        """
        url = self.url_input.text().strip()
        if self._worker is not None and self._checked_url != url:
            self._worker.cancel()
            self._pending_action = "accept_restart"
            return False
        if self._checked_url == url and self._worker is None:
            return True
        if self._waiting:
            return False
        self._start_check()
        worker = self._worker
        if worker is None:
            return True
        self._waiting = True
        loop = QEventLoop(self)
        self._wait_loop = loop
        worker.finished.connect(loop.quit)
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(DISCOVERY_WAIT_MS)
        try:
            loop.exec()
        finally:
            timer.stop()
            if self._wait_loop is loop:
                self._wait_loop = None
            self._waiting = False
        if self._reject_requested:
            return False
        # _worker_finished clears _worker when the finished signal was delivered.
        # Checking that flag avoids a race where wait(0) fails just after the
        # thread emitted finished, which would strand a pending accept action.
        if self._worker is not None:
            worker.cancel()
            if not self._candidates:
                self.status_label.setText(tr("add_source_discovery_timeout"))
                self.status_label.show()
            return False
        return True

    def _accept_if_valid(self) -> None:
        if self._reject_requested:
            return
        value = self.url_input.text().strip()
        if not _valid_url(value):
            QMessageBox.warning(self, tr("warning_title"), tr("add_source_invalid_url"))
            return
        if not self._check_if_needed():
            if not self._reject_requested and self._pending_action is None:
                self._pending_action = "accept"
            return
        if self._reject_requested:
            return
        if self.selected_values() and self._candidates:
            self.accept()
            return
        if not self._candidates:
            reply = QMessageBox.question(self, tr("add_source_title"),
                                         tr("add_source_not_feed"))
            if reply != QMessageBox.StandardButton.Yes:
                return
            self.candidate_list.clear()   # subscribe as plain RSS
        self.accept()

    def accept(self) -> None:
        if self._reject_requested:
            return
        if self._waiting:
            return
        if self._worker is not None:
            self._worker.cancel()
            self._pending_action = "accept"
            return
        super().accept()

    def reject(self) -> None:
        self._reject_requested = True
        if self._wait_loop is not None:
            self._wait_loop.quit()
        if self._worker is not None:
            self._worker.cancel()
            self._pending_action = "reject"
            return
        super().reject()

    def selected_values(self) -> list[tuple[str, str, int | None, str]]:
        """All candidates the user picked, or the pasted URL as plain RSS."""
        folder_id = self.folder_combo.currentData()
        selected = self.candidate_list.selectedItems()
        if not selected and self._candidates:
            self.candidate_list.setCurrentRow(0)
            selected = self.candidate_list.selectedItems()
        values: list[tuple[str, str, int | None, str]] = []
        for item in selected:
            candidate = item.data(Qt.ItemDataRole.UserRole)
            if candidate is not None:
                values.append((candidate.url, candidate.title or candidate.url,
                               folder_id, candidate.kind))
        if values and len(values) == 1 and self.name_input.text().strip():
            url, _, folder, kind = values[0]
            values[0] = (url, self.name_input.text().strip(), folder, kind)
        if values:
            return values
        return [(self.url_input.text().strip(), self.name_input.text().strip(),
                 folder_id, "rss")]
