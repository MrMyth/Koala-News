from __future__ import annotations

import json
import re
from email.message import Message
from html.parser import HTMLParser
from urllib.parse import urljoin

from lxml import etree, html
from readability import Document

from app.core.paths import ASSETS_DIR
from app.services.http_client import valid_http_url
from app.utils.encoding import decode_body
from app.utils.sanitize import sanitize_html


MAX_ARTICLE_BYTES = 1024 * 1024

_DROP_TAGS = {
    "script", "style", "nav", "aside", "footer", "header", "form", "input",
    "button", "select", "textarea", "iframe", "object", "embed", "noscript",
    "base", "link", "meta",
}
_HTML_TAGS = {
    "html", "head", "body", "article", "main", "section", "div", "p",
    "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "figure", "table",
    "ul", "ol", "nav",
}
_MARKERS = json.loads(
    (ASSETS_DIR / "article_markers.json").read_text(encoding="utf-8"))
_CLUTTER = re.compile(_MARKERS["clutter_pattern"], re.I)
_BLOCKED_HEADINGS = {value.casefold() for value in _MARKERS["blocked_headings"]}
_GATE_STARTS = tuple(value.casefold() for value in _MARKERS["gate_starts"])

class ArticleParseError(ValueError):
    pass


class _MarkupProbe(HTMLParser):
    def __init__(self):
        super().__init__()
        self.first_tag = ""
        self.leading_text = False

    def handle_starttag(self, tag, attrs):
        if not self.first_tag:
            self.first_tag = tag

    def handle_data(self, data):
        if not self.first_tag and data.strip("\ufeff \t\r\n"):
            self.leading_text = True


def _parse(body: bytes | str, encoding: str | None = None):
    parser = etree.HTMLParser(encoding=encoding, no_network=True,
                              recover=True, huge_tree=False)
    parser.set_element_class_lookup(html.HtmlElementClassLookup())
    root = html.document_fromstring(body, parser=parser)
    if any(entry.level_name == "FATAL" or "Excessive depth" in entry.message
           for entry in parser.error_log):
        raise ArticleParseError("Malformed or excessively nested article HTML")
    return root


def _text(node) -> str:
    return " ".join(node.text_content().split())


def _clean(root):
    for node in list(root.iterdescendants()):
        if node.getparent() is None:
            continue
        if (not isinstance(node.tag, str) or node.tag in _DROP_TAGS
                or _CLUTTER.search(" ".join((node.get("id") or "", node.get("class") or "")))
                or (node.get("role") or "").lower() in {
                    "navigation", "banner", "complementary", "contentinfo", "dialog",
                }
                or "hidden" in node.attrib
                or (node.get("aria-hidden") or "").lower() == "true"):
            node.drop_tree()


def _resolve_urls(root, base_url: str):
    for node in root.iter():
        for attr in ("href", "src"):
            if attr not in node.attrib:
                continue
            try:
                value = node.get(attr).strip()
                resolved = urljoin(base_url, value)
                if not value or not valid_http_url(resolved):
                    raise ValueError("Unsafe article URL")
                node.set(attr, resolved)
            except ValueError:
                del node.attrib[attr]


def _paragraphs(root):
    paragraphs = []
    for node in root.iter("p"):
        text = _text(node)
        unlinked = " ".join(" ".join(node.xpath(
            ".//text()[not(ancestor::a)]"
        )).split())
        if len(unlinked) >= 40 and len(unlinked) >= len(text) * 0.5:
            paragraphs.append(unlinked)
    return paragraphs


def _prose_chars(root) -> int:
    return len(" ".join(_paragraphs(root)))


def _check_prose(root):
    paragraphs = _paragraphs(root)
    if len(" ".join(paragraphs)) < 80:
        raise ArticleParseError("No useful article prose was extracted")
    if len(_text(root)) < 1000 and paragraphs[0].casefold().startswith(_GATE_STARTS):
        raise ArticleParseError("The page is an access gate, not a full article")


