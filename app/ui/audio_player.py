from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from app.core.i18n import tr
from app.core.settings import SETTINGS
from app.services.media_worker import MediaDownloadWorker
from app.ui.viewer import open_http_url


def safe_media_url(value: str) -> QUrl | None:
    """Accept only absolute HTTP(S) enclosure URLs without embedded credentials."""
    try:
        parts = urlsplit(str(value or "").strip())
        valid = (parts.scheme.lower() in {"http", "https"} and bool(parts.hostname)
                 and parts.username is None and parts.password is None
                 and (parts.port is None or parts.port >= 1)
                 and not any(char.isspace() or ord(char) < 32 or ord(char) == 127
                             for char in str(value)))
    except ValueError:
        return None
    url = QUrl(str(value).strip())
    return url if valid and url.isValid() else None


class AudioPlayerWidget(QWidget):
    """Minimal inline player for securely downloaded podcast enclosures."""

    closed = Signal()

    def __init__(self, item: dict, parent=None) -> None:
        url = safe_media_url(item.get("enclosure_url"))
        if url is None:
            raise ValueError("unsafe podcast enclosure URL")
        super().__init__(parent)
        self.setObjectName("podcastPlayerWidget")
        self.item_id = item.get("id")
        self._url = url
        self._disposed = False
        self._media_path: Path | None = None
        self._worker: MediaDownloadWorker | None = None
        self._loading = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        title = QLabel(str(item.get("title") or tr("podcast_title")), self)
        title.setObjectName("podcastPlayerTitle")
        title.setWordWrap(True)
        layout.addWidget(title)

        # Construction is network-free. QMediaPlayer only ever receives the
        # temporary local file after HttpClient has validated every HTTP hop.
        self._player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._player.setAudioOutput(self._audio)
        self._player.playingChanged.connect(self._update_play_button)
        self._player.errorOccurred.connect(self._playback_error)

        self.status = QLabel(self)
        self.status.setObjectName("podcastPlayerStatus")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.play_button = QPushButton(tr("podcast_play"), self)
        self.play_button.setObjectName("podcastPlayButton")
        self.play_button.clicked.connect(self._toggle_playback)
        buttons.addWidget(self.play_button)
        self.open_button = QPushButton(tr("viewer_open_original"), self)
        self.open_button.setObjectName("podcastOpenMediaButton")
        self.open_button.clicked.connect(lambda: open_http_url(self._url))
        buttons.addWidget(self.open_button)
        self.close_button = QPushButton(tr("btn_close"), self)
        self.close_button.setObjectName("podcastCloseButton")
        self.close_button.clicked.connect(self.close_player)
        buttons.addWidget(self.close_button)
        buttons.addStretch()
        layout.addLayout(buttons)

        # Settings can change asynchronously while a network-dependent player is active.
        self._offline_timer = QTimer(self)
        self._offline_timer.setInterval(250)
        self._offline_timer.timeout.connect(self._enforce_offline)

    @staticmethod
    def _offline() -> bool:
        return bool(SETTINGS.get("offline_mode", False))

    @staticmethod
    def _remove_temp(path: Path | None) -> None:
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def _update_play_button(self) -> None:
        if self._disposed:
            return
        playing = self._player.isPlaying()
        self.play_button.setText(tr("btn_pause") if playing else tr("podcast_play"))
        if not playing and self._worker is None:
            self._offline_timer.stop()

    def retranslate(self) -> None:
        self.open_button.setText(tr("viewer_open_original"))
        self.close_button.setText(tr("btn_close"))
        self._update_play_button()

    def _toggle_playback(self) -> None:
        if self._disposed:
            return
        if self._player.isPlaying():
            self._player.pause()
            return
        if self._loading or self._worker is not None:
            return
        if self._media_path is not None:
            if self._offline():
                self._enforce_offline()
                return
            self.status.clear()
            self._player.play()
            self._offline_timer.start()
            self._update_play_button()
            return
        self._start_download()

    def _start_download(self) -> None:
        if self._offline():
            self.status.setText(tr("set_offline_mode"))
            return
        self._loading = True
        self.play_button.setEnabled(False)
        self.status.setText(tr("status_checking"))
        worker = MediaDownloadWorker(self._url.toString())
        self._worker = worker
        worker.loaded.connect(self._media_loaded)
        worker.failed.connect(self._download_failed)
        worker.finished.connect(self._download_finished)
        self._offline_timer.start()
        worker.start()

    def _media_loaded(self, value: str) -> None:
        worker = self._worker
        if self._disposed:
            if worker is not None:
                worker.discard_temp()
            return
        path = worker.take_path() if worker is not None else None
        if path is None or str(path) != value:
            self._loading = False
            self.status.setText(tr("set_offline_mode") if self._offline()
                                else tr("err_request_failed"))
            self._offline_timer.stop()
            return
        if self._offline():
            # Ownership has transferred, but playback is still forbidden.
            self._remove_temp(path)
            worker.cancel()
            self._loading = False
            self.status.setText(tr("set_offline_mode"))
            self._offline_timer.stop()
            return

        self._media_path = path
        self._loading = False
        self.status.clear()
        self._player.setSource(QUrl.fromLocalFile(str(path)))
        self._player.play()
        self._offline_timer.start()
        self._update_play_button()

    def _download_failed(self, error: str) -> None:
        if self._disposed:
            return
        self._loading = False
        self._offline_timer.stop()
        if error == "offline mode":
            self.status.setText(tr("set_offline_mode"))
        elif error == "blocked or invalid URL":
            self.status.setText(tr("add_source_invalid_url"))
        else:
            # Never surface raw transport errors: URLs may contain secrets.
            self.status.setText(tr("err_request_failed"))

    def _download_finished(self) -> None:
        worker = self.sender()
        if worker is not self._worker:
            return
        self._worker = None
        if not self._disposed:
            self._loading = False
            self.play_button.setEnabled(True)
            if self._media_path is None:
                self._offline_timer.stop()

    def _playback_error(self, error, _message: str) -> None:
        if self._disposed or error == QMediaPlayer.Error.NoError:
            return
        self._clear_media()
        self._loading = False
        self.status.setText(tr("err_request_failed"))
        self.play_button.setEnabled(True)
        self._offline_timer.stop()

    def _enforce_offline(self) -> None:
        if self._disposed or not self._offline():
            return
        if self._worker is not None:
            self._worker.cancel()
        self._clear_media()
        self._loading = False
        self.status.setText(tr("set_offline_mode"))
        self.play_button.setEnabled(self._worker is None)
        self._offline_timer.stop()

    def _clear_media(self) -> None:
        self._player.stop()
        # Unload before unlinking so Windows can release the media handle.
        self._player.setSource(QUrl())
        path = self._media_path
        self._media_path = None
        self._remove_temp(path)

    def close_player(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        self._offline_timer.stop()
        if self._worker is not None:
            self._worker.cancel()
        self._clear_media()
        self.play_button.setEnabled(False)
        self.hide()
        self.closed.emit()
        self.deleteLater()
