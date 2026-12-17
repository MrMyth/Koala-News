"""Domain repository: all SQL for sources, items, folders, favorite words."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from typing import Any

from app.core.content_identity import content_hash as calculate_content_hash
from app.core.secrets import SecretError, protect_secret, unprotect_secret
from app.database.db import DB, now
from app.parsers.platforms import (
    BUILTIN_SOURCES, CHEAPSHARK_DEALS_URL, FEED, GAME_DEALS_KIND,
    GAME_DEALS_PROVIDER_URLS, PLATFORMS, TWITCH_DROPS_KIND,
    TWITCH_DROPS_URL, is_system_source,
)
from app.services.matcher import compile_safe_regex, match_favorite_words, safe_regex_search

GAME_DEALS_IMPORT_MODE_META_KEY = "game_deals_import_mode"
GAME_DEALS_BASELINE_PREFIX = "game_deals_baseline:"


def guid_hash(source_id: int, guid: str, link: str, title: str, published: float | None,
              summary: str = "", author: str = "") -> str:
    """Stable uniqueness key for dedup (TZ 10.5)."""
    basis = guid or link or f"{title}|{published}|{summary}|{author}"
    return hashlib.sha1(f"{source_id}:{basis}".encode("utf-8", "replace")).hexdigest()


def content_hash(title: str, url: str) -> str:
    """Source-independent identity for cross-feed duplicate detection."""
    return calculate_content_hash(title, url)


def row_to_dict(row: Any) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def rows_to_dicts(rows: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------

def add_source(kind: str, url: str, name: str = "", folder_id: int | None = None,
               priority: int = 0) -> int | None:
    def q(conn) -> int | None:
        dup = conn.execute("SELECT id FROM sources WHERE url=?", (url,)).fetchone()
        if dup is not None:
            return None
        cur = conn.execute(
            "INSERT INTO sources(kind, url, name, folder_id, priority, added_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (kind, url, name or url, folder_id, priority, now(), now()))
        return int(cur.lastrowid)
    return DB.write(q)


def list_sources(include_hidden: bool = True) -> list[dict[str, Any]]:
    def q(conn):
        sql = ("SELECT s.*, (SELECT name FROM folders f WHERE f.id = s.folder_id) AS folder_name "
               "FROM sources s")
        if not include_hidden:
            sql += " WHERE s.hidden = 0"
        sql += " ORDER BY s.sort_order, s.name COLLATE NOCASE"
        return rows_to_dicts(conn.execute(sql))
    return DB.read(q)


def get_source(source_id: int) -> dict[str, Any] | None:
    def q(conn):
        return row_to_dict(conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone())
    return DB.read(q)


def get_source_by_url(url: str) -> dict[str, Any] | None:
    def q(conn):
        return row_to_dict(conn.execute("SELECT * FROM sources WHERE url=?", (url,)).fetchone())
    return DB.read(q)


def sync_builtin_sources(*, twitch_drops: bool, game_deals: bool,
                        game_deal_providers: list[str] | None = None,
                        cheapshark_stores: list[str] | None = None,
                        game_deals_import_mode: str = "recent") -> dict[str, int | None]:
    """Create, enable or disable the sources whose lifecycle belongs to settings."""
    if game_deals_import_mode not in {"recent", "new"}:
        raise ValueError("invalid game deals import mode")
    providers = (set(GAME_DEALS_PROVIDER_URLS) if game_deal_providers is None
                 else set(game_deal_providers))
    selected_urls = {url for provider, url in GAME_DEALS_PROVIDER_URLS.items()
                     if provider in providers}
    enabled_by_url = {TWITCH_DROPS_URL: bool(twitch_drops)}
    enabled_by_url.update({url: bool(game_deals) and url in selected_urls
                           for kind, url, _ in BUILTIN_SOURCES if kind == GAME_DEALS_KIND})
    if cheapshark_stores is not None and not cheapshark_stores:
        enabled_by_url[CHEAPSHARK_DEALS_URL] = False

    def q(conn) -> dict[str, int | None]:
        synced: dict[str, int | None] = {}
        ts = now()
        previous_mode = conn.execute(
            "SELECT value FROM meta WHERE key=?", (GAME_DEALS_IMPORT_MODE_META_KEY,)).fetchone()
        if previous_mode is None or previous_mode["value"] != game_deals_import_mode:
            prefix_length = len(GAME_DEALS_BASELINE_PREFIX)
            conn.execute("DELETE FROM meta WHERE substr(key, 1, ?)=?",
                         (prefix_length, GAME_DEALS_BASELINE_PREFIX))
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (GAME_DEALS_IMPORT_MODE_META_KEY, game_deals_import_mode))
        for kind, url, name in BUILTIN_SOURCES:
            if url not in enabled_by_url:
                # Platform sources (Steam etc.) are user-managed, not
                # created or toggled by the notification settings.
                continue
            enabled = enabled_by_url[url]
            if kind == TWITCH_DROPS_KIND:
                row = conn.execute("SELECT * FROM sources WHERE url=? OR kind=?",
                                   (url, kind)).fetchone()
            else:
                row = conn.execute("SELECT * FROM sources WHERE url=?", (url,)).fetchone()
            if row is not None:
                source_id = int(row["id"])
                added_at = row["added_at"]
                if kind == GAME_DEALS_KIND and enabled and not row["enabled"]:
                    # Re-enabling starts a fresh baseline instead of announcing
                    # every deal accumulated while the source was switched off.
                    added_at = ts
                conn.execute(
                    "UPDATE sources SET kind=?, url=?, name=?, enabled=?, added_at=?, "
                    "updated_at=? WHERE id=?",
                    (kind, url, name, int(enabled), added_at, ts, source_id))
                synced[url] = source_id
                continue
            if not enabled:
                synced[url] = None
                continue
            cursor = conn.execute(
                "INSERT INTO sources(kind, url, name, enabled, added_at, updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (kind, url, name, int(enabled), ts, ts))
            synced[url] = int(cursor.lastrowid)
        return synced
    return DB.write(q)


_SOURCE_FIELDS = frozenset({
    "kind", "url", "name", "folder_id", "priority", "enabled", "hidden",
    "sort_order", "icon_path", "etag", "last_modified", "last_check",
    "last_status", "last_error", "last_error_time", "next_check",
})


def update_source(source_id: int, **fields: Any) -> None:
    unknown = set(fields) - _SOURCE_FIELDS
    if unknown:
        raise ValueError(f"unknown source field(s): {', '.join(sorted(unknown))}")
    if not fields:
        return
    source = get_source(source_id)
    if is_system_source(source) and ({"kind", "url", "enabled"} & fields.keys()):
        raise ValueError("built-in source lifecycle is managed by settings")
    fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    values = list(fields.values()) + [source_id]

    def q(conn):
        conn.execute(f"UPDATE sources SET {cols} WHERE id=?", values)
    DB.write(q)


def set_sources_priority(source_ids: list[int], priority: bool) -> None:
    def q(conn):
        conn.executemany("UPDATE sources SET priority=?, updated_at=? WHERE id=?",
                         [(int(priority), now(), source_id) for source_id in source_ids])
    DB.write(q)


def set_sources_enabled(source_ids: list[int], enabled: bool) -> None:
    def q(conn):
        for source_id in source_ids:
            row = conn.execute("SELECT kind, url FROM sources WHERE id=?", (source_id,)).fetchone()
            if row is not None and is_system_source(dict(row)):
                continue
            conn.execute("UPDATE sources SET enabled=?, updated_at=? WHERE id=?",
                         (int(enabled), now(), source_id))
    DB.write(q)


def set_sources_hidden(source_ids: list[int], hidden: bool) -> None:
    """Hide/show sources without touching their articles (TZ 4.7)."""
    def q(conn):
        conn.executemany("UPDATE sources SET hidden=?, updated_at=? WHERE id=?",
                         [(int(hidden), now(), source_id) for source_id in source_ids])
    DB.write(q)


def delete_sources(source_ids: list[int]) -> None:
    def q(conn):
        for sid in source_ids:
            row = conn.execute("SELECT kind, url FROM sources WHERE id=?", (sid,)).fetchone()
            if row is not None and is_system_source(dict(row)):
                continue
            conn.execute("DELETE FROM sources WHERE id=?", (sid,))
    DB.write(q)


def due_sources(interval_minutes: int | None = None) -> list[dict[str, Any]]:
    """Enabled sources whose next check time has come.

    ``source_options.refresh_interval_min`` overrides the global interval
    when present; ``next_check`` still wins for retry-backoff sources.
    """
    def q(conn):
        current = now()
        if interval_minutes is None:
            return rows_to_dicts(conn.execute(
                "SELECT s.* FROM sources s WHERE s.enabled=1 "
                "AND (s.next_check IS NULL OR s.next_check <= ?)", (current,)))
        return rows_to_dicts(conn.execute(
            "SELECT s.* FROM sources s LEFT JOIN source_options o ON o.source_id=s.id "
            "WHERE s.enabled=1 AND ("
            "(s.next_check IS NOT NULL AND s.next_check <= ?) OR "
            "(s.next_check IS NULL AND (s.last_check IS NULL OR "
            "s.last_check + COALESCE(o.refresh_interval_min, ?) * 60 <= ?)))",
            (current, interval_minutes, current)))
    return DB.read(q)


def get_source_options(source_id: int) -> dict[str, Any]:
    def q(conn):
        row = conn.execute(
            "SELECT refresh_interval_min, username, password FROM source_options WHERE source_id=?",
            (source_id,)).fetchone()
        if row is None:
            return {}
        options = dict(row)
        try:
            options["password"] = unprotect_secret(options["password"])
        except SecretError:
            options["password"] = None
            options["credential_error"] = True
        return options
    return DB.read(q)


_UNSET = object()


def set_source_options(source_id: int, *, refresh_interval_min: int | None | object = _UNSET,
                       username: str | None | object = _UNSET,
                       password: str | None | object = _UNSET) -> None:
    def q(conn):
        row = conn.execute(
            "SELECT refresh_interval_min, username, password FROM source_options WHERE source_id=?",
            (source_id,)).fetchone()
        interval = row["refresh_interval_min"] if row is not None else None
        user = row["username"] if row is not None else None
        stored_password = row["password"] if row is not None else None
        if refresh_interval_min is not _UNSET:
            interval = refresh_interval_min
        if username is not _UNSET:
            user = username
        if password is not _UNSET:
            stored_password = protect_secret(password or "")
        conn.execute(
            "INSERT INTO source_options(source_id, refresh_interval_min, username, password) "
            "VALUES(?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
            "refresh_interval_min=excluded.refresh_interval_min, username=excluded.username, "
            "password=excluded.password",
            (source_id, interval, user, stored_password))
    DB.write(q)


# --------------------------------------------------------------------------
# Folders
# --------------------------------------------------------------------------

def add_folder(name: str) -> int:
    def q(conn) -> int:
        cur = conn.execute("INSERT INTO folders(name) VALUES(?)", (name,))
        return int(cur.lastrowid)
    return DB.write(q)


def rename_folder(folder_id: int, name: str) -> None:
    def q(conn):
        conn.execute("UPDATE folders SET name=? WHERE id=?", (name, folder_id))
    DB.write(q)


def list_folders() -> list[dict[str, Any]]:
    def q(conn):
        return rows_to_dicts(conn.execute(
            "SELECT f.*, (SELECT COUNT(*) FROM sources s WHERE s.folder_id = f.id) AS source_count "
            "FROM folders f ORDER BY f.sort_order, f.name COLLATE NOCASE"))
    return DB.read(q)


def delete_folder(folder_id: int, with_sources: bool) -> None:
    """TZ 4.6: delete only the folder or the folder with all its sources."""
    def q(conn):
        if with_sources:
            rows = conn.execute(
                "SELECT id, kind, url FROM sources WHERE folder_id=?", (folder_id,)).fetchall()
            for row in rows:
                if is_system_source(dict(row)):
                    conn.execute("UPDATE sources SET folder_id=NULL WHERE id=?", (row["id"],))
                else:
                    conn.execute("DELETE FROM items WHERE source_id=?", (row["id"],))
                    conn.execute("DELETE FROM sources WHERE id=?", (row["id"],))
        else:
            conn.execute("UPDATE sources SET folder_id=NULL WHERE folder_id=?", (folder_id,))
        conn.execute("DELETE FROM folders WHERE id=?", (folder_id,))
    DB.write(q)


# --------------------------------------------------------------------------
# Items
# --------------------------------------------------------------------------

def _insert_new_items(conn: Any, source_id: int, items: list[dict[str, Any]], *,
                      cross_feed_dedup: bool = False) -> list[dict[str, Any]]:
    inserted: list[dict[str, Any]] = []
    ts = now()
    words = _list_words(conn) if items else []
    rules = _list_rules(conn) if items else []
    for it in items:
        title, url = it.get("title", ""), it.get("url", "")
        digest = content_hash(title, url)
        # The indexed probe sees hashes inserted earlier in this same batch
        # (all inserts run on one connection inside a single transaction).
        if cross_feed_dedup and digest and conn.execute(
                "SELECT 1 FROM item_extras WHERE content_hash=? LIMIT 1",
                (digest,)).fetchone() is not None:
            continue
        gh = guid_hash(source_id, it.get("guid", ""), url, title, it.get("published"),
                       it.get("summary", ""), it.get("author", ""))
        cur = conn.execute(
            "INSERT OR IGNORE INTO items(source_id, guid_hash, title, url, author, published, "
            "summary, full_text, full_text_state, is_stream, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (source_id, gh, title, url, it.get("author", ""), it.get("published"),
             it.get("summary", ""), it.get("full_text") or None,
             2 if it.get("full_text") else 0, 1 if it.get("is_stream") else 0, ts, ts))
        if cur.rowcount == 1:
            item_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO item_extras(item_id, content_hash, enclosure_url, enclosure_type) "
                "VALUES(?,?,?,?)",
                (item_id, digest or None, it.get("enclosure_url") or None,
                 it.get("enclosure_type") or None))
            hit, _ = match_favorite_words(title, it.get("summary", ""),
                                          it.get("full_text", "") or "", source_id, words)
            if hit:
                conn.execute("UPDATE items SET favorite_hit=1 WHERE id=?", (item_id,))
            if rules:
                _apply_rules_in_conn(conn, [item_id], rules)
            inserted.append({**it, "id": item_id, "source_id": source_id,
                             "is_read": 0, "notified": 0, "favorite_hit": int(hit),
                             "is_bookmarked": 0, "content_hash": digest,
                             "is_stream": 1 if it.get("is_stream") else 0})
    return inserted


def record_source_check(source_id: int, status: str, *, expected_url: str,
                        expected_kind: str, expected_enabled: bool | None = None,
                        expected_added_at: float | None = None,
                        expected_updated_at: float | None = None,
                        items: list[dict[str, Any]] | None = None,
                        title: str = "", etag: str | None = None,
                        last_modified: str | None = None, error: str | None = None,
                        next_check: float | None = None,
                        cross_feed_dedup: bool = False,
                        meta_updates: dict[str, str] | None = None) -> list[dict[str, Any]] | None:
    def q(conn):
        source = conn.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
        if (source is None or source["url"] != expected_url
                or source["kind"] != expected_kind
                or (expected_enabled is not None and bool(source["enabled"]) != expected_enabled)
                or (expected_added_at is not None and source["added_at"] != expected_added_at)
                or (expected_updated_at is not None and source["updated_at"] != expected_updated_at)):
            return None
        ts = now()
        inserted = (_insert_new_items(conn, source_id, items or [],
                                      cross_feed_dedup=cross_feed_dedup)
                    if status == "ok" else [])
        name = source["name"]
        if status == "ok" and title and (not name or name == source["url"]):
            name = title
        if status == "not_modified":
            etag_value = etag if etag is not None else source["etag"]
            modified_value = last_modified if last_modified is not None else source["last_modified"]
        elif status == "ok":
            etag_value, modified_value = etag, last_modified
        else:
            etag_value, modified_value = source["etag"], source["last_modified"]
        conn.execute(
            "UPDATE sources SET name=?, etag=?, last_modified=?, last_check=?, last_status=?, "
            "last_error=?, last_error_time=?, next_check=?, updated_at=? WHERE id=?",
            (name, etag_value, modified_value, ts, "error" if status == "error" else "ok", error,
             ts if status == "error" else None, next_check, ts, source_id))
        conn.execute(
            "INSERT INTO check_history(source_id, ts, status, new_count, error) VALUES(?,?,?,?,?)",
            (source_id, ts, "error" if status == "error" else "ok", len(inserted), error))
        if status == "ok":
            for key, value in (meta_updates or {}).items():
                conn.execute(
                    "INSERT INTO meta(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value))
        return inserted
    return DB.write(q)


_ARTICLE_ORDERS = {
    "date_desc": "i.published DESC, i.id DESC",
    "date_asc": "i.published ASC, i.id ASC",
    "source": "s.name COLLATE NOCASE, i.published DESC, i.id DESC",
    "title": "i.title COLLATE NOCASE, i.published DESC, i.id DESC",
    "unread_first": "i.is_read, i.published DESC, i.id DESC",
}


def list_items(scope: str = "all", source_id: int | None = None, folder_id: int | None = None,
               limit: int = 100, before: tuple[float | None, int] | None = None,
               source_ids: list[int] | None = None, *, sort: str = "date_desc",
               search: str = "", tag_id: int | None = None, offset: int = 0,
               include_full_text: bool = True, published_after: float | None = None,
               published_before: float | None = None) -> list[dict[str, Any]]:
    """Paged item list. ``before`` is the keyset cursor for the default date order."""
    where: list[str] = ["s.hidden=0"]
    args: list[Any] = []
    if scope == "unread":
        where.append("i.is_read=0")
    elif scope == "priority":
        where.append("s.priority=1")
    elif scope == "favorites":
        where.append("i.favorite_hit=1")
    elif scope == "streams":
        where.append("i.is_stream=1")
    elif scope == "bookmarks":
        where.append("COALESCE(x.is_bookmarked, 0)=1")
    if source_id is not None:
        where.append("i.source_id=?")
        args.append(source_id)
    if folder_id is not None:
        where.append("i.source_id IN (SELECT id FROM sources WHERE folder_id=?)")
        args.append(folder_id)
    if source_ids is not None:
        where.append("i.source_id IN (" + ",".join("?" for _ in source_ids) + ")" if source_ids else "0")
        args.extend(source_ids)
    if tag_id is not None:
        where.append("EXISTS (SELECT 1 FROM item_tags itg WHERE itg.item_id=i.id AND itg.tag_id=?)")
        args.append(tag_id)
    if published_after is not None:
        where.append("COALESCE(i.published, i.created_at) >= ?")
        args.append(published_after)
    if published_before is not None:
        where.append("COALESCE(i.published, i.created_at) < ?")
        args.append(published_before)
    terms = [term for term in re.split(r"\s+", search.strip()) if term] if search else []
    if terms:
        # Trigram FTS makes substring search fast, but it needs at least three
        # characters to produce a token. Short or punctuation-only terms keep
        # the exact LIKE semantics.
        DB.ensure_search_index()
        clauses = []
        for term in terms:
            if DB.fts_enabled and sum(char.isalnum() for char in term) >= 3:
                escaped = term.replace('"', '""')
                if include_full_text:
                    clauses.append(
                        "i.id IN (SELECT rowid FROM items_fts WHERE items_fts MATCH ?)")
                    args.append(f'"{escaped}"')
                else:
                    clauses.append(
                        "i.id IN (SELECT rowid FROM items_fts WHERE items_fts MATCH ?)")
                    args.append(f'(title : "{escaped}" OR summary : "{escaped}")')
                continue
            like = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            columns = ("i.title LIKE ? ESCAPE '\\' OR i.summary LIKE ? ESCAPE '\\'"
                       + (" OR i.full_text LIKE ? ESCAPE '\\'" if include_full_text else ""))
            clauses.append("(" + columns + ")")
            args.extend([like] * (3 if include_full_text else 2))
        where.append("(" + " OR ".join(clauses) + ")")

    cursor = sort == "date_desc" and before is not None
    if cursor:
        if before[0] is None:
            where.append("(i.published IS NULL AND i.id < ?)")
            args.append(before[1])
        else:
            where.append("(i.published < ? OR (i.published = ? AND i.id < ?) OR i.published IS NULL)")
            args.extend([before[0], before[0], before[1]])

    def q(conn):
        sql = ("SELECT i.id, i.source_id, i.title, i.url, i.author, i.published, i.summary, "
               "i.full_text, i.full_text_state, i.is_read, i.is_stream, i.favorite_hit, "
               "COALESCE(x.is_bookmarked, 0) AS is_bookmarked, x.enclosure_url, x.enclosure_type, "
               "s.name AS source_name, s.url AS source_url, s.kind AS source_kind, "
               "s.priority AS source_priority "
               "FROM items i JOIN sources s ON s.id = i.source_id "
               "LEFT JOIN item_extras x ON x.item_id = i.id "
               "WHERE " + " AND ".join(where) +
               " ORDER BY " + _ARTICLE_ORDERS.get(sort, _ARTICLE_ORDERS["date_desc"]) +
               " LIMIT ?" + ("" if cursor else " OFFSET ?"))
        args.append(max(1, min(limit, 500)))
        if not cursor:
            args.append(max(0, offset))
        return rows_to_dicts(conn.execute(sql, args))
    return DB.read(q)


def get_item(item_id: int) -> dict[str, Any] | None:
    def q(conn):
        return row_to_dict(conn.execute(
            "SELECT i.*, COALESCE(x.is_bookmarked, 0) AS is_bookmarked, "
            "x.enclosure_url, x.enclosure_type, "
            "s.name AS source_name, s.url AS source_url, s.kind AS source_kind, "
            "s.priority AS source_priority FROM items i JOIN sources s ON s.id=i.source_id "
            "LEFT JOIN item_extras x ON x.item_id=i.id WHERE i.id=?", (item_id,)).fetchone())
    return DB.read(q)


def source_item_counts(source_ids: Iterable[int] | None = None) -> dict[int, dict[str, int]]:
    """Per-source total and unread counts for the sources table.

    Passing ``source_ids`` restricts the aggregate to those rows, so read-state
    updates do not rescan every article in the database.
    """
    ids = None if source_ids is None else [int(source_id) for source_id in source_ids]

    def q(conn):
        sql = ("SELECT source_id, COUNT(*) AS total, "
               "SUM(CASE WHEN is_read=0 THEN 1 ELSE 0 END) AS unread FROM items")
        params: tuple[int, ...] = ()
        if ids is not None:
            if not ids:
                return {}
            sql += f" WHERE source_id IN ({','.join('?' for _ in ids)})"
            params = tuple(ids)
        sql += " GROUP BY source_id"
        result: dict[int, dict[str, int]] = {}
        for r in conn.execute(sql, params):
            result[int(r["source_id"])] = {
                "total": int(r["total"]), "unread": int(r["unread"] or 0)}
        return result
    return DB.read(q)


def source_item_count(source_id: int) -> dict[str, int]:
    """Total and unread counts for one source."""
    source_id = int(source_id)
    return source_item_counts({source_id}).get(source_id, {"total": 0, "unread": 0})


def has_priority_unread(*, include_hidden: bool = True) -> bool:
    """Whether any priority source still has unread articles."""
    def q(conn):
        sql = ("SELECT EXISTS(SELECT 1 FROM items i "
               "JOIN sources s ON s.id=i.source_id "
               "WHERE s.priority=1 AND i.is_read=0")
        if not include_hidden:
            sql += " AND s.hidden=0"
        return bool(conn.execute(sql + ")").fetchone()[0])
    return DB.read(q)


def unread_stats() -> tuple[int, int]:
    """(unread articles, number of sources with unread) excluding hidden sources."""
    def q(conn):
        row = conn.execute(
            "SELECT COUNT(*) AS articles, COUNT(DISTINCT i.source_id) AS sources "
            "FROM items i JOIN sources s ON s.id=i.source_id "
            "WHERE i.is_read=0 AND s.hidden=0").fetchone()
        return int(row["articles"]), int(row["sources"])
    return DB.read(q)


def unread_digest(limit: int = 500) -> list[dict[str, Any]]:
    """Newest unread articles, keeping one copy of each cross-feed story."""
    def q(conn):
        return rows_to_dicts(conn.execute("""
            WITH ranked AS (
                SELECT i.id, i.source_id, i.title, i.url, i.author, i.published,
                       i.summary, i.full_text, i.full_text_state, i.is_read,
                       i.is_stream, i.favorite_hit, i.created_at,
                       COALESCE(x.is_bookmarked, 0) AS is_bookmarked,
                       x.enclosure_url, x.enclosure_type,
                       s.name AS source_name, s.url AS source_url, s.kind AS source_kind,
                       s.priority AS source_priority,
                       ROW_NUMBER() OVER (
                           PARTITION BY COALESCE(NULLIF(x.content_hash, ''),
                                                 'item:' || i.id)
                           ORDER BY COALESCE(i.published, i.created_at) DESC, i.id DESC
                       ) AS duplicate_rank
                FROM items i JOIN sources s ON s.id=i.source_id
                LEFT JOIN item_extras x ON x.item_id=i.id
                WHERE i.is_read=0 AND s.hidden=0
            )
            SELECT * FROM ranked WHERE duplicate_rank=1
            ORDER BY COALESCE(published, created_at) DESC, id DESC
            LIMIT ?
        """, (max(1, min(int(limit), 500)),)))
    return DB.read(q)


def mark_items_read(item_ids: list[int], read: bool = True) -> None:
    def q(conn):
        conn.executemany(
            "UPDATE items SET is_read=?, updated_at=? WHERE id=?",
            [(1 if read else 0, now(), iid) for iid in item_ids])
    DB.write(q)


def mark_items_unread(item_ids: list[int]) -> None:
    """Explicit wrapper used by the UI's "mark unread" action."""
    mark_items_read(item_ids, read=False)


