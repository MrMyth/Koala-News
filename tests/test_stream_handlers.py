import asyncio
import json
import os
import unittest
from datetime import datetime, timezone

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core.i18n import tr
from app.parsers.handlers import HandlerError, iso_timestamp
from app.parsers.handlers import bluesky, kick, rutube, telegram, twitch
from app.services.http_client import FetchResult


CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"
TWITCH_LOGIN = "shroud"
KICK_SLUG = "xqc"
RUTUBE_PERSON = "23872149"

TwitchInstant = datetime(2026, 11, 19, 10, 0, 0, tzinfo=timezone.utc)


class FakeHttp:
    """Captures requests; replies with the configured JSON body or failure."""

    def __init__(self, body=b"", *, status=200, error=None, raw=None):
        self.body = body
        self.raw = raw
        self.status = status
        self.error = error
        self.posts = []
        self.gets = []

    async def post_json(self, url, payload, *, headers=None, **kwargs):
        self.posts.append((url, payload, headers))
        return self._result(url)

    async def fetch(self, url, **kwargs):
        self.gets.append((url, kwargs.get("headers")))
        return self._result(url)

    def _result(self, url):
        body = self.raw if self.raw is not None else self.body
        return FetchResult(url=url, status=self.status, body=body, error=self.error)


def run(coro):
    return asyncio.run(coro)


class TwitchHandlerTests(unittest.TestCase):
    def payload(self, user):
        return json.dumps({"data": {"user": user}}).encode()

    def test_online_stream_becomes_single_stream_entry(self):
        user = {"displayName": "shroud", "stream": {"id": "412", "title": "Ranked grind",
                                                    "createdAt": "2026-11-19T10:00:00Z",
                                                    "game": {"name": "Counter-Strike"}}}
        http = FakeHttp(self.payload(user))
        feed = run(twitch.fetch(http, f"https://twitch.tv/{TWITCH_LOGIN}"))
        self.assertEqual(feed.title, "shroud")
        self.assertEqual(len(feed.items), 1)
        item = feed.items[0]
        self.assertEqual(item["guid"], "twitch:412")
        self.assertEqual(item["title"], "Ranked grind")
        self.assertEqual(item["url"], f"https://twitch.tv/{TWITCH_LOGIN}")
        self.assertEqual(item["published"], TwitchInstant.timestamp())
        self.assertTrue(item["is_stream"])
        self.assertEqual(item["summary"], "Counter-Strike")

    def test_request_uses_public_client_id_and_channel_variable(self):
        http = FakeHttp(self.payload({"displayName": "shroud", "stream": None}))
        run(twitch.fetch(http, f"https://twitch.tv/{TWITCH_LOGIN}"))
        url, payload, headers = http.posts[0]
        self.assertEqual(url, "https://gql.twitch.tv/gql")
        self.assertEqual(headers["Client-ID"], CLIENT_ID)
        self.assertEqual(payload["variables"]["login"], TWITCH_LOGIN)

    def test_offline_channel_returns_empty_feed(self):
        http = FakeHttp(self.payload({"displayName": "shroud", "stream": None}))
        feed = run(twitch.fetch(http, f"https://twitch.tv/{TWITCH_LOGIN}"))
        self.assertEqual(feed.title, "shroud")
        self.assertEqual(feed.items, [])

    def test_missing_user_raises(self):
        http = FakeHttp(self.payload(None))
        with self.assertRaises(HandlerError):
            run(twitch.fetch(http, f"https://twitch.tv/{TWITCH_LOGIN}"))

    def test_http_and_transport_errors_raise(self):
        for http in (FakeHttp(error="connection reset"), FakeHttp(status=500)):
            with self.subTest(error=http.error, status=http.status):
                with self.assertRaises(HandlerError):
                    run(twitch.fetch(http, f"https://twitch.tv/{TWITCH_LOGIN}"))

    def test_invalid_json_and_bad_url_raise(self):
        with self.assertRaises(HandlerError):
            run(twitch.fetch(FakeHttp(raw=b"<html>not json</html>"), f"https://twitch.tv/{TWITCH_LOGIN}"))
        with self.assertRaises(HandlerError):
            run(twitch.fetch(FakeHttp(), "https://twitch.tv/videos"))


