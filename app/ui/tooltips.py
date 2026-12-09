"""Single place for the TZ 5.6 / 12.4 "disable all tooltips" policy."""
from __future__ import annotations

from app.core.settings import SETTINGS


def set_tooltip(widget, text: object) -> None:
    """Set ``text`` as tooltip unless tooltips are disabled in settings."""
    tooltip = "" if text is None else str(text)
    widget.setToolTip(tooltip if tooltip and SETTINGS.get("show_tooltips", True) else "")
