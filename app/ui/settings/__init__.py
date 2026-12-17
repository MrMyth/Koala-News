"""Application settings dialog; persistence is handled by the caller."""
from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QTime, QUrl, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QListView, QMessageBox,
    QPushButton, QScrollArea, QSpinBox, QStackedWidget, QTimeEdit, QVBoxLayout, QWidget,
)

from app.core import APP_VERSION, paths
from app.core.article_columns import (
    ARTICLE_COLUMNS, DEFAULT_ARTICLE_COLUMNS, TITLE_COLUMN, valid_article_columns,
)
from app.core.i18n import tr
from app.core.source_columns import (
    DEFAULT_SOURCE_COLUMNS, NAME_COLUMN, SOURCE_COLUMNS, valid_source_columns,
)
from app.core.settings import (
    DEFAULTS, GAME_DEALS_PROVIDERS, SETTINGS, SOUND_VOLUME_DEFAULT, SOUND_VOLUME_RANGE,
    SettingsTransferError, default_for, default_settings_values, range_for,
    read_settings_import,
)
from app.core.typography import FONT_ROLE_KEYS
from app.notifications.sound import SoundPlayer, available_sounds
from app.parsers.platforms import BUILTIN_SOURCES, GAME_DEALS_PROVIDER_URLS, PLATFORMS
from app.services.cache_cleaner import CacheCleanWorker
from app.services.game_deal_stores_worker import GameDealStoresWorker as _GameDealStoresWorker
from app.ui.color_palette import ColorPalettePicker
from app.ui.tooltips import set_tooltip
from app.ui.typography import TypographySettingsWidget
from app.ui.viewer import open_http_url


AUTHOR_URL = "https://mrmyth92-contacts.ai.studio/"
SOURCE_CODE_URL = "https://github.com/MrMyth/Koala-News"