def mark_all_read(source_id: int | None = None, scope: str = "all") -> None:
    def q(conn):
        sql = "UPDATE items SET is_read=1 WHERE is_read=0"
        args: list[Any] = []
        if source_id is not None:
            sql += " AND source_id=?"
            args.append(source_id)
        elif scope == "priority":
            sql += " AND source_id IN (SELECT id FROM sources WHERE priority=1)"
        elif scope == "favorites":
            sql += " AND favorite_hit=1"
        elif scope == "streams":
            sql += " AND is_stream=1"
        conn.execute(sql, args)
    DB.write(q)


def update_full_text(item_id: int, expected_url: str, text: str, state: int) -> bool:
    def q(conn):
        item = conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if (item is None or item["url"] != expected_url or item["full_text"]
                or item["full_text_state"] == 2):
            return False
        hit, _ = match_favorite_words(item["title"], item["summary"], text,
                                      item["source_id"], _list_words(conn))
        conn.execute(
            "UPDATE items SET full_text=?, full_text_state=?, favorite_hit=?, updated_at=? WHERE id=?",
            (text or None, state, int(hit), now(), item_id))
        return True
    return DB.write(q)


def reset_full_text_failures(source_id: int) -> None:
    def q(conn) -> None:
        conn.execute(
            "UPDATE items SET full_text_state=0, updated_at=? "
            "WHERE source_id=? AND full_text_state=3 AND (full_text IS NULL OR full_text='')",
            (now(), source_id))
    DB.write(q)