class KickHandlerTests(unittest.TestCase):
    online = {"id": 668, "slug": KICK_SLUG, "display_name": "xQc",
              "livestream": {"id": "99", "session_title": "Variety stream",
                             "created_at": "2026-11-19T10:00:00Z"}}

    def test_online_v2_shape_becomes_stream_entry(self):
        http = FakeHttp(json.dumps({"channel": self.online}).encode())
        feed = run(kick.fetch(http, f"https://kick.com/{KICK_SLUG}"))
        self.assertEqual(feed.title, "xQc")
        self.assertEqual(len(feed.items), 1)
        item = feed.items[0]
        self.assertEqual(item["guid"], "kick:99")
        self.assertEqual(item["title"], "Variety stream")
        self.assertEqual(item["url"], f"https://kick.com/{KICK_SLUG}")
        self.assertEqual(item["published"], TwitchInstant.timestamp())
        self.assertTrue(item["is_stream"])

    def test_unwrapped_v1_shape_is_rejected(self):
        http = FakeHttp(json.dumps(self.online).encode())
        with self.assertRaisesRegex(HandlerError, "kick channel not found"):
            run(kick.fetch(http, f"https://kick.com/{KICK_SLUG}"))

    def test_offline_channel_returns_empty_feed(self):
        body = json.dumps({"channel": {**self.online, "livestream": None}}).encode()
        feed = run(kick.fetch(FakeHttp(body), f"https://kick.com/{KICK_SLUG}"))
        self.assertEqual(feed.title, "xQc")
        self.assertEqual(feed.items, [])

    def test_requests_carry_browser_user_agent(self):
        http = FakeHttp(json.dumps({"channel": self.online}).encode())
        run(kick.fetch(http, f"https://kick.com/{KICK_SLUG}"))
        url, headers = http.gets[0]
        self.assertEqual(url, f"https://kick.com/api/v2/channels/{KICK_SLUG}")
        self.assertTrue(headers["User-Agent"].startswith("Mozilla/5.0"))

    def test_missing_channel_and_transport_errors_raise(self):
        with self.assertRaises(HandlerError):
            run(kick.fetch(FakeHttp(raw=b'{"error":"not found"}', status=404),
                           f"https://kick.com/{KICK_SLUG}"))
        with self.assertRaises(HandlerError):
            run(kick.fetch(FakeHttp(error="timeout"), f"https://kick.com/{KICK_SLUG}"))
        with self.assertRaises(HandlerError):
            run(kick.fetch(FakeHttp(raw=b"not json"), f"https://kick.com/{KICK_SLUG}"))


class RutubeHandlerTests(unittest.TestCase):
    results = [
        {"id": "a785f9b6f1bc965b5861b801a31e7d5a", "title": "News video",
         "description": "Daily news", "publication_ts": "2026-11-19T20:55:13",
         "is_on_air": False, "author": {"name": "РЕН ТВ"}},
        {"id": "ffb4b936ae68dd741d6aee5ac5220101", "title": "Live broadcast",
         "publication_ts": "2026-11-19T21:00:00", "is_on_air": True,
         "author": {"name": "РЕН ТВ"}},
    ]

    def test_entries_become_items_and_live_marks_stream(self):
        http = FakeHttp(json.dumps({"results": self.results}).encode())
        feed = run(rutube.fetch(http, f"https://rutube.ru/channel/{RUTUBE_PERSON}/"))
        self.assertEqual(feed.title, "РЕН ТВ")
        self.assertEqual(len(feed.items), 2)
        first, live = feed.items
        self.assertEqual(first["guid"], f"rutube:{self.results[0]['id']}")
        self.assertEqual(first["url"], f"https://rutube.ru/video/{self.results[0]['id']}/")
        self.assertFalse(first["is_stream"])
        self.assertEqual(first["summary"], "Daily news")
        self.assertTrue(live["is_stream"])
        expected = datetime(2026, 11, 19, 20, 55, 13, tzinfo=timezone.utc).timestamp()
        self.assertEqual(first["published"], expected)

    def test_title_falls_back_to_person_id_without_author(self):
        http = FakeHttp(json.dumps({"results": [{"id": "abc", "title": "T"}]}).encode())
        feed = run(rutube.fetch(http, f"https://rutube.ru/channel/{RUTUBE_PERSON}/"))
        self.assertEqual(feed.title, tr("rutube_channel", id=RUTUBE_PERSON))
        self.assertEqual(feed.items[0]["published"], None)

    def test_malformed_responses_and_bad_url_raise(self):
        for body in (b'{"results": null}', b'{"other": 1}', b"not json"):
            with self.subTest(body=body):
                with self.assertRaises(HandlerError):
                    run(rutube.fetch(FakeHttp(raw=body), f"https://rutube.ru/channel/{RUTUBE_PERSON}/"))
        with self.assertRaises(HandlerError):
            run(rutube.fetch(FakeHttp(status=500), f"https://rutube.ru/channel/{RUTUBE_PERSON}/"))
        with self.assertRaises(HandlerError):
            run(rutube.fetch(FakeHttp(), "https://rutube.ru/video/abc/"))


