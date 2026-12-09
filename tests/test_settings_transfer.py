import json
import logging
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QMessageBox
from app.core import paths

with tempfile.TemporaryDirectory() as initial_directory:
    with patch.object(paths, "CONFIG_PATH", Path(initial_directory) / "config.json"):
        from app.core.settings import (
            DEFAULTS, MAX_SETTINGS_BYTES, SETTINGS_FORMAT, SETTINGS_VERSION,
            Settings, SettingsTransferError, _MACHINE_KEYS, default_settings_values,
            read_settings_import,
        )
from app.core.article_columns import DEFAULT_ARTICLE_COLUMNS
from app.core.source_columns import DEFAULT_SOURCE_COLUMNS
from app.core.typography import FONT_ROLE_KEYS
from app.ui.settings import SettingsDialog

_log_handlers_patcher = patch.object(
    logging.getLogger("koala"), "handlers", [logging.NullHandler()])


def setUpModule():
    _log_handlers_patcher.start()


def tearDownModule():
    _log_handlers_patcher.stop()


class SettingsTransferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.config = self.directory / "config.json"
        self.export = self.directory / "export.json"
        self.backup = self.directory / "backups" / "before.json"
        for patcher in (patch.object(paths, "CONFIG_PATH", self.config),
                        patch.object(paths, "SETTINGS_DIR", self.directory),
                        patch.object(paths, "BACKUPS_DIR", self.backup.parent),
                        patch.object(paths, "SOUNDS_DIR", self.directory / "sounds"),
                        patch("app.ui.settings.SoundPlayer")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.config.write_text(json.dumps({"language": "ru", "check_interval_min": 23,
                                         "unknown": {"keep": True}, "browser": "local-browser.exe",
                                         "notify": {"other": "keep"}}), encoding="utf-8")
        self.settings = Settings()
        for patcher in (patch("app.ui.settings.SETTINGS", self.settings),
                        patch("app.core.i18n.SETTINGS", self.settings)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def incoming(self, values):
        self.export.write_text(json.dumps({"format": SETTINGS_FORMAT, "version": SETTINGS_VERSION,
                                           "settings": values}), encoding="utf-8")
        return self.export

    def dialog(self):
        dialog = SettingsDialog()
        self.addCleanup(dialog.close)
        return dialog

    def import_dialog(self, dialog, reply=QMessageBox.StandardButton.Yes):
        with patch("app.ui.settings.QFileDialog.getOpenFileName", return_value=(str(self.export), "")), \
                patch.object(QMessageBox, "question", return_value=reply):
            dialog.import_settings_button.click()

    def test_export_roundtrip_excludes_unknown_fields_and_paths_without_mutation(self):
        self.settings.set("notify.mode", "individual", autosave=False)
        self.settings.set("sounds.priority_volume", 39, autosave=False)
        self.settings.set("sounds.unknown", "not exported", autosave=False)
        before = deepcopy(self.settings._data)
        original = self.config.read_bytes()
        self.settings.export_to(self.export)
        document = json.loads(self.export.read_text(encoding="utf-8"))
        self.assertEqual(document["format"], SETTINGS_FORMAT)
        self.assertEqual(document["version"], SETTINGS_VERSION)
        for key in ("browser", "window_geometry", "autostart", "unknown"):
            self.assertNotIn(key, document["settings"])
        self.assertNotIn("unknown", document["settings"]["sounds"])
        self.assertNotIn("other", document["settings"]["notify"])
        values = read_settings_import(self.export)
        self.assertEqual(values["notify.mode"], "individual")
        self.assertEqual(values["sounds.priority_volume"], 39)
        self.assertEqual(values["sounds.new_records_volume"], 70)
        self.assertEqual(values["check_interval_min"], 23)
        self.assertEqual(self.settings._data, before)
        self.assertEqual(self.config.read_bytes(), original)

    def test_version_one_settings_remain_importable(self):
        self.export.write_text(json.dumps({
            "format": SETTINGS_FORMAT, "version": 1,
            "settings": {"language": "en", "notify": {"mode": "individual"}},
        }), encoding="utf-8")
        values = read_settings_import(self.export)
        self.assertEqual(values["language"], "en")
        self.assertEqual(values["notify.mode"], "individual")
        self.settings.set("notify.mode", "summary", autosave=False)
        dialog = self.dialog()
        dialog._preview_values(values, "import")
        self.assertEqual(dialog.values()["notify.mode"], "individual")

    def test_game_deal_provider_and_store_selection_survive_transfer(self):
        providers = ["cheapshark", "ubisoft"]
        stores = ["1", "99"]
        self.settings.set("game_deals_providers", providers, autosave=False)
        self.settings.set("game_deals_cheapshark_stores", stores, autosave=False)
        self.settings.export_to(self.export)
        exported = read_settings_import(self.export)
        self.assertEqual(exported["game_deals_providers"], providers)
        self.assertEqual(exported["game_deals_cheapshark_stores"], stores)

        self.incoming({"game_deals_providers": ["itch"],
                       "game_deals_cheapshark_stores": None})
        values = read_settings_import(self.export)
        self.assertTrue(self.settings.apply_changes(values, backup_path=self.backup))
        self.assertEqual(self.settings.get("game_deals_providers"), ["itch"])
        self.assertIsNone(self.settings.get("game_deals_cheapshark_stores"))
        dialog = self.dialog()
        self.assertEqual(dialog.values()["game_deals_providers"], ["itch"])
        self.assertIsNone(dialog.values()["game_deals_cheapshark_stores"])

        self.incoming({"game_deals_providers": [], "game_deals_cheapshark_stores": []})
        values = read_settings_import(self.export)
        self.assertTrue(self.settings.apply_changes(
            values, backup_path=self.backup.with_name("second.json")))
        self.assertEqual(self.settings.get("game_deals_providers"), [])
        self.assertEqual(self.settings.get("game_deals_cheapshark_stores"), [])
        dialog._preview_values(values, "import")
        self.assertEqual(dialog.values()["game_deals_providers"], [])
        self.assertEqual(dialog.values()["game_deals_cheapshark_stores"], [])

    def test_builtin_notification_defaults_do_not_override_saved_choices(self):
        self.assertFalse(DEFAULTS["notify"]["twitch_drops"])
        self.assertFalse(DEFAULTS["notify"]["game_deals"])
        defaults = default_settings_values()
        self.assertFalse(defaults["notify.twitch_drops"])
        self.assertFalse(defaults["notify.game_deals"])
        self.assertTrue(self.settings.apply_changes({
            "notify.twitch_drops": True, "notify.game_deals": True,
        }))
        reloaded = Settings()
        self.assertTrue(reloaded.get("notify.twitch_drops"))
        self.assertTrue(reloaded.get("notify.game_deals"))
        dialog = self.dialog()
        self.assertTrue(dialog.notify_twitch_drops_check.isChecked())
        self.assertTrue(dialog.notify_game_deals_check.isChecked())

    def test_game_deal_import_mode_survives_transfer_and_preview(self):
        self.assertEqual(DEFAULTS["game_deals_import_mode"], "recent")
        self.assertTrue(self.settings.apply_changes(
            {"game_deals_import_mode": "new"}, backup_path=self.backup))
        self.settings.export_to(self.export)
        self.assertEqual(read_settings_import(self.export)["game_deals_import_mode"], "new")

        self.incoming({"game_deals_import_mode": "recent"})
        values = read_settings_import(self.export)
        dialog = self.dialog()
        dialog._preview_values(values, "import")
        self.assertEqual(dialog.values()["game_deals_import_mode"], "recent")
        self.assertTrue(self.settings.apply_changes(values))
        self.assertEqual(self.settings.get("game_deals_import_mode"), "recent")

    def test_article_search_and_digest_settings_survive_transfer_and_preview(self):
        values = {
            "article_search_enabled": False,
            "daily_digest_enabled": False,
            "daily_digest_time": "22:15",
        }
        self.assertTrue(self.settings.apply_changes(values, backup_path=self.backup))
        self.settings.export_to(self.export)
        exported = read_settings_import(self.export)
        for key, expected in values.items():
            self.assertEqual(exported[key], expected)

        self.incoming({"article_search_enabled": True, "daily_digest_time": "07:05"})
        preview = read_settings_import(self.export)
        dialog = self.dialog()
        dialog._preview_values(preview, "import")
        self.assertTrue(dialog.values()["article_search_enabled"])
        self.assertFalse(dialog.values()["daily_digest_enabled"])
        self.assertEqual(dialog.values()["daily_digest_time"], "07:05")

    def test_import_save_creates_importable_backup_and_preserves_unrelated_fields(self):
        self.incoming({"language": "en", "check_interval_min": 12,
                       "article_columns": [True, False, True, False],
                       "sounds": {"net_restored_volume": 41}})
        source = self.export.read_bytes()
        values = read_settings_import(self.export)
        self.assertTrue(self.settings.apply_changes(values, backup_path=self.backup))
        self.assertEqual(self.settings.get("language"), "en")
        self.assertEqual(self.settings.get("article_columns"), [True, False, True, False])
        self.assertEqual(self.settings.get("sounds.net_restored_volume"), 41)
        self.assertNotIn("unknown", self.settings._data)
        self.assertNotIn("other", self.settings._data["notify"])
        self.assertEqual(self.settings.get("browser"), "local-browser.exe")
        previous = read_settings_import(self.backup)
        self.assertEqual(previous["language"], "ru")
        self.assertEqual(previous["check_interval_min"], 23)
        self.assertTrue(self.settings.apply_changes(previous))
        self.assertEqual(self.settings.get("language"), "ru")
        self.assertEqual(self.settings.get("check_interval_min"), 23)
        self.assertEqual(self.export.read_bytes(), source)

    def test_invalid_values_are_rejected_without_config_changes(self):
        invalid = [
            {}, {"language": "xx"}, {"language": ["en"]}, {"check_interval_min": True},
            {"check_interval_min": 0}, {"check_interval_min": 10081}, {"max_parallel_checks": 21},
            {"max_parallel_checks": 2.5}, {"notify": []}, {"notify": {"new_records": 1}},
            {"notify": {"new_records": None}}, {"notify": {"custom": True}},
            {"notify": {"mode": "every"}}, {"notify": {"mode": True}},
            {"sounds": {"volume": 0}}, {"sounds": {"volume": 50}},
            {"sounds": {"priority_volume": 101}},
            {"sounds": {"priority": "../outside.wav"}}, {"sounds": {"priority": "C:\\outside.wav"}},
            {"sounds": {"priority": "file.wav:stream.wav"}}, {"sounds": {"priority": "NUL.wav"}},
            {"sounds": {"priority": "one.mp3"}}, {"sounds": {"priority": "\ud800.wav"}},
            {"fonts": []}, {"fonts": {"unknown": {}}},
            {"fonts": {"interface": {"family": "\ud800"}}},
            {"fonts": {"interface": {"family": "x" * 129}}},
            {"fonts": {"interface": {"size": 10000}}},
            {"fonts": {"interface": {"color": "red"}}},
            {"fonts": {"interface": {"bold": 1}}},
            {"fonts": {"interface": {"italic": "yes"}}},
            {"fonts": {"interface": {"unknown": True}}},
            {"separator_color": "red"}, {"separator_color": "#1234567"},
            {"article_selection_color": "blue"}, {"article_selection_color": "#12345678"},
            {"source_sort": [0]}, {"source_sort": [9, 0]}, {"source_sort": [0, True]},
            {"source_columns": []}, {"source_columns": [True] * 8},
            {"source_columns": [True] * 10},
            {"source_columns": [True, True, 1, *([True] * 6)]},
            {"source_columns": [True, False, *([True] * 7)]},  # name must stay visible
            {"article_columns": []}, {"article_columns": [True] * 3},
            {"article_columns": [True] * 5},
            {"article_columns": [True, True, 1, True]},
            {"article_columns": [False, True, True, True]},  # title must stay visible
            {"game_deals_providers": "cheapshark"},
            {"game_deals_providers": ["cheapshark", "cheapshark"]},
            {"game_deals_providers": ["unknown"]},
            {"game_deals_providers": [True]},
            {"game_deals_import_mode": "all"},
            {"game_deals_import_mode": True},
            {"game_deals_cheapshark_stores": "1"},
            {"game_deals_cheapshark_stores": ["1", "1"]},
            {"game_deals_cheapshark_stores": ["abc"]},
            {"game_deals_cheapshark_stores": ["1" * 11]},
            {"game_deals_cheapshark_stores": [1]},
            {"browser": "anything.exe"}, {"token": "anything"}, {"notify.new_records": True},
            {"window_geometry": "data"}, {"__proto__": {}}, {"load_images": "false"},
            {"article_search_enabled": 1}, {"daily_digest_enabled": "yes"},
            {"daily_digest_time": "24:00"}, {"daily_digest_time": "08:60"},
            {"daily_digest_time": "8:00"}, {"daily_digest_time": None},
        ]
        before, config = deepcopy(self.settings._data), self.config.read_bytes()
        for values in invalid:
            with self.subTest(values=values):
                self.incoming(values)
                with self.assertRaises(SettingsTransferError):
                    read_settings_import(self.export)
        self.assertEqual(self.settings._data, before)
        self.assertEqual(self.config.read_bytes(), config)
        self.assertFalse(self.backup.exists())

    def test_malformed_duplicate_oversized_and_future_files_are_rejected(self):
        content = [b"", b"{}", b"[]", b"null", b"not JSON", b"\xff", b"[" * 1100 + b"]" * 1100,
                   (f'{{"format":"koala-news-settings","version":{SETTINGS_VERSION + 1},'
                    '"settings":{"language":"en"}}').encode(),
                   b'{"format":"koala-news-settings","version":true,"settings":{"language":"en"}}',
                   b'{"format":"koala-news-settings","version":1,"settings":{"fonts":{"interface":{"size":NaN}}}}',
                   b'{"format":"koala-news-settings","version":1,"settings":{"fonts":{"interface":{"size":1e999}}}}',
                   b'{"format":"koala-news-settings","version":1,"settings":{"language":"ru","language":"en"}}',
                   b" " * (MAX_SETTINGS_BYTES + 1)]
        for body in content:
            with self.subTest(body=body[:80]):
                self.export.write_bytes(body)
                with self.assertRaises(SettingsTransferError):
                    read_settings_import(self.export)
                self.assertEqual(self.export.read_bytes(), body)

    def test_import_accepts_utf8_bom_and_unicode_missing_sound_names(self):
        self.incoming({"fonts": {"interface": {"family": "Шрифт"}},
                       "sounds": {"priority": "сигнал.wav"}})
        self.export.write_bytes(b"\xef\xbb\xbf" + self.export.read_bytes())
        values = read_settings_import(self.export)
        self.assertEqual(values["fonts.interface"]["family"], "Шрифт")
        self.assertEqual(values["sounds.priority"], "сигнал.wav")

    def test_font_roles_and_separator_survive_export_import_and_preview(self):
        interface = {"family": "Шрифт", "size": 17, "color": "#123456",
                     "bold": True, "italic": False}
        title = {"family": "", "size": 29, "color": "#abcdef",
                 "bold": None, "italic": True}
        self.settings.set("fonts.interface", interface, autosave=False)
        self.settings.set("fonts.article_title", title, autosave=False)
        self.settings.set("separator_color", "#654321", autosave=False)
        self.settings.set("article_selection_color", "#123456", autosave=False)
        self.settings.export_to(self.export)
        exported = read_settings_import(self.export)
        self.assertEqual(exported["fonts.interface"], interface)
        self.assertEqual(exported["fonts.article_title"], title)
        self.assertEqual(exported["separator_color"], "#654321")
        self.assertEqual(exported["article_selection_color"], "#123456")
        self.assertEqual({key for key in exported if key.startswith("fonts.")},
                         {f"fonts.{role}" for role in FONT_ROLE_KEYS})

        self.incoming({"fonts": {"interface": interface, "article_title": title},
                       "separator_color": "#654321", "article_selection_color": "#123456"})
        dialog = self.dialog()
        self.import_dialog(dialog)
        self.assertEqual(dialog.values()["fonts.interface"], interface)
        self.assertEqual(dialog.values()["fonts.article_title"], title)
        self.assertEqual(dialog.values()["separator_color"], "#654321")
        self.assertEqual(dialog.separator_palette.color(), "#654321")
        self.assertEqual(dialog.values()["article_selection_color"], "#123456")
        self.assertEqual(dialog.article_selection_palette.color(), "#123456")

    def test_export_existing_files_and_publication_race_never_overwrite(self):
        self.export.write_bytes(b"user file")
        with self.assertRaisesRegex(SettingsTransferError, "settings_file_exists"):
            self.settings.export_to(self.export)
        self.assertEqual(self.export.read_bytes(), b"user file")
        self.export.unlink()
        original = os.rename if os.name == "nt" else os.link
        def compete(source, target):
            Path(target).write_bytes(b"racing file")
            original(source, target)
        operation = "os.rename" if os.name == "nt" else "os.link"
        with patch(f"app.core.settings.{operation}", side_effect=compete):
            with self.assertRaises(SettingsTransferError):
                self.settings.export_to(self.export)
        self.assertEqual(self.export.read_bytes(), b"racing file")
        self.assertEqual(list(self.directory.glob(".settings-*")), [])

    def test_backup_or_commit_failure_preserves_current_settings(self):
        before, config = deepcopy(self.settings._data), self.config.read_bytes()
        with patch.object(self.settings, "export_to", side_effect=SettingsTransferError("settings_export_error")):
            self.assertFalse(self.settings.apply_changes({"language": "en"}, backup_path=self.backup))
        self.assertFalse(self.backup.exists())
        with patch("app.core.settings.os.replace", side_effect=PermissionError):
            self.assertFalse(self.settings.apply_changes({"language": "en"}, backup_path=self.backup))
        self.assertEqual(read_settings_import(self.backup)["language"], "ru")
        self.assertEqual(self.settings._data, before)
        self.assertEqual(self.config.read_bytes(), config)
        self.assertEqual(list(self.directory.glob(".config*.tmp")), [])

    def test_external_change_before_or_during_backup_is_not_overwritten(self):
        before = deepcopy(self.settings._data)
        external = b'{"language":"en","external":true}'
        self.config.write_bytes(external)
        self.assertFalse(self.settings.apply_changes({"language": "en"}, backup_path=self.backup))
        self.assertFalse(self.backup.exists())
        self.settings.load()
        before = deepcopy(self.settings._data)
        original = self.settings.export_to
        def change_after_backup(path):
            original(path)
            self.config.write_bytes(b'{"external":"changed again"}')
        with patch.object(self.settings, "export_to", side_effect=change_after_backup):
            self.assertFalse(self.settings.apply_changes({"language": "ru"}, backup_path=self.backup))
        self.assertEqual(self.config.read_bytes(), b'{"external":"changed again"}')
        self.assertEqual(self.settings._data, before)

    def test_reset_to_defaults_recovers_corrupt_config_and_keeps_raw_backup(self):
        damaged = b'{"language":"ru", broken'
        self.config.write_bytes(damaged)
        recovered = Settings()
        self.assertTrue(recovered.load_failed)
        self.assertTrue(recovered.reset_to_defaults(backup_path=self.backup))
        self.assertFalse(recovered.load_failed)
        self.assertEqual(self.backup.read_bytes(), damaged)
        self.assertEqual(recovered._data, DEFAULTS)
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8")), DEFAULTS)
        self.assertTrue(recovered.set("notify.new_records", False))

    def test_reset_to_defaults_rejects_external_changes_and_failed_backup(self):
        self.assertTrue(self.settings.set("check_interval_min", 37))
        before = self.config.read_bytes()
        self.backup.parent.mkdir(parents=True, exist_ok=True)
        self.backup.write_bytes(b"existing backup")
        self.assertFalse(self.settings.reset_to_defaults(backup_path=self.backup))
        self.assertEqual(self.config.read_bytes(), before)
        self.backup.unlink()
        self.config.write_bytes(b'{"language":"en"}')
        self.assertFalse(self.settings.reset_to_defaults())
        self.assertEqual(self.config.read_bytes(), b'{"language":"en"}')

    def test_links_and_directories_are_not_accepted(self):
        self.settings.export_to(self.export)
        alias = self.directory / "hardlink.json"
        try:
            os.link(self.export, alias)
        except OSError as exc:
            self.skipTest(f"hard links are unavailable on this filesystem: {exc}")
        with self.assertRaisesRegex(SettingsTransferError, "settings_unsafe_path"):
            read_settings_import(alias)
        with self.assertRaises(SettingsTransferError):
            read_settings_import(self.directory)
        with patch("app.core.settings.is_link", return_value=True):
            with self.assertRaisesRegex(SettingsTransferError, "settings_unsafe_path"):
                read_settings_import(self.export)
            with self.assertRaisesRegex(SettingsTransferError, "settings_unsafe_path"):
                self.settings.export_to(self.directory / "new.json")

    def test_dialog_import_is_preview_cancel_keeps_config_and_draft_on_decline(self):
        self.incoming({"check_interval_min": 4, "notify": {"net_lost": True},
                       "sounds": {"priority": "missing.wav", "priority_volume": 32},
                       "theme": "dark"})
        before, config = deepcopy(self.settings._data), self.config.read_bytes()
        dialog = self.dialog()
        dialog.check_interval_min_spin.setValue(99)
        draft = dialog.values()
        self.import_dialog(dialog, QMessageBox.StandardButton.No)
        self.assertEqual(dialog.values(), draft)
        self.assertIsNone(dialog.backup_reason)
        self.import_dialog(dialog)
        self.assertEqual(dialog.backup_reason, "import")
        self.assertEqual(dialog.values()["check_interval_min"], 4)
        self.assertTrue(dialog.notify_net_lost_check.isChecked())
        self.assertIn("missing.wav", dialog.sound_combos["priority"].currentText())
        self.assertEqual(dialog.values()["sounds.priority_volume"], 32)
        self.assertEqual(dialog.values()["theme"], "dark")
        dialog.check_interval_min_spin.setValue(8)
        self.assertEqual(dialog.values()["check_interval_min"], 8)
        dialog.reject()
        self.assertEqual(self.settings._data, before)
        self.assertEqual(self.config.read_bytes(), config)
        self.assertFalse(self.backup.exists())

    def test_partial_and_repeated_import_preserves_unspecified_edits_and_previous_preview(self):
        dialog = self.dialog()
        dialog.max_parallel_checks_spin.setValue(9)
        self.incoming({"theme": "dark", "notify": {"priority": False}})
        self.import_dialog(dialog)
        self.incoming({"check_interval_min": 8})
        self.import_dialog(dialog)
        self.assertEqual(dialog.values()["theme"], "dark")
        self.assertFalse(dialog.values()["notify.priority"])
        self.assertEqual(dialog.values()["max_parallel_checks"], 9)
        previous = dialog.values()
        self.export.write_bytes(b"bad")
        with patch.object(QMessageBox, "critical") as critical:
            self.import_dialog(dialog)
        critical.assert_called_once()
        self.assertEqual(dialog.values(), previous)
        self.assertEqual(dialog.backup_reason, "import")

    def test_import_preview_applies_shorts_and_tab_position_to_widgets(self):
        self.settings.set("youtube_ignore_shorts", True)
        self.settings.set("settings_tab_position", "left")
        self.incoming({"youtube_ignore_shorts": False, "settings_tab_position": "top"})
        dialog = self.dialog()
        self.assertTrue(dialog.ignore_shorts_check.isChecked())
        self.assertEqual(dialog._tab_position(), "left")
        self.import_dialog(dialog)
        self.assertFalse(dialog.ignore_shorts_check.isChecked())
        self.assertEqual(dialog._tab_position(), "top")
        self.assertFalse(dialog.values()["youtube_ignore_shorts"])
        self.assertEqual(dialog.values()["settings_tab_position"], "top")

    def test_import_preview_hint_fits_visible_dialog_in_both_languages(self):
        self.incoming({"check_interval_min": 5})
        for language in ("ru", "en"):
            with self.subTest(language=language):
                self.settings.set("language", language, autosave=False)
                dialog = self.dialog()
                dialog.show()
                self.app.processEvents()
                dialog.stack.setCurrentIndex(dialog.page_index(dialog.draft_hint))
                self.app.processEvents()
                self.import_dialog(dialog)
                self.app.processEvents()
                for label in (dialog.backup_hint, dialog.transfer_hint, dialog.reset_hint, dialog.draft_hint):
                    self.assertTrue(label.isVisible())
                    self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
                    self.assertTrue(label.parentWidget().rect().contains(label.geometry()))
                dialog.close()

    def test_defaults_are_complete_portable_values_without_mutating_settings(self):
        before, config = deepcopy(self.settings._data), self.config.read_bytes()
        values = default_settings_values()
        excluded = set(_MACHINE_KEYS)
        for key, expected in DEFAULTS.items():
            if key in excluded:
                self.assertNotIn(key, values)
            elif isinstance(expected, dict):
                for name, value in expected.items():
                    self.assertEqual(values[f"{key}.{name}"], value)
            else:
                self.assertEqual(values[key], expected)
        for category in ("new_records", "streams", "priority", "favorite_words",
                         "twitch_drops", "net_restored"):
            self.assertEqual(values[f"sounds.{category}_volume"], 70)
        values["source_sort"][0] = 6
        values["source_columns"][5] = False
        values["article_columns"][2] = False
        self.assertEqual(DEFAULTS["source_sort"], [1, 0])
        self.assertEqual(list(DEFAULT_SOURCE_COLUMNS), DEFAULTS["source_columns"])
        self.assertEqual(list(DEFAULT_ARTICLE_COLUMNS), DEFAULTS["article_columns"])
        self.assertEqual(self.settings._data, before)
        self.assertEqual(self.config.read_bytes(), config)
        self.assertFalse(self.backup.exists())

    def test_reset_save_is_reversible_and_preserves_local_values(self):
        preserved = {"browser": "local-browser.exe", "window_geometry": "geometry",
                     "articles_splitter_state": "splitter"}
        self.assertTrue(self.settings.apply_changes({**preserved, "language": "en", "theme": "dark",
                                                    "sounds.priority_volume": 19,
                                                    "sounds.streams_volume": 26, "source_sort": [5, 0]}))
        previous = deepcopy(self.settings._data)
        self.assertTrue(self.settings.apply_changes(default_settings_values(), backup_path=self.backup))
        for key, value in default_settings_values().items():
            self.assertEqual(self.settings.get(key), value)
        for key, value in preserved.items():
            self.assertEqual(self.settings.get(key), value)
        before_reset = read_settings_import(self.backup)
        self.assertEqual(before_reset["language"], "en")
        self.assertEqual(before_reset["sounds.priority_volume"], 19)
        original_backup = self.backup.read_bytes()
        self.assertTrue(self.settings.apply_changes(before_reset))
        for key, value in previous.items():
            if key != "sounds":
                self.assertEqual(self.settings.get(key), value)
        for key, value in previous["sounds"].items():
            self.assertEqual(self.settings.get(f"sounds.{key}"), value)
        self.assertEqual(self.backup.read_bytes(), original_backup)

    def test_reset_confirmation_preview_and_cancel_preserve_current_configuration(self):
        self.settings.set("language", "en", autosave=False)
        before, config = deepcopy(self.settings._data), self.config.read_bytes()
        dialog = self.dialog()
        dialog.check_interval_min_spin.setValue(99)
        draft = dialog.values()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as question:
            dialog.reset_settings_button.click()
        self.assertEqual(question.call_args.args[-1], QMessageBox.StandardButton.No)
        self.assertEqual(dialog.values(), draft)
        self.assertIsNone(dialog.backup_reason)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            dialog.reset_settings_button.click()
        self.assertEqual(dialog.backup_reason, "reset")
        self.assertEqual(dialog.values(), default_settings_values())
        self.assertEqual(dialog.language_combo.currentData(), "ru")
        self.assertIn("sound1.wav", dialog.sound_combos["priority"].currentText())
        dialog._sound_preview.stop.assert_called_once()
        self.assertEqual(self.settings._data, before)
        dialog.check_interval_min_spin.setValue(17)
        self.assertEqual(dialog.values()["check_interval_min"], 17)
        dialog.reject()
        self.assertEqual(self.settings._data, before)
        self.assertEqual(self.config.read_bytes(), config)
        self.assertFalse(self.backup.exists())

    def test_reset_and_import_preview_notification_timing_and_startup_fields(self):
        dialog = self.dialog()
        dialog.notify_duration_spin.setValue(1234)
        dialog.notify_throttle_spin.setValue(2345)
        dialog.notify_individual_limit_spin.setValue(7)
        dialog.notify_startup_grouped_check.setChecked(True)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            dialog.reset_settings_button.click()
        defaults = default_settings_values()
        for key in ("notify.duration_ms", "notify.throttle_ms",
                    "notify.individual_limit", "notify.startup_grouped"):
            with self.subTest(key=key):
                self.assertEqual(dialog.values()[key], defaults[key])
        self.incoming({"notify": {"duration_ms": 4321, "throttle_ms": 5432,
                                  "individual_limit": 9, "startup_grouped": True}})
        self.import_dialog(dialog)
        for key, value in (("notify.duration_ms", 4321), ("notify.throttle_ms", 5432),
                           ("notify.individual_limit", 9), ("notify.startup_grouped", True)):
            with self.subTest(key=key):
                self.assertEqual(dialog.values()[key], value)

    def test_reset_and_import_replace_only_the_intended_draft_values(self):
        dialog = self.dialog()
        self.incoming({"theme": "dark", "check_interval_min": 8,
                       "sounds": {"priority_volume": 32, "streams_volume": 26},
                       "notify": {"streams": False}})
        self.import_dialog(dialog)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            dialog.reset_settings_button.click()
        self.assertEqual(dialog.values(), default_settings_values())
        self.assertEqual(dialog.backup_reason, "reset")
        dialog.check_interval_min_spin.setValue(21)
        self.incoming({"notify": {"priority": False}})
        self.import_dialog(dialog)
        self.assertEqual(dialog.backup_reason, "import")
        expected = {**default_settings_values(), "check_interval_min": 21, "notify.priority": False}
        self.assertEqual(dialog.values(), expected)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            dialog.reset_settings_button.click()
        self.assertEqual(dialog.backup_reason, "import")
        self.assertEqual(dialog.values(), expected)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            dialog.reset_settings_button.click()
        self.assertEqual(dialog.backup_reason, "reset")
        self.assertEqual(dialog.values(), default_settings_values())

    def test_dialog_export_uses_saved_preferences_not_unsaved_edits(self):
        dialog = self.dialog()
        dialog.check_interval_min_spin.setValue(99)
        with patch("app.ui.settings.QFileDialog.getSaveFileName", return_value=(str(self.export.with_suffix("")), "")), \
                patch.object(QMessageBox, "information") as information:
            dialog.export_settings_button.click()
        self.assertEqual(read_settings_import(self.export)["check_interval_min"], 23)
        information.assert_called_once()
        self.assertEqual(dialog.values()["check_interval_min"], 99)
        self.assertIsNone(dialog.backup_reason)


class SettingsWriteValidationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        self.config = directory / "config.json"
        self.config.write_text("{}", encoding="utf-8")
        patcher = patch.object(paths, "CONFIG_PATH", self.config)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.settings = Settings()

    def test_invalid_values_are_rejected_before_write(self):
        self.assertFalse(self.settings.set("check_interval_min", 0))
        self.assertFalse(self.settings.set("theme", "neon"))
        self.assertFalse(self.settings.set("notify.new_records", "yes"))
        self.assertFalse(self.settings.set("notify.mode", "every"))
        self.assertFalse(self.settings.apply_changes({"max_parallel_checks": 99}))
        self.assertEqual(self.settings.get("check_interval_min"), 15)
        self.assertEqual(self.settings.get("theme"), "light")
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8")), {})

    def test_valid_value_is_written(self):
        self.assertTrue(self.settings.set("check_interval_min", 25))
        self.assertTrue(self.settings.set("notify.mode", "individual"))
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(saved["check_interval_min"], 25)
        self.assertEqual(saved["notify"]["mode"], "individual")


if __name__ == "__main__":
    unittest.main()
