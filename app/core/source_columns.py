"""Shared definition of the configurable source-table columns.

The order must match the columns created in ``MainWindow._build_ui`` and
filled in ``MainWindow._refresh_sources``.  Settings store one boolean per
entry in this tuple.
"""
from __future__ import annotations

SOURCE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("icon", "col_icon"),
    ("name", "col_name"),
    ("count", "col_count"),
    ("status", "col_status"),
    ("priority", "col_priority"),
    ("favwords", "col_favwords"),
    ("type", "col_type"),
    ("added", "col_added"),
    ("changed", "col_changed"),
)

SOURCE_COLUMN_KEYS: tuple[str, ...] = tuple(key for key, _ in SOURCE_COLUMNS)
SOURCE_COLUMN_COUNT = len(SOURCE_COLUMNS)
NAME_COLUMN = SOURCE_COLUMN_KEYS.index("name")
DEFAULT_SOURCE_COLUMNS: tuple[bool, ...] = (True,) * SOURCE_COLUMN_COUNT


def valid_source_columns(value: object) -> bool:
    """Validate a persisted column-visibility list."""
    return (isinstance(value, list)
            and len(value) == SOURCE_COLUMN_COUNT
            and all(type(flag) is bool for flag in value)
            and value[NAME_COLUMN] is True)
