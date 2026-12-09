"""Parse RSS 2.0 and Atom feeds without fetching any resources."""
from __future__ import annotations

import calendar
import html
import html.entities
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

import feedparser

from app.parsers.youtube import is_youtube_feed, youtube_video_id
from app.utils.encoding import decode_body
from app.utils.sanitize import sanitize_html, strip_tags


MAX_FEED_ITEMS = 1000


@dataclass
class ParsedFeed:
    title: str
    items: list[dict]
    meta_updates: dict[str, str] = field(default_factory=dict)


class FeedParseError(ValueError):
    """The input is not a well-formed, supported feed."""


_ENTITY = re.compile(r"&([A-Za-z][A-Za-z0-9]+);")
_XML_ENCODING = re.compile(
    r'(<\?xml[^>]*?)\s+encoding\s*=\s*(["\'])[^"\']+\2', re.I | re.S)


def normalize_xml(body: bytes, content_type: str = "", declared: str | None = None) -> bytes:
    """Normalize a feed to UTF-8 XML bytes ElementTree can always parse."""
    text = decode_body(body, content_type or "application/xml", declared=declared)
    text = _XML_ENCODING.sub(r"\1", text, count=1)

    def replace(match: re.Match) -> str:
        name = match.group(1)
        if name in {"amp", "lt", "gt", "quot", "apos"}:
            return match.group(0)
        value = html.entities.html5.get(name + ";")
        if value is None:
            return match.group(0)
        return "".join(f"&#{ord(char)};" for char in value)

    return _ENTITY.sub(replace, text).encode("utf-8")


def http_url(value: str, base_url: str = "") -> str:
    """Return an absolute HTTP(S) URL, or an empty string for unsafe links."""
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        url = urljoin(base_url, value.strip()) if base_url else value.strip()
        parts = urlsplit(url)
        if (parts.scheme.lower() not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None
                or (parts.port is not None and parts.port < 1)
                or any(char.isspace() or ord(char) < 32 or ord(char) == 127
                       for char in url)):
            return ""
    except ValueError:
        return ""
    return url


def _article_url(entry: dict, base_url: str, is_rss: bool) -> str:
    alternatives = []
    for link in entry.get("links", []):
        if (link.get("rel") or "alternate").lower() != "alternate":
            continue
        url = http_url(link.get("href") or "", base_url)
        if url:
            media_type = (link.get("type") or "").lower().split(";", 1)[0].strip()
            alternatives.append((media_type not in {"text/html", "application/xhtml+xml"}, url))
    if alternatives:
        return min(alternatives, key=lambda item: item[0])[1]

    # RSS GUIDs are permalinks by default; Atom IDs are identifiers, not links.
    if is_rss and entry.get("guidislink"):
        return http_url(entry.get("id", ""), base_url)
    return ""


def _published(entry: dict) -> float | None:
    for field in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed = entry.get(field)
        if parsed is not None:
            try:
                return float(calendar.timegm(parsed))
            except (TypeError, ValueError, OverflowError):
                continue
    return None


def _summary(entry: dict) -> str:
    candidates = list(entry.get("content", []))
    if entry.get("summary"):
        detail = entry.get("summary_detail", {})
        candidates.append({"value": entry["summary"], "type": detail.get("type", "text/html")})
    for content in candidates:
        value = content.get("value", "")
        media_type = (content.get("type") or "text/plain").lower().split(";", 1)[0].strip()
        if not isinstance(value, str) or not value.strip():
            continue
        if media_type in {"text/html", "application/xhtml+xml"}:
            return sanitize_html(value)
        if media_type.startswith("text/"):
            return sanitize_html(html.escape(value))
    return ""


def _youtube_media_summary(entry: dict, xml_entry: ElementTree.Element) -> str:
    # Original XML preserves literal text that feedparser can reinterpret as HTML.
    description = xml_entry.find(
        "{http://search.yahoo.com/mrss/}group/{http://search.yahoo.com/mrss/}description"
    )
    summary = sanitize_html(html.escape("".join(description.itertext()))) if description is not None else ""
    for thumbnail in entry.get("media_thumbnail", []):
        url = thumbnail.get("url", "")
        if not http_url(url) or url != url.strip():
            continue
        try:
            parts = urlsplit(url)
            # Match image_cache.safe_image_url without importing its Qt classes.
            if (parts.username is not None or parts.password is not None
                    or (parts.port is not None and parts.port < 1)):
                continue
        except ValueError:
            continue
        image = sanitize_html(f'<img src="{html.escape(url, quote=True)}">')
        return summary + ("<br>" if summary else "") + image
    return summary


