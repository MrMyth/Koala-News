"""Shared definition of the configurable article-table columns."""
from __future__ import annotations

ARTICLE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("title", "articles_column_title"),
    ("type", "articles_column_type"),
    ("source", "articles_column_source"),
    ("date", "articles_column_date"),
)

ARTICLE_COLUMN_KEYS: tuple[str, ...] = tuple(key for key, _ in ARTICLE_COLUMNS)
ARTICLE_COLUMN_COUNT = len(ARTICLE_COLUMNS)
TITLE_COLUMN = ARTICLE_COLUMN_KEYS.index("title")
DEFAULT_ARTICLE_COLUMNS: tuple[bool, ...] = (True,) * ARTICLE_COLUMN_COUNT


def valid_article_columns(value: object) -> bool:
    """Validate a persisted column-visibility list."""
    return (isinstance(value, list)
            and len(value) == ARTICLE_COLUMN_COUNT
            and all(type(flag) is bool for flag in value)
            and value[TITLE_COLUMN] is True)
