from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

from app.core.logger import exception
from app.core.settings import SETTINGS
from app.database import repo
from app.parsers.handlers import HandlerError
from app.parsers.platforms import FEED, JSON, get_platform
from app.parsers.rss_parser import FeedParseError, parse_feed
from app.services.http_client import HttpClient, basic_auth_headers


@dataclass
class CheckResult:
    source_id: int
    status: str
    new_items: list[dict] = field(default_factory=list)
    error: str | None = None


class FeedUpdater:
    def __init__(self, http: HttpClient) -> None:
        self.http = http
        self._locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()

    async def _record(self, source: dict, status: str, **kwargs):
        write = asyncio.create_task(asyncio.to_thread(
            repo.record_source_check, source["id"], status,
            expected_url=source["url"], expected_kind=source["kind"],
            expected_enabled=bool(source["enabled"]),
            expected_added_at=source.get("added_at"),
            expected_updated_at=source.get("updated_at"), **kwargs))
        try:
            return await asyncio.shield(write)
        except asyncio.CancelledError:
            return await write

    async def check(self, source_id: int, *, next_check: float | None = None) -> CheckResult:
        lock = self._locks.setdefault(source_id, asyncio.Lock())
        async with lock:
            return await self._check(source_id, next_check)

    async def _check(self, source_id: int, next_check: float | None) -> CheckResult:
        source = await asyncio.to_thread(repo.get_source, source_id)
        if source is None:
            return CheckResult(source_id, "missing")
        platform = get_platform(source["kind"])
        if platform is None:
            return await self._error(source, "unsupported source type", next_check)
        try:
            url = urlsplit(source["url"])
            valid_url = (url.scheme in ("http", "https") and bool(url.hostname)
                         and url.username is None and url.password is None
                         and (url.port is None or url.port >= 1)
                         and not any(c.isspace() or ord(c) < 32 or ord(c) == 127
                                     for c in source["url"]))
        except ValueError:
            valid_url = False
        if not valid_url:
            return await self._error(source, "invalid RSS URL", next_check)

        # Credentials belong to the feed origin only. Never forward them to
        # fixed third-party API hosts used by JSON platform handlers, and never
        # send Basic Auth over plain HTTP.
        options = await asyncio.to_thread(repo.get_source_options, source_id)
        auth_headers = {}
        if platform.fetch == FEED and url.scheme == "https":
            if options.get("credential_error") and options.get("username"):
                return await self._error(source, "invalid feed credentials", next_check)
            auth_headers = basic_auth_headers(options.get("username") or "",
                                              options.get("password") or "")
        dedup = bool(SETTINGS.get("cross_feed_dedup", False))
        handler_kwargs = {"headers": auth_headers} if auth_headers else {}

        if platform.fetch == JSON:
            try:
                feed = await platform.handler.fetch(self.http, source["url"],
                                                    **handler_kwargs)
            except HandlerError as exc:
                return await self._error(source, str(exc), next_check)
            except Exception:
                exception("Unhandled error while checking source %s", source_id)
                return await self._error(source, "invalid API response", next_check)
            inserted = await self._record(
                source, "ok", items=feed.items, title=feed.title,
                next_check=next_check, cross_feed_dedup=dedup,
                meta_updates=feed.meta_updates)
            if inserted is None:
                return CheckResult(source_id, "discarded")
            return CheckResult(source_id, "ok", inserted)

        fetch_kwargs = {
            "etag": source["etag"], "last_modified": source["last_modified"],
            **handler_kwargs,
        }
        response = await self.http.fetch(source["url"], **fetch_kwargs)
        content_type = response.headers.get("content-type", "")
        if response.error:
            return await self._error(source, response.error, next_check)
        if response.not_modified:
            inserted = await self._record(
                source, "not_modified", etag=response.etag,
                last_modified=response.last_modified, next_check=next_check)
            return CheckResult(source_id, "not_modified" if inserted is not None else "discarded")
        if not response.ok:
            return await self._error(source, f"HTTP {response.status}", next_check)

        try:
            feed = await asyncio.to_thread(parse_feed, response.body, response.url,
                                           content_type)
        except FeedParseError as exc:
            return await self._error(source, str(exc), next_check)

        inserted = await self._record(
            source, "ok", items=feed.items, title=feed.title,
            etag=response.etag, last_modified=response.last_modified, next_check=next_check,
            cross_feed_dedup=dedup)
        if inserted is None:
            return CheckResult(source_id, "discarded")
        return CheckResult(source_id, "ok", inserted)

    async def _error(self, source: dict, error: str, next_check: float | None) -> CheckResult:
        source_id = source["id"]
        inserted = await self._record(
            source, "error", error=error, next_check=next_check)
        if inserted is None:
            return CheckResult(source_id, "discarded")
        return CheckResult(source_id, "error", error=error)
