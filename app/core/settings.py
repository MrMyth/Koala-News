"""Application settings: JSON file in the project folder (TZ 9.1), no registry."""
from __future__ import annotations

import json
import re
import os
import stat
import tempfile
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

from app.core import paths
from app.core.article_columns import DEFAULT_ARTICLE_COLUMNS, valid_article_columns
from app.core.fs_utils import is_link
from app.core.source_columns import DEFAULT_SOURCE_COLUMNS, valid_source_columns
from app.core.typography import default_font_settings, valid_font_role

SOUND_VOLUME_DEFAULT = 70
SOUND_VOLUME_RANGE = (1, 100)
_NOTIFICATION_MODES = {"summary", "individual"}
_NOTIFICATION_GROUPING_MODES = {"inherit", "summary", "individual"}
_GAME_DEALS_GROUPING_MODES = _NOTIFICATION_GROUPING_MODES | {"by_store"}
GAME_DEALS_PROVIDERS = ("itch", "indiegala", "cheapshark", "freetokeep", "ubisoft")
_MAX_CHEAPSHARK_STORES = 500


def valid_game_deals_providers(value: Any) -> bool:
    return (isinstance(value, list) and len(value) <= len(GAME_DEALS_PROVIDERS)
            and all(isinstance(item, str) and item in GAME_DEALS_PROVIDERS for item in value)
            and len(set(value)) == len(value))


def valid_cheapshark_stores(value: Any) -> bool:
    if value is None:
        return True
    return (isinstance(value, list) and len(value) <= _MAX_CHEAPSHARK_STORES
            and all(isinstance(item, str) and re.fullmatch(r"[0-9]{1,10}", item)
                    for item in value)
            and len(set(value)) == len(value))

