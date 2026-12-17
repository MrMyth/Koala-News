from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
import weakref
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from PySide6.QtCore import (QByteArray, QEvent, QEventLoop, QItemSelectionModel, QMetaObject,
                            QRectF, QSignalBlocker, QStandardPaths, QThread,
                            Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import (QAction, QActionGroup, QBrush, QColor, QFont, QGuiApplication, QIcon,
                           QKeySequence, QPainter, QPalette, QPen, QPixmap, QTextCursor)
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QFileDialog, QFrame,
    QHeaderView, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMenu,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSplitter, QStyle,
    QStackedWidget, QStyledItemDelegate, QStyleOptionViewItem, QSystemTrayIcon, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.core import logger, paths
from app.core.article_columns import (
    ARTICLE_COLUMN_COUNT, ARTICLE_COLUMNS, DEFAULT_ARTICLE_COLUMNS, TITLE_COLUMN,
    valid_article_columns,
)
from app.core.i18n import error_text, plural_form, tr
from app.core.secrets import SecretError
from app.core.settings import (
    DEFAULTS, SETTINGS, SOUND_VOLUME_DEFAULT, default_for, range_for,
)
from app.core.source_columns import (
    DEFAULT_SOURCE_COLUMNS, NAME_COLUMN, SOURCE_COLUMN_COUNT, SOURCE_COLUMN_KEYS,
    valid_source_columns,
)
from app.core.typography import font_css, resolve_font_styles
from app.database import repo
from app.database.db import DatabaseError
from app.notifications.sound import SoundPlayer
from app.notifications.toast import ToastDispatcher
from app.parsers.platforms import (
    EPIC_KIND, GAME_DEALS_KIND, NO_FULL_TEXT_KINDS, PLATFORMS, STEAM_KIND,
    TWITCH_DROPS_KIND, detect_platform, get_platform, is_system_source,
)
from app.parsers.youtube import channel_page_url, item_video_id
from app.services.article_worker import ArticleWorker
from app.services.avatar_worker import AvatarWorker
from app.services.backup_worker import BackupWorker
from app.services.cache_cleaner import CacheCleanWorker
from app.services.favorite_words_worker import FavoriteWordsWorker
from app.services.image_cache import ImageCache, safe_image_url
from app.services.image_worker import ImageWorker
from app.services.monitor import NetMonitor
from app.services.opml_worker import OpmlWorker
from app.services.prune_worker import PruneWorker
from app.services.refresh_worker import RefreshWorker
from app.services.rules_worker import RulesApplyWorker
from app.ui.dialogs.add_source import AddSourceDialog, dropped_url
from app.ui.dialogs.article_collections import DigestDialog, SavedSearchDialog
from app.ui.dialogs.database_progress import DatabaseProgress as _DatabaseProgress
from app.ui.dialogs.first_run import FirstRunDialog
from app.ui.dialogs.folder_delete_dialog import FolderDeleteDialog as _FolderDeleteDialog
from app.ui.dialogs.name_dialog import NameDialog as _NameDialog
from app.ui.dialogs.favorite_words import FavoriteWordsDialog
from app.ui.dialogs.rules import ArticleRulesDialog
from app.ui.dialogs.source_options import SourceOptionsDialog
from app.ui.dialogs.source_diagnostics import SourceDiagnostics as _SourceDiagnostics
from app.ui.dialogs.tags import TagAssignDialog, TagsDialog
from app.ui.article_delegate import (
    ARTICLE_GROUP_ROLE, ARTICLE_SOURCE_ROLE, ARTICLE_TITLE_ROLE, ARTICLE_UNREAD_ROLE,
    ArticleItemDelegate,
)
from app.ui.audio_player import AudioPlayerWidget, safe_media_url
from app.ui.settings import SettingsDialog
from app.ui.theme import (
    ARTICLE_SPLITTER_HANDLE_WIDTH, ARTICLE_SPLITTER_INITIAL_SIZES,
    CHECKING_COLOR, DEFAULT_ACCENT, DISABLED_COLOR, HEADER_SEPARATOR_HEIGHT,
    HEADER_SEPARATOR_WIDTH, NET_CHECKING_COLOR, ROW_SEPARATOR_WIDTH,
    build_stylesheet, normalize_hex, status_colors,
)
from app.ui.tooltips import set_tooltip
from app.ui.typography import font_for_role
from app.ui.viewer import ArticleViewer, format_date, open_http_url
from app.ui.video_player import VideoPlayerWidget


PAGE_SIZE = 100
SCHEDULER_POLL_MS = 60_000
DAILY_DIGEST_POLL_MS = 30_000
DAILY_DIGEST_META_KEY = "last_daily_digest"
HEADER_FULL_LABEL_WIDTH = 1800
SOURCE_ROLE = Qt.ItemDataRole.UserRole
ITEM_ROLE = Qt.ItemDataRole.UserRole + 1
SORT_ROLE = Qt.ItemDataRole.UserRole + 2
ARTICLE_GROUP_KEY_ROLE = Qt.ItemDataRole.UserRole + 3
SOURCE_UNREAD_ROLE = Qt.ItemDataRole.UserRole + 4


def _integer_setting(key: str) -> int:
    """Read a numeric setting, falling back and clamping to its canonical range."""
    default = default_for(key)
    low, high = range_for(key)
    try:
        value = int(SETTINGS.get(key, default))
    except (TypeError, ValueError, OverflowError):
        value = default
    return max(low, min(value, high))


def _item_marks(entry: dict) -> str:
    """Prefix used in item labels for priority and favorite-word matches."""
    return (("★ " if entry["source_priority"] else "")
            + ("● " if entry["favorite_hit"] else "")
            + ("🔖 " if entry.get("is_bookmarked") else ""))


def _short_date(timestamp: float | None) -> str:
    """Compact localized date label; full timestamp stays in the sort data."""
    if timestamp is None:
        return ""
    try:
        return time.strftime(tr("short_date_format"), time.localtime(timestamp))
    except (ValueError, OSError, OverflowError):
        return ""


def _source_type_key(source: dict) -> str:
    """Display key for a source's platform, honouring the stored kind first.

    Sources created before the platform registry existed keep kind='rss' even
    when their URL is a known platform feed; detect those from the URL so the
    column stays correct (e.g. YouTube RSS feeds).
    """
    kind = source.get("kind") or "rss"
    if kind == "rss":
        kind = detect_platform(source["url"])
    platform = get_platform(kind)
    return platform.i18n_key if platform is not None else "source_type_rss"


ARTICLE_SORT_ICON_FILES = {
    "date_desc": "sort/date-desc",
    "date_asc": "sort/date-asc",
    "source": "platforms/rss",
    "title": "sort/text",
    "unread_first": "sort/unread-first",
}
SOURCE_SORT_ICON_FILES = {
    1: "sort/text",
    2: "sort/count",
    3: "sort/status",
    4: "platforms/priority",
    5: "sort/favorite-words",
    6: "sort/type",
    7: "sort/added",
    8: "sort/changed",
}
SORT_ORDER_ICON_FILES = {
    Qt.SortOrder.AscendingOrder.value: "sort/asc",
    Qt.SortOrder.DescendingOrder.value: "sort/desc",
}


def _load_icons(files: dict[object, str]) -> dict[object, QIcon]:
    icons: dict[object, QIcon] = {}
    for key, stem in files.items():
        for extension in (".svg", ".png", ".ico"):
            path = paths.ASSETS_IMAGES / f"{stem}{extension}"
            if not path.is_file():
                continue
            icon = QIcon(str(path))
            if not icon.isNull():
                icons[key] = icon
            break
    return icons


def _load_platform_icons() -> dict[str, QIcon]:
    return _load_icons({kind: f"platforms/{kind}" for kind in PLATFORMS})


class _NumericItem(QTableWidgetItem):
    def __lt__(self, other):
        return self.data(SORT_ROLE) < other.data(SORT_ROLE)


class _StatusDotDelegate(QStyledItemDelegate):
    """Paint the source status dot, keeping its color on a selected row.

    The app stylesheet recolors ``QTableWidget::item:selected``; this delegate
    paints the status glyph itself so a red/green (or amber/gray) status mark
    stays readable on the current source.
    """

    def paint(self, painter, option, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        background = QStyleOptionViewItem(opt)
        background.text = ""
        style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelItemViewItem, background, painter, opt.widget)
        brush = index.data(Qt.ItemDataRole.ForegroundRole)
        color = None
        if isinstance(brush, QBrush) and brush.color().isValid():
            color = brush.color()
        elif isinstance(brush, QColor) and brush.isValid():
            color = brush
        if color is None:
            color = opt.palette.text().color()
        alignment = index.data(Qt.ItemDataRole.TextAlignmentRole)
        try:
            alignment = int(alignment)
        except (TypeError, ValueError):
            alignment = int(Qt.AlignmentFlag.AlignCenter)
        painter.save()
        painter.setPen(color)
        painter.drawText(opt.rect, alignment, opt.text)
        painter.restore()


class _ArticleTableWidget(QTableWidget):
    """Article table that turns the mouse wheel into article navigation.

    With auto-read-on-scroll enabled one wheel notch moves the current row
    instead of freely scrolling the list. Selection then drives the preview
    and read state, so the highlighted article always matches what is shown.
    """

    wheelStep = Signal(int)
    _WHEEL_NOTCH = 120

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._wheel_remainder = 0

    def wheelEvent(self, event) -> None:
        if not SETTINGS.get("auto_mark_read_on_scroll", False):
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y()
        if not delta:
            super().wheelEvent(event)
            return
        self._wheel_remainder += delta
        steps = int(self._wheel_remainder / self._WHEEL_NOTCH)
        if not steps:
            event.accept()
            return
        self._wheel_remainder -= steps * self._WHEEL_NOTCH
        # A normal notch is one article; fast wheels may deliver several
        # notches in one event, so keep the direction but not an oversized jump.
        # Qt reports wheel-down as a negative angle; that means the next article.
        self.wheelStep.emit(1 if steps < 0 else -1)
        event.accept()


class MainWindow(QMainWindow):
    quit_requested = Signal()
    native_toast_failed = Signal(str, str, int, object)

    def __init__(self) -> None:
        super().__init__()
        self._toast_dispatcher = ToastDispatcher()
        self.native_toast_failed.connect(self._handle_native_toast_failure)
        self.setObjectName("mainWindow")
        self.setWindowTitle(tr("window_title"))
        self.resize(1440, 850)
        self.setMinimumSize(900, 600)
        self.setAcceptDrops(True)
        icon_path = paths.ICONS_DIR / "no-news.png"
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        if self.windowIcon().isNull():
            self.setWindowIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon))
        self._build_window_icons()
        self._platform_icons = _load_platform_icons()
        self._article_sort_icons = _load_icons(ARTICLE_SORT_ICON_FILES)
        self._source_sort_icons = _load_icons(SOURCE_SORT_ICON_FILES)
        self._sort_order_icons = _load_icons(SORT_ORDER_ICON_FILES)
        self._worker: RefreshWorker | None = None
        self._opml_worker: OpmlWorker | None = None
        self._backup_worker: BackupWorker | None = None
        self._backup_progress: _DatabaseProgress | None = None
        self._settings_reset_backup: Path | None = None
        self._cache_clean_worker: CacheCleanWorker | None = None
        self._fav_words_worker: FavoriteWordsWorker | None = None
        self._fav_words_saving = False
        self._rules_worker: RulesApplyWorker | None = None
        self._prune_worker: PruneWorker | None = None
        self._prune_retry = False
        self._maintenance = False
        self._schedule_remaining = -1
        self._article_worker: ArticleWorker | None = None
        self._pending_article_id: int | None = None
        self._favicon_worker: ImageWorker | None = None
        self._favicon_urls: dict[int, str] = {}
        self._favicon_enabled: set[str] = set()
        self._source_icons: dict[str, QIcon] = {}
        self._source_row_signatures: dict[int, tuple] = {}
        self._favicon_attempted: set[str] = set()
        self._avatar_worker: AvatarWorker | None = None
        self._avatar_urls: dict[int, str] = {}
        self._avatar_enabled: set[str] = set()
        self._avatar_attempted: set[str] = set()
        # Worker failures can leave the persisted next-check time unchanged.
        self._retry_deadlines: dict[int, float] = {}
        self._checking: set[int] = set()
        self._refresh_total = 0
        self._refresh_completed = 0
        self._refresh_errors = 0
        self._new_item_ids: set[int] = set()
        self._first_run_mark_read: set[int] = set()
        self._first_check_item_ids: set[int] = set()
        self._startup_grouped_pending = False  # startup check -> grouped notification once
        self._panel_sizes: dict[str, list[int]] = {}
        self._closing = False
        self._quitting = False
        self._quit_emitted = False
        self._updates_paused = False
        self._startup_waiting = False
        self._network_online: bool | None = None
        self._network_since = time.monotonic()
        self._net_monitor: NetMonitor | None = None
        self._pending_refresh: dict[int, bool] = {}
        self._active_refresh: dict[int, bool] = {}
        self._network_cancelled = False
        self._tray: QSystemTrayIcon | None = None
        self._tray_icons: dict[tuple[bool, bool, bool], QIcon] = {}
        self._tray_icon_state: tuple[bool, bool, bool] | None = None
        self._window_icon_state: bool | None = None
        self._tray_unread = False
        self._tray_priority_unread = False
        self._tray_source_error = False
        self._tray_check_action = None
        self._tray_pause_action = None
        self._sound_player = SoundPlayer(self)
        self._scope = "all"
        self._source_filter = "all"
        self._source_folder_filter = "all"
        self._show_hidden = False
        self._source_count = 0
        self._filtered_source_ids: list[int] = []
        self._video_player: VideoPlayerWidget | None = None
        self._audio_player: AudioPlayerWidget | None = None
        self._source_intervals: dict[int, int] = {}
        self._cursor: tuple[float | None, int] | None = None
        self._offset = 0
        self._current_item: dict | None = None
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self._reload_items)
        self._scroll_mark_timer = QTimer(self)
        self._scroll_mark_timer.setSingleShot(True)
        self._scroll_mark_timer.setInterval(400)
        self._scroll_mark_timer.timeout.connect(self._mark_visible_items_read)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(100)
        self._refresh_timer.timeout.connect(self._update_views)
        self._schedule_timer = QTimer(self)
        self._schedule_timer.setSingleShot(True)
        self._schedule_timer.timeout.connect(self._check_due_sources)
        self._auto_backup_timer = QTimer(self)
        self._auto_backup_timer.setObjectName("autoBackupTimer")
        self._auto_backup_timer.setSingleShot(True)
        self._auto_backup_timer.timeout.connect(self._run_auto_backup)
        self._opml_backup_timer = QTimer(self)
        self._opml_backup_timer.setObjectName("opmlBackupTimer")
        self._opml_backup_timer.setSingleShot(True)
        self._opml_backup_timer.timeout.connect(self._run_opml_backup)
        self._log_cleanup_timer = QTimer(self)
        self._log_cleanup_timer.setObjectName("logCleanupTimer")
        self._log_cleanup_timer.setInterval(
            logger.LOG_CLEANUP_INTERVAL_DAYS * 24 * 60 * 60 * 1000)
        self._log_cleanup_timer.timeout.connect(self._cleanup_old_logs)
        self._log_cleanup_timer.start()
        self._article_feature_dialog: QDialog | None = None
        self._daily_digest_timer = QTimer(self)
        self._daily_digest_timer.setObjectName("dailyDigestTimer")
        self._daily_digest_timer.setInterval(DAILY_DIGEST_POLL_MS)
        self._daily_digest_timer.timeout.connect(self._check_daily_digest)
        self._daily_digest_startup_timer = QTimer(self)
        self._daily_digest_startup_timer.setObjectName("dailyDigestStartupTimer")
        self._daily_digest_startup_timer.setSingleShot(True)
        self._daily_digest_startup_timer.setInterval(1500)
        self._daily_digest_startup_timer.timeout.connect(self._check_daily_digest)
        self._auto_backup_in_progress = False
        self._opml_backup_worker: OpmlWorker | None = None
        self._opml_backup_in_progress = False
        self._tag_filter_id = None
        self._header_compact = False
        self._compact_header_buttons: list[QPushButton] = []
        self._unread_label_state = None
        self._ui_language = str(SETTINGS.get("language", "ru"))
        # The article pane is shared by the two article tabs: "all" keeps the
        # general source filtering, while "source" is locked to one source.
        self._article_view_mode = "all"
        self._source_articles_source_id: int | None = None
        self._article_view_state: dict[str, tuple[int | None, int]] = {
            "all": (None, 0), "source": (None, 0)}
        self._build_ui()
        self._sync_article_features()
        self._sync_article_controls()
        self._update_offline_state()
        self._network_timer = QTimer(self)
        self._network_timer.setInterval(1000)
        self._network_timer.timeout.connect(self._update_network_status)
        self._network_timer.start()
        self._setup_tray()
        self._net_monitor = NetMonitor(self)
        self._net_monitor.state_checked.connect(self._network_checked)
        self._net_monitor.finished.connect(self._network_monitor_finished)
        self._net_monitor.start()
        self._refresh_sources()
        self._reload_items()
        # Off the critical startup path: run once shortly after launch (TZ 10.11).
        self._cache_cleanup_timer = QTimer(self)
        self._cache_cleanup_timer.setSingleShot(True)
        self._cache_cleanup_timer.setInterval(1000)
        self._cache_cleanup_timer.timeout.connect(self._start_cache_cleanup)
        self._cache_cleanup_timer.start()
        self._schedule_auto_backup()
        self._schedule_opml_backup()
        QTimer.singleShot(1500, self._sync_windows_autostart)  # TZ 9.5, off critical path
        QTimer.singleShot(0, self._begin_automatic_updates)
        if SETTINGS.get("daily_digest_enabled", True):
            self._daily_digest_startup_timer.start()

    def _build_ui(self) -> None:
        menu_bar = self.menuBar()
        menu_bar.setObjectName("mainMenuBar")
        self.file_menu = menu_bar.addMenu(tr("menu_file"))
        self.file_menu.setObjectName("fileMenu")
        self.import_opml_action = self.file_menu.addAction(tr("opml_import"), self._import_opml)
        self.import_opml_action.setObjectName("importOpmlAction")
        self.export_opml_action = self.file_menu.addAction(tr("opml_export"), self._export_opml)
        self.export_opml_action.setObjectName("exportOpmlAction")
        opml_hint = tr("opml_hint")
        self.import_opml_action.setToolTip(opml_hint)
        self.import_opml_action.setStatusTip(opml_hint)
        self.export_opml_action.setToolTip(opml_hint)
        self.export_opml_action.setStatusTip(opml_hint)
        self.file_menu.addSeparator()
        self.backup_action = self.file_menu.addAction(tr("set_backup"), self._backup_database)
        self.backup_action.setObjectName("backupDatabaseAction")
        self.restore_action = self.file_menu.addAction(tr("set_restore"), self._restore_database)
        self.restore_action.setObjectName("restoreDatabaseAction")
        self.file_menu.addSeparator()
        self.quit_action = self.file_menu.addAction(tr("shortcut_quit"), self._quit_application)
        self.quit_action.setObjectName("quitAction")
        self.quit_action.setShortcut(QKeySequence("Ctrl+Q"))

        self.view_menu = menu_bar.addMenu(tr("menu_view"))
        self.view_menu.setObjectName("viewMenu")
        theme_group = QActionGroup(self)
        theme_group.setExclusive(True)
        self._theme_actions = {}
        for value in ("light", "dark", "color"):
            action = theme_group.addAction(tr(f"theme_{value}"))
            action.setObjectName(f"theme{value.capitalize()}Action")
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, theme=value: self._set_theme(theme))
            self.view_menu.addAction(action)
            self._theme_actions[value] = action
        self.view_menu.addSeparator()
        self.search_action = self.view_menu.addAction(tr("shortcut_search"), self._focus_article_search)
        self.search_action.setObjectName("searchAction")
        self.search_action.setShortcut(QKeySequence("Ctrl+F"))
        self.advanced_search_action = self.view_menu.addAction(
            tr("article_search_title"), self._open_article_search)
        self.advanced_search_action.setObjectName("advancedArticleSearchAction")
        self.advanced_search_action.setShortcut(QKeySequence("Ctrl+Alt+F"))
        self.next_item_action = self.view_menu.addAction(tr("shortcut_next_item"), self._select_next_item)
        self.next_item_action.setObjectName("nextItemAction")
        self.next_item_action.setShortcut(QKeySequence("Ctrl+Down"))
        self.next_unread_action = QAction(tr("action_next_unread"), self)
        self.next_unread_action.setObjectName("nextUnreadAction")
        self.next_unread_action.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowDown))
        self.next_unread_action.triggered.connect(self._select_next_unread_item)
        self.view_menu.addAction(self.next_unread_action)
        self.previous_item_action = self.view_menu.addAction(tr("shortcut_prev_item"),
                                                            self._select_previous_item)
        self.previous_item_action.setObjectName("previousItemAction")
        self.previous_item_action.setShortcut(QKeySequence("Ctrl+Up"))
        self.last_item_action = self.view_menu.addAction(tr("shortcut_last_item"),
                                                        self._select_last_item)
        self.last_item_action.setObjectName("lastItemAction")
        self.last_item_action.setShortcut(QKeySequence("Ctrl+End"))
        self.mark_read_action = self.view_menu.addAction(tr("shortcut_mark_read"),
                                                        self._mark_current_read)
        self.mark_read_action.setObjectName("markReadAction")
        self.mark_read_action.setShortcut(QKeySequence("Shift+R"))
        self.offline_action = self.view_menu.addAction(tr("shortcut_offline"), self._toggle_offline_mode)
        self.offline_action.setObjectName("offlineAction")
        self.offline_action.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DriveHDIcon))
        self.offline_action.setShortcut(QKeySequence("Ctrl+Shift+O"))
        self.offline_action.setCheckable(True)
        self.offline_action.setChecked(bool(SETTINGS.get("offline_mode", False)))
        self.view_menu.addSeparator()
        self.print_action = self.view_menu.addAction(tr("viewer_print"), self._print_article)
        self.print_action.setObjectName("printArticleAction")
        self.export_article_action = self.view_menu.addAction(tr("viewer_export"), self._export_article)
        self.export_article_action.setObjectName("exportArticleAction")
        self.find_action = self.view_menu.addAction(tr("viewer_find"), self._toggle_article_find)
        self.find_action.setObjectName("findInArticleAction")

        self.tools_menu = menu_bar.addMenu(tr("menu_tools"))
        self.tools_menu.setObjectName("toolsMenu")
        self.refresh_action = self.tools_menu.addAction(tr("shortcut_refresh"), self._check_due_sources)
        self.refresh_action.setObjectName("refreshAction")
        self.refresh_action.setShortcut(QKeySequence("Ctrl+R"))
        self.pause_action = self.tools_menu.addAction(tr("ctx_pause_updates"), self._toggle_updates)
        self.pause_action.setObjectName("pauseUpdatesAction")
        self.pause_action.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPause))
        self.tools_menu.addSeparator()
        self.daily_digest_action = self.tools_menu.addAction(
            tr("daily_digest_title"), self._open_daily_digest)
        self.daily_digest_action.setObjectName("dailyDigestAction")
        self.settings_action = self.tools_menu.addAction(tr("nav_settings"), self._open_settings)
        self.settings_action.setObjectName("settingsAction")
        self.settings_action.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileDialogDetailedView))

        container = QWidget(self)
        container.setObjectName("centralWidget")
        outer = QVBoxLayout(container)
        outer.setContentsMargins(12, 4, 12, 8)
        header_widget = QWidget(self)
        header_widget.setObjectName("headerContent")
        header = QVBoxLayout(header_widget)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(0)
        header_top = QHBoxLayout()
        header_top.setObjectName("headerTopRow")
        header_top.setContentsMargins(0, 0, 0, 0)
        header_top.setSpacing(4)
        header.addLayout(header_top)
        self.article_search_edit = QLineEdit(self)
        self.article_search_edit.setObjectName("articleSearchEdit")
        self.article_search_edit.setPlaceholderText(tr("search_placeholder"))
        self.article_search_edit.setClearButtonEnabled(True)
        self.article_search_edit.setMinimumWidth(150)
        self.article_search_edit.setMaximumWidth(260)
        self.article_search_edit.textChanged.connect(self._on_article_search_changed)
        header_top.addWidget(self.article_search_edit, 1)
        # Keep the online/offline status as close as possible to the search field.
        self.network_label = QLabel(tr("net_checking"), self)
        self.network_label.setObjectName("networkStatusLabel")
        self.network_label.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        header_top.addWidget(self.network_label)
        network_separator = QFrame(self)
        network_separator.setObjectName("headerSeparator4")
        network_separator.setFrameShape(QFrame.Shape.VLine)
        network_separator.setFixedWidth(HEADER_SEPARATOR_WIDTH)
        network_separator.setFixedHeight(HEADER_SEPARATOR_HEIGHT)
        header_top.addWidget(network_separator)
        unread_separator = QFrame(self)
        unread_separator.setObjectName("headerSeparator3")
        unread_separator.setFrameShape(QFrame.Shape.VLine)
        unread_separator.setFixedWidth(HEADER_SEPARATOR_WIDTH)
        unread_separator.setFixedHeight(HEADER_SEPARATOR_HEIGHT)
        header_top.addWidget(unread_separator)
        self.unread_label = QLabel(self)
        self.unread_label.setObjectName("unreadLabel")
        self.unread_label.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        header_top.addWidget(self.unread_label)
        # Keep the counters next to the network status instead of letting the
        # labels stretch across the empty part of a wide header.
        header_top.addStretch(1)

        row_separator = QFrame(self)
        row_separator.setObjectName("headerRowSeparator")
        row_separator.setFrameShape(QFrame.Shape.HLine)
        row_separator.setFixedHeight(ROW_SEPARATOR_WIDTH)
        header.addWidget(row_separator)

        header_secondary = QVBoxLayout()
        header_secondary.setObjectName("articleControlsRow")
        header_secondary.setContentsMargins(0, 0, 0, 0)
        header_secondary.setSpacing(4)
        # Article controls live in the articles panel (slim app bar at top),
        # split across two rows so nothing is squeezed in a narrow column.
        filters_row = QHBoxLayout()
        filters_row.setObjectName("articleFiltersRow")
        filters_row.setSpacing(4)
        actions_row = QHBoxLayout()
        actions_row.setObjectName("articleActionsRow")
        actions_row.setSpacing(4)
        separator = QFrame(self)
        separator.setObjectName("headerSeparator")
        separator.setFrameShape(QFrame.Shape.VLine)
        separator.setFixedWidth(HEADER_SEPARATOR_WIDTH)
        separator.setFixedHeight(HEADER_SEPARATOR_HEIGHT)
        filters_row.addWidget(separator)
        filter_row = QHBoxLayout()
        filter_row.setObjectName("articleFilterColumn")
        filter_row.setSpacing(4)
        self.all_items_button = QPushButton(tr("chip_all"), self)
        self.all_items_button.setObjectName("allItemsButton")
        self.all_items_button.setCheckable(True)
        set_tooltip(self.all_items_button, tr("nav_all"))
        self.all_items_button.clicked.connect(lambda: self._set_scope("all"))
        filter_row.addWidget(self.all_items_button)
        self.unread_button = QPushButton(tr("chip_unread"), self)
        self.unread_button.setObjectName("unreadItemsButton")
        self.unread_button.setCheckable(True)
        set_tooltip(self.unread_button, tr("nav_unread"))
        self.unread_button.clicked.connect(lambda: self._set_scope("unread"))
        filter_row.addWidget(self.unread_button)
        self.priority_items_button = QPushButton(tr("chip_priority"), self)
        self.priority_items_button.setObjectName("priorityItemsButton")
        self.priority_items_button.setCheckable(True)
        set_tooltip(self.priority_items_button, tr("nav_priority"))
        self.priority_items_button.clicked.connect(lambda: self._set_scope("priority"))
        filter_row.addWidget(self.priority_items_button)
        self.favorite_items_button = QPushButton(tr("chip_favorites"), self)
        self.favorite_items_button.setObjectName("favoriteItemsButton")
        self.favorite_items_button.setCheckable(True)
        set_tooltip(self.favorite_items_button, tr("nav_favorites"))
        self.favorite_items_button.clicked.connect(lambda: self._set_scope("favorites"))
        filter_row.addWidget(self.favorite_items_button)
        filters_row.addLayout(filter_row)
        filter_separator = QFrame(self)
        filter_separator.setObjectName("headerSeparator2")
        filter_separator.setFrameShape(QFrame.Shape.VLine)
        filter_separator.setFixedWidth(HEADER_SEPARATOR_WIDTH)
        filter_separator.setFixedHeight(HEADER_SEPARATOR_HEIGHT)
        filters_row.addWidget(filter_separator)
        self.article_sort_combo = QComboBox(self)
        self.article_sort_combo.setObjectName("articleSortCombo")
        for value, label in (("date_desc", "sort_date_desc"), ("date_asc", "sort_date_asc"),
                             ("source", "sort_source"), ("title", "sort_title"),
                             ("unread_first", "sort_unread_first")):
            self.article_sort_combo.addItem(tr(label), value)
        for index in range(self.article_sort_combo.count()):
            icon = self._article_sort_icons.get(self.article_sort_combo.itemData(index))
            if icon is not None:
                self.article_sort_combo.setItemIcon(index, icon)
        self.article_sort_combo.currentIndexChanged.connect(self._on_article_sort_changed)
        self.article_sort_combo.setMaximumWidth(180)
        filters_row.addWidget(self.article_sort_combo)
        self.article_group_combo = QComboBox(self)
        self.article_group_combo.setObjectName("articleGroupCombo")
        for value, label in (("none", "group_none"), ("date", "group_date"),
                             ("source", "group_source")):
            self.article_group_combo.addItem(tr(label), value)
        self.article_group_combo.currentIndexChanged.connect(self._on_article_group_changed)
        self.article_group_combo.setMaximumWidth(160)
        filters_row.addWidget(self.article_group_combo)
        self.tag_filter_combo = QComboBox(self)
        self.tag_filter_combo.setObjectName("tagFilterCombo")
        set_tooltip(self.tag_filter_combo, tr("tag_filter"))
        self.tag_filter_combo.setMaximumWidth(140)
        self.tag_filter_combo.currentIndexChanged.connect(self._on_tag_filter_changed)
        filters_row.addWidget(self.tag_filter_combo)
        self._refresh_tag_filter_combo()
        self.bookmarks_items_button = QPushButton(tr("chip_bookmarks"), self)
        self.bookmarks_items_button.setObjectName("bookmarksItemsButton")
        self.bookmarks_items_button.setCheckable(True)
        set_tooltip(self.bookmarks_items_button, tr("nav_bookmarks"))
        self.bookmarks_items_button.clicked.connect(lambda: self._set_scope("bookmarks"))
        filters_row.addWidget(self.bookmarks_items_button)
        self.last_item_button = QPushButton(self)
        self.last_item_button.setObjectName("lastItemButton")
        self.last_item_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaSeekForward))
        self.last_item_button.clicked.connect(self._select_last_item)
        actions_row.addWidget(self.last_item_button)
        self.newest_item_button = QPushButton(tr("newest_item"), self)
        self.newest_item_button.setObjectName("newestItemButton")
        self.newest_item_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowUp))
        self.newest_item_button.clicked.connect(self._select_newest_item)
        actions_row.addWidget(self.newest_item_button)
        actions_row.addStretch(1)
        actions_separator = QFrame(self)
        actions_separator.setObjectName("headerSeparator5")
        actions_separator.setFrameShape(QFrame.Shape.VLine)
        actions_separator.setFixedWidth(HEADER_SEPARATOR_WIDTH)
        actions_separator.setFixedHeight(HEADER_SEPARATOR_HEIGHT)
        actions_row.addWidget(actions_separator)
        self.favorite_words_button = QPushButton(self)
        self.favorite_words_button.setObjectName("favoriteWordsButton")
        self.favorite_words_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileDialogInfoView))
        self.favorite_words_button.clicked.connect(self._edit_favorite_words)
        actions_row.addWidget(self.favorite_words_button)
        self.priority_button = QPushButton(self)
        self.priority_button.setObjectName("priorityButton")
        self.priority_button.setCheckable(True)
        self.priority_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowUp))
        self.priority_button.clicked.connect(self._set_selected_priority)
        actions_row.addWidget(self.priority_button)
        self.mark_sources_read_button = QPushButton(self)
        self.mark_sources_read_button.setObjectName("markSourcesReadButton")
        self.mark_sources_read_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DialogOkButton))
        self.mark_sources_read_button.clicked.connect(self._mark_selected_read)
        actions_row.addWidget(self.mark_sources_read_button)
        self.mark_all_button = QPushButton(self)
        self.mark_all_button.setObjectName("markAllReadButton")
        self.mark_all_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DialogApplyButton))
        self.mark_all_button.clicked.connect(self._mark_everything_read)
        actions_row.addWidget(self.mark_all_button)
        for button, text in (
            (self.last_item_button, tr("shortcut_last_item")),
            (self.newest_item_button, tr("newest_item")),
            (self.favorite_words_button, tr("nav_favorites")),
            (self.priority_button, tr("header_priority")),
            (self.mark_sources_read_button, tr("mark_sources_read")),
            (self.mark_all_button, tr("mark_all_read_header")),
        ):
            button.setProperty("headerFullText", text)
            button.setAccessibleName(text)
            button.setText(text)
            self._compact_header_buttons.append(button)
        header_secondary.addLayout(filters_row)
        header_secondary.addLayout(actions_row)
        self.header_scroll = QScrollArea(self)
        self.header_scroll.setObjectName("headerScrollArea")
        self.header_scroll.setWidgetResizable(True)
        self.header_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.header_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.header_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.header_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.header_scroll.setWidget(header_widget)
        self.header_scroll.horizontalScrollBar().rangeChanged.connect(self._update_header_height)
        self._update_header_height()
        outer.addWidget(self.header_scroll)

        # Three-tab layout: "Источники", "Статьи источника", "Все статьи".
        self.main_tabs = QTabWidget(self)
        self.main_tabs.setObjectName("mainTabs")
        outer.addWidget(self.main_tabs, 1)
        self.setCentralWidget(container)
        if sys.platform == "win32":
            # Pre-create the first native child so Qt/WebEngine does not recreate the shown Windows frame.
            self._native_anchor = QWidget(self)
            self._native_anchor.setObjectName("nativeWindowAnchor")
            self._native_anchor.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
            self._native_anchor.createWinId()
            self._native_anchor.hide()


        sources_panel = self._panel()
        self._sources_panel = sources_panel
        sources_layout = sources_panel.layout()
        heading_row = QHBoxLayout()
        heading = QLabel(tr("menu_sources"), self)
        heading.setObjectName("heading")
        self._sources_heading = heading
        heading_row.addWidget(heading)
        heading_row.addStretch()
        self.first_unread_source_button = QPushButton(tr("first_unread_source_short"), self)
        self.first_unread_source_button.setObjectName("firstUnreadSourceButton")
        self.first_unread_source_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_MediaSkipBackward))
        self.first_unread_source_button.setAccessibleName(tr("first_unread_source"))
        set_tooltip(self.first_unread_source_button, tr("first_unread_source"))
        self.first_unread_source_button.clicked.connect(self._select_first_unread_source)
        heading_row.addWidget(self.first_unread_source_button)
        self.first_error_source_button = QPushButton(tr("first_error_source_short"), self)
        self.first_error_source_button.setObjectName("firstErrorSourceButton")
        self.first_error_source_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning))
        self.first_error_source_button.setAccessibleName(tr("first_error_source"))
        set_tooltip(self.first_error_source_button, tr("first_error_source"))
        self.first_error_source_button.clicked.connect(self._select_next_error_source)
        heading_row.addWidget(self.first_error_source_button)
        self.add_button = QPushButton(tr("btn_add"), self)
        self.add_button.setObjectName("addSourceButton")
        self.add_button.setProperty("primary", True)
        self.add_button.clicked.connect(lambda: self._add_source())
        heading_row.addWidget(self.add_button)
        sources_layout.addLayout(heading_row)

        type_filter = QHBoxLayout()
        self._source_filter_label = QLabel(tr("source_filter_label"), self)
        type_filter.addWidget(self._source_filter_label)
        self.source_type_combo = QComboBox(self)
        self.source_type_combo.setObjectName("sourceTypeFilterComboBox")
        self.source_type_combo.addItem(tr("all_sources"), "all")
        self.source_type_combo.addItem(tr("filter_priority"), "priority")
        self.source_type_combo.addItem(tr("filter_non_priority"), "non_priority")
        for kind in (TWITCH_DROPS_KIND, GAME_DEALS_KIND):
            self.source_type_combo.addItem(tr(PLATFORMS[kind].i18n_key), kind)
        for kind, platform in PLATFORMS.items():
            if kind not in {"rss", TWITCH_DROPS_KIND, GAME_DEALS_KIND}:
                self.source_type_combo.addItem(tr(platform.i18n_key), kind)
        self.source_type_combo.addItem(tr("source_filter_other"), "rss")
        self.source_type_combo.addItem(tr("filter_fav_words"), "fav_words")
        self.source_type_combo.addItem(tr("filter_no_fav_words"), "no_fav_words")
        self.source_type_combo.addItem(tr("filter_status_ok"), "status_ok")
        self.source_type_combo.addItem(tr("filter_status_error"), "status_error")
        filter_icon_files = {"priority": "priority", "non_priority": "regular"}
        for index in range(self.source_type_combo.count()):
            data = self.source_type_combo.itemData(index)
            icon = self._platform_icons.get(data)
            if icon is None and data in filter_icon_files:
                path = paths.ASSETS_IMAGES / "platforms" / f"{filter_icon_files[data]}.svg"
                icon = QIcon(str(path))
                if icon.isNull():
                    icon = None
            if icon is not None:
                self.source_type_combo.setItemIcon(index, icon)
        self.source_type_combo.currentIndexChanged.connect(self._set_source_filter)
        type_filter.addWidget(self.source_type_combo, 1)
        self._source_folder_label = QLabel(tr("add_source_folder"), self)
        type_filter.addWidget(self._source_folder_label)
        self.source_folder_combo = QComboBox(self)
        self.source_folder_combo.setObjectName("sourceFolderFilterComboBox")
        self.source_folder_combo.currentIndexChanged.connect(self._set_source_folder_filter)
        type_filter.addWidget(self.source_folder_combo, 1)
        sources_layout.addLayout(type_filter)

        sort_row = QHBoxLayout()
        self._source_sort_label = QLabel(tr("sort_label"), self)
        sort_row.addWidget(self._source_sort_label)
        self.sort_field_combo = QComboBox(self)
        self.sort_field_combo.setObjectName("sortFieldComboBox")
        for column, title in ((1, "col_name"), (2, "col_count"), (3, "col_status"),
                              (4, "col_priority"), (5, "col_favwords"), (6, "col_type"),
                              (7, "col_added"), (8, "col_changed")):
            self.sort_field_combo.addItem(tr(title), column)
        for index in range(self.sort_field_combo.count()):
            icon = self._source_sort_icons.get(self.sort_field_combo.itemData(index))
            if icon is not None:
                self.sort_field_combo.setItemIcon(index, icon)
        self.sort_order_combo = QComboBox(self)
        self.sort_order_combo.setObjectName("sortOrderComboBox")
        self.sort_order_combo.addItem(tr("sort_asc"), Qt.SortOrder.AscendingOrder.value)
        self.sort_order_combo.addItem(tr("sort_desc"), Qt.SortOrder.DescendingOrder.value)
        for index in range(self.sort_order_combo.count()):
            icon = self._sort_order_icons.get(self.sort_order_combo.itemData(index))
            if icon is not None:
                self.sort_order_combo.setItemIcon(index, icon)
        column, order = self._source_sort_setting()
        field_index = self.sort_field_combo.findData(column)
        if field_index >= 0:
            self.sort_field_combo.setCurrentIndex(field_index)
        order_index = self.sort_order_combo.findData(order.value)
        if order_index >= 0:
            self.sort_order_combo.setCurrentIndex(order_index)
        # setCurrentIndex() emits synchronously, and the sources table does not
        # exist yet while the UI is being built.  Connect only after restoring
        # the persisted selection so no slot touches self.sources too early.
        self.sort_field_combo.currentIndexChanged.connect(self._apply_sort_combos)
        self.sort_order_combo.currentIndexChanged.connect(self._apply_sort_combos)
        sort_row.addWidget(self.sort_field_combo, 1)
        sort_row.addWidget(self.sort_order_combo, 1)
        sources_layout.addLayout(sort_row)
        self.sources = QTableWidget(0, 9, self)
        self.sources.setObjectName("sourcesTable")
        self.sources.setMinimumWidth(300)
        self.sources.setHorizontalHeaderLabels([
            tr("col_icon"), tr("col_name"), tr("col_count"), tr("col_status"),
            tr("col_priority"), tr("col_favwords"), tr("col_type"),
            tr("col_added"), tr("col_changed"),
        ])
        self.sources.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.sources.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.sources.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sources.setShowGrid(True)
        self.sources.verticalHeader().hide()
        # Keep the status dot's own color (red/green/amber/gray) on the current source.
        self.sources.setItemDelegateForColumn(
            SOURCE_COLUMN_KEYS.index("status"), _StatusDotDelegate(self.sources))
        source_header = self.sources.horizontalHeader()
        source_header.setMinimumSectionSize(24)
        source_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column, width in ((0, 24), (2, 46), (3, 28), (4, 28), (5, 28),
                              (6, 60), (7, 60), (8, 60)):
            source_header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.sources.setColumnWidth(column, width)
        self.sources.setSortingEnabled(True)
        self._apply_source_columns()
        self._apply_source_sort()
        source_header.sortIndicatorChanged.connect(self._on_source_sort_changed)
        self.sources.itemSelectionChanged.connect(self._on_source_selection)
        self.sources.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.sources.customContextMenuRequested.connect(self._show_sources_context_menu)
        sources_layout.addWidget(self.sources, 1)

        source_actions = QHBoxLayout()
        self.refresh_selected_button = QPushButton(tr("ctx_refresh"), self)
        self.refresh_selected_button.setObjectName("refreshSelectedButton")
        self.refresh_selected_button.clicked.connect(self._refresh_selected)
        self.refresh_all_button = QPushButton(tr("ctx_refresh_all"), self)
        self.refresh_all_button.setObjectName("refreshAllButton")
        self.refresh_all_button.clicked.connect(self._refresh_all)
        self.delete_button = QPushButton(tr("ctx_delete"), self)
        self.delete_button.setObjectName("deleteSourceButton")
        self.delete_button.clicked.connect(self._delete_sources)
        source_actions.addWidget(self.refresh_selected_button)
        source_actions.addWidget(self.refresh_all_button)
        source_actions.addWidget(self.delete_button)
        sources_layout.addLayout(source_actions)
        self.diagnostics_button = QPushButton(tr("ctx_diagnostics"), self)
        self.diagnostics_button.setObjectName("sourceDiagnosticsButton")
        self.diagnostics_button.clicked.connect(self._show_source_diagnostics)
        sources_layout.addWidget(self.diagnostics_button)
        self.main_tabs.addTab(sources_panel, tr("sources_title"))
        self._sources_tab_index = 0

        # Master-detail (TZ): sources -> article table -> article.
        self.items = _ArticleTableWidget(self)
        self.items.setObjectName("itemsList")
        self.items.setColumnCount(ARTICLE_COLUMN_COUNT)
        self.items.setHorizontalHeaderLabels(
            [tr(label_key) for _, label_key in ARTICLE_COLUMNS])
        self.items.setItemDelegate(ArticleItemDelegate(self.items))
        self.items.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.items.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.items.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.items.setShowGrid(True)
        self.items.verticalHeader().setVisible(False)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.items.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.items.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.items.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.items.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.items.setColumnWidth(1, 170)
        self.items.setColumnWidth(2, 170)
        self.items.setColumnWidth(3, 120)
        self._apply_article_columns()
        self.items.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.items.customContextMenuRequested.connect(self._show_items_context_menu)
        self.items.currentItemChanged.connect(self._show_item)
        self.items.wheelStep.connect(self._on_items_wheel_step)
        self.items.verticalScrollBar().valueChanged.connect(self._on_items_scrolled)
        self.items_stack = QStackedWidget(self)
        self.items_stack.setObjectName("itemsStack")
        self.items_stack.addWidget(self.items)
        self.empty_items_label = QLabel(tr("no_items"), self.items_stack)
        self.empty_items_label.setObjectName("emptyItemsLabel")
        self.empty_items_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.items_stack.addWidget(self.empty_items_label)
        self.items_stack.setCurrentWidget(self.items)

        self.more_button = QPushButton(tr("items_more"), self)
        self.more_button.setObjectName("loadMoreButton")
        self.more_button.clicked.connect(self._load_more)

        items_panel = self._panel()
        items_layout = items_panel.layout()
        items_layout.addLayout(header_secondary)
        items_layout.addWidget(self.items_stack, 1)
        items_layout.addWidget(self.more_button)
        self._items_panel = items_panel

        viewer_panel = self._panel()
        viewer_layout = viewer_panel.layout()
        self.viewer = ArticleViewer(self)
        self.viewer.set_images_enabled(bool(SETTINGS.get("load_images", True)))
        self.viewer.images_finished.connect(self._images_finished)
        viewer_layout.addWidget(self.viewer, 0)
        self.video_host = QWidget(self)
        self.video_host.setObjectName("videoPlayerHost")
        self.video_host_layout = QVBoxLayout(self.video_host)
        self.video_host_layout.setContentsMargins(0, 0, 0, 0)
        self.video_host.hide()
        viewer_layout.addWidget(self.video_host, 1)
        self.bookmark_button = QPushButton(tr("action_bookmark"), self)
        self.bookmark_button.setObjectName("bookmarkArticleButton")
        self.bookmark_button.clicked.connect(self._toggle_current_bookmark)
        self.bookmark_button.setEnabled(False)
        self.mark_unread_button = QPushButton(tr("action_mark_unread"), self)
        self.mark_unread_button.setObjectName("markArticleUnreadButton")
        self.mark_unread_button.clicked.connect(self._mark_current_unread)
        self.mark_unread_button.setEnabled(False)
        self.podcast_button = QPushButton(tr("podcast_play"), self)
        self.podcast_button.setObjectName("podcastPlayArticleButton")
        self.podcast_button.clicked.connect(self._play_podcast)
        self.podcast_button.setEnabled(False)
        self.copy_link_button = QPushButton(tr("ctx_copy_link"), self)
        self.copy_link_button.setObjectName("copyArticleLinkButton")
        self.copy_link_button.clicked.connect(self._copy_article_link)
        self.copy_link_button.setEnabled(False)
        self.open_button = QPushButton(tr("viewer_open_original"), self)
        self.open_button.setObjectName("openOriginalButton")
        self.open_button.clicked.connect(self._open_original)
        self.open_button.setEnabled(False)
        self.next_unread_button = QPushButton(self)
        self.next_unread_button.setObjectName("nextUnreadArticleButton")
        self.next_unread_button.setText(self.next_unread_action.text())
        self.next_unread_button.clicked.connect(self.next_unread_action.trigger)
        self.viewer_find_edit = QLineEdit(self)
        self.viewer_find_edit.setObjectName("viewerFindEdit")
        self.viewer_find_edit.setPlaceholderText(tr("viewer_find_placeholder"))
        self.viewer_find_edit.setClearButtonEnabled(True)
        self.viewer_find_edit.returnPressed.connect(self._find_in_article)
        self.viewer_find_edit.hide()
        viewer_actions = QHBoxLayout()
        viewer_actions.addWidget(self.viewer_find_edit)
        viewer_actions.addStretch()
        viewer_actions.addWidget(self.bookmark_button)
        viewer_actions.addWidget(self.mark_unread_button)
        viewer_actions.addWidget(self.podcast_button)
        viewer_actions.addWidget(self.copy_link_button)
        viewer_actions.addWidget(self.open_button)
        viewer_layout.addLayout(viewer_actions)
        viewer_layout.addWidget(self.next_unread_button)
        self._viewer_panel = viewer_panel
        self.refresh_progress_label = QLabel(self)
        self.refresh_progress_label.setObjectName("refreshProgressLabel")
        self.refresh_progress_label.hide()
        self.statusBar().addPermanentWidget(self.refresh_progress_label)
        self.statusBar().showMessage(tr("ready"))
        # Tab 3 (third): the full article list + reader side by side.
        articles_tab = QWidget(self)
        articles_tab.setObjectName("articlesTab")
        articles_layout = QVBoxLayout(articles_tab)
        articles_layout.setContentsMargins(0, 0, 0, 0)
        articles_layout.setSpacing(0)
        self._articles_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._articles_splitter.setObjectName("articlesSplitter")
        self._articles_splitter.setChildrenCollapsible(False)
        self._articles_splitter.setHandleWidth(ARTICLE_SPLITTER_HANDLE_WIDTH)
        self._articles_splitter.addWidget(items_panel)
        self._articles_splitter.addWidget(viewer_panel)
        self._articles_splitter.setSizes(list(ARTICLE_SPLITTER_INITIAL_SIZES))
        articles_layout.addWidget(self._articles_splitter, 1)
        self._all_articles_tab = articles_tab
        self._all_articles_layout = articles_layout

        # Tab 2 (second): the same article list and reader locked to one selected source.
        # It stays disabled until exactly one source is selected.
        source_articles_tab = QWidget(self)
        source_articles_tab.setObjectName("sourceArticlesTab")
        source_articles_layout = QVBoxLayout(source_articles_tab)
        source_articles_layout.setContentsMargins(0, 0, 0, 0)
        source_articles_layout.setSpacing(0)
        self._source_articles_tab = source_articles_tab
        self._source_articles_layout = source_articles_layout
        self.main_tabs.addTab(source_articles_tab, tr("source_articles_title"))
        self._source_articles_tab_index = 1
        self.main_tabs.setTabEnabled(self._source_articles_tab_index, False)
        # The all-articles tab is added last so it is the rightmost (third) tab.
        self.main_tabs.addTab(articles_tab, tr("articles_title"))
        self._articles_tab_index = 2
        self.main_tabs.currentChanged.connect(self._on_main_tab_changed)
        self._apply_appearance()
        self._restore_geometry()
        self._refresh_tooltips()
        self._update_header_compactness()
        # Prefer the reading area: users spend more time in articles than in sources.
        self.main_tabs.setCurrentIndex(self._articles_tab_index)

    def _set_header_button_text(self, button: QPushButton, text: str) -> None:
        button.setProperty("headerFullText", text)
        button.setAccessibleName(text)
        button.setText(text)

    def _update_header_compactness(self) -> None:
        if not hasattr(self, "header_scroll"):
            return
        compact = self.header_scroll.viewport().width() < HEADER_FULL_LABEL_WIDTH
        if compact == self._header_compact:
            return
        self._header_compact = compact
        for button in self._compact_header_buttons:
            text = str(button.property("headerFullText") or "")
            button.setText(text)
        self._update_network_status()
        if self._unread_label_state is not None:
            self._set_unread_label(*self._unread_label_state)
        self._update_header_height()

    def _update_header_height(self) -> None:
        if not hasattr(self, "header_scroll"):
            return
        content_height = self.header_scroll.widget().minimumSizeHint().height()
        scrollbar = self.header_scroll.horizontalScrollBar()
        extra_height = scrollbar.sizeHint().height() if scrollbar.maximum() > 0 else 0
        self.header_scroll.setMinimumHeight(content_height + extra_height)

    def _update_network_status(self) -> None:
        ok_color, error_color = status_colors(
            SETTINGS.get("ok_color", ""), SETTINGS.get("error_color", ""),
            str(SETTINGS.get("theme", "light")))
        if self._network_online is None:
            full_text, color = tr("net_checking"), NET_CHECKING_COLOR
            text = tr("net_checking_short") if self._header_compact else full_text
        else:
            seconds = max(0, int(time.monotonic() - self._network_since))
            minutes, seconds = divmod(seconds, 60)
            duration = (f"{minutes} {tr('min_short')} {seconds} {tr('sec_short')}"
                        if minutes else f"{seconds} {tr('sec_short')}")
            online = self._network_online
            full_text = tr("net_online" if online else "net_offline", m=duration)
            text = tr("net_online_short" if online else "net_offline_short") if self._header_compact else full_text
            color = ok_color if online else error_color
        self.network_label.setText(text)
        self.network_label.setAccessibleName(full_text)
        palette = self.network_label.palette()
        palette.setColor(QPalette.ColorRole.WindowText, QColor(color))
        palette.setColor(QPalette.ColorRole.Text, QColor(color))
        self.network_label.setPalette(palette)
        set_tooltip(self.network_label, tr("net_probe_hint"))

    def _network_checked(self, online: bool) -> None:
        if self._quitting:
            return
        previous = self._network_online
        self._network_online = online
        if previous != online:
            self._network_since = time.monotonic()
            if previous is not None:
                logger.info("Internet connection %s", "restored" if online else "lost")
                self._notify_network(online)
        self._update_network_status()
        self._update_tray()
        if self._maintenance:
            return
        if not online:
            if self._worker is not None and not self._network_cancelled:
                self._network_cancelled = True
                self._worker.cancel()
            if self._pending_refresh or self._worker is not None:
                self.statusBar().showMessage(tr("net_waiting"))
            return
        self._dispatch_refresh()
        if previous is False and not self._startup_waiting:
            self._check_due_sources()

    def _source_icon_key(self, source_id: int) -> str | None:
        avatar_key = self._avatar_urls.get(source_id)
        favicon_key = self._favicon_urls.get(source_id)
        if avatar_key and avatar_key in self._source_icons:
            return avatar_key
        if favicon_key and favicon_key in self._source_icons:
            return favicon_key
        return avatar_key or favicon_key

    def _notification_icon(self, source_id: int | None) -> tuple[Path | None, QIcon | None]:
        if source_id is not None:
            source = repo.get_source(source_id)
            if source is not None:
                kind = source.get("kind")
                if kind == TWITCH_DROPS_KIND:
                    icon_path = paths.ASSETS_IMAGES / "platforms" / "twitch_drops.png"
                    return icon_path, QIcon(str(icon_path))
                elif kind == STEAM_KIND:
                    icon_path = paths.ASSETS_IMAGES / "platforms" / "steam.png"
                    if not icon_path.is_file():
                        icon_path = paths.ASSETS_IMAGES / "platforms" / "steam.svg"
                    return icon_path, QIcon(str(icon_path))
                elif kind == EPIC_KIND:
                    icon_path = paths.ASSETS_IMAGES / "platforms" / "epic.png"
                    if not icon_path.is_file():
                        icon_path = paths.ASSETS_IMAGES / "platforms" / "epic.svg"
                    return icon_path, QIcon(str(icon_path))
        icon_key = self._source_icon_key(source_id) if source_id is not None else None
        source_icon = self._source_icons.get(icon_key) if icon_key else None
        icon_path = ImageCache(paths.IMAGES_CACHE).cached_path(icon_key) if icon_key else None
        return icon_path, source_icon

    def _group_items_by_store(self, items: list[dict]) -> list[list[dict]]:
        """Group notification items by their game-deals source."""
        groups: dict[int, list[dict]] = {}
        for item in items:
            source_id = item.get("source_id", 0)
            if source_id not in groups:
                groups[source_id] = []
            groups[source_id].append(item)
        return list(groups.values())

    def _notification_grouping(self, category: str) -> str:
        """Effective grouping mode for ``article``/``game_deals``/``twitch_drops``.

        ``inherit`` follows the global ``notify.mode``; invalid or missing
        values fall back to the safe grouped default.  ``by_store`` is valid
        for game deals only.
        """
        value = str(SETTINGS.get(f"notify.{category}_grouping", "inherit") or "inherit")
        if value == "inherit":
            value = str(SETTINGS.get("notify.mode", "summary") or "summary")
        allowed = ({"summary", "individual", "by_store"} if category == "game_deals"
                   else {"summary", "individual"})
        return value if value in allowed else "summary"

    def _notify_duration_ms(self) -> int:
        """How long a notification stays visible, in milliseconds."""
        try:
            value = int(SETTINGS.get("notify.duration_ms", 10_000))
        except (TypeError, ValueError, OverflowError):
            value = 10_000
        return max(0, value)

    def _show_notification(self, title: str, body: str, source_id: int | None = None,
                           failure_ids: set[int] | None = None) -> bool:
        """Queue a native Windows toast, with tray balloon fallback."""
        icon_path, _ = self._notification_icon(source_id)
        window_ref = weakref.ref(self)
        pending_ids = set(failure_ids or ())

        def failed() -> None:
            window = window_ref()
            if window is None:
                return
            if window._quitting:
                if pending_ids:
                    try:
                        repo.release_items_for_notification(pending_ids)
                    except DatabaseError:
                        pass
                return
            window.native_toast_failed.emit(title, body, source_id or 0, pending_ids)

        if self._toast_dispatcher.submit(
                title, body, icon_path, on_failure=failed,
                duration_ms=self._notify_duration_ms()):
            return True
        return self._show_tray_notification(title, body, source_id or 0)

    def _handle_native_toast_failure(self, title: str, body: str,
                                     source_id: int, item_ids: set[int]) -> None:
        if not self._quitting and self._show_tray_notification(title, body, source_id):
            return
        if not item_ids:
            return
        try:
            repo.release_items_for_notification(item_ids)
        except DatabaseError as exc:
            if not self._quitting:
                self.statusBar().showMessage(tr("err_db", err=str(exc)))
            return
        if not self._quitting:
            self._new_item_ids.update(item_ids)

    def _show_tray_notification(self, title: str, body: str, source_id: int) -> bool:
        try:
            if self._tray_available() and QSystemTrayIcon.supportsMessages():
                _, source_icon = self._notification_icon(source_id or None)
                timeout_ms = self._notify_duration_ms()
                if source_icon is not None and not source_icon.isNull():
                    self._tray.showMessage(title, body, source_icon, timeout_ms)
                else:
                    self._tray.showMessage(
                        title, body, QSystemTrayIcon.MessageIcon.Information, timeout_ms)
                return True
        except Exception:
            logger.log().debug("Tray notification failed", exc_info=True)
            return False
        return False

    def _notify_network(self, online: bool) -> None:
        if SETTINGS.get("offline_mode", False):
            return
        kind = "net_restored" if online else "net_lost"
        if not SETTINGS.get(f"notify.{kind}", online):
            return
        self._show_notification(tr(f"ntf_{kind}_title"), tr(f"ntf_{kind}_body"))
        sounds_enabled = (SETTINGS.get("sounds.enabled", True)
                          and SETTINGS.get("notify.mode", "summary") != "individual")
        if sounds_enabled:
            self._sound_player.play(
                SETTINGS.get(f"sounds.{kind}", DEFAULTS["sounds"][kind]),
                SETTINGS.get(f"sounds.{kind}_volume", SOUND_VOLUME_DEFAULT))

    def _network_monitor_finished(self) -> None:
        monitor = self._net_monitor
        self._net_monitor = None
        if monitor is not None:
            monitor.deleteLater()
        if self._closing:
            QTimer.singleShot(0, self.close)
        elif not self._quitting:
            self._network_online = None
            self._update_network_status()
            self.statusBar().showMessage(tr("net_monitor_failed"))

    def _panel(self) -> QFrame:
        panel = QFrame(self)
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)
        return panel

    def _sync_theme_actions(self) -> None:
        current = SETTINGS.get("theme", "light")
        for value, action in getattr(self, "_theme_actions", {}).items():
            action.setChecked(value == current)

    def _sync_language_actions(self) -> None:
        """Reflect the configured language in the tray submenu (TZ 1.2.1)."""
        current = str(SETTINGS.get("language", "ru"))
        for value, action in getattr(self, "_language_actions", {}).items():
            action.setChecked(value == current)

    def _retranslate_ui(self) -> None:
        self.setWindowTitle(tr("window_title"))
        self.file_menu.setTitle(tr("menu_file"))
        self.view_menu.setTitle(tr("menu_view"))
        self.tools_menu.setTitle(tr("menu_tools"))
        if hasattr(self, "main_tabs") and hasattr(self, "_source_articles_tab_index"):
            self.main_tabs.setTabText(self._sources_tab_index, tr("sources_title"))
            self.main_tabs.setTabText(self._articles_tab_index, tr("articles_title"))
            self.main_tabs.setTabText(self._source_articles_tab_index,
                                      tr("source_articles_title"))
            self._sync_source_articles_tab()

        for action, key in (
            (self.import_opml_action, "opml_import"),
            (self.export_opml_action, "opml_export"),
            (self.backup_action, "set_backup"),
            (self.restore_action, "set_restore"),
            (self.quit_action, "shortcut_quit"),
            (self.search_action, "shortcut_search"),
            (self.advanced_search_action, "article_search_title"),
            (self.next_item_action, "shortcut_next_item"),
            (self.next_unread_action, "action_next_unread"),
            (self.previous_item_action, "shortcut_prev_item"),
            (self.last_item_action, "shortcut_last_item"),
            (self.mark_read_action, "shortcut_mark_read"),
            (self.offline_action, "shortcut_offline"),
            (self.print_action, "viewer_print"),
            (self.export_article_action, "viewer_export"),
            (self.find_action, "viewer_find"),
            (self.refresh_action, "shortcut_refresh"),
            (self.daily_digest_action, "daily_digest_title"),
            (self.settings_action, "nav_settings"),
        ):
            action.setText(tr(key))
        opml_hint = tr("opml_hint")
        for action in (self.import_opml_action, self.export_opml_action):
            action.setToolTip(opml_hint)
            action.setStatusTip(opml_hint)
        for value, action in self._theme_actions.items():
            action.setText(tr(f"theme_{value}"))
        self._sync_pause_action()

        self.article_search_edit.setPlaceholderText(tr("search_placeholder"))
        self.viewer_find_edit.setPlaceholderText(tr("viewer_find_placeholder"))
        for button, text_key, tip_key in (
            (self.all_items_button, "chip_all", "nav_all"),
            (self.unread_button, "chip_unread", "nav_unread"),
            (self.priority_items_button, "chip_priority", "nav_priority"),
            (self.favorite_items_button, "chip_favorites", "nav_favorites"),
            (self.bookmarks_items_button, "chip_bookmarks", "nav_bookmarks"),
        ):
            button.setText(tr(text_key))
            set_tooltip(button, tr(tip_key))
        for combo, labels in (
            (self.article_sort_combo, ("sort_date_desc", "sort_date_asc", "sort_source",
                                       "sort_title", "sort_unread_first")),
            (self.article_group_combo, ("group_none", "group_date", "group_source")),
        ):
            for index, key in enumerate(labels):
                combo.setItemText(index, tr(key))
        self._refresh_tag_filter_combo()

        self._sources_heading.setText(tr("menu_sources"))
        self._source_filter_label.setText(tr("source_filter_label"))
        self._source_folder_label.setText(tr("add_source_folder"))
        self._source_sort_label.setText(tr("sort_label"))
        self.first_unread_source_button.setAccessibleName(tr("first_unread_source"))
        self.first_unread_source_button.setText(tr("first_unread_source_short"))
        self.first_error_source_button.setAccessibleName(tr("first_error_source"))
        self.first_error_source_button.setText(tr("first_error_source_short"))
        self.add_button.setText(tr("btn_add"))
        source_filter_keys = {
            "all": "all_sources", "priority": "filter_priority",
            "non_priority": "filter_non_priority", "rss": "source_filter_other",
            "fav_words": "filter_fav_words", "no_fav_words": "filter_no_fav_words",
            "status_ok": "filter_status_ok", "status_error": "filter_status_error",
        }
        for index in range(self.source_type_combo.count()):
            data = self.source_type_combo.itemData(index)
            if data in source_filter_keys:
                self.source_type_combo.setItemText(index, tr(source_filter_keys[data]))
            elif isinstance(data, str) and data in PLATFORMS and data != "rss":
                self.source_type_combo.setItemText(index, tr(PLATFORMS[data].i18n_key))
        self._refresh_folder_combo()
        sort_keys = {
            1: "col_name", 2: "col_count", 3: "col_status", 4: "col_priority",
            5: "col_favwords", 6: "col_type", 7: "col_added", 8: "col_changed",
        }
        for index in range(self.sort_field_combo.count()):
            data = self.sort_field_combo.itemData(index)
            self.sort_field_combo.setItemText(index, tr(sort_keys[data]))
        for index in range(self.sort_order_combo.count()):
            key = "sort_asc" if self.sort_order_combo.itemData(index) == 0 else "sort_desc"
            self.sort_order_combo.setItemText(index, tr(key))
        self.sources.setHorizontalHeaderLabels([
            tr("col_icon"), tr("col_name"), tr("col_count"), tr("col_status"),
            tr("col_priority"), tr("col_favwords"), tr("col_type"),
            tr("col_added"), tr("col_changed"),
        ])
        for button, key in (
            (self.refresh_selected_button, "ctx_refresh"),
            (self.refresh_all_button, "ctx_refresh_all"),
            (self.delete_button, "ctx_delete"),
            (self.diagnostics_button, "ctx_diagnostics"),
        ):
            button.setText(tr(key))

        self.items.setHorizontalHeaderLabels([tr(label_key) for _, label_key in ARTICLE_COLUMNS])
        self.empty_items_label.setText(tr("no_items"))
        self.more_button.setText(tr("items_more"))
        self.mark_unread_button.setText(tr("action_mark_unread"))
        self.podcast_button.setText(tr("podcast_play"))
        self.copy_link_button.setText(tr("ctx_copy_link"))
        self.open_button.setText(tr("viewer_open_original"))
        self.next_unread_button.setText(tr("action_next_unread"))
        self._fit_next_unread_button()
        QTimer.singleShot(0, self._fit_next_unread_button)
        if self._current_item is None:
            self.bookmark_button.setText(tr("action_bookmark"))
        else:
            key = "action_unbookmark" if self._current_item.get("is_bookmarked") else "action_bookmark"
            self.bookmark_button.setText(tr(key))
        for button, key in (
            (self.last_item_button, "shortcut_last_item"),
            (self.newest_item_button, "newest_item"),
            (self.favorite_words_button, "nav_favorites"),
            (self.priority_button, "header_priority"),
            (self.mark_sources_read_button, "mark_sources_read"),
            (self.mark_all_button, "mark_all_read_header"),
        ):
            self._set_header_button_text(button, tr(key))
        self.viewer.retranslate()
        if self._audio_player is not None:
            self._audio_player.retranslate()
        self._update_network_status()
        if self._unread_label_state is not None:
            self._set_unread_label(*self._unread_label_state)
        self._refresh_tooltips()

        if self._tray is not None:
            self._sync_language_actions()
            self._tray_show_action.setText(tr("tray_show"))
            self._tray_settings_action.setText(tr("tray_settings"))
            self._tray_check_action.setText(tr("tray_check_all"))
            self._tray_pause_action.setText(
                tr("tray_resume" if self._updates_paused else "tray_pause"))
            self._tray_theme_menu.setTitle(tr("tray_theme"))
            self._tray_language_menu.setTitle(tr("tray_language"))
            self._tray_quit_action.setText(tr("tray_quit"))
            for value, action in self._language_actions.items():
                action.setText(tr(f"lang_{value}"))
            self._update_tray()

        language = str(SETTINGS.get("language", "ru"))
        if language != self._ui_language and not self._maintenance:
            self._ui_language = language
            self._reload_items(preserve_selection=True)
        else:
            self._ui_language = language

    def _set_language(self, language: str) -> None:
        if language not in ("ru", "en") or self._quitting:
            return
        SETTINGS.set("language", language)
        self._refresh_sources()
        self._retranslate_ui()
        QMessageBox.information(self, tr("settings_title"), tr("restart_required"))

    def _set_theme(self, theme: str) -> None:
        """TZ 9.4: quick light/dark choice outside the settings dialog."""
        if theme not in ("light", "dark", "color") or self._quitting:
            return
        SETTINGS.set("theme", theme)
        self._sync_theme_actions()
        self._apply_appearance()

    def _apply_appearance(self) -> None:
        self._sync_theme_actions()
        app = QApplication.instance()
        font_styles = resolve_font_styles(SETTINGS.get("fonts", {}))
        interface_font = font_styles["interface"]
        font = QFont(str(interface_font["family"]))
        font.setPixelSize(int(interface_font["size"]))
        font.setBold(bool(interface_font["bold"]))
        font.setItalic(bool(interface_font["italic"]))
        if app is not None:
            app.setFont(font)
            self.setFont(font)

        theme = str(SETTINGS.get("theme", "light"))
        stylesheet = build_stylesheet(
            theme, SETTINGS.get("accent", DEFAULT_ACCENT),
            SETTINGS.get("base_color", ""), SETTINGS.get("ok_color", ""),
            SETTINGS.get("error_color", ""), SETTINGS.get("fonts", {}),
            SETTINGS.get("separator_color", ""),
            SETTINGS.get("article_selection_color", ""))
        # Application-wide so dialogs and menus get the same modern look.
        # Re-applying an identical sheet would re-polish every widget, so skip it.
        if app is not None:
            if app.styleSheet() != stylesheet:
                app.setStyleSheet(stylesheet)
        else:
            self.setStyleSheet(stylesheet)
        for view in (getattr(self, "items", None), getattr(self, "sources", None)):
            if view is not None:
                view.updateGeometry()
                view.viewport().update()
        if hasattr(self, "items"):
            self.items.doItemsLayout()
        if hasattr(self, "network_label"):
            self._update_network_status()
        if getattr(self, "_tray", None) is not None:
            self._build_tray_icons()
            self._tray_icon_state = None
        if hasattr(self, "unread_label") and hasattr(self, "_sources_panel"):
            # Recolor the combined unread/error counter for the new theme/accent.
            self._refresh_sources()
        if hasattr(self, "viewer") and getattr(self, "_current_item", None) is not None:
            self.viewer.show_article(self._current_item)
        elif hasattr(self, "viewer"):
            self.viewer.show_placeholder()
        for name in ("sources", "items", "viewer"):
            self._apply_panel_state(name)

    def _apply_panel_state(self, name: str) -> None:
        """Show/hide a main panel, remembered via settings."""
        panel = getattr(self, f"_{name}_panel", None)
        if panel is None:
            return
        splitter = self._articles_splitter if name in ("items", "viewer") else None
        collapsed = bool(SETTINGS.get(f"{name}_collapsed", False))
        if collapsed:
            if splitter is not None:
                sizes = splitter.sizes()
                if any(sizes):
                    self._panel_sizes[name] = sizes
            panel.hide()
        else:
            panel.show()
            if splitter is not None:
                sizes = self._panel_sizes.get(name)
                if sizes and len(sizes) == splitter.count():
                    splitter.setSizes(sizes)
        action = getattr(self, f"{name}_toggle_action", None)
        if action is not None:
            action.setText(tr(f"{name}_title"))
            action.setChecked(not collapsed)
            action.setToolTip(tr(f"{name}_expand" if collapsed else f"{name}_collapse"))
        if name == "viewer" and hasattr(self, "next_unread_button"):
            self._fit_next_unread_button()

    def _toggle_panel(self, name: str) -> None:
        collapsed = not bool(SETTINGS.get(f"{name}_collapsed", False))
        SETTINGS.set(f"{name}_collapsed", collapsed)
        self._apply_panel_state(name)

    def _restore_geometry(self) -> None:
        """Restore the last window geometry and splitter state if persisted."""
        value = SETTINGS.get("window_geometry")
        if isinstance(value, str) and value:
            try:
                self.restoreGeometry(QByteArray.fromHex(value.encode("ascii")))
            except (ValueError, TypeError):
                pass
        articles_state = SETTINGS.get("articles_splitter_state")
        articles_splitter = getattr(self, "_articles_splitter", None)
        if isinstance(articles_state, str) and articles_state and articles_splitter is not None:
            try:
                articles_splitter.restoreState(QByteArray.fromHex(articles_state.encode("ascii")))
            except (ValueError, TypeError, AttributeError):
                pass

    def _save_geometry(self) -> None:
        values = {"window_geometry": bytes(self.saveGeometry()).hex()}
        articles_splitter = getattr(self, "_articles_splitter", None)
        if articles_splitter is not None:
            values["articles_splitter_state"] = bytes(articles_splitter.saveState()).hex()
        SETTINGS.apply_changes(values)

    def _build_window_icons(self) -> None:
        """TZ 12.2: cache the two base icons shared by the window and the tray."""
        self._window_icons: dict[bool, QIcon] = {}
        for unread, filename in ((False, "no-news.png"), (True, "have-news.png")):
            image = QPixmap(str(paths.ICONS_DIR / filename))
            self._window_icons[unread] = QIcon(image) if not image.isNull() else self.windowIcon()

    def _update_window_icon(self) -> None:
        unread = bool(self._tray_unread)
        if unread == self._window_icon_state:
            return
        icon = self._window_icons.get(unread)
        if icon is not None:
            self.setWindowIcon(icon)
        self._window_icon_state = unread

    def _build_tray_icons(self) -> None:
        """Render tray badges from the current theme and status colors."""
        _, error_color = status_colors(
            SETTINGS.get("ok_color", ""), SETTINGS.get("error_color", ""),
            str(SETTINGS.get("theme", "light")))
        priority_color = normalize_hex(str(SETTINGS.get("accent", "")))
        icons: dict[tuple[bool, bool, bool], QIcon] = {}
        for unread in (False, True):
            base_icon = self._window_icons[unread]
            for priority in (False, True):
                icon = QIcon()
                for size in (16, 24, 32, 48, 64, 128):
                    pixmap = base_icon.pixmap(size, size)
                    if pixmap.isNull():
                        pixmap = QPixmap(size, size)
                        pixmap.fill(Qt.GlobalColor.transparent)
                    if priority and unread:
                        painter = QPainter(pixmap)
                        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                        diameter = pixmap.width() * 0.34
                        margin = max(1.0, pixmap.width() * 0.04)
                        painter.setPen(QPen(QColor("white"), max(1.0, pixmap.width() * 0.05)))
                        painter.setBrush(QColor(priority_color))
                        painter.drawEllipse(QRectF(pixmap.width() - diameter - margin, margin,
                                                   diameter, diameter))
                        painter.end()
                    icon.addPixmap(pixmap)
                icons[unread, False, priority] = icon
                marked = QIcon()
                for size in (16, 24, 32, 48, 64, 128):
                    pixmap = icon.pixmap(size, size)
                    painter = QPainter(pixmap)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    diameter = pixmap.width() * 0.4
                    margin = max(1.0, pixmap.width() * 0.04)
                    painter.setPen(QPen(QColor("white"), max(1.0, pixmap.width() * 0.06)))
                    painter.setBrush(QColor(error_color))
                    painter.drawEllipse(QRectF(pixmap.width() - diameter - margin,
                                               pixmap.height() - diameter - margin,
                                               diameter, diameter))
                    painter.end()
                    marked.addPixmap(pixmap)
                icons[unread, True, priority] = marked
        self._tray_icons = icons

    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self._build_tray_icons()
        self._tray = QSystemTrayIcon(self.windowIcon(), self)
        self._update_tray()
        menu = QMenu(self)
        self._tray_menu = menu
        self._tray_show_action = menu.addAction(tr("tray_show"), self._restore_window)
        self._tray_settings_action = menu.addAction(tr("tray_settings"), self._open_settings_from_tray)
        self._tray_check_action = menu.addAction(tr("tray_check_all"), self._refresh_all)
        self._tray_pause_action = menu.addAction(tr("tray_pause"), self._toggle_updates)
        self._tray_theme_menu = menu.addMenu(tr("tray_theme"))
        self._tray_theme_menu.setObjectName("trayThemeMenu")
        for action in self._theme_actions.values():
            self._tray_theme_menu.addAction(action)
        self._tray_language_menu = menu.addMenu(tr("tray_language"))
        self._tray_language_menu.setObjectName("trayLanguageMenu")
        language_group = QActionGroup(self)
        language_group.setExclusive(True)
        self._language_actions = {}
        for value in ("ru", "en"):
            action = language_group.addAction(tr(f"lang_{value}"))
            action.setObjectName(f"language{value.capitalize()}Action")
            action.setCheckable(True)
            action.triggered.connect(
                lambda checked=False, language=value: self._set_language(language))
            self._tray_language_menu.addAction(action)
            self._language_actions[value] = action
        self._sync_language_actions()
        menu.addSeparator()
        self._tray_quit_action = menu.addAction(tr("tray_quit"), self._quit_application)
        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._tray_activated)
        self._tray.show()

    def _update_tray(self) -> None:
        self._update_window_icon()
        if self._tray is None:
            return
        error = self._tray_source_error or self._network_online is False
        priority = self._tray_priority_unread and self._tray_unread
        state = self._tray_unread, error, priority
        if state != self._tray_icon_state:
            self._tray.setIcon(self._tray_icons[state])
            self._tray_icon_state = state
        key = ("tray_tooltip_priority" if priority else
               "tray_tooltip_have_news" if self._tray_unread else "tray_tooltip_no_news")
        tooltip = tr(key)
        if error:
            tooltip += "\n" + tr("tray_tooltip_error")
        set_tooltip(self._tray, tooltip)

    def _tray_available(self) -> bool:
        return (self._tray is not None and self._tray.isVisible()
                and QSystemTrayIcon.isSystemTrayAvailable())

    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self._restore_window()

    def _restore_window(self) -> None:
        if self._quitting:
            return
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def apply_startup_view(self) -> None:
        """Hide the window right after launch when requested and a tray exists."""
        if SETTINGS.get("start_minimized", False) and self._tray_available():
            self.hide()

    def restore_from_activation(self) -> None:
        """Public entry point for the single-instance activation signal."""
        self._restore_window()

    def _sync_article_features(self) -> None:
        search_enabled = bool(SETTINGS.get("article_search_enabled", True))
        digest_enabled = bool(SETTINGS.get("daily_digest_enabled", True))
        self.advanced_search_action.setVisible(search_enabled)
        self.daily_digest_action.setVisible(digest_enabled)
        dialog = self._article_feature_dialog
        if isinstance(dialog, SavedSearchDialog) and not search_enabled:
            dialog.close()
        if isinstance(dialog, DigestDialog) and not digest_enabled:
            dialog.close()
        if digest_enabled:
            if not self._daily_digest_timer.isActive():
                self._daily_digest_timer.start()
        else:
            self._daily_digest_timer.stop()
            self._daily_digest_startup_timer.stop()

    def _article_feature_finished(self, dialog: QDialog) -> None:
        if self._article_feature_dialog is dialog:
            self._article_feature_dialog = None

    def _close_article_feature_dialog(self) -> None:
        dialog = self._article_feature_dialog
        if dialog is not None:
            self._article_feature_dialog = None
            dialog.close()

    def _show_article_feature_dialog(self, dialog: QDialog) -> None:
        self._close_article_feature_dialog()
        self._article_feature_dialog = dialog
        dialog.finished.connect(lambda _result, target=dialog: self._article_feature_finished(target))
        dialog.finished.connect(dialog.deleteLater)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _open_article_search(self) -> None:
        if (self._maintenance or self._quitting
                or not SETTINGS.get("article_search_enabled", True)):
            return
        current = self._article_feature_dialog
        if isinstance(current, SavedSearchDialog):
            current.show()
            current.raise_()
            current.activateWindow()
            return
        dialog = SavedSearchDialog(repo.list_sources(include_hidden=False), repo.list_tags(), self)
        dialog.article_open_requested.connect(self._open_article_by_id)
        self._show_article_feature_dialog(dialog)

    def _open_daily_digest(self) -> DigestDialog | None:
        if (self._maintenance or self._quitting
                or not SETTINGS.get("daily_digest_enabled", True)):
            return None
        current = self._article_feature_dialog
        if isinstance(current, DigestDialog):
            current.generate()
            current.show()
            current.raise_()
            current.activateWindow()
            return current
        dialog = DigestDialog(self)
        dialog.refresh_requested.connect(dialog.generate)
        dialog.article_open_requested.connect(self._open_article_by_id)
        self._show_article_feature_dialog(dialog)
        return dialog

    def _check_daily_digest(self) -> None:
        if (self._quitting or self._maintenance
                or not SETTINGS.get("daily_digest_enabled", True)):
            return
        try:
            hour, minute = (int(part) for part in str(
                SETTINGS.get("daily_digest_time", "08:00")).split(":"))
        except (TypeError, ValueError):
            return
        current = time.localtime()
        if (current.tm_hour, current.tm_min) < (hour, minute):
            return
        today = date.today().isoformat()
        if repo.DB.get_meta(DAILY_DIGEST_META_KEY) == today:
            return
        if repo.unread_stats()[0]:
            self._open_daily_digest()
        repo.DB.set_meta(DAILY_DIGEST_META_KEY, today)

    def _open_article_by_id(self, item_id: int) -> None:
        if self._maintenance or self._quitting:
            return
        entry = repo.get_item(item_id)
        if entry is None:
            return
        table_item = None
        for row in range(self.items.rowCount()):
            candidate = self.items.item(row, 0)
            if candidate is not None and candidate.data(SOURCE_ROLE) == entry["id"]:
                table_item = candidate
                break
        with QSignalBlocker(self.items):
            self.items.setCurrentItem(table_item)
        if table_item is not None:
            self.items.scrollToItem(table_item)
        self._display_article(entry, table_item)
        self._restore_window()
        dialog = self._article_feature_dialog
        if isinstance(dialog, DigestDialog):
            dialog.generate()
        elif isinstance(dialog, SavedSearchDialog):
            dialog.mark_article_read(entry["id"])

    def _quit_application(self) -> None:
        self._quitting = True
        self.close()

    @staticmethod
    def _wait_worker(worker, name: str, timeout_ms: int = 8000) -> None:
        """Wait for a QThread without letting a stuck job freeze application exit."""
        if worker is None:
            return
        if not worker.wait(timeout_ms):
            logger.warning("%s did not stop within %s ms", name, timeout_ms)

    def shutdown(self) -> None:
        self._quitting = True
        self._save_geometry()
        self._close_video_player()
        self._close_audio_player()
        self._close_article_feature_dialog()
        self._schedule_timer.stop()
        self._daily_digest_timer.stop()
        self._daily_digest_startup_timer.stop()
        self._auto_backup_timer.stop()
        self._opml_backup_timer.stop()
        self._log_cleanup_timer.stop()
        self._network_timer.stop()
        if self._net_monitor is not None:
            self._net_monitor.cancel()
            self._wait_worker(self._net_monitor, "network monitor")
        self._sound_player.stop()
        if self._worker is not None:
            self._worker.cancel()
            self._wait_worker(self._worker, "refresh worker")
        if self._opml_worker is not None:
            self._opml_worker.requestInterruption()
            self._wait_worker(self._opml_worker, "OPML worker")
        if self._opml_backup_worker is not None:
            self._opml_backup_worker.requestInterruption()
            self._wait_worker(self._opml_backup_worker, "OPML backup worker")
        if self._backup_worker is not None:
            self._backup_worker.requestInterruption()
            self._wait_worker(self._backup_worker, "backup worker", timeout_ms=15000)
        if self._article_worker is not None:
            self._article_worker.cancel()
            self._wait_worker(self._article_worker, "article worker")
        if self._rules_worker is not None:
            self._wait_worker(self._rules_worker, "rules worker")
        if self._prune_worker is not None:
            self._wait_worker(self._prune_worker, "prune worker")
        if self._cache_clean_worker is not None:
            self._wait_worker(self._cache_clean_worker, "cache clean worker")
        if self._fav_words_worker is not None:
            self._wait_worker(self._fav_words_worker, "favorite words worker")
        self.viewer.stop_images()
        self.viewer.wait_for_images()
        if self._favicon_worker is not None:
            self._favicon_worker.cancel()
            self._wait_worker(self._favicon_worker, "favicon worker")
        if self._avatar_worker is not None:
            self._avatar_worker.cancel()
            self._wait_worker(self._avatar_worker, "avatar worker")
        self._toast_dispatcher.shutdown()
        # Only drain deferred deletes; processEvents() here could re-enter UI
        # slots while the window is already being torn down.
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        if self._tray is not None:
            self._tray.hide()

    def _apply_first_check_choice(self, choice: str, source_ids: set[int]) -> None:
        """TZ 10.3: apply the first-check decision (notify / mark read / later)."""
        if choice == "mark_read":
            self._first_run_mark_read.update(source_ids)
        elif choice == "notify":
            self._first_run_mark_read.difference_update(source_ids)
        elif choice == "later":
            self._updates_paused = True
            self._startup_waiting = True
            self._sync_pause_action()
            if self._tray_pause_action is not None:
                self._tray_pause_action.setText(tr("tray_resume"))

    def _ask_first_check_after_import(self, source_ids: set[int]) -> None:
        """TZ 10.3: a restored database or an imported OPML recreates the
        source set, so ask the first-check question about its publications.
        A plain first app start does not ask: nothing has been imported yet."""
        dialog = FirstRunDialog(self, import_context=True)
        dialog.exec()
        self._apply_first_check_choice(dialog.choice(), source_ids)

    def _begin_automatic_updates(self) -> None:
        if self._quitting or self._maintenance or self._updates_paused:
            return
        mode = SETTINGS.get("startup_check_mode", "if_due")
        # When enabled, the startup check always produces one grouped notification;
        # it has no effect on subsequent checks.
        self._startup_grouped_pending = bool(SETTINGS.get("notify.startup_grouped", False))
        if mode == "never":
            # No startup check at all, so nothing to group.
            self._startup_grouped_pending = False
            self._startup_waiting = True
            self._schedule_timer.start(_integer_setting("check_interval_min") * 60_000)
        elif mode == "always":
            self._schedule_timer.start(SCHEDULER_POLL_MS)
            self._start_refresh([source["id"] for source in repo.list_sources() if source["enabled"]],
                                automatic=True)
        else:
            self._check_due_sources()

    def _check_due_sources(self) -> None:
        if (self._quitting or self._maintenance or self._updates_paused
                or SETTINGS.get("offline_mode", False)):
            return
        self._startup_waiting = False
        self._schedule_timer.start(SCHEDULER_POLL_MS)
        if self._worker is None:
            now = time.monotonic()
            interval_minutes = _integer_setting("check_interval_min")
            self._start_refresh([source["id"] for source in repo.due_sources(interval_minutes)
                                 if self._retry_deadlines.get(source["id"], 0) <= now], automatic=True)
            if self._pending_refresh and self._net_monitor is not None:
                self._net_monitor.request_check()

    def _prune_if_configured(self) -> bool:
        if self._quitting or self._maintenance:
            return False
        days = _integer_setting("retention_days")
        maximum = _integer_setting("retention_max_per_source")
        if not days and not maximum:
            return False
        if self._prune_worker is not None:
            self._prune_retry = True
            return False
        worker = PruneWorker(
            days, maximum, self,
            preserve_bookmarks=bool(SETTINGS.get("retention_preserve_bookmarks", True)))
        worker.done.connect(self._prune_finished)
        worker.failed.connect(self._prune_failed)
        worker.finished.connect(self._prune_worker_finished)
        worker.finished.connect(worker.deleteLater)
        self._prune_worker = worker
        worker.start()
        return False

    def _prune_finished(self, removed: int) -> None:
        if removed and not self._closing and not self._quitting:
            self._refresh_sources()
            self._reload_items(preserve_selection=True)

    def _prune_failed(self, message: str) -> None:
        if not self._closing and not self._quitting:
            self.statusBar().showMessage(tr("err_db", err=message))

    def _prune_worker_finished(self) -> None:
        self._prune_worker = None
        retry = self._prune_retry
        self._prune_retry = False
        if retry and not self._closing and not self._quitting:
            QTimer.singleShot(0, self._prune_if_configured)

    def _open_settings_from_tray(self) -> None:
        self._restore_window()
        self._open_settings()

    def _apply_settings_effects(self) -> None:
        sounds_enabled = (SETTINGS.get("sounds.enabled", True)
                          and SETTINGS.get("notify.mode", "summary") != "individual")
        if not sounds_enabled:
            self._sound_player.stop()
        self._request_favicons()
        logger.update_size_limit(SETTINGS.get("log_max_size_mb", 2))
        load_images = bool(SETTINGS.get("load_images", True))
        offline = bool(SETTINGS.get("offline_mode", False))
        self.viewer.set_images_enabled(load_images and not offline)
        if not load_images or offline:
            for name in ("_favicon_worker", "_avatar_worker"):
                worker = getattr(self, name, None)
                if worker is not None:
                    worker.cancel()
        self._apply_appearance()
        self._retranslate_ui()

        self._sync_language_actions()
        self._apply_source_columns()
        self._apply_article_columns()
        self._sync_article_controls()
        self._update_offline_state()
        self._schedule_auto_backup()
        self._schedule_opml_backup()
        self._sync_article_features()
        self._refresh_sources()
        self._apply_source_sort()
        self._sync_article_controls()
        self._update_tray()
        self._update_actions()
        self._refresh_tooltips()

    def _open_settings(self) -> None:
        if self._maintenance or self._quitting:
            return
        dialog = SettingsDialog(self)
        dialog.backup_requested.connect(lambda: self._backup_database(dialog))
        dialog.restore_requested.connect(lambda: self._restore_database(dialog))
        dialog.reset_db_requested.connect(lambda: self._reset_database(dialog))
        dialog.reset_all_requested.connect(lambda: self._reset_all(dialog))
        dialog.shortcut_requested.connect(lambda: self._create_desktop_shortcut(dialog))
        dialog.rules_requested.connect(lambda: self._edit_rules(dialog))
        dialog.tags_requested.connect(lambda: self._edit_tags(dialog))
        try:
            self._edit_settings(dialog)
        finally:
            dialog.deleteLater()

    def _edit_settings(self, dialog: SettingsDialog) -> None:
        while dialog.exec() == QDialog.DialogCode.Accepted:
            values = dialog.values()
            previous_language = SETTINGS.get("language", "ru")
            previous_article_sort = SETTINGS.get("article_sort", "date_desc")
            previous_article_group = SETTINGS.get("article_group", "none")
            previous_search_full_text = SETTINGS.get("search_full_text", True)
            previous_interval = _integer_setting("check_interval_min")
            previous_autostart = bool(SETTINGS.get("autostart", False))
            previous_twitch_drops = bool(SETTINGS.get("twitch_drops_enabled", False))
            previous_game_deals = bool(SETTINGS.get("game_deals_enabled", True))
            previous_game_deals_mode = SETTINGS.get(
                "game_deals_import_mode", DEFAULTS["game_deals_import_mode"])
            previous_game_deal_providers = SETTINGS.get(
                "game_deals_providers", DEFAULTS["game_deals_providers"])
            previous_cheapshark_stores = SETTINGS.get(
                "game_deals_cheapshark_stores", DEFAULTS["game_deals_cheapshark_stores"])
            backup_path = None
            if dialog.backup_reason:
                backup_path = paths.BACKUPS_DIR / (
                    f"koala_settings_before_{dialog.backup_reason}_" + time.strftime("%Y%m%d_%H%M%S")
                    + "_" + uuid.uuid4().hex[:8] + ".json")
                saved = SETTINGS.apply_changes(values, backup_path=backup_path)
            else:
                saved = SETTINGS.apply_changes(values)
            if not saved:
                message = "settings_backup_save_error" if backup_path is not None else "settings_save_error"
                QMessageBox.critical(self, tr("error_title"), tr(message))
                continue
            current_twitch_drops = bool(SETTINGS.get("twitch_drops_enabled", False))
            current_game_deals = bool(SETTINGS.get("game_deals_enabled", True))
            current_game_deals_mode = SETTINGS.get(
                "game_deals_import_mode", DEFAULTS["game_deals_import_mode"])
            current_game_deal_providers = SETTINGS.get(
                "game_deals_providers", DEFAULTS["game_deals_providers"])
            current_cheapshark_stores = SETTINGS.get(
                "game_deals_cheapshark_stores", DEFAULTS["game_deals_cheapshark_stores"])
            if (current_twitch_drops != previous_twitch_drops
                    or current_game_deals != previous_game_deals
                    or current_game_deals_mode != previous_game_deals_mode
                    or current_game_deal_providers != previous_game_deal_providers
                    or current_cheapshark_stores != previous_cheapshark_stores):
                try:
                    repo.sync_builtin_sources(
                        twitch_drops=current_twitch_drops, game_deals=current_game_deals,
                        game_deal_providers=current_game_deal_providers,
                        cheapshark_stores=current_cheapshark_stores,
                        game_deals_import_mode=current_game_deals_mode)
                except DatabaseError as exc:
                    rolled_back = SETTINGS.apply_changes({
                        "twitch_drops_enabled": previous_twitch_drops,
                        "game_deals_enabled": previous_game_deals,
                        "game_deals_import_mode": previous_game_deals_mode,
                        "game_deals_providers": previous_game_deal_providers,
                        "game_deals_cheapshark_stores": previous_cheapshark_stores,
                    })
                    message = tr("err_db", err=str(exc)) if rolled_back else tr("settings_save_error")
                    QMessageBox.critical(self, tr("error_title"), message)
                    continue
            autostart_error = None
            desired_autostart = bool(SETTINGS.get("autostart", False))
            if desired_autostart != previous_autostart:
                ok, err = self._apply_windows_autostart(desired_autostart)
                if not ok:
                    SETTINGS.set("autostart", previous_autostart)
                    autostart_error = err or tr("autostart_error")
            interval = _integer_setting("check_interval_min")
            if interval != previous_interval:
                difference = (interval - previous_interval) * 60
                self._retry_deadlines = {source_id: deadline + difference
                                         for source_id, deadline in self._retry_deadlines.items()}
                if not self._updates_paused and not self._quitting:
                    if self._startup_waiting:
                        self._schedule_timer.start(interval * 60_000)
                    else:
                        self._check_due_sources()
            self._apply_settings_effects()
            articles_changed = (previous_article_sort != SETTINGS.get("article_sort")
                                or previous_article_group != SETTINGS.get("article_group")
                                or previous_search_full_text != SETTINGS.get("search_full_text"))
            pruned = self._prune_if_configured()
            if articles_changed or pruned:
                self._reload_items()
            self._request_full_text()
            messages = []
            if backup_path is not None:
                messages.append(tr("settings_applied_with_backup", path=str(backup_path)))
            if SETTINGS.get("language", "ru") != previous_language:
                messages.append(tr("restart_required"))
            if autostart_error:
                messages.append(autostart_error)
            if messages:
                QMessageBox.information(self, tr("settings_title"), "\n\n".join(messages))
            return

    def _sync_pause_action(self) -> None:
        self.pause_action.setText(tr("ctx_resume_updates" if self._updates_paused else "ctx_pause_updates"))
        self.pause_action.setIcon(self.style().standardIcon(
            QStyle.StandardPixmap.SP_MediaPlay if self._updates_paused else QStyle.StandardPixmap.SP_MediaPause))

    def _toggle_updates(self) -> None:
        if self._quitting or self._maintenance:
            return
        self._updates_paused = not self._updates_paused
        self._sync_pause_action()
        if self._tray_pause_action is not None:
            self._tray_pause_action.setText(
                tr("tray_resume" if self._updates_paused else "tray_pause"))
        if self._updates_paused:
            self._schedule_timer.stop()
        else:
            self._check_due_sources()

    def _selected_source_ids(self) -> list[int]:
        return [int(self.sources.item(index.row(), 1).data(SOURCE_ROLE))
                for index in self.sources.selectionModel().selectedRows()]

    def _selected_sources_data(self) -> list[dict]:
        source_ids = set(self._selected_source_ids())
        if not source_ids:
            return []
        return [source for source in repo.list_sources(include_hidden=True)
                if source["id"] in source_ids]

    @staticmethod
    def _source_sort_setting() -> tuple[int, Qt.SortOrder]:
        """Read the persisted TZ 4.8 sort, falling back to name ascending."""
        value = SETTINGS.get("source_sort", [1, 0])
        try:
            column, order = int(value[0]), int(value[1])
        except (TypeError, ValueError, IndexError):
            column, order = 1, 0
        if not 0 <= column < SOURCE_COLUMN_COUNT:
            column = NAME_COLUMN
        if order not in (0, 1):
            order = 0
        return column, Qt.SortOrder(order)

    @staticmethod
    def _source_columns_setting() -> list[bool]:
        value = SETTINGS.get("source_columns", list(DEFAULT_SOURCE_COLUMNS))
        if not valid_source_columns(value):
            return list(DEFAULT_SOURCE_COLUMNS)
        flags = list(value)
        flags[NAME_COLUMN] = True
        return flags

    def _apply_source_columns(self) -> None:
        flags = self._source_columns_setting()
        for index, visible in enumerate(flags):
            self.sources.setColumnHidden(index, not visible)
        column, order = self._source_sort_setting()
        if not flags[column]:
            # Sorting by a hidden column is confusing; fall back to the name.
            SETTINGS.set("source_sort", [NAME_COLUMN, order.value])
            self._sync_sort_combos(NAME_COLUMN, order.value)

    @staticmethod
    def _article_columns_setting() -> list[bool]:
        value = SETTINGS.get("article_columns", list(DEFAULT_ARTICLE_COLUMNS))
        if not valid_article_columns(value):
            return list(DEFAULT_ARTICLE_COLUMNS)
        flags = list(value)
        flags[TITLE_COLUMN] = True
        return flags

    def _apply_article_columns(self) -> None:
        flags = self._article_columns_setting()
        for index, visible in enumerate(flags):
            self.items.setColumnHidden(index, not visible)

    def _apply_source_sort(self) -> None:
        column, order = self._source_sort_setting()
        self.sources.sortItems(column, order)

    def _sync_sort_combos(self, column: int, order: int) -> None:
        for combo, value in ((self.sort_field_combo, column),
                             (self.sort_order_combo, order)):
            index = combo.findData(value)
            if index >= 0 and combo.currentIndex() != index:
                with QSignalBlocker(combo):
                    combo.setCurrentIndex(index)

    def _apply_sort_combos(self) -> None:
        """TZ 4.8: apply the sort picked in the source panel dropdowns."""
        column = self.sort_field_combo.currentData()
        order = self.sort_order_combo.currentData()
        if not isinstance(column, int) or not isinstance(order, int):
            return
        SETTINGS.set("source_sort", [column, order])
        self._apply_source_sort()

    def _on_source_sort_changed(self, column: int, order: Qt.SortOrder) -> None:
        if not self._quitting:
            order_value = order.value
            SETTINGS.set("source_sort", [column, order_value])
            # Keep the panel dropdowns in sync with header-click sorting.
            self._sync_sort_combos(column, order_value)

    @staticmethod
    def _font_signature(font_styles: dict) -> tuple:
        return tuple((role, tuple(sorted(style.items())))
                     for role, style in sorted(font_styles.items()))

    @staticmethod
    def _source_status_palette(font_styles: dict) -> dict[str, str]:
        ok_color, error_color = status_colors(
            SETTINGS.get("ok_color", ""), SETTINGS.get("error_color", ""),
            str(SETTINGS.get("theme", "light")))
        disabled_color = font_styles["disabled"]["color"] or DISABLED_COLOR
        return {
            "ok": ok_color,
            "error": error_color,
            "checking": CHECKING_COLOR,
            "disabled": disabled_color,
            "hidden": disabled_color,
            "never": disabled_color,
        }

    def _source_row_signature(self, source: dict, total: int, unread: int, status: str,
                              has_words: bool, font_styles: dict,
                              palette_items: tuple, font_signature: tuple,
                              accent: str, show_tooltips: bool, language: str) -> tuple:
        icon_key = self._source_icon_key(source["id"])
        source_icon = self._source_icons.get(icon_key, self.windowIcon())
        return (
            source["name"], source["kind"], source["url"], source["enabled"], source["hidden"],
            source["priority"], source["added_at"], source["updated_at"], source["last_error"],
            total, unread, status, has_words, _source_type_key(source),
            error_text(source["last_error"]), font_signature,
            palette_items, accent, source_icon.cacheKey(), show_tooltips, language,
        )

    def _build_source_cells(self, source: dict, total: int, unread: int, status: str,
                            has_words: bool, font_styles: dict, icon: QIcon,
                            palette: dict[str, str], accent: str,
                            disabled_color: str) -> list[QTableWidgetItem]:
        source_id = source["id"]
        status_label = tr(f"status_{status}")
        status_tip = error_text(source["last_error"]) or status_label
        status_mark = "●" if status in ("ok", "error", "checking") else "○"
        status_color = palette.get(status, palette["disabled"])
        status_item = _NumericItem(status_mark)
        status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        status_item.setForeground(QColor(status_color))
        status_item.setData(SORT_ROLE, {"error": 0, "checking": 1, "ok": 2,
                                        "never": 3, "disabled": 4, "hidden": 5}.get(status, 9))
        set_tooltip(status_item, status_tip)

        priority_item = _NumericItem("▲" if source["priority"] else "")
        priority_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if source["priority"]:
            font = font_for_role("table_cell", font_styles)
            font.setBold(True)
            priority_item.setFont(font)
        set_tooltip(priority_item, tr("filter_priority") if source["priority"] else "")

        fav_item = _NumericItem("●" if has_words else "")
        fav_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if has_words:
            fav_item.setForeground(QColor(accent))
        set_tooltip(fav_item, tr("col_favwords") if has_words else "")

        # Use Twitch Drops icon for twitch_drops sources
        source_kind = source.get("kind", "rss")
        if source_kind == TWITCH_DROPS_KIND:
            icon_path = paths.ASSETS_IMAGES / "platforms" / "twitch_drops.png"
            if icon_path.is_file():
                source_icon = QIcon(str(icon_path))
            else:
                source_icon = icon
        else:
            source_icon = self._source_icons.get(self._source_icon_key(source_id), icon)
        
        cells = [
            QTableWidgetItem(source_icon, ""),
            QTableWidgetItem(source["name"]),
            _NumericItem(f"{total} ({unread})" if unread else str(total)),
            status_item,
            priority_item,
            fav_item,
            QTableWidgetItem(tr(_source_type_key(source))),
            _NumericItem(_short_date(source["added_at"])),
            _NumericItem(_short_date(source["updated_at"])),
        ]
        cells[1].setFont(font_for_role("source_name", font_styles))
        if source["hidden"]:
            font = font_for_role("disabled", font_styles)
            font.setItalic(True)
            cells[1].setFont(font)
            cells[1].setForeground(QColor(disabled_color))
        if unread > 0:
            font = cells[1].font()
            font.setBold(True)
            cells[1].setFont(font)
        cells[2].setData(SORT_ROLE, total)
        cells[2].setData(SOURCE_UNREAD_ROLE, unread)
        cells[4].setData(SORT_ROLE, int(bool(source["priority"])))
        cells[5].setData(SORT_ROLE, int(has_words))
        cells[7].setData(SORT_ROLE, source["added_at"] or 0)
        cells[8].setData(SORT_ROLE, source["updated_at"] or 0)
        set_tooltip(cells[1], source["name"])
        return cells

    def _refresh_sources(self) -> None:
        if self._maintenance:
            return
        font_styles = resolve_font_styles(SETTINGS.get("fonts", {}))
        selected = set(self._selected_source_ids())
        all_sources = repo.list_sources(include_hidden=self._show_hidden)
        sources = all_sources
        self._source_count = len(sources)
        words = repo.list_words()
        with_words = repo.sources_with_words()
        all_words = any(word["scope"] == "all" for word in words)
        if self._source_filter != "all":
            if self._source_filter == "priority":
                sources = [source for source in sources if source["priority"]]
            elif self._source_filter == "non_priority":
                sources = [source for source in sources if not source["priority"]]
            elif self._source_filter == "fav_words":
                sources = [source for source in sources if source["id"] in with_words]
            elif self._source_filter == "no_fav_words":
                sources = [source for source in sources if source["id"] not in with_words]
            elif self._source_filter == "status_ok":
                sources = [source for source in sources
                           if source["enabled"] and source["last_status"] == "ok"]
            elif self._source_filter == "status_error":
                sources = [source for source in sources
                           if source["enabled"] and source["last_status"] == "error"]
            elif self._source_filter.startswith("site:"):
                site = self._source_filter[5:]
                hosts = []
                for source in sources:
                    host = (urlsplit(source["url"]).hostname or "").lower()
                    if host.startswith("www."):
                        host = host[4:]
                    if host == site:
                        hosts.append(source)
                sources = hosts
            else:
                sources = [source for source in sources if source["kind"] == self._source_filter]
        if self._source_folder_filter == "none":
            sources = [source for source in sources if source["folder_id"] is None]
        elif self._source_folder_filter != "all":
            sources = [source for source in sources
                       if source["folder_id"] == self._source_folder_filter]
        self._filtered_source_ids = [source["id"] for source in sources]
        self._refresh_folder_combo()
        counts = repo.source_item_counts()
        icon = self.windowIcon()
        self._favicon_urls = {}
        self._favicon_enabled = set()
        self._avatar_urls = {}
        self._avatar_enabled = set()
        needs_source_icons = any(
            self._notification_grouping(category) != "summary"
            for category in ("article", "game_deals", "twitch_drops"))
        visible_source_ids = {source["id"] for source in sources}
        for source in all_sources:
            if not safe_image_url(source["url"]):
                continue
            address = urlsplit(source["url"])
            favicon_url = urlunsplit(
                (address.scheme, address.netloc, "/favicon.ico", "", ""))
            self._favicon_urls[source["id"]] = favicon_url
            alias = channel_page_url(source["url"])  # TZ 4.4: real channel avatar
            if alias is not None:
                # The worker gets the feed URL: it derives the channel page
                # itself and caches the avatar under the feed URL alias key.
                self._avatar_urls[source["id"]] = source["url"]
            if not source["enabled"] or source["hidden"]:
                continue
            if alias is not None and source["id"] in visible_source_ids:
                self._avatar_enabled.add(source["url"])
            if ((alias is None and source["id"] in visible_source_ids)
                    or needs_source_icons):
                self._favicon_enabled.add(favicon_url)
        palette = self._source_status_palette(font_styles)
        palette_items = tuple(sorted(palette.items()))
        font_signature = self._font_signature(font_styles)
        accent = normalize_hex(str(SETTINGS.get("accent", DEFAULT_ACCENT)))
        disabled_color = font_styles["disabled"]["color"] or DISABLED_COLOR
        show_tooltips = bool(SETTINGS.get("show_tooltips", True))
        language = str(SETTINGS.get("language", "ru"))
        current_rows: dict[int, int] = {}
        for row in range(self.sources.rowCount()):
            name_item = self.sources.item(row, NAME_COLUMN)
            if name_item is not None:
                source_id = name_item.data(SOURCE_ROLE)
                if source_id is not None:
                    current_rows[int(source_id)] = row
        desired_ids = {source["id"] for source in sources}
        reuse_rows = len(current_rows) == len(sources) and current_rows.keys() == desired_ids
        blocker = QSignalBlocker(self.sources)
        self.sources.setSortingEnabled(False)
        if not reuse_rows:
            self.sources.setRowCount(len(sources))
            current_rows = {source["id"]: row for row, source in enumerate(sources)}
        for source in sources:
            source_id = source["id"]
            total = counts.get(source_id, {}).get("total", 0)
            unread = counts.get(source_id, {}).get("unread", 0)
            status = "checking" if source_id in self._checking else source["last_status"]
            if not source["enabled"]:
                status = "disabled"
            elif source["hidden"]:
                status = "hidden"
            has_words = all_words or source_id in with_words
            signature = self._source_row_signature(
                source, total, unread, status, has_words, font_styles,
                palette_items, font_signature, accent, show_tooltips, language)
            row = current_rows[source_id]
            if reuse_rows and self._source_row_signatures.get(source_id) == signature:
                continue
            cells = self._build_source_cells(
                source, total, unread, status, has_words, font_styles, icon,
                palette, accent, disabled_color)
            for column, cell in enumerate(cells):
                cell.setData(SOURCE_ROLE, source_id)
                self.sources.setItem(row, column, cell)
            self._source_row_signatures[source_id] = signature
        self._source_row_signatures = {
            source_id: signature for source_id, signature in self._source_row_signatures.items()
            if source_id in desired_ids}
        self.sources.setSortingEnabled(True)
        for row in range(self.sources.rowCount()):
            source_id = self.sources.item(row, 1).data(SOURCE_ROLE)
            if source_id in selected:
                self.sources.selectionModel().select(
                    self.sources.model().index(row, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        del blocker
        articles, source_count = repo.unread_stats()
        self._tray_unread = articles > 0
        self._tray_priority_unread = any(
            source["priority"] and counts.get(source["id"], {}).get("unread", 0)
            for source in all_sources)
        self._tray_source_error = any(
            source["enabled"] and source["last_status"] == "error" for source in all_sources)
        self._update_tray()  # also drives the window/taskbar icon (TZ 12.2)
        self._set_unread_label(articles, source_count, all_sources)
        self._update_type_combo(all_sources)
        self._update_actions()
        self._sync_source_articles_tab()
        self._request_favicons()
        self._request_avatars()

    def _request_favicons(self) -> None:
        if (self._quitting or SETTINGS.get("offline_mode", False)
                or not SETTINGS.get("load_images", True) or self._favicon_worker is not None):
            return
        urls = list(dict.fromkeys(url for url in self._favicon_urls.values()
                                 if url in self._favicon_enabled and url not in self._favicon_attempted))[:64]
        if not urls:
            return
        self._favicon_attempted.update(urls)
        self._favicon_worker = ImageWorker(urls, self, icon=True)
        self._favicon_worker.loaded.connect(self._favicon_loaded)
        self._favicon_worker.finished.connect(self._favicons_finished)
        self._favicon_worker.start()

    def _favicon_loaded(self, url, image) -> None:
        if self._quitting or not SETTINGS.get("load_images", True):
            return
        scaled = image.scaled(64, 64, Qt.AspectRatioMode.KeepAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
        icon = QIcon(QPixmap.fromImage(scaled))
        self._source_icons[url] = icon
        for row in range(self.sources.rowCount()):
            source_id = self.sources.item(row, 0).data(SOURCE_ROLE)
            if self._source_icon_key(source_id) == url:
                self.sources.item(row, 0).setIcon(icon)

    def _favicons_finished(self) -> None:
        worker = self._favicon_worker
        self._favicon_worker = None
        if worker.cancelled:
            self._favicon_attempted.difference_update(url for url in worker.urls
                                                      if url not in self._source_icons)
        worker.deleteLater()
        if self._closing:
            QTimer.singleShot(0, self.close)
        else:
            self._request_favicons()

    def _request_avatars(self) -> None:
        """TZ 4.4: channel avatars instead of the generic YouTube favicon."""
        if (self._quitting or SETTINGS.get("offline_mode", False)
                or not SETTINGS.get("load_images", True)
                or self._avatar_worker is not None):
            return
        urls = list(dict.fromkeys(url for url in self._avatar_urls.values()
                                  if url in self._avatar_enabled and url not in self._avatar_attempted))[:32]
        if not urls:
            return
        self._avatar_attempted.update(urls)
        self._avatar_worker = AvatarWorker(urls, self)
        self._avatar_worker.loaded.connect(self._avatar_loaded)
        self._avatar_worker.finished.connect(self._avatars_finished)
        self._avatar_worker.start()

    def _avatar_loaded(self, feed_url, image) -> None:
        if self._quitting or not SETTINGS.get("load_images", True):
            return
        scaled = image.scaled(64, 64, Qt.AspectRatioMode.KeepAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
        icon = QIcon(QPixmap.fromImage(scaled))
        self._source_icons[feed_url] = icon
        for row in range(self.sources.rowCount()):
            cell = self.sources.item(row, 0)
            if self._avatar_urls.get(cell.data(SOURCE_ROLE)) == feed_url:
                cell.setIcon(icon)

    def _avatars_finished(self) -> None:
        worker = self._avatar_worker
        self._avatar_worker = None
        if worker.cancelled:
            self._avatar_attempted.difference_update(url for url in worker.urls
                                                     if url not in self._source_icons)
        worker.deleteLater()
        if self._closing:
            QTimer.singleShot(0, self.close)
        else:
            self._refresh_sources()
            self._request_avatars()

    def _images_finished(self) -> None:
        if self._closing:
            QTimer.singleShot(0, self.close)

    def _update_actions(self) -> None:
        self.backup_action.setEnabled(self._database_idle())
        self.restore_action.setEnabled(self._database_idle())
        self.centralWidget().setEnabled(not self._maintenance)
        menu_idle = not self._maintenance and not self._quitting
        self.settings_action.setEnabled(menu_idle)
        self.pause_action.setEnabled(menu_idle)
        self.offline_action.setEnabled(menu_idle)
        self.advanced_search_action.setEnabled(
            menu_idle and bool(SETTINGS.get("article_search_enabled", True)))
        self.daily_digest_action.setEnabled(
            menu_idle and bool(SETTINGS.get("daily_digest_enabled", True)))
        if self._tray_pause_action is not None:
            self._tray_pause_action.setEnabled(not self._maintenance and not self._quitting)
        opml_idle = self._opml_worker is None and not self._quitting and not self._maintenance
        self.import_opml_action.setEnabled(opml_idle)
        self.export_opml_action.setEnabled(opml_idle)
        selected = bool(self._selected_source_ids())
        busy = self._worker is not None or self._maintenance
        deletable = any(not is_system_source(source) for source in self._selected_sources_data())
        self.refresh_selected_button.setEnabled(selected and not busy)
        self.refresh_all_button.setEnabled(self._source_count > 0 and not busy)
        self.delete_button.setEnabled(deletable)
        self.first_unread_source_button.setEnabled(
            not self._quitting and self._first_unread_source_row() is not None)
        self.first_error_source_button.setEnabled(
            not self._quitting and bool(self._error_source_rows()))
        self.priority_button.setEnabled(selected)
        self.mark_sources_read_button.setEnabled(selected)
        self.diagnostics_button.setEnabled(len(self._selected_source_ids()) == 1 and not self._quitting)
        rows = self.sources.selectionModel().selectedRows()
        self.priority_button.setChecked(bool(rows) and all(
            self.sources.item(index.row(), 4).data(SORT_ROLE) for index in rows))
        set_tooltip(self.priority_button,
                    tr("ctx_priority_off" if self.priority_button.isChecked() else "ctx_priority_on"))
        if self._tray_check_action is not None:
            self._tray_check_action.setEnabled(not busy and not self._quitting)

    def _refresh_tooltips(self) -> None:
        """Re-apply tooltip policy to widgets not rebuilt by a settings save."""
        for button, key in (
            (self.all_items_button, "nav_all"),
            (self.unread_button, "nav_unread"),
            (self.priority_items_button, "nav_priority"),
            (self.favorite_items_button, "nav_favorites"),
            (self.bookmarks_items_button, "nav_bookmarks"),
            (self.last_item_button, "shortcut_last_item"),
            (self.newest_item_button, "newest_item"),
            (self.favorite_words_button, "nav_favorites"),
            (self.mark_sources_read_button, "mark_sources_read"),
            (self.mark_all_button, "mark_all_read_header"),
            (self.next_unread_button, "action_next_unread"),
            (self.first_unread_source_button, "first_unread_source"),
            (self.first_error_source_button, "first_error_source"),
        ):
            set_tooltip(button, tr(key))
        set_tooltip(self.priority_button,
                    tr("ctx_priority_off" if self.priority_button.isChecked() else "ctx_priority_on"))
        if self._current_item is not None:
            key = ("action_unbookmark" if self._current_item.get("is_bookmarked")
                   else "action_bookmark")
            set_tooltip(self.bookmark_button, tr(key))
        set_tooltip(self.tag_filter_combo, tr("tag_filter"))
        set_tooltip(self.network_label, tr("net_probe_hint"))
        for row in range(self.items.rowCount()):
            item = self.items.item(row, 0)
            if item is not None and item.data(SOURCE_ROLE) is not None:
                set_tooltip(item, str(item.data(ARTICLE_TITLE_ROLE) or item.text()))

    def _first_unread_source_row(self) -> int | None:
        for row in range(self.sources.rowCount()):
            count_item = self.sources.item(row, 2)
            if count_item is not None and count_item.data(SOURCE_UNREAD_ROLE):
                return row
        return None

    def _select_first_unread_source(self) -> None:
        if self._maintenance or self._quitting:
            return
        row = self._first_unread_source_row()
        if row is None:
            return
        name_item = self.sources.item(row, NAME_COLUMN)
        self.sources.setCurrentCell(row, NAME_COLUMN)
        if name_item is not None:
            self.sources.scrollToItem(name_item)

    def _error_source_rows(self) -> list[int]:
        """Rows of enabled sources whose last check failed, in current table order."""
        status_column = SOURCE_COLUMN_KEYS.index("status")
        rows: list[int] = []
        sources_by_id: dict[int, dict] = {}
        try:
            for source in repo.list_sources(include_hidden=self._show_hidden):
                sources_by_id[int(source["id"])] = source
        except DatabaseError:
            sources_by_id = {}
        for row in range(self.sources.rowCount()):
            name_item = self.sources.item(row, NAME_COLUMN)
            if name_item is None:
                continue
            source_id = name_item.data(SOURCE_ROLE)
            if source_id is None:
                continue
            source = sources_by_id.get(int(source_id))
            if source is not None:
                is_error = bool(source["enabled"]) and source["last_status"] == "error"
            else:
                # Fall back to the rendered status cell if repo data is unavailable.
                status_item = self.sources.item(row, status_column)
                is_error = (status_item is not None
                            and status_item.data(SORT_ROLE) == 0
                            and not self.sources.isColumnHidden(status_column))
            if is_error:
                rows.append(row)
        return rows

    def _select_next_error_source(self) -> None:
        """Cycle through sources with an error: first, then next, then next, ..."""
        if self._maintenance or self._quitting:
            return
        rows = self._error_source_rows()
        if not rows:
            return
        current_row = self.sources.currentRow()
        # First click (or a selection outside the error list) goes to the first
        # error source; while standing on one, each click moves to the next.
        if current_row in rows:
            next_row = next((row for row in rows if row > current_row), rows[0])
        else:
            next_row = rows[0]
        name_item = self.sources.item(next_row, NAME_COLUMN)
        self.sources.setCurrentCell(next_row, NAME_COLUMN)
        if name_item is not None:
            self.sources.scrollToItem(name_item)

    def _on_source_selection(self) -> None:
        self._update_actions()
        was_all = self._article_view_mode == "all"
        self._sync_source_articles_tab()
        if was_all and self._article_view_mode == "all":
            # The general "Articles" tab stays filtered by the selected source
            # (unless switching modes already reloaded the list).
            self._reload_items()

    def _on_main_tab_changed(self, index: int) -> None:
        if not hasattr(self, "_articles_splitter"):
            return
        if index == self._articles_tab_index:
            self._switch_article_view("all")
        elif index == self._source_articles_tab_index:
            ids = self._selected_source_ids()
            if len(ids) != 1:
                self.main_tabs.setCurrentIndex(self._articles_tab_index)
                return
            self._switch_article_view("source", ids[0])

    def _switch_article_view(self, mode: str, source_id: int | None = None) -> None:
        """Switch the shared article pane between the all/source article tabs."""
        target_layout = (self._source_articles_layout if mode == "source"
                         else self._all_articles_layout)
        same_mode = (mode == self._article_view_mode
                     and (mode != "source"
                          or source_id == self._source_articles_source_id))
        if same_mode:
            self._place_articles_splitter(target_layout)
            return
        self._save_article_view_position()
        if mode == "source" and source_id != self._source_articles_source_id:
            self._article_view_state["source"] = (None, 0)
        self._article_view_mode = mode
        self._source_articles_source_id = source_id if mode == "source" else None
        self._place_articles_splitter(target_layout)
        self._reload_items()
        self._restore_article_view_position()

    def _place_articles_splitter(self, target_layout) -> None:
        """Move the single list+reader splitter into the active article tab."""
        splitter = self._articles_splitter
        if splitter.parentWidget() is target_layout.parentWidget():
            return
        sizes = splitter.sizes()
        for layout in (self._all_articles_layout, self._source_articles_layout):
            if layout.indexOf(splitter) >= 0:
                layout.removeWidget(splitter)
        target_layout.addWidget(splitter, 1)
        if any(sizes):
            splitter.setSizes(sizes)

    def _save_article_view_position(self) -> None:
        if self._article_view_mode not in self._article_view_state:
            return
        item = self._current_item
        item_id = int(item["id"]) if item is not None and item.get("id") is not None else None
        self._article_view_state[self._article_view_mode] = (
            item_id, self.viewer.verticalScrollBar().value())

    def _restore_article_view_position(self) -> None:
        item_id, scroll = self._article_view_state.get(
            self._article_view_mode, (None, 0))
        target = None
        if item_id is not None:
            for row in range(self.items.rowCount()):
                item = self.items.item(row, 0)
                if item is not None and item.data(SOURCE_ROLE) == item_id:
                    target = item
                    break
        with QSignalBlocker(self.items):
            self.items.setCurrentItem(target)
        if target is None:
            self.viewer.verticalScrollBar().setValue(0)
            return
        self._show_item(target, None)
        self.items.scrollToItem(target)
        self.viewer.verticalScrollBar().setValue(scroll)

    def _sync_source_articles_tab(self) -> None:
        """Enable the source-articles tab only when exactly one source is selected."""
        if (not hasattr(self, "main_tabs") or not hasattr(self, "sources")
                or not hasattr(self, "items")):
            return
        ids = self._selected_source_ids()
        enabled = len(ids) == 1 and not self._quitting
        active = self.main_tabs.currentIndex() == self._source_articles_tab_index
        if not enabled and active:
            # Disable the page only after moving the shared pane to "All articles".
            self.main_tabs.setCurrentIndex(self._articles_tab_index)
            active = False
        self.main_tabs.setTabEnabled(self._source_articles_tab_index, enabled)
        if enabled:
            source = repo.get_source(ids[0]) or {}
            name = source.get("name") or tr("source_articles_title")
            self.main_tabs.setTabToolTip(
                self._source_articles_tab_index,
                tr("source_articles_tab_hint", name=name))
        else:
            self.main_tabs.setTabToolTip(
                self._source_articles_tab_index,
                tr("source_articles_disabled_hint"))
        if enabled and active:
            self._switch_article_view("source", ids[0])

    def _set_scope(self, scope: str) -> None:
        self._scope = scope
        for button, value in (
            (self.all_items_button, "all"),
            (self.unread_button, "unread"),
            (self.priority_items_button, "priority"),
            (self.favorite_items_button, "favorites"),
        ):
            button.setChecked(scope == value)
        self.bookmarks_items_button.setChecked(scope == "bookmarks")
        self._reload_items()

    # -- Article search, sort, grouping and keyboard navigation ---------------
    def _sync_article_controls(self) -> None:
        """Reflect persisted article preferences in the header controls."""
        for combo, key, default in (
            (self.article_sort_combo, "article_sort", "date_desc"),
            (self.article_group_combo, "article_group", "none"),
        ):
            value = str(SETTINGS.get(key, default))
            index = combo.findData(value)
            if index >= 0 and combo.currentIndex() != index:
                with QSignalBlocker(combo):
                    combo.setCurrentIndex(index)
        for button, value in (
            (self.all_items_button, "all"),
            (self.unread_button, "unread"),
            (self.priority_items_button, "priority"),
            (self.favorite_items_button, "favorites"),
        ):
            button.setChecked(self._scope == value)
        self.bookmarks_items_button.setChecked(self._scope == "bookmarks")

    def _on_article_search_changed(self) -> None:
        self._search_timer.start()

    def _on_article_sort_changed(self) -> None:
        value = self.article_sort_combo.currentData()
        if value is not None:
            SETTINGS.set("article_sort", value)
            self._reload_items()

    def _on_article_group_changed(self) -> None:
        value = self.article_group_combo.currentData()
        if value is not None:
            SETTINGS.set("article_group", value)
            self._reload_items()

    def _refresh_tag_filter_combo(self) -> None:
        """Rebuild the tag filter while preserving a still-valid selection."""
        current = self._tag_filter_id
        combo = self.tag_filter_combo
        blocker = QSignalBlocker(combo)
        combo.clear()
        combo.addItem(tr("tag_all"), None)
        for tag in repo.list_tags():
            combo.addItem(tag["name"], tag["id"])
        index = combo.findData(current) if current is not None else 0
        target = index if index >= 0 else 0
        combo.setCurrentIndex(target)
        del blocker
        if index < 0:
            self._tag_filter_id = None

    def _on_tag_filter_changed(self) -> None:
        if self._maintenance:
            return
        self._tag_filter_id = self.tag_filter_combo.currentData()
        self._reload_items()

    def _focus_article_search(self) -> None:
        self.article_search_edit.setFocus()
        self.article_search_edit.selectAll()

    def _select_next_item(self) -> None:
        self._move_item_selection(1)

    def _select_previous_item(self) -> None:
        self._move_item_selection(-1)

    def _fit_next_unread_button(self) -> None:
        button = self.next_unread_button
        if button is None:
            return
        button.setMinimumWidth(max(button.minimumWidth(), button.sizeHint().width()))

    def _select_last_item(self) -> None:
        self._move_item_selection(0, to_end=True)

    def _current_source_id(self) -> int | None:
        """The current source: a single selected source, else the shown article's source."""
        selected = self._selected_source_ids()
        if len(selected) == 1:
            return selected[0]
        if self._current_item is not None:
            try:
                return int(self._current_item["source_id"])
            except (KeyError, TypeError, ValueError):
                return None
        return None

    def _select_newest_item(self) -> None:
        """Jump to the newest (most recently published) entry in the current source."""
        if self._maintenance or self._quitting:
            return
        source_id = self._current_source_id()
        # Load every remaining page so the freshest entry is considered too.
        while not self.more_button.isHidden():
            previous_count = self.items.rowCount()
            self._load_more()
            if self.items.rowCount() == previous_count:
                break
        best_row = None
        best_key = None
        for row in range(self.items.rowCount()):
            cell = self.items.item(row, 0)
            if cell is None:
                continue
            item_id = cell.data(SOURCE_ROLE)
            if item_id is None:
                continue
            entry = repo.get_item(item_id)
            if entry is None:
                continue
            if source_id is not None and int(entry["source_id"]) != source_id:
                continue
            key = (float(entry["published"]) if entry.get("published") is not None else 0.0,
                   int(item_id))
            if best_key is None or key > best_key:
                best_key = key
                best_row = row
        if best_row is None:
            return
        target = self.items.item(best_row, 0)
        self.items.setCurrentCell(best_row, 0)
        if target is not None:
            self.items.scrollToItem(target, QAbstractItemView.ScrollHint.PositionAtTop)

    def _select_next_unread_item(self) -> None:
        current_row = self.items.currentRow()
        row = current_row + 1
        while True:
            while row < self.items.rowCount():
                item = self.items.item(row, 0)
                if item is not None and item.data(SOURCE_ROLE) is not None and item.data(ARTICLE_UNREAD_ROLE):
                    self.items.setCurrentCell(row, 0)
                    self.items.scrollToItem(item)
                    return
                row += 1
            if self.more_button.isHidden():
                break
            previous_count = self.items.rowCount()
            self._load_more()
            if self.items.rowCount() == previous_count:
                break
        for row in range(0, current_row):
            item = self.items.item(row, 0)
            if item is not None and item.data(SOURCE_ROLE) is not None and item.data(ARTICLE_UNREAD_ROLE):
                self.items.setCurrentCell(row, 0)
                self.items.scrollToItem(item)
                return

    def _move_item_selection(self, step: int, to_end: bool = False) -> None:
        rows = [row for row in range(self.items.rowCount())
                if self.items.item(row, 0).data(SOURCE_ROLE) is not None]
        if not rows:
            return
        current = self.items.currentRow()
        if to_end:
            index = len(rows) - 1
        else:
            if current in rows:
                index = rows.index(current)
            else:
                index = 0 if step > 0 else len(rows) - 1
            index = max(0, min(len(rows) - 1, index + step))
        target = self.items.item(rows[index], 0)
        self.items.setCurrentCell(rows[index], 0)
        if target is not None:
            self.items.scrollToItem(target, QAbstractItemView.ScrollHint.EnsureVisible)

    def _set_item_read_state(self, item: QTableWidgetItem, is_read: bool) -> None:
        row = self.items.row(item)
        for column in range(self.items.columnCount()):
            cell = self.items.item(row, column)
            if cell is not None:
                cell.setData(ARTICLE_UNREAD_ROLE, not is_read)

    def _mark_current_read(self) -> None:
        entry = self._current_item
        if entry is None:
            return
        if entry["is_read"]:
            return
        repo.mark_items_read([entry["id"]])
        entry["is_read"] = 1
        self.mark_unread_button.setEnabled(True)
        self.mark_read_action.setEnabled(False)
        for row in range(self.items.rowCount()):
            item = self.items.item(row, 0)
            if item is not None and item.data(SOURCE_ROLE) == entry["id"]:
                self._set_item_read_state(item, True)
        self._update_source_read_state(entry["source_id"])

    def _toggle_current_bookmark(self) -> None:
        entry = self._current_item
        if entry is None:
            return
        bookmarked = not bool(entry.get("is_bookmarked"))
        repo.set_bookmark(entry["id"], bookmarked)
        entry["is_bookmarked"] = int(bookmarked)
        self.bookmark_button.setText(tr("action_unbookmark" if bookmarked else "action_bookmark"))
        set_tooltip(self.bookmark_button,
                    tr("action_unbookmark" if bookmarked else "action_bookmark"))
        self._reload_items(preserve_selection=True)

    def _mark_current_unread(self) -> None:
        entry = self._current_item
        if entry is None:
            return
        repo.mark_items_unread([entry["id"]])
        entry["is_read"] = 0
        self.mark_unread_button.setEnabled(False)
        self.mark_read_action.setEnabled(True)
        for row in range(self.items.rowCount()):
            item = self.items.item(row, 0)
            if item is not None and item.data(SOURCE_ROLE) == entry["id"]:
                self._set_item_read_state(item, False)
        self._update_source_read_state(entry["source_id"])

    def _toggle_offline_mode(self) -> None:
        offline = not bool(SETTINGS.get("offline_mode", False))
        if not SETTINGS.set("offline_mode", offline):
            QMessageBox.warning(self, tr("warning_title"), tr("settings_save_error"))
            return
        self._update_offline_state()
        if not offline:
            self._check_due_sources()

    def _update_offline_state(self) -> None:
        offline = bool(SETTINGS.get("offline_mode", False))
        self.offline_action.setChecked(offline)
        if offline:
            if self._worker is not None:
                self._worker.cancel()
            for name in ("_article_worker", "_favicon_worker", "_avatar_worker"):
                worker = getattr(self, name, None)
                if worker is not None and hasattr(worker, "cancel"):
                    worker.cancel()
            self._close_video_player()
            self._close_audio_player()
            self._pending_refresh.clear()
        self.viewer.set_images_enabled(
            not offline and bool(SETTINGS.get("load_images", True)))
        self._update_network_status()

    def _print_article(self) -> None:
        if self._current_item is None:
            return
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        dialog = QPrintDialog(printer, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.viewer.print_(printer)

    def _export_article(self) -> None:
        if self._current_item is None:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, tr("viewer_export_title"), "", tr("viewer_export_filter"))
        if not filename:
            return
        path = Path(filename)
        if path.suffix.lower() not in {".html", ".htm"}:
            path = path.with_suffix(".html")
        try:
            path.write_text(self.viewer.toHtml(), encoding="utf-8")
        except OSError:
            QMessageBox.warning(self, tr("error_title"), tr("viewer_export_error"))
        else:
            self.statusBar().showMessage(tr("viewer_export_done"))

    def _toggle_article_find(self) -> None:
        visible = not self.viewer_find_edit.isVisible()
        self.viewer_find_edit.setVisible(visible)
        if visible:
            self.viewer_find_edit.setFocus()
            self.viewer_find_edit.selectAll()
        else:
            self.viewer_find_edit.clear()
            self.viewer.setTextCursor(QTextCursor(self.viewer.document()))

    def _find_in_article(self) -> None:
        text = self.viewer_find_edit.text()
        if not text:
            return
        document = self.viewer.document()
        cursor = document.find(text, self.viewer.textCursor())
        if cursor.isNull():
            cursor = document.find(text)
        if not cursor.isNull():
            self.viewer.setTextCursor(cursor)

    def _article_group_key(self, entry: dict, group: str):
        if group == "source":
            return ("source", entry["source_id"])
        if group == "date":
            timestamp = entry.get("published")
            if timestamp is None:
                return ("date", "unknown")
            day = time.strftime("%Y-%m-%d", time.localtime(timestamp))
            return ("date", day)
        return None

    def _article_group_label(self, key, group: str) -> str:
        if key is None:
            return ""
        if key[0] == "source":
            return str(key[1])  # replaced by source name in _load_more
        if key[0] == "date":
            if key[1] == "unknown":
                return tr("group_older")
            today = date.fromtimestamp(time.time())
            yesterday = today - timedelta(days=1)
            if key[1] == today.isoformat():
                return tr("group_today")
            if key[1] == yesterday.isoformat():
                return tr("group_yesterday")
            return time.strftime(tr("short_date_format"), time.strptime(key[1], "%Y-%m-%d"))
        return ""

    def _set_source_filter(self) -> None:
        self._source_filter = self.source_type_combo.currentData()
        blocker = QSignalBlocker(self.sources)
        self.sources.clearSelection()
        del blocker
        self._refresh_sources()
        self._reload_items()

    def _set_source_folder_filter(self, index: int) -> None:
        self._source_folder_filter = self.source_folder_combo.itemData(index)
        blocker = QSignalBlocker(self.sources)
        self.sources.clearSelection()
        del blocker
        self._refresh_sources()
        self._reload_items()

    def _update_type_combo(self, sources: list[dict]) -> None:
        """Platform icons + auto entries for sites holding 2+ plain-RSS feeds.

        A site (domain without www) enters the filter list when at least two
        sources share it and leaves when they drop back to one."""
        combo = self.source_type_combo
        current = combo.currentData()
        icon_by_kind: dict[str, QIcon] = dict(self._platform_icons)
        icon_by_site: dict[str, QIcon] = {}
        domain_counts: dict[str, int] = {}
        for source in sources:
            source_id = source["id"]
            key = self._avatar_urls.get(source_id) or self._favicon_urls.get(source_id)
            icon = self._source_icons.get(key) if key is not None else None
            if icon is not None and icon.isNull():
                icon = None
            kind = source["kind"]
            if icon is not None:
                icon_by_kind.setdefault(kind, icon)
            if kind == "rss":
                host = (urlsplit(source["url"]).hostname or "").lower()
                if host.startswith("www."):
                    host = host[4:]
                if host and "." in host:
                    domain_counts[host] = domain_counts.get(host, 0) + 1
                    if icon is not None:
                        icon_by_site.setdefault(host, icon)
        site_items = [f"site:{domain}" for domain, count in sorted(domain_counts.items())
                      if count >= 2]

        blocker = QSignalBlocker(combo)
        for index in range(combo.count()):
            data = combo.itemData(index)
            if isinstance(data, str) and data in icon_by_kind:
                combo.setItemIcon(index, icon_by_kind[data])
        for index in reversed(range(combo.count())):
            data = combo.itemData(index)
            if isinstance(data, str) and data.startswith("site:"):
                combo.removeItem(index)
        insert_at = combo.count()
        for index in range(combo.count()):
            if combo.itemData(index) in ("fav_words", "no_fav_words",
                                          "status_ok", "status_error"):
                insert_at = index
                break
        for offset, data in enumerate(site_items):
            domain = data[5:]
            item_index = insert_at + offset
            combo.insertItem(item_index, f"{domain} ({domain_counts[domain]})", data)
            # PySide6 6.12 drops the icon argument of (text, userData, icon):
            # the icon has to be assigned through setItemIcon afterwards.
            icon = icon_by_site.get(domain)
            if icon is not None:
                combo.setItemIcon(item_index, icon)
        index = combo.findData(current) if current is not None else -1
        target = index if index >= 0 else combo.findData("all")
        combo.setCurrentIndex(target)
        del blocker
        if index < 0 and current not in (None, "all"):
            self._source_filter = "all"
            # The table was built with the old filter; rebuild it from scratch.
            QTimer.singleShot(0, self._refresh_sources)

    def _refresh_folder_combo(self) -> None:
        """Rebuild the folder filter, keeping the current selection when possible."""
        combo = self.source_folder_combo
        current = self._source_folder_filter
        blocker = QSignalBlocker(combo)
        combo.clear()
        combo.addItem(tr("folder_all"), "all")
        combo.addItem(tr("add_source_no_folder"), "none")
        for folder in repo.list_folders():
            combo.addItem(folder["name"], folder["id"])
        index = combo.findData(current)
        combo.setCurrentIndex(index if index >= 0 else 0)
        if index < 0:
            self._source_folder_filter = "all"
        del blocker

    def _reload_items(self, preserve_selection: bool = False) -> None:
        if self._maintenance:
            return
        if not preserve_selection:
            self._pending_article_id = None
            if self._article_worker is not None:
                self._article_worker.cancel()
        selected_item = self.items.currentItem()
        selected_id = selected_item.data(SOURCE_ROLE) if preserve_selection and selected_item else None
        scroll_value = self.viewer.verticalScrollBar().value() if preserve_selection else 0
        with QSignalBlocker(self.items):
            self.items.setRowCount(0)
        self._cursor = None
        self._offset = 0
        if not preserve_selection:
            self._clear_current_article()
        self._load_more()
        restored = False
        if selected_id is not None:
            for row in range(self.items.rowCount()):
                item = self.items.item(row, 0)
                if item.data(SOURCE_ROLE) == selected_id:
                    with QSignalBlocker(self.items):
                        self.items.setCurrentItem(item)
                    self._show_item(item, None)
                    self.viewer.verticalScrollBar().setValue(scroll_value)
                    restored = True
                    break
        if not restored:
            with QSignalBlocker(self.items):
                self.items.setCurrentItem(None)
            self._show_item(None, None)

    def _load_more(self) -> None:
        if self._maintenance:
            return
        if (self._article_view_mode == "source"
                and self._source_articles_source_id is not None):
            source_id = self._source_articles_source_id
            source_ids = None
        else:
            selected = self._selected_source_ids()
            source_id = selected[0] if len(selected) == 1 else None
            source_ids = (self._filtered_source_ids
                          if self._source_filter != "all" else None)
        sort = str(SETTINGS.get("article_sort", "date_desc"))
        group = str(SETTINGS.get("article_group", "none"))
        search = self.article_search_edit.text()
        use_cursor = (sort == "date_desc" and group == "none"
                      and not search.strip() and self._tag_filter_id is None)
        page = repo.list_items(
            scope=self._scope, source_id=source_id, limit=PAGE_SIZE,
            before=self._cursor if use_cursor else None,
            source_ids=source_ids,
            sort=sort, search=search, tag_id=self._tag_filter_id,
            offset=0 if use_cursor else self._offset,
            include_full_text=bool(SETTINGS.get("search_full_text", True)))
        last_group = None
        if self.items.rowCount():
            previous = self.items.item(self.items.rowCount() - 1, 0)
            if previous is not None:
                last_group = previous.data(ARTICLE_GROUP_KEY_ROLE)
        source_names = ({source["id"]: source["name"] for source in repo.list_sources()}
                        if group == "source" else {})
        for entry in page:
            key = self._article_group_key(entry, group)
            if key != last_group:
                last_group = key
                if key is not None:
                    label = self._article_group_label(key, group)
                    if key[0] == "source":
                        label = source_names.get(key[1], label)
                    header = QTableWidgetItem(label)
                    header.setFlags(Qt.ItemFlag.NoItemFlags)
                    header.setData(SOURCE_ROLE, None)
                    header.setData(ARTICLE_GROUP_ROLE, True)
                    header.setData(ARTICLE_GROUP_KEY_ROLE, key)
                    row = self.items.rowCount()
                    self.items.setRowCount(row + 1)
                    self.items.setItem(row, TITLE_COLUMN, header)
                    self.items.setSpan(row, TITLE_COLUMN, 1, ARTICLE_COLUMN_COUNT)
            title = entry["title"] or tr("untitled")
            title = _item_marks(entry) + title
            row = self.items.rowCount()
            self.items.setRowCount(row + 1)
            title_item = QTableWidgetItem(title)
            title_item.setData(ARTICLE_GROUP_KEY_ROLE, key)
            type_item = QTableWidgetItem(tr(_source_type_key({
                "kind": entry.get("source_kind") or "rss",
                "url": entry.get("source_url") or "",
            })))
            source_item = QTableWidgetItem(str(entry["source_name"] or ""))
            date_item = QTableWidgetItem(format_date(entry["published"]))
            for column, item in enumerate((title_item, type_item, source_item, date_item)):
                item.setData(SOURCE_ROLE, entry["id"])
                item.setData(ITEM_ROLE, entry["source_id"])
                item.setData(ARTICLE_TITLE_ROLE, title)
                item.setData(ARTICLE_SOURCE_ROLE, entry["source_name"])
                item.setData(ARTICLE_UNREAD_ROLE, not bool(entry["is_read"]))
                self.items.setItem(row, column, item)
            set_tooltip(title_item, title)
            set_tooltip(type_item, type_item.text())
            set_tooltip(source_item, str(entry["source_name"] or ""))
            set_tooltip(date_item, date_item.text())
        if page:
            if use_cursor:
                self._cursor = page[-1]["published"], page[-1]["id"]
            else:
                self._offset += len(page)
        self.more_button.setVisible(len(page) == PAGE_SIZE)
        self._update_empty_items()

    def _on_items_scrolled(self, *_args) -> None:
        if SETTINGS.get("auto_mark_read_on_scroll", False) and not self._maintenance:
            self._scroll_mark_timer.start()

    def _on_items_wheel_step(self, step: int) -> None:
        if (not SETTINGS.get("auto_mark_read_on_scroll", False)
                or self._maintenance or self._quitting):
            return
        self._move_item_selection(step)

    def _mark_visible_items_read(self) -> None:
        if (not SETTINGS.get("auto_mark_read_on_scroll", False) or self._maintenance
                or self._quitting):
            return
        viewport = self.items.viewport().rect()
        item_ids: list[int] = []
        rows: dict[int, QTableWidgetItem] = {}
        first_visible_row: int | None = None
        first_visible_item: QTableWidgetItem | None = None
        for row in range(self.items.rowCount()):
            item = self.items.item(row, 0)
            item_id = item.data(SOURCE_ROLE) if item is not None else None
            if item_id is None:
                continue
            rows[item_id] = item
            rect = self.items.visualItemRect(item)
            # Only rows fully inside the viewport count as read. A clipped row
            # at the top/bottom edge has not been shown in full, so selecting
            # another article must not silently mark it read.
            fully_visible = (
                rect.isValid()
                and rect.top() >= viewport.top()
                and rect.bottom() <= viewport.bottom()
            )
            if fully_visible:
                if first_visible_row is None:
                    first_visible_row = row
                    first_visible_item = item
                item_ids.append(int(item_id))
        if not item_ids:
            return
        repo.mark_items_read(item_ids)
        sources: set[int] = set()
        for item_id in item_ids:
            item = rows.get(item_id)
            if item is None:
                continue
            self._set_item_read_state(item, True)
            source_id = item.data(ITEM_ROLE)
            if source_id is not None:
                sources.add(int(source_id))
            entry = self._current_item if self._current_item and self._current_item["id"] == item_id else None
            if entry is not None:
                entry["is_read"] = 1
        self._apply_source_read_state(sources, repo.source_item_counts(sources))
        # Free scrolling (for example with the scrollbar) must not leave the
        # preview on an article that is no longer visible. The wheel handler
        # already moves the current row itself, so this only kicks in when the
        # highlighted row has actually left the viewport.
        current = self.items.currentItem()
        current_visible = (
            current is not None
            and current.data(SOURCE_ROLE) is not None
            and self.items.visualItemRect(current).intersects(viewport))
        if not current_visible and first_visible_row is not None:
            self.items.setCurrentCell(first_visible_row, 0)
            if first_visible_item is not None:
                self.items.scrollToItem(
                    first_visible_item, QAbstractItemView.ScrollHint.EnsureVisible)

    def _update_empty_items(self) -> None:
        """A valid source may simply have no publications yet."""
        target = self.empty_items_label if self.items.rowCount() == 0 else self.items
        self.items_stack.setCurrentWidget(target)

    def _clear_current_article(self) -> None:
        self._current_item = None
        self._close_video_player()
        self._close_audio_player()
        self.viewer.show_placeholder()
        for button in (self.open_button, self.copy_link_button, self.bookmark_button,
                       self.mark_unread_button, self.podcast_button):
            button.setEnabled(False)
        for action in (self.print_action, self.export_article_action,
                       self.find_action, self.mark_read_action):
            action.setEnabled(False)
        self.viewer_find_edit.hide()
        self.viewer_find_edit.clear()

    def _show_item(self, item: QTableWidgetItem | None, previous: QTableWidgetItem | None) -> None:
        if self._maintenance:
            return
        if item is None:
            self._clear_current_article()
            return
        entry = repo.get_item(item.data(SOURCE_ROLE))
        if entry is None:
            self._clear_current_article()
            return
        self._display_article(entry, item)

    def _display_article(self, entry: dict, item: QTableWidgetItem | None = None) -> None:
        if not entry["is_read"]:
            repo.mark_items_read([entry["id"]])
            entry["is_read"] = 1
            if item is not None:
                self._set_item_read_state(item, True)
            self._update_source_read_state(entry["source_id"])
        if self._video_player is not None and self._video_player.item_id != entry["id"]:
            self._close_video_player()
        if self._audio_player is not None and self._audio_player.item_id != entry["id"]:
            self._close_audio_player()
        self._current_item = entry
        self.viewer.show_article(entry)
        if item_video_id(entry) is not None:
            # TZ 7.x: a YouTube video shows only its title with the inline
            # player embedded right away - deferred one event-loop turn so
            # the viewer settles first (prevents visual flicker).
            self._play_video()
        has_url = bool(entry.get("url"))
        self.open_button.setEnabled(has_url)
        self.copy_link_button.setEnabled(has_url)
        self.podcast_button.setEnabled(safe_media_url(entry.get("enclosure_url")) is not None)
        self.bookmark_button.setEnabled(True)
        bookmarked = bool(entry.get("is_bookmarked"))
        self.bookmark_button.setText(tr("action_unbookmark" if bookmarked else "action_bookmark"))
        set_tooltip(self.bookmark_button, tr("action_unbookmark" if bookmarked else "action_bookmark"))
        self.mark_unread_button.setEnabled(bool(entry["is_read"]))
        for action in (self.print_action, self.export_article_action, self.find_action):
            action.setEnabled(True)
        self.mark_read_action.setEnabled(not bool(entry["is_read"]))
        self._request_full_text()

    def _update_source_read_state(self, source_id: int) -> None:
        """Update one source row's counters + tray/label after a mark-read.

        Replaces a full _refresh_sources() call: only the read state changed,
        so the row cell and the global unread stats are enough."""
        source_id = int(source_id)
        self._apply_source_read_state({source_id}, repo.source_item_counts({source_id}))

    def _apply_source_read_state(self, source_ids: set[int],
                                 counts: dict[int, dict[str, int]]) -> None:
        """Update the given source rows and the global tray state once."""
        if not source_ids:
            return
        blocker = QSignalBlocker(self.sources)
        for row in range(self.sources.rowCount()):
            cell = self.sources.item(row, 0)
            source_id = cell.data(SOURCE_ROLE) if cell is not None else None
            if source_id not in source_ids:
                continue
            entry = counts.get(source_id, {})
            total = entry.get("total", 0)
            unread = entry.get("unread", 0)
            count_cell = _NumericItem(f"{total} ({unread})" if unread else str(total))
            count_cell.setData(SOURCE_ROLE, source_id)
            count_cell.setData(SORT_ROLE, total)
            count_cell.setData(SOURCE_UNREAD_ROLE, unread)
            self.sources.setItem(row, 2, count_cell)
        del blocker
        all_sources = repo.list_sources(include_hidden=self._show_hidden)
        articles, source_count = repo.unread_stats()
        self._tray_unread = articles > 0
        self._tray_priority_unread = repo.has_priority_unread(
            include_hidden=self._show_hidden)
        self._tray_source_error = any(
            source["enabled"] and source["last_status"] == "error" for source in all_sources)
        self._update_tray()  # also drives the window/taskbar icon (TZ 12.2)
        self._set_unread_label(articles, source_count, all_sources)
        self._update_actions()

    def _request_full_text(self) -> None:
        if self._quitting or self._maintenance:
            return
        entry = self._current_item
        desired = None
        if (entry is not None and not SETTINGS.get("offline_mode", False)
                and SETTINGS.get("fetch_full_text", True)
                and entry.get("source_kind", "rss") not in NO_FULL_TEXT_KINDS
                and entry["url"] and not entry["full_text"]
                and entry["full_text_state"] not in {2, 3}):
            desired = entry["id"]
        worker = self._article_worker
        if worker is not None:
            if worker.item_id == desired and not worker.cancelled:
                entry["full_text_state"] = 1
                self.viewer.show_article(entry)
                return
            self._pending_article_id = desired
            worker.cancel()
            if entry is not None and entry["full_text_state"] == 1:
                entry["full_text_state"] = 0
                self.viewer.show_article(entry)
            return
        if desired is None:
            return
        self._pending_article_id = None
        # Loading is transient so interrupted requests remain retryable after restart.
        entry["full_text_state"] = 1
        self.viewer.show_article(entry)
        self._article_worker = ArticleWorker(desired, self)
        self._article_worker.finished.connect(self._article_finished)
        self._article_worker.start()
        self._update_actions()

    def _article_finished(self) -> None:
        worker = self._article_worker
        self._article_worker = None
        pending = self._pending_article_id
        self._pending_article_id = None
        worker.deleteLater()
        self._update_actions()
        if self._closing:
            QTimer.singleShot(0, self.close)
            return
        if self._current_item is not None and self._current_item["id"] == worker.item_id:
            entry = repo.get_item(worker.item_id)
            self._current_item = entry
            if entry is not None:
                scroll = self.viewer.verticalScrollBar().value()
                self.viewer.show_article(entry)
                self.viewer.verticalScrollBar().setValue(scroll)
                item = self.items.item(self.items.currentRow(), 0)
                if item is not None and item.data(SOURCE_ROLE) == entry["id"]:
                    title_text = _item_marks(entry) + (entry["title"] or tr("untitled"))
                    item.setText(title_text)
                    item.setData(ARTICLE_TITLE_ROLE, title_text)
                    source_item = self.items.item(self.items.currentRow(), 2)
                    if source_item is not None:
                        source_item.setData(ARTICLE_SOURCE_ROLE, entry["source_name"])
                        source_item.setText(str(entry["source_name"] or ""))
                    date_item = self.items.item(self.items.currentRow(), 3)
                    if date_item is not None:
                        date_item.setText(format_date(entry["published"]))
                    set_tooltip(item, title_text)
            else:
                self._clear_current_article()
        if pending is not None and self._current_item is not None and self._current_item["id"] == pending:
            self._request_full_text()

    def _play_video(self) -> None:
        if (self._quitting or SETTINGS.get("offline_mode", False)
                or self._current_item is None or item_video_id(self._current_item) is None):
            return
        if self._video_player is not None:
            return   # already embedded under the current article
        self._close_audio_player()
        player = VideoPlayerWidget(self._current_item, self)
        player.closed.connect(self._video_closed)
        self.video_host_layout.addWidget(player)
        self._video_player = player
        self.video_host.show()
        player.show()

    def _video_closed(self) -> None:
        player = self._video_player
        self._video_player = None
        if player is not None:
            self.video_host_layout.removeWidget(player)
            self.video_host.hide()
            player.deleteLater()

    def _close_video_player(self) -> None:
        if self._video_player is not None:
            self._video_player.close_player()

    def _play_podcast(self) -> None:
        if self._quitting or self._current_item is None:
            return
        if safe_media_url(self._current_item.get("enclosure_url")) is None:
            self.statusBar().showMessage(tr("podcast_no_media"))
            return
        if self._audio_player is not None:
            return   # already embedded under the current article
        self._close_video_player()
        player = AudioPlayerWidget(self._current_item, self)
        player.closed.connect(self._audio_closed)
        self.video_host_layout.addWidget(player)
        self._audio_player = player
        self.video_host.show()
        player.show()

    def _audio_closed(self) -> None:
        player = self._audio_player
        self._audio_player = None
        if player is not None:
            self.video_host_layout.removeWidget(player)
            self.video_host.hide()
            player.deleteLater()

    def _close_audio_player(self) -> None:
        if self._audio_player is not None:
            self._audio_player.close_player()

    def _open_original(self) -> None:
        if self._current_item:
            open_http_url(QUrl(self._current_item["url"]))

    def _copy_article_link(self) -> None:
        entry = self._current_item
        if entry and entry.get("url"):
            QGuiApplication.clipboard().setText(entry["url"])

    def _set_unread_label(self, articles: int, source_count: int,
                          all_sources: list[dict]) -> None:
        """Render the header counter consistently after any read-state change."""
        self._unread_label_state = (articles, source_count, all_sources)
        mode = SETTINGS.get("unread_counter_mode", "articles")
        if mode == "off":
            self.unread_label.clear()
            self.unread_label.setAccessibleName("")
            set_tooltip(self.unread_label, "")
            return
        base = source_count if mode == "sources" else articles
        error_count = sum(1 for source in all_sources
                          if source["enabled"] and source["last_status"] == "error")
        unread_word = plural_form(base, tr("unread_forms"))
        error_word = plural_form(error_count, tr("error_forms"))
        accessible_parts = [f"{base} {unread_word}"]
        if error_count:
            accessible_parts.append(f"{error_count} {error_word}")
        accessible_text = " / ".join(accessible_parts)
        unread_part = str(base) if self._header_compact else accessible_parts[0]
        error_part = ""
        if error_count:
            error_part = str(error_count) if self._header_compact else accessible_parts[1]
        primary = normalize_hex(str(SETTINGS.get("accent", DEFAULT_ACCENT)))
        status_style = resolve_font_styles(SETTINGS.get("fonts", {}))["status"]
        status_color = status_style["color"]
        if base > 0:
            unread_part = f"<span style='{font_css(status_style, status_color or primary)}'>{unread_part}</span>"
        if error_part:
            _, error_color = status_colors(
                SETTINGS.get("ok_color", ""), SETTINGS.get("error_color", ""),
                str(SETTINGS.get("theme", "light")))
            # Any error text uses the configured error color, never the normal status color.
            error_part = f"<span style='{font_css(status_style, error_color)}'>{error_part}</span>"
        self.unread_label.setText(" / ".join(part for part in (unread_part, error_part) if part))
        self.unread_label.setAccessibleName(accessible_text)
        set_tooltip(self.unread_label, accessible_text)

    def _database_idle(self) -> bool:
        return (not self._quitting and not self._maintenance and self._worker is None
                and self._article_worker is None and self._opml_worker is None
                and self._favicon_worker is None and self._avatar_worker is None
                and self._fav_words_worker is None and self._rules_worker is None
                and self._prune_worker is None and self._cache_clean_worker is None
                and not self.viewer.is_loading_images)

    @staticmethod
    def _startup_shortcut_path() -> Path:
        """Per-user Startup folder link for autostart (TZ 9.5: no registry)."""
        roaming = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(roaming) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Koala News.lnk"

    def _apply_windows_autostart(self, enabled: bool) -> tuple[bool, str | None]:
        if sys.platform != "win32":
            return False, tr("autostart_error") if enabled else None
        try:
            link = self._startup_shortcut_path()
            if not enabled:
                link.unlink(missing_ok=True)
                return True, None
            link.parent.mkdir(parents=True, exist_ok=True)
            self._write_shortcut(link, self._shortcut_icon())
            return True, None
        except Exception:
            return False, tr("autostart_error")

    def _sync_windows_autostart(self) -> None:
        """TZ 9.5: the settings checkbox is the source of truth; quietly heal the
        Startup folder, e.g. after moving the portable folder to another computer."""
        if sys.platform != "win32" or self._quitting or self._maintenance:
            return
        try:
            enabled = bool(SETTINGS.get("autostart", False))
            link = self._startup_shortcut_path()
            if not enabled:
                if link.exists():
                    self._apply_windows_autostart(False)
            elif not link.exists() or not self._shortcut_points_here(link):
                self._apply_windows_autostart(True)
        except Exception:
            logger.log().warning("Could not synchronize Windows autostart", exc_info=True)

    def _reset_database(self, parent=None) -> None:
        parent = parent or self
        if not self._database_idle():
            QMessageBox.information(parent, tr("tab_service"), tr("backup_wait_workers"))
            return
        reply = QMessageBox.question(
            parent, tr("set_reset_db"), tr("reset_db_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        paths.BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
        backup_path = paths.BACKUPS_DIR / (
            "koala_before_reset_db_" + time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8] + ".db")
        self._start_backup("reset_db", backup_path, parent)

    def _reset_all(self, parent=None) -> None:
        parent = parent or self
        if not self._database_idle():
            QMessageBox.information(parent, tr("tab_service"), tr("backup_wait_workers"))
            return
        reply = QMessageBox.question(
            parent, tr("set_reset_all"), tr("reset_all_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        paths.BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
        backup_path = paths.BACKUPS_DIR / (
            "koala_before_reset_all_" + time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8] + ".db")
        self._start_backup("reset_all", backup_path, parent)

    @staticmethod
    def _desktop_path() -> Path:
        desktop = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DesktopLocation)
        if not desktop:
            raise RuntimeError("desktop location unavailable")
        return Path(desktop)

    def _create_desktop_shortcut(self, parent=None) -> None:
        parent = parent or self
        if sys.platform != "win32":
            QMessageBox.warning(parent, tr("set_shortcut"),
                                tr("shortcut_fail", err=tr("shortcut_windows_only")))
            return
        try:
            desktop = self._desktop_path()
            desktop.mkdir(parents=True, exist_ok=True)
            link = desktop / "Koala News.lnk"
            self._write_shortcut(link, self._shortcut_icon())
            QMessageBox.information(parent, tr("set_shortcut"),
                                    tr("shortcut_done", path=link))
        except Exception:
            logger.exception("Failed to create desktop shortcut")
            QMessageBox.warning(parent, tr("set_shortcut"), tr("shortcut_fail_no_detail"))

    def _shortcut_icon(self) -> str:
        for name in ("koala.ico", "have-news.png", "no-news.png"):
            icon = paths.ICONS_DIR / name
            if icon.is_file():
                return str(icon)
        return ""

    @staticmethod
    def _shortcut_target() -> tuple[str, str]:
        """Executable and arguments for the portable/EXE launch (TZ 2.3, 13.1)."""
        if getattr(sys, "frozen", False):
            return str(Path(sys.executable)), ""
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        exe = pythonw if pythonw.exists() else Path(sys.executable)
        return str(exe), f'"{paths.BASE_DIR / "main.py"}"'

    @staticmethod
    def _run_powershell(command: list[str], timeout: int = 30):
        """Run a short PowerShell command without freezing the Qt event loop.

        WScript.Shell COM initialization can take well over 15 s on a cold or
        heavily loaded Windows profile, so keep a generous bounded timeout for
        the rare shortcut operations that use this helper.
        """
        from concurrent.futures import ThreadPoolExecutor
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        def invoke():
            return subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=creationflags, startupinfo=startupinfo, timeout=timeout)

        app = QApplication.instance()
        if app is None or QThread.currentThread() != app.thread():
            return invoke()
        loop = QEventLoop()
        outcome: dict[str, object] = {}

        def run():
            try:
                outcome["result"] = invoke()
            except BaseException as exc:
                outcome["error"] = exc
            finally:
                QMetaObject.invokeMethod(loop, "quit", Qt.ConnectionType.QueuedConnection)

        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(run)
            timer.start(timeout * 1000 + 500)
            loop.exec()
            timer.stop()
        # Store the outcome before quitting the loop: checking the executor's
        # future here races with its worker setting the result after run().
        if "result" in outcome:
            return outcome["result"]
        if "error" in outcome:
            raise outcome["error"]
        raise subprocess.TimeoutExpired(command, timeout)

    @staticmethod
    def _shortcut_points_here(link_path: Path) -> bool:
        """True if an existing Startup .lnk still points at this portable copy."""
        target, args = MainWindow._shortcut_target()
        ps = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "$WshShell = New-Object -ComObject WScript.Shell; "
            f"$Shortcut = $WshShell.CreateShortcut('{str(link_path).replace("'", "''")}'); "
            "Write-Output ($Shortcut.TargetPath + [char]9 + $Shortcut.Arguments)"
        )
        try:
            completed = MainWindow._run_powershell(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-Command", ps])
        except (OSError, subprocess.TimeoutExpired):
            return False
        if completed.returncode != 0:
            return False
        parts = (completed.stdout or "").strip().split("\t", 1)
        if len(parts) != 2:
            return False
        return (parts[0].strip().casefold() == target.casefold()
                and parts[1].strip() == args.strip())

    def _write_shortcut(self, link_path: Path, icon: str) -> None:
        """Create a .lnk via PowerShell WScript.Shell (TZ 2.3, 9.5, 13.1)."""
        target, args = self._shortcut_target()
        workdir = str(paths.BASE_DIR)
        ps = (
            # Console codepage varies (cp866 on ru-Windows); force UTF-8 so the
            # capture below can decode messages reliably.
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "$WshShell = New-Object -ComObject WScript.Shell; "
            f"$Shortcut = $WshShell.CreateShortcut('{str(link_path).replace("'", "''")}'); "
            f"$Shortcut.TargetPath = '{target.replace("'", "''")}'; "
            f"$Shortcut.Arguments = '{args.replace("'", "''")}'; "
            f"$Shortcut.WorkingDirectory = '{workdir.replace("'", "''")}'; "
            f"$Shortcut.IconLocation = '{icon.replace("'", "''")}'; "
            "$Shortcut.Save()"
        )
        completed = self._run_powershell(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-Command", ps])
        if completed.returncode != 0:
            raise RuntimeError((completed.stderr or completed.stdout or "").strip() or "failed")
        if not link_path.is_file() or link_path.stat().st_size == 0:
            raise RuntimeError("shortcut file was not created")

    def _auto_backup_delay_ms(self) -> int:
        days = _integer_setting("auto_backup_interval_days")
        interval = days * 86400
        latest = 0.0
        folder = paths.BACKUPS_DIR
        if folder.is_dir():
            for candidate in folder.glob("koala_auto_backup_*.db"):
                try:
                    if candidate.is_file() and not candidate.is_symlink():
                        latest = max(latest, candidate.stat().st_mtime)
                except OSError:
                    continue
        due = latest + interval if latest else time.time()
        return max(0, int((due - time.time()) * 1000))

    def _opml_backup_target(self) -> Path:
        """Return a new scheduled OPML path; existing backups are never reused."""
        folder = paths.BACKUPS_DIR
        stamp = time.strftime("%Y%m%d_%H%M%S")
        candidate = folder / f"koala_opml_auto_backup_{stamp}.opml"
        index = 1
        while candidate.exists():
            candidate = folder / f"koala_opml_auto_backup_{stamp}_{index}.opml"
            index += 1
        return candidate

    def _opml_backup_delay_ms(self) -> int:
        """Delay until the next scheduled OPML backup is due."""
        days = _integer_setting("opml_backup_interval_days")
        interval = days * 86400
        latest = 0.0
        folder = paths.BACKUPS_DIR
        if folder.is_dir():
            for candidate in folder.glob("koala_opml_auto_backup_*.opml"):
                try:
                    if candidate.is_file() and not candidate.is_symlink():
                        latest = max(latest, candidate.stat().st_mtime)
                except OSError:
                    continue
        if latest == 0.0:
            return 0
        remaining = max(0, latest + interval - time.time())
        return int(remaining * 1000)

    def _schedule_opml_backup(self) -> None:
        """Schedule periodic OPML backups of actual connected feed sources."""
        self._opml_backup_timer.stop()
        if (self._quitting or self._maintenance
                or not SETTINGS.get("opml_backup_enabled", False)):
            return
        self._opml_backup_timer.start(min(self._opml_backup_delay_ms(), 2_000_000_000))

    def _run_opml_backup(self) -> None:
        if (self._quitting or self._maintenance or self._opml_backup_in_progress
                or not SETTINGS.get("opml_backup_enabled", False)):
            self._schedule_opml_backup()
            return
        delay_ms = self._opml_backup_delay_ms()
        if delay_ms > 0:
            self._opml_backup_timer.start(min(delay_ms, 2_000_000_000))
            return
        folder = paths.BACKUPS_DIR
        folder.mkdir(parents=True, exist_ok=True)
        target = self._opml_backup_target()
        self._opml_backup_in_progress = True
        worker = OpmlWorker("export", target, self)
        self._opml_backup_worker = worker
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(self._opml_backup_finished)
        worker.start()

    def _opml_backup_finished(self) -> None:
        worker = self._opml_backup_worker
        self._opml_backup_worker = None
        self._opml_backup_in_progress = False
        succeeded = worker is not None and worker.error is None and worker.result is not None
        if worker is not None:
            if worker.database_error:
                logger.warning("Scheduled OPML backup database error: %s", worker.database_error)
            elif worker.error:
                logger.warning("Scheduled OPML backup failed: %s", worker.error)
            elif worker.result is not None:
                logger.info("Scheduled OPML backup saved: %s", worker.path)
                self._prune_opml_backups()
        if (self._quitting or self._maintenance
                or not SETTINGS.get("opml_backup_enabled", False)):
            return
        if succeeded:
            self._schedule_opml_backup()
        elif not self._quitting:
            self._opml_backup_timer.start(60_000)

    def _prune_opml_backups(self) -> None:
        """Keep only the newest scheduled OPML source backups."""
        keep = _integer_setting("opml_backup_keep")
        folder = paths.BACKUPS_DIR
        if not folder.is_dir():
            return
        candidates: list[Path] = []
        for path in folder.glob("koala_opml_auto_backup_*.opml"):
            try:
                if path.is_file() and not path.is_symlink():
                    candidates.append(path)
            except OSError:
                continue
        try:
            candidates.sort(key=lambda path: (path.stat().st_mtime, path.name), reverse=True)
        except OSError:
            return
        for stale in candidates[keep:]:
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove old OPML backup: %s", stale)

    def _schedule_auto_backup(self) -> None:
        """Start the next local database backup from saved settings."""
        self._auto_backup_timer.stop()
        if (self._quitting or self._maintenance
                or not SETTINGS.get("auto_backup_enabled", False)):
            return
        # Qt timers accept at most ~24 days on 32-bit platforms.
        self._auto_backup_timer.start(min(self._auto_backup_delay_ms(), 2_000_000_000))

    def _run_auto_backup(self) -> None:
        if (self._quitting or self._maintenance or self._backup_worker is not None
                or not SETTINGS.get("auto_backup_enabled", False)):
            self._schedule_auto_backup()
            return
        delay_ms = self._auto_backup_delay_ms()
        if delay_ms > 0:
            self._auto_backup_timer.start(min(delay_ms, 2_000_000_000))
            return
        if not self._database_idle():
            self._auto_backup_timer.start(60_000)
            return
        self._auto_backup_in_progress = True
        self._start_backup("backup", paths.copy_db_backup_target("koala_auto_backup"), self)
        if self._backup_worker is None:
            self._auto_backup_in_progress = False
            self._auto_backup_timer.start(60_000)

    def _prune_auto_backups(self) -> None:
        """Keep only the newest scheduled database backups."""
        keep = _integer_setting("auto_backup_keep")
        folder = paths.BACKUPS_DIR
        if not folder.is_dir():
            return
        candidates: list[Path] = []
        for path in folder.glob("koala_auto_backup_*.db"):
            try:
                if path.is_file() and not path.is_symlink():
                    candidates.append(path)
            except OSError:
                continue
        candidates.sort(key=lambda path: (path.stat().st_mtime, path.name), reverse=True)
        for stale in candidates[keep:]:
            try:
                stale.unlink()
            except OSError:
                continue

    def _backup_database(self, parent=None) -> None:
        parent = parent or self
        if not self._database_idle():
            QMessageBox.information(parent, tr("tab_service"), tr("backup_wait_workers"))
            return
        filename, _ = QFileDialog.getSaveFileName(
            parent, tr("set_backup"), str(paths.copy_db_backup_target()), tr("backup_filter"),
            options=QFileDialog.Option.DontConfirmOverwrite)
        if filename:
            path = Path(filename)
            if not path.suffix:
                path = path.with_suffix(".db")
            self._start_backup("backup", path, parent)

    def _restore_database(self, parent=None) -> None:
        parent = parent or self
        if not self._database_idle():
            QMessageBox.information(parent, tr("tab_service"), tr("backup_wait_workers"))
            return
        filename, _ = QFileDialog.getOpenFileName(
            parent, tr("set_restore"), str(paths.BACKUPS_DIR), tr("backup_filter"))
        if not filename:
            return
        reply = QMessageBox.question(
            parent, tr("set_restore"), tr("restore_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            self._start_backup("restore", Path(filename), parent)

    def _start_backup(self, mode: str, path: Path, parent=None) -> None:
        if not self._database_idle():
            QMessageBox.information(parent or self, tr("tab_service"), tr("backup_wait_workers"))
            return
        self._maintenance = True
        self._settings_reset_backup = None
        if mode == "reset_all":
            self._settings_reset_backup = paths.BACKUPS_DIR / (
                "koala_before_reset_all_settings_" + time.strftime("%Y%m%d_%H%M%S")
                + "_" + uuid.uuid4().hex[:8] + ".json")
        self._schedule_remaining = self._schedule_timer.remainingTime()
        self._schedule_timer.stop()
        self._refresh_timer.stop()
        self._close_video_player()
        self._backup_worker = BackupWorker(mode, path, self)
        self._backup_worker.finished.connect(self._backup_finished)
        self._backup_progress = _DatabaseProgress(parent or self)
        self._backup_progress.cancelled.connect(self._backup_worker.requestInterruption)
        self._backup_progress.show()
        self._update_actions()
        self.statusBar().showMessage(tr("backup_busy"))
        self._backup_worker.start()

    def _backup_finished(self) -> None:
        worker = self._backup_worker
        auto_backup = self._auto_backup_in_progress
        self._auto_backup_in_progress = False
        self._backup_worker = None
        progress = self._backup_progress
        self._backup_progress = None
        parent = progress.parentWidget()
        progress.accept()
        progress.deleteLater()
        worker.deleteLater()
        if self._closing:
            self._maintenance = False
            QTimer.singleShot(0, self.close)
            return

        restored = worker.mode == "restore" and worker.result is not None
        reset_db = worker.mode == "reset_db" and worker.result is not None
        reset_all = worker.mode == "reset_all" and worker.result is not None
        state_cleared = restored or reset_db or reset_all
        language_before_reset = SETTINGS.get("language", "ru")
        reset_autostart_error = None

        if state_cleared:
            self._pending_refresh.clear()
            self._active_refresh.clear()
            self._retry_deadlines.clear()
            self._checking.clear()
            self._new_item_ids.clear()
            self._first_run_mark_read.clear()
            self._first_check_item_ids.clear()
            self._network_cancelled = False
            self._pending_article_id = None
            self._cache_cleanup_timer.stop()
            self._article_worker = None
            for name in ("_favicon_worker", "_avatar_worker"):
                aux_worker = getattr(self, name)
                if aux_worker is not None:
                    aux_worker.cancel()
                    aux_worker.wait()
                    setattr(self, name, None)
            self._favicon_urls.clear()
            self._source_icons.clear()
            self._tag_filter_id = None
            self._refresh_tag_filter_combo()
            with QSignalBlocker(self.sources):
                self.sources.clearSelection()
            with QSignalBlocker(self.items):
                self.items.setRowCount(0)
                self.items.clearSelection()
            self._current_item = None
            self._cursor = None
            self._clear_current_article()

        extra_error = None
        settings_reset_done = False
        if reset_db:
            try:
                repo.DB.wipe_all()
            except Exception as exc:
                extra_error = str(exc)
        elif reset_all:
            backup = self._settings_reset_backup
            if not SETTINGS.reset_to_defaults(backup_path=backup):
                extra_error = tr("settings_save_error")
            else:
                settings_reset_done = True
                if isinstance(parent, SettingsDialog):
                    parent.reject()
                try:
                    repo.DB.wipe_all()
                    self._sound_player.stop()
                    for p in list(paths.IMAGES_CACHE.glob("*")) if paths.IMAGES_CACHE.exists() else []:
                        try:
                            if p.is_file() or p.is_symlink():
                                p.unlink()
                        except OSError:
                            pass
                except Exception as exc:
                    extra_error = str(exc)
                if sys.platform == "win32":
                    ok, error = self._apply_windows_autostart(False)
                    if not ok:
                        reset_autostart_error = error or tr("autostart_error")

        if worker.error:
            message = tr(worker.error)
        elif extra_error:
            message = tr("reset_failed") + f"\n{error_text(extra_error)}"
        elif worker.cancelled:
            message = tr("backup_cancelled")
        else:
            if restored:
                message = tr("restore_done", path=str(worker.result))
            elif reset_db:
                message = tr("reset_db_done", path=str(worker.result))
            elif reset_all:
                message = tr("reset_all_done")
            else:
                message = tr("backup_done", path=str(worker.result))

        if (worker.safety_path is not None
                and (reset_all or worker.error or extra_error or worker.cancelled)):
            message += "\n\n" + tr("backup_safety_saved", path=str(worker.safety_path))
        if reset_all and self._settings_reset_backup is not None and self._settings_reset_backup.exists():
            message += "\n\n" + tr("settings_backup_saved", path=str(self._settings_reset_backup))
        if reset_all and settings_reset_done and SETTINGS.get("language", "ru") != language_before_reset:
            message += "\n\n" + tr("restart_required")
        if reset_autostart_error:
            message += "\n\n" + reset_autostart_error

        if auto_backup:
            status = tr("backup_scheduled" if worker.result is not None
                        and not worker.error and not extra_error
                        else "backup_scheduled_error")
        else:
            status = message.splitlines()[0]
        self.statusBar().showMessage(status)
        if worker.error or extra_error:
            QMessageBox.critical(parent, tr("error_title"), message)
        elif not auto_backup:
            QMessageBox.information(parent, tr("tab_service"), message)

        self._settings_reset_backup = None
        self._maintenance = False
        if self._quitting:
            return

        if auto_backup and worker.mode == "backup" and worker.result is not None:
            self._prune_auto_backups()

        if restored:
            # TZ 10.3: the imported database recreates the source set, so ask
            # the first-check question before its publications are announced.
            self._ask_first_check_after_import(
                {source["id"] for source in repo.list_sources()})

        if reset_all and settings_reset_done:
            self._apply_settings_effects()

        self._refresh_sources()
        self._reload_items(preserve_selection=not state_cleared)
        self._update_network_status()
        self._request_full_text()

        if not self._updates_paused:
            delay = self._schedule_remaining
            if delay < 0:
                delay = SCHEDULER_POLL_MS
            self._schedule_timer.start(max(1000, delay))
        self._schedule_auto_backup()

    def _import_opml(self) -> None:
        if self._opml_worker is not None or self._quitting or self._maintenance:
            return
        filename, _ = QFileDialog.getOpenFileName(self, tr("opml_import"), "", tr("opml_filter"))
        if filename:
            self._start_opml("import", Path(filename))

    def _export_opml(self) -> None:
        if self._opml_worker is not None or self._quitting or self._maintenance:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, tr("opml_export"), "koala-sources.opml", tr("opml_filter"))
        if filename:
            path = Path(filename)
            if not path.suffix:
                path = path.with_suffix(".opml")
                if path.exists():
                    reply = QMessageBox.question(
                        self, tr("opml_export"), tr("opml_overwrite"),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No)
                    if reply != QMessageBox.StandardButton.Yes:
                        return
            self._start_opml("export", path)

    def _start_opml(self, mode: str, path: Path) -> None:
        if self._opml_worker is not None or self._quitting or self._maintenance:
            return
        self._opml_worker = OpmlWorker(mode, path, self)
        self._opml_worker.finished.connect(self._opml_finished)
        self._update_actions()
        self.statusBar().showMessage(tr("opml_busy"))
        self._opml_worker.start()

    def _opml_finished(self) -> None:
        worker = self._opml_worker
        self._opml_worker = None
        worker.deleteLater()
        self._update_actions()
        if self._closing:
            QTimer.singleShot(0, self.close)
            return
        if worker.error:
            message = tr(worker.error, err=error_text(worker.database_error))
            self.statusBar().showMessage(message.splitlines()[0])
            QMessageBox.critical(self, tr("error_title"), message)
        elif worker.result is not None:
            count, duplicates, skipped = worker.result
            if worker.mode == "import":
                self._refresh_sources()
            key = "opml_imported" if worker.mode == "import" else "opml_exported"
            message = tr(key, n=count, duplicates=duplicates, skipped=skipped)
            self.statusBar().showMessage(message.splitlines()[0])
            QMessageBox.information(self, tr(f"opml_{worker.mode}"), message)
            if worker.mode == "import" and count > 0:
                # TZ 10.3: imported sources are checked for the first time, so
                # ask how their publications should be treated.
                self._ask_first_check_after_import(set(worker.source_ids))

    def dragEnterEvent(self, event) -> None:
        if dropped_url(event.mimeData()):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        self.dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        url = dropped_url(event.mimeData())
        if not url:
            event.ignore()
            return
        event.acceptProposedAction()
        self._add_source(url)

    def _add_source(self, initial_url: str | None = None) -> None:
        dialog = AddSourceDialog(self, repo.list_folders(), initial_url=initial_url)
        if dialog.exec() != AddSourceDialog.DialogCode.Accepted:
            return
        added = 0
        duplicate = False
        for url, name, folder_id, kind in dialog.selected_values():
            try:
                source_id = repo.add_source(kind, url, name, folder_id)
            except DatabaseError as exc:
                QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
                return
            if source_id is None:
                duplicate = True
            else:
                added += 1
        if duplicate:
            QMessageBox.warning(self, tr("warning_title"), tr("add_source_exists"))
        if added:
            self._refresh_sources()

    def _show_source_diagnostics(self) -> None:
        if self._maintenance or self._quitting:
            return
        source_ids = self._selected_source_ids()
        if len(source_ids) != 1:
            return
        try:
            source = repo.get_source_diagnostics(source_ids[0])
        except DatabaseError as exc:
            QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
            return
        if source is None:
            QMessageBox.information(self, tr("diag_title"), tr("diag_missing"))
            return
        _SourceDiagnostics(source, self).exec()

    def _delete_sources(self) -> None:
        source_ids = [sid for sid in self._selected_source_ids()
                      if not is_system_source(repo.get_source(sid))]
        if not source_ids:
            return
        reply = QMessageBox.question(
            self, tr("delete_sources_title"), tr("delete_sources_text", n=len(source_ids)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            repo.delete_sources(source_ids)
        except DatabaseError as exc:
            QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
            return
        for source_id in source_ids:
            self._retry_deadlines.pop(source_id, None)
        self._refresh_sources()
        self._reload_items()

    def _edit_favorite_words(self) -> None:
        if self._fav_words_saving or self._quitting or self._closing:
            return
        original = repo.list_words()
        dialog = FavoriteWordsDialog(original, repo.list_sources(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        words = dialog.values()
        current = [{key: word[key] for key in ("word", "scope", "case_sensitive", "whole_word", "source_ids")}
                   for word in original]
        if words == current:
            return
        # Re-matching every item can take a while on a large database (TZ 14.2).
        self._fav_words_saving = True
        worker = FavoriteWordsWorker(words, original, self)
        worker.done.connect(self._favorite_words_saved)
        worker.failed.connect(self._favorite_words_failed)
        worker.finished.connect(self._favorite_words_finished)
        worker.finished.connect(worker.deleteLater)
        self._fav_words_worker = worker
        self.statusBar().showMessage(tr("fav_words_saving"))
        worker.start()

    def _favorite_words_saved(self, saved: bool) -> None:
        self._finish_favorite_words()
        if self._closing:
            QTimer.singleShot(0, self.close)
            return
        if not saved:
            QMessageBox.warning(self, tr("warning_title"), tr("fav_words_changed"))
            return
        self._refresh_sources()
        self._reload_items(preserve_selection=True)

    def _favorite_words_failed(self, message: str) -> None:
        self._finish_favorite_words()
        if self._closing:
            QTimer.singleShot(0, self.close)
            return
        QMessageBox.critical(self, tr("error_title"), tr("err_db", err=message))

    def _finish_favorite_words(self) -> None:
        self._fav_words_saving = False
        self._fav_words_worker = None
        self.statusBar().clearMessage()

    def _favorite_words_finished(self) -> None:
        if self._closing and self._fav_words_worker is None:
            QTimer.singleShot(0, self.close)

    def _cleanup_old_logs(self) -> None:
        if self._quitting or self._closing:
            return
        removed = logger.cleanup_old_logs()
        if removed:
            logger.info("Removed %d log files older than %d days",
                        removed, logger.LOG_MAX_AGE_DAYS)

    def _start_cache_cleanup(self) -> None:
        """Remove outdated cached images and browser caches in the background (TZ 10.11)."""
        if self._cache_clean_worker is not None or self._quitting or self._closing:
            return
        max_age_days = _integer_setting("cache_max_age_days")
        worker = CacheCleanWorker(paths.IMAGES_CACHE, max_age_days, self,
                                  browser_directory=paths.WEBENGINE_CACHE)
        worker.done.connect(self._cache_cleanup_done)
        worker.finished.connect(self._cache_cleanup_finished)
        worker.finished.connect(worker.deleteLater)
        self._cache_clean_worker = worker
        worker.start()

    def _cache_cleanup_done(self, deleted: int) -> None:
        self._cache_clean_worker = None

    def _cache_cleanup_finished(self) -> None:
        if self._closing and self._cache_clean_worker is None:
            QTimer.singleShot(0, self.close)

    def _set_selected_priority(self, priority: bool) -> None:
        try:
            repo.set_sources_priority(self._selected_source_ids(), priority)
        except DatabaseError as exc:
            QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
        self._refresh_sources()
        self._reload_items(preserve_selection=True)

    # -- Article context menu -----------------------------------------------
    def _show_items_context_menu(self, position) -> None:
        item = self.items.itemAt(position)
        if item is None:
            return
        item_id = item.data(SOURCE_ROLE)
        if item_id is None:
            return
        current = self.items.currentItem()
        if current is None or current.data(SOURCE_ROLE) != item_id:
            self.items.setCurrentItem(item)
        entry = repo.get_item(int(item_id)) or {}
        bookmark_key = ("action_unbookmark" if entry.get("is_bookmarked")
                        else "action_bookmark")
        menu = QMenu(self)
        bookmark_action = menu.addAction(tr(bookmark_key))
        bookmark_action.setObjectName("articleBookmarkAction")
        bookmark_action.triggered.connect(self._toggle_current_bookmark)
        unread_action = menu.addAction(tr("action_mark_unread"))
        unread_action.setObjectName("articleUnreadAction")
        unread_action.triggered.connect(self._mark_current_unread)
        tag_action = menu.addAction(tr("tag_assign"))
        tag_action.setObjectName("articleAssignTagAction")
        tag_action.triggered.connect(self._assign_current_tag)
        menu.exec(self.items.viewport().mapToGlobal(position))

    def _assign_current_tag(self) -> None:
        entry = self._current_item
        if entry is None:
            return
        dialog = TagAssignDialog(repo.list_tags(), repo.get_item_tags(entry["id"]), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            repo.set_item_tags(entry["id"], dialog.values())
            self.statusBar().showMessage(tr("tag_assigned"))
            self._refresh_tag_filter_combo()
            self._reload_items(preserve_selection=True)

    def _edit_rules(self, parent=None) -> None:
        if self._rules_worker is not None or self._quitting or self._closing:
            return
        dialog = ArticleRulesDialog(repo.list_rules(), repo.list_sources(include_hidden=True),
                                    parent or self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            repo.replace_rules(dialog.values())
        except (ValueError, DatabaseError) as exc:
            QMessageBox.critical(self, tr("error_title"), tr("operation_failed", err=str(exc)))
            return
        # Rules also affect stored articles; re-match them off the GUI thread.
        worker = RulesApplyWorker(self)
        worker.done.connect(self._rules_applied)
        worker.failed.connect(self._rules_apply_failed)
        worker.finished.connect(self._rules_apply_finished)
        worker.finished.connect(worker.deleteLater)
        self._rules_worker = worker
        self.statusBar().showMessage(tr("rules_applying"))
        worker.start()

    def _rules_applied(self, applied: int) -> None:
        self._finish_rules_apply()
        if self._closing:
            QTimer.singleShot(0, self.close)
            return
        self._refresh_sources()
        self._reload_items(preserve_selection=True)

    def _rules_apply_failed(self, message: str) -> None:
        self._finish_rules_apply()
        if self._closing:
            QTimer.singleShot(0, self.close)
            return
        QMessageBox.critical(self, tr("error_title"), tr("err_db", err=message))

    def _finish_rules_apply(self) -> None:
        self._rules_worker = None
        self.statusBar().clearMessage()

    def _rules_apply_finished(self) -> None:
        if self._closing and self._rules_worker is None:
            QTimer.singleShot(0, self.close)

    def _edit_tags(self, parent=None) -> None:
        dialog = TagsDialog(repo.list_tags(), parent or self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                repo.replace_tags(dialog.values())
            except (ValueError, DatabaseError) as exc:
                QMessageBox.critical(self, tr("error_title"), tr("operation_failed", err=str(exc)))
                return
            self._refresh_tag_filter_combo()
            self._reload_items(preserve_selection=True)

    # -- Source context menu (TZ 4.5-4.7) ----------------------------------

    def _show_sources_context_menu(self, position) -> None:
        index = self.sources.indexAt(position)
        if index.isValid():
            source_id = self.sources.item(index.row(), 1).data(SOURCE_ROLE)
            if source_id not in self._selected_source_ids():
                self.sources.selectRow(index.row())
        self._build_sources_context_menu().exec(self.sources.viewport().mapToGlobal(position))

    def _build_sources_context_menu(self) -> QMenu:
        menu = QMenu(self)
        selected = self._selected_source_ids()
        sources = {source["id"]: source for source in repo.list_sources(include_hidden=True)}
        chosen = [sources[source_id] for source_id in selected if source_id in sources]
        any_hidden = any(source["hidden"] for source in chosen)
        all_enabled = all(source["enabled"] for source in chosen)
        all_priority = all(bool(source["priority"]) for source in chosen)
        has_system = any(is_system_source(source) for source in chosen)

        if chosen:
            refresh_action = menu.addAction(tr("ctx_refresh"), self._refresh_selected)
            refresh_action.setEnabled(
                self._worker is None and not self._maintenance and not self._quitting)
            if not has_system:
                menu.addAction(tr("ctx_enable" if not all_enabled else "ctx_disable"),
                               lambda: self._set_selected_enabled(not all_enabled))
            menu.addAction(tr("ctx_priority_on" if not all_priority else "ctx_priority_off"),
                           lambda: self._set_selected_priority(not all_priority))
            menu.addSeparator()
        menu.addAction(tr("ctx_favwords"), self._edit_favorite_words)
        if len(chosen) == 1 and not has_system:
            menu.addAction(tr("ctx_rename"), self._rename_selected)
            menu.addAction(tr("ctx_copy_link"), self._copy_selected_link)
            menu.addAction(tr("ctx_open_browser"), self._open_selected_in_browser)
            menu.addAction(tr("ctx_interval"),
                           lambda: self._edit_source_options("interval"))
            menu.addAction(tr("ctx_auth"), lambda: self._edit_source_options("auth"))
        menu.addAction(tr("ctx_mark_all_read"), self._mark_selected_read)
        if chosen:
            menu.addSeparator()
            if not any_hidden:
                menu.addAction(tr("ctx_hide"), self._hide_selected)
                if len(chosen) == 1:
                    kind = tr(_source_type_key(chosen[0]))
                    menu.addAction(tr("ctx_hide_kind", kind=kind), self._hide_selected_kind)
            else:
                menu.addAction(tr("ctx_unhide"), self._unhide_selected)
        menu.addMenu(self._build_folder_menu(chosen))
        if chosen:
            if len(chosen) == 1:
                menu.addAction(tr("ctx_diagnostics"), self._show_source_diagnostics)
            if not has_system:
                menu.addSeparator()
                menu.addAction(tr("ctx_delete"), self._delete_sources)
        else:
            menu.addSeparator()
            menu.addAction(tr("ctx_add_source"), lambda: self._add_source())
        show_hidden = menu.addAction(tr("ctx_show_hidden"))
        show_hidden.setCheckable(True)
        show_hidden.setChecked(self._show_hidden)
        show_hidden.toggled.connect(self._set_show_hidden)
        return menu

    def _build_folder_menu(self, chosen: list[dict]) -> QMenu:
        folder_menu = QMenu(tr("nav_folders"), self)
        folder_menu.addAction(tr("ctx_add_folder"), self._create_folder)
        if chosen:
            move_menu = folder_menu.addMenu(tr("folder_move_to"))
            for folder in repo.list_folders():
                move_menu.addAction(
                    folder["name"],
                    lambda checked=False, folder_id=folder["id"]: self._move_selected_to_folder(folder_id))
            move_menu.addAction(tr("add_source_no_folder"), self._detach_selected_from_folder)
            if len(chosen) == 1 and chosen[0]["folder_id"] is not None:
                folder_menu.addSeparator()
                folder_menu.addAction(tr("rename_folder_title"), self._rename_folder)
                folder_menu.addAction(tr("folder_delete"), self._delete_folder)
        return folder_menu

    def _single_selected_source(self) -> dict | None:
        ids = self._selected_source_ids()
        if len(ids) != 1:
            return None
        return repo.get_source(ids[0])

    def _edit_source_options(self, mode: str) -> None:
        source = self._single_selected_source()
        if source is None:
            return
        options = repo.get_source_options(source["id"])
        if options.get("credential_error"):
            QMessageBox.warning(self, tr("warning_title"), tr("credentials_unavailable"))
        dialog = SourceOptionsDialog(mode, options, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        options.update(dialog.values())
        try:
            repo.set_source_options(
                source["id"],
                refresh_interval_min=options.get("refresh_interval_min"),
                username=options.get("username"),
                password=options.get("password"))
        except SecretError:
            QMessageBox.warning(self, tr("warning_title"), tr("credentials_save_error"))
            return
        if mode == "auth":
            repo.reset_full_text_failures(source["id"])
        if mode == "auth" and self._current_item and self._current_item["source_id"] == source["id"]:
            self._current_item = repo.get_item(self._current_item["id"])
            if self._current_item is not None:
                scroll = self.viewer.verticalScrollBar().value()
                self.viewer.show_article(self._current_item)
                self.viewer.verticalScrollBar().setValue(scroll)
                self._request_full_text()
        self._refresh_sources()
        self.statusBar().showMessage(tr("source_options_saved"))

    def _set_selected_enabled(self, enabled: bool) -> None:
        ids = self._selected_source_ids()
        if not ids:
            return
        try:
            repo.set_sources_enabled(ids, enabled)
        except DatabaseError as exc:
            QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
            return
        self._refresh_sources()
        self._reload_items(preserve_selection=True)

    def _hide_selected(self) -> None:
        self._set_hidden_for(self._selected_source_ids(), True)

    def _unhide_selected(self) -> None:
        self._set_hidden_for(self._selected_source_ids(), False)

    def _hide_selected_kind(self) -> None:
        ids = self._selected_source_ids()
        if len(ids) != 1:
            return
        source = repo.get_source(ids[0])
        if source is None:
            return
        kind = _source_type_key(source)
        matching = [item["id"] for item in repo.list_sources(include_hidden=True)
                    if _source_type_key(item) == kind]
        self._set_hidden_for(matching, True)

    def _set_hidden_for(self, source_ids: list[int], hidden: bool) -> None:
        if not source_ids:
            return
        try:
            repo.set_sources_hidden(source_ids, hidden)
        except DatabaseError as exc:
            QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
            return
        self._refresh_sources()
        self._reload_items(preserve_selection=True)

    def _rename_selected(self) -> None:
        source = self._single_selected_source()
        if source is None:
            return
        dialog = _NameDialog(tr("rename_title"), tr("add_source_name"), source["name"], self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name = dialog.value()
        if not name or name == source["name"]:
            return
        try:
            repo.update_source(source["id"], name=name)
        except DatabaseError as exc:
            QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
            return
        self._refresh_sources()
        self._reload_items(preserve_selection=True)

    def _copy_selected_link(self) -> None:
        source = self._single_selected_source()
        if source is not None:
            QGuiApplication.clipboard().setText(source["url"])

    def _open_selected_in_browser(self) -> None:
        source = self._single_selected_source()
        if source is not None:
            open_http_url(QUrl(source["url"]))

    def _mark_selected_read(self) -> None:
        ids = self._selected_source_ids()
        if not ids:
            return
        try:
            for source_id in ids:
                repo.mark_all_read(source_id)
        except DatabaseError as exc:
            QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
            return
        self._refresh_sources()
        self._reload_items(preserve_selection=True)

    def _mark_everything_read(self) -> None:
        """TZ 4.9: quick bulk read for every article of every source."""
        if self._quitting:
            return
        reply = QMessageBox.question(
            self, tr("mark_all_read_header"), tr("mark_all_read_confirm"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            repo.mark_all_read()
        except DatabaseError as exc:
            QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
            return
        self._refresh_sources()
        self._reload_items(preserve_selection=True)

    def _set_show_hidden(self, show: bool) -> None:
        self._show_hidden = bool(show)
        self._refresh_sources()
        self._reload_items(preserve_selection=True)

    def _create_folder(self) -> None:
        dialog = _NameDialog(tr("folder_name_title"), tr("folder_name_label"), "", self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name = dialog.value()
        if not name:
            return
        try:
            repo.add_folder(name)
        except DatabaseError as exc:
            QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
            return
        self._refresh_sources()

    def _move_selected_to_folder(self, folder_id: int) -> None:
        ids = self._selected_source_ids()
        if not ids:
            return
        try:
            for source_id in ids:
                repo.update_source(source_id, folder_id=folder_id)
        except DatabaseError as exc:
            QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
            return
        self._refresh_sources()
        self._reload_items(preserve_selection=True)

    def _detach_selected_from_folder(self) -> None:
        self._move_selected_to_folder(None)

    def _rename_folder(self) -> None:
        folder = self._selected_folder()
        if folder is None:
            return
        dialog = _NameDialog(tr("rename_folder_title"), tr("folder_name_label"), folder["name"], self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name = dialog.value()
        if not name or name == folder["name"]:
            return
        try:
            repo.rename_folder(folder["id"], name)
        except DatabaseError as exc:
            QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
            return
        self._refresh_sources()

    def _delete_folder(self) -> None:
        folder = self._selected_folder()
        if folder is None:
            return
        dialog = _FolderDeleteDialog(folder["name"], folder["source_count"], self)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.choice is None:
            return
        try:
            repo.delete_folder(folder["id"], dialog.choice)
        except DatabaseError as exc:
            QMessageBox.critical(self, tr("error_title"), tr("err_db", err=str(exc)))
            return
        self._refresh_sources()
        self._reload_items()

    def _selected_folder(self) -> dict | None:
        source = self._single_selected_source()
        if source is None or source["folder_id"] is None:
            return None
        for folder in repo.list_folders():
            if folder["id"] == source["folder_id"]:
                return folder
        return None

    def _refresh_selected(self) -> None:
        self._start_refresh(self._selected_source_ids())

    def _refresh_all(self) -> None:
        if self._maintenance or self._quitting:
            return
        self._start_refresh([source["id"] for source in repo.list_sources() if source["enabled"]])

    def _start_refresh(self, source_ids: list[int], *, automatic: bool = False) -> None:
        if (not source_ids or self._worker is not None or self._quitting or self._maintenance
                or SETTINGS.get("offline_mode", False)):
            return
        enabled = {source["id"] for source in repo.list_sources() if source["enabled"]}
        for source_id in source_ids:
            if source_id in enabled:
                self._pending_refresh[source_id] = (
                    self._pending_refresh.get(source_id, False) or not automatic)
        if self._pending_refresh and self._net_monitor is not None:
            self.statusBar().showMessage(tr("net_checking" if self._network_online is None
                                            else "net_waiting"))
            self._net_monitor.request_check()

    def _dispatch_refresh(self) -> None:
        if (not self._pending_refresh or self._network_online is not True
                or self._worker is not None or self._quitting or self._maintenance
                or SETTINGS.get("offline_mode", False)):
            return
        sources = {source["id"]: source for source in repo.list_sources() if source["enabled"]}
        self._pending_refresh = {source_id: manual for source_id, manual in self._pending_refresh.items()
                                 if source_id in sources}
        ordered = sorted((source_id for source_id, manual in self._pending_refresh.items()
                          if manual or not self._updates_paused),
                         key=lambda source_id: (-sources[source_id]["priority"], source_id))
        if not ordered:
            if self.statusBar().currentMessage() in {tr("net_waiting"), tr("net_checking")}:
                self.statusBar().showMessage(tr("ready"))
            return
        self._active_refresh = {source_id: self._pending_refresh.pop(source_id) for source_id in ordered}
        self._network_cancelled = False
        self._refresh_total = len(ordered)
        self._refresh_completed = 0
        self._refresh_errors = 0
        interval_seconds = _integer_setting("check_interval_min") * 60
        source_intervals: dict[int, int] = {}
        for source_id in ordered:
            try:
                minutes = int(repo.get_source_options(source_id).get("refresh_interval_min") or 0)
            except (TypeError, ValueError):
                continue
            if minutes > 0:
                low, high = range_for("check_interval_min")
                source_intervals[source_id] = max(low, min(minutes, high)) * 60
        self._source_intervals = source_intervals
        now_monotonic = time.monotonic()
        self._retry_deadlines.update({
            source_id: now_monotonic + source_intervals.get(source_id, interval_seconds)
            for source_id in ordered
        })
        self._worker = RefreshWorker(
            ordered, max_parallel=_integer_setting("max_parallel_checks"),
            interval_seconds=interval_seconds, source_intervals=source_intervals, parent=self)
        self._worker.source_started.connect(self._source_started)
        self._worker.source_finished.connect(self._source_finished)
        self._worker.finished.connect(self._refresh_finished)
        self.statusBar().showMessage(tr("refresh_busy"))
        self._update_refresh_progress()
        self._update_actions()
        self._worker.start()

    def _update_refresh_progress(self) -> None:
        if self._worker is None or self._refresh_total <= 0:
            self.refresh_progress_label.hide()
            return
        completed = min(self._refresh_completed, self._refresh_total)
        self.refresh_progress_label.setText(
            tr("refresh_progress", completed=completed, total=self._refresh_total))
        self.refresh_progress_label.show()

    def _source_started(self, source_id: int) -> None:
        self._retry_deadlines[source_id] = (
            time.monotonic() + self._source_intervals.get(
                source_id, _integer_setting("check_interval_min") * 60))
        self._checking.add(source_id)
        self._refresh_timer.start()

    def _source_finished(self, result) -> None:
        if result.source_id in self._active_refresh:
            self._active_refresh.pop(result.source_id)
            self._refresh_completed += 1
            self._update_refresh_progress()
        self._checking.discard(result.source_id)
        new_ids = {item["id"] for item in result.new_items}
        self._new_item_ids.update(new_ids)
        if (result.source_id in self._first_run_mark_read
                and result.status in {"ok", "not_modified"}):
            self._first_check_item_ids.update(new_ids)
            self._first_run_mark_read.discard(result.source_id)
        if result.status == "error":
            self._refresh_errors += 1
        if result.error:
            self.statusBar().showMessage(
                tr("err_network", err=error_text(result.error, prefixed=False)))
        self._refresh_timer.start()

    def _update_views(self) -> None:
        self._refresh_sources()
        if not self._maintenance:
            self._refresh_tag_filter_combo()
        self._reload_items(preserve_selection=True)

    def _refresh_finished(self) -> None:
        worker = self._worker
        self._worker = None
        self._update_refresh_progress()
        if self._network_cancelled:
            for source_id, manual in self._active_refresh.items():
                self._pending_refresh[source_id] = self._pending_refresh.get(source_id, False) or manual
                self._retry_deadlines.pop(source_id, None)
        self._active_refresh.clear()
        self._checking.clear()
        self._refresh_timer.stop()
        self._prune_if_configured()
        self._update_views()
        if worker is not None:
            worker.deleteLater()
        notification_error = self._notify_new_items()
        if self._closing:
            QTimer.singleShot(0, self.close)
        elif notification_error:
            self.statusBar().showMessage(tr("err_db", err=notification_error))
        elif self._refresh_errors:
            self.statusBar().showMessage(tr("refresh_errors", n=self._refresh_errors))
        elif self._network_cancelled:
            self.statusBar().showMessage(tr("net_waiting"))
        else:
            self.statusBar().showMessage(tr("refresh_done"))
        if (not self._quitting and self._network_online is True and self._pending_refresh
                and self._net_monitor is not None):
            self._net_monitor.request_check()

    def _notify_new_items(self) -> str | None:
        # New setting: startup check always grouped (consume once); no effect later.
        force_grouped = self._startup_grouped_pending
        self._startup_grouped_pending = False
        item_ids = self._new_item_ids
        self._new_item_ids = set()
        if self._first_check_item_ids:
            item_ids.difference_update(self._first_check_item_ids)
            try:
                repo.mark_items_read(list(self._first_check_item_ids))
            except DatabaseError as exc:
                return str(exc)
            self._first_check_item_ids.clear()
            self._refresh_sources()
            self._reload_items(preserve_selection=True)
        new_records = bool(SETTINGS.get("notify.new_records", True))
        streams = bool(SETTINGS.get("notify.streams", True))
        priority = bool(SETTINGS.get("notify.priority", True))
        favorite_words = bool(SETTINGS.get("notify.favorite_words", True))
        twitch_drops = bool(SETTINGS.get(
            "notify.twitch_drops", DEFAULTS["notify"]["twitch_drops"]))
        game_deals = bool(SETTINGS.get(
            "notify.game_deals", DEFAULTS["notify"]["game_deals"]))
        # Do not claim (mark as notified) unless a notification can actually be
        # delivered: a native Windows toast or a tray balloon.  In tests the
        # offscreen platform disables native toasts, so the tray guards apply.
        native_toast_available = (sys.platform == "win32"
                                  and os.environ.get("QT_QPA_PLATFORM") != "offscreen")
        tray_available = self._tray_available() and QSystemTrayIcon.supportsMessages()
        if not item_ids or self._quitting:
            return None
        if not (new_records or streams or priority or favorite_words
                or twitch_drops or game_deals):
            return None
        if not (native_toast_available or tray_available):
            self._new_item_ids.update(item_ids)
            return None
        try:
            items = repo.claim_items_for_notification(
                item_ids, new_records=new_records, priority=priority,
                favorite_words=favorite_words, streams=streams,
                twitch_drops=twitch_drops, game_deals=game_deals,
                ignore_shorts=bool(SETTINGS.get("youtube_ignore_shorts", False)))
        except DatabaseError as exc:
            return str(exc)

        claimed_ids = {item["id"] for item in items}
        delivered_ids: set[int] = set()

        drop_items = [item for item in items
                      if item.get("source_kind") == TWITCH_DROPS_KIND]
        deal_items = [item for item in items
                      if item.get("source_kind") == GAME_DEALS_KIND]
        article_items = [item for item in items
                         if item.get("source_kind") not in {TWITCH_DROPS_KIND, GAME_DEALS_KIND}]
        article_mode = ("summary" if force_grouped
                        else self._notification_grouping("article"))
        deals_mode = ("summary" if force_grouped
                      else self._notification_grouping("game_deals"))
        drops_mode = ("summary" if force_grouped
                      else self._notification_grouping("twitch_drops"))

        # Items whose category is configured for individual toasts. Each
        # category keeps its own limit and overflow summary, so a burst of
        # deals never misfiles the overflow as "New articles".
        individual_categories: list[tuple[str, str, list[dict]]] = []
        if article_mode == "individual" and article_items:
            individual_categories.append(
                ("new_records", "set_notify_new", article_items))
        if deals_mode == "individual" and game_deals and deal_items:
            individual_categories.append(
                ("game_deals", "set_notify_game_deals", deal_items))
        if drops_mode == "individual" and twitch_drops and drop_items:
            individual_categories.append(
                ("twitch_drops", "set_notify_twitch_drops", drop_items))

        by_store_groups: list[list[dict]] = []
        if deals_mode == "by_store" and game_deals:
            by_store_groups = self._group_items_by_store(deal_items)

        # Everything that will be covered by a notification. Items from
        # categories disabled in settings are marked delivered so they are
        # never released back into the notification queue.
        planned_ids = {item["id"] for _, _, group in individual_categories
                       for item in group}
        if article_mode == "summary":
            planned_ids.update(item["id"] for item in article_items)
        if deals_mode == "summary" and game_deals:
            planned_ids.update(item["id"] for item in deal_items)
        if drops_mode == "summary" and twitch_drops:
            planned_ids.update(item["id"] for item in drop_items)
        planned_ids.update(item["id"] for group in by_store_groups for item in group)
        delivered_ids.update(claimed_ids - planned_ids)

        if individual_categories:
            # Pacing/duration keep a burst from replacing itself; the limit is
            # applied per category and its tail folds into one category summary
            # toast, which plays that category's sound like a normal summary.
            try:
                individual_limit = max(0, int(SETTINGS.get("notify.individual_limit", 0)))
            except (TypeError, ValueError, OverflowError):
                individual_limit = 0
            for kind, title_key, category_items in individual_categories:
                overflow = category_items[individual_limit:] if individual_limit else []
                shown_items = (category_items[:individual_limit]
                               if individual_limit else category_items)
                for item in shown_items:
                    delivered = self._show_notification(
                        item.get("title") or tr("untitled"),
                        item.get("source_name") or "",
                        source_id=item["source_id"], failure_ids={item["id"]})
                    if delivered:
                        delivered_ids.add(item["id"])
                if not overflow:
                    continue
                overflow_ids = {item["id"] for item in overflow}
                if kind == "twitch_drops":
                    body = tr("ntf_twitch_drops", n=len(overflow))
                else:
                    body = tr(
                        "ntf_game_deals" if kind == "game_deals" else "ntf_new_records",
                        n=len(overflow),
                        m=len({item["source_id"] for item in overflow}))
                delivered = self._show_notification(
                    tr(title_key), body, failure_ids=overflow_ids)
                if delivered:
                    delivered_ids.update(overflow_ids)
                    if SETTINGS.get("sounds.enabled", True):
                        self._sound_player.play(
                            SETTINGS.get(f"sounds.{kind}", DEFAULTS["sounds"][kind]),
                            SETTINGS.get(f"sounds.{kind}_volume", SOUND_VOLUME_DEFAULT),
                        )
                else:
                    delivered_ids.difference_update(overflow_ids)

        stream_items = [item for item in article_items if item.get("is_stream")]
        general_items = article_items if new_records else []
        # Avoid duplicate general notification for stream items when stream alerts are enabled.
        if streams and new_records:
            general_items = [item for item in article_items if not item.get("is_stream")]
        for enabled, kind, key, group, body_key in (
            (article_mode == "summary" and new_records and bool(general_items),
             "new_records", "set_notify_new", general_items, "ntf_new_records"),
            (article_mode == "summary" and streams and bool(stream_items),
             "streams", "set_notify_streams", stream_items, "ntf_streams"),
            (article_mode == "summary" and priority, "priority", "set_notify_priority",
             [item for item in article_items if item["priority"]], "ntf_new_records"),
            (article_mode == "summary" and favorite_words, "favorite_words",
             "set_notify_words",
             [item for item in article_items if item["favorite_hit"]], "ntf_new_records"),
            (drops_mode == "summary" and twitch_drops and bool(drop_items),
             "twitch_drops", "set_notify_twitch_drops", drop_items, "ntf_twitch_drops"),
            (deals_mode == "summary" and game_deals and bool(deal_items),
             "game_deals", "set_notify_game_deals", deal_items, "ntf_game_deals"),
        ):
            if not enabled or not group:
                continue
            delivered = self._show_notification(
                tr(key), tr(body_key, n=len(group), m=len({item["source_id"] for item in group})),
                source_id=(group[0].get("source_id") if kind == "twitch_drops" else None), failure_ids={item["id"] for item in group})
            if delivered:
                delivered_ids.update(item["id"] for item in group)
                if SETTINGS.get("sounds.enabled", True):
                    self._sound_player.play(
                        SETTINGS.get(f"sounds.{kind}", DEFAULTS["sounds"][kind]),
                        SETTINGS.get(f"sounds.{kind}_volume", SOUND_VOLUME_DEFAULT),
                    )

        # "By source" delivers one notification per game-deals source: the
        # source name is the title, the number of offers is the body.
        for group in by_store_groups:
            if not group:
                continue
            source_id = group[0].get("source_id")
            delivered = self._show_notification(
                group[0].get("source_name") or tr("set_notify_game_deals"),
                tr("ntf_game_deals_by_store", n=len(group)),
                source_id=source_id,
                failure_ids={item["id"] for item in group})
            if delivered:
                delivered_ids.update(item["id"] for item in group)
                if SETTINGS.get("sounds.enabled", True):
                    self._sound_player.play(
                        SETTINGS.get("sounds.game_deals", DEFAULTS["sounds"]["game_deals"]),
                        SETTINGS.get("sounds.game_deals_volume", SOUND_VOLUME_DEFAULT),
                    )
        failed_ids = claimed_ids - delivered_ids
        if failed_ids:
            try:
                repo.release_items_for_notification(failed_ids)
            except DatabaseError as exc:
                return str(exc)
            self._new_item_ids.update(failed_ids)
        return None

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_header_compactness()
        self._update_header_height()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if (event.type() == QEvent.Type.WindowStateChange and self.isMinimized()
                and self._tray_available() and SETTINGS.get("minimize_to_tray", True)):
            QTimer.singleShot(0, self._hide_if_minimized)

    def _hide_if_minimized(self) -> None:
        if not self._quitting and self.isMinimized() and self._tray_available():
            self.hide()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        # The first WebEngine render surface can briefly hide its native window.
        QTimer.singleShot(0, self._dispose_players_if_hidden)

    def _dispose_players_if_hidden(self) -> None:
        if not self.isVisible():
            self._close_video_player()
            self._close_audio_player()

    def closeEvent(self, event) -> None:
        self._close_video_player()
        self._close_audio_player()
        self._close_article_feature_dialog()
        if (not self._quitting and self._tray_available()
                and SETTINGS.get("close_to_tray", True)):
            self.hide()
            event.ignore()
            return
        self._quitting = True
        self._schedule_timer.stop()
        self._daily_digest_timer.stop()
        self._daily_digest_startup_timer.stop()
        self._auto_backup_timer.stop()
        self._log_cleanup_timer.stop()
        self._network_timer.stop()
        self._cache_cleanup_timer.stop()
        self._pending_refresh.clear()
        self._sound_player.stop()
        self.viewer.stop_images()
        if self._net_monitor is not None:
            self._net_monitor.cancel()
        if (self._net_monitor is not None or self._worker is not None or self._opml_worker is not None
                or self._backup_worker is not None
                or self._article_worker is not None or self._favicon_worker is not None
                or self._avatar_worker is not None
                or self._cache_clean_worker is not None or self._fav_words_worker is not None
                or self._rules_worker is not None or self.viewer.is_loading_images):
            self._closing = True
            self.setEnabled(False)
            self.statusBar().showMessage(tr("closing_wait"))
            if self._worker is not None:
                self._worker.cancel()
            if self._opml_worker is not None:
                self._opml_worker.requestInterruption()
            if self._backup_worker is not None:
                self._backup_worker.requestInterruption()
            if self._article_worker is not None:
                self._pending_article_id = None
                self._article_worker.cancel()
            if self._favicon_worker is not None:
                self._favicon_worker.cancel()
            if self._avatar_worker is not None:
                self._avatar_worker.cancel()
            event.ignore()
            return
        if self._tray is not None:
            self._tray.hide()
        self._save_geometry()
        event.accept()
        if not self._quit_emitted:
            self._quit_emitted = True
            self.quit_requested.emit()