def _best_content_node(root):
    best = None
    best_score = 0
    best_semantic = None
    best_semantic_score = 0
    for node in root.iterdescendants():
        if not isinstance(node.tag, str) or node.tag not in {
            "article", "main", "section", "div",
        }:
            continue
        classes = set((node.get("class") or "").lower().split())
        if classes.intersection({"post", "card", "news-item", "story", "comment", "comments"}):
            continue
        # Skip containers that are mostly nested post cards (4PDA article wrapper).
        child_posts = sum(
            1 for c in node if isinstance(c.tag, str) and c.tag == "article"
            and set((c.get("class") or "").lower().split()).intersection({"post", "card", "news-item", "story"})
        )
        if child_posts >= 3:
            continue
        score = _prose_chars(node)
        if score > best_score:
            best, best_score = node, score
        if node.tag in {"article", "main"} and score > best_semantic_score:
            best_semantic, best_semantic_score = node, score
    if best_semantic is not None and best_semantic_score >= max(800, best_score * 0.6):
        return best_semantic, best_semantic_score
    return best, best_score


def extract_article(body: bytes, base_url: str, content_type: str = "") -> str:
    if not isinstance(body, bytes):
        raise ArticleParseError("Article content must be bytes")
    if len(body) > MAX_ARTICLE_BYTES:
        raise ArticleParseError("Article content exceeds the byte limit")
    if not body.strip():
        raise ArticleParseError("Article content must be nonempty bytes")
    try:
        if not isinstance(base_url, str) or not isinstance(content_type, str):
            raise ArticleParseError("Invalid article URL or content type")
        if not valid_http_url(base_url):
            raise ArticleParseError("Article URL must be HTTP or HTTPS")
        if content_type.strip():
            message = Message()
            message["content-type"] = content_type
            if message.get_content_type() not in {"text/html", "application/xhtml+xml"}:
                raise ArticleParseError("Article content is not HTML")
        decoded = decode_body(body, content_type if content_type.strip() else None,
                              strict=True)
        if "\x00" in decoded:
            raise ArticleParseError("Article content contains invalid binary data")
        probe = _MarkupProbe()
        probe.feed(decoded)
        probe.close()
        if probe.leading_text or probe.first_tag not in _HTML_TAGS:
            raise ArticleParseError("Article content is not HTML")
        # lxml rejects str input with an XML encoding declaration (common in
        # XHTML).  decode_body() already resolved the declared charset, so
        # re-encode as UTF-8 and let the parser use that encoding explicitly.
        root = _parse(decoded.encode("utf-8"), "utf-8")
        if root.find("body") is None:
            raise ArticleParseError("Article HTML has no body")
        _clean(root)
        for heading in root.xpath(".//title | .//h1"):
            if _text(heading).casefold().strip(" .!…") in _BLOCKED_HEADINGS:
                raise ArticleParseError("The page is a login, paywall or error page")
        _resolve_urls(root, base_url)
        summary = Document(root, url=base_url, negative_keywords=_CLUTTER).summary(
            html_partial=True
        )
        extracted = _parse(summary.encode("utf-8"), "utf-8")
        _clean(extracted)
        _resolve_urls(extracted, base_url)
        clean = sanitize_html(etree.tostring(extracted, encoding="unicode", method="html"))
        extracted_root = _parse(clean.encode("utf-8"), "utf-8")
        try:
            _check_prose(extracted_root)
        except ArticleParseError:
            raise
        # Readability can over-prune long modern pages (e.g. 4PDA) into a short
        # lead. Fall back to the densest in-page content block when it provides
        # materially more prose while still passing the same prose/access checks.
        best, best_score = _best_content_node(root)
        if best is not None and best_score >= max(800, _prose_chars(extracted_root) * 2):
                candidate = _parse(etree.tostring(best, encoding="unicode", method="html").encode("utf-8"), "utf-8")
                for node in list(candidate.iterdescendants()):
                    if not isinstance(node.tag, str):
                        continue
                    classes = set((node.get("class") or "").lower().split())
                    if node.tag == "article" and node is not candidate and classes.intersection({"post", "card", "news-item", "story"}):
                        node.drop_tree()
                _clean(candidate)
                _resolve_urls(candidate, base_url)
                candidate_html = sanitize_html(
                    etree.tostring(candidate, encoding="unicode", method="html"))
                if candidate_html.strip():
                    try:
                        candidate_root = _parse(candidate_html.encode("utf-8"), "utf-8")
                        _check_prose(candidate_root)
                    except ArticleParseError:
                        pass
                    else:
                        if _prose_chars(candidate_root) > _prose_chars(extracted_root):
                            return candidate_html
        return clean
    except ArticleParseError:
        raise
    except (etree.LxmlError, ValueError, LookupError, TypeError, AssertionError) as exc:
        raise ArticleParseError("Invalid or malformed article HTML") from exc
