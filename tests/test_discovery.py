import asyncio
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.parsers.discovery import MAX_CANDIDATES, discover, _link_candidates
from app.parsers.platforms import Candidate
from app.services.http_client import FetchResult


PAGE_URL = "https://example.test/page"
FEED_URL = "https://example.test/feed"

FEED_BODY = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>Example feed</title>'
             b'<item><guid>one</guid><title>One</title></item></channel></rss>')

def page_html(*tags):
    head = b"".join(tag if isinstance(tag, bytes) else tag.encode() for tag in tags)
    return b"<html><head>" + head + b"</head><body>page</body></html>"


def link_tag(index, absolute=False):
    href = f"https://cdn.example.test/feed{index}.atom" if absolute else f"/feed{index}.atom"
    return (f'<link rel="alternate" type="application/atom+xml" href="{href}" '
            f'title="Feed {index}">').encode()


def link_urls(index):
    return f"https://example.test/feed{index}.atom"


class FakeHttp:
    """Deterministic offline responses keyed by URL prefix."""

    def __init__(self, responses=None):
        self.responses = responses or {}
        self.requests = []

    async def fetch(self, url, **kwargs):
        self.requests.append(url)
        body, content_type = self.responses.get(url, (b"", "text/html"))
        return FetchResult(url=url, status=200 if url in self.responses else 404,
                           body=body, headers={"content-type": content_type})


def run_discovery(http, url):
    return asyncio.run(discover(http, url))


