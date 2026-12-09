"""Kick handler: public ``api/v2`` channel endpoint (unofficial, no keys).

The endpoint is anonymous but rejects unknown user agents, so requests carry a
browser User-Agent (verified working, 2026-11-18). A live session yields one
stream entry; an offline channel yields an empty feed.
"""
from __future__ import annotations

import json

from app.parsers.handlers import HandlerError, check_response, iso_timestamp
from app.parsers.platforms import kick_slug
from app.parsers.rss_parser import ParsedFeed

_API_URL = "https://kick.com/api/v2/channels/{slug}"
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
                  " (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json",
}


async def fetch(http, url: str, headers: dict | None = None) -> ParsedFeed:
    slug = kick_slug(url)
    if slug is None:
        raise HandlerError("invalid kick channel URL")

    response = await http.fetch(_API_URL.format(slug=slug),
                                headers={**_HEADERS, **(headers or {})})
    check_response(response)
    try:
        data = json.loads(response.body)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise HandlerError("invalid kick API response")

    channel = data.get("channel") if isinstance(data, dict) else None
    if not isinstance(channel, dict):
        raise HandlerError("kick channel not found")

    livestream = channel.get("livestream")
    items = []
    if isinstance(livestream, dict) and livestream.get("id"):
        items.append({
            "guid": f"kick:{livestream['id']}",
            "url": f"https://kick.com/{slug}",
            "title": str(livestream.get("session_title")
                         or channel.get("display_name") or slug),
            "published": iso_timestamp(livestream.get("created_at")),
            "summary": "",
            "full_text": "",
            "is_stream": True,
        })
    name = channel.get("display_name") or channel.get("slug") or slug
    return ParsedFeed(title=str(name), items=items)