def claim_items_for_notification(item_ids: set[int], *, new_records: bool = True,
                                 priority: bool = False, favorite_words: bool = False,
                                 streams: bool = False, twitch_drops: bool = False,
                                 game_deals: bool = False,
                                 ignore_shorts: bool = False) -> list[dict]:
    """Mark fresh items as notified and return those worth notifying about.

    With ``ignore_shorts`` (TZ 7.2) Shorts stay unclaimed: they live in the
    article list but never produce notifications."""
    if not item_ids or not (new_records or priority or favorite_words or streams
                            or twitch_drops or game_deals):
        return []

    def q(conn):
        conn.execute("BEGIN IMMEDIATE")
        ids = list(item_ids)
        matched = []
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            placeholders = ",".join("?" for _ in chunk)
            matched.extend(conn.execute(
                "SELECT i.id, i.source_id, i.title, i.favorite_hit, i.is_stream, s.priority, "
                "s.name AS source_name, s.kind AS source_kind FROM items i "
                "JOIN sources s ON s.id=i.source_id "
                f"WHERE i.notified=0 AND i.id IN ({placeholders}) "
                "AND (? OR (? AND s.priority=1) OR (? AND i.favorite_hit=1) "
                "OR (? AND i.is_stream=1) OR (? AND s.kind=?) OR (? AND s.kind=?)) "
                "AND (NOT ? OR i.url NOT LIKE '%/shorts/%')",
                (*chunk, int(new_records), int(priority), int(favorite_words),
                 int(streams), int(twitch_drops), TWITCH_DROPS_KIND,
                 int(game_deals), GAME_DEALS_KIND, int(ignore_shorts))).fetchall())
        conn.executemany("UPDATE items SET notified=1 WHERE id=?",
                         [(row["id"],) for row in matched])
        return rows_to_dicts(matched)

    return DB.write(q)


