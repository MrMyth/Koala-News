"""Background YouTube channel avatar loading (TZ 4.4).

For each channel feed: fetch the channel page once, extract the og:image
avatar, then store it in the image cache under the feed URL as the alias —
later runs never refetch while the cached avatar survives, even though the
real yt3 URL rotates.
"""
from __future__ import annotations

import asyncio
import threading
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QImage

from app.core import paths
from app.core.logger import warning
from app.parsers.youtube import channel_page_url, extract_channel_avatar
from app.services.http_client import HttpClient
from app.services.image_cache import ImageCache

CHANNEL_PAGE_MAX_BYTES = 4 * 1024 * 1024   # channel pages are ~3 MB (verified 2026-11-20)


class AvatarWorker(QThread):
    loaded = Signal(str, object)   # (feed_url, QImage)

    def __init__(self, feed_urls: list[str], parent=None, *, directory: Path | None = None) -> None:
        super().__init__(parent)
        self.urls: list[str] = []
        seen: set[str] = set()
        for url in feed_urls:
            if isinstance(url, str) and url not in seen:
                seen.add(url)
                self.urls.append(url)
                if len(self.urls) == 32:
                    break
        self.directory = Path(paths.IMAGES_CACHE if directory is None else directory)
        self._cancelled = threading.Event()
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
            asyncio.run(self._run_avatars())
        except asyncio.CancelledError:
            pass
        except Exception:
            warning("Channel avatar loading failed")

    async def _run_avatars(self) -> None:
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

    async def _load_channel(self, http: HttpClient, cache: ImageCache, feed_url: str) -> None:
        page_url = channel_page_url(feed_url)
        if page_url is None:
            return
        # Fast path: the avatar is already cached under the feed alias.
        existing = await cache.read_alias(feed_url)
        if isinstance(existing, QImage) and not existing.isNull():
            with self._state_lock:
                if not self.cancelled:
                    self.loaded.emit(feed_url, existing)
            return
        response = await http.fetch(page_url, max_bytes=CHANNEL_PAGE_MAX_BYTES)
        if not response.ok or self.cancelled:
            return
        avatar_url = extract_channel_avatar(response.body.decode("utf-8", "ignore"))
        if not avatar_url:
            return
        image = await cache.load_aliased(http, feed_url, avatar_url)
        if isinstance(image, QImage) and not image.isNull():
            with self._state_lock:
                if not self.cancelled:
                    self.loaded.emit(feed_url, image)

    async def _load(self, http: HttpClient) -> None:
        cache = ImageCache(self.directory)
        pending = iter(self.urls)

        async def consume() -> None:
            while not self.cancelled:
                url = next(pending, None)
                if url is None:
                    return
                try:
                    await self._load_channel(http, cache, url)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    continue   # one channel failing never stops the rest

        # Channel pages are heavy: one at a time, unlike the favicon pool.
        await consume()