DEFAULTS: dict[str, Any] = {
    "language": "ru",                 # ru | en
    "theme": "light",                 # light | dark | color
    "accent": "#0067c0",              # accent color (hex, TZ 9.4)
    "base_color": "",                 # app surface tint; empty -> follows accent
    "ok_color": "#187344",            # "everything OK" status color
    "error_color": "#b42318",         # error status color
    "fonts": default_font_settings(),
    "separator_color": "",
    "article_selection_color": "",
    "show_tooltips": True,            # TZ 5.6 / 12.4
    "unread_counter_mode": "articles",  # articles | sources | off (TZ 12.1)
    "check_interval_min": 15,         # TZ 6.1
    "max_parallel_checks": 3,         # TZ 6.5
    "startup_check_mode": "if_due",   # always | if_due | never (TZ 6.11)
    "fetch_full_text": True,          # TZ 5.8
    "load_images": True,
    "browser": "system",              # "system" or path to browser exe (TZ 5.9)
    "autostart": False,               # launch with Windows
    "minimize_to_tray": True,         # TZ 7.8
    "close_to_tray": True,            # hide instead of quitting
    "start_minimized": False,         # launch hidden in the tray
    "settings_tab_position": "top",   # settings dialog: tabs on top or left
    "youtube_ignore_shorts": False,   # TZ 7.2: Shorts stay in the list, skip notifications
    "cache_max_age_days": 30,         # TZ 10.11
    "log_max_size_mb": 2,             # TZ 13.6
    "window_geometry": None,          # saved main window geometry
    "articles_splitter_state": None,  # saved articles/reader splitter layout
    "sources_collapsed": False,       # TZ 5.5: panel hidden via header toggles
    "items_collapsed": False,
    "viewer_collapsed": False,
    "source_sort": [1, 0],            # [column, order]: name ascending
    "source_columns": list(DEFAULT_SOURCE_COLUMNS),  # visibility of table columns
    "article_columns": list(DEFAULT_ARTICLE_COLUMNS),
    "article_sort": "date_desc",      # date_desc | date_asc | source | title | unread_first
    "article_group": "none",          # none | date | source
    "search_full_text": True,         # include full text in local article search
    "article_search_enabled": True,
    "daily_digest_enabled": True,
    "daily_digest_time": "08:00",
    "offline_mode": False,            # block all network work, read local DB only
    "auto_mark_read_on_scroll": False,
    "auto_backup_enabled": False,
    "auto_backup_interval_days": 7,
    "auto_backup_keep": 3,
    "opml_backup_enabled": False,
    "opml_backup_interval_days": 7,
    "opml_backup_keep": 3,
    "retention_days": 0,              # 0 = keep forever
    "retention_max_per_source": 0,    # 0 = unlimited
    "retention_preserve_bookmarks": True,
    "cross_feed_dedup": False,        # skip stories already seen in another feed
    "twitch_drops_enabled": False,    # built-in, non-deletable Twitch Drops source
    "game_deals_enabled": True,       # built-in store sales and game giveaways
    "game_deals_import_mode": "recent",
    "game_deals_providers": list(GAME_DEALS_PROVIDERS),
    "game_deals_cheapshark_stores": None,  # None = every CheapShark store
    "proxy_enabled": False,
    "proxy_url": "",
    "proxy_username": "",
    "proxy_password": "",
    "custom_user_agent": "",
    "notify": {                       # TZ 7.6: independent toggles
        "mode": "summary",            # summary | individual (global fallback)
        "new_records": True,
        "streams": True,
        "priority": True,
        "favorite_words": True,
        "twitch_drops": False,
        "game_deals": False,
        "net_lost": False,
        "net_restored": True,
        # Per-category grouping modes: "inherit" | "summary" | "individual"
        # ("by_store" is also available for game deals).
        # "inherit" follows the global mode above.
        "article_grouping": "inherit",     # TZ 7.6+: grouping for articles
        "game_deals_grouping": "inherit",  # TZ 7.6+: grouping for game deals
        "twitch_drops_grouping": "inherit",  # TZ 7.6+: grouping for Twitch Drops
        # Notification pacing / duration (ms).
        "duration_ms": 10_000,        # how long a notification stays visible
        "throttle_ms": 800,           # minimum gap between consecutive notifications
        "individual_limit": 0,        # max individual notifications per category (0 = no cap)
        "startup_grouped": False,     # startup check always grouped; no effect on later checks
    },
    "sounds": {                       # TZ 8.1-8.6
        "enabled": True,
        "new_records": "sound3.wav",
        "new_records_volume": SOUND_VOLUME_DEFAULT,
        "streams": "sound4.wav",
        "streams_volume": SOUND_VOLUME_DEFAULT,
        "priority": "sound1.wav",
        "priority_volume": SOUND_VOLUME_DEFAULT,
        "favorite_words": "sound5.wav",
        "favorite_words_volume": SOUND_VOLUME_DEFAULT,
        "twitch_drops": "sound7.wav",
        "twitch_drops_volume": SOUND_VOLUME_DEFAULT,
        "game_deals": "sound8.wav",
        "game_deals_volume": SOUND_VOLUME_DEFAULT,
        "net_lost": "sound6.wav",
        "net_lost_volume": SOUND_VOLUME_DEFAULT,
        "net_restored": "sound2.wav",
        "net_restored_volume": SOUND_VOLUME_DEFAULT,
    },
}


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


MAX_SETTINGS_BYTES = 256 * 1024
SETTINGS_FORMAT = "koala-news-settings"
SETTINGS_VERSION = 2
_MACHINE_KEYS = {"browser", "window_geometry", "articles_splitter_state",
                 "autostart", "offline_mode", "proxy_enabled", "proxy_url", "proxy_username",
                 "proxy_password", "custom_user_agent"}
_PORTABLE_KEYS = set(DEFAULTS) - _MACHINE_KEYS
_SOUND_CATEGORIES = ("new_records", "streams", "priority", "favorite_words",
                     "twitch_drops", "game_deals", "net_lost", "net_restored")
_ENUMS = {
    "language": {"ru", "en"}, "theme": {"light", "dark", "color"},
    "unread_counter_mode": {"articles", "sources", "off"},
    "startup_check_mode": {"always", "if_due", "never"},
    "settings_tab_position": {"top", "left"},
    "article_sort": {"date_desc", "date_asc", "source", "title", "unread_first"},
    "article_group": {"none", "date", "source"},
    "game_deals_import_mode": {"recent", "new"},
}
_COLOR_KEYS = {"accent", "base_color", "ok_color", "error_color", "separator_color",
               "article_selection_color"}