class SettingsDialog(QDialog):
    backup_requested = Signal()
    restore_requested = Signal()
    reset_db_requested = Signal()
    reset_all_requested = Signal()
    shortcut_requested = Signal()
    rules_requested = Signal()
    tags_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.backup_reason = None
        self._draft_values = {}
        self._cache_clean_worker: CacheCleanWorker | None = None
        self._cache_cleaning = False
        stores = SETTINGS.get("game_deals_cheapshark_stores", None)
        self._game_deal_stores_value = list(stores) if isinstance(stores, list) else None
        self._game_deal_stores_loaded = False
        self._game_deal_stores_attempted = False
        self._game_deal_stores_worker: _GameDealStoresWorker | None = None
        self._sources_page_index: int | None = None
        self.setObjectName("settingsDialog")
        self.setWindowTitle(tr("settings_title"))
        self.resize(980, 720)
        self.setMinimumSize(900, 560)

        self.tabs_list = QListWidget(self)
        self.tabs_list.setObjectName("settingsTabs")
        self.tabs_list.setWrapping(False)
        self.tabs_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.stack = QStackedWidget(self)
        self.stack.setObjectName("settingsStack")

        # --- General / interface & behavior ---
        general = QWidget(self.stack)
        general.setObjectName("generalSettingsTab")
        general_form = QFormLayout(general)

        self.language_combo = QComboBox(general)
        self.language_combo.setObjectName("languageComboBox")
        self.language_combo.addItem(tr("lang_ru"), "ru")
        self.language_combo.addItem(tr("lang_en"), "en")
        self._select_data(self.language_combo, SETTINGS.get("language", "ru"), "ru")
        general_form.addRow(tr("set_language"), self.language_combo)
        self.language_restart_hint = QLabel(tr("set_language_restart_hint"), general)
        self.language_restart_hint.setObjectName("languageRestartHint")
        self.language_restart_hint.setWordWrap(True)
        general_form.addRow(self.language_restart_hint)
        self.offline_mode_check = QCheckBox(tr("set_offline_mode"), general)
        self.offline_mode_check.setObjectName("offlineModeCheckBox")
        self.offline_mode_check.setChecked(bool(SETTINGS.get("offline_mode", False)))
        self.offline_mode_check.toggled.connect(self._update_game_deals_controls)
        general_form.addRow(self.offline_mode_check)

        interface = QWidget(self.stack)
        interface.setObjectName("interfaceSettingsTab")
        interface_form = QFormLayout(interface)
        interface_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)

        self.theme_combo = QComboBox(interface)
        self.theme_combo.setObjectName("themeComboBox")
        for value in ("light", "dark", "color"):
            self.theme_combo.addItem(tr(f"theme_{value}"), value)
        self._select_data(self.theme_combo, SETTINGS.get("theme", "light"), "light")
        interface_form.addRow(tr("set_theme"), self.theme_combo)

        self.accent_palette = ColorPalettePicker(
            current=str(SETTINGS.get("accent", DEFAULTS["accent"])), parent=interface)
        self.accent_palette.setObjectName("accentPalette")
        interface_form.addRow(tr("set_accent"), self.accent_palette)

        base_current = str(SETTINGS.get("base_color", "") or "")
        self.base_palette = ColorPalettePicker(
            current=base_current, parent=interface, allow_empty=True)
        self.base_palette.setObjectName("basePalette")
        interface_form.addRow(tr("set_base_color"), self.base_palette)

        self.ok_palette = ColorPalettePicker(
            current=str(SETTINGS.get("ok_color", DEFAULTS["ok_color"])), parent=interface)
        self.ok_palette.setObjectName("okPalette")
        interface_form.addRow(tr("set_ok_color"), self.ok_palette)

        self.error_palette = ColorPalettePicker(
            current=str(SETTINGS.get("error_color", DEFAULTS["error_color"])), parent=interface)
        self.error_palette.setObjectName("errorPalette")
        interface_form.addRow(tr("set_error_color"), self.error_palette)

        self.separator_palette = ColorPalettePicker(
            current=str(SETTINGS.get("separator_color", "") or ""), parent=interface,
            allow_empty=True, empty_text=tr("palette_auto"))
        self.separator_palette.setObjectName("separatorPalette")
        interface_form.addRow(tr("set_separator_color"), self.separator_palette)

        self.article_selection_palette = ColorPalettePicker(
            current=str(SETTINGS.get("article_selection_color", "") or ""), parent=interface,
            allow_empty=True, empty_text=tr("palette_auto"))
        self.article_selection_palette.setObjectName("articleSelectionPalette")
        interface_form.addRow(tr("set_article_selection_color"), self.article_selection_palette)

        self.unread_counter_combo = QComboBox(interface)
        self.unread_counter_combo.setObjectName("unreadCounterModeComboBox")
        for value in ("articles", "sources", "off"):
            self.unread_counter_combo.addItem(tr(f"counter_{value}"), value)
        self._select_data(self.unread_counter_combo,
                          SETTINGS.get("unread_counter_mode", "articles"), "articles")
        interface_form.addRow(tr("set_counter"), self.unread_counter_combo)

        self.show_tooltips_check = QCheckBox(tr("set_tooltips"), interface)
        self.show_tooltips_check.setObjectName("showTooltipsCheckBox")
        self.show_tooltips_check.setChecked(bool(SETTINGS.get("show_tooltips", True)))
        interface_form.addRow(self.show_tooltips_check)

        self.load_images_check = QCheckBox(tr("set_load_images"), interface)
        self.load_images_check.setObjectName("loadImagesCheckBox")
        self.load_images_check.setChecked(bool(SETTINGS.get("load_images", True)))
        interface_form.addRow(self.load_images_check)
        self.images_hint = QLabel(tr("set_images_hint"), interface)
        self.images_hint.setObjectName("imagesHint")
        self.images_hint.setWordWrap(True)
        interface_form.addRow(self.images_hint)

        self.browser_combo = QComboBox(general)
        self.browser_combo.setObjectName("browserComboBox")
        self.browser_combo.addItem(tr("browser_system"), "system")
        browser = str(SETTINGS.get("browser", "system") or "system")
        custom_index = -1
        if browser != "system":
            self.browser_combo.addItem(browser, browser)
            custom_index = self.browser_combo.count() - 1
        self.browser_combo.addItem(tr("browser_choose"), "__choose__")
        if browser == "system":
            self.browser_combo.setCurrentIndex(0)
        elif custom_index >= 0:
            self.browser_combo.setCurrentIndex(custom_index)
        self._last_browser_index = self.browser_combo.currentIndex()
        self.browser_combo.activated.connect(self._on_browser_activated)
        general_form.addRow(tr("set_browser"), self.browser_combo)

        self.autostart_check = QCheckBox(tr("set_autostart"), general)
        self.autostart_check.setObjectName("autostartCheckBox")
        self.autostart_check.setChecked(bool(SETTINGS.get("autostart", False)))
        general_form.addRow(self.autostart_check)

        self.minimize_to_tray_check = QCheckBox(tr("set_minimize_tray"), general)
        self.minimize_to_tray_check.setObjectName("minimizeToTrayCheckBox")
        self.minimize_to_tray_check.setChecked(bool(SETTINGS.get("minimize_to_tray", True)))
        general_form.addRow(self.minimize_to_tray_check)

        self.close_to_tray_check = QCheckBox(tr("set_close_tray"), general)
        self.close_to_tray_check.setObjectName("closeToTrayCheckBox")
        self.close_to_tray_check.setChecked(bool(SETTINGS.get("close_to_tray", True)))
        general_form.addRow(self.close_to_tray_check)

        self.start_minimized_check = QCheckBox(tr("set_start_minimized"), general)
        self.start_minimized_check.setObjectName("startMinimizedCheckBox")
        self.start_minimized_check.setChecked(bool(SETTINGS.get("start_minimized", False)))
        general_form.addRow(self.start_minimized_check)


        self.typography_editor = TypographySettingsWidget(SETTINGS.get("fonts", {}), self.stack)

        # --- Network & updates (tab 5, added after Sources below) ---
        network = QWidget(self.stack)
        network.setObjectName("networkSettingsTab")
        network_form = QFormLayout(network)
        network_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.check_interval_min_spin = QSpinBox(network)
        self.check_interval_min_spin.setObjectName("checkIntervalMinSpinBox")
        self._bind_spin(self.check_interval_min_spin, "check_interval_min")
        network_form.addRow(tr("set_interval"), self.check_interval_min_spin)
        self.max_parallel_checks_spin = QSpinBox(network)
        self.max_parallel_checks_spin.setObjectName("maxParallelChecksSpinBox")
        self._bind_spin(self.max_parallel_checks_spin, "max_parallel_checks")
        network_form.addRow(tr("set_parallel"), self.max_parallel_checks_spin)
        self.startup_check_mode_combo = QComboBox(network)
        self.startup_check_mode_combo.setObjectName("startupCheckModeComboBox")
        for value in ("always", "if_due", "never"):
            self.startup_check_mode_combo.addItem(tr(f"startup_{value}"), value)
        self._select_data(self.startup_check_mode_combo,
                          SETTINGS.get("startup_check_mode", "if_due"), "if_due")
        network_form.addRow(tr("set_startup_check"), self.startup_check_mode_combo)

        self.proxy_enabled_check = QCheckBox(tr("set_proxy_enabled"), network)
        self.proxy_enabled_check.setObjectName("proxyEnabledCheckBox")
        self.proxy_enabled_check.setChecked(bool(SETTINGS.get("proxy_enabled", False)))
        network_form.addRow(self.proxy_enabled_check)
        self.proxy_url_edit = QLineEdit(str(SETTINGS.get("proxy_url", "") or ""), network)
        self.proxy_url_edit.setObjectName("proxyUrlLineEdit")
        network_form.addRow(tr("set_proxy_url"), self.proxy_url_edit)
        self.proxy_username_edit = QLineEdit(str(SETTINGS.get("proxy_username", "") or ""), network)
        self.proxy_username_edit.setObjectName("proxyUsernameLineEdit")
        network_form.addRow(tr("set_proxy_username"), self.proxy_username_edit)
        self.proxy_password_edit = QLineEdit(str(SETTINGS.get("proxy_password", "") or ""), network)
        self.proxy_password_edit.setObjectName("proxyPasswordLineEdit")
        self.proxy_password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        network_form.addRow(tr("set_proxy_password"), self.proxy_password_edit)
        self.custom_user_agent_edit = QLineEdit(
            str(SETTINGS.get("custom_user_agent", "") or ""), network)
        self.custom_user_agent_edit.setObjectName("customUserAgentLineEdit")
        network_form.addRow(tr("set_user_agent"), self.custom_user_agent_edit)

        # --- Notifications (tab 2) ---
        notifications = QWidget(self.stack)
        notifications.setObjectName("notificationSettingsTab")
        notifications_layout = QVBoxLayout(notifications)
        self.notify_mode_combo = QComboBox(notifications)
        self.notify_mode_combo.setObjectName("notificationModeComboBox")
        for value in ("summary", "individual"):
            self.notify_mode_combo.addItem(tr(f"notify_mode_{value}"), value)
        self._select_data(self.notify_mode_combo,
                          SETTINGS.get("notify.mode", DEFAULTS["notify"]["mode"]),
                          DEFAULTS["notify"]["mode"])
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel(tr("set_notify_mode"), notifications))
        mode_row.addWidget(self.notify_mode_combo, 1)
        notifications_layout.addLayout(mode_row)
        self.notify_mode_hint = QLabel(tr("notify_mode_hint"), notifications)
        self.notify_mode_hint.setObjectName("notificationModeHint")
        self.notify_mode_hint.setWordWrap(True)
        notifications_layout.addWidget(self.notify_mode_hint)

        # Per-category grouping. "inherit" keeps the global mode above, while
        # the other values override it for articles, deals and drops separately.
        def _grouping_combo(object_name, key, label_key, modes):
            row = QHBoxLayout()
            combo = QComboBox(notifications)
            combo.setObjectName(object_name)
            for value in modes:
                combo.addItem(tr(f"notify_grouping_{value}"), value)
            self._select_data(combo, SETTINGS.get(key, "inherit"), "inherit")
            row.addWidget(QLabel(tr(label_key), notifications))
            row.addWidget(combo, 1)
            notifications_layout.addLayout(row)
            return combo

        self.article_grouping_combo = _grouping_combo(
            "articleGroupingComboBox", "notify.article_grouping",
            "notify_article_grouping", ("inherit", "summary", "individual"))
        self.game_deals_grouping_combo = _grouping_combo(
            "gameDealsGroupingComboBox", "notify.game_deals_grouping",
            "notify_game_deals_grouping",
            ("inherit", "summary", "individual", "by_store"))
        self.twitch_drops_grouping_combo = _grouping_combo(
            "twitchDropsGroupingComboBox", "notify.twitch_drops_grouping",
            "notify_twitch_drops_grouping", ("inherit", "summary", "individual"))
        self.notify_grouping_hint = QLabel(tr("notify_grouping_hint"), notifications)
        self.notify_grouping_hint.setObjectName("notificationGroupingHint")
        self.notify_grouping_hint.setWordWrap(True)
        notifications_layout.addWidget(self.notify_grouping_hint)

        # Notification duration + pacing (ms).
        def _notify_ms_spin(object_name, key, default, maximum, label_key):
            row = QHBoxLayout()
            spin = QSpinBox(notifications)
            spin.setObjectName(object_name)
            spin.setRange(0, maximum)
            spin.setSingleStep(500)
            spin.setSuffix(tr("unit_ms"))
            spin.setValue(int(SETTINGS.get(key, default)))
            row.addWidget(QLabel(tr(label_key), notifications))
            row.addWidget(spin, 1)
            notifications_layout.addLayout(row)
            return spin

        self.notify_duration_spin = _notify_ms_spin(
            "notificationDurationSpinBox", "notify.duration_ms",
            DEFAULTS["notify"].get("duration_ms", 10_000), 600_000, "notify_duration")
        self.notify_throttle_spin = _notify_ms_spin(
            "notificationThrottleSpinBox", "notify.throttle_ms",
            DEFAULTS["notify"].get("throttle_ms", 800), 60_000, "notify_throttle")
        self.notify_individual_limit_spin = _notify_ms_spin(
            "notificationIndividualLimitSpinBox", "notify.individual_limit",
            DEFAULTS["notify"].get("individual_limit", 0), 1_000_000, "notify_individual_limit")
        self.notify_individual_limit_spin.setSuffix("")
        self.notify_individual_limit_spin.setSingleStep(1)
        # On startup, force a single grouped notification; no effect on later checks.
        self.notify_startup_grouped_check = QCheckBox(tr("notify_startup_grouped"), notifications)
        self.notify_startup_grouped_check.setObjectName("notifyStartupGroupedCheckBox")
        self.notify_startup_grouped_check.setChecked(
            bool(SETTINGS.get("notify.startup_grouped", DEFAULTS["notify"].get("startup_grouped", False))))
        notifications_layout.addWidget(self.notify_startup_grouped_check)
        self.notify_new_records_check = QCheckBox(tr("set_notify_new"), notifications)
        self.notify_new_records_check.setObjectName("notifyNewRecordsCheckBox")
        self.notify_new_records_check.setChecked(bool(SETTINGS.get("notify.new_records", True)))
        notifications_layout.addWidget(self.notify_new_records_check)
        self.notify_streams_check = QCheckBox(tr("set_notify_streams"), notifications)
        self.notify_streams_check.setObjectName("notifyStreamsCheckBox")
        self.notify_streams_check.setChecked(bool(SETTINGS.get("notify.streams", True)))
        notifications_layout.addWidget(self.notify_streams_check)
        self.notify_priority_check = QCheckBox(tr("set_notify_priority"), notifications)
        self.notify_priority_check.setObjectName("notifyPriorityCheckBox")
        self.notify_priority_check.setChecked(bool(SETTINGS.get("notify.priority", True)))
        notifications_layout.addWidget(self.notify_priority_check)
        self.notify_favorite_words_check = QCheckBox(tr("set_notify_words"), notifications)
        self.notify_favorite_words_check.setObjectName("notifyFavoriteWordsCheckBox")
        self.notify_favorite_words_check.setChecked(bool(SETTINGS.get("notify.favorite_words", True)))
        notifications_layout.addWidget(self.notify_favorite_words_check)
        self.notify_twitch_drops_check = QCheckBox(tr("set_notify_twitch_drops"), notifications)
        self.notify_twitch_drops_check.setObjectName("notifyTwitchDropsCheckBox")
        self.notify_twitch_drops_check.setChecked(bool(SETTINGS.get(
            "notify.twitch_drops", DEFAULTS["notify"]["twitch_drops"])))
        notifications_layout.addWidget(self.notify_twitch_drops_check)
        self.notify_game_deals_check = QCheckBox(tr("set_notify_game_deals"), notifications)
        self.notify_game_deals_check.setObjectName("notifyGameDealsCheckBox")
        self.notify_game_deals_check.setChecked(bool(SETTINGS.get(
            "notify.game_deals", DEFAULTS["notify"]["game_deals"])))
        notifications_layout.addWidget(self.notify_game_deals_check)
        self.notify_net_lost_check = QCheckBox(tr("set_notify_net_lost"), notifications)
        self.notify_net_lost_check.setObjectName("notifyNetLostCheckBox")
        self.notify_net_lost_check.setChecked(bool(SETTINGS.get("notify.net_lost", False)))
        notifications_layout.addWidget(self.notify_net_lost_check)
        self.notify_net_restored_check = QCheckBox(tr("set_notify_net_back"), notifications)
        self.notify_net_restored_check.setObjectName("notifyNetRestoredCheckBox")
        self.notify_net_restored_check.setChecked(bool(SETTINGS.get("notify.net_restored", True)))
        notifications_layout.addWidget(self.notify_net_restored_check)
        notifications_layout.addStretch()

        # --- Sounds (tab 3) ---
        sounds = QWidget(self.stack)
        sounds.setObjectName("soundSettingsTab")
        sounds_form = QFormLayout(sounds)
        sounds_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self._sound_preview = SoundPlayer(self)
        self._sound_preview.failed.connect(self._preview_failed)
        self.silent_mode_check = QCheckBox(tr("set_sounds_enabled"), sounds)
        self.silent_mode_check.setObjectName("silentModeCheckBox")
        self.silent_mode_check.setChecked(not bool(SETTINGS.get("sounds.enabled", True)))
        sounds_form.addRow(self.silent_mode_check)
        self.sound_folder_hint = QLabel(tr("snd_hint"), sounds)
        self.sound_folder_hint.setObjectName("soundFolderHint")
        self.sound_folder_hint.setWordWrap(True)
        sounds_form.addRow(self.sound_folder_hint)

        self.sound_combos = {}
        self.sound_volume_spins = {}
        self.sound_preview_buttons = {}
        filenames = available_sounds()
        for category, label_key, object_part in (
            ("new_records", "snd_new", "NewRecords"),
            ("streams", "snd_streams", "Streams"),
            ("priority", "snd_priority", "Priority"),
            ("favorite_words", "snd_words", "FavoriteWords"),
            ("twitch_drops", "snd_twitch_drops", "TwitchDrops"),
            ("game_deals", "snd_game_deals", "GameDeals"),
            ("net_lost", "snd_net_lost", "NetLost"),
            ("net_restored", "snd_net", "NetRestored"),
        ):
            default = DEFAULTS["sounds"][category]
            label = tr(label_key)
            combo = QComboBox(sounds)
            combo.setObjectName(f"sound{object_part}ComboBox")
            combo.setAccessibleName(label)
            for filename in filenames:
                combo.addItem(filename, filename)
            configured = SETTINGS.get(f"sounds.{category}", default)
            index = combo.findData(configured)
            if index < 0:
                combo.addItem(tr("snd_unavailable", name=str(configured)), configured)
                index = combo.count() - 1
            combo.setCurrentIndex(index)

            volume = QSpinBox(sounds)
            volume.setObjectName(f"sound{object_part}VolumeSpinBox")
            volume.setRange(*SOUND_VOLUME_RANGE)
            volume.setSuffix(" %")
            volume.setAccessibleName(tr("snd_volume_accessible", category=label))
            set_tooltip(volume, tr("snd_volume"))
            self._set_spin_value(
                volume, SETTINGS.get(f"sounds.{category}_volume", SOUND_VOLUME_DEFAULT),
                SOUND_VOLUME_DEFAULT,
            )
            preview = QPushButton(tr("btn_preview"), sounds)
            preview.setObjectName(f"sound{object_part}PreviewButton")
            preview.setAccessibleName(tr("snd_preview_accessible", category=label))
            preview.clicked.connect(lambda checked=False, name=category: self._preview_sound(name))
            row = QHBoxLayout()
            row.addWidget(combo, 1)
            row.addWidget(volume)
            row.addWidget(preview)
            sounds_form.addRow(label, row)
            self.sound_combos[category] = combo
            self.sound_volume_spins[category] = volume
            self.sound_preview_buttons[category] = preview

        # --- Sources & services (tab 4, TZ 9.2) ---
        sources = QWidget(self.stack)
        sources.setObjectName("sourcesSettingsTab")
        sources_layout = QVBoxLayout(sources)
        platforms_title = QLabel(tr("platforms_title"), sources)
        platforms_title.setObjectName("heading")
        sources_layout.addWidget(platforms_title)
        platforms_list = QLabel(
            ", ".join(tr(platform.i18n_key) for platform in PLATFORMS.values()), sources)
        platforms_list.setObjectName("platformsListLabel")
        platforms_list.setWordWrap(True)
        sources_layout.addWidget(platforms_list)

        self.fetch_full_text_check = QCheckBox(tr("set_full_text"), sources)
        self.fetch_full_text_check.setObjectName("fetchFullTextCheckBox")
        self.fetch_full_text_check.setChecked(bool(SETTINGS.get("fetch_full_text", True)))
        sources_layout.addWidget(self.fetch_full_text_check)
        self.full_text_hint = QLabel(tr("set_full_text_hint"), sources)
        self.full_text_hint.setObjectName("fullTextHint")
        self.full_text_hint.setWordWrap(True)
        sources_layout.addWidget(self.full_text_hint)
        self.twitch_drops_check = QCheckBox(tr("set_twitch_drops"), sources)
        self.twitch_drops_check.setObjectName("twitchDropsCheckBox")
        self.twitch_drops_check.setChecked(bool(SETTINGS.get("twitch_drops_enabled", False)))
        sources_layout.addWidget(self.twitch_drops_check)
        self.twitch_drops_hint = QLabel(tr("set_twitch_drops_hint"), sources)
        self.twitch_drops_hint.setObjectName("twitchDropsHint")
        self.twitch_drops_hint.setWordWrap(True)
        sources_layout.addWidget(self.twitch_drops_hint)
        self.game_deals_check = QCheckBox(tr("set_game_deals"), sources)
        self.game_deals_check.setObjectName("gameDealsCheckBox")
        self.game_deals_check.setChecked(bool(SETTINGS.get("game_deals_enabled", True)))
        self.game_deals_check.toggled.connect(self._update_game_deals_controls)
        sources_layout.addWidget(self.game_deals_check)
        self.game_deals_hint = QLabel(tr("set_game_deals_hint"), sources)
        self.game_deals_hint.setObjectName("gameDealsHint")
        self.game_deals_hint.setWordWrap(True)
        sources_layout.addWidget(self.game_deals_hint)

        self.game_deals_options = QWidget(sources)
        self.game_deals_options.setObjectName("gameDealsOptions")
        options_layout = QVBoxLayout(self.game_deals_options)
        options_layout.setContentsMargins(0, 0, 0, 0)
        mode_row = QHBoxLayout()
        self.game_deals_mode_label = QLabel(tr("set_game_deals_import_mode"),
                                            self.game_deals_options)
        self.game_deals_mode_label.setObjectName("gameDealsModeLabel")
        mode_row.addWidget(self.game_deals_mode_label)
        self.game_deals_mode_combo = QComboBox(self.game_deals_options)
        self.game_deals_mode_combo.setObjectName("gameDealsModeComboBox")
        self.game_deals_mode_combo.addItem(tr("set_game_deals_mode_recent"), "recent")
        self.game_deals_mode_combo.addItem(tr("set_game_deals_mode_new"), "new")
        selected_mode = SETTINGS.get("game_deals_import_mode", "recent")
        mode_index = self.game_deals_mode_combo.findData(selected_mode)
        self.game_deals_mode_combo.setCurrentIndex(max(0, mode_index))
        mode_row.addWidget(self.game_deals_mode_combo, 1)
        options_layout.addLayout(mode_row)
        self.game_deals_mode_hint = QLabel(tr("set_game_deals_mode_hint"),
                                           self.game_deals_options)
        self.game_deals_mode_hint.setObjectName("gameDealsModeHint")
        self.game_deals_mode_hint.setWordWrap(True)
        options_layout.addWidget(self.game_deals_mode_hint)
        provider_names = {url: name for kind, url, name in BUILTIN_SOURCES
                          if kind == "game_deals"}
        selected_providers = set(SETTINGS.get(
            "game_deals_providers", DEFAULTS["game_deals_providers"]))
        self.game_deal_provider_checks: dict[str, QCheckBox] = {}
        for provider in GAME_DEALS_PROVIDERS:
            check = QCheckBox(provider_names[GAME_DEALS_PROVIDER_URLS[provider]],
                              self.game_deals_options)
            check.setObjectName(f"gameDealProvider{provider.title()}CheckBox")
            check.setChecked(provider in selected_providers)
            check.toggled.connect(self._update_game_deals_controls)
            options_layout.addWidget(check)
            self.game_deal_provider_checks[provider] = check

        self.cheapshark_all_stores_check = QCheckBox(
            tr("set_game_deals_all_stores"), self.game_deals_options)
        self.cheapshark_all_stores_check.setObjectName("cheapsharkAllStoresCheckBox")
        self.cheapshark_all_stores_check.setChecked(self._game_deal_stores_value is None)
        self.cheapshark_all_stores_check.toggled.connect(self._update_game_deals_controls)
        options_layout.addWidget(self.cheapshark_all_stores_check)
        self.cheapshark_stores_hint = QLabel(tr("set_game_deals_stores_hint"),
                                             self.game_deals_options)
        self.cheapshark_stores_hint.setObjectName("cheapsharkStoresHint")
        self.cheapshark_stores_hint.setWordWrap(True)
        options_layout.addWidget(self.cheapshark_stores_hint)
        self.cheapshark_stores_list = QListWidget(self.game_deals_options)
        self.cheapshark_stores_list.setObjectName("cheapsharkStoresList")
        self.cheapshark_stores_list.setMinimumHeight(120)
        options_layout.addWidget(self.cheapshark_stores_list, 1)
        stores_row = QHBoxLayout()
        self.cheapshark_stores_status = QLabel(self.game_deals_options)
        self.cheapshark_stores_status.setObjectName("cheapsharkStoresStatus")
        self.cheapshark_stores_status.setWordWrap(True)
        stores_row.addWidget(self.cheapshark_stores_status, 1)
        self.cheapshark_stores_reload = QPushButton(
            tr("set_game_deals_load_stores"), self.game_deals_options)
        self.cheapshark_stores_reload.setObjectName("cheapsharkStoresReloadButton")
        self.cheapshark_stores_reload.clicked.connect(self._load_game_deal_stores)
        stores_row.addWidget(self.cheapshark_stores_reload)
        options_layout.addLayout(stores_row)
        sources_layout.addWidget(self.game_deals_options)
        sources_layout.addStretch()
        self._update_game_deals_controls()

        youtube = QWidget(self.stack)
        youtube.setObjectName("youtubeSettingsTab")
        youtube_layout = QVBoxLayout(youtube)
        self.ignore_shorts_check = QCheckBox(tr("set_ignore_shorts"), youtube)
        self.ignore_shorts_check.setObjectName("ignoreShortsCheckBox")
        self.ignore_shorts_check.setChecked(bool(SETTINGS.get("youtube_ignore_shorts", False)))
        youtube_layout.addWidget(self.ignore_shorts_check)
        shorts_hint = QLabel(tr("set_ignore_shorts_hint"), youtube)
        shorts_hint.setObjectName("ignoreShortsHint")
        shorts_hint.setWordWrap(True)
        youtube_layout.addWidget(shorts_hint)
        youtube_layout.addStretch()


        # --- Articles, tags, rules and storage ---
        articles = QWidget(self.stack)
        articles.setObjectName("articlesSettingsTab")
        articles_form = QFormLayout(articles)
        articles_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.article_sort_combo = QComboBox(articles)
        self.article_sort_combo.setObjectName("articleSortComboBox")
        for value, label in (("date_desc", "sort_date_desc"), ("date_asc", "sort_date_asc"),
                             ("source", "sort_source"), ("title", "sort_title"),
                             ("unread_first", "sort_unread_first")):
            self.article_sort_combo.addItem(tr(label), value)
        self._select_data(self.article_sort_combo,
                          SETTINGS.get("article_sort", "date_desc"), "date_desc")
        articles_form.addRow(tr("set_article_sort"), self.article_sort_combo)
        self.article_group_combo = QComboBox(articles)
        self.article_group_combo.setObjectName("articleGroupComboBox")
        for value, label in (("none", "group_none"), ("date", "group_date"),
                             ("source", "group_source")):
            self.article_group_combo.addItem(tr(label), value)
        self._select_data(self.article_group_combo,
                          SETTINGS.get("article_group", "none"), "none")
        articles_form.addRow(tr("set_article_group"), self.article_group_combo)
        self.search_full_text_check = QCheckBox(tr("set_search_full_text"), articles)
        self.search_full_text_check.setObjectName("searchFullTextCheckBox")
        self.search_full_text_check.setChecked(bool(SETTINGS.get("search_full_text", True)))
        articles_form.addRow(self.search_full_text_check)
        self.article_search_check = QCheckBox(tr("set_article_search"), articles)
        self.article_search_check.setObjectName("articleSearchCheckBox")
        self.article_search_check.setChecked(bool(SETTINGS.get("article_search_enabled", True)))
        articles_form.addRow(self.article_search_check)
        self.daily_digest_check = QCheckBox(tr("set_daily_digest"), articles)
        self.daily_digest_check.setObjectName("dailyDigestCheckBox")
        self.daily_digest_check.setChecked(bool(SETTINGS.get("daily_digest_enabled", True)))
        self.daily_digest_check.toggled.connect(self._update_digest_controls)
        articles_form.addRow(self.daily_digest_check)
        self.daily_digest_time_edit = QTimeEdit(articles)
        self.daily_digest_time_edit.setObjectName("dailyDigestTimeEdit")
        self.daily_digest_time_edit.setDisplayFormat("HH:mm")
        digest_time = QTime.fromString(str(SETTINGS.get("daily_digest_time", "08:00")), "HH:mm")
        self.daily_digest_time_edit.setTime(digest_time if digest_time.isValid() else QTime(8, 0))
        articles_form.addRow(tr("set_daily_digest_time"), self.daily_digest_time_edit)
        self._update_digest_controls()
        self.auto_mark_read_check = QCheckBox(tr("set_auto_mark_read"), articles)
        self.auto_mark_read_check.setObjectName("autoMarkReadCheckBox")
        self.auto_mark_read_check.setChecked(bool(SETTINGS.get("auto_mark_read_on_scroll", False)))
        articles_form.addRow(self.auto_mark_read_check)
        self.cross_feed_dedup_check = QCheckBox(tr("set_cross_feed_dedup"), articles)
        self.cross_feed_dedup_check.setObjectName("crossFeedDedupCheckBox")
        self.cross_feed_dedup_check.setChecked(bool(SETTINGS.get("cross_feed_dedup", False)))
        articles_form.addRow(self.cross_feed_dedup_check)
        self.retention_days_spin = QSpinBox(articles)
        self.retention_days_spin.setObjectName("retentionDaysSpinBox")
        self._bind_spin(self.retention_days_spin, "retention_days")
        articles_form.addRow(tr("set_retention_days"), self.retention_days_spin)
        self.retention_max_spin = QSpinBox(articles)
        self.retention_max_spin.setObjectName("retentionMaxPerSourceSpinBox")
        self._bind_spin(self.retention_max_spin, "retention_max_per_source")
        articles_form.addRow(tr("set_retention_max"), self.retention_max_spin)
        self.retention_preserve_bookmarks_check = QCheckBox(
            tr("set_retention_preserve_bookmarks"), articles)
        self.retention_preserve_bookmarks_check.setObjectName("retentionPreserveBookmarksCheckBox")
        self.retention_preserve_bookmarks_check.setChecked(
            bool(SETTINGS.get("retention_preserve_bookmarks", True)))
        articles_form.addRow(self.retention_preserve_bookmarks_check)
        self.rules_button = QPushButton(tr("rules_title"), articles)
        self.rules_button.setObjectName("rulesButton")
        self.rules_button.clicked.connect(self.rules_requested)
        articles_form.addRow(self.rules_button)
        self.tags_button = QPushButton(tr("tags_title"), articles)
        self.tags_button.setObjectName("tagsButton")
        self.tags_button.clicked.connect(self.tags_requested)
        articles_form.addRow(self.tags_button)

        # --- Service / maintenance (tab 6) ---
        service = QWidget(self.stack)
        service.setObjectName("serviceSettingsTab")
        service_layout = QVBoxLayout(service)

        self.backup_hint = QLabel(tr("backup_hint"), service)
        self.backup_hint.setWordWrap(True)
        service_layout.addWidget(self.backup_hint)
        self.backup_button = QPushButton(tr("set_backup"), service)
        self.backup_button.setObjectName("backupDatabaseButton")
        self.backup_button.clicked.connect(self.backup_requested)
        service_layout.addWidget(self.backup_button)
        self.restore_button = QPushButton(tr("set_restore"), service)
        self.restore_button.setObjectName("restoreDatabaseButton")
        self.restore_button.clicked.connect(self.restore_requested)
        service_layout.addWidget(self.restore_button)

        self.auto_backup_check = QCheckBox(tr("set_auto_backup"), service)
        self.auto_backup_check.setObjectName("autoBackupCheckBox")
        self.auto_backup_check.setChecked(bool(SETTINGS.get("auto_backup_enabled", False)))
        service_layout.addWidget(self.auto_backup_check)
        self.auto_backup_interval_spin = QSpinBox(service)
        self.auto_backup_interval_spin.setObjectName("autoBackupIntervalSpinBox")
        self._bind_spin(self.auto_backup_interval_spin, "auto_backup_interval_days")
        service_layout.addWidget(QLabel(tr("set_auto_backup_interval"), service))
        service_layout.addWidget(self.auto_backup_interval_spin)
        self.auto_backup_keep_spin = QSpinBox(service)
        self.auto_backup_keep_spin.setObjectName("autoBackupKeepSpinBox")
        self._bind_spin(self.auto_backup_keep_spin, "auto_backup_keep")
        service_layout.addWidget(QLabel(tr("set_auto_backup_keep"), service))
        service_layout.addWidget(self.auto_backup_keep_spin)

        opml_hint = QLabel(tr("set_opml_backup_hint"), service)
        opml_hint.setObjectName("opmlBackupHint")
        opml_hint.setWordWrap(True)
        service_layout.addWidget(opml_hint)
        self.opml_backup_check = QCheckBox(tr("set_opml_backup"), service)
        self.opml_backup_check.setObjectName("opmlBackupCheckBox")
        self.opml_backup_check.setChecked(bool(SETTINGS.get("opml_backup_enabled", False)))
        service_layout.addWidget(self.opml_backup_check)
        self.opml_backup_interval_spin = QSpinBox(service)
        self.opml_backup_interval_spin.setObjectName("opmlBackupIntervalSpinBox")
        self._bind_spin(self.opml_backup_interval_spin, "opml_backup_interval_days")
        service_layout.addWidget(QLabel(tr("set_opml_backup_interval"), service))
        service_layout.addWidget(self.opml_backup_interval_spin)
        self.opml_backup_keep_spin = QSpinBox(service)
        self.opml_backup_keep_spin.setObjectName("opmlBackupKeepSpinBox")
        self._bind_spin(self.opml_backup_keep_spin, "opml_backup_keep")
        service_layout.addWidget(QLabel(tr("set_opml_backup_keep"), service))
        service_layout.addWidget(self.opml_backup_keep_spin)

        self.cache_max_age_days_spin = QSpinBox(service)
        self.cache_max_age_days_spin.setObjectName("cacheMaxAgeDaysSpinBox")
        self._bind_spin(self.cache_max_age_days_spin, "cache_max_age_days")
        service_layout.addWidget(QLabel(tr("cache_max_age_days"), service))
        service_layout.addWidget(self.cache_max_age_days_spin)
        self.log_max_size_mb_spin = QSpinBox(service)
        self.log_max_size_mb_spin.setObjectName("logMaxSizeMbSpinBox")
        self._bind_spin(self.log_max_size_mb_spin, "log_max_size_mb")
        service_layout.addWidget(QLabel(tr("log_max_size_mb"), service))
        service_layout.addWidget(self.log_max_size_mb_spin)

        self.transfer_hint = QLabel(tr("settings_transfer_hint"), service)
        self.transfer_hint.setObjectName("settingsTransferHint")
        self.transfer_hint.setWordWrap(True)
        service_layout.addWidget(self.transfer_hint)
        self.export_settings_button = QPushButton(tr("set_export_settings"), service)
        self.export_settings_button.setObjectName("exportSettingsButton")
        self.export_settings_button.clicked.connect(self._export_settings)
        service_layout.addWidget(self.export_settings_button)
        self.import_settings_button = QPushButton(tr("set_import_settings"), service)
        self.import_settings_button.setObjectName("importSettingsButton")
        self.import_settings_button.clicked.connect(self._import_settings)
        service_layout.addWidget(self.import_settings_button)

        self.reset_hint = QLabel(tr("settings_reset_hint"), service)
        self.reset_hint.setObjectName("settingsResetHint")
        self.reset_hint.setWordWrap(True)
        service_layout.addWidget(self.reset_hint)
        self.reset_db_button = QPushButton(tr("set_reset_db"), service)
        self.reset_db_button.setObjectName("resetDbButton")
        self.reset_db_button.clicked.connect(self.reset_db_requested)
        service_layout.addWidget(self.reset_db_button)
        self.reset_settings_button = QPushButton(tr("set_reset_settings"), service)
        self.reset_settings_button.setObjectName("resetSettingsButton")
        self.reset_settings_button.clicked.connect(self._reset_settings)
        service_layout.addWidget(self.reset_settings_button)
        self.reset_all_button = QPushButton(tr("set_reset_all"), service)
        self.reset_all_button.setObjectName("resetAllButton")
        self.reset_all_button.clicked.connect(self.reset_all_requested)
        service_layout.addWidget(self.reset_all_button)

        self.clear_cache_button = QPushButton(tr("set_clear_cache"), service)
        self.clear_cache_button.setObjectName("clearCacheButton")
        self.clear_cache_button.clicked.connect(self._clear_cache)
        service_layout.addWidget(self.clear_cache_button)

        self.shortcut_button = QPushButton(tr("set_shortcut"), service)
        self.shortcut_button.setObjectName("createShortcutButton")
        self.shortcut_button.clicked.connect(self.shortcut_requested)
        service_layout.addWidget(self.shortcut_button)

        self.draft_hint = QLabel(service)
        self.draft_hint.setObjectName("settingsDraftHint")
        self.draft_hint.setWordWrap(True)
        service_layout.addWidget(self.draft_hint)
        service_layout.addStretch()

        # Configurable table-column tabs are appended to keep existing indexes stable.
        columns = QWidget(self.stack)
        columns.setObjectName("sourceColumnsSettingsTab")
        columns_layout = QVBoxLayout(columns)
        columns_hint = QLabel(tr("set_source_columns_hint"), columns)
        columns_hint.setObjectName("sourceColumnsHint")
        columns_hint.setWordWrap(True)
        columns_layout.addWidget(columns_hint)
        stored_columns = SETTINGS.get("source_columns", list(DEFAULT_SOURCE_COLUMNS))
        if not valid_source_columns(stored_columns):
            stored_columns = list(DEFAULT_SOURCE_COLUMNS)
        self.source_column_checks: list[QCheckBox] = []
        for index, (key, _label_key) in enumerate(SOURCE_COLUMNS):
            check = QCheckBox(tr(f"set_column_{key}"), columns)
            check.setObjectName(f"sourceColumn{key.title()}Check")
            check.setChecked(bool(stored_columns[index]))
            if index == NAME_COLUMN:
                check.setChecked(True)
                check.setEnabled(False)
                set_tooltip(check, tr("set_column_name_required"))
            columns_layout.addWidget(check)
            self.source_column_checks.append(check)
        columns_layout.addStretch()

        article_columns = QWidget(self.stack)
        article_columns.setObjectName("articleColumnsSettingsTab")
        article_columns_layout = QVBoxLayout(article_columns)
        article_columns_hint = QLabel(tr("set_article_columns_hint"), article_columns)
        article_columns_hint.setObjectName("articleColumnsHint")
        article_columns_hint.setWordWrap(True)
        article_columns_layout.addWidget(article_columns_hint)
        stored_article_columns = SETTINGS.get(
            "article_columns", list(DEFAULT_ARTICLE_COLUMNS))
        if not valid_article_columns(stored_article_columns):
            stored_article_columns = list(DEFAULT_ARTICLE_COLUMNS)
        self.article_column_checks: list[QCheckBox] = []
        for index, (key, label_key) in enumerate(ARTICLE_COLUMNS):
            check = QCheckBox(tr(label_key), article_columns)
            check.setObjectName(f"articleColumn{key.title()}Check")
            check.setChecked(bool(stored_article_columns[index]))
            if index == TITLE_COLUMN:
                check.setChecked(True)
                check.setEnabled(False)
                set_tooltip(check, tr("set_article_title_required"))
            article_columns_layout.addWidget(check)
            self.article_column_checks.append(check)
        article_columns_layout.addStretch()

        contact = QWidget(self.stack)
        contact.setObjectName("contactSettingsTab")
        contact_layout = QVBoxLayout(contact)
        contact_heading = QLabel(tr("tab_contact"), contact)
        contact_heading.setObjectName("heading")
        contact_layout.addWidget(contact_heading)
        contact_hint = QLabel(tr("contact_text"), contact)
        contact_hint.setObjectName("contactHint")
        contact_hint.setWordWrap(True)
        contact_layout.addWidget(contact_hint)
        self.author_site_button = QPushButton(AUTHOR_URL, contact)
        self.author_site_button.setObjectName("authorWebsiteButton")
        self.author_site_button.clicked.connect(lambda: open_http_url(QUrl(AUTHOR_URL)))
        contact_layout.addWidget(self.author_site_button)
        contact_layout.addStretch()

        source_code = QWidget(self.stack)
        source_code.setObjectName("sourceCodeSettingsTab")
        source_code_layout = QVBoxLayout(source_code)
        source_code_heading = QLabel(tr("source_code_title"), source_code)
        source_code_heading.setObjectName("heading")
        source_code_layout.addWidget(source_code_heading)
        source_code_hint = QLabel(tr("source_code_text"), source_code)
        source_code_hint.setObjectName("sourceCodeHint")
        source_code_hint.setWordWrap(True)
        source_code_layout.addWidget(source_code_hint)
        self.source_code_button = QPushButton(SOURCE_CODE_URL, source_code)
        self.source_code_button.setObjectName("sourceCodeButton")
        self.source_code_button.clicked.connect(
            lambda: open_http_url(QUrl(SOURCE_CODE_URL)))
        source_code_layout.addWidget(self.source_code_button)
        source_code_layout.addStretch()

        about = QWidget(self.stack)
        about.setObjectName("aboutSettingsTab")
        about_layout = QVBoxLayout(about)
        about_heading = QLabel(tr("tab_about"), about)
        about_heading.setObjectName("heading")
        about_layout.addWidget(about_heading)
        self.about_description = QLabel(tr("about_description"), about)
        self.about_description.setObjectName("aboutDescription")
        self.about_description.setWordWrap(True)
        about_layout.addWidget(self.about_description)
        self.about_version_label = QLabel(tr("about_version", version=APP_VERSION), about)
        self.about_version_label.setObjectName("aboutVersionLabel")
        about_layout.addWidget(self.about_version_label)
        about_layout.addStretch()

        # --- Eight thematic pages instead of fourteen tiny tabs ---
        interface_page = self._settings_page(
            "interfaceSettingsPage",
            self._settings_group(tr("settings_group_appearance"), interface,
                                 "appearanceGroup"),
            self._settings_group(tr("tab_typography"), self.typography_editor,
                                 "typographyGroup"),
        )
        notifications_page = self._settings_page(
            "notificationSettingsPage",
            self._settings_group(tr("tab_notifications"), notifications,
                                 "notificationsGroup"),
            self._settings_group(tr("tab_sounds"), sounds, "soundsGroup"),
        )
        sources_page = self._settings_page(
            "sourcesSettingsPage",
            sources,
            self._settings_group(tr("tab_youtube"), youtube, "youtubeGroup"),
            self._settings_group(tr("tab_source_columns"), columns,
                                 "sourceColumnsGroup"),
        )
        articles_page = self._settings_page(
            "articlesSettingsPage",
            articles,
            self._settings_group(tr("tab_article_columns"), article_columns,
                                 "articleColumnsGroup"),
        )
        about_page = self._settings_page(
            "aboutSettingsPage",
            about,
            contact,
            source_code,
        )

        self._add_settings_page(tr("tab_general"), general)
        self._add_settings_page(tr("tab_interface"), interface_page)
        self._add_settings_page(tr("tab_notifications"), notifications_page)
        sources_scroll = self._add_settings_page(tr("tab_sources"), sources_page)
        self._add_settings_page(tr("tab_network"), network)
        self._add_settings_page(tr("tab_articles"), articles_page)
        self._add_settings_page(tr("tab_service"), service)
        self._add_settings_page(tr("tab_about"), about_page)
        self._sources_page_index = self.stack.indexOf(sources_scroll)

        self.tabs_list.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.stack.currentChanged.connect(self._on_settings_page_changed)
        self.tabs_list.setCurrentRow(0)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        self.buttons.setObjectName("settingsButtons")
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr("btn_save"))
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("btn_cancel"))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        tab_position_row = QHBoxLayout()
        tab_position_row.addWidget(QLabel(tr("set_tab_position"), self))
        self.tab_position_combo = QComboBox(self)
        self.tab_position_combo.setObjectName("tabPositionComboBox")
        self.tab_position_combo.addItem(tr("tab_position_top"), "top")
        self.tab_position_combo.addItem(tr("tab_position_left"), "left")
        current = str(SETTINGS.get("settings_tab_position", "top"))
        index = self.tab_position_combo.findData(current)
        self.tab_position_combo.setCurrentIndex(index if index >= 0 else 0)
        self.tab_position_combo.currentIndexChanged.connect(self._on_tab_position_changed)
        tab_position_row.addWidget(self.tab_position_combo)
        tab_position_row.addStretch()
        layout = QVBoxLayout(self)
        layout.addLayout(tab_position_row)

        self.content_layout = QGridLayout()
        self.content_layout.addWidget(self.tabs_list, 0, 0)
        self.content_layout.addWidget(self.stack, 1, 0)
        self.content_layout.setRowStretch(1, 1)
        layout.addLayout(self.content_layout)
        layout.addWidget(self.buttons)

        self._apply_tab_position()
        self._fit_tab_bar()

    def _add_settings_page(self, title: str, page: QWidget) -> QScrollArea:
        """Add a page inside its own scroll area so short pages stay compact."""
        scroll = QScrollArea(self.stack)
        scroll.setObjectName("settingsStackScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        self.tabs_list.addItem(title)
        self.stack.addWidget(scroll)
        return scroll

    def page_index(self, widget: QWidget) -> int:
        """Return the stack page containing *widget* (pages may be merged)."""
        for index in range(self.stack.count()):
            page = self.stack.widget(index)
            if isinstance(page, QScrollArea):
                page = page.widget()
            if page is not None and (page is widget or page.isAncestorOf(widget)):
                return index
        return -1

    def _settings_group(self, title: str, content: QWidget,
                        object_name: str = "") -> QGroupBox:
        """Wrap an existing settings block in a titled card."""
        box = QGroupBox(title, self.stack)
        if object_name:
            box.setObjectName(object_name)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)
        if content.layout() is not None:
            content.layout().setContentsMargins(0, 0, 0, 0)
        layout.addWidget(content)
        return box

    def _settings_page(self, object_name: str, *children: QWidget) -> QWidget:
        """Build a merged settings page from existing blocks."""
        page = QWidget(self.stack)
        page.setObjectName(object_name)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(12)
        for child in children:
            if child.layout() is not None:
                child.layout().setContentsMargins(0, 0, 0, 0)
            layout.addWidget(child)
        layout.addStretch()
        return page

    def _tab_position(self) -> str:
        data = self.tab_position_combo.currentData()
        return data if data in ("top", "left") else "top"

    def _apply_tab_position(self) -> None:
        """Place the section list above (top) or beside (left) the pages."""
        left = self._tab_position() == "left"
        self.tabs_list.setProperty("left", left)
        self.stack.setProperty("left", left)
        self.content_layout.removeWidget(self.tabs_list)
        self.content_layout.removeWidget(self.stack)
        if left:
            self.tabs_list.setFlow(QListView.Flow.TopToBottom)
            self.tabs_list.setWrapping(False)
            self.tabs_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            item_width = max(
                (self.tabs_list.sizeHintForIndex(
                    self.tabs_list.model().index(row, 0)).width()
                 for row in range(self.tabs_list.count())),
                default=0,
            )
            self.tabs_list.setFixedWidth(max(150, item_width + 32))
            # Release the fixed height that top-flow wrapping may have set.
            self.tabs_list.setMinimumHeight(0)
            self.tabs_list.setMaximumHeight(16777215)
            self.content_layout.addWidget(self.tabs_list, 0, 0, Qt.AlignmentFlag.AlignTop)
            self.content_layout.addWidget(self.stack, 0, 1)
            self.content_layout.setColumnStretch(0, 0)
            self.content_layout.setColumnStretch(1, 1)
            self.content_layout.setRowStretch(0, 1)
            self.content_layout.setRowStretch(1, 0)
        else:
            self.tabs_list.setFlow(QListView.Flow.LeftToRight)
            self.tabs_list.setWrapping(True)
            self.tabs_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.tabs_list.setMinimumWidth(0)
            self.tabs_list.setMaximumWidth(16777215)
            self.content_layout.addWidget(self.tabs_list, 0, 0)
            self.content_layout.addWidget(self.stack, 1, 0)
            self.content_layout.setColumnStretch(0, 1)
            self.content_layout.setColumnStretch(1, 0)
            self.content_layout.setRowStretch(0, 0)
            self.content_layout.setRowStretch(1, 1)
        for widget in (self.tabs_list, self.stack):
            style = widget.style()
            style.unpolish(widget)
            style.polish(widget)
            widget.update()

    def _on_tab_position_changed(self) -> None:
        self._apply_tab_position()
        if self._tab_position() != "left":
            self._fit_tab_bar()

    def _tab_widths(self) -> list[int]:
        widths = []
        for row in range(self.tabs_list.count()):
            index = self.tabs_list.model().index(row, 0)
            widths.append(self.tabs_list.sizeHintForIndex(index).width()
                          + self.tabs_list.spacing())
        return widths

    def _update_tab_bar_height(self, available: int) -> None:
        """Grow the wrapped tab strip to as many rows as it actually needs."""
        rows, line = 1, 0
        for width in self._tab_widths():
            if line and line + width > available:
                rows += 1
                line = 0
            line += width
        item_height = self.tabs_list.sizeHintForIndex(
            self.tabs_list.model().index(0, 0)).height()
        self.tabs_list.setFixedHeight(max(40, item_height * rows + 10))

    def _fit_tab_bar(self) -> None:
        """Keep the dialog compact: top tabs wrap instead of growing forever."""
        if self._tab_position() == "left":
            return
        needed = sum(self._tab_widths()) + 96
        max_width = 1100
        screen = self.screen()
        if screen is not None:
            max_width = min(max_width, max(820, screen.availableGeometry().width() - 80))
        target = max(self.width(), min(needed, max_width))
        if target > self.width():
            self.resize(target, max(self.height(), self.sizeHint().height()))
        self._update_tab_bar_height(max(240, self.width() - 48))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if (hasattr(self, "tab_position_combo") and self._tab_position() != "left"
                and hasattr(self, "tabs_list")):
            self._update_tab_bar_height(max(240, self.width() - 48))

    # -- browser -------------------------------------------------------------
    def _on_browser_activated(self, index: int) -> None:
        if self.browser_combo.itemData(index) != "__choose__":
            self._last_browser_index = index
            return
        previous_index = self._last_browser_index
        filename, _ = QFileDialog.getOpenFileName(
            self, tr("browser_choose"), "",
            tr("browser_filter_programs") if sys.platform == "win32" else "",
            options=QFileDialog.Option.DontUseNativeDialog)
        if not filename:
            if 0 <= previous_index < self.browser_combo.count():
                self.browser_combo.setCurrentIndex(previous_index)
            else:
                self.browser_combo.setCurrentIndex(self.browser_combo.findData("system"))
            return
        choose_index = self.browser_combo.findData("__choose__")
        custom_index = -1
        for i in range(self.browser_combo.count()):
            data = self.browser_combo.itemData(i)
            if data not in ("system", "__choose__"):
                custom_index = i
                break
        if custom_index >= 0:
            self.browser_combo.setItemText(custom_index, filename)
            self.browser_combo.setItemData(custom_index, filename)
        else:
            self.browser_combo.insertItem(max(0, choose_index), filename, filename)
            custom_index = self.browser_combo.findData(filename)
        self.browser_combo.setCurrentIndex(custom_index)

    def _browser_value(self) -> str:
        data = self.browser_combo.currentData()
        if data in (None, "__choose__"):
            return "system"
        return str(data)

    # -- transfer/reset helpers ----------------------------------------------
    def _export_settings(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self, tr("set_export_settings"), "koala-settings.json", tr("json_filter"),
            options=QFileDialog.Option.DontUseNativeDialog |
                    QFileDialog.Option.DontConfirmOverwrite)
        if not filename:
            return
        path = Path(filename)
        if not path.suffix:
            path = path.with_suffix(".json")
        try:
            SETTINGS.export_to(path)
        except SettingsTransferError as exc:
            QMessageBox.critical(self, tr("error_title"), tr(str(exc)))
            return
        QMessageBox.information(self, tr("set_export_settings"), tr("settings_exported", path=str(path)))

    def _import_settings(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self, tr("set_import_settings"), "", tr("json_filter"),
            options=QFileDialog.Option.DontUseNativeDialog)
        if not filename:
            return
        try:
            values = read_settings_import(filename)
        except SettingsTransferError as exc:
            QMessageBox.critical(self, tr("error_title"), tr(str(exc)))
            return
        reply = QMessageBox.question(
            self, tr("set_import_settings"), tr("settings_import_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._preview_values(values, "import")

    def _reset_settings(self) -> None:
        reply = QMessageBox.question(
            self, tr("set_reset_settings"), tr("settings_reset_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            self._preview_values(default_settings_values(), "reset")

    def _clear_cache(self) -> None:
        """Remove outdated cached images and browser caches in the background (TZ 10.11)."""
        if self._cache_cleaning:
            return
        self._cache_cleaning = True
        self.clear_cache_button.setEnabled(False)
        default = default_for("cache_max_age_days")
        low, high = range_for("cache_max_age_days")
        try:
            max_age_days = int(SETTINGS.get("cache_max_age_days", default))
        except (TypeError, ValueError, OverflowError):
            max_age_days = default
        max_age_days = max(low, min(max_age_days, high))
        worker = CacheCleanWorker(paths.IMAGES_CACHE, max_age_days, self,
                                  browser_directory=paths.WEBENGINE_CACHE)
        worker.done.connect(self._cache_cleaned)
        worker.finished.connect(worker.deleteLater)
        self._cache_clean_worker = worker
        worker.start()

    def _cache_cleaned(self, deleted: int) -> None:
        self._cache_cleaning = False
        self._cache_clean_worker = None
        self.clear_cache_button.setEnabled(True)
        if self.isVisible():
            QMessageBox.information(
                self, tr("set_clear_cache"), tr("cache_cleaned", n=deleted))

    def accept(self) -> None:
        if self._cache_cleaning:
            QMessageBox.information(self, tr("set_clear_cache"), tr("cache_cleanup_busy"))
            return
        super().accept()

    def reject(self) -> None:
        if self._cache_cleaning:
            QMessageBox.information(self, tr("set_clear_cache"), tr("cache_cleanup_busy"))
            return
        super().reject()

    def _field_specs(self) -> dict[str, tuple[Callable[[], object],
                                              Callable[[object], None], bool]]:
        """Widget-backed settings in one place.

        ``values()`` reads the getters and ``_preview_values()`` calls the
        setters, so a new control is registered once instead of keeping two
        parallel key -> widget maps in sync.
        """
        specs: dict[str, tuple[Callable[[], object], Callable[[object], None], bool]] = {}

        def combo(key: str, widget: QComboBox, local: bool = False) -> None:
            specs[key] = (
                widget.currentData,
                lambda value, w=widget: self._select_data(w, value, w.itemData(0)),
                local,
            )

        def spin(key: str, widget: QSpinBox, local: bool = False) -> None:
            specs[key] = (
                widget.value,
                lambda value, w=widget: self._set_spin_value(w, value, w.value()),
                local,
            )

        def check(key: str, widget: QCheckBox, local: bool = False) -> None:
            specs[key] = (
                widget.isChecked,
                lambda value, w=widget: w.setChecked(bool(value)),
                local,
            )

        def text(key: str, widget: QLineEdit, local: bool = False) -> None:
            specs[key] = (
                widget.text,
                lambda value, w=widget: w.setText(str(value or "")),
                local,
            )

        def color(key: str, widget: ColorPalettePicker) -> None:
            specs[key] = (
                widget.color,
                lambda value, w=widget: w.setColor(str(value)),
                False,
            )

        def custom(key: str, getter: Callable[[], object],
                   setter: Callable[[object], None], local: bool = False) -> None:
            specs[key] = (getter, setter, local)

        combo("language", self.language_combo)
        combo("theme", self.theme_combo)
        color("accent", self.accent_palette)
        color("base_color", self.base_palette)
        color("ok_color", self.ok_palette)
        color("error_color", self.error_palette)
        color("separator_color", self.separator_palette)
        color("article_selection_color", self.article_selection_palette)
        for role in FONT_ROLE_KEYS:
            custom(f"fonts.{role}",
                   lambda role=role: self.typography_editor.role_value(role),
                   lambda value, role=role: self.typography_editor.set_role(role, value))
        combo("unread_counter_mode", self.unread_counter_combo)
        combo("article_sort", self.article_sort_combo)
        combo("article_group", self.article_group_combo)
        check("search_full_text", self.search_full_text_check)
        check("article_search_enabled", self.article_search_check)
        check("daily_digest_enabled", self.daily_digest_check)
        custom("daily_digest_time",
               lambda: self.daily_digest_time_edit.time().toString("HH:mm"),
               self._set_daily_digest_time)
        check("auto_mark_read_on_scroll", self.auto_mark_read_check)
        check("cross_feed_dedup", self.cross_feed_dedup_check)
        spin("retention_days", self.retention_days_spin)
        spin("retention_max_per_source", self.retention_max_spin)
        check("retention_preserve_bookmarks", self.retention_preserve_bookmarks_check)
        check("auto_backup_enabled", self.auto_backup_check)
        spin("auto_backup_interval_days", self.auto_backup_interval_spin)
        spin("auto_backup_keep", self.auto_backup_keep_spin)
        check("opml_backup_enabled", self.opml_backup_check)
        spin("opml_backup_interval_days", self.opml_backup_interval_spin)
        spin("opml_backup_keep", self.opml_backup_keep_spin)
        spin("cache_max_age_days", self.cache_max_age_days_spin)
        spin("log_max_size_mb", self.log_max_size_mb_spin)
        check("show_tooltips", self.show_tooltips_check)
        check("load_images", self.load_images_check)
        spin("check_interval_min", self.check_interval_min_spin)
        spin("max_parallel_checks", self.max_parallel_checks_spin)
        combo("startup_check_mode", self.startup_check_mode_combo)
        check("fetch_full_text", self.fetch_full_text_check)
        check("twitch_drops_enabled", self.twitch_drops_check)
        check("game_deals_enabled", self.game_deals_check)
        combo("game_deals_import_mode", self.game_deals_mode_combo)
        custom("game_deals_providers",
               lambda: [provider for provider, check_widget
                        in self.game_deal_provider_checks.items()
                        if check_widget.isChecked()],
               self._set_game_deal_providers)
        custom("game_deals_cheapshark_stores",
               self._selected_game_deal_stores,
               self._set_game_deal_stores)
        check("minimize_to_tray", self.minimize_to_tray_check)
        check("close_to_tray", self.close_to_tray_check)
        check("start_minimized", self.start_minimized_check)
        check("youtube_ignore_shorts", self.ignore_shorts_check)
        custom("source_columns",
               lambda: [check_widget.isChecked()
                        for check_widget in self.source_column_checks],
               lambda value: self._set_column_checks(
                   self.source_column_checks, value, valid_source_columns))
        custom("article_columns",
               lambda: [check_widget.isChecked()
                        for check_widget in self.article_column_checks],
               lambda value: self._set_column_checks(
                   self.article_column_checks, value, valid_article_columns))
        custom("settings_tab_position", self._tab_position,
               lambda value: self._select_data(
                   self.tab_position_combo, value, self.tab_position_combo.itemData(0)))
        combo("notify.mode", self.notify_mode_combo)
        combo("notify.article_grouping", self.article_grouping_combo)
        combo("notify.game_deals_grouping", self.game_deals_grouping_combo)
        combo("notify.twitch_drops_grouping", self.twitch_drops_grouping_combo)
        spin("notify.duration_ms", self.notify_duration_spin)
        spin("notify.throttle_ms", self.notify_throttle_spin)
        spin("notify.individual_limit", self.notify_individual_limit_spin)
        check("notify.startup_grouped", self.notify_startup_grouped_check)
        check("notify.new_records", self.notify_new_records_check)
        check("notify.streams", self.notify_streams_check)
        check("notify.priority", self.notify_priority_check)
        check("notify.favorite_words", self.notify_favorite_words_check)
        check("notify.twitch_drops", self.notify_twitch_drops_check)
        check("notify.game_deals", self.notify_game_deals_check)
        check("notify.net_lost", self.notify_net_lost_check)
        check("notify.net_restored", self.notify_net_restored_check)
        custom("sounds.enabled", lambda: not self.silent_mode_check.isChecked(),
               lambda value: self.silent_mode_check.setChecked(not bool(value)))
        for category, combo_widget in self.sound_combos.items():
            specs[f"sounds.{category}"] = (
                combo_widget.currentData,
                lambda value, w=combo_widget: self._select_sound(w, value),
                False,
            )
            spin(f"sounds.{category}_volume", self.sound_volume_spins[category])
        custom("browser", self._browser_value, self._set_browser, True)
        check("autostart", self.autostart_check, True)
        check("offline_mode", self.offline_mode_check, True)
        check("proxy_enabled", self.proxy_enabled_check, True)
        text("proxy_url", self.proxy_url_edit, True)
        text("proxy_username", self.proxy_username_edit, True)
        text("proxy_password", self.proxy_password_edit, True)
        text("custom_user_agent", self.custom_user_agent_edit, True)
        return specs

    def _set_daily_digest_time(self, value: object) -> None:
        parsed = QTime.fromString(str(value), "HH:mm")
        self.daily_digest_time_edit.setTime(parsed if parsed.isValid() else QTime(8, 0))

    def _set_game_deal_providers(self, value: object) -> None:
        selected = set(value or ())
        for provider, check_widget in self.game_deal_provider_checks.items():
            check_widget.setChecked(provider in selected)

    def _set_game_deal_stores(self, value: object) -> None:
        self._game_deal_stores_value = list(value) if isinstance(value, list) else None
        self.cheapshark_all_stores_check.setChecked(self._game_deal_stores_value is None)
        if not self._game_deal_stores_loaded:
            return
        selected = set(self._game_deal_stores_value or [])
        catalog_ids = {self.cheapshark_stores_list.item(index).data(
            Qt.ItemDataRole.UserRole)
            for index in range(self.cheapshark_stores_list.count())}
        for store_id in sorted(selected - catalog_ids, key=int):
            item = QListWidgetItem(tr("set_game_deals_store_unknown", id=store_id))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setData(Qt.ItemDataRole.UserRole, store_id)
            self.cheapshark_stores_list.addItem(item)
        for index in range(self.cheapshark_stores_list.count()):
            item = self.cheapshark_stores_list.item(index)
            store_id = item.data(Qt.ItemDataRole.UserRole)
            item.setCheckState(Qt.CheckState.Checked
                               if self._game_deal_stores_value is None
                               or store_id in selected else Qt.CheckState.Unchecked)

    @staticmethod
    def _set_column_checks(checks: list[QCheckBox], value: object, validator) -> None:
        if validator(value):
            for check_widget, flag in zip(checks, value):
                check_widget.setChecked(flag)

    @staticmethod
    def _select_sound(combo: QComboBox, value: object) -> None:
        index = combo.findData(value)
        if index < 0:
            combo.addItem(tr("snd_unavailable", name=str(value)), value)
            index = combo.count() - 1
        combo.setCurrentIndex(index)

    def _set_browser(self, value: object) -> None:
        browser = str(value or "system")
        if browser == "system":
            index = self.browser_combo.findData("system")
            if index >= 0:
                self.browser_combo.setCurrentIndex(index)
            return
        index = self.browser_combo.findData(browser)
        if index < 0:
            choose_index = self.browser_combo.findData("__choose__")
            self.browser_combo.insertItem(max(0, choose_index), browser, browser)
            index = self.browser_combo.findData(browser)
        self.browser_combo.setCurrentIndex(index)

    def _preview_values(self, values: dict, reason: str) -> None:
        self._sound_preview.stop()
        self._draft_values.update(values)
        specs = self._field_specs()
        for key, value in values.items():
            spec = specs.get(key)
            if spec is not None:
                spec[1](value)
        self._update_game_deals_controls()
        self._update_digest_controls()
        self.backup_reason = reason
        self.draft_hint.setText(tr(f"settings_{reason}_preview"))
        # Two passes: the first adjustSize settles the final label widths, the
        # second recomputes the wrapped heights for those widths. The final
        # resize guarantees the dialog is never shorter than the layout
        # minimum, so preview hints can never stick out of the page.
        for _ in range(2):
            for hint in (self.backup_hint, self.transfer_hint, self.reset_hint, self.draft_hint):
                hint.setMinimumHeight(max(hint.heightForWidth(max(1, hint.width())),
                                          hint.sizeHint().height()))
            self.adjustSize()
        self.resize(max(self.width(), self.minimumSizeHint().width()),
                    max(self.height(), self.minimumSizeHint().height()))
        self._fit_tab_bar()

    def _update_digest_controls(self) -> None:
        self.daily_digest_time_edit.setEnabled(self.daily_digest_check.isChecked())

    def _game_deal_stores_allowed(self) -> bool:
        offline_check = getattr(self, "offline_mode_check", None)
        offline = bool(SETTINGS.get("offline_mode", False))
        if offline_check is not None and offline_check.isChecked():
            offline = True
        return (self.game_deals_check.isChecked()
                and self.game_deal_provider_checks["cheapshark"].isChecked()
                and not offline)

    def _update_game_deals_controls(self) -> None:
        enabled = self.game_deals_check.isChecked()
        self.game_deals_options.setEnabled(enabled)
        cheapshark = self.game_deal_provider_checks["cheapshark"].isChecked()
        all_stores = self.cheapshark_all_stores_check.isChecked()
        allowed = self._game_deal_stores_allowed()
        self.cheapshark_all_stores_check.setEnabled(enabled and cheapshark)
        self.cheapshark_stores_list.setEnabled(enabled and cheapshark and not all_stores)
        self.cheapshark_stores_reload.setEnabled(
            allowed and self._game_deal_stores_worker is None)
        if (allowed and self.stack.currentIndex() == self._sources_page_index
                and not self._game_deal_stores_attempted):
            self._load_game_deal_stores()

    def _on_settings_page_changed(self, index: int) -> None:
        if (index == self._sources_page_index and not self._game_deal_stores_attempted
                and self._game_deal_stores_worker is None
                and self._game_deal_stores_allowed()):
            self._load_game_deal_stores()

    def _load_game_deal_stores(self) -> None:
        if (self._game_deal_stores_worker is not None
                or not self._game_deal_stores_allowed()):
            return
        if self._game_deal_stores_loaded:
            self._game_deal_stores_value = self._selected_game_deal_stores()
        self._game_deal_stores_loaded = False
        self._game_deal_stores_attempted = True
        self.cheapshark_stores_list.clear()
        self.cheapshark_stores_status.setText(tr("set_game_deals_stores_loading"))
        worker = _GameDealStoresWorker(self)
        worker.done.connect(self._populate_game_deal_stores)
        worker.failed.connect(self._game_deal_stores_failed)
        worker.finished.connect(self._game_deal_stores_finished)
        worker.finished.connect(worker.deleteLater)
        self._game_deal_stores_worker = worker
        worker.start()
        self._update_game_deals_controls()

    def _populate_game_deal_stores(self, stores: dict[str, str]) -> None:
        if not stores:
            self._game_deal_stores_failed()
            return
        catalog = {str(store_id): str(name) for store_id, name in stores.items()}
        selected = set(self._game_deal_stores_value or [])
        for store_id in selected - set(catalog):
            catalog[store_id] = tr("set_game_deals_store_unknown", id=store_id)
        self.cheapshark_stores_list.clear()
        for store_id, name in sorted(catalog.items(), key=lambda entry: entry[1].casefold()):
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked
                               if self._game_deal_stores_value is None or store_id in selected
                               else Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, store_id)
            self.cheapshark_stores_list.addItem(item)
        self._game_deal_stores_loaded = True
        self.cheapshark_stores_status.setText(
            tr("set_game_deals_stores_loaded", n=len(catalog)))
        self._update_game_deals_controls()

    def _game_deal_stores_failed(self) -> None:
        self._game_deal_stores_loaded = False
        self.cheapshark_stores_status.setText(tr("set_game_deals_stores_error"))
        self._update_game_deals_controls()

    def _game_deal_stores_finished(self) -> None:
        if self._game_deal_stores_worker is self.sender():
            self._game_deal_stores_worker = None

    def _selected_game_deal_stores(self) -> list[str] | None:
        if self.cheapshark_all_stores_check.isChecked():
            return None
        if not self._game_deal_stores_loaded:
            return self._game_deal_stores_value
        selected = [item.data(Qt.ItemDataRole.UserRole)
                    for item in self.cheapshark_stores_list.findItems(
                        "*", Qt.MatchFlag.MatchWildcard)
                    if item.checkState() == Qt.CheckState.Checked]
        return sorted(selected, key=int)

    def _stop_game_deal_stores_worker(self) -> None:
        worker = self._game_deal_stores_worker
        if worker is None:
            return
        worker.cancel()
        worker.wait()
        if self._game_deal_stores_worker is worker:
            self._game_deal_stores_worker = None

    def _preview_sound(self, category: str) -> None:
        filename = self.sound_combos[category].currentData()
        volume = self.sound_volume_spins[category].value()
        self._sound_preview.stop()
        if not self._sound_preview.play(filename, volume):
            self._preview_failed(filename)

    def _preview_failed(self, _filename: str) -> None:
        QMessageBox.warning(self, tr("warning_title"), tr("snd_preview_error"))

    def done(self, result: int) -> None:
        self._sound_preview.stop()
        self._stop_game_deal_stores_worker()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._sound_preview.stop()
        self._stop_game_deal_stores_worker()
        super().closeEvent(event)

    @staticmethod
    def _select_data(combo: QComboBox, value: object, default: object) -> None:
        index = combo.findData(value)
        if index < 0:
            index = combo.findData(default)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _bind_spin(self, spin: QSpinBox, key: str) -> None:
        """Configure range and fallback value from the canonical setting metadata."""
        default = default_for(key)
        spin.setRange(*range_for(key))
        self._set_spin_value(spin, SETTINGS.get(key, default), default)

    @staticmethod
    def _set_spin_value(spin: QSpinBox, value: object, default: int) -> None:
        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            number = default
        spin.setValue(max(spin.minimum(), min(spin.maximum(), number)))

    def values(self) -> dict:
        preview = self.backup_reason in ("reset", "import")
        data = dict(self._draft_values)
        for key, (getter, _setter, local) in self._field_specs().items():
            if local and preview:
                continue
            data[key] = getter()
        return data
