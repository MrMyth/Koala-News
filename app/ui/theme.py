"""Lightweight Windows 11-like styling built from Qt stylesheets only.

A single QSS string is generated from the selected theme, accent and base
color and applied to the application.  Qt QSS cannot draw chevron glyphs (the
border-triangle trick renders as a filled dot), so the combo/spinbox arrows
use tiny SVG files from the bundled assets
(assets/images/arrow_{up,down}_{light,dark}.svg).

Themes (TZ 9.x):
- light:  neutral light surfaces with a subtle base-color tint (Metro style);
- dark:   neutral dark surfaces with the same subtle tint;
- color:  the base color paints the whole surface set (a "colored" theme).
"""
from __future__ import annotations

import re

from app.core import paths
from app.core.typography import font_css, resolve_font_styles


# The pickable palette (TZ 9.4): a Fluent-like set of accent colors.
PALETTE_COLORS: list[str] = [
    "#0078d4", "#0067c0", "#4f6bed", "#6f42c1", "#b146c2", "#c23972",
    "#d13438", "#da3b01", "#c75b00", "#b58a00", "#107c41", "#0e8a5f",
    "#00b294", "#0099bc", "#5b6470", "#847545", "#4c4a48", "#2d2d2d",
    "#8e562e", "#5d5a58", "#7e8351", "#00cccc", "#e3008c", "#77004d",
]

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

DEFAULT_ACCENT = "#0067c0"
HEADER_SEPARATOR_WIDTH = 1
HEADER_SEPARATOR_HEIGHT = 30
ROW_SEPARATOR_WIDTH = 1
ARTICLE_SPLITTER_HANDLE_WIDTH = 8
ARTICLE_SPLITTER_INITIAL_SIZES = (480, 560)
CHECKING_COLOR = "#f59e0b"
DISABLED_COLOR = "#8a93a0"
NET_CHECKING_COLOR = "#586a7f"
_OK_DEFAULT = "#187344"
_ERROR_DEFAULT = "#b42318"


def normalize_hex(color: str | None, fallback: str = DEFAULT_ACCENT) -> str:
    """Normalize a six-digit HEX color, or return ``fallback`` when invalid."""
    value = str(color or "").strip().lower()
    if not _HEX_RE.match(value):
        return fallback
    return value


def mix_colors(a: str, b: str, ratio: float) -> str:
    """Blend two hex colors: ratio 0 -> a, ratio 1 -> b."""
    a = normalize_hex(a)
    b = normalize_hex(b, a)
    ratio = max(0.0, min(1.0, ratio))
    result = []
    for channel in range(3):
        first = int(a[1 + channel * 2:3 + channel * 2], 16)
        second = int(b[1 + channel * 2:3 + channel * 2], 16)
        result.append(round(first + (second - first) * ratio))
    return "#{:02x}{:02x}{:02x}".format(*result)


