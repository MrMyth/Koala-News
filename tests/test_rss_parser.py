import html
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from app.parsers.rss_parser import FeedParseError, ParsedFeed, parse_feed
from app.utils.sanitize import sanitize_html
from tests import youtube_atom


_YOUTUBE_VIDEO_ID = "dQw4w9WgXcQ"
_YOUTUBE_CHANNEL_ID = "UC" + "a" * 22
_YOUTUBE_FEED_URL = (
    "https://www.youtube.com/feeds/videos.xml?channel_id=" + _YOUTUBE_CHANNEL_ID
)
_YOUTUBE_THUMBNAIL = f"https://i.ytimg.com/vi/{_YOUTUBE_VIDEO_ID}/hqdefault.jpg"


class RSSParserTests(unittest.TestCase):
    def test_entry_limit_bounds_conversion_and_sanitization(self):
        entries = "".join(
            f'<item><guid>{index}</guid><title>Entry {index}</title>'
            f'<description><![CDATA[<p>Summary {index}</p>]]></description>'
            f'<content:encoded><![CDATA[<p>Full {index}</p>]]></content:encoded></item>'
            for index in range(5))
        body = ('<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
                f'<channel><title>Feed</title>{entries}</channel></rss>').encode("utf-8")
        with patch("app.parsers.rss_parser.MAX_FEED_ITEMS", 2), \
             patch("app.parsers.rss_parser.sanitize_html", wraps=sanitize_html) as sanitize:
            result = parse_feed(body)
        self.assertEqual([item["guid"] for item in result.items], ["0", "1"])
        self.assertEqual(sanitize.call_count, 4)

    def test_rss_full_content_and_metadata(self):
        body = '''<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
          <channel><title>Новости</title><item>
            <guid isPermaLink="false">opaque-42</guid>
            <link>../articles/one</link><title>Первый выпуск</title>
            <author>writer@example.com (Writer)</author>
            <pubDate>Wed, 01 May 2024 12:30:00 +0200</pubDate>
            <description><![CDATA[<p>Short announcement</p>]]></description>
            <content:encoded><![CDATA[<p onclick="bad()">Full text
              <a href="../details">details</a><script>bad()</script></p>]]></content:encoded>
          </item></channel>
        </rss>'''.encode("utf-8")
        result = parse_feed(body, "https://example.com/feeds/news.xml")
        self.assertIsInstance(result, ParsedFeed)
        self.assertEqual(result.title, "Новости")
        self.assertEqual(len(result.items), 1)
        item = result.items[0]
        self.assertEqual(set(item), {"guid", "url", "title", "author", "published", "summary",
                                     "full_text", "is_stream", "enclosure_url", "enclosure_type"})
        self.assertEqual(item["guid"], "opaque-42")
        self.assertEqual(item["url"], "https://example.com/articles/one")
        self.assertEqual(item["title"], "Первый выпуск")
        self.assertIn("writer@example.com", item["author"])
        self.assertIsInstance(item["published"], float)
        self.assertEqual(item["published"], datetime(2024, 5, 1, 10, 30, tzinfo=timezone.utc).timestamp())
        self.assertIn("Short announcement", item["summary"])
        self.assertNotIn("Full text", item["summary"])
        self.assertIn("Full text", item["full_text"])
        self.assertNotIn("Short announcement", item["full_text"])
        self.assertIn('href="https://example.com/details"', item["full_text"])
        self.assertNotIn("script", item["full_text"])
        self.assertNotIn("onclick", item["full_text"])
        self.assertFalse(item["is_stream"])

    def test_rss_announcement_when_no_full_content(self):
        body = b'''<rss version="2.0"><channel><title>Feed</title><item>
          <link>https://example.com/a</link>
          <description><![CDATA[<p>Announcement <b>bold</b><script>evil()</script></p>]]></description>
        </item></channel></rss>'''
        item = parse_feed(body).items[0]
        self.assertEqual(item["url"], "https://example.com/a")
        self.assertIn("Announcement <b>bold</b>", item["summary"])
        self.assertEqual(item["full_text"], "")
        self.assertNotIn("evil", item["summary"])
        self.assertEqual(item["guid"], "")
        self.assertEqual(item["author"], "")
        self.assertIsNone(item["published"])

    def test_rss_permalink_guid_and_opaque_guid(self):
        body = b'''<rss version="2.0"><channel>
          <item><guid>../story</guid></item>
          <item><guid isPermaLink="false">not-a-link</guid></item>
          <item><guid>file:///secret</guid></item>
        </channel></rss>'''
        items = parse_feed(body, "https://example.com/feeds/rss.xml").items
        self.assertEqual(items[0]["url"], "https://example.com/story")
        self.assertEqual(items[1]["guid"], "not-a-link")
        self.assertEqual(items[1]["url"], "")
        self.assertEqual(items[2]["url"], "")

    def test_atom_xhtml_and_xml_base(self):
        body = b'''<feed xmlns="http://www.w3.org/2005/Atom" xml:base="/section/">
          <title>Atom Feed</title><entry xml:base="2024/">
            <id>tag:example.com,2024:one</id><title>Entry</title>
            <link rel="self" href="entry.xml"/>
            <link rel="alternate" type="text/html" href="../story"/>
            <author><name>Alice</name></author>
            <published>2024-05-01T11:45:00+02:30</published>
            <updated>2024-05-02T00:00:00Z</updated>
            <summary type="html">&lt;p&gt;Teaser&lt;/p&gt;</summary>
            <content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">
              <p>Complete <a href="more">body</a><script>evil()</script></p>
            </div></content>
          </entry></feed>'''
        result = parse_feed(body, "https://example.com/feeds/atom.xml")
        self.assertEqual(result.title, "Atom Feed")
        item = result.items[0]
        self.assertEqual(item["guid"], "tag:example.com,2024:one")
        self.assertEqual(item["url"], "https://example.com/section/story")
        self.assertEqual(item["title"], "Entry")
        self.assertEqual(item["author"], "Alice")
        self.assertEqual(item["published"], datetime(2024, 5, 1, 9, 15, tzinfo=timezone.utc).timestamp())
        self.assertIn("Teaser", item["summary"])
        self.assertIn("Complete", item["full_text"])
        self.assertNotIn("Teaser", item["full_text"])
        self.assertIn('href="https://example.com/section/2024/more"', item["full_text"])
        self.assertNotIn("evil", item["full_text"])

    def test_atom_plain_text_content_is_escaped(self):
        body = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <id>urn:example:1</id><summary>Teaser</summary>
          <content type="text">Literal &lt;b&gt;tag&lt;/b&gt; &amp; text</content>
        </entry></feed>'''
        item = parse_feed(body).items[0]
        self.assertEqual(item["summary"], "Teaser")
        self.assertEqual(item["full_text"], "Literal &lt;b&gt;tag&lt;/b&gt; &amp; text")
        self.assertEqual(item["url"], "")

    def test_atom_plain_text_summary_is_escaped(self):
        body = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <id>urn:example:2</id><summary type="text">A &lt;tag&gt; &amp; B</summary>
        </entry></feed>'''
        self.assertEqual(parse_feed(body).items[0]["summary"], "A &lt;tag&gt; &amp; B")

    def test_atom_html_content_and_sanitization(self):
        body = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <id>urn:example:3</id><content type="html">
          &lt;p&gt;Article &lt;a href="javascript:alert(1)"&gt;unsafe&lt;/a&gt;
          &lt;img src="/image.png" onerror="bad()"&gt;&lt;/p&gt;
          </content></entry></feed>'''
        summary = parse_feed(body, "https://example.com/atom.xml").items[0]["summary"]
        self.assertIn("Article", summary)
        self.assertIn('src="https://example.com/image.png"', summary)
        self.assertNotIn("javascript:", summary)
        self.assertNotIn("onerror", summary)

    def test_updated_and_invalid_dates(self):
        body = b'''<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><id>urn:one</id><updated>2024-01-01T01:00:00+01:00</updated></entry>
          <entry><id>urn:two</id><published>not-a-date</published></entry>
          <entry><id>urn:three</id></entry>
          <entry><id>urn:four</id><published>bad</published><updated>2024-01-02T00:00:00Z</updated></entry>
          <entry><id>urn:five</id><published>1970-01-01T00:00:00Z</published></entry>
          <entry><id>urn:six</id><published>1960-01-01T00:00:00Z</published></entry>
        </feed>'''
        items = parse_feed(body).items
        self.assertEqual(items[0]["published"], datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp())
        self.assertIsNone(items[1]["published"])
        self.assertIsNone(items[2]["published"])
        self.assertEqual(items[3]["published"], datetime(2024, 1, 2, tzinfo=timezone.utc).timestamp())
        self.assertEqual(items[4]["published"], 0.0)
        self.assertEqual(items[5]["published"], datetime(1960, 1, 1, tzinfo=timezone.utc).timestamp())

    def test_non_http_article_links_are_rejected(self):
        body = b'''<rss version="2.0"><channel>
          <item><link>file:///tmp/private</link></item>
          <item><link>javascript:alert(1)</link></item>
          <item><link>ftp://example.com/article</link></item>
          <item><link>mailto:test@example.com</link></item>
          <item><link>//example.com/article</link></item>
          <item><link>/relative</link></item>
        </channel></rss>'''
        items = parse_feed(body, "https://base.example/feeds/rss.xml").items
        self.assertEqual([item["url"] for item in items], [
            "", "", "", "", "https://example.com/article", "https://base.example/relative",
        ])
        without_base = parse_feed(body).items
        self.assertEqual([item["url"] for item in without_base], ["", "", "", "", "", ""])

    def test_invalid_base_does_not_make_relative_links_acceptable(self):
        body = b'''<rss version="2.0"><channel>
          <item><link>article</link></item><item><link>https://example.com/absolute</link></item>
        </channel></rss>'''
        for base in ("file:///tmp/feed.xml", "javascript:alert(1)", "relative/feed.xml"):
            with self.subTest(base=base):
                items = parse_feed(body, base).items
                self.assertEqual(items[0]["url"], "")
                self.assertEqual(items[1]["url"], "https://example.com/absolute")

    def test_atom_selects_safe_alternate_not_self_or_enclosure(self):
        body = b'''<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><id>https://example.com/id</id><link rel="self" href="https://example.com/self"/>
            <link rel="enclosure" href="https://example.com/file.mp3"/></entry>
          <entry><id>urn:two</id><link rel="alternate" type="text/html" href="file:///tmp/a"/>
            <link rel="alternate" type="application/xml" href="https://example.com/data"/>
            <link rel="alternate" type="text/html" href="https://example.com/article"/></entry>
        </feed>'''
        items = parse_feed(body).items
        self.assertEqual(items[0]["url"], "")
        self.assertEqual(items[1]["url"], "https://example.com/article")

    def test_empty_valid_feeds(self):
        for body, title in (
            (b'<rss version="2.0"><channel><title>Empty RSS</title></channel></rss>', "Empty RSS"),
            (b'<feed xmlns="http://www.w3.org/2005/Atom"><title>Empty Atom</title></feed>', "Empty Atom"),
        ):
            with self.subTest(title=title):
                result = parse_feed(body)
                self.assertEqual(result.title, title)
                self.assertEqual(result.items, [])

    def test_invalid_and_unsupported_inputs(self):
        for body in (
            b"", b"  ", b"not a feed", b"https://example.com/feed.xml",
            b"<html><head><title>Error</title></head><body>503</body></html>",
            b'<html><rss version="2.0"><channel/></rss></html>',
            b'<rss version="2.0"><channel>', b'<rss version="2.0"/>',
            b'<rss version="0.91"><channel/></rss>',
            b'<feed><title>Not Atom</title></feed>',
            b'<feed xmlns="http://purl.org/atom/ns#"/>', b'<entry xmlns="http://www.w3.org/2005/Atom"/>',
            b'{"title": "JSON feed"}',
        ):
            with self.subTest(body=body):
                with self.assertRaises(FeedParseError):
                    parse_feed(body)
        with self.assertRaises(FeedParseError):
            parse_feed("not bytes")

    def test_xml_declared_encoding(self):
        xml = '''<?xml version="1.0" encoding="windows-1251"?>
        <rss version="2.0"><channel><title>Новости</title>
        <item><title>Статья</title></item></channel></rss>'''
        result = parse_feed(xml.encode("windows-1251"), "https://example.com/rss")
        self.assertEqual(result.title, "Новости")
        self.assertEqual(result.items[0]["title"], "Статья")

    def test_utf16_and_plain_text_title(self):
        xml = '''<?xml version="1.0" encoding="UTF-16"?>
        <feed xmlns="http://www.w3.org/2005/Atom"><title>Новости &lt;RSS&gt;</title>
          <entry><id>urn:one</id><title>Текст</title></entry>
        </feed>'''
        result = parse_feed(xml.encode("utf-16"))
        self.assertEqual(result.title, "Новости <RSS>")
        self.assertEqual(result.items[0]["title"], "Текст")

    def test_unsupported_content_falls_back_to_summary(self):
        body = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <id>urn:example:4</id><summary>Announcement</summary>
          <content type="image/png">aGVsbG8=</content>
        </entry></feed>'''
        self.assertEqual(parse_feed(body).items[0]["summary"], "Announcement")

    def test_does_not_fetch_external_resources(self):
        body = b'''<!DOCTYPE feed SYSTEM "https://example.com/external.dtd">
        <feed xmlns="http://www.w3.org/2005/Atom"><entry><id>urn:1</id>
          <content src="https://example.com/external.html" type="html"/>
          <summary type="html">&lt;p&gt;Fallback&lt;/p&gt;</summary>
        </entry></feed>'''
        with patch("feedparser.api.http.get", side_effect=AssertionError("network access")) as http_get, \
                patch("urllib.request.urlopen", side_effect=AssertionError("network access")) as urlopen:
            item = parse_feed(body, "https://example.com/feed.xml").items[0]
        self.assertIn("Fallback", item["summary"])
        http_get.assert_not_called()
        urlopen.assert_not_called()