def release_items_for_notification(item_ids: set[int]) -> None:
    if not item_ids:
        return

    def q(conn) -> None:
        conn.executemany("UPDATE items SET notified=0 WHERE id=? AND notified=1",
                         [(item_id,) for item_id in item_ids])
    DB.write(q)


# --------------------------------------------------------------------------
# Favorite words (TZ 11.2-11.5)
# --------------------------------------------------------------------------


def _list_words(conn: Any) -> list[dict[str, Any]]:
    words = rows_to_dicts(conn.execute("SELECT * FROM favorite_words ORDER BY id"))
    for word in words:
        word["source_ids"] = [int(row["source_id"]) for row in conn.execute(
            "SELECT source_id FROM favorite_word_sources WHERE word_id=? ORDER BY source_id",
            (word["id"],))]
    return words


def list_words() -> list[dict[str, Any]]:
    return DB.read(_list_words)


def replace_favorite_words(words: list[dict], expected: list[dict]) -> bool:
    def q(conn):
        conn.execute("BEGIN IMMEDIATE")
        if _list_words(conn) != expected:
            return False
        conn.execute("DELETE FROM favorite_words")
        for word in words:
            cursor = conn.execute(
                "INSERT INTO favorite_words(word, scope, case_sensitive, whole_word) VALUES(?,?,?,?)",
                (word["word"], word["scope"], int(word["case_sensitive"]), int(word["whole_word"])))
            conn.executemany(
                "INSERT INTO favorite_word_sources(word_id, source_id) VALUES(?,?)",
                [(cursor.lastrowid, source_id) for source_id in word["source_ids"]])
        _reevaluate_favorite_flags(conn, words)
        return True
    return DB.write(q)


