"""Localization RU/EN (TZ 1.2.1). Flat keys, ``tr`` formats placeholders like {n}."""
from __future__ import annotations

from typing import Any

from app.core.settings import SETTINGS

_MISSING_KEYS: set[str] = set()

from app.core.i18n_ru import RU

from app.core.i18n_en import EN


def tr(key: str, **fmt: Any) -> str:
    """Translate a key using the configured language; RU fallback, then key itself."""
    lang = SETTINGS.get("language", "ru")
    table = EN if lang == "en" else RU
    text = table.get(key)
    if text is None:
        text = RU.get(key)
    if text is None:
        from app.core.logger import log
        if key not in _MISSING_KEYS:
            _MISSING_KEYS.add(key)
            log().warning("Missing i18n key: %s", key)
        text = key
    if fmt:
        try:
            text = text.format(**fmt)
        except (KeyError, IndexError, ValueError):
            pass
    return text


def plural_form(n: int, forms: str, lang: str | None = None) -> str:
    """Pick a plural form from an i18n string. Russian uses three forms;
    English uses the first for 1 and the second for everything else."""
    variants = forms.split("|")
    if not variants or not variants[0]:
        return ""
    lang = lang or SETTINGS.get("language", "ru")
    if lang == "en":
        if len(variants) == 1:
            return variants[0]
        return variants[0] if abs(int(n)) == 1 else variants[1]
    if len(variants) < 3:
        return variants[-1]
    number = abs(int(n)) % 100
    if 11 <= number <= 14:
        return variants[2]
    number %= 10
    if number == 1:
        return variants[0]
    if 2 <= number <= 4:
        return variants[1]
    return variants[2]


# Known internal error strings produced by workers/parsers. Mapping them here
# keeps English technical text out of localized UI messages.
_ERROR_KEYS: dict[str, str] = {
    "blocked or invalid URL": "err_blocked_url",
    "invalid redirect": "err_redirect",
    "too many redirects": "err_redirects",
    "response too large": "err_too_large",
    "request failed": "err_request_failed",
    "request timed out": "err_request_timeout",
    "offline mode": "err_offline_mode",
    "invalid API response": "err_api_response",
    "Feed content must be bytes": "err_feed_bytes",
    "Feed content is not well-formed XML": "err_feed_xml",
    "Unsupported feed format": "err_feed_format",
    "Unable to parse supported feed format": "err_feed_parse",
    "invalid article URL": "err_invalid_article_url",
    "invalid or excessive article redirects": "err_article_redirects",
    "article request timed out": "err_article_timeout",
    "unsupported source type": "err_source_type",
    "invalid RSS URL": "err_invalid_rss_url",
    "invalid feed credentials": "err_invalid_feed_credentials",
    "invalid twitch channel URL": "err_invalid_twitch_url",
    "invalid twitch API response": "err_twitch_response",
    "twitch channel not found": "err_twitch_not_found",
    "invalid drops API response": "err_drops_response",
    "invalid drops campaign list": "err_drops_response",
    "invalid kick channel URL": "err_invalid_kick_url",
    "invalid kick API response": "err_kick_response",
    "kick channel not found": "err_kick_not_found",
    "invalid rutube channel URL": "err_invalid_rutube_url",
    "invalid rutube API response": "err_rutube_response",
    "invalid telegram channel URL": "err_invalid_telegram_url",
    "invalid telegram page": "err_telegram_page",
    "channel is not public or has no messages": "err_telegram_private",
    "invalid bluesky profile or feed URL": "err_invalid_bluesky_url",
    "invalid bluesky API response": "err_bluesky_response",
    "bluesky response has no feed": "err_bluesky_no_feed",
    "invalid game deals API response": "err_game_deals_api_response",
    "invalid itch.io feed": "err_itch_feed",
    "invalid IndieGala feed": "err_indiegala_feed",
    "invalid CheapShark store list": "err_cheapshark_stores",
    "invalid CheapShark deal list": "err_cheapshark_deals",
    "invalid Free To Keep offer list": "err_free_to_keep_offers",
    "invalid Ubisoft storefront configuration": "err_ubisoft_config",
    "invalid Ubisoft catalog response": "err_ubisoft_catalog",
    "invalid game deals source URL": "err_game_deals_url",
    "invalid Epic API response": "err_epic_response",
    "invalid Epic source URL": "err_invalid_epic_url",
    "internal error": "err_internal",
}


def error_text(error: str | None, *, prefixed: bool = True) -> str:
    """Localize a known worker/parser error, keeping unknown detail verbatim.

    Pass ``prefixed=False`` when the caller's message already adds an error
    prefix (for example ``err_network``).
    """
    if not error:
        return ""
    key = _ERROR_KEYS.get(error)
    if key:
        return tr(key)
    if error.startswith("HTTP "):
        return tr("err_http", code=error[5:].strip())
    return tr("err_unknown", err=error) if prefixed else error
