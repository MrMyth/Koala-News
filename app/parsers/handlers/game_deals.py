"""Keyless game deal and giveaway providers normalized into ParsedFeed items."""
from __future__ import annotations

import html
import io
import json
import math
import re
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from urllib.parse import quote, unquote, urlencode
from xml.etree import ElementTree

from app.core import APP_VERSION
from app.core.i18n import tr
from app.core.settings import SETTINGS
from app.parsers.handlers import HandlerError, check_response, iso_timestamp
from app.parsers.platforms import (
    CHEAPSHARK_DEALS_URL, FREE_TO_KEEP_URL, INDIEGALA_SALES_URL, ITCH_FREE_URL,
    ITCH_SALES_URL, UBISOFT_SALES_URL,
)
from app.parsers.rss_parser import ParsedFeed, http_url, normalize_xml
from app.utils.sanitize import sanitize_html, strip_tags

_GRACE_SECONDS = 2 * 60 * 60
_MAX_ITEMS = 500
_SNAPSHOT_ITEMS = 5000
_BASELINE_VERSION = 1
_MAX_BASELINE_GUIDS = 5000
_CHEAPSHARK_PAGE_SIZE = 60
_SNAPSHOT_CHEAPSHARK_PAGES = 100
# Bound fallback requests when CheapShark omits X-Total-Page-Count.
_MAX_CHEAPSHARK_PAGES = 10
_INDIEGALA_MAX_BYTES = 20 * 1024 * 1024
_MAX_INDIEGALA_PAGES = 50
_MAX_REAL_EXPIRY_SECONDS = 5 * 365 * 24 * 60 * 60
_UBISOFT_PAGE_MAX_BYTES = 4 * 1024 * 1024
_UBISOFT_API_MAX_BYTES = 8 * 1024 * 1024
_UBISOFT_PAGE_SIZE = _MAX_ITEMS
_UBISOFT_MAX_PAGE_SIZE = 1000
_UBISOFT_FIELDS = (
    "objectID", "id", "MasterID", "name", "title", "link", "url", "price",
    "default_price", "promotion_percentage", "sale_price_effective_date",
    "image_link", "product_type", "Platform",
)
_USER_AGENT = f"KoalaNews/{APP_VERSION} (game deals reader)"
_indiegala_page = 1


def _text(element: ElementTree.Element, path: str) -> str:
    value = element.findtext(path)
    return " ".join(str(value or "").split())


def _clean(value: object, limit: int = 300) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit].rstrip()


def _decimal(value: object) -> Decimal | None:
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return (number if number.is_finite() and number >= 0
            and -6 <= number.adjusted() <= 12 else None)