TELEGRAM_PAGE = b"""<html><head><meta property="og:title" content="Koala channel"></head><body>
<div class="tgme_page_title"><span>Koala channel</span></div>
<div class="tgme_widget_message_wrap js-widget_message_wrap">
  <div class="tgme_widget_message" data-post="koala_channel/42">
    <div class="tgme_widget_message_date">
      <a href="https://t.me/koala_channel/42" class="tgme_widget_message_date_link">
        <time datetime="2026-11-20T10:30:00+00:00" class="time">10:30</time>
      </a>
    </div>
    <div class="tgme_widget_message_text js-message_text" dir="auto">First post<br>second line</div>
  </div>
</div>
<div class="tgme_widget_message_wrap js-widget_message_wrap">
  <div class="tgme_widget_message" data-post="koala_channel/43">
    <a href="/koala_channel/43" class="tgme_widget_message_date">
      <time datetime="2026-11-20T11:00:00Z"></time>
    </a>
    <div class="tgme_widget_message_text">Second &amp; <b>bold</b> post</div>
  </div>
</div>
</body></html>"""


class TelegramHandlerTests(unittest.TestCase):
    def test_public_channel_messages_become_feed_items(self):
        http = FakeHttp(raw=TELEGRAM_PAGE)
        feed = run(telegram.fetch(http, "https://t.me/koala_channel"))
        self.assertEqual(feed.title, "Koala channel")
        self.assertEqual([item["guid"] for item in feed.items],
                         ["telegram:koala_channel:42", "telegram:koala_channel:43"])
        first, second = feed.items
        self.assertEqual(first["url"], "https://t.me/koala_channel/42")
        self.assertEqual(first["title"], "First post")
        self.assertEqual(first["summary"], "First post\nsecond line")
        self.assertEqual(first["published"],
                         datetime(2026, 11, 20, 10, 30, tzinfo=timezone.utc).timestamp())
        self.assertEqual(second["url"], "https://t.me/koala_channel/43")
        self.assertEqual(second["summary"], "Second &amp; bold post")
        self.assertEqual(http.gets, [("https://t.me/s/koala_channel", None)])

    def test_unsafe_item_link_is_replaced_with_generated_channel_link(self):
        raw = TELEGRAM_PAGE.replace(b"https://t.me/koala_channel/42",
                                    b"javascript:alert(1)")
        feed = run(telegram.fetch(FakeHttp(raw=raw), "https://t.me/koala_channel"))
        self.assertTrue(all(item["url"].startswith("https://t.me/")
                            for item in feed.items))

    def test_preview_url_uses_the_same_endpoint(self):
        http = FakeHttp(raw=TELEGRAM_PAGE)
        run(telegram.fetch(http, "https://t.me/s/koala_channel"))
        self.assertEqual(http.gets, [("https://t.me/s/koala_channel", None)])

    def test_invalid_url_does_not_send_requests(self):
        http = FakeHttp(raw=TELEGRAM_PAGE)
        with self.assertRaises(HandlerError):
            run(telegram.fetch(http, "https://example.test/not-a-channel"))
        self.assertEqual(http.gets, [])

    def test_http_error_and_private_channel_raise(self):
        with self.assertRaises(HandlerError):
            run(telegram.fetch(FakeHttp(status=500), "https://t.me/koala_channel"))
        with self.assertRaises(HandlerError):
            run(telegram.fetch(FakeHttp(raw=b"<html><body>not found</body></html>"),
                               "https://t.me/koala_channel"))


class TimestampTests(unittest.TestCase):
    def test_naive_api_timestamp_is_utc(self):
        self.assertEqual(iso_timestamp("2026-11-20T10:30:00"),
                         datetime(2026, 11, 20, 10, 30, tzinfo=timezone.utc).timestamp())
        self.assertEqual(iso_timestamp("2026-11-20T10:30:00+03:00"),
                         datetime(2026, 11, 20, 7, 30, tzinfo=timezone.utc).timestamp())


