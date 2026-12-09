"""Twitch handler: anonymous GraphQL read access to public channel status.

POSTs one query to ``gql.twitch.tv/gql`` with the public web-client ID
(read-only, anonymous, no user tokens) and returns either a single live-stream
entry or an empty feed when the channel is offline.
"""
from __future__ import annotations

import html
import json

from app.parsers.handlers import HandlerError, check_response, iso_timestamp
from app.parsers.platforms import twitch_login
from app.parsers.rss_parser import ParsedFeed

_GQL_URL = "https://gql.twitch.tv/gql"
# Public identifier of the twitch.tv web client; grants anonymous read-only
# access to public data only (approved platform matrix, 2026-11-18).
_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"

_QUERY = """
query StreamStatus($login: String!) {
  user(login: $login) {
    displayName
    stream {
      id
      title
      viewersCount
      createdAt
      game { name }
    }
  }
}
"""


async def fetch(http, url: str, headers: dict | None = None) -> ParsedFeed:
    login = twitch_login(url)
    if login is None:
        raise HandlerError("invalid twitch channel URL")

    response = await http.post_json(
        _GQL_URL, {"query": _QUERY, "variables": {"login": login}},
        headers={"Client-ID": _CLIENT_ID, **(headers or {})})
    check_response(response)
    try:
        data = json.loads(response.body)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise HandlerError("invalid twitch API response")

    payload = data.get("data") if isinstance(data, dict) else None
    user = payload.get("user") if isinstance(payload, dict) else None
    if not isinstance(user, dict):
        raise HandlerError("twitch channel not found")

    stream = user.get("stream")
    items = []
    if isinstance(stream, dict) and stream.get("id"):
        raw_game = stream.get("game")
        game = raw_game.get("name") if isinstance(raw_game, dict) else None
        summary = html.escape(str(game)) if game else ""
        items.append({
            "guid": f"twitch:{stream['id']}",
            "url": f"https://twitch.tv/{login}",
            "title": str(stream.get("title") or user.get("displayName") or login),
            "published": iso_timestamp(stream.get("createdAt")),
            "summary": summary,
            "full_text": "",
            "is_stream": True,
        })
    return ParsedFeed(title=str(user.get("displayName") or login), items=items)
