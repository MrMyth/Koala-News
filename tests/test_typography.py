import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import ANY, call, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QAbstractItemView, QComboBox, QStyle, QStyleOptionViewItem, QTableWidget,
    QTableWidgetItem,
)

from app.core import paths
from app.core.typography import (
    DEFAULT_FONT_SIZE, FONT_PROPERTIES, FONT_ROLE_KEYS, default_font_settings,
    font_css, resolve_font_styles, safe_font_family, valid_font_family, valid_font_role,
)
from app.ui.theme import article_colors, build_stylesheet, selection_colors

with tempfile.TemporaryDirectory() as initial_directory:
    with patch.object(paths, "SETTINGS_DIR", Path(initial_directory)), \
            patch.object(paths, "CONFIG_PATH", Path(initial_directory) / "config.json"):
        from app.ui.article_delegate import (
            ARTICLE_SOURCE_ROLE, ARTICLE_TITLE_ROLE, ARTICLE_UNREAD_ROLE, ArticleItemDelegate,
        )
        from app.ui.typography import TypographySettingsWidget, font_for_role
        from app.ui.viewer import ArticleViewer, _article_css


class _SettingsStub:
    def __init__(self, values=None):
        self.values = values or {}

    def get(self, key, default=None):
        return self.values.get(key, default)


def _installed_font_family(preferred):
    families = QFontDatabase.families()
    return next((name for name in preferred if name in families),
                families[0] if families else "sans-serif")


class _RecordingArticleItemDelegate(ArticleItemDelegate):
    def __init__(self, parent):
        super().__init__(parent)
        self.painted_fonts = {}

    def paint(self, painter, option, index):
        fonts = []
        set_font = painter.setFont

        def record(font):
            fonts.append(QFont(font))
            set_font(font)

        with patch.object(painter, "setFont", side_effect=record):
            super().paint(painter, option, index)
        if fonts:
            self.painted_fonts[(index.row(), index.column())] = fonts[-1]


