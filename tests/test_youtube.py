import unittest
from unittest.mock import patch

from app.parsers.youtube import (channel_page_url, extract_channel_avatar, is_youtube_feed,
                                 item_video_id, youtube_video_id)


VIDEO_ID = "dQw4w9WgXcQ"
CHANNEL_ID = "UC" + "aB0_-" * 4 + "Z9"
FEED_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}"


class YouTubeURLTests(unittest.TestCase):
    def test_existing_feed_selectors(self):
        for url in (
            FEED_URL,
            f"http://youtube.com:80/feeds/videos.xml?channel_id={CHANNEL_ID}",
            f"https://WWW.YouTube.COM:443/feeds/videos.xml?channel_id={CHANNEL_ID}",
            "https://youtube.com/feeds/videos.xml?playlist_id=PL_aB-09",
            "https://youtube.com/feeds/videos.xml?playlist_id=" + "a" * 128,
            "https://www.youtube.com/feeds/videos.xml?user=GoogleDevelopers",
            "https://youtube.com/feeds/videos.xml?user=legacy_user-1",
            "https://youtube.com/feeds/videos.xml?user=" + "a" * 128,
            FEED_URL + "&feature=share",
            FEED_URL.replace("channel_id", "%63hannel_id"),
        ):
            with self.subTest(url=url):
                self.assertTrue(is_youtube_feed(url))

    def test_feed_requires_exact_host_and_path(self):
        for url in (
            FEED_URL.replace("www.youtube.com", "youtube.com.evil.test"),
            FEED_URL.replace("www.youtube.com", "evil.youtube.com"),
            FEED_URL.replace("www.youtube.com", "m.youtube.com"),
            FEED_URL.replace("www.youtube.com", "music.youtube.com"),
            FEED_URL.replace("www.youtube.com", "youtube-nocookie.com"),
            FEED_URL.replace("www.youtube.com", "youtu.be"),
            FEED_URL.replace("www.youtube.com", "www.youtube.com."),
            FEED_URL.replace("www.youtube.com", "www%2eyoutube.com"),
            FEED_URL.replace("/feeds/videos.xml", "/feeds/videos.xml/"),
            FEED_URL.replace("/feeds/videos.xml", "/feeds/../feeds/videos.xml"),
            FEED_URL.replace("/feeds/videos.xml", "/feeds/%76ideos.xml"),
            FEED_URL.replace("/feeds/videos.xml", "/FEEDS/videos.xml"),
            f"https://www.youtube.com/channel/{CHANNEL_ID}",
            "https://www.youtube.com/@SomeChannel",
            "https://www.youtube.com/rss.xml?user=SomeChannel",
        ):
            with self.subTest(url=url):
                self.assertFalse(is_youtube_feed(url))

    def test_feed_rejects_missing_invalid_or_ambiguous_selectors(self):
        queries = (
            "", "feature=share", "channel_id=", "channel_id=UCshort",
            "channel_id=" + CHANNEL_ID + "a", "channel_id=" + CHANNEL_ID.lower(),
            "channel_id=" + CHANNEL_ID[:-1] + "%2F", "channel_id=" + CHANNEL_ID + "%0A",
            "playlist_id=", "playlist_id=" + "a" * 129, "playlist_id=PL%2Funsafe",
            "playlist_id=PL+unsafe", "user=", "user=" + "a" * 129,
            "user=%D0%BA%D0%BE%D1%82", "user=bad%3Cname%3E", "user=bad%00name",
            f"channel_id={CHANNEL_ID}&channel_id={CHANNEL_ID}",
            f"channel_id={CHANNEL_ID}&%63hannel_id={CHANNEL_ID}",
            f"channel_id={CHANNEL_ID}&channel_id=",
            f"channel_id={CHANNEL_ID}&playlist_id=PL_valid",
            f"channel_id={CHANNEL_ID}&user=", "playlist_id=PL_valid&user=Legacy",
            "user=Legacy&user=Legacy",
        )
        for query in queries:
            with self.subTest(query=query):
                self.assertFalse(is_youtube_feed("https://www.youtube.com/feeds/videos.xml?" + query))

    def test_channel_page_url_for_avatars(self):
        self.assertEqual(channel_page_url(FEED_URL), f"https://www.youtube.com/channel/{CHANNEL_ID}")
        self.assertEqual(channel_page_url(FEED_URL + "&feature=share"),
                         f"https://www.youtube.com/channel/{CHANNEL_ID}")
        for url in (None, 42, "", "https://example.test/feed",
                    "https://youtube.com/feeds/videos.xml?playlist_id=PL_aB-09",
                    "https://youtube.com/feeds/videos.xml?user=GoogleDevelopers",
                    FEED_URL.replace("channel_id", "channel_id=x") + f"&channel_id={CHANNEL_ID}"):
            with self.subTest(url=url):
                self.assertIsNone(channel_page_url(url))

    def test_extract_channel_avatar_from_og_image(self):
        avatar = "https://yt3.ggpht.com/abc/s88-c-k-c0x00ffffff-no-rj"
        for html in (
            f'<meta property="og:image" content="{avatar}">',
            f'<meta content="{avatar}" property="og:image">',
            f'<html><head><meta data-x="1" property="og:image" content="{avatar}" /></head></html>',
        ):
            with self.subTest(html=html):
                self.assertEqual(extract_channel_avatar(html), avatar)
        for html in (None, 42, "", '<meta property="og:image" content="https://example.test/a.png">',
                     '<meta property="og:title" content="Channel">'):
            with self.subTest(html=html):
                self.assertIsNone(extract_channel_avatar(html))

    def test_video_hosts_and_paths(self):
        urls = [f"https://{host}/watch?v={VIDEO_ID}" for host in (
            "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
        )]
        urls += [f"https://{host}/{path}/{VIDEO_ID}" for host in (
            "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
        ) for path in ("shorts", "live", "embed")]
        urls += [
            f"https://youtu.be/{VIDEO_ID}",
            f"https://youtube-nocookie.com/embed/{VIDEO_ID}",
            f"https://www.youtube-nocookie.com/embed/{VIDEO_ID}",
            f"http://youtube.com:80/watch?v={VIDEO_ID}",
            f"https://WWW.YOUTUBE.COM:443/watch?v={VIDEO_ID}",
            f"https://www.youtube.com/watch?feature=share&v={VIDEO_ID}&t=42#details",
            f"https://youtu.be/{VIDEO_ID}?si=harmless&t=10",
            "https://www.youtube.com/watch?v=aB0_-123xyz",
        ]
        for url in urls:
            with self.subTest(url=url):
                expected = "aB0_-123xyz" if "aB0_-123xyz" in url else VIDEO_ID
                self.assertEqual(youtube_video_id(url), expected)

    def test_video_rejects_unsupported_paths_hosts_and_ids(self):
        urls = (
            f"https://youtube.com.evil.test/watch?v={VIDEO_ID}",
            f"https://evil.youtube.com/watch?v={VIDEO_ID}",
            f"https://www.youtu.be/{VIDEO_ID}",
            f"https://youtu.be.evil.test/{VIDEO_ID}",
            f"https://m.youtube-nocookie.com/embed/{VIDEO_ID}",
            f"https://youtube-nocookie.com/watch?v={VIDEO_ID}",
            f"https://www.youtube-nocookie.com/shorts/{VIDEO_ID}",
            f"https://youtube-nocookie.com/live/{VIDEO_ID}",
            f"https://youtube.com/v/{VIDEO_ID}",
            f"https://youtube.com/watch/?v={VIDEO_ID}",
            f"https://youtube.com/Watch?v={VIDEO_ID}",
            f"https://youtube.com/?v={VIDEO_ID}",
            f"https://youtube.com/watch#v={VIDEO_ID}",
            f"https://youtu.be/{VIDEO_ID}/extra", f"https://youtu.be/{VIDEO_ID}/",
            f"https://youtube.com/embed/{VIDEO_ID}/extra",
            f"https://youtube.com/shorts/{VIDEO_ID}/", "https://youtu.be/",
            "https://youtube.com/watch", "https://youtube.com/watch?v=",
            "https://youtube.com/watch?v=short", f"https://youtube.com/watch?v={VIDEO_ID}a",
            "https://youtube.com/watch?v=dQw4w9WgXc%2F",
            f"https://youtube.com/watch?v={VIDEO_ID}%0A",
            "https://youtube.com/watch?v=dQw4w9WgXc+",
            "https://youtube.com/watch?v=dQw4w9WgXc%C3%A9",
            "https://youtube.com/shorts/dQw4w9WgXc%51",
            f"https://youtu.be/{VIDEO_ID[:5]}%2F{VIDEO_ID[6:]}",
            f"<iframe src='https://youtube.com/watch?v={VIDEO_ID}'></iframe>",
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertIsNone(youtube_video_id(url))

    def test_duplicate_video_params_are_always_rejected(self):
        for base in (
            "https://youtube.com/watch", f"https://youtube.com/shorts/{VIDEO_ID}",
            f"https://youtube.com/live/{VIDEO_ID}", f"https://youtube.com/embed/{VIDEO_ID}",
            f"https://youtube-nocookie.com/embed/{VIDEO_ID}", f"https://youtu.be/{VIDEO_ID}",
        ):
            for query in (f"v={VIDEO_ID}&v={VIDEO_ID}", f"v={VIDEO_ID}&v=",
                          f"v={VIDEO_ID}&%76={VIDEO_ID}"):
                with self.subTest(base=base, query=query):
                    self.assertIsNone(youtube_video_id(base + "?" + query))

    def test_both_helpers_reject_unsafe_urls_and_authorities(self):
        video_url = f"https://www.youtube.com/watch?v={VIDEO_ID}"
        for original in (FEED_URL, video_url):
            invalid = [
                original.replace("https://", scheme) for scheme in (
                    "http:", "//", "", "ftp://", "file://", "javascript://", "data://",
                )
            ]
            invalid += [original.replace("www.youtube.com", authority) for authority in (
                "user@www.youtube.com", "@www.youtube.com", ":@www.youtube.com",
                "user:password@www.youtube.com", "www.youtube.com@evil.test",
                "www.youtube.com:80", "www.youtube.com:0", "www.youtube.com:65536",
                "www.youtube.com:invalid", "www.youtube.com:", "www.youtube.com:0443",
                "www.youtube.com\\@evil.test", "[www.youtube.com]",
            )]
            for char in (" ", "\t", "\r", "\n", "\x00", "\x1f", "\x7f", "\x85", "\xa0"):
                invalid.extend((char + original, original + char,
                                original.replace("www.youtube.com", "www.you" + char + "tube.com")))
            for url in invalid:
                with self.subTest(url=url):
                    self.assertFalse(is_youtube_feed(url))
                    self.assertIsNone(youtube_video_id(url))

    def test_non_string_input_is_rejected(self):
        for value in (None, 42, b"https://youtube.com", {}, [], ""):
            with self.subTest(value=value):
                self.assertFalse(is_youtube_feed(value))
                self.assertIsNone(youtube_video_id(value))
                self.assertIsNone(item_video_id(value))

    def test_item_requires_youtube_source_kind_and_video_url(self):
        item = {"source_kind": "youtube",
                "url": f"https://www.youtube.com/watch?v={VIDEO_ID}"}
        self.assertEqual(item_video_id(item), VIDEO_ID)
        self.assertIsNone(item_video_id({key: value for key, value in item.items()
                                         if key != "source_kind"}))
        for changes in (
            {"source_kind": "rss"}, {"source_kind": "telegram"}, {"source_kind": "RSS"},
            {"source_kind": None}, {"url": "https://example.com/article"},
            {"url": f"https://youtube.com/watch?v={VIDEO_ID}&v={VIDEO_ID}"}, {"url": ""},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(item_video_id(dict(item, **changes)))
        with self.subTest(missing="url"):
            self.assertIsNone(item_video_id({"source_kind": "youtube"}))

    def test_item_never_extracts_video_from_summary_or_metadata(self):
        item = {"source_kind": "youtube", "url": "https://example.com/article",
                "summary": f'<iframe src="https://youtube.com/embed/{VIDEO_ID}"></iframe>',
                "full_text": f"https://youtu.be/{VIDEO_ID}", "yt_videoid": VIDEO_ID,
                "guid": f"yt:video:{VIDEO_ID}"}
        self.assertIsNone(item_video_id(item))
        item.pop("url")
        self.assertIsNone(item_video_id(item))

    def test_helpers_do_not_fetch_resources(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network access")) as urlopen:
            self.assertTrue(is_youtube_feed(FEED_URL))
            self.assertEqual(youtube_video_id(f"https://youtu.be/{VIDEO_ID}"), VIDEO_ID)
            self.assertEqual(item_video_id({"source_kind": "youtube",
                                           "url": f"https://youtube.com/live/{VIDEO_ID}"}), VIDEO_ID)
        urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
