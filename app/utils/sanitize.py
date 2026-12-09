"""HTML sanitizing: strip scripts, event handlers, dangerous URLs (TZ 15.1, 15.2)."""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

from app.services.http_client import valid_http_url

_ALLOWED_TAGS = {
    "p", "br", "b", "i", "em", "strong", "u", "s", "blockquote", "pre", "code",
    "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "a", "img", "table",
    "thead", "tbody", "tr", "td", "th", "figure", "figcaption", "hr", "span",
    "div", "font", "sup", "sub", "small",
}
_ALLOWED_ATTRS = {"a": {"href", "title"}, "img": {"src", "alt", "width", "height"}}

# Containers have a closing tag: dropping their whole subtree is safe.
_DROP_CONTAINERS = {"script", "style", "iframe", "object", "form", "button",
                    "select", "textarea", "noscript"}
# Void elements have no closing tag: skip the element itself, keep following
# content. Treating these as containers used to swallow the rest of the article.
_DROP_VOID = {"input", "link", "meta", "embed"}

MAX_HTML_LEN = 400_000
FALLBACK_HTML_LEN = 2_000


def _safe_url(value: str) -> bool:
    return valid_http_url(value.strip())


class _SafeHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._drop_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        tag = tag.lower()
        if tag in _DROP_VOID:
            return
        if tag in _DROP_CONTAINERS:
            self._drop_depth += 1
            return
        if self._drop_depth or tag not in _ALLOWED_TAGS:
            return
        allowed = _ALLOWED_ATTRS.get(tag, set())
        parts = []
        for name, value in attrs:
            name = (name or "").lower()
            if name.startswith("on") or name not in allowed:
                continue
            value = value or ""
            if name in ("href", "src") and not _safe_url(value):
                continue
            parts.append(f'{name}="{html.escape(value, quote=True)}"')
        attr_text = (" " + " ".join(parts)) if parts else ""
        self.out.append(f"<{tag}{attr_text}>")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _DROP_CONTAINERS:
            self._drop_depth = max(0, self._drop_depth - 1)
            return
        if tag in _DROP_VOID:
            return
        if self._drop_depth or tag not in _ALLOWED_TAGS:
            return
        if tag in ("br", "hr", "img"):
            return
        self.out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if not self._drop_depth:
            self.out.append(html.escape(data, quote=False))



def sanitize_html(raw: str | None, max_len: int = MAX_HTML_LEN) -> str:
    """White-list based sanitizer for article HTML."""
    if not raw:
        return ""
    parser = _SafeHTML()
    try:
        parser.feed(raw[:max_len])
        parser.close()
    except Exception:
        return html.escape(raw[:FALLBACK_HTML_LEN])
    return "".join(parser.out)


_tag_re = re.compile(r"<[^>]+>")
_ws_re = re.compile(r"\s+")


def strip_tags(raw: str | None) -> str:
    """Plain text from HTML, used for favorite-word matching and counters."""
    if not raw:
        return ""
    text = _tag_re.sub(" ", raw)
    text = html.unescape(text)
    return _ws_re.sub(" ", text).strip()
