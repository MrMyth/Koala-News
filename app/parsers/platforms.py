"""Platform registry: the single source of truth for supported source kinds (TZ 4.2).

Every is_<platform> predicate lives here. The database column ``sources.kind``
stores the platform key; the UI and the updater resolve everything through this
registry. RSS platforms are converted to their feed URLs without network;
API-only platforms (Twitch, Kick, Rutube, Telegram, Bluesky) use JSON handlers.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from app.core.i18n import tr
from app.parsers.youtube import is_youtube_feed

FEED = "feed"    # RSS/Atom fetched through the feedparser pipeline
JSON = "json"    # custom async handler

TWITCH_DROPS_KIND = "twitch_drops"
TWITCH_DROPS_URL = "https://ttvdrops.lovinator.space/api/v1/twitch/campaigns/"
GAME_DEALS_KIND = "game_deals"
STEAM_KIND = "steam"
EPIC_KIND = "epic"
EPIC_URL = "https://store-site-backend-static-ipv4.ak.epicgames.com/freeGamesPromotions"
ITCH_SALES_URL = "https://itch.io/games/on-sale.xml"
ITCH_FREE_URL = "https://itch.io/games/free.xml"
INDIEGALA_SALES_URL = "https://www.indiegala.com/store_games_rss?page=1&sale=true"
CHEAPSHARK_DEALS_URL = "https://www.cheapshark.com/api/1.0/deals"
FREE_TO_KEEP_URL = "https://freetokeep.gg/api/v1/offers?limit=200"
UBISOFT_SALES_URL = "https://store.ubisoft.com/us/deals?lang=en_US"

GAME_DEALS_URLS = frozenset({
    ITCH_SALES_URL, INDIEGALA_SALES_URL, CHEAPSHARK_DEALS_URL, FREE_TO_KEEP_URL,
    UBISOFT_SALES_URL,
})
GAME_DEALS_PROVIDER_URLS = {
    "itch": ITCH_SALES_URL,
    "indiegala": INDIEGALA_SALES_URL,
    "cheapshark": CHEAPSHARK_DEALS_URL,
    "freetokeep": FREE_TO_KEEP_URL,
    "ubisoft": UBISOFT_SALES_URL,
}
BUILTIN_SOURCES = (
    (TWITCH_DROPS_KIND, TWITCH_DROPS_URL, tr("source_type_twitch_drops")),
    (GAME_DEALS_KIND, ITCH_SALES_URL, tr("game_deals_source_itch")),
    (GAME_DEALS_KIND, INDIEGALA_SALES_URL, tr("game_deals_source_indiegala")),
    (GAME_DEALS_KIND, CHEAPSHARK_DEALS_URL, tr("game_deals_source_cheapshark")),
    (GAME_DEALS_KIND, FREE_TO_KEEP_URL, tr("game_deals_source_freetokeep")),
    (GAME_DEALS_KIND, UBISOFT_SALES_URL, tr("game_deals_source_ubisoft")),
)


def is_system_source(source: dict | None) -> bool:
    """True for built-in sources whose lifecycle is owned by settings."""
    if not source:
        return False
    return (source.get("kind") == TWITCH_DROPS_KIND
            or (source.get("kind") == GAME_DEALS_KIND
                and source.get("url") in GAME_DEALS_URLS))

_STEAM_FEED_PATH = re.compile(r"^/feeds/news\.xml/?$")
_STEAM_APP_PATH = re.compile(r"^/app/(\d{1,10})")
_EPIC_STORE_HOSTS = {"store.epicgames.com", "www.store.epicgames.com"}
_EPIC_API_HOST = "store-site-backend-static-ipv4.ak.epicgames.com"
_EPIC_FREE_PATH = re.compile(r"^/(?:[A-Za-z]{2}(?:-[A-Za-z]{2})?/)?free-games/?$")
_GITHUB_FEED_PATH = re.compile(
    r"^/[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}/(releases|tags)\.atom$")
_GITHUB_COMMITS_PATH = re.compile(
    r"^/[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}/commits(?:/[A-Za-z0-9_.\-]+)?\.atom$")
_GITHUB_REPO_PATH = re.compile(r"^/([A-Za-z0-9_.-]{1,100})/([A-Za-z0-9_.-]{1,100})(?:/|$)")
_ITCH_FEED_PATH = re.compile(r"^/[^/]+/devlog\.rss$")
_ITCH_GAME_PATH = re.compile(r"^/[^/]+/?$")
_TWITCH_LOGIN = re.compile(r"^/([A-Za-z0-9_]{3,25})/?$")
_KICK_SLUG = re.compile(r"^/([A-Za-z0-9_]{2,40})/?$")
_RUTUBE_CHANNEL = re.compile(r"^/channel/(\d{1,20})/?$")
_GOODGAME_HOSTS = {"goodgame.ru", "www.goodgame.ru"}
_GOODGAME_FEED_PATH = re.compile(r"^/rss/?$")
_REDDIT_HOSTS = {"reddit.com", "www.reddit.com", "old.reddit.com", "new.reddit.com",
                 "np.reddit.com", "rss.reddit.com"}
_REDDIT_FEED_PATH = re.compile(r"^/r/[A-Za-z0-9_+]{2,60}(?:/(?:new|hot|top|rising))?/?\.rss$")
_TELEGRAM_HOSTS = {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}
_TELEGRAM_CHANNEL = re.compile(r"^/([A-Za-z0-9_]{4,32})/?$")
_TELEGRAM_PREVIEW = re.compile(r"^/s/([A-Za-z0-9_]{4,32})/?$")
_YT_CHANNEL = re.compile(r"^/channel/(UC[A-Za-z0-9_-]{22})/?$")
_YT_PLAYLIST_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_YT_USER = re.compile(r"^/user/([A-Za-z0-9_.-]{1,60})/?$")

_MASTODON_PROFILE = re.compile(r"^/@([A-Za-z0-9_]{1,30})(?:/\d+)?/?$")
_MASTODON_PROFILE_FEED = re.compile(r"^/@([A-Za-z0-9_]{1,30})\.rss$")
_MASTODON_TAG = re.compile(r"^/tags/([A-Za-z0-9_.-]{1,60})/?$")
_MASTODON_TAG_FEED = re.compile(r"^/tags/([A-Za-z0-9_.-]{1,60})\.rss$")
_LEMMY_FEED = re.compile(r"^/feeds/(?:all|local)\.xml$")
_LEMMY_COMMUNITY_FEED = re.compile(r"^/feeds/c/([A-Za-z0-9_@.-]{1,80})\.xml$")
_LEMMY_COMMUNITY = re.compile(r"^/c/([A-Za-z0-9_@.-]{1,80})/?$")
_HN_HOSTS = {"news.ycombinator.com", "www.news.ycombinator.com"}
_HABR_HOSTS = {"habr.com", "www.habr.com"}
_HABR_FEED = re.compile(r"(?:[a-z]{2}/)?rss(?:/[^/]+)*")
_HABR_SECTION = re.compile(r"(?:[a-z]{2}/)?(?:all|hub/[^/]+)")
_DTF_HOSTS = {"dtf.ru", "www.dtf.ru"}
_STACK_HOSTS = {"stackoverflow.com", "www.stackoverflow.com", "serverfault.com",
                "www.serverfault.com", "superuser.com", "www.superuser.com"}
_STACK_TAG_PAGE = re.compile(r"^/questions/tagged/([^/]+)/?$")
_BSKY_HOSTS = {"bsky.app", "www.bsky.app"}
_BSKY_HANDLE = re.compile(
    r"^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_BSKY_PROFILE = re.compile(r"^/profile/([A-Za-z0-9._-]{1,253})/?$")
_BSKY_FEED = re.compile(r"^/feed/([^/]+)/([^/]+)/([^/]+)/?$")
_VIMEO_HOSTS = {"vimeo.com", "www.vimeo.com"}
_VIMEO_FEED = re.compile(r"^/([A-Za-z0-9_-]{1,60})/videos/rss/?$")
_VIMEO_PAGE = re.compile(r"^/([A-Za-z0-9_-]{1,60})/videos/?$")
_MEDIUM_HOSTS = {"medium.com", "www.medium.com"}
_MEDIUM_FEED = re.compile(r"^/feed/(@?[A-Za-z0-9_-]{1,60})/?$")
_MEDIUM_PAGE = re.compile(r"^/@([A-Za-z0-9_-]{1,60})/?$")
_DEVTO_HOSTS = {"dev.to", "www.dev.to"}
_DEVTO_FEED = re.compile(r"^/feed/([A-Za-z0-9_]{1,40})/?$")
_DEVTO_PAGE = re.compile(r"^/([A-Za-z0-9_]{1,40})/?$")
_DEVTO_RESERVED = {"feed", "tags", "search", "login", "signup", "about", "podcast",
                   "listings", "challenges", "shop", "sponsors", "events", "new"}
_TUMBLR_HOST = re.compile(r"^(?:www\.)?([A-Za-z0-9-]{1,60})\.tumblr\.com$")
_LJ_HOST = re.compile(r"^(?:www\.)?([A-Za-z0-9-]{1,60})\.livejournal\.com$")

# Reserved path segments that must not be treated as a channel login.
_TWITCH_RESERVED = {"videos", "about", "directory", "store", "settings",
                    "downloads", "p", "team", "search", "manage"}
_KICK_RESERVED = {"api", "auth", "login", "signup", "dashboard", "settings",
                  "search", "about", "terms", "privacy"}

_TELEGRAM_RESERVED = {"s", "c", "i", "joinchat", "share", "privacy", "terms",
                      "faq", "blog", "premium", "contest"}


@dataclass(frozen=True)
class Candidate:
    """A discovery result: where to subscribe and what platform it is."""
    kind: str
    url: str
    title: str = ""
    preview: tuple[str, ...] = ()   # recent article titles for the dialog
    empty: bool = False             # valid feed that contains no entries yet


@dataclass(frozen=True)
class Platform:
    kind: str
    i18n_key: str                 # source_type_* column/filter title
    fetch: str = FEED
    full_text: bool = True        # allow full-text extraction for articles
    detect: Callable[[str], bool] | None = None

    @property
    def handler(self) -> Any:
        if self.fetch != JSON:
            return None
        from app.parsers.handlers import (bluesky, epic, game_deals, kick, rutube,
                                          telegram, twitch, twitch_drops)
        return {"twitch": twitch, "twitch_drops": twitch_drops,
                "game_deals": game_deals, "epic": epic, "kick": kick, "rutube": rutube,
                "telegram": telegram, "bluesky": bluesky}[self.kind]


def _parts(url: str):
    """Safe urlsplit: http(s) only, no userinfo, host present."""
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or (parsed.port is not None and parsed.port < 1)
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)):
            return None
    except ValueError:
        return None
    return parsed


def _query_value(url: str, key: str) -> str | None:
    parsed = _parts(url)
    if parsed is None:
        return None
    values = [value for name, value in parse_qsl(parsed.query, keep_blank_values=True)
              if name == key]
    return values[0] if len(values) == 1 else None


# -- detectors ---------------------------------------------------------------

def _is_game_deals(url: str) -> bool:
    return url in GAME_DEALS_URLS


def _is_youtube(url: str) -> bool:
    return is_youtube_feed(url)


def _is_steam(url: str) -> bool:
    parsed = _parts(url)
    return bool(parsed is not None
                and parsed.hostname in {"store.steampowered.com", "www.store.steampowered.com"}
                and _STEAM_FEED_PATH.match(parsed.path)
                and bool(_query_value(url, "appid")))


def epic_source(url: str) -> bool:
    """True for the Epic free-games API and its public storefront page."""
    parsed = _parts(url)
    if parsed is None:
        return False
    host = parsed.hostname.lower()
    if host == _EPIC_API_HOST:
        return parsed.path.rstrip("/") == "/freeGamesPromotions"
    return host in _EPIC_STORE_HOSTS and _EPIC_FREE_PATH.match(parsed.path) is not None


def _is_epic(url: str) -> bool:
    return epic_source(url)


def _is_github(url: str) -> bool:
    parsed = _parts(url)
    return bool(parsed is not None
                and parsed.hostname in {"github.com", "www.github.com"}
                and (_GITHUB_FEED_PATH.match(parsed.path)
                     or _GITHUB_COMMITS_PATH.match(parsed.path)))


def _is_itch(url: str) -> bool:
    parsed = _parts(url)
    return bool(parsed is not None
                and parsed.hostname.endswith(".itch.io") and parsed.hostname != "itch.io"
                and _ITCH_FEED_PATH.match(parsed.path))


def twitch_login(url: str) -> str | None:
    parsed = _parts(url)
    if parsed is None or parsed.hostname not in {"twitch.tv", "www.twitch.tv", "m.twitch.tv"}:
        return None
    match = _TWITCH_LOGIN.match(parsed.path)
    if match is None or match.group(1).lower() in _TWITCH_RESERVED:
        return None
    return match.group(1)


def _is_twitch(url: str) -> bool:
    return twitch_login(url) is not None


def kick_slug(url: str) -> str | None:
    parsed = _parts(url)
    if parsed is None or parsed.hostname not in {"kick.com", "www.kick.com"}:
        return None
    match = _KICK_SLUG.match(parsed.path)
    if match is None or match.group(1).lower() in _KICK_RESERVED:
        return None
    return match.group(1)


def _is_kick(url: str) -> bool:
    return kick_slug(url) is not None


def rutube_person_id(url: str) -> str | None:
    parsed = _parts(url)
    if parsed is None or parsed.hostname not in {"rutube.ru", "www.rutube.ru"}:
        return None
    match = _RUTUBE_CHANNEL.match(parsed.path)
    return match.group(1) if match else None


def _is_rutube(url: str) -> bool:
    return rutube_person_id(url) is not None


def _is_reddit(url: str) -> bool:
    """Recognize subreddit Atom feeds (official reddit.com/rss gateway)."""
    parsed = _parts(url)
    return bool(parsed is not None
                and parsed.hostname in _REDDIT_HOSTS
                and _REDDIT_FEED_PATH.match(parsed.path))


def _is_goodgame(url: str) -> bool:
    parsed = _parts(url)
    return bool(parsed is not None
                and parsed.hostname in _GOODGAME_HOSTS
                and _GOODGAME_FEED_PATH.match(parsed.path))


def telegram_channel(url: str) -> str | None:
    """Return a public channel name from t.me/<name> or t.me/s/<name>."""
    parsed = _parts(url)
    if parsed is None or parsed.hostname not in _TELEGRAM_HOSTS:
        return None
    match = _TELEGRAM_PREVIEW.match(parsed.path)
    if match is None:
        match = _TELEGRAM_CHANNEL.match(parsed.path)
    if match is None:
        return None
    channel = match.group(1)
    return None if channel.lower() in _TELEGRAM_RESERVED else channel


def _is_telegram(url: str) -> bool:
    return telegram_channel(url) is not None


# -- public RSS platforms -----------------------------------------------------
# Each helper returns the canonical feed URL. In "pages" mode a pasted profile,
# tag or section page is converted too; detection itself only accepts feeds so
# an unrelated RSS subscription is never reclassified by a page-shaped URL.

def _origin(parsed) -> str:
    return f"{parsed.scheme}://{parsed.netloc}"


_NON_FEDIVERSE_HOSTS = frozenset(
    _HN_HOSTS | _HABR_HOSTS | _DTF_HOSTS | _STACK_HOSTS | _BSKY_HOSTS
    | _VIMEO_HOSTS | _MEDIUM_HOSTS | _DEVTO_HOSTS | _REDDIT_HOSTS | {
        "youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be",
        "youtube-nocookie.com", "www.youtube-nocookie.com",
        "store.steampowered.com", "www.store.steampowered.com",
        "store.epicgames.com", "www.store.epicgames.com",
        _EPIC_API_HOST,
        "github.com", "www.github.com", "itch.io", "www.itch.io",
        "goodgame.ru", "www.goodgame.ru",
        "twitch.tv", "www.twitch.tv", "m.twitch.tv",
        "kick.com", "www.kick.com", "rutube.ru", "www.rutube.ru",
        "t.me", "www.t.me", "telegram.me", "www.telegram.me",
        "example.com", "www.example.com", "example.org", "www.example.org",
        "example.net", "www.example.net", "example.test", "localhost",
    }
)


def _fediverse_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    if "." not in host or host in _NON_FEDIVERSE_HOSTS:
        return False
    if _TUMBLR_HOST.match(host) or _LJ_HOST.match(host):
        return False
    return True


def mastodon_feed(url: str, *, pages: bool = False) -> str | None:
    parsed = _parts(url)
    if parsed is None or not _fediverse_host(parsed.hostname):
        return None
    if (_MASTODON_PROFILE_FEED.match(parsed.path)
            or _MASTODON_TAG_FEED.match(parsed.path)):
        return url
    if not pages:
        return None
    match = _MASTODON_PROFILE.match(parsed.path)
    if match:
        return f"{_origin(parsed)}/@{match.group(1)}.rss"
    match = _MASTODON_TAG.match(parsed.path)
    if match:
        return f"{_origin(parsed)}/tags/{match.group(1)}.rss"
    return None


def lemmy_feed(url: str, *, pages: bool = False) -> str | None:
    parsed = _parts(url)
    if parsed is None or not _fediverse_host(parsed.hostname):
        return None
    if _LEMMY_FEED.match(parsed.path) or _LEMMY_COMMUNITY_FEED.match(parsed.path):
        return url
    if not pages:
        return None
    match = _LEMMY_COMMUNITY.match(parsed.path)
    if match:
        return f"{_origin(parsed)}/feeds/c/{match.group(1)}.xml"
    return None


def hackernews_feed(url: str, *, pages: bool = False) -> str | None:
    parsed = _parts(url)
    if parsed is None or parsed.hostname.lower() not in _HN_HOSTS:
        return None
    path = parsed.path.rstrip("/")
    if path == "/rss":
        return url
    if pages and path in {"", "/news"}:
        return f"{_origin(parsed)}/rss"
    return None


def habr_feed(url: str, *, pages: bool = False) -> str | None:
    parsed = _parts(url)
    if parsed is None or parsed.hostname.lower() not in _HABR_HOSTS:
        return None
    path = parsed.path.strip("/")
    if _HABR_FEED.fullmatch(path):
        return url
    if pages and path == "":
        return f"{_origin(parsed)}/rss/all/"
    if not pages or not _HABR_SECTION.fullmatch(path):
        return None
    parts = path.split("/")
    if len(parts[0]) == 2 and parts[0].isalpha():
        prefix, parts = parts[0] + "/", parts[1:]
    else:
        prefix = ""
    return f"{_origin(parsed)}/{prefix}rss/{'/'.join(parts)}/"


def dtf_feed(url: str, *, pages: bool = False) -> str | None:
    parsed = _parts(url)
    if parsed is None or parsed.hostname.lower() not in _DTF_HOSTS:
        return None
    path = parsed.path.rstrip("/")
    if path == "/rss":
        return url
    if pages and path == "":
        return f"{_origin(parsed)}/rss"
    return None


def _is_stack_host(host: str) -> bool:
    return (host in _STACK_HOSTS or host.endswith(".stackexchange.com")
            or host.endswith(".stackoverflow.com"))


def stackoverflow_feed(url: str, *, pages: bool = False) -> str | None:
    parsed = _parts(url)
    if parsed is None or not _is_stack_host(parsed.hostname.lower()):
        return None
    if (parsed.path.rstrip("/") == "/feeds/tag"
            and _query_value(url, "tagnames") is not None):
        return url
    if not pages:
        return None
    match = _STACK_TAG_PAGE.match(parsed.path)
    if match is None:
        return None
    tag = quote(unquote(match.group(1)), safe="")
    return f"{_origin(parsed)}/feeds/tag?tagnames={tag}"


def bluesky_target(url: str) -> tuple[str, str] | None:
    """Canonical Bluesky target: ('actor', handle) or ('feed', at-uri)."""
    parsed = _parts(url)
    if parsed is None or parsed.hostname.lower() not in _BSKY_HOSTS:
        return None
    match = _BSKY_PROFILE.match(parsed.path)
    if match:
        handle = unquote(match.group(1))
        if _BSKY_HANDLE.fullmatch(handle):
            return "actor", handle
        return None
    match = _BSKY_FEED.match(parsed.path)
    if match:
        did, collection, name = (unquote(match.group(1)), unquote(match.group(2)),
                                 unquote(match.group(3)))
        if did.startswith("did:") and collection.endswith(".generator") and name:
            return "feed", f"at://{did}/{collection}/{name}"
    return None


def vimeo_feed(url: str, *, pages: bool = False) -> str | None:
    parsed = _parts(url)
    if parsed is None or parsed.hostname.lower() not in _VIMEO_HOSTS:
        return None
    if _VIMEO_FEED.match(parsed.path):
        return url
    if not pages:
        return None
    match = _VIMEO_PAGE.match(parsed.path)
    return f"{_origin(parsed)}/{match.group(1)}/videos/rss" if match else None


def medium_feed(url: str, *, pages: bool = False) -> str | None:
    parsed = _parts(url)
    if parsed is None or parsed.hostname.lower() not in _MEDIUM_HOSTS:
        return None
    if _MEDIUM_FEED.match(parsed.path):
        return url
    if not pages:
        return None
    match = _MEDIUM_PAGE.match(parsed.path)
    return f"{_origin(parsed)}/feed/@{match.group(1)}" if match else None


def devto_feed(url: str, *, pages: bool = False) -> str | None:
    parsed = _parts(url)
    if parsed is None or parsed.hostname.lower() not in _DEVTO_HOSTS:
        return None
    if _DEVTO_FEED.match(parsed.path):
        return url
    if not pages:
        return None
    match = _DEVTO_PAGE.match(parsed.path)
    if match is None or match.group(1).lower() in _DEVTO_RESERVED:
        return None
    return f"{_origin(parsed)}/feed/{match.group(1)}"


def _tumblr_user(host: str) -> str | None:
    match = _TUMBLR_HOST.match(host)
    return match.group(1) if match else None


def tumblr_feed(url: str, *, pages: bool = False) -> str | None:
    parsed = _parts(url)
    if parsed is None or _tumblr_user(parsed.hostname.lower()) is None:
        return None
    if parsed.path.rstrip("/") == "/rss":
        return url
    if pages and parsed.path.rstrip("/") == "":
        return f"{_origin(parsed)}/rss"
    return None


def _lj_user(host: str) -> str | None:
    match = _LJ_HOST.match(host)
    return match.group(1) if match else None


def livejournal_feed(url: str, *, pages: bool = False) -> str | None:
    parsed = _parts(url)
    if parsed is None or _lj_user(parsed.hostname.lower()) is None:
        return None
    if parsed.path.rstrip("/") in {"/data/rss", "/data/atom"}:
        return url
    if pages and parsed.path.rstrip("/") == "":
        return f"{_origin(parsed)}/data/rss"
    return None


def _is_mastodon(url: str) -> bool:
    return mastodon_feed(url) is not None


def _is_lemmy(url: str) -> bool:
    return lemmy_feed(url) is not None


def _is_hackernews(url: str) -> bool:
    return hackernews_feed(url) is not None


def _is_habr(url: str) -> bool:
    return habr_feed(url) is not None


def _is_dtf(url: str) -> bool:
    return dtf_feed(url) is not None


def _is_stackoverflow(url: str) -> bool:
    return stackoverflow_feed(url) is not None


def _is_bluesky(url: str) -> bool:
    return bluesky_target(url) is not None


def _is_vimeo(url: str) -> bool:
    return vimeo_feed(url) is not None


def _is_medium(url: str) -> bool:
    return medium_feed(url) is not None


def _is_devto(url: str) -> bool:
    return devto_feed(url) is not None


def _is_tumblr(url: str) -> bool:
    return tumblr_feed(url) is not None


def _is_livejournal(url: str) -> bool:
    return livejournal_feed(url) is not None


PLATFORMS: dict[str, Platform] = {
    "rss": Platform("rss", "source_type_rss"),
    "youtube": Platform("youtube", "source_type_youtube", full_text=False, detect=_is_youtube),
    "steam": Platform("steam", "source_type_steam", detect=_is_steam),
    "epic": Platform("epic", "source_type_epic", fetch=JSON, full_text=False, detect=_is_epic),
    "github": Platform("github", "source_type_github", detect=_is_github),
    "itch": Platform("itch", "source_type_itch", detect=_is_itch),
    "reddit": Platform("reddit", "source_type_reddit", full_text=False, detect=_is_reddit),
    "goodgame": Platform("goodgame", "source_type_goodgame", detect=_is_goodgame),
    "twitch": Platform("twitch", "source_type_twitch", fetch=JSON, full_text=False,
                       detect=_is_twitch),
    "kick": Platform("kick", "source_type_kick", fetch=JSON, full_text=False, detect=_is_kick),
    "rutube": Platform("rutube", "source_type_rutube", fetch=JSON, detect=_is_rutube),
    "twitch_drops": Platform("twitch_drops", "source_type_twitch_drops", fetch=JSON,
                             full_text=False),
    "game_deals": Platform("game_deals", "source_type_game_deals", fetch=JSON,
                           full_text=False, detect=_is_game_deals),
    "telegram": Platform("telegram", "source_type_telegram", fetch=JSON, full_text=False,
                         detect=_is_telegram),
    "mastodon": Platform("mastodon", "source_type_mastodon", full_text=False,
                         detect=_is_mastodon),
    "lemmy": Platform("lemmy", "source_type_lemmy", full_text=False, detect=_is_lemmy),
    "hackernews": Platform("hackernews", "source_type_hackernews", full_text=False,
                           detect=_is_hackernews),
    "habr": Platform("habr", "source_type_habr", detect=_is_habr),
    "dtf": Platform("dtf", "source_type_dtf", detect=_is_dtf),
    "stackoverflow": Platform("stackoverflow", "source_type_stackoverflow",
                              detect=_is_stackoverflow),
    "bluesky": Platform("bluesky", "source_type_bluesky", fetch=JSON, full_text=False,
                        detect=_is_bluesky),
    "vimeo": Platform("vimeo", "source_type_vimeo", detect=_is_vimeo),
    "medium": Platform("medium", "source_type_medium", detect=_is_medium),
    "devto": Platform("devto", "source_type_devto", detect=_is_devto),
    "tumblr": Platform("tumblr", "source_type_tumblr", detect=_is_tumblr),
    "livejournal": Platform("livejournal", "source_type_livejournal", detect=_is_livejournal),
}

# Detection order: specific platforms first, "rss" is the fallback.
_DETECT_ORDER = ("youtube", "steam", "epic", "github", "game_deals", "itch", "reddit",
                 "goodgame", "twitch", "kick", "rutube", "telegram", "mastodon",
                 "lemmy", "hackernews", "habr", "dtf", "stackoverflow", "bluesky",
                 "vimeo", "medium", "devto", "tumblr", "livejournal")

# Kinds handled by convert_url before the legacy per-host branches.
_PAGE_KINDS = frozenset({"bluesky"})
_FEED_KINDS = frozenset({"game_deals", "mastodon", "lemmy", "hackernews", "habr",
                         "dtf", "stackoverflow", "vimeo", "medium", "devto",
                         "tumblr", "livejournal"})

NO_FULL_TEXT_KINDS = frozenset(
    platform.kind for platform in PLATFORMS.values() if not platform.full_text)


def get_platform(kind: str) -> Platform | None:
    return PLATFORMS.get(kind)


def detect_platform(url: str) -> str:
    """Platform key for a URL; "rss" when no specific platform matches."""
    for kind in _DETECT_ORDER:
        if PLATFORMS[kind].detect is not None and PLATFORMS[kind].detect(url):
            return kind
    return "rss"


# -- URL conversion (networkless where possible) -----------------------------

def convert_url(url: str) -> list[Candidate]:
    """Turn a pasted page URL into subscription candidates (no network)."""
    parsed = _parts(url)
    if parsed is None:
        return []
    host = parsed.hostname.lower()

    # Feeds and Bluesky pages keep their platform kind without network access.
    detected = detect_platform(url)
    if detected in _PAGE_KINDS | _FEED_KINDS:
        return [Candidate(detected, url)]

    if parsed.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        if is_youtube_feed(url):
            return [Candidate("youtube", url)]
        match = _YT_CHANNEL.match(parsed.path)
        if match:
            channel = match.group(1)
            return [Candidate("youtube",
                              f"https://www.youtube.com/feeds/videos.xml?channel_id={channel}")]
        playlist = _query_value(url, "list")
        if playlist and _YT_PLAYLIST_ID.fullmatch(playlist):
            return [Candidate("youtube",
                              f"https://www.youtube.com/feeds/videos.xml?playlist_id={playlist}")]
        user = _YT_USER.match(parsed.path)
        if user:
            return [Candidate("youtube",
                              f"https://www.youtube.com/feeds/videos.xml?user={user.group(1)}")]
        return []  # /@handle and video pages need a page fetch (discovery)

    if host in {"store.steampowered.com", "www.store.steampowered.com"}:
        if _is_steam(url):
            return [Candidate("steam", url)]
        match = _STEAM_APP_PATH.match(parsed.path)
        if match:
            return [Candidate("steam",
                              f"https://store.steampowered.com/feeds/news.xml/?appid={match.group(1)}")]
        return []

    if host in _EPIC_STORE_HOSTS:
        if _EPIC_FREE_PATH.match(parsed.path):
            return [Candidate("epic", EPIC_URL, tr("source_type_epic"))]
        return []
    if host == _EPIC_API_HOST:
        if parsed.path.rstrip("/") == "/freeGamesPromotions":
            return [Candidate("epic", EPIC_URL, tr("source_type_epic"))]
        return []

    if host in {"github.com", "www.github.com"}:
        if _is_github(url):
            return [Candidate("github", url)]
        match = _GITHUB_REPO_PATH.match(parsed.path)
        if match:
            owner, repository = match.group(1), match.group(2)
            return [Candidate("github",
                              f"https://github.com/{owner}/{repository}/releases.atom")]
        return []

    if host.endswith(".itch.io") and host != "itch.io":
        if _is_itch(url):
            return [Candidate("itch", url)]
        if _ITCH_GAME_PATH.match(parsed.path):
            game = parsed.path.strip("/")
            base = f"https://{host}/{game}"
            return [Candidate("itch", f"{base}/devlog.rss")]
        return []

    login = twitch_login(url)
    if login:
        return [Candidate("twitch", f"https://twitch.tv/{login}")]

    slug = kick_slug(url)
    if slug:
        return [Candidate("kick", f"https://kick.com/{slug}")]

    person = rutube_person_id(url)
    if person:
        return [Candidate("rutube", f"https://rutube.ru/channel/{person}/")]

    if _is_reddit(url):
        return [Candidate("reddit", url)]

    if _is_goodgame(url):
        return [Candidate("goodgame", "https://goodgame.ru/rss")]

    channel = telegram_channel(url)
    if channel:
        return [Candidate("telegram", f"https://t.me/s/{channel}")]

    # Public RSS platforms: convert a profile/tag/section page into its feed.
    for kind, feed in (
        # Site-specific /@user pages must win over generic Mastodon profiles.
        ("medium", medium_feed(url, pages=True)),
        ("devto", devto_feed(url, pages=True)),
        ("mastodon", mastodon_feed(url, pages=True)),
        ("lemmy", lemmy_feed(url, pages=True)),
        ("hackernews", hackernews_feed(url, pages=True)),
        ("habr", habr_feed(url, pages=True)),
        ("dtf", dtf_feed(url, pages=True)),
        ("stackoverflow", stackoverflow_feed(url, pages=True)),
        ("vimeo", vimeo_feed(url, pages=True)),
        ("tumblr", tumblr_feed(url, pages=True)),
        ("livejournal", livejournal_feed(url, pages=True)),
    ):
        if feed:
            return [Candidate(kind, feed)]

    # Unknown page: no networkless conversion; discovery fetches it instead.
    return []
