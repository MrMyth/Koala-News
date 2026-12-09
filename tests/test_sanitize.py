import unittest

from app.utils.sanitize import sanitize_html


class SanitizeTests(unittest.TestCase):
    def test_only_http_and_https_urls_are_kept(self):
        raw = ('<a href="https://example.test/article">safe</a>'
               '<img src="http://example.test/image.png">'
               '<a href="file:///C:/secret.txt">local</a>'
               '<img src="data:image/svg+xml,abc">'
               '<a href="java&#x0A;script:alert(1)">script</a>'
               '<img src="/relative.png">')
        clean = sanitize_html(raw)
        self.assertIn('href="https://example.test/article"', clean)
        self.assertIn('src="http://example.test/image.png"', clean)
        self.assertNotIn("file:", clean)
        self.assertNotIn("data:", clean)
        self.assertNotIn("script:", clean)
        self.assertNotIn("/relative.png", clean)

    def test_scripts_and_event_handlers_are_removed(self):
        clean = sanitize_html('<p onclick="alert(1)">Hello<script>bad()</script></p>')
        self.assertEqual(clean, "<p>Hello</p>")

    def test_void_tags_do_not_swallow_following_content(self):
        clean = sanitize_html('<p>before</p><input type=text><p>after</p>')
        self.assertEqual(clean, "<p>before</p><p>after</p>")

    def test_urls_with_embedded_credentials_are_removed(self):
        clean = sanitize_html('<a href="https://user:pass@example.test/x">link</a>')
        self.assertEqual(clean, "<a>link</a>")

    def test_invalid_ports_controls_and_schemes_are_removed(self):
        clean = sanitize_html(
            '<a href="http://example.test:0/x">port</a>'
            '<a href="http://example.test:65536/x">large</a>'
            '<a href="http://example.test/a\x7fb">del</a>'
            '<a href="https://example.test/ok">ok</a>')
        self.assertNotIn(":0", clean)
        self.assertNotIn("65536", clean)
        self.assertNotIn("\x7f", clean)
        self.assertIn('href="https://example.test/ok"', clean)


if __name__ == "__main__":
    unittest.main()
