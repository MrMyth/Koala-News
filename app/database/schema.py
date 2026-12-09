"""Current SQLite schema (TZ 10.12); no backwards-compatibility migrations."""
from __future__ import annotations

SCHEMA_VERSION = 4

EXTRA_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS item_extras (
    item_id       INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    is_bookmarked INTEGER NOT NULL DEFAULT 0,
    content_hash  TEXT,
    enclosure_url TEXT,
    enclosure_type TEXT
);
CREATE INDEX IF NOT EXISTS idx_item_extras_bookmark ON item_extras(is_bookmarked);
CREATE INDEX IF NOT EXISTS idx_item_extras_hash ON item_extras(content_hash);

CREATE TABLE IF NOT EXISTS source_options (
    source_id           INTEGER PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
    refresh_interval_min INTEGER,
    username            TEXT,
    password            TEXT
);

CREATE TABLE IF NOT EXISTS tags (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    name  TEXT NOT NULL UNIQUE,
    color TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS item_tags (
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    tag_id  INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (item_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_item_tags_tag ON item_tags(tag_id);

CREATE TABLE IF NOT EXISTS article_rules (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL DEFAULT '',
    enabled       INTEGER NOT NULL DEFAULT 1,
    pattern       TEXT NOT NULL,
    match_field   TEXT NOT NULL DEFAULT 'text',
    use_regex     INTEGER NOT NULL DEFAULT 0,
    case_sensitive INTEGER NOT NULL DEFAULT 0,
    action        TEXT NOT NULL DEFAULT 'mark_read',
    action_value  TEXT NOT NULL DEFAULT '',
    source_id     INTEGER REFERENCES sources(id) ON DELETE CASCADE,
    sort_order    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_article_rules_source ON article_rules(source_id);
"""

BASE_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS folders (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE,
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sources (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL DEFAULT 'rss',
    url             TEXT NOT NULL,
    name            TEXT NOT NULL DEFAULT '',
    folder_id       INTEGER REFERENCES folders(id) ON DELETE SET NULL,
    priority        INTEGER NOT NULL DEFAULT 0,
    enabled         INTEGER NOT NULL DEFAULT 1,
    hidden          INTEGER NOT NULL DEFAULT 0,
    sort_order      INTEGER NOT NULL DEFAULT 0,
    icon_path       TEXT,
    etag            TEXT,
    last_modified   TEXT,
    last_check      REAL,
    last_status     TEXT NOT NULL DEFAULT 'never',
    last_error      TEXT,
    last_error_time REAL,
    next_check      REAL,
    added_at        REAL,
    updated_at      REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_sources_url ON sources(url);
CREATE INDEX IF NOT EXISTS idx_sources_folder ON sources(folder_id);

CREATE TABLE IF NOT EXISTS items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id       INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    guid_hash       TEXT NOT NULL,
    title           TEXT NOT NULL DEFAULT '',
    url             TEXT NOT NULL DEFAULT '',
    author          TEXT NOT NULL DEFAULT '',
    published       REAL,
    summary         TEXT NOT NULL DEFAULT '',
    full_text       TEXT,
    full_text_state INTEGER NOT NULL DEFAULT 0,   -- 0=none 1=fetching 2=ok 3=failed
    is_read         INTEGER NOT NULL DEFAULT 0,
    notified        INTEGER NOT NULL DEFAULT 0,
    is_stream       INTEGER NOT NULL DEFAULT 0,
    favorite_hit    INTEGER NOT NULL DEFAULT 0,
    created_at      REAL,
    updated_at      REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_items_unique ON items(source_id, guid_hash);
CREATE INDEX IF NOT EXISTS idx_items_source_pub ON items(source_id, published DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_items_read ON items(is_read);
CREATE INDEX IF NOT EXISTS idx_items_notified ON items(notified);

CREATE TABLE IF NOT EXISTS favorite_words (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    word          TEXT NOT NULL,
    scope         TEXT NOT NULL DEFAULT 'all',   -- all | selected
    case_sensitive INTEGER NOT NULL DEFAULT 0,
    whole_word    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS favorite_word_sources (
    word_id   INTEGER NOT NULL REFERENCES favorite_words(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    PRIMARY KEY (word_id, source_id)
);

CREATE TABLE IF NOT EXISTS check_history (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    ts        REAL NOT NULL,
    status    TEXT NOT NULL,
    new_count INTEGER NOT NULL DEFAULT 0,
    error     TEXT
);
CREATE INDEX IF NOT EXISTS idx_history_source ON check_history(source_id, ts DESC);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

BASELINE_SQL = BASE_TABLES_SQL + EXTRA_TABLES_SQL
