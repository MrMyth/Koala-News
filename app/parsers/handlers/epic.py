"""Epic Games Store free-games handler.

Reads the public storefront promotion endpoint without keys or accounts. Current
and upcoming 100%-off promotions are normalized into regular feed items; the
store page URL, localized title and promotion dates are all included.
"""
from __future__ import annotations

import html
import json
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

from app.core.i18n import tr
from app.core.settings import SETTINGS
from app.parsers.handlers import HandlerError, check_response, iso_timestamp
from app.parsers.platforms import EPIC_URL, epic_source
from app.parsers.rss_parser import ParsedFeed
from app.utils.sanitize import sanitize_html

_COUNTRY = "US"
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}")


def _clean(value: object, limit: int = 300) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit].rstrip()


def _timestamp(value: object) -> float | None:
    try:
        return iso_timestamp(value)
    except (OverflowError, OSError):
        return None


def _date(timestamp: float | None) -> str:
    if timestamp is None:
        return ""
    try:
        return datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat()
    except (OSError, OverflowError, ValueError):
        return ""


def _locale() -> str:
    return "ru-RU" if SETTINGS.get("language", "ru") == "ru" else "en-US"


def _summary(description: object, details: str) -> str:
    parts = []
    text = _clean(description, 1200)
    if text:
        parts.append(f"<p>{html.escape(text)}</p>")
    if details:
        parts.append(f"<p>{html.escape(details)}</p>")
    return sanitize_html("".join(parts))


def _offer_windows(element: dict):
    promotions = element.get("promotions")
    if not isinstance(promotions, dict):
        return
    for key in ("promotionalOffers", "upcomingPromotionalOffers"):
        groups = promotions.get(key)
        if not isinstance(groups, list):
            continue
        for group in groups:
            offers = group.get("promotionalOffers") if isinstance(group, dict) else None
            if not isinstance(offers, list):
                continue
            for offer in offers:
                if isinstance(offer, dict):
                    yield offer


def _discount_percent(offer: dict) -> int:
    setting = offer.get("discountSetting")
    if not isinstance(setting, dict):
        return 0
    try:
        return max(0, int(setting.get("discountPercentage", 0) or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _page_slug(element: dict) -> str:
    """First usable storefront slug for an offer element."""
    candidates = [element.get("productSlug"), element.get("urlSlug")]
    for key in ("offerMappings", "catalogNs"):
        value = element.get(key)
        mappings = value.get("mappings") if isinstance(value, dict) else None
        if isinstance(mappings, list):
            candidates.extend(mapping.get("pageSlug") for mapping in mappings
                              if isinstance(mapping, dict))
    for value in candidates:
        if not isinstance(value, str):
            continue
        slug = value.strip()
        if slug.endswith("/home"):
            slug = slug[:-5]
        if _SLUG.fullmatch(slug):
            return slug
    return ""


def _store_url(element: dict) -> str:
    slug = _page_slug(element)
    if slug:
        return f"https://store.epicgames.com/{_locale()}/p/{quote(slug, safe='-._~')}"
    return f"https://store.epicgames.com/{_locale()}/free-games"


def _item(element: dict, offer: dict, now: float) -> dict | None:
    title = _clean(element.get("title"))
    if not title or _discount_percent(offer) > 0:
        return None
    start = _timestamp(offer.get("startDate")) or _timestamp(element.get("viewableDate"))
    end = _timestamp(offer.get("endDate"))
    if end is not None and end <= now:
        return None
    if start is not None and start > now:
        detail = (tr("epic_free_between", start=_date(start), end=_date(end))
                  if end is not None else tr("epic_free_from", date=_date(start)))
    elif end is not None:
        detail = tr("epic_free_until", date=_date(end))
    else:
        detail = tr("epic_free_now")
    url = _store_url(element)
    offer_id = _clean(element.get("id"), 100) or url
    return {
        "guid": f"epic:free:{offer_id}:{int(start) if start is not None else 'unknown'}",
        "url": url,
        "title": _clean(f"{title} - {tr('game_deals_free')}"),
        "author": "",
        "published": start,
        "summary": _summary(element.get("description"), detail),
        "full_text": "",
        "is_stream": False,
        "enclosure_url": "",
        "enclosure_type": "",
    }


def _elements(payload: object) -> list | None:
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    catalog = data.get("Catalog") if isinstance(data, dict) else None
    store = catalog.get("searchStore") if isinstance(catalog, dict) else None
    elements = store.get("elements") if isinstance(store, dict) else None
    return elements if isinstance(elements, list) else None


async def fetch(http, url: str, headers: dict | None = None) -> ParsedFeed:
    if not epic_source(url):
        raise HandlerError("invalid Epic source URL")
    query = urlencode({"locale": _locale(), "country": _COUNTRY,
                       "allowCountries": _COUNTRY})
    response = await http.fetch(
        f"{EPIC_URL}?{query}", headers={"Accept": "application/json", **(headers or {})})
    check_response(response)
    try:
        payload = json.loads(response.body)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise HandlerError("invalid Epic API response") from exc
    elements = _elements(payload)
    if elements is None:
        raise HandlerError("invalid Epic API response")

    now = time.time()
    items: dict[str, dict] = {}
    for element in elements:
        if not isinstance(element, dict):
            continue
        for offer in _offer_windows(element):
            item = _item(element, offer, now)
            if item is not None:
                items.setdefault(item["guid"], item)
    return ParsedFeed(
        title=tr("source_type_epic"),
        items=sorted(items.values(), key=lambda item: item["published"] or 0))
