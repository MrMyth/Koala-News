"""Built-in Twitch Drops source (new campaigns + drops on tracked channels).

Uses the third-party, key-less TTVDrops catalog and the existing anonymous
Twitch stream query. No Twitch account or token is involved. The source is
created by the application itself and is only switchable in settings.
"""
from __future__ import annotations

import asyncio
import html
import json
from urllib.parse import quote, urlencode

from app.parsers.handlers import HandlerError, check_response, iso_timestamp
from app.parsers.handlers import twitch
from app.parsers.platforms import twitch_login
from app.parsers.rss_parser import ParsedFeed

_API_BASE = "https://ttvdrops.lovinator.space/api/v1/twitch"
_CAMPAIGNS_URL = f"{_API_BASE}/campaigns/"
_CHANNELS_URL = f"{_API_BASE}/channels/"
_PAGE_SIZE = 100
_MAX_PAGES = 3
_MAX_CHANNELS = 10
# The catalog may index a campaign shortly before it becomes visible; a small
# overlap keeps those first reports without spamming old campaigns.
_GRACE_SECONDS = 2 * 60 * 60
# The public API asks for at most one request per second. Tests set this to 0.
_API_DELAY = 1.0


def _summary(text: object, limit: int = 300) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) > limit:
        clean = clean[:limit - 1] + "…"
    return html.escape(clean)


async def _get_json(http, url: str) -> dict:
    if _API_DELAY:
        await asyncio.sleep(_API_DELAY)
    response = await http.fetch(url)
    check_response(response)
    try:
        payload = json.loads(response.body)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise HandlerError("invalid drops API response")
    if not isinstance(payload, dict):
        raise HandlerError("invalid drops API response")
    return payload


def _campaign_item(campaign: dict) -> dict | None:
    campaign_id = str(campaign.get("twitch_id") or "")
    if not campaign_id:
        return None
    game = campaign.get("game") if isinstance(campaign.get("game"), dict) else {}
    game_name = str(game.get("display_name") or game.get("name") or "").strip()
    name = str(campaign.get("name") or "").strip()
    title = f"{game_name}: {name}" if game_name else (name or "Twitch Drops")
    details = str(campaign.get("details_url") or "").strip()
    url = details if details.startswith(("https://", "http://")) else \
        "https://www.twitch.tv/drops/campaigns"
    return {
        "guid": f"twitch_drops:campaign:{campaign_id}",
        "url": url,
        "title": title[:300],
        "published": (iso_timestamp(campaign.get("added_at"))
                      or iso_timestamp(campaign.get("start_at"))),
        "summary": _summary(campaign.get("description") or name),
        "full_text": "",
    }


async def _new_campaigns(http, since: float) -> list[dict]:
    items: list[dict] = []
    for page in range(1, _MAX_PAGES + 1):
        query = urlencode({"page": page, "page_size": _PAGE_SIZE})
        payload = await _get_json(http, f"{_CAMPAIGNS_URL}?{query}")
        batch = payload.get("items")
        if not isinstance(batch, list):
            raise HandlerError("invalid drops campaign list")
        fresh = [campaign for campaign in batch
                 if isinstance(campaign, dict)
                 and (iso_timestamp(campaign.get("added_at")) or 0) >= since]
        items.extend(item for campaign in fresh
                     if (item := _campaign_item(campaign)) is not None)
        if len(batch) < _PAGE_SIZE or not fresh:
            break
    return items


async def _live_drop_items(http) -> list[dict]:
    """Report active drop campaigns on tracked Twitch channels that are live."""
    from app.database import repo  # imported lazily to avoid a repo/platform cycle

    sources = [source for source in repo.list_sources(include_hidden=True)
               if source.get("kind") == "twitch" and source.get("enabled", 1)]
    items: list[dict] = []
    for source in sources[:_MAX_CHANNELS]:
        login = twitch_login(str(source.get("url") or ""))
        if login is None:
            continue
        try:
            status = await twitch.fetch(http, str(source["url"]))
        except HandlerError:
            continue
        if not status.items:
            continue
        stream = status.items[0]
        stream_id = str(stream.get("guid") or "").removeprefix("twitch:")

        try:
            search = await _get_json(
                http, f"{_CHANNELS_URL}?{urlencode({'search': login})}")
            candidates = search.get("items") if isinstance(search.get("items"), list) else []
            channel = next(
                (entry for entry in candidates
                 if isinstance(entry, dict)
                 and str(entry.get("name") or "").casefold() == login.casefold()),
                None)
            if channel is None:
                continue
            channel_id = str(channel.get("twitch_id") or "")
            if not channel_id:
                continue
            detail = await _get_json(
                http, f"{_CHANNELS_URL}{quote(channel_id, safe='')}/")
        except HandlerError:
            continue
        campaigns = detail.get("campaigns")
        active = [campaign for campaign in (campaigns if isinstance(campaigns, list) else [])
                  if isinstance(campaign, dict) and campaign.get("status") == "active"]
        if not active:
            continue
        names = ", ".join(str(campaign.get("name") or "").strip()
                          for campaign in active[:3] if campaign.get("name"))
        ids = "-".join(str(campaign.get("twitch_id") or "") for campaign in active)
        items.append({
            "guid": f"twitch_drops:live:{stream_id}:{ids}",
            "url": str(source["url"]),
            "title": f"{login}: {names}" if names else str(stream.get("title") or login),
            "published": stream.get("published"),
            "summary": _summary(" · ".join(
                str(campaign.get("description") or campaign.get("name") or "")
                for campaign in active[:3])),
            "full_text": "",
            "is_stream": True,
        })
    return items


async def fetch(http, url: str, headers: dict | None = None) -> ParsedFeed:
    from app.database import repo  # same lazy import as above

    source = repo.get_source_by_url(url)
    since = (source.get("added_at") if source else None) or 0
    if isinstance(since, str):
        since = iso_timestamp(since) or 0
    since = max(0.0, float(since) - _GRACE_SECONDS)

    campaign_error: HandlerError | None = None
    try:
        items = await _new_campaigns(http, since)
    except HandlerError as exc:
        items = []
        campaign_error = exc
    try:
        live_items = await _live_drop_items(http)
    except Exception:
        # Tracked-channel checks are best effort; the global campaign feed must
        # still work if the channel catalog is temporarily unavailable.
        live_items = []
    if campaign_error is not None and not live_items:
        raise campaign_error
    return ParsedFeed(title="Twitch Drops", items=items + live_items)
