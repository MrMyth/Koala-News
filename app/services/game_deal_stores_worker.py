from __future__ import annotations

import asyncio
import threading

from PySide6.QtCore import QThread, Signal

from app.parsers.handlers.game_deals import fetch_cheapshark_stores
from app.services.http_client import HttpClient


class GameDealStoresWorker(QThread):
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._cancelled = threading.Event()
        self._state_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None

    def cancel(self) -> None:
        with self._state_lock:
            self._cancelled.set()
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._cancel_task)

    def _cancel_task(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()

    async def _load(self) -> dict[str, str]:
        http = HttpClient()
        try:
            return await fetch_cheapshark_stores(http)
        finally:
            await http.close()

    def run(self) -> None:
        loop = None
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            task = loop.create_task(self._load())
            with self._state_lock:
                if self._cancelled.is_set():
                    task.cancel()
                self._loop = loop
                self._task = task
            stores = loop.run_until_complete(task)
            if not self._cancelled.is_set():
                self.done.emit(stores)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if not self._cancelled.is_set():
                self.failed.emit(str(exc) or type(exc).__name__)
        finally:
            with self._state_lock:
                self._task = None
                self._loop = None
            if loop is not None:
                loop.close()
                asyncio.set_event_loop(None)
