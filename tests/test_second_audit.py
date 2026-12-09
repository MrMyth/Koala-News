"""Regression tests for the findings of the second project-wide audit."""
import asyncio
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialogButtonBox, QMessageBox

from app.core.i18n import error_text
from app.core.single_instance import SingleInstance
from app.database.repo import guid_hash
from app.parsers.handlers import HandlerError, twitch
from app.parsers.platforms import convert_url, detect_platform
from app.parsers.rss_parser import parse_feed
from app.services.matcher import match_favorite_words
from app.services.monitor import _ProbeResolver, NetMonitor
from app.utils.encoding import decode_body


def run(coro):
    return asyncio.run(coro)


class MatcherTests(unittest.TestCase):
    def test_words_cannot_span_separate_fields(self):
        words = [{"word": "hello world", "scope": "all", "case_sensitive": False,
                  "whole_word": True, "source_ids": []}]
        hit, matched = match_favorite_words("Hello", "world rocks", "", 1, words)
        self.assertFalse(hit)
        self.assertEqual(matched, [])
        hit, matched = match_favorite_words("Hello world", "", "", 1, words)
        self.assertTrue(hit)
        self.assertEqual(matched, ["hello world"])


class GuidTests(unittest.TestCase):
    def test_fallback_includes_summary_and_author(self):
        first = guid_hash(1, "", "", "Same title", 123.0, "Alpha", "Ann")
        second = guid_hash(1, "", "", "Same title", 123.0, "Beta", "Ann")
        third = guid_hash(1, "", "", "Same title", 123.0, "Alpha", "Bob")
        self.assertEqual(len({first, second, third}), 3)


class RssEncodingTests(unittest.TestCase):
    def test_header_charset_does_not_corrupt_utf8_body(self):
        body = '<rss version="2.0"><channel><title>Правда</title></channel></rss>'.encode("utf-8")
        feed = parse_feed(body, "https://example.test/feed",
                          "application/rss+xml; charset=iso-8859-1")
        self.assertEqual(feed.title, "Правда")

    def test_windows1251_body_without_xml_declaration(self):
        body = ('<rss version="2.0"><channel><title>Новости</title>'
                '<item><title>Статья</title><link>https://example.test/a</link>'
                '</item></channel></rss>').encode("cp1251")
        feed = parse_feed(body, "https://example.test/feed",
                          "application/rss+xml; charset=windows-1251")
        self.assertEqual(feed.title, "Новости")
        self.assertEqual(feed.items[0]["title"], "Статья")

    def test_html_entities_do_not_break_elementtree(self):
        body = ('<rss version="2.0"><channel><title>News&nbsp;Feed</title>'
                '</channel></rss>').encode("utf-8")
        self.assertEqual(parse_feed(body).title, "News\u00a0Feed")

    def test_article_uses_meta_charset_when_header_is_wrong(self):
        body = ('<html><head><meta charset="utf-8"></head><body><article>'
                '<p>Привет мир, это длинный текст статьи на русском языке.</p>'
                '</article></body></html>').encode("utf-8")
        decoded = decode_body(body, "text/html; charset=iso-8859-1", strict=True)
        self.assertIn("Привет мир", decoded)


class FakeTwitchHttp:
    def __init__(self, body):
        self.body = body

    async def post_json(self, url, payload, *, headers=None, **kwargs):
        return SimpleNamespace(body=self.body, error=None, status=200, ok=True)


class TwitchMalformedTests(unittest.TestCase):
    def test_wrong_json_types_are_handled(self):
        for body in (b'{"data": "oops"}', b'{"data": {"user": "x"}}'):
            with self.subTest(body=body):
                with self.assertRaises(HandlerError):
                    run(twitch.fetch(FakeTwitchHttp(body), "https://twitch.tv/shroud"))
        body = b'{"data": {"user": {"stream": {"id": "1", "game": "CS"}}}}'
        feed = run(twitch.fetch(FakeTwitchHttp(body), "https://twitch.tv/shroud"))
        self.assertEqual(feed.items[0]["summary"], "")


class PlatformRegressionTests(unittest.TestCase):
    def test_reddit_subdomain_is_not_mistaken_for_mastodon(self):
        self.assertEqual(detect_platform("https://np.reddit.com/r/all/.rss"), "reddit")

    def test_www_github_urls_are_converted(self):
        self.assertEqual(detect_platform("https://www.github.com/foo/bar/releases.atom"),
                         "github")
        candidates = convert_url("https://www.github.com/foo/bar")
        self.assertEqual([candidate.url for candidate in candidates],
                         ["https://github.com/foo/bar/releases.atom"])

    def test_empty_steam_appid_is_not_a_feed(self):
        url = "https://store.steampowered.com/feeds/news.xml/?appid="
        self.assertNotEqual(detect_platform(url), "steam")
        self.assertEqual(convert_url(url), [])

    def test_port_zero_is_rejected(self):
        body = ('<rss version="2.0"><channel><title>X</title><item><title>I</title>'
                '<link>http://example.test:0/post</link></item></channel></rss>').encode()
        feed = parse_feed(body)
        self.assertEqual(feed.items[0]["url"], "")


