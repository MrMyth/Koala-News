"""Shared filesystem safety helpers."""
from __future__ import annotations

import os
import stat


def is_link(info: os.stat_result) -> bool:
    """True for symlinks and Windows junctions/reparse points."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
