from __future__ import annotations

from urllib.parse import urlsplit

from PySide6.QtCore import QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWebEngineCore import (
    QWebEngineHttpRequest, QWebEnginePage, QWebEngineProfile, QWebEngineSettings,
    QWebEngineUrlRequestInfo, QWebEngineUrlRequestInterceptor,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMessageBox, QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from app.core import APP_ID, paths
from app.core.i18n import tr
from app.parsers.youtube import item_video_id
from app.ui.viewer import open_http_url


_PLAYER_HOSTS = {"www.youtube-nocookie.com", "www.youtube.com", "www.google.com",
                 "www.gstatic.com", "fonts.gstatic.com", "youtubei.googleapis.com",
                 "jnn-pa.googleapis.com"}
_PLAYER_DOMAINS = ("googlevideo.com", "ytimg.com", "doubleclick.net",
                   "googlesyndication.com", "googleadservices.com")
_RESOURCE = QWebEngineUrlRequestInfo.ResourceType


def player_request_allowed(url: QUrl, resource_type, embed_url: QUrl) -> bool:
    if resource_type == _RESOURCE.ResourceTypeMainFrame:
        return url == embed_url
    if resource_type in {_RESOURCE.ResourceTypeServiceWorker, _RESOURCE.ResourceTypeWebSocket}:
        return False
    if url.scheme() == "blob":
        origin = QUrl(url.toString()[5:])
        return (resource_type == _RESOURCE.ResourceTypeMedia
                and origin.scheme() == "https" and origin.host() == embed_url.host()
                and origin.port(443) == 443 and not origin.userInfo())
    if url.scheme() == "data":
        return resource_type in {_RESOURCE.ResourceTypeImage, _RESOURCE.ResourceTypeFontResource}
    try:
        parts = urlsplit(url.toString())
        host = parts.hostname or ""
        if (parts.scheme != "https" or parts.username is not None or parts.password is not None
                or parts.port not in {None, 443}
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url.toString())):
            return False
    except ValueError:
        return False
    if host not in _PLAYER_HOSTS and not any(
            host == domain or host.endswith("." + domain) for domain in _PLAYER_DOMAINS):
        return False
    if resource_type == _RESOURCE.ResourceTypeSubFrame and host in {
            "www.youtube.com", "www.youtube-nocookie.com"}:
        return parts.path.startswith("/embed/")
    return True


class _PlayerRequests(QWebEngineUrlRequestInterceptor):
    def __init__(self, embed_url: QUrl, parent=None) -> None:
        super().__init__(parent)
        self.embed_url = embed_url

    def interceptRequest(self, info) -> None:
        allowed = player_request_allowed(info.requestUrl(), info.resourceType(), self.embed_url)
        info.block(not allowed)
        if allowed and info.resourceType() == _RESOURCE.ResourceTypeMainFrame:
            # YouTube requires desktop embeds to identify their application via Referer.
            info.setHttpHeader(b"Referer", f"https://{APP_ID.lower()}/".encode("ascii"))


class _PlayerPage(QWebEnginePage):
    def __init__(self, profile, embed_url: QUrl, parent=None) -> None:
        super().__init__(profile, parent)
        self.embed_url = embed_url
        self.permissionRequested.connect(lambda permission: permission.deny())
        self.certificateError.connect(lambda error: error.rejectCertificate())

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        resource = _RESOURCE.ResourceTypeMainFrame if is_main_frame else _RESOURCE.ResourceTypeSubFrame
        return player_request_allowed(url, resource, self.embed_url)

    def createWindow(self, window_type):
        return None

    def chooseFiles(self, mode, old_files, accepted_mime_types):
        return []


