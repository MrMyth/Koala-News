"""Shared fixtures for tests."""
import atexit
import os
import tempfile
from pathlib import Path
from xml.etree import ElementTree

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice, QObject, QTimer, Signal
from PySide6.QtGui import QColor, QImage

from app.core import paths as _paths


_TEST_SETTINGS_DIR = tempfile.TemporaryDirectory(prefix="koala-news-tests-")
_paths.CONFIG_PATH = Path(_TEST_SETTINGS_DIR.name) / "config.json"
atexit.register(_TEST_SETTINGS_DIR.cleanup)


def source_total(source_id):
    from app.database.repo import source_item_counts

    return source_item_counts().get(source_id, {}).get("total", 0)


def check_history(database, source_id):
    """Read check history, which has no public repository read API."""
    return database.read(lambda conn: [
        dict(row) for row in conn.execute(
            "SELECT * FROM check_history WHERE source_id=? ORDER BY id DESC",
            (source_id,),
        )
    ])


def favorite_word(word, **changes):
    value = {
        "word": word,
        "scope": "all",
        "source_ids": [],
        "case_sensitive": False,
        "whole_word": False,
    }
    value.update(changes)
    return value


def insert_new_items(source_id, items, *, cross_feed_dedup=False):
    from app.database import repo

    return repo.DB.write(lambda conn: repo._insert_new_items(
        conn, source_id, items, cross_feed_dedup=cross_feed_dedup))


def apply_rules(item_ids):
    from app.database import repo

    return repo.DB.write(lambda conn: repo._apply_rules_in_conn(
        conn, item_ids, repo._list_rules(conn)))


def integrity_check(database):
    from app.database.db import DatabaseError

    try:
        return database.read(lambda conn: conn.execute(
            "PRAGMA integrity_check").fetchone()[0] == "ok")
    except DatabaseError:
        return False


def raster_bytes(width=32, height=16, image_format="PNG", color="red"):
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, image_format):
        raise AssertionError("Test image encoder unavailable: " + image_format)
    body = bytes(buffer.data())
    buffer.close()
    return body


def youtube_atom(*entries):
    video_id = "dQw4w9WgXcQ"
    channel_id = "UC" + "a" * 22
    feed_url = "https://www.youtube.com/feeds/videos.xml?channel_id=" + channel_id
    thumbnail = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    root = ElementTree.Element("feed", {
        "xmlns": "http://www.w3.org/2005/Atom",
        "xmlns:yt": "http://www.youtube.com/xml/schemas/2015",
        "xmlns:media": "http://search.yahoo.com/mrss/",
    })
    ElementTree.SubElement(root, "title").text = "Video channel"
    ElementTree.SubElement(root, "id").text = "yt:channel:" + channel_id
    ElementTree.SubElement(root, "yt:channelId").text = channel_id
    ElementTree.SubElement(root, "link", {"rel": "self", "href": feed_url})
    for spec in entries:
        entry = ElementTree.SubElement(root, "entry")
        entry_video_id = spec.get("video_id", video_id)
        ElementTree.SubElement(entry, "id").text = "yt:video:" + entry_video_id
        ElementTree.SubElement(entry, "yt:videoId").text = entry_video_id
        ElementTree.SubElement(entry, "yt:channelId").text = channel_id
        ElementTree.SubElement(entry, "title").text = "Video title"
        ElementTree.SubElement(entry, "link", {
            "rel": "alternate", "type": "text/html",
            "href": spec.get("url", f"https://www.youtube.com/watch?v={video_id}"),
        })
        author = ElementTree.SubElement(entry, "author")
        ElementTree.SubElement(author, "name").text = "Channel author"
        ElementTree.SubElement(author, "uri").text = (
            "https://www.youtube.com/channel/" + channel_id)
        ElementTree.SubElement(entry, "published").text = "2024-05-01T12:30:00Z"
        ElementTree.SubElement(entry, "updated").text = "2024-05-02T12:30:00Z"
        for field in ("summary", "content"):
            if field in spec:
                ElementTree.SubElement(entry, field, {"type": "html"}).text = spec[field]
        group = ElementTree.SubElement(entry, "media:group")
        ElementTree.SubElement(group, "media:title").text = "Video title"
        ElementTree.SubElement(group, "media:content", {
            "url": f"https://www.youtube.com/v/{entry_video_id}?version=3",
            "type": "application/x-shockwave-flash", "width": "640", "height": "390",
        })
        ElementTree.SubElement(group, "media:player", {
            "url": spec.get("player_url", "javascript:alert(1)"),
        })
        for url in spec.get("thumbnails", [thumbnail]):
            ElementTree.SubElement(group, "media:thumbnail", {
                "url": url, "width": "480", "height": "360",
            })
        if spec.get("description", "Video description") is not None:
            ElementTree.SubElement(group, "media:description").text = spec.get(
                "description", "Video description")
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)


class FakeNetMonitor(QObject):
    state_checked = Signal(bool)
    finished = Signal()
    initial_state = True

    def __init__(self, parent=None):
        super().__init__(parent)
        self.online = self.initial_state
        self.cancelled = False
        self.requests = 0

    def start(self):
        if self.online is not None:
            self.state_checked.emit(self.online)

    def request_check(self):
        self.requests += 1
        if not self.cancelled and self.online is not None:
            self.state_checked.emit(self.online)

    def cancel(self):
        if not self.cancelled:
            self.cancelled = True
            QTimer.singleShot(0, self.finished.emit)

    def wait(self, timeout=-1):
        return True