def _valid_hex_color(value: Any) -> bool:
    return (isinstance(value, str)
            and re.match(r"^#[0-9a-fA-F]{6}$", value) is not None)


_RANGES = {
    "check_interval_min": (1, 10080), "max_parallel_checks": (1, 20),
    "cache_max_age_days": (1, 3650), "log_max_size_mb": (1, 1024),
    "auto_backup_interval_days": (1, 90), "auto_backup_keep": (1, 20),
    "opml_backup_interval_days": (1, 90), "opml_backup_keep": (1, 20),
    "retention_days": (0, 3650), "retention_max_per_source": (0, 100000),
}
_STATE_KEYS = {"window_geometry", "articles_splitter_state"}
_TEXT_KEYS = {"proxy_url", "proxy_username", "proxy_password", "custom_user_agent"}
_MAX_STATE_LEN = 4096


def _valid_section_entry(section: str, name: str, value: Any) -> bool:
    if section == "fonts":
        return valid_font_role(value)
    if section == "notify" and name == "mode":
        return isinstance(value, str) and value in _NOTIFICATION_MODES
    if section == "notify" and name in {"duration_ms", "throttle_ms", "individual_limit"}:
        return type(value) is int and value >= 0
    if section == "notify" and name == "game_deals_grouping":
        return isinstance(value, str) and value in _GAME_DEALS_GROUPING_MODES
    if section == "notify" and name in {"article_grouping", "twitch_drops_grouping"}:
        return isinstance(value, str) and value in _NOTIFICATION_GROUPING_MODES
    if section == "notify" or name == "enabled":
        return type(value) is bool
    if name.endswith("_volume"):
        low, high = SOUND_VOLUME_RANGE
        return type(value) is int and low <= value <= high
    return (isinstance(value, str) and 0 < len(value) <= 255
            and value.lower().endswith(".wav")
            and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF
                        or c in '/\\:<>"|?*' for c in value)
            and value.split(".")[0].upper() not in
            {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))})


def _valid_scalar(key: str, value: Any) -> bool:
    if key in _ENUMS:
        return isinstance(value, str) and value in _ENUMS[key]
    if key in _COLOR_KEYS:
        return _valid_hex_color(value) or (
            key in {"base_color", "separator_color", "article_selection_color"} and value == "")
    if key in _RANGES:
        low, high = _RANGES[key]
        return type(value) is int and low <= value <= high
    if key == "daily_digest_time":
        return isinstance(value, str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) is not None
    if key == "source_sort":
        return (isinstance(value, list) and len(value) == 2
                and all(type(number) is int for number in value)
                and 0 <= value[0] <= 8 and value[1] in {0, 1})
    if key == "source_columns":
        return valid_source_columns(value)
    if key == "article_columns":
        return valid_article_columns(value)
    if key == "game_deals_providers":
        return valid_game_deals_providers(value)
    if key == "game_deals_cheapshark_stores":
        return valid_cheapshark_stores(value)
    if key in _STATE_KEYS:
        return value is None or (isinstance(value, str) and len(value) <= _MAX_STATE_LEN)
    if key == "browser":
        return isinstance(value, str) and 0 < len(value) <= _MAX_STATE_LEN
    if key in _TEXT_KEYS:
        return (isinstance(value, str) and len(value) <= _MAX_STATE_LEN
                and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value))
    return type(value) is bool


def _valid_change(key: str, value: Any) -> bool:
    """Validate a known settings key on write; unknown keys are rejected."""
    if not isinstance(key, str) or len(key) > 128:
        return False
    parts = key.split(".")
    if not all(parts) or len(parts) > 2:
        return False
    if len(parts) == 1:
        return key in DEFAULTS and _valid_scalar(key, value)
    section, name = parts
    default = DEFAULTS.get(section)
    if not isinstance(default, dict):
        return False
    allowed = set(default)
    if section == "sounds":
        allowed.update(category + "_volume" for category in _SOUND_CATEGORIES)
    return name in allowed and _valid_section_entry(section, name, value)


