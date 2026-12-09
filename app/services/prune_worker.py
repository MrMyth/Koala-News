"""Background retention pruning for stored articles."""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from app.core.logger import exception
from app.database import repo
from app.database.db import DatabaseError


class PruneWorker(QThread):
    done = Signal(int)
    failed = Signal(str)

    def __init__(self, days: int, maximum: int, parent=None, *,
                 preserve_bookmarks: bool = True) -> None:
        super().__init__(parent)
        self.days = days
        self.maximum = maximum
        self.preserve_bookmarks = preserve_bookmarks

    def run(self) -> None:
        try:
            removed = repo.prune_items(
                self.days, self.maximum, preserve_bookmarks=self.preserve_bookmarks)
        except DatabaseError as exc:
            exception("Article retention pruning failed")
            self.failed.emit(str(exc))
            return
        self.done.emit(int(removed))
