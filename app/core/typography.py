"""Font roles, inheritance and safe CSS/QSS declarations."""
from __future__ import annotations

import re
from dataclasses import dataclass

FONT_PROPERTIES = ("family", "size", "color", "bold", "italic")
FONT_SIZE_RANGE = (0, 96)
DEFAULT_FONT_FAMILY = "Segoe UI"
DEFAULT_FONT_SIZE = 13
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class FontRole:
    key: str
    parent: str | None = None
    family: str = ""
    size: int = 0
    bold: bool | None = None
    italic: bool | None = None


FONT_ROLES: tuple[FontRole, ...] = (
    FontRole("interface", family=DEFAULT_FONT_FAMILY, size=DEFAULT_FONT_SIZE,
             bold=False, italic=False),
    FontRole("section_heading", "interface", size=21, bold=True),
    FontRole("button", "interface"),
    FontRole("button_primary", "button"),
    FontRole("menu", "interface"),
    FontRole("input", "interface"),
    FontRole("tab", "interface"),
    FontRole("list_title", "interface"),
    FontRole("list_title_selected", "list_title"),
    FontRole("list_meta", "list_title", size=12),
    FontRole("list_meta_selected", "list_meta"),
    FontRole("list_group", "interface", bold=True),
    FontRole("source_name", "interface"),
    FontRole("source_name_selected", "source_name"),
    FontRole("table_header", "interface", bold=True),
    FontRole("table_cell", "interface"),
    FontRole("article_title", "article_body", size=22, bold=True),
    FontRole("article_body", "interface", size=14, bold=False, italic=False),
    FontRole("article_meta", "article_body", size=12, bold=False, italic=False),
    FontRole("article_link", "article_body"),
    FontRole("article_heading", "article_body", size=18, bold=True),
    FontRole("article_quote", "article_body", italic=True),
    FontRole("article_code", "article_body", family="Consolas"),
    FontRole("article_caption", "article_meta", italic=True),
    FontRole("article_table_header", "article_body", bold=True),
    FontRole("status", "interface"),
    FontRole("tooltip", "interface", size=12),
    FontRole("disabled", "interface"),
)
FONT_ROLE_KEYS = tuple(role.key for role in FONT_ROLES)
_ROLE_BY_KEY = {role.key: role for role in FONT_ROLES}


def default_font_settings() -> dict[str, dict]:
    return {
        role.key: {
            "family": role.family,
            "size": role.size,
            "color": "",
            "bold": role.bold,
            "italic": role.italic,
        }
        for role in FONT_ROLES
    }


def valid_font_family(value: object) -> bool:
    return (isinstance(value, str) and len(value) <= 128
            and not any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF
                        for char in value))


def valid_font_role(value: object) -> bool:
    if not isinstance(value, dict) or not value.keys() <= set(FONT_PROPERTIES):
        return False
    for name, entry in value.items():
        if name == "family":
            if not valid_font_family(entry):
                return False
        elif name == "size":
            if type(entry) is not int or not FONT_SIZE_RANGE[0] <= entry <= FONT_SIZE_RANGE[1]:
                return False
        elif name == "color":
            if not isinstance(entry, str) or not (entry == "" or _HEX_RE.match(entry)):
                return False
        elif name in {"bold", "italic"}:
            if entry is not None and type(entry) is not bool:
                return False
    return True


def resolve_font_styles(raw: object = None) -> dict[str, dict]:
    source = raw if isinstance(raw, dict) else {}
    resolved: dict[str, dict] = {}
    base = {"family": DEFAULT_FONT_FAMILY, "size": DEFAULT_FONT_SIZE,
            "color": "", "bold": False, "italic": False}

    def resolve(key: str) -> dict:
        if key in resolved:
            return resolved[key]
        role = _ROLE_BY_KEY[key]
        parent = resolve(role.parent) if role.parent else base
        defaults = default_font_settings()[key]
        configured = source.get(key, {})
        if not isinstance(configured, dict):
            configured = {}
        style = {"color": ""}
        for name in ("family", "size", "bold", "italic"):
            value = configured.get(name, defaults[name])
            if name == "family":
                style[name] = value if valid_font_family(value) and value else parent[name]
            elif name == "size":
                style[name] = (value if type(value) is int and FONT_SIZE_RANGE[0] < value <= FONT_SIZE_RANGE[1]
                               else parent[name])
            else:
                style[name] = value if type(value) is bool else parent[name]
        color = configured.get("color", "")
        style["color"] = color.lower() if isinstance(color, str) and _HEX_RE.match(color) else ""
        resolved[key] = style
        return style

    for key in FONT_ROLE_KEYS:
        resolve(key)
    return resolved


def safe_font_family(value: object) -> str:
    family = "".join(char for char in str(value or "")
                     if char.isalnum() or char in " _-.")
    return " ".join(family.split()) or "sans-serif"


def font_css(style: dict, color: str) -> str:
    family = safe_font_family(style.get("family"))
    size = style.get("size", DEFAULT_FONT_SIZE)
    if type(size) is not int or not 1 <= size <= 96:
        size = DEFAULT_FONT_SIZE
    weight = 600 if style.get("bold") else 400
    font_style = "italic" if style.get("italic") else "normal"
    safe_color = color if isinstance(color, str) and _HEX_RE.match(color) else "#000000"
    return (f'font-family: "{family}"; font-size: {size}px; font-weight: {weight}; '
            f'font-style: {font_style}; color: {safe_color};')