class DiscoveryTests(unittest.TestCase):
    def test_feed_without_entries_is_still_a_candidate(self):
        body = (b'<?xml version="1.0"?><rss version="2.0"><channel>'
                b'<title>Empty feed</title></channel></rss>')
        http = FakeHttp({FEED_URL: (body, "application/rss+xml")})
        self.assertEqual(run_discovery(http, FEED_URL),
                         [Candidate("rss", FEED_URL, "Empty feed", (), True)])

    def test_unknown_page_is_fetched_like_any_other_url(self):
        http = FakeHttp()
        self.assertEqual(run_discovery(http, "https://unknown.test/page"), [])
        self.assertEqual(http.requests, ["https://unknown.test/page"])

    def test_telegram_channel_converts_without_network(self):
        http = FakeHttp()
        self.assertEqual(run_discovery(http, "https://t.me/koala_channel"),
                         [Candidate("telegram", "https://t.me/s/koala_channel")])
        self.assertEqual(http.requests, [])

    def test_mastodon_profile_is_converted_and_previewed(self):
        profile = "https://mastodon.social/@Gargron"
        feed = "https://mastodon.social/@Gargron.rss"
        http = FakeHttp({feed: (FEED_BODY, "application/rss+xml")})
        self.assertEqual(run_discovery(http, profile),
                         [Candidate("mastodon", feed, "Example feed", ("One",))])
        self.assertEqual(http.requests, [feed])

    def test_bluesky_profile_needs_no_preview_request(self):
        http = FakeHttp()
        url = "https://bsky.app/profile/alice.test"
        self.assertEqual(run_discovery(http, url), [Candidate("bluesky", url)])
        self.assertEqual(http.requests, [])

    def test_page_is_feed_returns_single_candidate_with_title(self):
        http = FakeHttp({PAGE_URL: (FEED_BODY, "application/rss+xml")})
        self.assertEqual(run_discovery(http, PAGE_URL),
                         [Candidate("rss", PAGE_URL, "Example feed", ("One",))])

    def test_html_links_are_extracted_relative_urls_resolved(self):
        http = FakeHttp({PAGE_URL: (page_html(link_tag(1)), "text/html"),
                         link_urls(1): (FEED_BODY, "application/atom+xml")})
        self.assertEqual(run_discovery(http, PAGE_URL),
                         [Candidate("rss", link_urls(1), "Example feed", ("One",))])

    def test_absolute_link_hrefs_and_titles_are_kept(self):
        html = page_html(link_tag(3, absolute=True))
        http = FakeHttp({PAGE_URL: (html, "text/html"),
                         "https://cdn.example.test/feed3.atom": (FEED_BODY, "application/atom+xml")})
        self.assertEqual(run_discovery(http, PAGE_URL),
                         [Candidate("rss", "https://cdn.example.test/feed3.atom", "Example feed", ("One",))])

    def test_preview_drops_unparsable_candidates_and_fills_titles(self):
        links = b"".join(link_tag(index) for index in range(3))
        good = FEED_BODY
        http = FakeHttp({PAGE_URL: (page_html(links), "text/html"),
                         link_urls(0): (good, "application/atom+xml"),
                         link_urls(1): (b"<html>not a feed</html>", "text/html"),
                         # link 2 is never fetchable (404 from the fake)
                         })
        self.assertEqual(run_discovery(http, PAGE_URL),
                         [Candidate("rss", link_urls(0), "Example feed", ("One",))])

    def test_every_link_candidate_is_previewed(self):
        links = b"".join(link_tag(index) for index in range(MAX_CANDIDATES))
        http = FakeHttp({PAGE_URL: (page_html(links), "text/html")})
        for index in range(MAX_CANDIDATES):
            http.responses[link_urls(index)] = (FEED_BODY, "application/atom+xml")
        candidates = run_discovery(http, PAGE_URL)
        self.assertEqual(len(candidates), MAX_CANDIDATES)
        self.assertEqual(http.requests,
                         [PAGE_URL] + [link_urls(index) for index in range(MAX_CANDIDATES)])
        self.assertTrue(all(candidate.title == "Example feed" for candidate in candidates))

    def test_duplicate_links_are_deduplicated_and_capped(self):
        links = (b"".join(link_tag(1) for _ in range(3))
                 + b"".join(link_tag(index) for index in range(3, MAX_CANDIDATES + 5)))
        http = FakeHttp({PAGE_URL: (page_html(links), "text/html")})
        candidates = run_discovery(http, PAGE_URL)
        urls = [candidate.url for candidate in candidates]
        self.assertEqual(len(urls), len(set(urls)))
        self.assertLessEqual(len(urls), MAX_CANDIDATES)
        expected = {link_urls(index) for index in range(1, MAX_CANDIDATES + 5)}
        self.assertTrue(all(url in expected for url in urls))

    def test_unreachable_page_returns_no_candidates(self):
        http = FakeHttp()
        self.assertEqual(run_discovery(http, PAGE_URL), [])
        self.assertEqual(http.requests, [PAGE_URL])

    def test_youtube_handle_resolves_to_channel_feed_with_one_fetch(self):
        handle_url = "https://www.youtube.com/@koala"
        channel_feed = f"https://www.youtube.com/feeds/videos.xml?channel_id=UC{'a' * 22}"
        youtube_atom = (b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">'
                        b'<title>Koala channel</title>'
                        b'<entry><id>yt:video:M7lc1UVf-VE</id><title>Live</title></entry></feed>')
        http = FakeHttp({handle_url: (b'<script>{"channelId":"UC' + b'a' * 22 + b'"}</script>',
                                      "text/html"),
                         channel_feed: (youtube_atom, "application/atom+xml")})
        self.assertEqual(run_discovery(http, handle_url),
                         [Candidate("youtube", channel_feed, "Koala channel", ("Live",))])
        self.assertEqual(http.requests, [handle_url, channel_feed])

    def test_link_extraction_ignores_non_feed_and_broken_html(self):
        self.assertEqual(_link_candidates(b"<html><body>broken", PAGE_URL), [])
        html = (b'<html><head><link rel="stylesheet" href="/style.css">'
                b'<link rel="alternate" href="/no-type"></head><body></body></html>')
        self.assertEqual(_link_candidates(html, PAGE_URL), [])


if __name__ == "__main__":
    unittest.main()
