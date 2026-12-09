from __future__ import annotations

import html
from datetime import datetime
from html.parser import HTMLParser

import subprocess

from PySide6.QtCore import QUrl, QTimer, Signal
from PySide6.QtGui import QDesktopServices, QTextDocument
from PySide6.QtWidgets import QTextBrowser

from app.core.i18n import tr
from app.core.logger import log
from app.core.settings import SETTINGS
from app.core.typography import font_css
from app.parsers.platforms import NO_FULL_TEXT_KINDS
from app.parsers.youtube import item_video_id
from app.services.image_cache import safe_image_url
from app.services.image_worker import ImageWorker
from app.ui.theme import DEFAULT_ACCENT, article_colors
from app.utils.sanitize import sanitize_html, strip_tags


MAX_ARTICLE_IMAGES = 12


def open_http_url(url: QUrl) -> None:
    if not (url.isValid() and url.scheme().lower() in {"http", "https"} and url.host()):
        return
    browser = SETTINGS.get("browser", "system")
    if browser and browser != "system":
        try:
            subprocess.Popen([str(browser), url.toString()])
            return
        except (OSError, ValueError, subprocess.SubprocessError):
            log().warning("Could not launch the configured browser; using the system one",
                          exc_info=True)
    QDesktopServices.openUrl(url)


def format_date(timestamp: float | None) -> str:
    if timestamp is None:
        return ""
    try:
        return datetime.fromtimestamp(timestamp).strftime(tr("date_format"))
    except (ValueError, OSError, OverflowError):
        return ""


def _article_css(colors: dict, *, full: bool) -> str:
    styles = colors["styles"]

    def role_color(role: str, fallback: str) -> str:
        return styles[role]["color"] or fallback

    parts = [
        "body { " + font_css(styles["article_body"], colors["text"]) + " margin: 24px; } ",
        "h1 { " + font_css(styles["article_title"], colors["heading"]) + " } ",
    ]
    if full:
        parts.extend((
            "p { line-height: 1.45; } ",
            ".meta { " + font_css(styles["article_meta"], colors["meta"]) + " } ",
            "a { " + font_css(styles["article_link"], colors["link"]) + " } ",
            "h2, h3, h4, h5, h6 { " + font_css(
                styles["article_heading"], role_color("article_heading", colors["heading"])) + " } ",
            "blockquote { " + font_css(
                styles["article_quote"], role_color("article_quote", colors["text"])) +
            " margin: 12px 18px; } ",
            "pre, code { " + font_css(
                styles["article_code"], role_color("article_code", colors["text"])) + " } ",
            "figcaption { " + font_css(
                styles["article_caption"], role_color("article_caption", colors["meta"])) + " } ",
            "th { " + font_css(styles["article_table_header"], role_color(
                "article_table_header", colors["heading"])) + " } ",
            f'hr {{ border: none; border-top: 1px solid {colors["border"]}; }}',
        ))
    return "".join(parts)


class _ImageMarkup(HTMLParser):
    def __init__(self, images: dict, width: int) -> None:
        super().__init__(convert_charrefs=False)
        self.images = images
        self.width = width
        self.urls: list[str] = []
        self.parts: list[str] = []
        self.count = 0

    def handle_starttag(self, tag, attrs):
        if tag != "img":
            self.parts.append(self.get_starttag_text())
            return
        attributes = dict(attrs)
        url = attributes.get("src", "")
        if not safe_image_url(url) or self.count >= MAX_ARTICLE_IMAGES:
            return
        url = QUrl(url).toString()
        self.count += 1
        if url not in self.urls:
            self.urls.append(url)
        image = self.images.get(url)
        width, height = 24, 24
        if image is not None:
            width = min(self.width, image.width())
            height = max(1, round(image.height() * width / image.width()))
        alt = html.escape(attributes.get("alt", ""), quote=True)
        # QTextDocument lays images out inline, so article text would otherwise
        # flow beside the image: start every image on a fresh line.
        self.parts.append('<br>')
        self.parts.append(f'<img src="{html.escape(url, quote=True)}" alt="{alt}" '
                          f'width="{width}" height="{height}">')

    def handle_endtag(self, tag):
        self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        self.parts.append(data)

    def handle_entityref(self, name):
        self.parts.append(f"&{name};")

    def handle_charref(self, name):
        self.parts.append(f"&#{name};")


