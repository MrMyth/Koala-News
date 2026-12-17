"""JSON-platform handlers (TZ 4.2): Twitch, Kick, Rutube, Telegram, Bluesky,
game deals and Epic Games giveaways.

Every handler exposes ``async fetch(http, url) -> ParsedFeed`` and reports
failures by raising :class:`HandlerError`; no API keys or tokens are used.
"""
from __future__ import annotations

from datetime import datetime, timezone


class HandlerError(Exception):
    """A platform API request failed or returned unusable data."""


def iso_timestamp(value) -> float | None:
    """Parse an ISO-8601 API timestamp, returning None for unusable values."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def check_response(response) -> None:
    """Raise a stable internal error for a failed HTTP response.

    The text is intentionally language-neutral: the UI localizes it through
    ``i18n.error_text``.
    """
    if response.error:
        raise HandlerError(response.error)
    if not response.ok:
        raise HandlerError(f"HTTP {response.status}")