class I18nRegressionTests(unittest.TestCase):
    def test_raw_feed_errors_are_translated(self):
        with patch("app.core.i18n.SETTINGS.get", return_value="ru"):
            for error in ("Feed content is not well-formed XML", "Unsupported feed format",
                          "invalid API response"):
                with self.subTest(error=error):
                    self.assertNotEqual(error_text(error), f"Ошибка: {error}")
                    self.assertNotIn("Ошибка: ", error_text(error))

    def test_error_text_can_omit_prefix_inside_wrapping_template(self):
        with patch("app.core.i18n.SETTINGS.get", return_value="ru"):
            self.assertEqual(error_text("raw detail"), "Ошибка: raw detail")
            self.assertEqual(error_text("raw detail", prefixed=False), "raw detail")


class SingleInstanceRaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_failed_listen_rechecks_for_a_concurrent_owner(self):
        guard = SingleInstance(server_name="koala-audit-" + os.urandom(6).hex())
        with patch.object(guard, "_signal_running_instance", side_effect=[False, False, True]), \
                patch.object(guard._server, "listen", return_value=False), \
                patch.object(guard._server, "close") as close:
            self.assertFalse(guard.acquire())
        close.assert_called_once()


class MonitorLifecycleTests(unittest.TestCase):
    def test_resolver_lookup_after_close_never_schedules_a_callback(self):
        resolver = _ProbeResolver()
        loop = asyncio.new_event_loop()
        loop.close()
        resolver._loop = loop
        resolver._lookup(("example.test", 80, 2))  # must not raise

    def test_monitor_calls_after_loop_close_are_ignored(self):
        monitor = NetMonitor()
        loop = asyncio.new_event_loop()
        loop.close()
        monitor._loop = loop
        monitor.request_check()
        monitor.cancel()


class QtButtonLocalizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_standard_dialog_buttons_follow_selected_language(self):
        from app.ui.qt_localization import install_button_localizer
        with patch("app.ui.qt_localization.tr", side_effect=lambda key: f"[{key}]"):
            localizer = install_button_localizer(self.app)
            box = QMessageBox(QMessageBox.Icon.Question, "T", "Q",
                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            box.show()
            self.app.processEvents()
            self.assertEqual(box.button(QMessageBox.StandardButton.Yes).text(), "[btn_yes]")
            self.assertEqual(box.button(QMessageBox.StandardButton.No).text(), "[btn_no]")
            box.close()
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
            buttons.show()
            self.app.processEvents()
            self.assertEqual(buttons.button(QDialogButtonBox.StandardButton.Ok).text(),
                             "[btn_ok]")
            buttons.close()
            self.app.removeEventFilter(localizer)


class FilesystemSafetyTests(unittest.TestCase):
    def test_pycache_cleanup_skips_junctions(self):
        from app.core import paths as paths_module
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside"
            cache = outside / "__pycache__"
            cache.mkdir(parents=True)
            (cache / "keep.pyc").write_bytes(b"keep")
            (base / "link").mkdir()

            def fake_is_link(info):
                return stat.S_ISDIR(info.st_mode)

            with patch.object(paths_module, "BASE_DIR", base), \
                    patch.object(paths_module, "is_link", side_effect=fake_is_link):
                self.assertEqual(paths_module.cleanup_pycache(), 0)
            self.assertTrue((cache / "keep.pyc").exists())

    def test_cache_cleaner_skips_junctions(self):
        from app.services import cache_cleaner
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            linked = root / "linked"
            linked.mkdir()
            old = linked / "old.bin"
            old.write_bytes(b"x")
            os.utime(old, (0, 0))

            def fake_is_link(info):
                return stat.S_ISDIR(info.st_mode)

            with patch.object(cache_cleaner, "is_link", side_effect=fake_is_link):
                self.assertEqual(cache_cleaner.cleanup_browser_cache(root, 0), 0)
            self.assertTrue(old.exists())

    def test_opml_import_rejects_hardlinked_file(self):
        from app.parsers.opml import OpmlError
        from app.services.opml_worker import OpmlWorker
        worker = OpmlWorker("import", Path("fake.opml"))
        fake = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_nlink=2, st_size=10,
                               st_dev=1, st_ino=1, st_mtime_ns=1)
        with patch.object(Path, "lstat", return_value=fake):
            with self.assertRaises(OpmlError):
                worker._read_import()


if __name__ == "__main__":
    unittest.main()
