"""Rutube handler: public channel videos API, no keys.

GETs ``rutube.ru/api/video/person/<id>/?format=json``; every returned video
becomes an entry, live broadcasts are marked as streams. If the endpoint stops
responding or changes shape, the handler raises and the platform stays out of
the updater until the API is fixed (no stubs per the approved matrix).
"""
from __future__ import annotations

import html
import json
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.core.i18n import tr
from app.parsers.handlers import HandlerError, check_response, iso_timestamp
from app.parsers.platforms import rutube_person_id
from app.parsers.rss_parser import ParsedFeed

_API_URL = "https://rutube.ru/api/video/person/{person_id}/?format=json"
_MAX_PAGES = 5
_MAX_ITEMS = 200
_SUMMARY_CHARS = 500


def _next_url(value: object, current: str) -> str | None:
    if type(value) is int and value > 0:
        parts = urlsplit(current)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query["page"] = str(value)
        query.setdefault("format", "json")
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))
    if not isinstance(value, str) or not value:
        return None
    try:
        current_parts = urlsplit(current)
        parts = urlsplit(value)
        if (parts.scheme != "https" or parts.hostname not in {"rutube.ru", "www.rutube.ru"}
                or parts.username is not None or parts.password is not None or parts.port is not None):
            return None
        if parts.path != current_parts.path:
            return None
    except ValueError:
        return None
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.setdefault("format", "json")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _published(entry: dict) -> float | None:
    # The API ships "publication_ts" (naive ISO, no zone); "created_ts" is the
    # upload time fallback. Epoch zero is a valid timestamp, unlike None.
    published = iso_timestamp(entry.get("publication_ts"))
    if published is not None:
        return published
    return iso_timestamp(entry.get("created_ts"))


def _summary(description) -> str:
    if not isinstance(description, str) or not description.strip():
        return ""
    text = html.escape(description.strip()[:_SUMMARY_CHARS])
    return text


def _is_live(entry: dict) -> bool:
    # "is_on_air" marks a broadcast running right now; "is_livestream" alone
    # also matches recordings of finished streams, which are not streams.
    return bool(entry.get("is_on_air"))


async def fetch(http, url: str, headers: dict | None = None) -> ParsedFeed:
    person_id = rutube_person_id(url)
    if person_id is None:
        raise HandlerError("invalid rutube channel URL")

    items = []
    author_name = None
    name = None
    seen_items: set[str] = set()
    next_url = _API_URL.format(person_id=person_id)
    seen_urls: set[str] = {next_url}
    for _ in range(_MAX_PAGES):
        response = await http.fetch(next_url, headers=headers)
        check_response(response)
        try:
            data = json.loads(response.body)
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise HandlerError("invalid rutube API response")

        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            raise HandlerError("invalid rutube API response")
        if isinstance(data, dict) and not name:
            name = data.get("name")

        for entry in results:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            entry_id = str(entry["id"])
            if entry_id in seen_items:
                continue
            seen_items.add(entry_id)
            author = entry.get("author")
            if author_name is None and isinstance(author, dict):
                author_name = author.get("name")
            items.append({
                "guid": f"rutube:{entry_id}",
                "url": f"https://rutube.ru/video/{entry_id}/",
                "title": str(entry.get("title") or entry_id),
                "published": _published(entry),
                "summary": _summary(entry.get("description")),
                "full_text": "",
                "is_stream": _is_live(entry),
            })
            if len(items) >= _MAX_ITEMS:
                break
        if len(items) >= _MAX_ITEMS or not isinstance(data, dict):
            break
        candidate = _next_url(data.get("next"), next_url)
        if not candidate or candidate == next_url or candidate in seen_urls:
            break
        seen_urls.add(candidate)
        next_url = candidate

    name = name or author_name
    return ParsedFeed(title=str(name) if name else tr("rutube_channel", id=person_id), items=items)