def _epoch(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _rss_timestamp(value: object) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = parsedate_to_datetime(value.strip())
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _timestamp(value: object) -> float | None:
    try:
        timestamp = iso_timestamp(value)
    except (OverflowError, OSError):
        timestamp = None
    return timestamp if timestamp is not None else _rss_timestamp(value)


def _real_expiry(value: object) -> float | None:
    timestamp = _timestamp(value)
    if timestamp is None or timestamp > time.time() + _MAX_REAL_EXPIRY_SECONDS:
        return None
    return timestamp


def _money(value: Decimal) -> str:
    return f"${value:.2f}"


def _percent(value: Decimal) -> str:
    rounded = value.quantize(Decimal("0.1"))
    text = format(rounded, "f").rstrip("0").rstrip(".")
    return f"{text}%"


def _expiry_text(timestamp: float | None) -> str:
    if timestamp is None:
        return ""
    return datetime.fromtimestamp(timestamp, timezone.utc).date().isoformat()


def _fresh(published: float | None, since: float) -> bool:
    return since <= 0 or (published is not None and published >= since)


def _cheapshark_selected_stores() -> list[str] | None:
    configured = SETTINGS.get("game_deals_cheapshark_stores", None)
    return None if configured is None else sorted({str(store_id) for store_id in configured})


def _headers(headers: dict | None, accept: str) -> dict:
    return {"User-Agent": _USER_AGENT, "Accept": accept, **(headers or {})}


def _json(response) -> object:
    try:
        return json.loads(response.body)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise HandlerError("invalid game deals API response") from exc


def _header(response, name: str) -> str:
    return next((str(value) for key, value in response.headers.items()
                 if key.lower() == name.lower()), "")


def _summary(text: str, image: object = "") -> str:
    markup = html.escape(_clean(text, 1200))
    safe_image = http_url(str(image or ""))
    if safe_image:
        markup += f'<br><img src="{html.escape(safe_image, quote=True)}" alt="">'
    return sanitize_html(markup)


def _rich_summary(description: object, text: str, image: object = "") -> str:
    clean_description = sanitize_html(html.unescape(str(description or "")))
    markup = clean_description + f"<p>{html.escape(_clean(text, 1200))}</p>"
    safe_image = http_url(str(image or ""))
    if safe_image and "<img" not in clean_description.lower():
        markup += f'<img src="{html.escape(safe_image, quote=True)}" alt="">'
    return sanitize_html(markup)


def _item(guid: str, url: str, title: str, published: float | None,
          summary: str) -> dict:
    return {
        "guid": guid,
        "url": url,
        "title": _clean(title),
        "author": "",
        "published": published,
        "summary": summary,
        "full_text": "",
        "is_stream": False,
        "enclosure_url": "",
        "enclosure_type": "",
    }


def _parse_itch(response, base_url: str, free: bool) -> list[dict]:
    try:
        root = ElementTree.fromstring(normalize_xml(
            response.body, response.headers.get("content-type", "")))
    except (ElementTree.ParseError, ValueError, LookupError) as exc:
        raise HandlerError("invalid itch.io feed") from exc
    channel = root.find("channel") if root.tag == "rss" else None
    if channel is None:
        raise HandlerError("invalid itch.io feed")
    return [item for entry in channel.findall("item")
            if (item := _itch_item(entry, base_url, free)) is not None]


def _itch_item(entry: ElementTree.Element, base_url: str, free: bool) -> dict | None:
    url = http_url(_text(entry, "link"), base_url)
    if not url:
        return None
    raw_title = _text(entry, "title")
    title = _text(entry, "plainTitle") or strip_tags(html.unescape(raw_title)).split(" [", 1)[0]
    if not title:
        return None
    discount = _decimal(_text(entry, "discountpercent"))
    is_free = free or "[Free]" in raw_title or _text(entry, "price").strip() in {"$0.00", "0.00"}
    published = (_rss_timestamp(_text(entry, "updateDate"))
                 or _rss_timestamp(_text(entry, "pubDate"))
                 or _rss_timestamp(_text(entry, "createDate")))
    expiry = _real_expiry(_text(entry, "saleends"))
    if expiry is not None and expiry <= time.time():
        return None
    if is_free:
        heading = f"{title} — {tr('game_deals_free')}"
    elif discount is not None and discount > 0:
        heading = f"{title} — {tr('game_deals_discount', percent=_percent(discount))}"
    else:
        heading = f"{title} — {tr('game_deals_sale')}"
    platforms = []
    platform_root = entry.find("platforms")
    if platform_root is not None:
        platforms = [("macOS" if child.tag == "osx" else child.tag.capitalize())
                     for child in platform_root
                     if str(child.text or "").strip().lower() == "yes"]
    details = [tr("game_deals_free_label" if is_free else "game_deals_sale_label")]
    price = _text(entry, "price")
    full_price = _text(entry, "fullPrice")
    if price:
        details.append(tr("game_deals_price", price=price))
    if full_price and full_price != price:
        details.append(tr("game_deals_was", price=full_price))
    if discount is not None and discount > 0 and not is_free:
        details.append(tr("game_deals_discount", percent=_percent(discount)))
    end_text = _expiry_text(expiry)
    if end_text:
        details.append(tr("game_deals_ends", date=end_text))
    if platforms:
        details.append(", ".join(platforms))
    summary = _rich_summary("".join(entry.find("description").itertext())
                            if entry.find("description") is not None else "",
                            " · ".join(details), _text(entry, "imageurl"))
    return _item(f"game_deals:itch:{url}", url, heading, published, summary)


async def _itch_items(http, since: float, headers: dict | None,
                      limit: int | None = None) -> list[dict]:
    item_limit = _MAX_ITEMS if limit is None else limit
    items: list[dict] = []
    seen: set[str] = set()
    errors: list[HandlerError] = []
    for feed_url, free in ((ITCH_FREE_URL, True), (ITCH_SALES_URL, False)):
        try:
            response = await http.fetch(feed_url, headers=_headers(headers, "application/xml"))
            check_response(response)
            batch = _parse_itch(response, feed_url, free)
        except HandlerError as exc:
            errors.append(exc)
            continue
        for item in batch:
            if item["guid"] in seen or not _fresh(item["published"], since):
                continue
            seen.add(item["guid"])
            items.append(item)
            if len(items) >= item_limit:
                return items
    if errors and not items:
        raise errors[0]
    return items


def _indiegala_item(entry: ElementTree.Element, base_url: str,
                    since: float) -> dict | None:
    if _text(entry, "isDLC").lower() in {"1", "true", "yes"}:
        return None
    state = _text(entry, "state").lower()
    if state and state != "available":
        return None
    title = _text(entry, "title") or _text(entry, "product")
    url = http_url(_text(entry, "link"), base_url)
    if not title or not url:
        return None
    base_price = _decimal(_text(entry, "priceUSD"))
    sale_price = _decimal(_text(entry, "discountPriceUSD"))
    if base_price is None or sale_price is None or sale_price >= base_price:
        return None
    savings = _decimal(_text(entry, "discountPercentUSD"))
    if savings is None or savings <= 0:
        savings = (base_price - sale_price) / base_price * 100
    published = _timestamp(_text(entry, "discountStart")) or _timestamp(_text(entry, "date"))
    if not _fresh(published, since):
        return None
    expiry = _real_expiry(_text(entry, "discountEnd"))
    if expiry is not None and expiry <= time.time():
        return None
    platforms = [" ".join(str(child.text or "").split())
                 for child in entry.findall("./platforms/platform")
                 if " ".join(str(child.text or "").split())]
    details = [tr("game_deals_sale_price", price=_money(sale_price),
                  was=_money(base_price)),
               tr("game_deals_discount", percent=_percent(savings))]
    end_text = _expiry_text(expiry)
    if end_text:
        details.append(tr("game_deals_ends", date=end_text))
    if platforms:
        details.append(", ".join(platforms))
    identifier = _text(entry, "sku") or url
    return _item(f"game_deals:indiegala:{identifier}", url,
                 f"{title} — {tr('game_deals_discount', percent=_percent(savings))}",
                 published, _summary(" · ".join(details)))


async def _indiegala_items(http, since: float, headers: dict | None,
                           limit: int | None = None) -> list[dict]:
    global _indiegala_page
    item_limit = _MAX_ITEMS if limit is None else limit
    page = _indiegala_page
    request_url = (INDIEGALA_SALES_URL if page == 1 else
                   f"{INDIEGALA_SALES_URL.split('?', 1)[0]}?{urlencode({'page': page, 'sale': 'true'})}")
    response = await http.fetch(request_url, headers=_headers(headers, "application/xml"),
                                max_bytes=_INDIEGALA_MAX_BYTES)
    check_response(response)
    try:
        body = normalize_xml(response.body, response.headers.get("content-type", ""))
        root = None
        browse_seen = False
        total_pages = 1
        items: list[dict] = []
        for event, element in ElementTree.iterparse(io.BytesIO(body), events=("start", "end")):
            if event == "start":
                if root is None:
                    root = element
                    if root.tag != "rss":
                        raise HandlerError("invalid IndieGala feed")
                if element.tag == "browse":
                    browse_seen = True
                continue
            if element.tag == "totalPages":
                try:
                    total_pages = max(1, min(_MAX_INDIEGALA_PAGES, int((element.text or "").strip())))
                except ValueError:
                    raise HandlerError("invalid IndieGala feed")
            elif element.tag == "item":
                item = _indiegala_item(element, request_url, since)
                if item is not None:
                    items.append(item)
                    if len(items) >= item_limit:
                        break
                element.clear()
        if root is None or not browse_seen:
            raise HandlerError("invalid IndieGala feed")
    except (ElementTree.ParseError, ValueError, LookupError) as exc:
        raise HandlerError("invalid IndieGala feed") from exc
    _indiegala_page = page % total_pages + 1
    return items


async def fetch_cheapshark_stores(http, headers: dict | None = None) -> dict[str, str]:
    response = await http.fetch("https://www.cheapshark.com/api/1.0/stores",
                                headers=_headers(headers, "application/json"))
    check_response(response)
    payload = _json(response)
    if not isinstance(payload, list):
        raise HandlerError("invalid CheapShark store list")
    stores = {}
    for store in payload:
        if not isinstance(store, dict):
            continue
        store_id = _clean(store.get("storeID"), 40)
        name = _clean(store.get("storeName"), 120)
        if store_id and name:
            stores[store_id] = name
    return stores


def _cheapshark_item(deal: dict, stores: dict[str, str], since: float) -> dict | None:
    deal_id = _clean(deal.get("dealID"), 500)
    store_id = _clean(deal.get("storeID"), 40)
    title = _clean(deal.get("title"))
    if not deal_id or not store_id or not title:
        return None
    if str(deal.get("isOnSale", "1")).lower() not in {"1", "true", "yes"}:
        return None
    normal_price = _decimal(deal.get("normalPrice"))
    sale_price = _decimal(deal.get("salePrice"))
    if normal_price is None or sale_price is None or sale_price >= normal_price:
        return None
    savings = _decimal(deal.get("savings"))
    if savings is None or savings <= 0:
        savings = (normal_price - sale_price) / normal_price * 100
    published = _epoch(deal.get("lastChange"))
    if not _fresh(published, since):
        return None
    store_name = stores.get(store_id, tr("set_game_deals_store_unknown", id=store_id))
    query = urlencode({"dealID": unquote(deal_id)})
    url = http_url(f"https://www.cheapshark.com/redirect?{query}")
    if not url:
        return None
    details = (f"{tr('game_deals_sale_price', price=_money(sale_price), was=_money(normal_price))}"
               f" · {tr('game_deals_discount', percent=_percent(savings))}")
    return _item(f"game_deals:cheapshark:{store_id}:{unquote(deal_id)}", url,
                 f"{title} — {store_name} — "
                 f"{tr('game_deals_discount', percent=_percent(savings))}", published,
                 _summary(details, deal.get("thumb")))


async def _cheapshark_items(http, since: float, headers: dict | None,
                            limit: int | None = None) -> list[dict]:
    item_limit = _MAX_ITEMS if limit is None else limit
    max_pages = (_MAX_CHEAPSHARK_PAGES if limit is None else min(
        _SNAPSHOT_CHEAPSHARK_PAGES,
        max(_MAX_CHEAPSHARK_PAGES, math.ceil(item_limit / _CHEAPSHARK_PAGE_SIZE))))
    selected_stores = _cheapshark_selected_stores()
    if selected_stores is not None and not selected_stores:
        return []
    query_params = {"pageSize": _CHEAPSHARK_PAGE_SIZE, "sortBy": "Recent"}
    if selected_stores is not None:
        # CheapShark accepts a comma-separated storeID filter without auth.
        query_params["storeID"] = ",".join(selected_stores)
    try:
        stores = await fetch_cheapshark_stores(http, headers)
    except HandlerError:
        stores = {}
    items: list[dict] = []
    seen: set[str] = set()
    total_pages: int | None = None
    for page_number in range(max_pages):
        query = urlencode({**query_params, "pageNumber": page_number})
        response = await http.fetch(f"{CHEAPSHARK_DEALS_URL}?{query}",
                                    headers=_headers(headers, "application/json"))
        check_response(response)
        payload = _json(response)
        if not isinstance(payload, list):
            raise HandlerError("invalid CheapShark deal list")
        if page_number == 0:
            try:
                total_pages = max(1, min(max_pages,
                                         int(_header(response, "X-Total-Page-Count"))))
            except ValueError:
                total_pages = None
        for deal in payload:
            if not isinstance(deal, dict):
                continue
            if (selected_stores is not None
                    and _clean(deal.get("storeID"), 40) not in selected_stores):
                continue
            item = _cheapshark_item(deal, stores, since)
            if item is None or item["guid"] in seen:
                continue
            seen.add(item["guid"])
            items.append(item)
            if len(items) >= item_limit:
                return items
        if ((total_pages is not None and page_number + 1 >= total_pages)
                or len(payload) < _CHEAPSHARK_PAGE_SIZE):
            break
    return items


def _free_to_keep_item(offer: dict, since: float) -> dict | None:
    offer_id = _clean(offer.get("id"), 500)
    title = _clean(offer.get("title"))
    url = http_url(str(offer.get("url") or ""))
    if not offer_id or not title or not url:
        return None
    published = _timestamp(offer.get("startsAt")) or _timestamp(offer.get("publishedAt"))
    if not _fresh(published, since):
        return None
    expiry = _real_expiry(offer.get("endsAt"))
    if expiry is not None and expiry <= time.time():
        return None
    store = _clean(offer.get("storeLabel") or offer.get("store"), 120) or "Free To Keep"
    details = [tr("game_deals_free_to_keep_label"), store]
    original_price = _clean(offer.get("originalPrice"), 80)
    if original_price:
        details.append(tr("game_deals_regular_price", price=original_price))
    end_text = _expiry_text(expiry)
    if end_text:
        details.append(tr("game_deals_ends", date=end_text))
    return _item(f"game_deals:freetokeep:{offer_id}", url,
                 f"{title} — {store} — {tr('game_deals_free_to_keep')}", published,
                 _summary(" · ".join(details), offer.get("imageUrl")))


async def _free_to_keep_items(http, since: float, headers: dict | None,
                              limit: int | None = None) -> list[dict]:
    item_limit = _MAX_ITEMS if limit is None else limit
    response = await http.fetch(FREE_TO_KEEP_URL, headers=_headers(headers, "application/json"))
    check_response(response)
    payload = _json(response)
    offers = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(offers, list):
        raise HandlerError("invalid Free To Keep offer list")
    items = []
    seen: set[str] = set()
    for offer in offers:
        if not isinstance(offer, dict):
            continue
        item = _free_to_keep_item(offer, since)
        if item is None or item["guid"] in seen:
            continue
        seen.add(item["guid"])
        items.append(item)
        if len(items) >= item_limit:
            break
    return items


def _ubisoft_setting(text: str, name: str) -> str:
    match = re.search(rf'"{re.escape(name)}"\s*:\s*', text)
    if match is None:
        return ""
    try:
        value, _ = json.JSONDecoder().raw_decode(text[match.end():])
    except (ValueError, RecursionError):
        return ""
    return value if isinstance(value, str) else ""


def _ubisoft_config(response) -> tuple[str, str, str]:
    try:
        text = response.body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HandlerError("invalid Ubisoft storefront configuration") from exc
    app_id = _ubisoft_setting(text, "ALGOLIA_API_ID")
    public_key = _ubisoft_setting(text, "ALGOLIA_API_KEY")
    raw_indexes = _ubisoft_setting(text, "ALGOLIA_INDEXES_V2")
    try:
        indexes = json.loads(raw_indexes)
        if isinstance(indexes, str):
            indexes = json.loads(indexes)
        index = indexes["en_US"]["defaultIndex"]
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise HandlerError("invalid Ubisoft storefront configuration") from exc
    if (not re.fullmatch(r"[A-Z0-9]{10}", app_id)
            or not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", public_key)
            or not isinstance(index, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", index)):
        raise HandlerError("invalid Ubisoft storefront configuration")
    return app_id, public_key, index


def _ubisoft_item(hit: dict, since: float) -> dict | None:
    title = _clean(hit.get("name") or hit.get("title"))
    raw_url = hit.get("link") or hit.get("url") or ""
    url = http_url(str(raw_url), UBISOFT_SALES_URL)
    identifier = _clean(hit.get("id") or hit.get("MasterID") or hit.get("objectID"), 100)
    if not title or not url or not identifier:
        return None
    price = hit.get("price")
    default_price = hit.get("default_price")
    sale_price = _decimal(price.get("USD")) if isinstance(price, dict) else None
    normal_price = (_decimal(default_price.get("USD"))
                    if isinstance(default_price, dict) else None)
    if (normal_price is None or sale_price is None or normal_price <= 0
            or sale_price >= normal_price):
        return None
    savings = _decimal(hit.get("promotion_percentage"))
    if savings is None or savings <= 0:
        savings = (normal_price - sale_price) / normal_price * 100
    if savings > 100:
        return None
    published = _timestamp(hit.get("sale_price_effective_date"))
    if published is None or not _fresh(published, since):
        return None
    product_type = _clean(hit.get("product_type"), 40)
    if product_type.lower() == "dlcs":
        product_type = "DLC"
    details = [tr("game_deals_sale_price", price=_money(sale_price),
                  was=_money(normal_price)),
               tr("game_deals_discount", percent=_percent(savings))]
    platform = _clean(hit.get("Platform"), 120)
    if platform:
        details.append(platform)
    if product_type:
        details.append(product_type)
    return _item(f"game_deals:ubisoft:{identifier}:{int(published)}", url,
                 f"{title} — {tr('game_deals_discount', percent=_percent(savings))}",
                 published, _summary(" · ".join(details), hit.get("image_link")))


async def _ubisoft_items(http, since: float, headers: dict | None,
                         limit: int | None = None) -> list[dict]:
    item_limit = _MAX_ITEMS if limit is None else limit
    page_size = (_UBISOFT_PAGE_SIZE if limit is None
                 else min(limit, _UBISOFT_MAX_PAGE_SIZE))
    page_count = 1 if limit is None else math.ceil(item_limit / page_size)
    page = await http.fetch(UBISOFT_SALES_URL,
                            headers=_headers(headers, "text/html"),
                            max_bytes=_UBISOFT_PAGE_MAX_BYTES)
    check_response(page)
    app_id, public_key, index = _ubisoft_config(page)
    base_url = f"https://{app_id.lower()}-dsn.algolia.net/1/indexes/{quote(index, safe='')}"
    items: list[dict] = []
    seen: set[str] = set()
    for page_number in range(page_count):
        query = urlencode({
            "query": "",
            "hitsPerPage": page_size,
            "page": page_number,
            "numericFilters": "promotion_percentage>0",
            "attributesToRetrieve": json.dumps(_UBISOFT_FIELDS),
            "attributesToHighlight": "",
        })
        response = await http.fetch(f"{base_url}?{query}", headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
            "x-algolia-api-key": public_key,
            "x-algolia-application-id": app_id,
        }, max_bytes=_UBISOFT_API_MAX_BYTES)
        check_response(response)
        try:
            payload = _json(response)
        except HandlerError as exc:
            raise HandlerError("invalid Ubisoft catalog response") from exc
        hits = payload.get("hits") if isinstance(payload, dict) else None
        if not isinstance(hits, list):
            raise HandlerError("invalid Ubisoft catalog response")
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            item = _ubisoft_item(hit, since)
            if item is None or item["guid"] in seen:
                continue
            seen.add(item["guid"])
            items.append(item)
            if len(items) >= item_limit:
                return items
        if len(hits) < page_size:
            break
    return items


def _source_added_at(source: dict | None) -> float:
    added_at = source.get("added_at") if source else None
    if isinstance(added_at, str):
        added_at = iso_timestamp(added_at)
    return _epoch(added_at) or 0


def _since(url: str) -> float:
    from app.database import repo

    return max(0.0, _source_added_at(repo.get_source_by_url(url)) - _GRACE_SECONDS)


def _read_baseline(source: dict, scope: list[str] | None) -> tuple[float, list[str]] | None:
    from app.database import repo

    raw = repo.DB.get_meta(f"{repo.GAME_DEALS_BASELINE_PREFIX}{source['id']}")
    if not raw:
        return None
    try:
        baseline = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(baseline, dict) or type(baseline.get("version")) is not int:
        return None
    if (baseline["version"] != _BASELINE_VERSION or baseline.get("mode") != "new"
            or baseline.get("added_at") != _source_added_at(source)
            or baseline.get("scope") != scope):
        return None
    checked_at = _epoch(baseline.get("checked_at"))
    guids = baseline.get("guids")
    if (checked_at is None or not isinstance(guids, list)
            or len(guids) > _MAX_BASELINE_GUIDS
            or not all(isinstance(guid, str) and guid for guid in guids)
            or len(set(guids)) != len(guids)):
        return None
    return checked_at, guids


def _strict_snapshot(source: dict | None, url: str, items: list[dict],
                     checked_at: float) -> tuple[list[dict], dict[str, str]]:
    from app.database import repo

    if source is None:
        return [], {}
    scope = _cheapshark_selected_stores() if url == CHEAPSHARK_DEALS_URL else None
    baseline = _read_baseline(source, scope)
    known_guids = baseline[1] if baseline is not None else []
    if baseline is None:
        selected = []
    else:
        previous_time, previous_guids = baseline
        known = set(previous_guids)
        selected = [item for item in items
                    if item["guid"] not in known and _fresh(item.get("published"), previous_time)]
    current_guids = [item["guid"] for item in items]
    merged_guids = list(dict.fromkeys(current_guids + known_guids))[:_MAX_BASELINE_GUIDS]
    payload = {
        "version": _BASELINE_VERSION,
        "mode": "new",
        "added_at": _source_added_at(source),
        "checked_at": checked_at,
        "scope": scope,
        "guids": merged_guids,
    }
    key = f"{repo.GAME_DEALS_BASELINE_PREFIX}{source['id']}"
    return selected, {key: json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}


async def fetch(http, url: str, headers: dict | None = None) -> ParsedFeed:
    if url not in {ITCH_SALES_URL, INDIEGALA_SALES_URL, CHEAPSHARK_DEALS_URL,
                   FREE_TO_KEEP_URL, UBISOFT_SALES_URL}:
        raise HandlerError("invalid game deals source URL")
    from app.database import repo

    strict = SETTINGS.get("game_deals_import_mode", "recent") == "new"
    source = repo.get_source_by_url(url)
    checked_at = time.time()
    since = 0 if strict else _since(url)
    snapshot_limit = _SNAPSHOT_ITEMS if strict else None
    if url == ITCH_SALES_URL:
        title = tr("game_deals_source_itch")
        items = await _itch_items(http, since, headers, snapshot_limit)
    elif url == INDIEGALA_SALES_URL:
        title = tr("game_deals_source_indiegala")
        items = await _indiegala_items(http, since, headers, snapshot_limit)
    elif url == CHEAPSHARK_DEALS_URL:
        title = tr("game_deals_source_cheapshark")
        items = await _cheapshark_items(http, since, headers, snapshot_limit)
    elif url == UBISOFT_SALES_URL:
        title = tr("game_deals_source_ubisoft")
        items = await _ubisoft_items(http, since, headers, snapshot_limit)
    else:
        title = tr("game_deals_source_freetokeep")
        items = await _free_to_keep_items(http, since, headers, snapshot_limit)
    if strict:
        items, meta_updates = _strict_snapshot(source, url, items, checked_at)
        return ParsedFeed(title=title, items=items, meta_updates=meta_updates)
    return ParsedFeed(title=title, items=items)
