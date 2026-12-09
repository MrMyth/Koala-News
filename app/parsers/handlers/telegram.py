"""Telegram handler: public channel preview pages (t.me/s/<channel>), no keys.

Telegram exposes recent messages of public channels on their preview page
without authorization. The page is parsed with lxml; private or missing
channels simply have no message wrappers and raise :class:`HandlerError`.
"""
from __future__ import annotations

import html
from urllib.parse import urljoin, urlsplit

from lxml import html as lxml_html

from app.core.i18n import tr
from app.parsers.handlers import HandlerError, check_response, iso_timestamp
from app.parsers.platforms import telegram_channel
from app.parsers.rss_parser import ParsedFeed

_PREVIEW_URL = "https://t.me/s/{channel}"
_MAX_PAGES = 5
_MAX_ITEMS = 200
_PREVIEW_PAGE_SIZE = 20
_TITLE_CHARS = 90
_SUMMARY_CHARS = 2000


def _safe_link(value: str) -> bool:
    """Reject non-HTTP, credential-bearing or control-character item links."""
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return (parts.scheme in ("http", "https") and bool(parts.hostname)
            and parts.username is None and parts.password is None
            and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value))

_WRAP_XPATH = ("//div[contains(concat(' ', normalize-space(@class), ' '), "
               "' tgme_widget_message_wrap ')]")
_DATE_XPATH = (".//a[contains(concat(' ', normalize-space(@class), ' '), "
               "' tgme_widget_message_date ')]/@href")
_TEXT_XPATH = (".//div[contains(concat(' ', normalize-space(@class), ' '), "
               "' tgme_widget_message_text ')]")
_TITLE_XPATH = ("//div[contains(concat(' ', normalize-space(@class), ' '), "
                "' tgme_page_title ')]")


def _node_text(node) -> str:
    """Text of a message node, keeping <br> as a line break."""
    parts: list[str] = []
    for piece in node.iter():
        if piece is node:
            if piece.text:
                parts.append(piece.text)
            continue   # the node's own tail belongs to its parent
        if piece.tag == "br":
            parts.append("\n")
        if piece.text:
            parts.append(piece.text)
        if piece.tail:
            parts.append(piece.tail)
    return "".join(parts).strip()


def _first_text(document, xpath: str) -> str:
    nodes = document.xpath(xpath)
    return _node_text(nodes[0]) if nodes else ""


def _message_id(href: str, fallback: int) -> str:
    tail = href.rstrip("/").rsplit("/", 1)[-1]
    return tail if tail.isdigit() else str(fallback)


async def fetch(http, url: str, headers: dict | None = None) -> ParsedFeed:
    channel = telegram_channel(url)
    if channel is None:
        raise HandlerError("invalid telegram channel URL")

    preview_url = _PREVIEW_URL.format(channel=channel)
    page_url = preview_url
    items = []
    seen_items: set[str] = set()
    name = ""
    for _ in range(_MAX_PAGES):
        response = await http.fetch(page_url, headers=headers)
        check_response(response)
        try:
            document = lxml_html.fromstring(response.body)
        except Exception:
            raise HandlerError("invalid telegram page")

        wraps = document.xpath(_WRAP_XPATH)
        if not wraps:
            if not items:
                raise HandlerError("channel is not public or has no messages")
            break
        if not name:
            name = _first_text(document, _TITLE_XPATH)
            if not name:
                meta = document.xpath("//meta[@property='og:title']/@content")
                name = meta[0] if meta else ""

        oldest_id = None
        for index, wrap in enumerate(wraps, 1):
            links = wrap.xpath(_DATE_XPATH) or wrap.xpath(".//a[@href][.//time]/@href")
            href = urljoin(preview_url, links[0]) if links else ""
            if href and not _safe_link(href):
                href = ""
            message_id = _message_id(href, index)
            post_tail = str(wrap.get("data-post") or "").rsplit("/", 1)[-1]
            if (not href or message_id == str(index)) and post_tail.isdigit():
                message_id = post_tail
            guid = f"telegram:{channel}:{message_id}"
            if message_id.isdigit():
                oldest_id = int(message_id) if oldest_id is None else min(oldest_id, int(message_id))
            if guid in seen_items:
                continue
            seen_items.add(guid)
            times = wrap.xpath(".//time[@datetime]/@datetime")
            published = iso_timestamp(times[0]) if times else None
            text_nodes = wrap.xpath(_TEXT_XPATH)
            text = _node_text(text_nodes[0]) if text_nodes else ""
            first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
            title = first_line[:_TITLE_CHARS] or tr("telegram_post", id=message_id)
            if len(first_line) > _TITLE_CHARS:
                title += "…"
            items.append({
                "guid": guid,
                "url": href or f"https://t.me/{channel}/{message_id}",
                "title": title,
                "published": published,
                "summary": html.escape(text[:_SUMMARY_CHARS]),
                "full_text": "",
                "is_stream": False,
            })
            if len(items) >= _MAX_ITEMS:
                break
        if len(items) >= _MAX_ITEMS or len(wraps) < _PREVIEW_PAGE_SIZE or oldest_id is None:
            break
        next_url = f"{preview_url}?before={oldest_id}"
        if next_url == page_url:
            break
        page_url = next_url

    return ParsedFeed(title=name.strip() or channel, items=items)
