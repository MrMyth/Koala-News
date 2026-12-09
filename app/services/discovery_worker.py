"""Background URL discovery for the add-source dialog (TZ 4.1, 4.2)."""
from __future__ import annotations

import asyncio
import threading

from PySide6.QtCore import QThread, Signal

from app.parsers.discovery import discover
from app.services.http_client import HttpClient


class DiscoveryWorker(QThread):
    done = Signal(list)
    failed = Signal(str)

    def __init__(self, url: str, parent=None) -> None:
        super().__init__(parent)
        self.url = url
        self._cancelled = threading.Event()
        self._state_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: tuple[asyncio.Task, ...] = ()

    def cancel(self) -> None:
        """Request cancellation safely from any thread, including before run()."""
        with self._state_lock:
            if self._cancelled.is_set():
                return
            self._cancelled.set()
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._cancel_tasks)

    def is_cancelled(self) -> bool:
        return self._cancelled.is_set()

    def _cancel_tasks(self) -> None:
        for task in self._tasks:
            if not task.done() and not task.cancelling():
                task.cancel()

    async def _run(self) -> list:
        http = HttpClient()
        try:
            return await discover(http, self.url, self.is_cancelled)
        finally:
            await http.close()

    def run(self) -> None:
        loop: asyncio.AbstractEventLoop | None = None
        try:
            with self._state_lock:
                if self._cancelled.is_set():
                    return
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            task = loop.create_task(self._run())
            with self._state_lock:
                self._loop = loop
                self._tasks = (task,)
            result = loop.run_until_complete(task)
            if not self.is_cancelled():
                self.done.emit(result)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if not self.is_cancelled():
                self.failed.emit(str(exc) or type(exc).__name__)
        finally:
            with self._state_lock:
                self._tasks = ()
                self._loop = None
            if loop is not None:
                loop.close()
                asyncio.set_event_loop(None)