class BlueskyHandlerTests(unittest.TestCase):
    def payload(self):
        return json.dumps({"feed": [{
            "post": {
                "uri": "at://did:plc:abc/app.bsky.feed.post/3k",
                "author": {"handle": "alice.test", "displayName": "Alice"},
                "record": {"text": "First line\nsecond & rest",
                           "createdAt": "2026-11-20T10:30:00.000Z"},
                "indexedAt": "2026-11-20T10:31:00.000Z",
            },
        }]}).encode()

    def test_profile_posts_become_feed_items(self):
        http = FakeHttp(body=self.payload())
        feed = run(bluesky.fetch(http, "https://bsky.app/profile/alice.test"))
        self.assertEqual(feed.title, "Alice")
        self.assertEqual(len(feed.items), 1)
        item = feed.items[0]
        self.assertEqual(item["guid"], "at://did:plc:abc/app.bsky.feed.post/3k")
        self.assertEqual(item["url"], "https://bsky.app/profile/alice.test/post/3k")
        self.assertEqual(item["title"], "First line")
        self.assertEqual(item["summary"], "First line\nsecond &amp; rest")
        self.assertEqual(item["author"], "alice.test")
        self.assertEqual(item["published"],
                         datetime(2026, 11, 20, 10, 30, tzinfo=timezone.utc).timestamp())
        self.assertEqual(http.gets, [
            ("https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"
             "?actor=alice.test&limit=40", {"Accept": "application/json"}),
        ])

    def test_custom_feed_uses_at_uri_and_empty_feed_is_valid(self):
        http = FakeHttp(body=json.dumps({"feed": []}).encode())
        feed = run(bluesky.fetch(
            http, "https://bsky.app/feed/did:plc:xyz/app.bsky.feed.generator/whats-hot"))
        self.assertEqual(feed.items, [])
        self.assertEqual(feed.title, "whats-hot")
        self.assertEqual(http.gets[0][0],
                         "https://public.api.bsky.app/xrpc/app.bsky.feed.getFeed"
                         "?feed=at%3A%2F%2Fdid%3Aplc%3Axyz%2Fapp.bsky.feed.generator%2Fwhats-hot"
                         "&limit=40")

    def test_invalid_url_does_not_send_requests(self):
        http = FakeHttp(body=self.payload())
        with self.assertRaises(HandlerError):
            run(bluesky.fetch(http, "https://example.test/profile/alice"))
        self.assertEqual(http.gets, [])

    def test_http_json_and_shape_errors_raise(self):
        url = "https://bsky.app/profile/alice.test"
        with self.assertRaises(HandlerError):
            run(bluesky.fetch(FakeHttp(status=500), url))
        with self.assertRaises(HandlerError):
            run(bluesky.fetch(FakeHttp(raw=b"not json"), url))
        with self.assertRaises(HandlerError):
            run(bluesky.fetch(FakeHttp(body=json.dumps({"error": "nope"}).encode()), url))


    def test_malformed_entries_are_skipped_and_timestamps_fall_back(self):
        entries = [
            None,
            {"post": {"uri": "at://x/y/1"}},  # no author
            {"post": {"uri": "at://x/y/2", "author": {"handle": "bob.test"},
                      "record": {}, "indexedAt": "2026-11-20T11:00:00Z"}},
            {"post": {"uri": "at://x/y/3", "author": {"handle": "carol.test"},
                      "record": {"text": "  \n  "}, "indexedAt": "bad"}},
        ]
        http = FakeHttp(body=json.dumps({"feed": entries}).encode())
        feed = run(bluesky.fetch(http, "https://bsky.app/profile/bob.test"))
        self.assertEqual(len(feed.items), 2)
        first, second = feed.items
        self.assertEqual(first["published"],
                         datetime(2026, 11, 20, 11, 0, tzinfo=timezone.utc).timestamp())
        self.assertEqual(first["title"], tr("bluesky_post", id="2"))
        self.assertIsNone(second["published"])
        self.assertEqual(second["title"], tr("bluesky_post", id="3"))

    def test_long_titles_and_summaries_are_capped(self):
        text = ("x" * 120 + "\n" + "y" * 2500)
        payload = {"feed": [{"post": {
            "uri": "at://did:plc:abc/app.bsky.feed.post/3k",
            "author": {"handle": "alice.test"},
            "record": {"text": text},
        }}]}
        feed = run(bluesky.fetch(FakeHttp(body=json.dumps(payload).encode()),
                                 "https://bsky.app/profile/alice.test"))
        item = feed.items[0]
        self.assertEqual(len(item["title"]), 91)
        self.assertTrue(item["title"].endswith("…"))
        self.assertEqual(len(item["summary"]), 2000)


if __name__ == "__main__":
    unittest.main()
