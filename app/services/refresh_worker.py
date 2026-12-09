"""Run one explicitly selected batch of feed checks in a Qt thread."""
from __future__ import annotations

import asyncio
import threading
import time

from PySide6.QtCore import QThread, Signal

from app.core.logger import exception, log
from app.core.settings import SETTINGS, default_for
from app.services.feed_updater import CheckResult, FeedUpdater
from app.services.http_client import HttpClient


class RefreshWorker(QThread):
    """Run a batch until its checks and cleanup have finished."""

    source_started = Signal(int)
    source_finished = Signal(object)

    def __init__(self, source_ids: list[int], *, max_parallel: int | None = None,
                 interval_seconds: int | None = None,
                 source_intervals: dict[int, int] | None = None, parent=None) -> None:
        if max_parallel is None:
            max_parallel = int(SETTINGS.get(
                "max_parallel_checks", default_for("max_parallel_checks")))
        if interval_seconds is None:
            interval_seconds = int(SETTINGS.get(
                "check_interval_min", default_for("check_interval_min"))) * 60
        if not isinstance(max_parallel, int) or max_parallel < 1:
            raise ValueError("max_parallel must be a positive integer")
        super().__init__(parent)
        self._source_ids = tuple(dict.fromkeys(source_ids))
        self._max_parallel = max_parallel
        self._interval_seconds = interval_seconds
        self._source_intervals = {
            int(source_id): max(1, int(seconds))
            for source_id, seconds in (source_intervals or {}).items()
        }
        self._cancelled = threading.Event()
        self._state_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        # Only accessed in the asyncio thread.
        self._tasks: tuple[asyncio.Task, ...] = ()

    def cancel(self) -> None:
        """Request cancellation safely from any thread, including before run()."""
        with self._state_lock:
            if self._cancelled.is_set():
                return
            self._cancelled.set()
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._cancel_tasks)

    def _cancel_tasks(self) -> None:
        for task in self._tasks:
            if not task.done() and not task.cancelling():
                task.cancel()

    def run(self) -> None:
        try:
            asyncio.run(self._run_batch())
        except asyncio.CancelledError:
            pass
        except Exception:
            exception("Refresh worker failed")

    async def _run_batch(self) -> None:
        loop = asyncio.get_running_loop()
        with self._state_lock:
            self._loop = loop
        try:
            http = HttpClient()
            try:
                if self._cancelled.is_set() or not self._source_ids:
                    return
                updater = FeedUpdater(http)
                remaining = iter(self._source_ids)
                tasks = tuple(asyncio.create_task(self._consume(updater, remaining))
                              for _ in range(min(self._max_parallel, len(self._source_ids))))
                self._tasks = tasks
                if self._cancelled.is_set():
                    self._cancel_tasks()
                failure = None
                try:
                    await asyncio.gather(*tasks)
                except Exception as exc:
                    failure = exc
                    raise
                finally:
                    # A second cancel must not interrupt task or HTTP cleanup.
                    self._tasks = ()
                    for task in tasks:
                        if not task.done() and not task.cancelling():
                            task.cancel()
                    results = await asyncio.gather(*tasks, return_exceptions=True)
                    for result in results:
                        if (isinstance(result, BaseException)
                                and not isinstance(result, asyncio.CancelledError)
                                and result is not failure):
                            log().error("Refresh task failed during cleanup",
                                        exc_info=(type(result), result, result.__traceback__))
            finally:
                await http.close()
        finally:
            # Synchronize with cancel() so no callback is sent to a closed loop.
            with self._state_lock:
                self._loop = None

    async def _consume(self, updater: FeedUpdater, remaining) -> None:
        while not self._cancelled.is_set():
            try:
                source_id = next(remaining)
            except StopIteration:
                return
            self.source_started.emit(source_id)
            try:
                interval = self._source_intervals.get(source_id, self._interval_seconds)
                result = await updater.check(source_id, next_check=time.time() + interval)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                exception("Failed to check source %s", source_id)
                message = str(exc) or type(exc).__name__
                result = CheckResult(source_id, "error", error=message)
            self.source_finished.emit(result)