def sources_with_words() -> set[int]:
    """Sources explicitly configured with favorite words -> badge (TZ 11.5)."""
    def q(conn):
        return {int(r["source_id"]) for r in conn.execute(
            "SELECT DISTINCT source_id FROM favorite_word_sources")}
    return DB.read(q)


def _reevaluate_favorite_flags(conn: Any, words: list[dict]) -> None:
    cursor = conn.execute(
        "SELECT id, title, summary, full_text, source_id, favorite_hit FROM items")
    while batch := cursor.fetchmany(200):
        changes = []
        for item in batch:
            hit, _ = match_favorite_words(item["title"], item["summary"], item["full_text"] or "",
                                          item["source_id"], words)
            if hit != bool(item["favorite_hit"]):
                changes.append((int(hit), item["id"]))
        conn.executemany("UPDATE items SET favorite_hit=? WHERE id=?", changes)


# --------------------------------------------------------------------------
# Check history (TZ 13.5)
# --------------------------------------------------------------------------

def get_source_diagnostics(source_id: int) -> dict[str, Any] | None:
    def q(conn):
        return row_to_dict(conn.execute(
            "SELECT s.name, s.last_check, s.last_status, s.last_error, "
            "(SELECT h.new_count FROM check_history h "
            "WHERE h.source_id=s.id AND h.ts=s.last_check AND h.status=s.last_status "
            "ORDER BY h.id DESC LIMIT 1) AS new_count "
            "FROM sources s WHERE s.id=?", (source_id,)).fetchone())
    return DB.read(q)


