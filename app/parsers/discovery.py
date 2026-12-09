"""Autodiscovery: turn a pasted page URL into feed subscription candidates.

The network work runs on one :class:`~app.services.http_client.HttpClient`
(keep-alive reused across requests). Known platforms convert without network;
unknown pages are fetched once and inspected for RSS/Atom ``<link>`` tags.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from lxml import html as lxml_html

from app.parsers.platforms import (
    FEED, Candidate, convert_url, detect_platform, get_platform,
)
from app.parsers.rss_parser import FeedParseError, parse_feed
from app.services.http_client import HttpClient

PAGE_MAX_BYTES = 1 * 1024 * 1024
PREVIEW_MAX_BYTES = 512 * 1024
MAX_CANDIDATES = 10
PREVIEW_ITEMS = 5

_YT_CHANNEL_ID = re.compile(r'"channelId":"(UC[A-Za-z0-9_-]{22})"')
_FEED_LINK_TYPES = {"application/rss+xml", "application/atom+xml"}
_YT_HANDLE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}


def _absolute_http_url(href: str, base_url: str) -> str:
    if not isinstance(href, str) or not href.strip():
        return ""
    try:
        url = urljoin(base_url, href.strip())
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None
                or (parts.port is not None and parts.port < 1)
                or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url)):
            return ""
    except ValueError:
        return ""
    return url


def _link_candidates(body: bytes, base_url: str) -> list[Candidate]:
    """Extract <link rel="alternate"> feed references from an HTML page."""
    try:
        document = lxml_html.fromstring(body)
    except Exception:
        return []
    seen: set[str] = set()
    candidates: list[Candidate] = []
    for link in document.iter("link"):
        rel = (link.get("rel") or "").strip().lower()
        if rel != "alternate":
            continue
        mime = (link.get("type") or "").split(";", 1)[0].strip().lower()
        if mime not in _FEED_LINK_TYPES:
            continue
        url = _absolute_http_url(link.get("href") or "", base_url)
        if not url or url in seen:
            continue
        seen.add(url)
        candidates.append(Candidate("rss", url, (link.get("title") or "").strip()))
        if len(candidates) >= MAX_CANDIDATES:
            break
    return candidates


async def _youtube_handle_candidates(http: HttpClient, url: str) -> list[Candidate]:
    """Resolve a youtube.com/@handle page to its channel feed (one fetch)."""
    response = await http.fetch(url, max_bytes=PAGE_MAX_BYTES)
    if not response.ok:
        return []
    match = _YT_CHANNEL_ID.search(response.body.decode("utf-8", errors="ignore"))
    if match is None:
        return []
    channel = match.group(1)
    return [Candidate("youtube",
                      f"https://www.youtube.com/feeds/videos.xml?channel_id={channel}")]


async def _preview(http: HttpClient, candidates: list[Candidate],
                   is_cancelled=None) -> list[Candidate]:
    """Trial-fetch feed candidates to confirm them and fill in titles."""
    confirmed: list[Candidate] = []
    for candidate in candidates[:MAX_CANDIDATES]:
        if is_cancelled is not None and is_cancelled():
            return confirmed
        platform = get_platform(candidate.kind)
        if platform is None or platform.fetch != FEED:
            confirmed.append(candidate)   # JSON platform: verified during checks
            continue
        response = await http.fetch(candidate.url, max_bytes=PREVIEW_MAX_BYTES)
        if not response.ok:
            continue
        try:
            feed = parse_feed(response.body, response.url,
                              response.headers.get("content-type", ""))
        except FeedParseError:
            continue
        confirmed.append(Candidate(candidate.kind, candidate.url,
                                   feed.title or candidate.title,
                                   tuple(item["title"] for item in feed.items[:PREVIEW_ITEMS]),
                                   not feed.items))
    return confirmed[:MAX_CANDIDATES]


async def discover(http: HttpClient, url: str, is_cancelled=None) -> list[Candidate]:
    """Return subscription candidates for any pasted URL (no exceptions).

    Known platforms convert without network; everything else is fetched and
    inspected as a feed or as an HTML page with feed links.
    """
    url = url.strip() if isinstance(url, str) else ""
    if not url or (is_cancelled is not None and is_cancelled()):
        return []

    try:
        parsed = urlsplit(url)
    except ValueError:
        return []
    if parsed.hostname in _YT_HANDLE_HOSTS and parsed.path.startswith("/@"):
        candidates = await _youtube_handle_candidates(http, url)
    else:
        candidates = convert_url(url)
    if candidates:
        return await _preview(http, candidates, is_cancelled)

    if is_cancelled is not None and is_cancelled():
        return []
    # Unknown page: fetch it and check whether it is itself a feed.
    response = await http.fetch(url, max_bytes=PAGE_MAX_BYTES)
    if not response.ok:
        return []
    try:
        feed = parse_feed(response.body, response.url,
                          response.headers.get("content-type", ""))
    except FeedParseError:
        feed = None
    if feed is not None:
        kind = detect_platform(response.url)
        return [Candidate(kind, response.url, feed.title,
                          tuple(item["title"] for item in feed.items[:PREVIEW_ITEMS]),
                          not feed.items)]

    link_candidates = _link_candidates(response.body, response.url)
    if not link_candidates:
        return []
    return await _preview(http, link_candidates)
