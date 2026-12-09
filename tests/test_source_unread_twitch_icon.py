import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from app.core import paths
from app.core.typography import resolve_font_styles
from app.parsers.platforms import TWITCH_DROPS_KIND
from app.ui.main_window import MainWindow


def source(**changes):
    value = {
        "id": 1, "name": "Source", "kind": "rss", "url": "https://example.test/feed",
        "enabled": 1, "hidden": 0, "priority": 0, "added_at": 1, "updated_at": 1,
        "last_error": None, "last_status": "ok",
    }
    value.update(changes)
    return value


class SourceUnreadAndTwitchIconTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_source_name_is_bold_only_when_it_has_unread_articles(self):
        window = MainWindow.__new__(MainWindow)
        window._source_icons = {}
        window._avatar_urls = {}
        window._favicon_urls = {}
        window.windowIcon = lambda: QIcon()
        palette = {key: "#000000" for key in ("disabled", "ok", "error", "checking")}
        kwargs = {
            "font_styles": resolve_font_styles({}),
            "icon": QIcon(),
            "palette": palette,
            "accent": "#0067c0",
            "disabled_color": "#8a93a0",
        }
        regular = window._build_source_cells(source(), 2, 0, "ok", False, **kwargs)[1]
        unread = window._build_source_cells(source(), 2, 1, "ok", False, **kwargs)[1]
        read_hidden = window._build_source_cells(source(hidden=1), 2, 0, "hidden", False, **kwargs)[1]
        unread_hidden = window._build_source_cells(source(hidden=1), 2, 1, "hidden", False, **kwargs)[1]
        self.assertFalse(regular.font().bold())
        self.assertTrue(unread.font().bold())
        self.assertFalse(read_hidden.font().bold())
        self.assertTrue(unread_hidden.font().bold())

    def test_twitch_drops_notification_uses_twitch_icon(self):
        window = MainWindow.__new__(MainWindow)
        window._source_icons = {}
        with patch("app.ui.main_window.repo.get_source", return_value={
                "kind": TWITCH_DROPS_KIND, "id": 4}):
            icon_path, icon = window._notification_icon(4)
        expected = paths.ASSETS_IMAGES / "platforms" / "twitch_drops.png"
        self.assertEqual(Path(icon_path or ""), expected)
        self.assertIsInstance(icon, QIcon)
        self.assertFalse(icon.isNull())
        self.assertTrue(expected.is_file())


if __name__ == "__main__":
    unittest.main()