class TypographyModelTests(unittest.TestCase):
    def test_defaults_cover_all_roles_and_do_not_share_mutable_values(self):
        defaults = default_font_settings()
        self.assertEqual(tuple(defaults), FONT_ROLE_KEYS)
        for role, style in defaults.items():
            with self.subTest(role=role):
                self.assertEqual(tuple(style), FONT_PROPERTIES)
                self.assertTrue(valid_font_role(style))
        defaults["interface"]["family"] = "Changed"
        self.assertEqual(default_font_settings()["interface"]["family"], "Segoe UI")

    def test_family_size_bold_and_italic_inherit_independently(self):
        styles = resolve_font_styles({
            "interface": {"family": "Georgia", "size": 18, "bold": True, "italic": True},
            "section_heading": {"family": "", "size": 0, "bold": None, "italic": None},
            "article_body": {"family": "Georgia", "size": 19, "bold": True,
                             "italic": False, "color": "#112233"},
            "article_title": {"family": "", "size": 27, "bold": None, "italic": None},
        })
        self.assertEqual(styles["section_heading"], {
            "family": "Georgia", "size": 18, "color": "", "bold": True, "italic": True,
        })
        self.assertEqual(styles["article_title"], {
            "family": "Georgia", "size": 27, "color": "", "bold": True, "italic": False,
        })
        self.assertEqual(styles["article_body"]["color"], "#112233")

    def test_selected_list_roles_inherit_base_roles_and_override_independently(self):
        styles = resolve_font_styles({
            "list_title": {"family": "Georgia", "size": 18, "color": "#112233",
                           "bold": True, "italic": False},
            "list_title_selected": {"family": "", "size": 24, "color": "#ABCDEF",
                                    "bold": False, "italic": True},
            "list_meta": {"size": 11, "bold": False},
            "list_meta_selected": {"size": 0, "bold": None, "italic": None},
            "source_name": {"family": "Verdana", "size": 16},
            "source_name_selected": {"color": "#123456"},
        })
        self.assertEqual(styles["list_title_selected"], {
            "family": "Georgia", "size": 24, "color": "#abcdef",
            "bold": False, "italic": True,
        })
        self.assertEqual(styles["list_meta_selected"], {
            "family": "Georgia", "size": 11, "color": "",
            "bold": False, "italic": False,
        })
        self.assertEqual(styles["source_name_selected"], {
            "family": "Verdana", "size": 16, "color": "#123456",
            "bold": False, "italic": False,
        })

    def test_color_is_automatic_unless_explicitly_set(self):
        colors = article_colors(fonts={"article_title": {"color": "#ABCDEF"}})
        self.assertEqual(colors["heading"], "#abcdef")
        self.assertEqual(colors["text"], "#1b1b1b")
        self.assertEqual(colors["meta"], "#616161")
        self.assertEqual(article_colors(fonts={"article_body": {"color": "#123456"}})["text"],
                         "#123456")

    def test_invalid_configuration_falls_back_without_breaking_resolution(self):
        styles = resolve_font_styles({
            "interface": {"family": "Bad\nname", "size": 1000,
                          "bold": "yes", "italic": 1, "color": "red"},
            "article_title": None,
            "unknown": {"family": "Ignored"},
        })
        self.assertEqual(styles["interface"]["family"], "Segoe UI")
        self.assertEqual(styles["interface"]["size"], DEFAULT_FONT_SIZE)
        self.assertFalse(styles["interface"]["bold"])
        self.assertFalse(styles["interface"]["italic"])
        self.assertEqual(styles["interface"]["color"], "")
        self.assertNotIn("unknown", styles)
        self.assertEqual(styles["article_title"]["size"], 22)

    def test_role_validation_rejects_unknown_properties_and_bad_types(self):
        valid = [{}, {"family": ""}, {"size": 0}, {"size": 96},
                 {"color": "#aBcDeF"}, {"bold": None}, {"italic": False}]
        invalid = [None, [], {"unknown": True}, {"size": True}, {"size": -1},
                   {"size": 97}, {"color": "red"}, {"color": "#12345678"},
                   {"bold": 1}, {"italic": "false"}, {"family": "bad\nname"},
                   {"family": "\ud800"}, {"family": "x" * 129}]
        for value in valid:
            with self.subTest(valid=value):
                self.assertTrue(valid_font_role(value))
        for value in invalid:
            with self.subTest(invalid=value):
                self.assertFalse(valid_font_role(value))
        self.assertTrue(valid_font_family("Segoe UI"))
        self.assertTrue(valid_font_family("Шрифт"))

    def test_font_css_cannot_escape_its_declarations(self):
        css = font_css({"family": 'Segoe"; color: red; /*', "size": 20,
                        "bold": True, "italic": True}, "#123456")
        self.assertIn('font-family: "Segoe color red";', css)
        self.assertIn("font-size: 20px;", css)
        self.assertIn("font-weight: 600;", css)
        self.assertIn("font-style: italic;", css)
        self.assertIn("color: #123456;", css)
        self.assertNotIn("color: red", css)
        self.assertIn("font-size: 13px;", font_css({"size": 0}, "invalid"))
        for size in range(1, 6):
            with self.subTest(size=size):
                self.assertIn(f"font-size: {size}px;", font_css({"size": size}, "#112233"))
        self.assertEqual(safe_font_family('";}/*'), "sans-serif")


class TypographyRenderingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_stylesheet_uses_roles_and_custom_separator_but_not_brand_role(self):
        fonts = {
            "interface": {"family": "Interface Test", "size": 15, "color": "#112233"},
            "section_heading": {"family": "Heading Test", "size": 25, "color": "#445566"},
            "table_cell": {"family": "Table Test", "size": 11, "color": "#778899"},
            "button": {"family": "Button Test", "size": 16, "bold": True},
        }
        sheet = build_stylesheet(fonts=fonts, separator_color="#654321")
        for fragment in (
            'QWidget { font-family: "Interface Test"; font-size: 15px;',
            "font-style: normal; color: #112233;",
            'QLabel#heading { font-family: "Heading Test"; font-size: 25px;',
            "font-style: normal; color: #445566;",
            'QTableWidget, QTreeWidget { font-family: "Table Test"; font-size: 11px;',
            'QPushButton { font-family: "Button Test"; font-size: 16px; font-weight: 600;',
            "QFrame#headerSeparator", "QSplitter::handle", "QMenu::separator", "#654321",
        ):
            self.assertIn(fragment, sheet)
        brand = sheet.split("QLabel#appBrandLabel", 1)[1].split("}", 1)[0]
        self.assertIn('font-family: "Segoe UI"', brand)
        self.assertNotIn("Heading Test", brand)
        self.assertNotIn("Interface Test", brand)
        self.assertIn("QStackedWidget { background: #2b2b2b; }", build_stylesheet("dark"))

    def test_article_html_uses_all_article_roles_and_separator(self):
        fonts = {
            "article_title": {"family": "Title Test", "size": 31, "color": "#112233",
                              "bold": True},
            "article_body": {"family": "Body Test", "size": 18, "color": "#223344",
                             "bold": False, "italic": False},
            "article_meta": {"family": "Meta Test", "size": 13, "color": "#334455"},
            "article_link": {"family": "Link Test", "size": 17, "color": "#445566"},
            "article_heading": {"family": "Heading Test", "size": 24, "color": "#556677"},
            "article_quote": {"family": "Quote Test", "size": 16, "color": "#667788",
                              "italic": True},
            "article_code": {"family": "Code Test", "size": 15, "color": "#778899"},
            "article_caption": {"family": "Caption Test", "size": 12, "color": "#8899aa",
                                "italic": True},
            "article_table_header": {"family": "Table Test", "size": 14, "color": "#99aabb",
                                     "bold": True},
        }
        settings = _SettingsStub({"theme": "light", "accent": "#0067c0", "base_color": "",
                                  "fonts": fonts, "separator_color": "#abcdef"})
        item = {
            "id": "typography", "title": "Article", "source_name": "Source", "published": 1.0,
            "full_text": (
                '<p style="color: red; font-family: Inline Evil">Body '
                '<a href="https://example.test/">link</a></p>'
                '<h2>Heading</h2><blockquote>Quote</blockquote><pre><code>Code</code></pre>'
                '<figure><figcaption>Caption</figcaption></figure>'
                '<table><tr><th>Header</th><td>Cell</td></tr></table><hr>'
            ),
        }
        with patch("app.ui.viewer.SETTINGS", settings):
            viewer = ArticleViewer()
            self.addCleanup(viewer.close)
            viewer.show_article(item)
            markup = viewer.toHtml()
        for family in ("Title Test", "Body Test", "Meta Test", "Link Test", "Heading Test",
                       "Quote Test", "Code Test", "Caption Test", "Table Test"):
            self.assertIn(f"font-family:'{family}'", markup)
        for color in ("#112233", "#223344", "#334455", "#445566", "#556677", "#667788",
                      "#778899", "#8899aa", "#99aabb"):
            self.assertIn(color, markup)
        css = _article_css(article_colors(fonts=fonts, separator_color="#abcdef"), full=True)
        self.assertIn("border-top: 1px solid #abcdef;", css)
        self.assertIn("<hr", markup)
        self.assertNotIn("Inline Evil", markup)
        self.assertNotIn("color: red", markup)

    def test_editor_round_trips_defaults_and_independent_tristate_values(self):
        settings = _SettingsStub({"language": "en"})
        with patch("app.core.i18n.SETTINGS", settings):
            editor = TypographySettingsWidget()
            self.addCleanup(editor.close)
            defaults = default_font_settings()
            self.assertEqual(editor.values(),
                             {f"fonts.{role}": defaults[role] for role in FONT_ROLE_KEYS})
            title = {"family": "Georgia", "size": 33, "color": "#123456",
                     "bold": True, "italic": None}
            editor.set_role("article_title", title)
            self.assertEqual(editor.values()["fonts.article_title"], title)
            selected_title = {"family": "Verdana", "size": 21, "color": "#654321",
                              "bold": True, "italic": True}
            editor.set_role("list_title_selected", selected_title)
            self.assertEqual(editor.values()["fonts.list_title_selected"], selected_title)
            self.assertEqual(editor.values()["fonts.list_title"], defaults["list_title"])
            self.assertEqual(editor.values()["fonts.article_heading"],
                             defaults["article_heading"])
            editor.table.setCurrentCell(FONT_ROLE_KEYS.index("article_title"), 0)
            editor._controls["article_title"]["size"].setValue(44)
            editor.reset_role_button.click()
            self.assertEqual(editor.values()["fonts.article_title"], defaults["article_title"])
            editor.set_role("interface", {"family": "Courier New", "size": 20,
                                          "bold": False, "italic": True})
            editor.reset_all_button.click()
            self.assertEqual(editor.values(),
                             {f"fonts.{role}": defaults[role] for role in FONT_ROLE_KEYS})
            self.assertIsInstance(editor._controls["article_title"]["bold"], QComboBox)
            resolved = resolve_font_styles()
            font = font_for_role("article_title", resolved, QFont("Base"))
            self.assertEqual(font.family(), "Segoe UI")
            self.assertEqual(font.pixelSize(), 22)
            self.assertTrue(font.bold())
            self.assertFalse(font.italic())

    def test_article_delegate_uses_selected_list_roles_and_reserves_their_size(self):
        fonts = {
            "list_title_selected": {
                "family": _installed_font_family(("Segoe UI", "Arial")), "size": 28,
                "color": "#123456", "bold": True, "italic": True,
            },
            "source_name_selected": {
                "family": _installed_font_family(("Arial", "Segoe UI")), "size": 20,
                "color": "#234567", "bold": False, "italic": False,
            },
            "list_meta_selected": {
                "family": _installed_font_family(("Courier New", "Consolas")), "size": 18,
                "color": "#345678", "bold": False, "italic": True,
            },
        }
        styles = resolve_font_styles(fonts)
        widget = QTableWidget(1, 4)
        self.addCleanup(widget.close)
        title = QTableWidgetItem("Fallback title")
        title.setData(ARTICLE_TITLE_ROLE, "Selected article title")
        title.setData(ARTICLE_UNREAD_ROLE, False)
        type_item = QTableWidgetItem("RSS / Atom")
        source = QTableWidgetItem("Source")
        source.setData(ARTICLE_SOURCE_ROLE, "Selected source")
        date = QTableWidgetItem("26.11.2026")
        for column, item in enumerate((title, type_item, source, date)):
            widget.setItem(0, column, item)
        delegate = _RecordingArticleItemDelegate(widget)
        pixmap = QPixmap(480, 80)
        pixmap.fill(QColor("#ffffff"))
        option = QStyleOptionViewItem()
        option.widget = widget
        option.palette = widget.palette()
        option.state = QStyle.StateFlag.State_Enabled | QStyle.StateFlag.State_Selected
        painter = QPainter(pixmap)
        settings = _SettingsStub({"fonts": fonts})
        roles = ("list_title_selected", "list_meta_selected",
                 "source_name_selected", "list_meta_selected")
        with patch("app.ui.article_delegate.SETTINGS", settings), \
                patch("app.ui.article_delegate.font_for_role", wraps=font_for_role) as role_font:
            for column in range(4):
                option.rect = QRect(column * 120, 0, 120, 70)
                index = widget.indexFromItem(widget.item(0, column))
                delegate.paint(painter, option, index)
            option.state = QStyle.StateFlag.State_Enabled
            for column, role in enumerate(roles):
                index = widget.indexFromItem(widget.item(0, column))
                expected = font_for_role(role, styles)
                painted = delegate.painted_fonts[(0, column)]
                with self.subTest(role=role):
                    self.assertEqual(painted.family(), expected.family())
                    self.assertEqual(painted.pixelSize(), expected.pixelSize())
                    self.assertEqual(painted.bold(), expected.bold())
                    self.assertEqual(painted.italic(), expected.italic())
                    self.assertGreater(QFontMetrics(painted).height(), 0)
                    self.assertGreaterEqual(delegate.sizeHint(option, index).height(),
                                            QFontMetrics(expected).height() + 14)
        painter.end()
        for role in roles:
            role_font.assert_any_call(role, ANY)
        # Pixel colors are supplementary to the explicit role/font/metrics
        # contract and are not the only evidence that each role was applied.
        image = pixmap.toImage()
        for column, color in enumerate(("#123456", "#345678", "#234567", "#345678")):
            target = QColor(color)
            visible_pixels = sum(
                max(abs(image.pixelColor(x, y).red() - target.red()),
                    abs(image.pixelColor(x, y).green() - target.green()),
                    abs(image.pixelColor(x, y).blue() - target.blue())) <= 12
                for y in range(4, 66)
                for x in range(column * 120 + 4, column * 120 + 116)
            )
            self.assertGreater(visible_pixels, 0, f"column {column}")

    def test_selected_article_delegate_keeps_text_in_every_column(self):
        fonts = {
            "list_title_selected": {
                "family": _installed_font_family(("Segoe UI", "Arial")), "size": 17,
                "bold": True, "italic": False,
            },
            "source_name_selected": {
                "family": _installed_font_family(("Arial", "Segoe UI")), "size": 15,
                "bold": False, "italic": True,
            },
            "list_meta_selected": {
                "family": _installed_font_family(("Courier New", "Consolas")), "size": 14,
                "bold": False, "italic": False,
            },
        }
        styles = resolve_font_styles(fonts)
        roles = ("list_title_selected", "list_meta_selected",
                 "source_name_selected", "list_meta_selected")
        variants = (
            ("light", "#0067c0", ""),
            ("dark", "#6f42c1", ""),
            ("color", "#107c41", ""),
            ("light", "#0067c0", "#123456"),
        )
        for theme, accent, custom_color in variants:
            with self.subTest(theme=theme, custom_color=custom_color):
                widget = QTableWidget(2, 4)
                self.addCleanup(widget.close)
                widget.setObjectName("itemsList")
                widget.setStyleSheet(build_stylesheet(
                    theme, accent, article_selection_color=custom_color))
                widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
                widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
                for column in range(4):
                    widget.setColumnWidth(column, 180)
                rows = (
                    ("Selected article title", "RSS / Atom", "Selected source", "26.11.2026"),
                    ("Other article title", "Twitch Drops", "Other source", "25.11.2026"),
                )
                for row, texts in enumerate(rows):
                    for column, text in enumerate(texts):
                        item = QTableWidgetItem(text)
                        if column == 0:
                            item.setData(ARTICLE_TITLE_ROLE, text)
                            item.setData(ARTICLE_UNREAD_ROLE, False)
                        elif column == 2:
                            item.setData(ARTICLE_SOURCE_ROLE, text)
                        widget.setItem(row, column, item)
                delegate = _RecordingArticleItemDelegate(widget)
                widget.setItemDelegate(delegate)
                widget.resize(760, 120)
                settings = _SettingsStub({
                    "theme": theme, "accent": accent,
                    "article_selection_color": custom_color, "fonts": fonts,
                })
                with patch("app.ui.article_delegate.SETTINGS", settings), \
                        patch("app.ui.article_delegate.font_for_role",
                              wraps=font_for_role) as role_font:
                    widget.show()
                    self.app.processEvents()
                    widget.setCurrentCell(0, 0)
                    for _ in range(3):
                        self.app.processEvents()
                    for column, role in enumerate(roles):
                        painted = delegate.painted_fonts[(0, column)]
                        expected = font_for_role(role, styles)
                        with self.subTest(column=column, role=role):
                            self.assertEqual(painted.family(), expected.family())
                            self.assertEqual(painted.pixelSize(), expected.pixelSize())
                            self.assertEqual(painted.bold(), expected.bold())
                            self.assertEqual(painted.italic(), expected.italic())
                            self.assertGreater(QFontMetrics(painted).height(), 0)
                            self.assertGreaterEqual(widget.rowHeight(0),
                                                    QFontMetrics(expected).height())
                    role_font.assert_has_calls([call(role, ANY) for role in roles],
                                               any_order=True)
                    image = widget.viewport().grab().toImage()
                # Rendered foreground pixels supplement the font contract above.
                _, foreground = selection_colors(theme, accent, custom_color)
                target = QColor(foreground)
                for column in range(4):
                    left = widget.columnViewportPosition(column) + 2
                    top = 2
                    width = widget.columnWidth(column) - 4
                    height = widget.rowHeight(0) - 4
                    visible_pixels = 0
                    for y in range(top, top + height):
                        for x in range(left, left + width):
                            color = image.pixelColor(x, y)
                            distance = max(
                                abs(color.red() - target.red()),
                                abs(color.green() - target.green()),
                                abs(color.blue() - target.blue()),
                            )
                            if distance <= 12:
                                visible_pixels += 1
                    self.assertGreater(visible_pixels, 0, f"column {column}")

    def test_article_delegate_reads_table_columns_and_unread_state_from_data_role(self):
        widget = QTableWidget(1, 4)
        self.addCleanup(widget.close)
        title = QTableWidgetItem("Fallback title")
        title.setData(ARTICLE_TITLE_ROLE, "Article title")
        title.setData(ARTICLE_UNREAD_ROLE, True)
        type_item = QTableWidgetItem("RSS / Atom")
        source = QTableWidgetItem("Source")
        source.setData(ARTICLE_SOURCE_ROLE, "Source name")
        date = QTableWidgetItem("24.11.2026")
        font = title.font()
        font.setBold(False)
        title.setFont(font)
        for column, item in enumerate((title, type_item, source, date)):
            widget.setItem(0, column, item)
        delegate = ArticleItemDelegate(widget)
        pixmap = QPixmap(480, 50)
        option = QStyleOptionViewItem()
        option.rect = QRect(0, 0, 160, 40)
        option.widget = widget
        option.palette = widget.palette()
        option.state = QStyle.StateFlag.State_Enabled
        painter = QPainter(pixmap)
        with patch("app.ui.article_delegate.SETTINGS", _SettingsStub()), \
                patch("app.ui.article_delegate.font_for_role", wraps=font_for_role) as role_font:
            for column in range(4):
                option.rect = QRect(column * 120, 0, 120, 40)
                index = widget.indexFromItem(widget.item(0, column))
                delegate.paint(painter, option, index)
                self.assertGreater(delegate.sizeHint(option, index).height(), 0)
        painter.end()
        role_font.assert_any_call("list_title", ANY)
        role_font.assert_any_call("source_name", ANY)
        role_font.assert_any_call("list_meta", ANY)
        self.assertTrue(title.data(ARTICLE_UNREAD_ROLE))
        self.assertFalse(title.font().bold())
        title.setData(ARTICLE_UNREAD_ROLE, False)
        self.assertFalse(title.data(ARTICLE_UNREAD_ROLE))


if __name__ == "__main__":
    unittest.main()