# --------------------------------------------------------------------------
# OPML (TZ 4.1.6-4.1.7)
# --------------------------------------------------------------------------

def import_opml_sources(sources: list[dict[str, Any]]) -> tuple[int, int, list[int]]:
    def q(conn):
        urls = {row["url"] for row in conn.execute("SELECT url FROM sources")}
        folders = {row["name"]: row["id"] for row in conn.execute("SELECT id, name FROM folders")}
        source_ids: list[int] = []
        added = duplicates = 0
        timestamp = now()
        for source in sources:
            url = source["url"]
            if url in urls:
                duplicates += 1
                continue
            folder = source["folder"]
            folder_id = None
            if folder:
                if folder not in folders:
                    cursor = conn.execute("INSERT INTO folders(name) VALUES(?)", (folder,))
                    folders[folder] = int(cursor.lastrowid)
                folder_id = folders[folder]
            cursor = conn.execute(
                "INSERT INTO sources(kind, url, name, folder_id, added_at, updated_at) "
                "VALUES('rss',?,?,?,?,?)",
                (url, source["name"] or url, folder_id, timestamp, timestamp))
            source_ids.append(int(cursor.lastrowid))
            urls.add(url)
            added += 1
        return added, duplicates, source_ids
    return DB.write(q)


def sources_for_opml() -> list[dict[str, Any]]:
    def q(conn):
        # OPML is a feed subscription format: include only platforms that are
        # fetched through the RSS/Atom pipeline, not JSON/API-only services.
        feed_kinds = [kind for kind, platform in PLATFORMS.items()
                      if platform.fetch == FEED]
        placeholders = ",".join("?" for _ in feed_kinds)
        return rows_to_dicts(conn.execute(
            "SELECT s.url, s.name, s.kind, (SELECT name FROM folders f WHERE f.id=s.folder_id) "
            f"AS folder FROM sources s WHERE s.kind IN ({placeholders}) "
            "ORDER BY s.name COLLATE NOCASE", feed_kinds))
    return DB.read(q)


