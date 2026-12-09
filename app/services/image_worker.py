from __future__ import annotations

import asyncio
import threading
from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QImage

from app.core import paths
from app.core.logger import warning
from app.services.http_client import HttpClient
from app.services.image_cache import ImageCache


class ImageWorker(QThread):
    loaded = Signal(str, object)

    def __init__(self, urls: list[str], parent=None, *, directory: Path | None = None,
                 icon: bool = False) -> None:
        super().__init__(parent)
        self.urls: list[str] = []
        seen: set[str] = set()
        for url in urls:
            if not isinstance(url, str) or url in seen:
                continue
            seen.add(url)
            self.urls.append(url)
            if len(self.urls) == 64:
                break
        self.directory = Path(paths.IMAGES_CACHE if directory is None else directory)
        self.images: dict[str, QImage] = {}
        self._icon = icon
        self._cancelled = threading.Event()
        # Reentrant for a direct loaded-slot that calls cancel during publication.
        self._state_lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def cancel(self) -> None:
        with self._state_lock:
            if self._cancelled.is_set():
                return
            self._cancelled.set()
            if self._loop is not None and self._task is not None:
                self._loop.call_soon_threadsafe(self._task.cancel)

    def run(self) -> None:
        try:
            asyncio.run(self._run_images())
        except asyncio.CancelledError:
            pass
        except Exception:
            # No URLs, exception messages or tracebacks: they can contain credentials.
            warning("Image loading failed")

    async def _run_images(self) -> None:
        with self._state_lock:
            self._loop = asyncio.get_running_loop()
            self._task = asyncio.current_task()
        http = HttpClient()
        try:
            if not self.cancelled:
                await self._load(http)
        finally:
            with self._state_lock:
                self._task = None
            try:
                await http.close()
            finally:
                with self._state_lock:
                    self._loop = None

    async def _load(self, http: HttpClient) -> None:
        cache = ImageCache(self.directory)
        pending = iter(self.urls)

        async def consume() -> None:
            while not self.cancelled:
                url = next(pending, None)
                if url is None:
                    return
                try:
                    image = await cache.load(http, url)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    continue  # A bad image or failed request affects only its own URL.
                if not isinstance(image, QImage) or image.isNull():
                    continue
                if self._icon:
                    image = image.scaled(64, 64, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation)
                with self._state_lock:
                    if self.cancelled:
                        return
                    self.images[url] = image
                    self.loaded.emit(url, image)

        # Three consumers, not one task per URL: outstanding work stays bounded.
        tasks = [asyncio.create_task(consume()) for _ in range(min(3, len(self.urls)))]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