def _validated_loaded(data: dict) -> dict:
    """Validate known config.json values; unknown keys are not carried forward."""
    result: dict[str, Any] = {
        key: deepcopy(data.get(key, default)) for key, default in DEFAULTS.items()
    }
    for key, default in DEFAULTS.items():
        value = result[key]
        if key in {"notify", "sounds", "fonts"}:
            if not isinstance(value, dict):
                # Keep malformed sections untouched: apply_changes() must still
                # refuse dotted writes into them instead of silently repairing
                # a config that was edited outside the app.
                continue
            for name in list(value):
                if name not in default:
                    value.pop(name, None)
            for name, default_entry in default.items():
                if name not in value or not _valid_section_entry(key, name, value[name]):
                    value[name] = deepcopy(default_entry)
        elif not _valid_scalar(key, value):
            result[key] = deepcopy(default)
    return result


class SettingsTransferError(ValueError):
    pass


def _json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SettingsTransferError("settings_invalid_file")
        result[key] = value
    return result


def _settings_directory(directory: Path, *, create=False) -> None:
    for path in (*reversed(directory.parents), directory):
        try:
            entry = path.lstat()
        except FileNotFoundError:
            if not create:
                raise
            path.mkdir(exist_ok=True)
            entry = path.lstat()
        if is_link(entry) or not stat.S_ISDIR(entry.st_mode):
            raise SettingsTransferError("settings_unsafe_path")