def luminance(color: str) -> float:
    """WCAG relative luminance of an sRGB color in the range 0..1."""
    color = normalize_hex(color)
    channels = []
    for channel in range(3):
        value = int(color[1 + channel * 2:3 + channel * 2], 16) / 255
        channels.append(value / 12.92 if value <= 0.04045
                        else ((value + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(first: str, second: str) -> float:
    """WCAG contrast ratio between two colors."""
    first_luminance = luminance(first)
    second_luminance = luminance(second)
    return ((max(first_luminance, second_luminance) + 0.05)
            / (min(first_luminance, second_luminance) + 0.05))


def readable_foreground(background: str) -> str:
    """Choose dark or light text with the stronger WCAG contrast."""
    background = normalize_hex(background)
    return ("#000000" if contrast_ratio(background, "#000000")
            >= contrast_ratio(background, "#ffffff") else "#ffffff")


def accent_colors(accent: str) -> dict[str, str]:
    """Derive the accent role set from a six-digit HEX color."""
    primary = normalize_hex(accent)
    return {
        "primary": primary,
        "hover": mix_colors(primary, "#000000", 0.12),
        "pressed": mix_colors(primary, "#000000", 0.24),
        "light_bg": mix_colors(primary, "#ffffff", 0.88),
        "light_fg": mix_colors(primary, "#000000", 0.42),
        "dark_bg": mix_colors(primary, "#000000", 0.55),
        "dark_fg": mix_colors(primary, "#ffffff", 0.55),
    }


_LIGHT = {
    "window": "#f3f3f3", "panel": "#ffffff", "view": "#ffffff", "input": "#ffffff",
    "menu": "#ffffff", "border": "#e3e3e3", "border_strong": "#cfcfcf", "grid": "#eeeeee",
    "text": "#1b1b1b", "heading": "#1b1b1b", "secondary": "#616161", "disabled": "#a0a0a0",
    "button": "#ffffff", "button_hover": "#f5f5f5", "button_pressed": "#ececec",
    "button_text": "#1b1b1b", "disabled_bg": "#f5f5f5", "header_bg": "#fafafa",
    "row_alt": "#fafbfc", "hover": "#f2f6fc", "tooltip": "#ffffff", "scroll": "#c9c9c9",
    "scroll_hover": "#a9a9a9", "tooltip_text": "#1b1b1b",
}

_DARK = {
    "window": "#202020", "panel": "#2b2b2b", "view": "#262626", "input": "#2b2b2b",
    "menu": "#303030", "border": "#3a3a3a", "border_strong": "#4d4d4d", "grid": "#343434",
    "text": "#f3f3f3", "heading": "#ffffff", "secondary": "#a8a8a8", "disabled": "#777777",
    "button": "#333333", "button_hover": "#3d3d3d", "button_pressed": "#474747",
    "button_text": "#f3f3f3", "disabled_bg": "#2a2a2a", "header_bg": "#303030",
    "row_alt": "#2c2c2c", "hover": "#344457", "tooltip": "#383838", "scroll": "#5a5a5a",
    "scroll_hover": "#747474", "tooltip_text": "#f3f3f3",
}

# Surfaces that take the base-color tint (Metro-style app coloring).
_TINTED = ("window", "panel", "view", "input", "menu", "button", "button_hover",
           "button_pressed", "disabled_bg", "header_bg", "row_alt", "tooltip")
_TINT_LIGHT = {"color": 0.42}


def _surface_palette(theme: str, base: str) -> dict[str, str]:
    """Light and dark stay neutral; only the color theme uses the base tint."""
    if theme == "dark":
        return dict(_DARK)
    if theme == "color":
        neutral = dict(_LIGHT)
        for key in _TINTED:
            neutral[key] = mix_colors(neutral[key], base, _TINT_LIGHT["color"])
        for key in ("border", "border_strong", "grid", "hover", "scroll", "scroll_hover"):
            neutral[key] = mix_colors(neutral[key], base, 0.30 * 0.6)
        return neutral
    return dict(_LIGHT)


def selection_colors(theme: str = "light", accent: str = DEFAULT_ACCENT,
                     custom_color: str = "") -> tuple[str, str]:
    if custom_color:
        background = normalize_hex(custom_color)
        return background, readable_foreground(background)
    accents = accent_colors(accent)
    if theme == "dark":
        background = accents["dark_bg"]
    else:
        background = accents["light_bg"]
    return background, readable_foreground(background)


def role_color(styles: dict, role: str, fallback: str) -> str:
    """Resolved per-role color, falling back to the theme color."""
    return styles[role]["color"] or fallback


def article_colors(theme: str = "light", accent: str = DEFAULT_ACCENT,
                   base_color: str = "", fonts: dict | None = None,
                   separator_color: str = "") -> dict:
    """Colors and resolved font roles for article HTML."""
    theme = theme if theme in {"light", "dark", "color"} else "light"
    primary = normalize_hex(accent)
    base = normalize_hex(base_color, primary) if base_color else primary
    palette = _surface_palette(theme, base)
    styles = resolve_font_styles(fonts)
    link = mix_colors(primary, "#ffffff", 0.55) if theme == "dark" else primary

    return {
        "text": role_color(styles, "article_body", palette["text"]),
        "heading": role_color(styles, "article_title", palette["heading"]),
        "meta": role_color(styles, "article_meta", palette["secondary"]),
        "link": role_color(styles, "article_link", link),
        "border": (normalize_hex(separator_color) if separator_color
                   else palette["border_strong"]),
        "styles": styles,
    }


def status_colors(ok_color: str | None = "", error_color: str | None = "",
                  theme: str = "light") -> tuple[str, str]:
    """User-configurable «ok»/«error» colors with theme-aware defaults."""
    fallback_ok = "#3fb96f" if theme == "dark" else _OK_DEFAULT
    fallback_error = "#ff7a7a" if theme == "dark" else _ERROR_DEFAULT
    ok = normalize_hex(ok_color, fallback_ok) if ok_color else fallback_ok
    error = normalize_hex(error_color, fallback_error) if error_color else fallback_error
    return ok, error


def build_stylesheet(theme: str = "light", accent: str = DEFAULT_ACCENT,
                     base_color: str = "", ok_color: str = "",
                     error_color: str = "", fonts: dict | None = None,
                     separator_color: str = "",
                     article_selection_color: str = "") -> str:
    """Return the complete QSS for the given theme and typography."""
    if theme not in ("light", "dark", "color"):
        theme = "light"
    a = accent_colors(accent)
    base = normalize_hex(base_color, a["primary"]) if base_color else a["primary"]
    c = _surface_palette(theme, base)
    styles = resolve_font_styles(fonts)
    c["separator"] = normalize_hex(separator_color) if separator_color else c["border_strong"]
    c["primary"] = a["primary"]
    c["primary_hover"] = a["hover"]
    c["primary_pressed"] = a["pressed"]
    c["selected_bg"], c["selected_fg"] = selection_colors(theme, accent)
    c["article_selection_bg"], c["article_selection_fg"] = selection_colors(
        theme, accent, article_selection_color)
    # On strongly tinted surfaces keep text readable.
    if theme == "color" and contrast_ratio(c["window"], c["text"]) < 4.5:
        c["text"] = c["heading"] = c["button_text"] = c["tooltip_text"] = readable_foreground(
            c["window"])
        c["secondary"] = mix_colors(c["window"], "#ffffff", 0.62)
        c["disabled"] = mix_colors(c["window"], "#ffffff", 0.40)
    arrow_variant = "dark" if theme == "dark" else "light"
    arrow_dir = paths.ASSETS_IMAGES.as_posix()

    fallback_colors = {
        "interface": c["text"], "section_heading": c["heading"],
        "button": c["button_text"], "button_primary": readable_foreground(a["primary"]),
        "menu": c["button_text"], "input": c["text"], "tab": c["secondary"],
        "list_title": c["text"], "list_meta": c["secondary"], "list_group": c["heading"],
        "source_name": c["text"], "table_header": c["secondary"], "table_cell": c["text"],
        "status": c["primary"], "tooltip": c["tooltip_text"], "disabled": c["disabled"],
    }

    def role_font(role: str) -> str:
        return font_css(styles[role], styles[role]["color"] or fallback_colors[role])

    def primary_button_font(background: str) -> str:
        color = styles["button_primary"]["color"] or readable_foreground(background)
        return font_css(styles["button_primary"], color)

    parts: list[str] = []
    add = parts.append

    add("QWidget { " + role_font("interface") + " }")
    add("QMainWindow, QWidget#centralWidget, QDialog { background: " + c["window"] + "; }")
    add("QStackedWidget { background: " + c["panel"] + "; }")
    add("QScrollArea#headerScrollArea, QWidget#headerContent { background: transparent; border: none; }")
    add("QFrame#panel { background: " + c["panel"] + "; border: 1px solid " +
        c["border"] + "; border-radius: 12px; }")
    add("#videoPlayerHost { background: transparent; border: none; }")
    add("QFrame#headerSeparator, QFrame#headerSeparator2, QFrame#headerSeparator3, "
        "QFrame#headerSeparator4, QFrame#headerSeparator5, QFrame#headerRowSeparator { background: " +
        c["separator"] + "; border: none; }")
    add("QLabel#appBrandLabel { font-family: \"Segoe UI\"; font-size: 16px; "
        "font-weight: 600; color: " + c["heading"] + "; padding: 2px 0 5px 0; }")
    add("QLabel#heading { " + role_font("section_heading") + " padding: 2px 0 5px 0; }")
    add("QLabel#unreadLabel, QLabel#networkStatusLabel { " + role_font("status") + " }")
    add("QLabel#networkStatusLabel { padding: 0 6px; }")
    add("QLabel#emptyItemsLabel { " + role_font("list_meta") + " padding: 4px; }")
    add("QLabel#platformsListLabel { " + role_font("interface") + " }")

    add("QPushButton { " + role_font("button") + " background: " + c["button"] +
        "; border: 1px solid " + c["border"] + "; border-radius: 8px; "
        "padding: 6px 10px; min-height: 18px; }")
    add("QPushButton:hover { background: " + c["button_hover"] + "; border-color: " +
        c["border_strong"] + "; }")
    add("QPushButton:pressed { background: " + c["button_pressed"] + "; }")
    add("QPushButton:checked { background: " + c["selected_bg"] + "; border-color: " +
        c["primary"] + "; color: " + c["selected_fg"] + "; }")
    add("QPushButton:disabled { color: " + c["disabled"] + "; background: " +
        c["disabled_bg"] + "; border-color: " + c["border"] + "; }")
    add("QPushButton#allItemsButton, QPushButton#unreadItemsButton, "
        "QPushButton#priorityItemsButton, QPushButton#favoriteItemsButton, "
        "QPushButton#bookmarksItemsButton { padding: 5px 9px; border-radius: 999px; }")
    add("QPushButton#sourcesToggleButton, QPushButton#itemsToggleButton, "
        "QPushButton#viewerToggleButton { padding: 5px 7px; }")
    add("QPushButton#lastItemButton, QPushButton#favoriteWordsButton, "
        "QPushButton#priorityButton, QPushButton#markSourcesReadButton, "
        "QPushButton#markAllReadButton { padding: 5px 8px; min-width: 32px; }")
    add("QPushButton#nextUnreadArticleButton { padding: 6px 8px; }")
    add("QPushButton[primary=\"true\"] { " + primary_button_font(c["primary"]) +
        " background: " + c["primary"] + "; border-color: " + c["primary"] + "; }")
    add("QPushButton[primary=\"true\"]:hover { " + primary_button_font(c["primary_hover"]) +
        " background: " + c["primary_hover"] + "; }")
    add("QPushButton[primary=\"true\"]:pressed { " + primary_button_font(c["primary_pressed"]) +
        " background: " + c["primary_pressed"] + "; }")
    add("QToolButton { " + role_font("button") + " background: transparent; "
        "border: 1px solid transparent; border-radius: 6px; padding: 6px; }")
    add("QToolButton:hover { background: " + c["button_hover"] + "; border-color: " +
        c["border"] + "; }")
    add("QToolButton:checked { background: " + c["selected_bg"] + "; color: " +
        c["selected_fg"] + "; }")

    fields = "QLineEdit, QSpinBox, QComboBox, QTextEdit, QPlainTextEdit, QTextBrowser"
    add(fields + " { " + role_font("input") + " background: " + c["input"] +
        "; border: 1px solid " + c["border"] + "; border-radius: 6px; "
        "padding: 5px 8px; selection-background-color: " + c["selected_bg"] +
        "; selection-color: " + c["selected_fg"] + "; }")
    add("QLineEdit:focus, QSpinBox:focus, QComboBox:focus, QTextEdit:focus, "
        "QPlainTextEdit:focus, QTextBrowser:focus { border-color: " + c["primary"] + "; }")
    add("QComboBox { padding: 5px 8px 5px 10px; min-height: 18px; }")
    add("QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: top right; "
        "width: 22px; border: none; background: transparent; }")
    add("QComboBox::down-arrow { image: url(\"" + arrow_dir + "/arrow_down_" +
        arrow_variant + ".svg\"); width: 12px; height: 8px; margin-right: 8px; }")
    add("QComboBox QAbstractItemView { background: " + c["menu"] + "; border: 1px solid " +
        c["border"] + "; border-radius: 6px; padding: 4px; selection-background-color: " +
        c["selected_bg"] + "; selection-color: " + c["selected_fg"] + "; }")
    add("QSpinBox::up-button, QSpinBox::down-button { background: transparent; border: none; "
        "width: 18px; }")
    add("QSpinBox::up-arrow { image: url(\"" + arrow_dir + "/arrow_up_" +
        arrow_variant + ".svg\"); width: 12px; height: 8px; }")
    add("QSpinBox::down-arrow { image: url(\"" + arrow_dir + "/arrow_down_" +
        arrow_variant + ".svg\"); width: 12px; height: 8px; }")

    views = "QListWidget, QTableWidget, QTreeWidget"
    add(views + " { background: " + c["view"] + "; border: 1px solid " + c["border"] +
        "; border-radius: 8px; }")
    add("QListWidget { " + role_font("list_title") + " }")
    add("QTableWidget, QTreeWidget { " + role_font("table_cell") + " }")
    add(views + "::item { padding: 7px 8px; border-radius: 4px; }")
    add("QListWidget::item:hover, QTableWidget::item:hover, QTreeWidget::item:hover { "
        "background: " + c["hover"] + "; }")
    add("QListWidget::item:selected, QTableWidget::item:selected, "
        "QTreeWidget::item:selected { background: " + c["selected_bg"] +
        "; color: " + c["selected_fg"] + "; }")
    add("QTableWidget { gridline-color: " + c["grid"] + "; alternate-background-color: " +
        c["row_alt"] + "; }")
    add("QTableWidget::item { border-bottom: 1px solid " + c["grid"] + "; }")
    add("QHeaderView::section { " + role_font("table_header") + " background: " +
        c["header_bg"] + "; border: none; border-right: 1px solid " + c["border_strong"] +
        "; border-bottom: 1px solid " + c["border"] + "; padding: 6px; }")
    add("QTableWidget#itemsList { padding: 2px; border-radius: 8px; }")
    add("QTableWidget#itemsList, QTableWidget#sourcesTable { gridline-color: " +
        c["border_strong"] + "; }")
    add("QTableWidget#itemsList::item { padding: 0; border: none; border-radius: 6px; }")
    add("QTableWidget#itemsList::item:selected { background: " +
        c["article_selection_bg"] + "; color: " + c["article_selection_fg"] + "; }")
    add("QTextBrowser { padding: 12px; }")
    add("QFrame#panel QTextBrowser { background: transparent; border: none; padding: 6px 4px; }")

    add("QTabWidget::pane { border: 1px solid " + c["border"] + "; border-radius: 8px; "
        "background: " + c["panel"] + "; top: -1px; }")
    add("QTabBar::tab { " + role_font("tab") + " background: transparent; "
        "padding: 9px 14px; border: none; border-bottom: 2px solid transparent; "
        "margin-right: 2px; }")
    add("QTabBar::tab:hover { color: " + c["text"] + "; background: " +
        c["button_hover"] + "; border-top-left-radius: 6px; border-top-right-radius: 6px; }")
    add("QTabBar::tab:selected { color: " + c["primary"] + "; "
        "border-bottom: 2px solid " + c["primary"] + "; }")
    add("QTabBar::tab:disabled { color: " + c["disabled"] + "; }")
    add("QListWidget#settingsTabs { background: transparent; border: none; outline: none; }")
    add("QScrollArea#settingsStackScroll { background: transparent; border: none; }")
    add("QListWidget#settingsTabs::item { " + role_font("tab") + " padding: 6px 14px; "
        "border-radius: 6px; border-bottom: 2px solid transparent; "
        "border-left: 2px solid transparent; }")
    add("QListWidget#settingsTabs::item:hover { color: " + c["text"] + "; background: " +
        c["button_hover"] + "; }")
    add("QListWidget#settingsTabs::item:selected { color: " + c["primary"] +
        "; border-bottom: 2px solid " + c["primary"] +
        "; border-left: 2px solid transparent; }")
    add("QListWidget#settingsTabs[left=\"true\"]::item:selected { border-bottom: 2px solid transparent; "
        "border-left: 2px solid " + c["primary"] + "; }")

    add("QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }")
    add("QScrollBar::handle:vertical { background: " + c["scroll"] +
        "; border-radius: 5px; min-height: 28px; }")
    add("QScrollBar::handle:vertical:hover { background: " + c["scroll_hover"] + "; }")
    add("QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }")
    add("QScrollBar::handle:horizontal { background: " + c["scroll"] +
        "; border-radius: 5px; min-width: 28px; }")
    add("QScrollBar::handle:horizontal:hover { background: " + c["scroll_hover"] + "; }")
    add("QScrollBar::add-line, QScrollBar::sub-line { width: 0px; height: 0px; }")
    add("QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }")

    add("QMenuBar { " + role_font("menu") + " background: transparent; padding: 0 4px; }")
    add("QMenuBar::item { background: transparent; padding: 4px 10px; border-radius: 5px; }")
    add("QMenuBar::item:selected { background: " + c["button_hover"] + "; }")
    add("QMenu { " + role_font("menu") + " background: " + c["menu"] +
        "; border: 1px solid " + c["border"] + "; border-radius: 8px; padding: 5px; }")
    add("QMenu::item { padding: 8px 12px; border-radius: 5px; }")
    add("QMenu::item:selected { background: " + c["selected_bg"] + "; color: " +
        c["selected_fg"] + "; }")
    add("QMenu::separator { height: 1px; background: " + c["separator"] +
        "; margin: 5px 8px; }")

    add("QToolTip { " + role_font("tooltip") + " background: " + c["tooltip"] +
        "; border: 1px solid " + c["border"] + "; border-radius: 6px; padding: 6px 8px; }")
    add("QStatusBar { " + role_font("status") + " background: transparent; }")
    add("QProgressBar { " + role_font("status") + " background: " + c["button"] +
        "; border: 1px solid " + c["border"] + "; border-radius: 6px; "
        "height: 18px; text-align: center; }")
    add("QProgressBar::chunk { background: " + c["primary"] + "; border-radius: 5px; }")
    add("QSplitter::handle { background: " + c["separator"] +
        "; border-radius: 4px; margin: 2px; }")
    add("QSplitter::handle:horizontal { width: 8px; }")
    add("QSplitter::handle:vertical { height: 8px; }")
    add("QSplitter::handle:hover { background: " + mix_colors(c["separator"], c["text"], 0.12) + "; }")
    add("QCheckBox, QRadioButton { " + role_font("interface") +
        " background: transparent; spacing: 8px; padding: 3px 0; }")
    # QWindows11Style loses the checked indicator once QSS touches the widget
    # (TZ 10.3 first-run dialog): draw check/radio indicators via QSS shapes.
    add("QCheckBox::indicator, QRadioButton::indicator { width: 16px; height: 16px; }")
    add("QCheckBox::indicator { border: 1px solid " + c["border_strong"] +
        "; border-radius: 4px; background: " + c["input"] + "; }")
    add("QRadioButton::indicator { border: 1px solid " + c["border_strong"] +
        "; border-radius: 8px; background: " + c["input"] + "; }")
    add("QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: " +
        c["primary"] + "; }")
    add("QCheckBox::indicator:checked { border: 1px solid " + c["primary"] +
        "; border-radius: 4px; background: " + c["primary"] + "; }")
    add("QRadioButton::indicator:checked { border: 1px solid " + c["primary"] +
        "; border-radius: 8px; background: " + c["primary"] + "; }")
    add("QCheckBox::indicator:disabled, QRadioButton::indicator:disabled { border-color: " +
        c["border"] + "; background: " + c["disabled_bg"] + "; }")
    add("QPushButton:disabled, QToolButton:disabled, QLineEdit:disabled, QSpinBox:disabled, "
        "QComboBox:disabled, QTextEdit:disabled, QPlainTextEdit:disabled, QTextBrowser:disabled, "
        "QCheckBox:disabled, QRadioButton:disabled, QListWidget:disabled, QTableWidget:disabled, "
        "QTreeWidget:disabled { " + role_font("disabled") + " }")
    add("QGroupBox { border: 1px solid " + c["border"] + "; border-radius: 8px; "
        "margin-top: 12px; padding: 10px; }")
    add("QGroupBox::title { " + role_font("section_heading") +
        " subcontrol-origin: margin; left: 10px; padding: 0 4px; }")
    return "\n".join(parts)