# --------------------------------------------------------------------------
# Bookmarks / read later
# --------------------------------------------------------------------------

def set_bookmark(item_id: int, bookmarked: bool) -> None:
    def q(conn):
        conn.execute(
            "INSERT INTO item_extras(item_id, is_bookmarked) VALUES(?,?) "
            "ON CONFLICT(item_id) DO UPDATE SET is_bookmarked=excluded.is_bookmarked",
            (item_id, 1 if bookmarked else 0))
    DB.write(q)


# --------------------------------------------------------------------------
# User tags
# --------------------------------------------------------------------------

def list_tags() -> list[dict[str, Any]]:
    def q(conn):
        return rows_to_dicts(conn.execute(
            "SELECT t.*, (SELECT COUNT(*) FROM item_tags it WHERE it.tag_id=t.id) AS item_count "
            "FROM tags t ORDER BY t.name COLLATE NOCASE"))
    return DB.read(q)


def get_item_tags(item_id: int) -> list[int]:
    def q(conn):
        return [int(row[0]) for row in conn.execute(
            "SELECT tag_id FROM item_tags WHERE item_id=? ORDER BY tag_id", (item_id,))]
    return DB.read(q)


def set_item_tags(item_id: int, tag_ids: list[int]) -> None:
    def q(conn):
        conn.execute("DELETE FROM item_tags WHERE item_id=?", (item_id,))
        conn.executemany("INSERT OR IGNORE INTO item_tags(item_id, tag_id) VALUES(?,?)",
                         [(item_id, tag_id) for tag_id in tag_ids])
    DB.write(q)


# --------------------------------------------------------------------------
# Article rules
# --------------------------------------------------------------------------


_RULE_FIELDS = frozenset({
    "name", "enabled", "pattern", "match_field", "use_regex", "case_sensitive",
    "action", "action_value", "source_id", "sort_order",
})
_RULE_ACTIONS = {"mark_read", "bookmark", "tag", "skip_notify"}


def _list_rules(conn: Any) -> list[dict[str, Any]]:
    return rows_to_dicts(conn.execute(
        "SELECT * FROM article_rules WHERE enabled=1 ORDER BY sort_order, id"))


def list_rules() -> list[dict[str, Any]]:
    return DB.read(lambda conn: rows_to_dicts(conn.execute(
        "SELECT * FROM article_rules ORDER BY sort_order, id")))


def _valid_rule(rule: dict[str, Any]) -> bool:
    if not str(rule.get("pattern", "")).strip():
        return False
    if not (rule.get("match_field") in {"text", "title", "url", "source"}
            and rule.get("action") in _RULE_ACTIONS):
        return False
    if rule.get("action") == "tag" and not str(rule.get("action_value") or "").strip():
        return False
    if rule.get("use_regex"):
        try:
            compile_safe_regex(str(rule.get("pattern") or ""),
                               0 if rule.get("case_sensitive") else re.IGNORECASE)
        except (re.error, ValueError, OverflowError, RecursionError):
            return False
    return True


def replace_rules(rules: list[dict[str, Any]]) -> None:
    """Replace the whole rule list while preserving valid rule identities."""
    def q(conn):
        existing = {int(row[0]) for row in conn.execute("SELECT id FROM article_rules")}
        kept: set[int] = set()
        for order, rule in enumerate(rules):
            rule_id = int(rule.get("id") or 0)
            if rule_id and rule_id in kept:
                raise ValueError("duplicate rule id")
            fields = {key: rule.get(key) for key in _RULE_FIELDS}
            fields["name"] = fields["name"] or ""
            fields["pattern"] = fields["pattern"] or ""
            fields["match_field"] = fields["match_field"] or "text"
            fields["action"] = fields["action"] or "mark_read"
            fields["action_value"] = fields["action_value"] or ""
            fields["source_id"] = fields["source_id"] or None
            fields["enabled"] = int(bool(fields["enabled"]))
            fields["use_regex"] = int(bool(fields["use_regex"]))
            fields["case_sensitive"] = int(bool(fields["case_sensitive"]))
            fields["sort_order"] = order
            if not _valid_rule(fields):
                raise ValueError("invalid article rule")
            columns = ", ".join(fields)
            placeholders = ",".join("?" for _ in fields)
            assignments = ", ".join(f"{key}=?" for key in fields)
            if rule_id in existing and rule_id not in kept:
                conn.execute(f"UPDATE article_rules SET {assignments} WHERE id=?",
                             (*fields.values(), rule_id))
                kept.add(rule_id)
            else:
                kept.add(int(conn.execute(
                    f"INSERT INTO article_rules({columns}) VALUES({placeholders})",
                    tuple(fields.values())).lastrowid))
        for rule_id in existing - kept:
            conn.execute("DELETE FROM article_rules WHERE id=?", (rule_id,))
    DB.write(q)


