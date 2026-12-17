import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core import paths

# Import the singleton against a temporary path rather than the user's config.
with tempfile.TemporaryDirectory() as import_directory:
    with patch.object(paths, "SETTINGS_DIR", Path(import_directory)), \
         patch.object(paths, "CONFIG_PATH", Path(import_directory) / "config.json"):
        from app.database import repo
        from app.database.db import Database
        from app.parsers.platforms import (
            EPIC_URL, GAME_DEALS_URLS, NO_FULL_TEXT_KINDS, PLATFORMS, Candidate,
            convert_url, detect_platform, get_platform,
        )


YT_CHANNEL = "UC" + "a" * 22
YT_FEED = f"https://www.youtube.com/feeds/videos.xml?channel_id={YT_CHANNEL}"


class PlatformDetectionTests(unittest.TestCase):
    def test_known_feed_platforms_detected_and_converted(self):
        cases = [
            ("youtube", YT_FEED),
            ("steam", "https://store.steampowered.com/feeds/news.xml/?appid=1091500"),
            ("github", "https://github.com/koala/news/releases.atom"),
            ("itch", "https://user.itch.io/koala-game/devlog.rss"),
            ("reddit", "https://www.reddit.com/r/news/new/.rss"),
            ("reddit", "https://old.reddit.com/r/koala/.rss"),
            ("reddit", "https://www.reddit.com/r/a+b.rss"),
            ("reddit", "https://rss.reddit.com/r/news/.rss"),
            ("goodgame", "https://goodgame.ru/rss"),
            ("mastodon", "https://mastodon.social/@Gargron.rss"),
            ("mastodon", "https://mastodon.social/tags/python.rss"),
            ("lemmy", "https://lemmy.world/feeds/all.xml"),
            ("lemmy", "https://lemmy.world/feeds/c/technology.xml"),
            ("hackernews", "https://news.ycombinator.com/rss"),
            ("habr", "https://habr.com/rss/all/"),
            ("habr", "https://habr.com/ru/rss/hub/python/"),
            ("dtf", "https://dtf.ru/rss"),
            ("stackoverflow", "https://stackoverflow.com/feeds/tag?tagnames=python"),
            ("stackoverflow", "https://serverfault.com/feeds/tag?tagnames=docker"),
            ("vimeo", "https://vimeo.com/staff/videos/rss"),
            ("medium", "https://medium.com/feed/@dan_abramov"),
            ("devto", "https://dev.to/feed/rhymes"),
            ("tumblr", "https://staff.tumblr.com/rss"),
            ("livejournal", "https://ruam.livejournal.com/data/rss"),
            ("bluesky", "https://bsky.app/profile/bsky.app"),
            ("bluesky", "https://bsky.app/feed/did:plc:abc/app.bsky.feed.generator/whats-hot"),
        ]
        for kind, url in cases:
            with self.subTest(kind=kind, url=url):
                self.assertEqual(detect_platform(url), kind)
                expected = (Candidate("goodgame", "https://goodgame.ru/rss")
                            if kind == "goodgame" else Candidate(kind, url))
                self.assertEqual(convert_url(url), [expected])

    def test_builtin_game_deal_urls_keep_their_platform_kind(self):
        for url in GAME_DEALS_URLS:
            with self.subTest(url=url):
                self.assertEqual(detect_platform(url), "game_deals")
                self.assertEqual(convert_url(url), [Candidate("game_deals", url)])

    def test_epic_free_games_page_and_api_convert_to_the_api_source(self):
        for url in ("https://store.epicgames.com/en-US/free-games",
                    "https://store.epicgames.com/ru-RU/free-games/",
                    EPIC_URL):
            with self.subTest(url=url):
                self.assertEqual(detect_platform(url), "epic")
                self.assertEqual([(candidate.kind, candidate.url)
                                  for candidate in convert_url(url)],
                                 [("epic", EPIC_URL)])
        self.assertEqual(convert_url("https://store.epicgames.com/en-US/p/fortnite"), [])
        self.assertEqual(detect_platform("https://store.epicgames.com/en-US/p/fortnite"), "rss")

    def test_channel_pages_convert_without_network(self):
        cases = {
            YT_FEED:
                f"https://www.youtube.com/channel/{YT_CHANNEL}/",
            "https://store.steampowered.com/feeds/news.xml/?appid=1091500":
                "https://store.steampowered.com/app/1091500/Cyber_Koala/",
            "https://github.com/koala/news/releases.atom":
                "https://github.com/koala/news/tree/main/docs",
            "https://user.itch.io/koala-game/devlog.rss":
                "https://user.itch.io/koala-game",
            "https://twitch.tv/shroud":
                "https://twitch.tv/shroud",
            "https://kick.com/xqc":
                "https://kick.com/xqc",
            "https://rutube.ru/channel/23872149/":
                "https://rutube.ru/channel/23872149/",
            "https://t.me/s/koala_channel": "https://t.me/koala_channel",
            "https://mastodon.social/@Gargron.rss": "https://mastodon.social/@Gargron/12345",
            "https://mastodon.social/tags/python.rss": "https://mastodon.social/tags/python",
            "https://lemmy.world/feeds/c/technology.xml": "https://lemmy.world/c/technology",
            "https://news.ycombinator.com/rss": "https://news.ycombinator.com/",
            "https://habr.com/ru/rss/all/": "https://habr.com/ru/all/",
            "https://habr.com/ru/rss/hub/python/": "https://habr.com/ru/hub/python/",
            "https://dtf.ru/rss": "https://dtf.ru/",
            "https://stackoverflow.com/feeds/tag?tagnames=c%2B%2B":
                "https://stackoverflow.com/questions/tagged/c%2B%2B",
            "https://vimeo.com/staff/videos/rss": "https://vimeo.com/staff/videos",
            "https://medium.com/feed/@dan_abramov": "https://medium.com/@dan_abramov",
            "https://dev.to/feed/rhymes": "https://dev.to/rhymes",
            "https://staff.tumblr.com/rss": "https://staff.tumblr.com/",
            "https://ruam.livejournal.com/data/rss": "https://ruam.livejournal.com/",
        }
        # Telegram page URLs are normalized to the canonical preview URL.
        for page_url in ("https://t.me/koala_channel", "https://www.t.me/koala_channel",
                         "https://telegram.me/koala_channel/"):
            with self.subTest(url=page_url):
                self.assertEqual(convert_url(page_url),
                                 [Candidate("telegram", "https://t.me/s/koala_channel")])
                self.assertEqual(detect_platform(page_url), "telegram")
        for expected_feed, page_url in cases.items():
            with self.subTest(url=page_url):
                expected_kind = detect_platform(expected_feed)
                self.assertEqual(convert_url(page_url),
                                 [Candidate(expected_kind, expected_feed)])

    def test_additional_page_conversions(self):
        cases = {
            "https://news.ycombinator.com/news": ("hackernews", "https://news.ycombinator.com/rss"),
            "https://habr.com/": ("habr", "https://habr.com/rss/all/"),
            "https://www.serverfault.com/questions/tagged/docker":
                ("stackoverflow", "https://www.serverfault.com/feeds/tag?tagnames=docker"),
            "https://ru.stackoverflow.com/questions/tagged/python":
                ("stackoverflow", "https://ru.stackoverflow.com/feeds/tag?tagnames=python"),
        }
        for page_url, (kind, feed) in cases.items():
            with self.subTest(url=page_url):
                self.assertEqual(detect_platform(feed), kind)
                self.assertEqual(convert_url(page_url), [Candidate(kind, feed)])

    def test_bluesky_requires_a_valid_target(self):
        for url in ("https://bsky.app/profile/..", "https://bsky.app/profile/alice",
                    "https://bsky.app/feed/not-a-did/app.bsky.feed.generator/hot"):
            with self.subTest(url=url):
                self.assertEqual(detect_platform(url), "rss")
                self.assertEqual(convert_url(url), [])

    def test_unknown_pages_convert_to_nothing(self):
        for url in ("https://example.com/news", "https://www.youtube.com/watch?v=M7lc1UVf-VE",
                    "https://www.youtube.com/@koala", "https://github.com/koala"):
            with self.subTest(url=url):
                self.assertEqual(convert_url(url), [])

    def test_reserved_paths_are_not_channel_logins(self):
        for url in ("https://twitch.tv/videos", "https://twitch.tv/directory",
                    "https://kick.com/api/v2/channels/xqc"):
            with self.subTest(url=url):
                self.assertNotEqual(detect_platform(url), "twitch")
                self.assertNotEqual(detect_platform(url), "kick")
        self.assertEqual(detect_platform("https://twitch.tv/videos"), "rss")

    def test_unknown_platforms_have_no_special_handling(self):
        """An unrecognized URL is simply treated as an ordinary page/feed."""
        for url in ("https://unknown.test/page", "https://m.unknown.test/feed",
                    "https://example.com/feed", "https://unknown.test/rss"):
            with self.subTest(url=url):
                self.assertEqual(detect_platform(url), "rss")
                self.assertEqual(convert_url(url), [])

    def test_registry_integrity(self):
        self.assertEqual(set(PLATFORMS),
                         {"rss", "youtube", "steam", "epic", "github", "itch", "reddit",
                          "goodgame", "twitch", "twitch_drops", "game_deals", "kick",
                          "rutube", "telegram", "mastodon", "lemmy", "hackernews", "habr",
                          "dtf", "stackoverflow", "bluesky", "vimeo", "medium", "devto",
                          "tumblr", "livejournal"})
        self.assertEqual(NO_FULL_TEXT_KINDS,
                         {"youtube", "twitch", "twitch_drops", "game_deals", "epic", "kick",
                          "reddit", "telegram", "mastodon", "lemmy", "hackernews", "bluesky"})
        self.assertIsNone(get_platform("unknown"))
        for kind, platform in PLATFORMS.items():
            with self.subTest(kind=kind):
                self.assertEqual(platform.i18n_key, f"source_type_{kind}")
                self.assertIn(platform.fetch, {"feed", "json"})
                if platform.fetch == "feed":
                    self.assertIsNone(platform.handler)
                else:
                    self.assertIsNotNone(platform.handler)

    def test_telegram_reserved_paths_are_not_channels(self):
        for url in ("https://t.me/s", "https://t.me/joinchat/abcd", "https://t.me/faq"):
            with self.subTest(url=url):
                self.assertNotEqual(detect_platform(url), "telegram")
                self.assertEqual(convert_url(url), [])

    def test_detect_fallback_is_rss(self):
        for url in ("https://example.com/feed.xml", "https://example.com/rss/news/",
                    "https://www.reddit.com/r/news/comments/1x/post/",  # page, not .rss
                    "https://www.reddit.com/r/news",  # subreddit page
                    "not a url at all", ""):
            with self.subTest(url=url):
                self.assertEqual(detect_platform(url), "rss")


if __name__ == "__main__":
    unittest.main()