def _enclosure(entry: dict, base_url: str) -> tuple[str, str]:
    """Return the first safe media enclosure URL and its MIME type."""
    for candidate in entry.get("enclosures") or []:
        if not isinstance(candidate, dict):
            continue
        url = http_url(candidate.get("href") or candidate.get("url") or "", base_url)
        if url:
            return url, str(candidate.get("type") or "").strip()
    return "", ""


def _title(data: dict) -> str:
    value = data.get("title", "") or ""
    detail = data.get("title_detail", {})
    if detail.get("type") in {"text/html", "application/xhtml+xml"}:
        value = strip_tags(value)
    return value.strip()


def _is_stream(entry: dict, base_url: str, url: str) -> bool:
    status = entry.get("yt_live_broadcast_content") or entry.get("livebroadcastcontent")
    if isinstance(status, str) and status.strip().lower() in {"live", "upcoming"}:
        return True
    # YouTube live/upcoming events are often surfaced via specific event metadata;
    # keep detection conservative to avoid misclassifying regular videos.
    if is_youtube_feed(base_url) and youtube_video_id(url):
        event_type = entry.get("yt_video_type") or entry.get("video_type")
        if isinstance(event_type, str) and event_type.strip().lower() in {"live", "upcoming"}:
            return True
    return False


def parse_feed(body: bytes, base_url: str = "", content_type: str = "") -> ParsedFeed:
    """Parse RSS 2.0 or Atom 1.0 without fetching resources."""
    if not isinstance(body, bytes):
        raise FeedParseError("Feed content must be bytes")

    safe_base = http_url(base_url)
    headers = {"content-location": safe_base,
               "content-type": content_type or "application/xml"} if safe_base else None
    parsed = feedparser.parse(body, response_headers=headers)
    version = parsed.get("version")
    if version not in {"rss20", "atom10"}:
        raise FeedParseError("Unsupported feed format")
    try:
        root = ElementTree.fromstring(
            normalize_xml(body, content_type, declared=parsed.get("encoding")))
    except (ElementTree.ParseError, ValueError, LookupError) as exc:
        raise FeedParseError("Feed content is not well-formed XML") from exc

    is_rss = root.tag == "rss" and root.get("version") == "2.0" and root.find("channel") is not None
    is_atom = root.tag == "{http://www.w3.org/2005/Atom}feed"
    if not (is_rss or is_atom):
        raise FeedParseError("Unsupported feed format")
    if version != ("rss20" if is_rss else "atom10"):
        raise FeedParseError("Unable to parse supported feed format")

    youtube_entries = (root.findall("{http://www.w3.org/2005/Atom}entry")
                       if is_atom and is_youtube_feed(base_url) else [])
    items = []
    for index, entry in enumerate(parsed.entries[:MAX_FEED_ITEMS]):
        url = _article_url(entry, safe_base, is_rss)
        enclosure_url, enclosure_type = _enclosure(entry, safe_base)
        summary = _summary({"summary": entry.get("summary", ""),
                            "summary_detail": entry.get("summary_detail", {})})
        full_text = _summary({"content": entry.get("content", [])})
        if index < len(youtube_entries) and youtube_video_id(url):
            xml_entry = youtube_entries[index]
            normal_summary = xml_entry.find("{http://www.w3.org/2005/Atom}summary")
            normal_content = xml_entry.find("{http://www.w3.org/2005/Atom}content")
            if ((normal_summary is None or not "".join(normal_summary.itertext()).strip())
                    and (normal_content is None or not full_text)):
                summary = _youtube_media_summary(entry, xml_entry)
                # feedparser can synthesize full content from a media announcement.
                if normal_content is None:
                    full_text = ""
        items.append({
            "guid": entry.get("id", "") or "",
            "url": url,
            "title": _title(entry),
            "author": entry.get("author", "") or "",
            "published": _published(entry),
            "summary": summary,
            "full_text": full_text,
            "is_stream": _is_stream(entry, base_url, url),
            "enclosure_url": enclosure_url,
            "enclosure_type": enclosure_type,
        })
    return ParsedFeed(title=_title(parsed.feed), items=items)
