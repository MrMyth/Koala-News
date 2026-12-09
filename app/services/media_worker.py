"""Cancellable, policy-checked media downloads away from the Qt UI thread."""
from __future__ import annotations

import asyncio
import threading
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from app.core.logger import warning
from app.services.http_client import (
    MAX_MEDIA_BYTES, MEDIA_FETCH_TIMEOUT, HttpClient,
)

_HANDOFF_TIMEOUT = 5.0
_RUNNING_WORKERS: set[object] = set()
_RUNNING_LOCK = threading.Lock()


class MediaDownloadWorker(QThread):
    """Download one enclosure and hand its temporary file to the player.

    A short bounded handoff keeps the file alive until the UI accepts it. If
    the widget closes, cancellation, errors, or a missing receiver all remove
    the unclaimed file before the thread finishes.
    """

    loaded = Signal(str)
    failed = Signal(str)

    def __init__(self, url: str, *, max_bytes: int = MAX_MEDIA_BYTES,
                 timeout: float = MEDIA_FETCH_TIMEOUT) -> None:
        # No QObject parent: the widget may be deleted while cancellation is
        # still unwinding a download. The worker deletes itself when finished.
        super().__init__()
        self.url = url
        self.max_bytes = max_bytes
        self.timeout = timeout
        self._cancelled = threading.Event()
        self._handoff = threading.Event()
        self._state_lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._temp_path: Path | None = None
        self.finished.connect(self._release)

    def start(self) -> None:
        # Keep a Python reference until finished even if the widget is deleted.
        with _RUNNING_LOCK:
            _RUNNING_WORKERS.add(self)
        try:
            super().start()
        except BaseException:
            with _RUNNING_LOCK:
                _RUNNING_WORKERS.discard(self)
            raise

    def _release(self) -> None:
        with _RUNNING_LOCK:
            _RUNNING_WORKERS.discard(self)
        self.deleteLater()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def cancel(self) -> None:
        with self._state_lock:
            self._cancelled.set()
            self._handoff.set()
            if self._loop is not None and self._task is not None:
                try:
                    self._loop.call_soon_threadsafe(self._task.cancel)
                except RuntimeError:
                    pass  # The loop finished between the state check and call.

    def take_path(self) -> Path | None:
        """Transfer ownership to the UI; cancelled workers cannot hand off."""
        with self._state_lock:
            if self._cancelled.is_set() or self._temp_path is None:
                return None
            path = self._temp_path
            self._temp_path = None
            self._handoff.set()
            return path

    def discard_temp(self) -> None:
        with self._state_lock:
            path = self._temp_path
            self._temp_path = None
            self._handoff.set()
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    async def _download(self) -> Path | None:
        with self._state_lock:
            if self._cancelled.is_set():
                return None
            self._loop = asyncio.get_running_loop()
            self._task = asyncio.current_task()
        http = HttpClient()
        try:
            result = await http.download_to_temp(
                self.url, max_bytes=self.max_bytes, timeout=self.timeout,
            )
            if not result.ok or result.path is None:
                if result.path is not None:
                    try:
                        result.path.unlink(missing_ok=True)
                    except OSError:
                        pass
                if not self._cancelled.is_set():
                    self.failed.emit(result.error or "download failed")
                return None
            # Record ownership before any further await, so cancellation while
            # closing HttpClient still cleans the completed file.
            with self._state_lock:
                self._temp_path = result.path
            return result.path
        finally:
            try:
                await http.close()
            except asyncio.CancelledError:
                raise
            except Exception:
                warning("Media download client cleanup failed")
            finally:
                with self._state_lock:
                    self._task = None
                    self._loop = None

    def run(self) -> None:
        try:
            if self._cancelled.is_set():
                return
            path = asyncio.run(self._download())
            if path is None or self._cancelled.is_set():
                return
            self.loaded.emit(str(path))
            # loaded is queued to the UI thread. Do not leave an orphan if the
            # receiver has disappeared; close/cancel also wakes this wait.
            self._handoff.wait(_HANDOFF_TIMEOUT)
        except asyncio.CancelledError:
            pass
        except Exception:
            if not self._cancelled.is_set():
                warning("Media download failed")
                self.failed.emit("download failed")
        finally:
            self.discard_temp()