class YouTubeRSSParserTests(unittest.TestCase):
    def test_actual_youtube_atom_metadata_description_and_thumbnail(self):
        description = "First line & second line\nLiteral <b>text</b>"
        result = parse_feed(youtube_atom({"description": description}), _YOUTUBE_FEED_URL)
        self.assertEqual(result.title, "Video channel")
        item = result.items[0]
        self.assertEqual(set(item), {"guid", "url", "title", "author", "published", "summary",
                                     "full_text", "is_stream", "enclosure_url", "enclosure_type"})
        self.assertEqual(item["guid"], "yt:video:" + _YOUTUBE_VIDEO_ID)
        self.assertEqual(item["url"], f"https://www.youtube.com/watch?v={_YOUTUBE_VIDEO_ID}")
        self.assertEqual(item["title"], "Video title")
        self.assertEqual(item["author"], "Channel author")
        self.assertEqual(item["published"], datetime(2024, 5, 1, 12, 30, tzinfo=timezone.utc).timestamp())
        self.assertIn(html.escape(description, quote=False), item["summary"])
        self.assertEqual(item["summary"].count("<img "), 1)
        self.assertIn(f'src="{_YOUTUBE_THUMBNAIL}"', item["summary"])
        self.assertEqual(item["full_text"], "")
        self.assertFalse(item["is_stream"])

    def test_description_markup_is_only_escaped_plain_text(self):
        description = ('<script>alert(1)</script><iframe src="https://evil.test/player"></iframe>'
                       '<img src="file:///secret" onerror="bad()"> & literal text')
        item = parse_feed(youtube_atom({"description": description}), _YOUTUBE_FEED_URL).items[0]
        self.assertIn(html.escape(description, quote=False), item["summary"])
        self.assertNotIn("<script", item["summary"])
        self.assertNotIn("<iframe", item["summary"])
        self.assertNotIn('<img src="file:', item["summary"])
        self.assertEqual(item["summary"].count("<img "), 1)
        self.assertNotIn("javascript:", item["summary"])

    def test_thumbnail_url_is_escaped_and_only_one_safe_thumbnail_is_used(self):
        thumbnail = _YOUTUBE_THUMBNAIL + '?first=1&second="quoted"'
        item = parse_feed(youtube_atom({"thumbnails": [thumbnail, _YOUTUBE_THUMBNAIL]}),
                          _YOUTUBE_FEED_URL).items[0]
        self.assertIn(f'src="{html.escape(thumbnail, quote=True)}"', item["summary"])
        self.assertEqual(item["summary"].count("<img "), 1)

    def test_unsafe_thumbnails_are_rejected(self):
        for thumbnail in (
            "", "javascript:alert(1)", "data:image/png;base64,AAAA", "file:///secret",
            "ftp://example.com/image.jpg", "/relative.jpg", "//example.com/image.jpg",
            "https://user:password@example.com/image.jpg", "https://@example.com/image.jpg",
            "https://:@example.com/image.jpg", "https://example.com:0/image.jpg",
            "https://example.com:65536/image.jpg", "https://example.com:bad/image.jpg",
            "https://[broken/image.jpg", " https://example.com/image.jpg",
            "https://example.com/image.jpg ", "https://example.com/white space.jpg",
            'https://example.com/image.jpg" onerror="bad()',
        ):
            with self.subTest(thumbnail=thumbnail):
                item = parse_feed(youtube_atom({"thumbnails": [thumbnail]}), _YOUTUBE_FEED_URL).items[0]
                self.assertEqual(item["summary"], "Video description")
                self.assertNotIn("<img", item["summary"])
        item = parse_feed(youtube_atom({"thumbnails": ["file:///secret", _YOUTUBE_THUMBNAIL]}),
                          _YOUTUBE_FEED_URL).items[0]
        self.assertIn(f'src="{_YOUTUBE_THUMBNAIL}"', item["summary"])

    def test_normal_summary_and_content_are_not_replaced_or_duplicated(self):
        normal = f'<p>Regular text<img src="{_YOUTUBE_THUMBNAIL}"></p>'
        for field in ("summary", "content"):
            with self.subTest(field=field):
                item = parse_feed(youtube_atom({field: normal, "description": "Unused media description"}),
                                  _YOUTUBE_FEED_URL).items[0]
                self.assertEqual(item[field if field == "summary" else "full_text"], normal)
                self.assertNotIn("<br><img", item["summary"])
                self.assertNotIn("<br><img", item["full_text"])
                self.assertLessEqual(item["summary"].count("<img "), 1)
                self.assertLessEqual(item["full_text"].count("<img "), 1)

    def test_empty_summary_allows_fallback_and_missing_media_is_safe(self):
        items = parse_feed(youtube_atom(
            {"summary": "", "description": "Fallback"},
            {"description": None, "thumbnails": []},
            {"description": None},
        ), _YOUTUBE_FEED_URL).items
        self.assertIn("Fallback", items[0]["summary"])
        self.assertIn("<img ", items[0]["summary"])
        self.assertEqual(items[1]["summary"], "")
        self.assertEqual(items[2]["summary"], f'<img src="{_YOUTUBE_THUMBNAIL}">')

    def test_media_fallback_is_scoped_to_recognized_feed_url(self):
        body = youtube_atom({"description": "Literal <b>media text</b>"})
        # Only YouTube feeds get the escaped media fallback and thumbnail.
        original = parse_feed(body, "https://example.com/atom.xml").items[0]
        self.assertNotIn("<img ", original["summary"])
        self.assertNotIn("&lt;b&gt;", original["summary"])
        for base in (
            "", "https://example.com/atom.xml", "https://youtube.com/@Channel",
            _YOUTUBE_FEED_URL.replace("www.youtube.com", "evil.youtube.com"),
            _YOUTUBE_FEED_URL.replace("www.youtube.com", "youtube.com.evil.test"),
            _YOUTUBE_FEED_URL.replace("www.youtube.com", "@www.youtube.com"),
            _YOUTUBE_FEED_URL.replace("www.youtube.com", "www.youtube.com:8443"),
            " " + _YOUTUBE_FEED_URL, _YOUTUBE_FEED_URL + "&user=Conflicting",
        ):
            with self.subTest(base=base):
                item = parse_feed(body, base).items[0]
                self.assertEqual(item["summary"], original["summary"])
                self.assertEqual(item["full_text"], original["full_text"])

    def test_validated_video_link_is_required_not_yt_id_or_media_player(self):
        for url in (
            "https://example.com/article", "javascript:alert(1)", "file:///secret",
            f"https://youtube.com.evil.test/watch?v={_YOUTUBE_VIDEO_ID}",
            f"https://@youtube.com/watch?v={_YOUTUBE_VIDEO_ID}",
            f"https://youtube.com:8443/watch?v={_YOUTUBE_VIDEO_ID}",
            f"https://youtube.com/watch?v={_YOUTUBE_VIDEO_ID}&v={_YOUTUBE_VIDEO_ID}",
            "https://youtube.com/watch?v=invalid", "",
        ):
            with self.subTest(url=url):
                body = youtube_atom({"url": url, "description": "Literal <b>media</b>",
                                      "player_url": f"https://youtu.be/{_YOUTUBE_VIDEO_ID}"})
                item = parse_feed(body, _YOUTUBE_FEED_URL).items[0]
                original = parse_feed(body, "https://example.com/atom.xml").items[0]
                self.assertEqual(item["summary"], original["summary"])
                self.assertNotIn("<img ", item["summary"])
                self.assertNotIn("&lt;b&gt;", item["summary"])
                self.assertFalse(item["is_stream"])

    def test_live_video_path_is_not_automatically_a_stream(self):
        item = parse_feed(youtube_atom({"url": f"https://youtube.com/live/{_YOUTUBE_VIDEO_ID}"}),
                          _YOUTUBE_FEED_URL).items[0]
        self.assertIn("Video description", item["summary"])
        self.assertIn("<img ", item["summary"])
        self.assertFalse(item["is_stream"])

    def test_audio_enclosures_are_extracted_with_safe_urls(self):
        body = b'''<?xml version="1.0"?><rss version="2.0"><channel>
          <title>Podcast</title><link>https://example.com/</link><description>Audio</description>
          <item><guid>one</guid><title>Episode</title>
          <link>https://example.com/episode</link>
          <enclosure url="https://cdn.example.com/episode.mp3" length="1234"
                    type="audio/mpeg"/>
          </item>
          <item><guid>two</guid><title>Unsafe</title>
          <enclosure url="file:///etc/passwd" type="audio/mpeg"/>
          </item>
        </channel></rss>'''
        items = parse_feed(body, "https://example.com/feed.xml").items
        self.assertEqual(items[0]["enclosure_url"], "https://cdn.example.com/episode.mp3")
        self.assertEqual(items[0]["enclosure_type"], "audio/mpeg")
        self.assertEqual(items[1]["enclosure_url"], "")
        self.assertEqual(items[1]["enclosure_type"], "")

    def test_atom_enclosure_link_is_extracted(self):
        body = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <id>urn:podcast:1</id><title>Episode</title>
          <link rel="enclosure" href="https://cdn.example.com/a.ogg" type="audio/ogg"/>
        </entry></feed>'''
        item = parse_feed(body, "https://example.com/atom.xml").items[0]
        self.assertEqual(item["enclosure_url"], "https://cdn.example.com/a.ogg")
        self.assertEqual(item["enclosure_type"], "audio/ogg")

    def test_youtube_media_does_not_fetch_resources(self):
        body = youtube_atom({"player_url": "https://evil.test/player"})
        with patch("feedparser.api.http.get", side_effect=AssertionError("network access")) as http_get, \
                patch("urllib.request.urlopen", side_effect=AssertionError("network access")) as urlopen:
            item = parse_feed(body, _YOUTUBE_FEED_URL).items[0]
        self.assertIn("<img ", item["summary"])
        self.assertNotIn("evil.test", item["summary"])
        self.assertNotIn("<iframe", item["summary"])
        http_get.assert_not_called()
        urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