def _write_new_settings_file(path: Path, body: bytes) -> None:
    if len(body) > MAX_SETTINGS_BYTES:
        raise SettingsTransferError("settings_file_too_large")
    path = Path(os.path.abspath(path))
    _settings_directory(path.parent, create=True)
    if os.path.lexists(path):
        raise SettingsTransferError("settings_file_exists")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".settings-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        _settings_directory(path.parent)
        if os.name == "nt":
            os.rename(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _portable_values(data: dict) -> dict:
    if not isinstance(data, dict) or not data or not data.keys() <= _PORTABLE_KEYS:
        raise SettingsTransferError("settings_invalid_file")
    values = {}
    for key, value in data.items():
        if key == "fonts":
            if not isinstance(value, dict) or not value.keys() <= set(DEFAULTS["fonts"]):
                raise SettingsTransferError("settings_invalid_file")
            for role, style in value.items():
                if not _valid_change(f"fonts.{role}", style):
                    raise SettingsTransferError("settings_invalid_file")
                values[f"fonts.{role}"] = deepcopy(style)
            continue
        if key in {"notify", "sounds"}:
            if not isinstance(value, dict):
                raise SettingsTransferError("settings_invalid_file")
            allowed = set(DEFAULTS[key])
            if key == "sounds":
                allowed.update(category + "_volume" for category in _SOUND_CATEGORIES)
            if not value.keys() <= allowed:
                raise SettingsTransferError("settings_invalid_file")
            for name, entry in value.items():
                if not _valid_change(f"{key}.{name}", entry):
                    raise SettingsTransferError("settings_invalid_file")
                values[f"{key}.{name}"] = deepcopy(entry)
            continue
        # Empty colors use their theme-aware defaults.
        if not _valid_change(key, value):
            raise SettingsTransferError("settings_invalid_file")
        values[key] = deepcopy(value)
    if not values:
        raise SettingsTransferError("settings_invalid_file")
    return values


def default_settings_values() -> dict:
    return _portable_values({key: DEFAULTS[key] for key in _PORTABLE_KEYS})


def read_settings_import(file_path: str | Path) -> dict:
    path = Path(os.path.abspath(file_path))
    try:
        _settings_directory(path.parent)
        entry = path.lstat()
        if is_link(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            raise SettingsTransferError("settings_unsafe_path")
        if not 0 < entry.st_size <= MAX_SETTINGS_BYTES:
            raise SettingsTransferError("settings_file_too_large")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if (is_link(opened) or not stat.S_ISREG(opened.st_mode)
                    or (entry.st_dev, entry.st_ino) != (opened.st_dev, opened.st_ino)):
                raise SettingsTransferError("settings_unsafe_path")
            body = stream.read(MAX_SETTINGS_BYTES + 1)
            after = os.fstat(stream.fileno())
        current = path.lstat()
        if (len(body) != entry.st_size or after.st_size != entry.st_size
                or after.st_mtime_ns != entry.st_mtime_ns
                or (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns)
                != (entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns)):
            raise SettingsTransferError("settings_invalid_file")
        document = json.loads(body.decode("utf-8-sig"), parse_constant=_reject_json_constant,
                              object_pairs_hook=_json_object)
        if (not isinstance(document, dict) or set(document) != {"format", "version", "settings"}
                or document["format"] != SETTINGS_FORMAT or type(document["version"]) is not int
                or document["version"] not in {1, SETTINGS_VERSION}):
            raise SettingsTransferError("settings_incompatible_file")
        return _portable_values(document["settings"])
    except SettingsTransferError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise SettingsTransferError("settings_invalid_file") from exc


def default_for(key: str) -> Any:
    """Canonical default for a setting (sections are returned as copies)."""
    return deepcopy(DEFAULTS[key])


def range_for(key: str) -> tuple[int, int]:
    """Canonical inclusive range for a numeric setting."""
    return _RANGES[key]


class Settings:
    """Thread-safe JSON-backed settings with nested-dict defaults merge."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {}
        self._config_snapshot: str | None = None
        self._load_failed = False
        self.load()

    # -- internals -------------------------------------------------------
    def load(self) -> None:
        with self._lock:
            data: dict[str, Any] = {}
            snapshot = None
            load_failed = False
            try:
                raw = paths.CONFIG_PATH.read_text(encoding="utf-8")
                loaded = json.loads(raw, parse_constant=_reject_json_constant)
                if isinstance(loaded, dict):
                    data = loaded
                    snapshot = raw
                else:
                    load_failed = True
            except FileNotFoundError:
                # A dangling symlink or a raced read is not a missing configuration.
                load_failed = os.path.lexists(paths.CONFIG_PATH)
            except (OSError, ValueError, RecursionError):
                load_failed = True
            try:
                data = _validated_loaded(data)
            except RecursionError:
                data = {}
                load_failed = True
            self._data = data
            self._config_snapshot = snapshot
            self._load_failed = load_failed

    def save(self) -> bool:
        if not self.apply_changes({}):
            from app.core.logger import log
            log().error("Failed to save settings")
            return False
        return True

    # -- public API ------------------------------------------------------
    @property
    def load_failed(self) -> bool:
        with self._lock:
            return self._load_failed

    def reset_to_defaults(self, *, backup_path: Path | None = None) -> bool:
        """Replace the whole config with defaults, including after a failed load."""
        with self._lock:
            temp_path: Path | None = None
            try:
                config_path = paths.CONFIG_PATH
                _settings_directory(Path(os.path.abspath(config_path.parent)), create=True)
                if config_path.is_symlink():
                    return False
                if os.path.lexists(config_path):
                    entry = config_path.lstat()
                    if is_link(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
                        return False
                    current = config_path.read_bytes()
                else:
                    current = None
                if not self._load_failed:
                    try:
                        current_text = current.decode("utf-8") if current is not None else None
                    except UnicodeDecodeError:
                        return False
                    if current_text != self._config_snapshot:
                        return False
                data = deepcopy(DEFAULTS)
                serialized = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
                if backup_path is not None and current is not None:
                    _write_new_settings_file(Path(backup_path), current)
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", newline="\n",
                    dir=config_path.parent, prefix=f".{config_path.name}.reset.",
                    suffix=".tmp", delete=False,
                ) as temp:
                    temp_path = Path(temp.name)
                    temp.write(serialized)
                    temp.flush()
                    os.fsync(temp.fileno())
                latest = config_path.read_bytes() if os.path.lexists(config_path) else None
                if latest != current:
                    return False
                if os.path.lexists(config_path):
                    entry = config_path.lstat()
                    if is_link(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
                        return False
                os.replace(temp_path, config_path)
                temp_path = None
                self._data = data
                self._config_snapshot = serialized
                self._load_failed = False
                return True
            except (OSError, TypeError, ValueError, RecursionError, SettingsTransferError):
                return False
            finally:
                if temp_path is not None:
                    try:
                        temp_path.unlink(missing_ok=True)
                    except OSError:
                        pass

    def apply_changes(self, values: dict, *, backup_path: Path | None = None) -> bool:
        """Apply dotted keys only after an atomic configuration file replacement."""
        with self._lock:
            if self._load_failed or not isinstance(values, dict):
                return False
            temp_path: Path | None = None
            try:
                config_path = paths.CONFIG_PATH
                _settings_directory(Path(os.path.abspath(config_path.parent)), create=True)
                data = deepcopy(self._data)
                for key, value in values.items():
                    if not isinstance(key, str):
                        return False
                    if not _valid_change(key, value):
                        return False
                    parts = key.split(".")
                    if not all(parts):
                        return False
                    node = data
                    for part in parts[:-1]:
                        if part not in node:
                            node[part] = {}
                        if not isinstance(node[part], dict):
                            return False
                        node = node[part]
                    node[parts[-1]] = deepcopy(value)

                serialized = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
                if config_path.is_symlink():
                    return False
                try:
                    current = config_path.read_text(encoding="utf-8")
                except FileNotFoundError:
                    if os.path.lexists(config_path):
                        return False
                    current = None
                if current != self._config_snapshot:
                    return False
                if backup_path is not None:
                    _settings_directory(Path(os.path.abspath(config_path.parent)), create=True)
                    if config_path.exists():
                        entry = config_path.lstat()
                        if is_link(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
                            return False
                    self.export_to(backup_path)
                config_path.parent.mkdir(parents=True, exist_ok=True)
                # Close the handle before replacing: Windows cannot replace an open file.
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", newline="\n",
                    dir=config_path.parent, prefix=f".{config_path.name}.",
                    suffix=".tmp", delete=False,
                ) as temp:
                    temp_path = Path(temp.name)
                    temp.write(serialized)
                    temp.flush()
                    os.fsync(temp.fileno())
                _settings_directory(Path(os.path.abspath(config_path.parent)))
                try:
                    latest = config_path.read_text(encoding="utf-8")
                except FileNotFoundError:
                    latest = None
                if latest != current:
                    return False
                if os.path.lexists(config_path):
                    entry = config_path.lstat()
                    if is_link(entry) or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
                        return False
                os.replace(temp_path, config_path)
                temp_path = None
                self._data = data
                self._config_snapshot = serialized
                return True
            except (OSError, TypeError, ValueError, RecursionError):
                return False
            finally:
                if temp_path is not None:
                    try:
                        temp_path.unlink(missing_ok=True)
                    except OSError:
                        pass

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            node: Any = self._data
            for part in key.split("."):
                if not isinstance(node, dict) or part not in node:
                    return default
                node = node[part]
            return node

    def set(self, key: str, value: Any, autosave: bool = True) -> bool:
        """Update a setting; return False for invalid values or a failed write."""
        if not isinstance(key, str) or not _valid_change(key, value):
            return False
        if autosave:
            return self.apply_changes({key: value})
        with self._lock:
            node = self._data
            parts = key.split(".")
            for part in parts[:-1]:
                node = node.setdefault(part, {})
                if not isinstance(node, dict):
                    return False
            node[parts[-1]] = deepcopy(value)
        return True

    def export_to(self, file_path: str | Path) -> None:
        try:
            with self._lock:
                if self._load_failed:
                    raise SettingsTransferError("settings_save_error")
                data = {key: deepcopy(self._data[key]) for key in sorted(_PORTABLE_KEYS)}
            for key in ("notify", "sounds", "fonts"):
                if not isinstance(data[key], dict):
                    raise SettingsTransferError("settings_invalid_file")
                allowed = set(DEFAULTS[key])
                if key == "sounds":
                    allowed.update(category + "_volume" for category in _SOUND_CATEGORIES)
                data[key] = {name: value for name, value in data[key].items() if name in allowed}
            _portable_values(data)
            document = {"format": SETTINGS_FORMAT, "version": SETTINGS_VERSION, "settings": data}
            body = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
            _write_new_settings_file(Path(file_path), body)
        except SettingsTransferError:
            raise
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            raise SettingsTransferError("settings_export_error") from exc

SETTINGS = Settings()
