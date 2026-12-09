"""Recognize existing YouTube feed and video URLs without fetching resources."""
from __future__ import annotations

import re
from urllib.parse import SplitResult, parse_qsl, urlsplit


_FEED_HOSTS = {"youtube.com", "www.youtube.com"}
_VIDEO_HOSTS = _FEED_HOSTS | {"m.youtube.com", "music.youtube.com"}
_EMBED_HOSTS = {"youtube-nocookie.com", "www.youtube-nocookie.com"}
_CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
_PLAYLIST_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_USERNAME = re.compile(r"[A-Za-z0-9_-]{1,128}")
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def _youtube_url(url: str) -> SplitResult | None:
    if (not isinstance(url, str) or not url
            or any(char.isspace() or ord(char) < 32 or 127 <= ord(char) <= 159
                   for char in url)
            or "\\" in url):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"}
                or parts.hostname not in _VIDEO_HOSTS | _EMBED_HOSTS | {"youtu.be"}
                or parts.username is not None or parts.password is not None):
            return None
        default_port = 443 if parts.scheme == "https" else 80
        if parts.port not in {None, default_port}:
            return None
        # Reject empty ports and noncanonical authority syntax as well.
        if parts.netloc.lower() not in {parts.hostname, f"{parts.hostname}:{default_port}"}:
            return None
    except ValueError:
        return None
    return parts


def is_youtube_feed(url: str) -> bool:
    """Accept only explicit YouTube Atom feed URLs with one valid selector."""
    parts = _youtube_url(url)
    if (parts is None or parts.hostname not in _FEED_HOSTS
            or parts.path != "/feeds/videos.xml"):
        return False
    selectors = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                 if key in {"channel_id", "playlist_id", "user"}]
    if len(selectors) != 1:
        return False
    key, value = selectors[0]
    pattern = {"channel_id": _CHANNEL_ID, "playlist_id": _PLAYLIST_ID, "user": _USERNAME}[key]
    return pattern.fullmatch(value) is not None


def channel_page_url(feed_url: str) -> str | None:
    """Channel page for a channel_id feed; None for playlists/users."""
    parts = _youtube_url(feed_url)
    if parts is None or parts.hostname not in _FEED_HOSTS or parts.path != "/feeds/videos.xml":
        return None
    channel = [value for key, value in parse_qsl(parts.query, keep_blank_values=True)
               if key == "channel_id"]
    if len(channel) != 1 or _CHANNEL_ID.fullmatch(channel[0]) is None:
        return None
    return f"https://www.youtube.com/channel/{channel[0]}"


# The channel page's og:image is the channel avatar (verified 2026-11-20);
# both attribute orders occur in the wild.
_OG_AVATAR = re.compile(
    r'<meta[^>]+(?:property="og:image"[^>]+content="(https://yt3\.(?:ggpht\.com|googleusercontent\.com)/[^"<]+)"'
    r'|content="(https://yt3\.(?:ggpht\.com|googleusercontent\.com)/[^"<]+)"[^>]+property="og:image")')


def extract_channel_avatar(page_html: str) -> str | None:
    """Channel avatar URL from a channel page's HTML, or None."""
    if not isinstance(page_html, str):
        return None
    match = _OG_AVATAR.search(page_html)
    return match.group(1) or match.group(2) if match else None


def youtube_video_id(url: str) -> str | None:
    """Extract a validated video ID from an explicitly supported HTTP(S) URL."""
    parts = _youtube_url(url)
    if parts is None:
        return None
    video_params = [value for key, value in parse_qsl(parts.query, keep_blank_values=True)
                    if key == "v"]
    if len(video_params) > 1:
        return None
    segments = parts.path.split("/")
    if parts.hostname == "youtu.be":
        video_id = segments[1] if len(segments) == 2 else ""
    elif parts.hostname in _EMBED_HOSTS:
        video_id = segments[2] if len(segments) == 3 and segments[1] == "embed" else ""
    elif parts.path == "/watch":
        video_id = video_params[0] if video_params else ""
    else:
        video_id = (segments[2] if len(segments) == 3
                    and segments[1] in {"shorts", "live", "embed"} else "")
    return video_id if _VIDEO_ID.fullmatch(video_id) else None


def item_video_id(item: dict) -> str | None:
    """Enable video playback only for items whose source kind is YouTube."""
    if not isinstance(item, dict) or item.get("source_kind", "rss") != "youtube":
        return None
    return youtube_video_id(item.get("url", ""))
