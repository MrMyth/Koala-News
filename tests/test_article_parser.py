import unittest
from unittest.mock import patch

from lxml import etree, html
from readability import Document

from app.parsers import article
from app.parsers.article import ArticleParseError, MAX_ARTICLE_BYTES, extract_article


FINAL_URL = "https://news.example/redirected/section/story.html"
FIRST = (
    "Researchers visited the coastal town to investigate its changing shoreline. "
    "Their report describes careful measurements, interviews with residents, and "
    "the practical steps that local officials will consider over the coming year."
)
SECOND = (
    "The team published its findings on Monday, explaining how the evidence was "
    "collected and why the results matter. Residents will discuss the proposals "
    "at an open meeting next week, before any final decisions are made."
)
RUSSIAN = (
    "Учёные опубликовали подробный отчёт о состоянии городского парка. "
    "Исследователи изучили деревья, поговорили с жителями и предложили новые "
    "меры защиты природы. Обсуждение результатов состоится на открытой встрече "
    "в следующую пятницу, после чего город определит дальнейшие действия."
)


def page(content=None, head="", title="Coastal research report"):
    if content is None:
        content = f'<article class="article-body"><p>{FIRST}</p><p>{SECOND}</p></article>'
    return f"<html><head><title>{title}</title>{head}</head><body>{content}</body></html>"


def parsed(clean):
    return html.document_fromstring(clean)


