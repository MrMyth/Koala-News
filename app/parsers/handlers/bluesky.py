"""Bluesky handler: public AppView reads without keys or accounts.

Profile posts and custom feeds are read from ``public.api.bsky.app`` with
``app.bsky.feed.getAuthorFeed`` / ``getFeed``. Only public posts are requested;
no authentication, token or user account is involved.
"""
from __future__ import annotations

import html
import json
from urllib.parse import urlencode

from app.core.i18n import tr
from app.parsers.handlers import HandlerError, check_response, iso_timestamp
from app.parsers.platforms import bluesky_target
from app.parsers.rss_parser import ParsedFeed

_API = "https://public.api.bsky.app/xrpc/"
_METHODS = {"actor": "app.bsky.feed.getAuthorFeed", "feed": "app.bsky.feed.getFeed"}
_LIMIT = 40
_MAX_PAGES = 5
_MAX_ITEMS = 200
_TITLE_CHARS = 90
_SUMMARY_CHARS = 2000


def _title(text: str, fallback: str) -> str:
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    if not line:
        return fallback
    return line[:_TITLE_CHARS] + ("…" if len(line) > _TITLE_CHARS else "")


async def fetch(http, url: str, headers: dict | None = None) -> ParsedFeed:
    target = bluesky_target(url)
    if target is None:
        raise HandlerError("invalid bluesky profile or feed URL")
    kind, value = target
    items = []
    title = ""
    cursor = None
    seen_cursors: set[str] = set()
    seen_items: set[str] = set()
    for _ in range(_MAX_PAGES):
        params = {("actor" if kind == "actor" else "feed"): value, "limit": str(_LIMIT)}
        if cursor:
            params["cursor"] = cursor
        endpoint = _API + _METHODS[kind] + "?" + urlencode(params)
        response = await http.fetch(endpoint, headers={"Accept": "application/json",
                                                       **(headers or {})})
        check_response(response)
        try:
            data = json.loads(response.body)
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise HandlerError("invalid bluesky API response")

        entries = data.get("feed") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise HandlerError("bluesky response has no feed")

        for entry in entries:
            post = entry.get("post") if isinstance(entry, dict) else None
            if not isinstance(post, dict):
                continue
            author = post.get("author") if isinstance(post.get("author"), dict) else {}
            record = post.get("record") if isinstance(post.get("record"), dict) else {}
            handle = str(author.get("handle") or "").strip()
            uri = str(post.get("uri") or "")
            if not handle or not uri or uri in seen_items:
                continue
            seen_items.add(uri)
            text = str(record.get("text") or "").strip()
            if not title and kind == "actor":
                title = str(author.get("displayName") or handle)
            rkey = uri.rsplit("/", 1)[-1]
            items.append({
                "guid": uri,
                "url": f"https://bsky.app/profile/{handle}/post/{rkey}",
                "title": _title(text, tr("bluesky_post", id=rkey)),
                "author": handle,
                "published": (iso_timestamp(record.get("createdAt"))
                              or iso_timestamp(post.get("indexedAt"))),
                "summary": html.escape(text[:_SUMMARY_CHARS]),
                "full_text": "",
                "is_stream": False,
            })
            if len(items) >= _MAX_ITEMS:
                break
        if len(items) >= _MAX_ITEMS or not isinstance(data, dict):
            break
        next_cursor = data.get("cursor")
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    return ParsedFeed(title=title or value.rsplit("/", 1)[-1], items=items)
