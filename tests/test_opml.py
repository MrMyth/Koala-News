import logging
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from lxml import etree
from PySide6.QtWidgets import QApplication

from app.core import logger, paths
from app.database import repo
from app.database.db import Database, DatabaseError
from app.parsers.opml import MAX_DEPTH, MAX_OPML_BYTES, OpmlError, build_opml, parse_opml
from app.services.opml_worker import OpmlWorker
from tests import insert_new_items


class OpmlParserTests(unittest.TestCase):
    def test_nested_groups_types_names_and_source_order(self):
        body = '''<opml version="1.0"><body>
          <outline text="Игры"><outline title="Новости">
            <outline title="Первый &amp; второй" text="unused" type="RSS"
                     xmlUrl=" https://example.test/feed?a=1&amp;b=2 "/>
            <outline text="Atom" type="atom" xmlUrl="https://example.test/atom"/>
          </outline></outline>
          <outline title=" " text="Fallback" xmlUrl="http://example.test/fallback"/>
          <outline xmlUrl="https://example.test/no-name"/>
        </body></opml>'''.encode()
        sources, skipped = parse_opml(body)
        self.assertEqual(skipped, 0)
        self.assertEqual([source["name"] for source in sources],
                         ["Первый & второй", "Atom", "Fallback", "https://example.test/no-name"])
        self.assertEqual([source["folder"] for source in sources],
                         ["Игры / Новости", "Игры / Новости", None, None])
        self.assertEqual(sources[0]["url"], "https://example.test/feed?a=1&b=2")

    def test_bad_feed_urls_and_types_are_skipped_without_fetching_links(self):
        urls = ["file:///secret", "javascript:alert(1)", "ftp://example.test/feed", "/relative",
                "https://user:secret@example.test/feed", "https://@example.test/feed",
                "https://example.test:0/feed", "https://example.test:65536/feed",
                "https://example.test:bad/feed", "https://example.test/a b", "https://", ""]
        root = etree.Element("opml")
        body = etree.SubElement(root, "body")
        for url in urls:
            etree.SubElement(body, "outline", xmlUrl=url)
        etree.SubElement(body, "outline", type="link", xmlUrl="https://example.test/not-rss")
        link = etree.SubElement(body, "outline", type="link", url="file:///secret", text="Group")
        etree.SubElement(link, "outline", xmlUrl="https://example.test/valid")
        sources, skipped = parse_opml(etree.tostring(root))
        self.assertEqual(skipped, len(urls) + 1)
        self.assertEqual(sources, [{"url": "https://example.test/valid",
                                   "name": "https://example.test/valid", "folder": "Group"}])

    def test_rejected_feed_name_does_not_become_folder(self):
        sources, skipped = parse_opml(b'''<opml><body><outline title="Folder">
          <outline title="Not a folder" xmlUrl="file:///secret">
            <outline xmlUrl="https://example.test/ok"/>
          </outline></outline></body></opml>''')
        self.assertEqual(skipped, 1)
        self.assertEqual(sources[0]["folder"], "Folder")

    def test_doctype_and_entities_are_rejected_in_utf8_and_utf16(self):
        documents = [
            '<!DOCTYPE opml SYSTEM "file:///secret"><opml><body/></opml>',
            '<!DOCTYPE opml [<!ENTITY secret SYSTEM "https://example.test/secret">]>'
            '<opml><body><outline text="&secret;"/></body></opml>',
            '<!DOCTYPE opml [<!ENTITY a "expanded">]><opml><body>&a;</body></opml>',
        ]
        for document in documents:
            for encoding in ("utf-8", "utf-16"):
                with self.subTest(document=document, encoding=encoding):
                    with self.assertRaises(OpmlError):
                        parse_opml(document.encode(encoding))

    def test_bad_structure_and_byte_limit(self):
        for document in (b"", b"<opml>", b"<rss><body/></rss>", b"<opml/>",
                         b"<opml><body/></opml><extra/>", b"x" * (MAX_OPML_BYTES + 1), "text"):
            with self.subTest(document=str(document)[:40]):
                with self.assertRaises(OpmlError):
                    parse_opml(document)
        self.assertEqual(parse_opml(b"<opml version='2.0'><head/><body/></opml>"), ([], 0))
        self.assertEqual(parse_opml("<opml><body/></opml>".encode("utf-16")), ([], 0))

    def test_outline_count_and_depth_are_bounded(self):
        document = b"<opml><body>" + b"<outline/>" * 4 + b"</body></opml>"
        with patch("app.parsers.opml.MAX_OUTLINES", 3):
            with self.assertRaises(OpmlError):
                parse_opml(document)
        for depth, valid in ((MAX_DEPTH, True), (MAX_DEPTH + 1, False)):
            document = (b"<opml><body>" + b"<outline>" * depth + b"</outline>" * depth
                        + b"</body></opml>")
            if valid:
                self.assertEqual(parse_opml(document), ([], 0))
            else:
                with self.assertRaises(OpmlError):
                    parse_opml(document)

    def test_export_roundtrip_preserves_unicode_escaping_and_flat_folders(self):
        sources = [{"url": "https://example.test/feed?a=1&b=2", "name": 'Коала <&> "новости"',
                    "folder": "Игры / Новости"},
                   {"url": "http://example.test/atom", "name": "Other", "folder": "Игры / Новости"},
                   {"url": "https://example.test/plain", "name": "Plain", "folder": None}]
        document = build_opml(sources)
        self.assertTrue(document.startswith(b"<?xml"))
        self.assertIn(b"&amp;", document)
        self.assertEqual(parse_opml(document), (sources, 0))
        self.assertEqual(parse_opml(build_opml([])), ([], 0))


class OpmlDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.database = Database(self.directory / "test.db")
        silent_logger = logging.Logger("opml_test")
        silent_logger.addHandler(logging.NullHandler())
        for patcher in (patch.object(paths, "DATA_DIR", self.directory),
                        patch.object(repo, "DB", self.database),
                        patch.object(logger, "_log", silent_logger),
                        patch("app.database.db.info")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.database.close)

    def test_transaction_preserves_existing_sources_articles_and_rules(self):
        folder_id = repo.add_folder("Original")
        source_id = repo.add_source("rss", "https://example.test/existing", "Original name", folder_id, 1)
        repo.update_source(source_id, enabled=0, hidden=1, etag='"old"', last_check=123)
        item = insert_new_items(source_id, [{"guid": "old", "title": "Old article"}])[0]
        repo.mark_items_read([item["id"]])
        original_source = repo.get_source(source_id)
        original_item = repo.get_item(item["id"])
        sources = [{"url": "https://example.test/existing", "name": "Changed", "folder": "Unused"},
                   {"url": "https://example.test/new", "name": "New", "folder": "Group"},
                   {"url": "https://example.test/new", "name": "Duplicate", "folder": "Unused"},
                   {"url": "https://example.test/other", "name": "Other", "folder": "Group"}]
        added, duplicates, source_ids = repo.import_opml_sources(sources)
        self.assertEqual((added, duplicates), (2, 2))
        self.assertEqual(len(source_ids), 2)
        self.assertEqual({repo.get_source(source_id)["url"] for source_id in source_ids},
                         {"https://example.test/new", "https://example.test/other"})
        self.assertEqual(repo.get_source(source_id), original_source)
        self.assertEqual(repo.get_item(item["id"]), original_item)
        self.assertEqual({folder["name"] for folder in repo.list_folders()}, {"Original", "Group"})
        self.database.close()
        self.assertEqual(repo.import_opml_sources(sources), (0, 4, []))
        self.assertEqual(len(repo.list_sources()), 3)
        self.assertEqual(repo.get_source(source_id), original_source)

    def test_import_rolls_back_sources_and_folders_on_database_error(self):
        repo.add_source("rss", "https://example.test/existing")
        self.database.write(lambda conn: conn.execute(
            "CREATE TRIGGER reject_import BEFORE INSERT ON sources "
            "WHEN NEW.url = 'https://example.test/fail' "
            "BEGIN SELECT RAISE(ABORT, 'test failure'); END"))
        sources = [{"url": "https://example.test/new", "name": "New", "folder": "New folder"},
                   {"url": "https://example.test/fail", "name": "Fail", "folder": "New folder"}]
        with self.assertRaises(DatabaseError):
            repo.import_opml_sources(sources)
        self.assertEqual(len(repo.list_sources()), 1)
        self.assertEqual(repo.list_folders(), [])
        self.database.close()
        self.assertEqual(len(repo.list_sources()), 1)

    def test_export_includes_hidden_disabled_rss_but_not_other_services(self):
        source_id = repo.add_source("rss", "https://example.test/rss", "RSS")
        repo.update_source(source_id, hidden=1, enabled=0)
        repo.add_source("twitch", "https://example.test/channel", "Channel")
        self.assertEqual([source["name"] for source in repo.sources_for_opml()], ["RSS"])

    def run_worker(self, mode, path):
        worker = OpmlWorker(mode, path)
        worker.start()
        self.assertTrue(worker.wait(5000))
        return worker

    def test_worker_import_and_export_are_local_and_off_main_thread(self):
        path = self.directory / "sources.opml"
        sources = [{"url": "https://example.test/feed", "name": "Коала", "folder": "News"}]
        path.write_bytes(build_opml(sources))
        thread_ids = []
        real_import = repo.import_opml_sources

        def importing(sources):
            thread_ids.append(threading.get_ident())
            return real_import(sources)

        with patch.object(repo, "import_opml_sources", side_effect=importing):
            worker = self.run_worker("import", path)
        self.assertIsNone(worker.error)
        self.assertEqual(worker.result, (1, 0, 0))
        self.assertEqual(worker.source_ids, [repo.list_sources()[0]["id"]])
        self.assertNotEqual(thread_ids, [threading.get_ident()])
        self.assertEqual(path.read_bytes(), build_opml(sources))
        target = self.directory / "export.xml"
        target.write_bytes(b"old export")
        worker = self.run_worker("export", target)
        self.assertIsNone(worker.error)
        self.assertEqual(worker.result, (1, 0, 0))
        self.assertEqual(parse_opml(target.read_bytes()), (sources, 0))
        self.assertEqual({p.name for p in self.directory.iterdir() if p.suffix == ".xml"}, {"export.xml"})

    def test_malformed_oversized_and_missing_import_never_change_database(self):
        path = self.directory / "bad.opml"
        for body in (b"<opml><body><outline xmlUrl='https://example.test/new'/>",
                     b"x" * (MAX_OPML_BYTES + 1)):
            path.write_bytes(body)
            worker = self.run_worker("import", path)
            self.assertEqual(worker.error, "opml_failed")
            self.assertIsNone(worker.result)
            self.assertEqual(repo.list_sources(), [])
            self.assertEqual(path.read_bytes(), body)
        worker = self.run_worker("import", self.directory / "missing.opml")
        self.assertEqual(worker.error, "opml_failed")
        self.assertEqual(repo.list_folders(), [])

    def test_export_failure_keeps_existing_file(self):
        path = self.directory / "export.opml"
        path.write_bytes(b"old content")
        with patch("app.services.opml_worker.QSaveFile.commit", return_value=False):
            worker = self.run_worker("export", path)
        self.assertEqual(worker.error, "opml_failed")
        self.assertEqual(path.read_bytes(), b"old content")
        self.assertEqual(list(self.directory.glob("*.opml")), [path])
        worker = self.run_worker("export", self.directory / "missing" / "export.opml")
        self.assertEqual(worker.error, "opml_failed")
        self.assertFalse((self.directory / "missing").exists())

    def test_export_rejects_other_extensions_without_touching_files(self):
        for extension in (".db", ".json", ".py", ".wav"):
            path = self.directory / ("protected" + extension)
            path.write_bytes(b"user data")
            worker = self.run_worker("export", path)
            self.assertEqual(worker.error, "opml_failed")
            self.assertEqual(path.read_bytes(), b"user data")

    def test_interruption_before_transaction_does_not_add_sources(self):
        path = self.directory / "sources.opml"
        path.write_bytes(build_opml([{"url": "https://example.test/feed", "name": "News", "folder": None}]))
        worker = OpmlWorker("import", path)
        original_parse = parse_opml

        def interrupting(body):
            result = original_parse(body)
            worker.requestInterruption()
            return result

        with patch("app.services.opml_worker.parse_opml", side_effect=interrupting):
            worker.start()
            self.assertTrue(worker.wait(5000))
        self.assertIsNone(worker.result)
        self.assertIsNone(worker.error)
        self.assertEqual(repo.list_sources(), [])

    def test_interruption_before_export_commit_keeps_existing_file(self):
        path = self.directory / "export.opml"
        path.write_bytes(b"old content")
        worker = OpmlWorker("export", path)
        checks = iter((False, False, True))
        with patch.object(worker, "isInterruptionRequested", side_effect=lambda: next(checks)):
            worker.run()
        self.assertIsNone(worker.result)
        self.assertIsNone(worker.error)
        self.assertEqual(path.read_bytes(), b"old content")


if __name__ == "__main__":
    unittest.main()