class VideoPlayerWidget(QWidget):
    """Inline YouTube player placed in the article-viewing pane, not in a window."""

    closed = Signal()

    def __init__(self, item: dict, parent=None) -> None:
        video_id = item_video_id(item)
        if video_id is None:
            raise ValueError("Not a YouTube RSS video")
        super().__init__(parent)
        self.setObjectName("videoPlayerWidget")
        self.item_id = item.get("id")
        # www.youtube.com, not youtube-nocookie.com: the privacy host is
        # unreachable on some networks (connection timeout there, verified
        # 2026-11-20) while the regular host serves the same embed.
        self.embed_url = QUrl(f"https://www.youtube.com/embed/{video_id}"
                              "?autoplay=0&playsinline=1&rel=0")
        self._original_url = QUrl(item["url"])
        self._started = False
        self._disposed = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.view = QWebEngineView(self)
        self.view.setObjectName("youtubeWebView")
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        layout.addWidget(self.view, 1)
        self.status = QLabel(self)
        self.status.setObjectName("youtubePlayerStatus")
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        self.open_button = QPushButton(tr("viewer_open_original"), self)
        self.open_button.setObjectName("youtubeOpenOriginalButton")
        self.open_button.clicked.connect(lambda: open_http_url(self._original_url))
        buttons.addWidget(self.open_button)
        hint = tr("youtube_player_hint")
        self.info_button = QToolButton(self)
        self.info_button.setObjectName("youtubePlayerInfoButton")
        self.info_button.setText(tr("btn_help"))
        self.info_button.setAutoRaise(True)
        self.info_button.setToolTip(hint)
        self.info_button.setAccessibleName(hint)
        self.info_button.clicked.connect(lambda: QMessageBox.information(self, tr("tab_youtube"), hint))
        buttons.addWidget(self.info_button)
        buttons.addStretch()
        self.close_button = QPushButton(tr("btn_close"), self)
        self.close_button.setObjectName("youtubeCloseButton")
        self.close_button.clicked.connect(self.close_player)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        self._profile = QWebEngineProfile()
        paths.WEBENGINE_CACHE.mkdir(parents=True, exist_ok=True)
        self._profile.setCachePath(str(paths.WEBENGINE_CACHE))
        self._profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
        self._profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
        self._profile.setPersistentPermissionsPolicy(QWebEngineProfile.PersistentPermissionsPolicy.AskEveryTime)
        self._profile.downloadRequested.connect(lambda download: download.cancel())
        self._interceptor = _PlayerRequests(self.embed_url, self._profile)
        self._profile.setUrlRequestInterceptor(self._interceptor)
        self._page = _PlayerPage(self._profile, self.embed_url, self.view)
        self._page.destroyed.connect(self._profile.deleteLater)
        attributes = self._page.settings()
        for attribute in ("JavascriptCanOpenWindows", "JavascriptCanAccessClipboard", "JavascriptCanPaste",
                          "LocalContentCanAccessFileUrls", "LocalContentCanAccessRemoteUrls", "PluginsEnabled",
                          "FullScreenSupportEnabled", "ScreenCaptureEnabled", "AllowRunningInsecureContent",
                          "AllowGeolocationOnInsecureOrigins", "AllowWindowActivationFromJavaScript",
                          "HyperlinkAuditingEnabled", "PdfViewerEnabled", "NavigateOnDropEnabled",
                          "DnsPrefetchEnabled"):
            attributes.setAttribute(getattr(QWebEngineSettings.WebAttribute, attribute), False)
        attributes.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, True)
        self.view.setPage(self._page)
        # Prevent the white flash: QWebEngineView renders white before the
        # page loads; matching the theme keeps the transition smooth.
        self._page.setBackgroundColor(QColor(0, 0, 0, 0))
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(20_000)
        self._timeout.timeout.connect(self._load_timeout)
        self.view.loadFinished.connect(self._load_finished)
        self.view.renderProcessTerminated.connect(lambda *args: self._load_failed())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._started:
            self._started = True
            request = QWebEngineHttpRequest(self.embed_url)
            request.setHeader(b"Referer", f"https://{APP_ID.lower()}/".encode("ascii"))
            self._timeout.start()
            self.view.load(request)

    def _load_finished(self, ok: bool) -> None:
        if self._disposed:
            return
        self._timeout.stop()
        if ok:
            self.status.hide()
        else:
            self.status.setText(tr("youtube_player_failed"))
            self.status.show()

    def _load_failed(self) -> None:
        if not self._disposed:
            self._timeout.stop()
            self.status.setText(tr("youtube_player_failed"))
            self.status.show()

    def _load_timeout(self) -> None:
        self.view.stop()
        self._load_failed()

    def close_player(self) -> None:
        """Stop playback and remove the inline player from the article pane."""
        if self._disposed:
            return
        self._dispose_engine()
        self.hide()
        self.closed.emit()

    def _dispose_engine(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        self._timeout.stop()
        self.view.stop()
        self._page.deleteLater()