def replace_tags(tags: list[dict[str, Any]]) -> None:
    """Replace the tag catalog while preserving ids of existing tags."""
    def q(conn):
        existing = {int(row[0]): row[1] for row in conn.execute("SELECT id, name FROM tags")}
        names = {name: tag_id for tag_id, name in existing.items()}
        incoming_ids: set[int] = set()
        incoming_names: set[str] = set()
        for tag in tags:
            name = str(tag.get("name") or "").strip()
            tag_id = int(tag.get("id") or 0)
            color = str(tag.get("color") or "").strip()
            if not name or name in incoming_names or (tag_id and tag_id in incoming_ids):
                raise ValueError("invalid or duplicate tag")
            if color and re.fullmatch(r"#[0-9a-fA-F]{6}", color) is None:
                raise ValueError("invalid tag color")
            owner = names.get(name)
            if owner is not None and owner != tag_id:
                raise ValueError("duplicate tag name")
            incoming_ids.add(tag_id)
            incoming_names.add(name)

        kept: set[int] = set()
        for tag in tags:
            name = str(tag.get("name") or "").strip()
            color = str(tag.get("color") or "").strip()
            tag_id = int(tag.get("id") or 0)
            if tag_id in existing and tag_id not in kept:
                conn.execute("UPDATE tags SET name=?, color=? WHERE id=?", (name, color, tag_id))
                kept.add(tag_id)
            else:
                kept.add(int(conn.execute(
                    "INSERT INTO tags(name, color) VALUES(?,?)", (name, color)).lastrowid))
        for tag_id in set(existing) - kept:
            conn.execute("DELETE FROM tags WHERE id=?", (tag_id,))
    DB.write(q)


def _rule_matches(rule: dict[str, Any], item: dict[str, Any]) -> bool:
    if rule["source_id"] is not None and int(item.get("source_id", 0)) != int(rule["source_id"]):
        return False
    field = rule.get("match_field", "text")
    if field == "title":
        text = item.get("title", "") or ""
    elif field == "url":
        text = item.get("url", "") or ""
    elif field == "source":
        text = item.get("source_name", "") or ""
    else:
        text = " ".join(str(item.get(key) or "") for key in ("title", "summary", "full_text"))
    pattern = rule.get("pattern", "") or ""
    flags = 0 if rule.get("case_sensitive") else re.IGNORECASE
    try:
        if rule.get("use_regex"):
            return safe_regex_search(pattern, text, flags)
        needle = pattern if rule.get("case_sensitive") else pattern.casefold()
        return needle in (text if rule.get("case_sensitive") else text.casefold())
    except (AttributeError, TypeError, ValueError):
        return False


def _apply_rules_in_conn(conn: Any, item_ids: list[int],
                         rules: list[dict[str, Any]]) -> dict[str, int]:
    applied: dict[str, int] = {}
    for item_id in item_ids:
        row = conn.execute(
            "SELECT i.*, s.name AS source_name FROM items i JOIN sources s ON s.id=i.source_id "
            "WHERE i.id=?", (item_id,)).fetchone()
        if row is None:
            continue
        item = dict(row)
        for rule in rules:
            if not _rule_matches(rule, item):
                continue
            action = rule.get("action")
            if action == "mark_read":
                conn.execute("UPDATE items SET is_read=1 WHERE id=?", (item_id,))
            elif action == "bookmark":
                conn.execute(
                    "INSERT INTO item_extras(item_id, is_bookmarked) VALUES(?,1) "
                    "ON CONFLICT(item_id) DO UPDATE SET is_bookmarked=1", (item_id,))
            elif action == "skip_notify":
                conn.execute("UPDATE items SET notified=1 WHERE id=?", (item_id,))
            elif action == "tag":
                name = str(rule.get("action_value") or "").strip()
                if name:
                    tag = conn.execute("SELECT id FROM tags WHERE name=?", (name,)).fetchone()
                    tag_id = int(tag[0]) if tag else int(conn.execute(
                        "INSERT INTO tags(name) VALUES(?)", (name,)).lastrowid)
                    conn.execute("INSERT OR IGNORE INTO item_tags(item_id, tag_id) VALUES(?,?)",
                                 (item_id, tag_id))
            applied[action] = applied.get(action, 0) + 1
    return applied


def apply_rules_to_all() -> int:
    """Re-run enabled rules over the whole database; return applied action count."""
    def q(conn):
        rules = _list_rules(conn)
        if not rules:
            return 0
        item_ids = [int(row[0]) for row in conn.execute("SELECT id FROM items")]
        applied = 0
        for offset in range(0, len(item_ids), 500):
            stats = _apply_rules_in_conn(conn, item_ids[offset:offset + 500], rules)
            applied += sum(stats.values())
        return applied
    return DB.write(q)


# --------------------------------------------------------------------------
# Retention
# --------------------------------------------------------------------------

def prune_items(retention_days: int, max_per_source: int, *,
                preserve_bookmarks: bool = True) -> int:
    """Delete old/excess articles; bookmarks are retained unless explicitly disabled."""
    def q(conn) -> int:
        removed = 0
        protected = (" AND NOT EXISTS (SELECT 1 FROM item_extras e "
                     "WHERE e.item_id=items.id AND e.is_bookmarked=1)") if preserve_bookmarks else ""
        if retention_days > 0:
            cutoff = now() - retention_days * 86400
            cur = conn.execute(
                "DELETE FROM items WHERE created_at IS NOT NULL AND created_at < ?" + protected,
                (cutoff,))
            removed += cur.rowcount
        if max_per_source > 0:
            rows = conn.execute(
                "SELECT source_id, COUNT(*) AS total FROM items WHERE 1=1" + protected
                + " GROUP BY source_id").fetchall()
            for row in rows:
                excess = int(row["total"]) - max_per_source
                if excess <= 0:
                    continue
                cur = conn.execute(
                    "DELETE FROM items WHERE id IN (SELECT id FROM items WHERE source_id=?"
                    + protected + " ORDER BY published DESC, id DESC LIMIT -1 OFFSET ?)",
                    (row["source_id"], max_per_source))
                removed += cur.rowcount
        return removed
    return DB.write(q)