class ArticleParserTests(unittest.TestCase):
    def test_api_and_readability_selection(self):
        self.assertTrue(issubclass(ArticleParseError, ValueError))
        self.assertEqual(MAX_ARTICLE_BYTES, 1024 * 1024)
        with patch.object(article, "Document", wraps=Document) as document:
            clean = extract_article(page().encode(), FINAL_URL, "text/html")
        self.assertIsInstance(clean, str)
        self.assertIn(FIRST, clean)
        self.assertIn(SECOND, clean)
        self.assertEqual(document.call_args.kwargs["url"], FINAL_URL)
        self.assertIsNotNone(document.call_args.kwargs["negative_keywords"])

    def test_xhtml_with_xml_encoding_declaration_is_supported(self):
        # lxml raises ValueError for str input containing an XML declaration.
        body = ('<?xml version="1.0" encoding="UTF-8"?>\n' + page()).encode("utf-8")
        clean = extract_article(body, FINAL_URL, "application/xhtml+xml")
        self.assertIn(FIRST, clean)
        self.assertIn(SECOND, clean)

    def test_navigation_comments_ads_and_active_elements_are_removed(self):
        clutter = "CLUTTER_MARKER " + FIRST + SECOND
        content = f'''
        <header><p>{clutter}</p></header>
        <nav><a href="/menu">{clutter}</a></nav>
        <main><article class="article-body">
          <h1>Coastal research report</h1><p>{FIRST}</p>
          <div id="comments"><p>{clutter}</p></div>
          <div class="advertisement"><p>{clutter}</p></div>
          <div class="ad-banner"><p>{clutter}</p></div>
          <div class="sidebar"><p>{clutter}</p></div>
          <div role="navigation"><p>{clutter}</p></div>
          <div hidden><p>{clutter}</p></div>
          <div aria-hidden="true"><p>{clutter}</p></div>
          <!-- CLUTTER_MARKER -->
          <script>CLUTTER_MARKER()</script><style>.CLUTTER_MARKER {{color:red}}</style>
          <noscript><p>{clutter}</p></noscript>
          <form><p>{clutter}</p><input value="CLUTTER_MARKER"></form>
          <iframe src="https://evil.example/frame">CLUTTER_MARKER</iframe>
          <object data="file:///secret">CLUTTER_MARKER</object>
          <embed src="file:///secret"></embed><p>{SECOND}</p>
        </article></main>
        <aside><p>{clutter}</p></aside><footer><p>{clutter}</p></footer>'''
        clean = extract_article(page(content).encode(), FINAL_URL)
        self.assertIn(FIRST, clean)
        self.assertIn(SECOND, clean)
        self.assertNotIn("CLUTTER_MARKER", clean)
        self.assertNotIn("<!--", clean)
        for tag in ("script", "style", "nav", "aside", "footer", "header", "form",
                    "input", "iframe", "object", "embed", "noscript"):
            self.assertEqual(parsed(clean).xpath(f".//{tag}"), [], tag)

    def test_clutter_words_in_innocent_prose_are_not_stripped(self):
        text = (
            "The report discusses advertisements, comments, sidebar design, login "
            "systems and paywalls as subjects of legitimate research. It does not "
            "ask the reader to log in, and these ordinary words belong to the article."
        )
        clean = extract_article(page(f"<article><p>{text}</p><p>{SECOND}</p></article>").encode(), FINAL_URL)
        self.assertIn(text, clean)

    def test_russian_utf8_with_and_without_http_charset(self):
        body = page(f"<article><p>{RUSSIAN}</p></article>").encode("utf-8")
        for content_type in ("", "text/html", 'Text/HTML; Charset="UTF-8"'):
            with self.subTest(content_type=content_type):
                self.assertIn(RUSSIAN, extract_article(body, FINAL_URL, content_type))

    def test_windows1251_http_charset_overrides_meta(self):
        body = page(f"<article><p>{RUSSIAN}</p></article>", '<meta charset="utf-8">').encode("cp1251")
        clean = extract_article(body, FINAL_URL, 'text/html; charset="windows-1251"')
        self.assertIn(RUSSIAN, clean)

    def test_windows1251_meta_charset_and_http_equiv(self):
        for head in ('<meta charset="windows-1251">',
                     '<meta HTTP-EQUIV="Content-Type" content="text/html; charset=windows-1251">'):
            for content_type in ("", "text/html"):
                with self.subTest(head=head, content_type=content_type):
                    body = page(f"<article><p>{RUSSIAN}</p></article>", head).encode("cp1251")
                    self.assertIn(RUSSIAN, extract_article(body, FINAL_URL, content_type))

    def test_utf8_meta_and_http_charset_override_conflicting_meta(self):
        for content_type, head in (
            ("", '<meta charset="UTF-8">'),
            ("text/html; charset=utf-8", '<meta charset="windows-1251">'),
        ):
            with self.subTest(content_type=content_type):
                body = page(f"<article><p>{RUSSIAN}</p></article>", head).encode()
                self.assertIn(RUSSIAN, extract_article(body, FINAL_URL, content_type))

    def test_relative_urls_use_final_url_and_ignore_html_base(self):
        content = f'''<article><p>{FIRST}
        <a href="../details?x=1&amp;y=2">Details</a>
        <a href="/archive">Archive</a><a href="#results">Results</a>
        <a href="//cdn.example/source">Source</a></p>
        <p>{SECOND}<img src="images/coast.jpg" alt="Coast" width="640" height="480"></p>
        </article>'''
        for base in ("https://evil.example/stolen/", "file:///C:/private/"):
            with self.subTest(base=base):
                clean = extract_article(page(content, f'<base href="{base}">').encode(), FINAL_URL)
                root = parsed(clean)
                self.assertEqual(root.xpath(".//a/@href"), [
                    "https://news.example/redirected/details?x=1&y=2",
                    "https://news.example/archive", FINAL_URL + "#results",
                    "https://cdn.example/source",
                ])
                self.assertEqual(root.xpath(".//img/@src"), [
                    "https://news.example/redirected/section/images/coast.jpg",
                ])
                self.assertNotIn(base, clean)
                self.assertNotIn("<base", clean)

    def test_script_local_file_and_other_unsafe_attributes_are_stripped(self):
        unsafe_urls = (
            "javascript:alert(1)", "java&#x0A;script:alert(1)", "vbscript:evil()",
            "file:///C:/secret.txt", "data:text/html,evil", "ftp://example.com/a",
            "mailto:person@example.com", "qrc:/private", "http://[invalid",
        )
        links = "".join(f'<a href="{url}" onclick="evil()" style="color:red">Unsafe</a>'
                        for url in unsafe_urls)
        images = "".join(f'<img src="{url}" onerror="evil()" srcset="file:///private 2x">'
                         for url in unsafe_urls)
        content = f'''<article><p onclick="evil()" style="background:url(file:///private)"
        data-secret="private">{FIRST} {links}</p><p>{SECOND}{images}
        <a href="https://safe.example/a" title="Reference" target="_blank" download="secret">Safe</a>
        <img src="https://safe.example/image.jpg" alt="Coast" width="40" height="30"
        onload="evil()" style="color:red" srcdoc="bad"></p></article>'''
        clean = extract_article(page(content).encode(), FINAL_URL)
        root = parsed(clean)
        self.assertEqual(root.xpath(".//a/@href"), ["https://safe.example/a"])
        self.assertEqual(root.xpath(".//img/@src"), ["https://safe.example/image.jpg"])
        for node in root.iter():
            allowed = {"href", "title"} if node.tag == "a" else (
                {"src", "alt", "width", "height"} if node.tag == "img" else set()
            )
            self.assertTrue(set(node.attrib).issubset(allowed), node.attrib)
        for token in ("evil()", "file:", "javascript:", "vbscript:", "data:", "srcset", "srcdoc"):
            self.assertNotIn(token, clean)

    def test_external_dtd_and_resources_are_never_fetched(self):
        parser_factory = etree.HTMLParser
        resolutions = []

        class NoResources(etree.Resolver):
            def resolve(self, url, public_id, context):
                resolutions.append(url)
                raise AssertionError("An external resource was requested")

        def bounded_parser(*args, **kwargs):
            self.assertIs(kwargs.get("no_network"), True)
            self.assertIs(kwargs.get("recover"), True)
            self.assertIs(kwargs.get("huge_tree"), False)
            parser = parser_factory(*args, **kwargs)
            parser.resolvers.add(NoResources())
            return parser

        content = f'''<article><p>{FIRST}</p><p>{SECOND}
        <img src="https://resources.example/image.jpg"></p></article>'''
        for dtd in ("https://resources.example/external.dtd", "file:///C:/private/external.dtd"):
            with self.subTest(dtd=dtd), patch.object(article.etree, "HTMLParser", side_effect=bounded_parser), \
                    patch("urllib.request.urlopen", side_effect=AssertionError("Network access")), \
                    patch("socket.socket", side_effect=AssertionError("Network access")):
                body = ('<!DOCTYPE html SYSTEM "' + dtd + '">' + page(
                    content, '<link rel="stylesheet" href="https://resources.example/style.css">'
                    '<script src="https://resources.example/script.js"></script>'
                )).encode()
                clean = extract_article(body, FINAL_URL)
                self.assertIn(FIRST, clean)
                self.assertNotIn("DOCTYPE", clean)
                self.assertNotIn("external.dtd", clean)
                self.assertIn("https://resources.example/image.jpg", clean)
        self.assertEqual(resolutions, [])

    def test_external_entities_do_not_expand(self):
        body = ('<!DOCTYPE html [<!ENTITY secret SYSTEM "file:///C:/private/passwords">]>'
                + page(f"<article><p>{FIRST} &secret;</p><p>{SECOND}</p></article>")).encode()
        try:
            clean = extract_article(body, FINAL_URL)
        except ArticleParseError:
            return
        self.assertIn(FIRST, clean)
        self.assertNotIn("file:///", clean)
        self.assertNotIn("<!ENTITY", clean)

    def test_recoverable_html_and_fragments(self):
        for body in (f"<html><body><article><p>{FIRST}<p>{SECOND}",
                     f"<article><p>{FIRST}</p><p>{SECOND}</p></article>"):
            with self.subTest(body=body):
                clean = extract_article(body.encode(), FINAL_URL)
                self.assertIn(FIRST, clean)
                self.assertIn(SECOND, clean)

    def test_minimum_useful_prose(self):
        for length, succeeds in ((79, False), (80, True)):
            text = (FIRST[:length - 1] + ".")
            with self.subTest(length=length):
                body = page(f"<article><p>{text}</p></article>").encode()
                if succeeds:
                    self.assertIn(text, extract_article(body, FINAL_URL))
                else:
                    with self.assertRaises(ArticleParseError):
                        extract_article(body, FINAL_URL)
        with self.assertRaises(ArticleParseError):
            extract_article(page(f"<article><h1>{FIRST}</h1></article>").encode(), FINAL_URL)

    def test_empty_malformed_non_html_and_missing_body(self):
        bodies = (
            b"", b"   ", b"<", b"<html", b"\x00\x01\xffgarbage", b"<html></html>",
            b"<html><head><title>Only a title</title></head></html>",
            FIRST.encode(), ('{"text": "' + FIRST + '"}').encode(),
            f"<rss><channel><p>{FIRST}</p></channel></rss>".encode(),
            f"<svg><text>{FIRST}</text></svg>".encode(),
            page("<script>" + FIRST + "</script>").encode(),
            page("<article><p>Too short.</p></article>").encode(),
            page(f"<article><p>{FIRST}\x00</p></article>").encode(),
        )
        for body in bodies:
            with self.subTest(body=body[:80]), self.assertRaises(ArticleParseError):
                extract_article(body, FINAL_URL)
        for body in (None, "not bytes", bytearray(b"<p>text</p>")):
            with self.subTest(body=body), self.assertRaises(ArticleParseError):
                extract_article(body, FINAL_URL)

    def test_non_html_http_types_and_invalid_charsets(self):
        for content_type in ("text/plain", "application/json", "application/pdf",
                             "image/png", "text/html; charset=not-a-real-charset"):
            with self.subTest(content_type=content_type), self.assertRaises(ArticleParseError):
                extract_article(page().encode(), FINAL_URL, content_type)
        with self.assertRaises(ArticleParseError):
            extract_article(page().encode() + b"\xff", FINAL_URL, "text/html; charset=utf-8")
        self.assertIn(FIRST, extract_article(page().encode(), FINAL_URL, "application/xhtml+xml"))

    def test_nav_only_and_link_dense_paragraphs(self):
        links = "".join(f'<a href="/{i}">Section number {i} and further links</a>' for i in range(20))
        for content in (f"<nav>{links}</nav>", f"<ul><li>{links}</li></ul>",
                        f"<p>{links}</p>", f"<div class='sidebar'><p>{FIRST}</p></div>"):
            with self.subTest(content=content[:80]), self.assertRaises(ArticleParseError):
                extract_article(page(content).encode(), FINAL_URL)

    def test_access_gate_matching_is_case_insensitive_and_casefold_safe(self):
        content = ("Melden Sie sich an, um diesen Artikel zu lesen. "
                   + ("Weitere Textpassagen sind sichtbar. " * 4))
        with self.assertRaises(ArticleParseError):
            extract_article(page(content, title="Coastal report").encode(), FINAL_URL)

    def test_login_paywall_and_error_pages_are_not_articles(self):
        cases = (
            ("Sign in", f"<p>{FIRST}</p>"),
            ("Access denied", f"<p>{FIRST}</p>"),
            ("Coastal report", f"<h1>Page not found</h1><p>{FIRST}</p>"),
            ("Coastal report", "<p>Please sign in to continue reading this article. "
             "A subscription gives you access to all our stories and exclusive "
             "newsletters. Enter your account details to proceed.</p>"),
            ("Coastal report", "<p>Subscribe to read the full article and receive "
             "our daily newsletter with the latest updates. You can choose a monthly "
             "or annual plan and manage your account at any time.</p>"),
            ("Coastal report", f"<div class='paywall'><p>{FIRST}</p></div>"),
        )
        for title, content in cases:
            with self.subTest(title=title, content=content[:80]), self.assertRaises(ArticleParseError):
                extract_article(page(content, title=title).encode(), FINAL_URL)

    def test_oversize_is_rejected_before_parsing_and_exact_limit_is_allowed(self):
        with patch.object(article, "_parse") as parse:
            with self.assertRaises(ArticleParseError):
                extract_article(b"x" * (MAX_ARTICLE_BYTES + 1), FINAL_URL)
            parse.assert_not_called()
        body = page().encode()
        padding = MAX_ARTICLE_BYTES - len(body) - len(b"<!-- -->")
        body += b"<!--" + b" " * padding + b" -->"
        self.assertEqual(len(body), MAX_ARTICLE_BYTES)
        self.assertIn(FIRST, extract_article(body, FINAL_URL))

    def test_excessive_tree_depth_is_rejected(self):
        body = ("<html><body>" + "<div>" * 300 + f"<p>{FIRST}</p>"
                + "</div>" * 300 + "</body></html>").encode()
        with self.assertRaises(ArticleParseError):
            extract_article(body, FINAL_URL)


if __name__ == "__main__":
    unittest.main()
