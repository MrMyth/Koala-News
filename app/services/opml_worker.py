from __future__ import annotations

import os
import stat
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile, QThread

from app.core.fs_utils import is_link
from app.core.logger import exception
from app.database import repo
from app.database.db import DatabaseError
from app.parsers.opml import MAX_OPML_BYTES, OpmlError, build_opml, parse_opml


class OpmlWorker(QThread):
    def __init__(self, mode: str, path: Path, parent=None) -> None:
        super().__init__(parent)
        if mode not in {"import", "export"}:
            raise ValueError("Unsupported OPML operation")
        self.mode = mode
        self.path = path
        self.result: tuple[int, int, int] | None = None
        self.source_ids: list[int] = []
        self.error: str | None = None
        self.database_error: str | None = None

    def run(self) -> None:
        try:
            if self.isInterruptionRequested():
                return
            if self.mode == "import":
                body = self._read_import()
                sources, skipped = parse_opml(body)
                if self.isInterruptionRequested():
                    return
                added, duplicates, self.source_ids = repo.import_opml_sources(sources)
                self.result = added, duplicates, skipped
            else:
                if (self.path.suffix.lower() not in {".opml", ".xml"}
                        or self.path.resolve().suffix.lower() not in {".opml", ".xml"}):
                    raise OpmlError("Export requires an OPML or XML file")
                sources = repo.sources_for_opml()
                body = build_opml(sources)
                if self.isInterruptionRequested():
                    return
                if self._save_export(body):
                    self.result = len(sources), 0, 0
        except DatabaseError as exc:
            self.database_error = str(exc)
            self.error = "err_db"
            exception("OPML database operation failed")
        except Exception:
            self.error = "opml_failed"
            exception("OPML file operation failed")

    def _read_import(self) -> bytes:
        """Read a stable regular file; reject links and files changed mid-read."""
        path = Path(os.path.abspath(self.path))
        try:
            entry = path.lstat()
            if (is_link(entry) or not stat.S_ISREG(entry.st_mode)
                    or entry.st_nlink != 1
                    or not 0 < entry.st_size <= MAX_OPML_BYTES):
                raise OpmlError("Unsafe OPML file")
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            with os.fdopen(os.open(path, flags), "rb") as stream:
                opened = os.fstat(stream.fileno())
                if (is_link(opened) or not stat.S_ISREG(opened.st_mode)
                        or (entry.st_dev, entry.st_ino) != (opened.st_dev, opened.st_ino)):
                    raise OpmlError("Unsafe OPML file")
                body = stream.read(MAX_OPML_BYTES + 1)
                after = os.fstat(stream.fileno())
            current = path.lstat()
            if (len(body) != entry.st_size or after.st_size != entry.st_size
                    or after.st_mtime_ns != entry.st_mtime_ns
                    or (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns)
                    != (entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns)):
                raise OpmlError("OPML file changed during import")
            return body
        except OSError as exc:
            raise OpmlError("Unable to read OPML file") from exc

    def _save_export(self, body: bytes) -> bool:
        output = QSaveFile(str(self.path))
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(output.errorString())
        try:
            if output.write(body) != len(body):
                raise OSError(output.errorString())
            if self.isInterruptionRequested():
                output.cancelWriting()
                return False
            if not output.commit():
                raise OSError(output.errorString())
            return True
        except Exception:
            output.cancelWriting()
            raise
