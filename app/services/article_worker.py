from __future__ import annotations

import asyncio
import threading

from PySide6.QtCore import QThread

from app.core.logger import exception, warning
from app.database import repo
from app.parsers.article import MAX_ARTICLE_BYTES, ArticleParseError, extract_article
from app.parsers.platforms import NO_FULL_TEXT_KINDS
from app.services.http_client import (
    ARTICLE_FETCH_TIMEOUT, HttpClient, basic_auth_headers, same_origin,
)
from app.utils.sanitize import strip_tags


class ArticleWorker(QThread):
    def __init__(self, item_id: int, parent=None) -> None:
        super().__init__(parent)
        self.item_id = item_id
        self.changed = False
        self._cancelled = threading.Event()
        self._state_lock = threading.Lock()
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
            asyncio.run(self._run_article())
        except asyncio.CancelledError:
            pass
        except Exception:
            exception("Article loading failed for item %s", self.item_id)

    async def _run_article(self) -> None:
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
        entry = await asyncio.to_thread(repo.get_item, self.item_id)
        if (entry is None or entry["full_text"] or entry["full_text_state"] in {2, 3}
                or entry.get("source_kind", "rss") in NO_FULL_TEXT_KINDS or self.cancelled):
            return
        auth_headers: dict[str, str] = {}
        source_url = entry.get("source_url") or ""
        if (source_url.startswith("https://")
                and same_origin(source_url, entry["url"])):
            options = await asyncio.to_thread(repo.get_source_options, entry["source_id"])
            if options.get("credential_error") and options.get("username"):
                if not self.cancelled:
                    self.changed = await asyncio.to_thread(
                        repo.update_full_text, self.item_id, entry["url"], "", 0)
                return
            auth_headers = basic_auth_headers(options.get("username") or "",
                                              options.get("password") or "")
        response = await http.fetch_text(entry["url"], max_bytes=MAX_ARTICLE_BYTES,
                                         timeout=ARTICLE_FETCH_TIMEOUT,
                                         headers=auth_headers)
        if self.cancelled:
            return
        text = ""
        content_type = response.headers.get("content-type", "")
        media_type = content_type.split(";", 1)[0].strip().lower()
        if response.ok and media_type in {"", "text/html", "application/xhtml+xml"}:
            try:
                text = await asyncio.to_thread(extract_article, response.body, response.url, content_type)
            except ArticleParseError:
                pass
        if len(strip_tags(text)) <= len(strip_tags(entry["summary"])):
            text = ""
        if not text:
            warning("Full article text unavailable for item %s", self.item_id)
        if not self.cancelled:
            self.changed = await asyncio.to_thread(
                repo.update_full_text, self.item_id, entry["url"], text, 2 if text else 3)
