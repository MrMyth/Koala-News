"""Background re-application of article rules to already stored items."""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from app.core.logger import exception
from app.database import repo
from app.database.db import DatabaseError


class RulesApplyWorker(QThread):
    """Re-run enabled rules without blocking the GUI."""

    done = Signal(int)      # number of rule actions applied
    failed = Signal(str)    # database error message

    def run(self) -> None:
        try:
            applied = repo.apply_rules_to_all()
        except DatabaseError as exc:
            exception("Applying article rules failed")
            self.failed.emit(str(exc))
            return
        self.done.emit(int(applied))
