"""Background save of favorite words: re-matching all items must not block the GUI."""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from app.core.logger import exception
from app.database import repo
from app.database.db import DatabaseError


class FavoriteWordsWorker(QThread):
    done = Signal(bool)      # True: saved; False: concurrent change detected
    failed = Signal(str)     # database error message

    def __init__(self, words: list[dict], expected: list[dict], parent=None) -> None:
        super().__init__(parent)
        self._words = words
        self._expected = expected

    def run(self) -> None:
        try:
            saved = repo.replace_favorite_words(self._words, self._expected)
        except DatabaseError as exc:
            exception("Favorite words save failed")
            self.failed.emit(str(exc))
            return
        self.done.emit(bool(saved))