class ArticleViewer(QTextBrowser):
    images_finished = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("articleViewer")
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.anchorClicked.connect(open_http_url)
        self._images: dict = {}
        self._failed_images: set[str] = set()
        self.image_urls: list[str] = []
        self._entry: dict | None = None
        self._item_key = None
        self._worker_key = None
        self._image_worker: ImageWorker | None = None
        self._images_enabled = True
        self._stopping_images = False
        # Debounce re-renders during window resize: every resizeEvent would
        # rebuild the full HTML (image widths depend on viewport width).
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(200)
        self._resize_timer.timeout.connect(self._rerender_after_resize)
        self.show_placeholder()

    @property
    def is_loading_images(self) -> bool:
        return self._image_worker is not None

    def loadResource(self, resource_type, name):
        url = name.toString()
        if resource_type == QTextDocument.ResourceType.ImageResource and url in self.image_urls:
            return self._images.get(url)
        return None

    def set_images_enabled(self, enabled: bool) -> None:
        self._images_enabled = enabled
        if not enabled and self._image_worker is not None:
            self._image_worker.cancel()
        elif enabled:
            self._start_image_loading()

    def stop_images(self) -> None:
        self._stopping_images = True
        if self._image_worker is not None:
            self._image_worker.cancel()

    def wait_for_images(self) -> None:
        if self._image_worker is not None:
            self._image_worker.wait()

    def show_placeholder(self) -> None:
        self._entry = None
        self._item_key = None
        self.image_urls = []
        self._images.clear()
        self._failed_images.clear()
        if self._image_worker is not None:
            self._image_worker.cancel()
        self.setPlainText(tr("viewer_placeholder"))

    def show_article(self, item: dict) -> None:
        key = item.get("id", (item.get("title"), item.get("full_text"), item.get("summary")))
        if key != self._item_key:
            self._images.clear()
            self._failed_images.clear()
        self._item_key = key
        self._entry = dict(item)
        self._render_article()
        self._start_image_loading()

    def retranslate(self) -> None:
        if self._entry is None:
            self.show_placeholder()
        else:
            self._render_article()

    def _render_article(self) -> None:
        item = self._entry
        if item is None:
            return
        title = html.escape(item.get("title") or tr("untitled"))
        source = html.escape(item.get("source_name") or "")
        date = html.escape(format_date(item.get("published")))
        colors = article_colors(
            str(SETTINGS.get("theme", "light")), SETTINGS.get("accent", DEFAULT_ACCENT),
            SETTINGS.get("base_color", ""), SETTINGS.get("fonts", {}),
            SETTINGS.get("separator_color", ""))
        if item_video_id(item) is not None:
            # TZ 7.x: a YouTube item shows only its title - the inline player
            # is embedded by the main window next to this viewer.
            self.image_urls = []
            self.setHtml(
                '<html><head><style>'
                + _article_css(colors, full=False) +
                '</style></head>'
                f'<body><h1>{title}</h1></body></html>'
            )
            return
        body = sanitize_html(item.get("full_text") or item.get("summary") or "")
        if item.get("full_text"):
            start = body.find("<h1>")
            end = body.find("</h1>", start)
            if (start >= 0 and end > start and not strip_tags(body[:start])
                    and strip_tags(body[start + 4:end]).casefold() == strip_tags(title).casefold()):
                body = body[:start] + body[end + 5:]
        state = (0 if item.get("source_kind", "rss") in NO_FULL_TEXT_KINDS
                 else item.get("full_text_state", 0))
        hint = tr("article_loading") if state == 1 else tr("article_failed") if state == 3 else ""
        notice = f'<p class="meta">{html.escape(hint)}</p>' if hint else ""
        markup = _ImageMarkup(self._images, max(1, min(640, self.viewport().width() - 48)))
        markup.feed(body)
        markup.close()
        self.image_urls = markup.urls
        body = "".join(markup.parts)
        self.setHtml(
            '<html><head><style>'
            + _article_css(colors, full=True) +
            '</style></head>'
            f'<body><h1>{title}</h1><p class="meta">{source}  {date}</p>{notice}<hr>{body}</body></html>'
        )

    def _start_image_loading(self) -> None:
        if self._stopping_images or not self._images_enabled:
            return
        wanted = [url for url in self.image_urls if url not in self._images
                  and url not in self._failed_images]
        worker = self._image_worker
        if worker is not None:
            if (self._worker_key != self._item_key
                    or any(url not in self.image_urls for url in worker.urls)
                    or any(url not in worker.urls for url in wanted)):
                worker.cancel()
            return
        if not wanted:
            return
        self._worker_key = self._item_key
        self._image_worker = ImageWorker(wanted, self)
        self._image_worker.loaded.connect(self._image_loaded)
        self._image_worker.finished.connect(self._images_loaded)
        self._image_worker.start()

    def _image_loaded(self, url, image) -> None:
        if (self._stopping_images or not self._images_enabled or self._worker_key != self._item_key
                or url not in self.image_urls):
            return
        self._images[url] = image
        scroll = self.verticalScrollBar().value()
        self._render_article()
        self.verticalScrollBar().setValue(scroll)

    def _images_loaded(self) -> None:
        worker = self._image_worker
        self._image_worker = None
        if not worker.cancelled and self._worker_key == self._item_key:
            self._failed_images.update(url for url in worker.urls if url not in self._images)
        worker.deleteLater()
        self._start_image_loading()
        self.images_finished.emit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._images and self._entry is not None:
            self._resize_timer.start()

    def _rerender_after_resize(self) -> None:
        if self._images and self._entry is not None:
            scroll = self.verticalScrollBar().value()
            self._render_article()
            self.verticalScrollBar().setValue(scroll)
