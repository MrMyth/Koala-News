from __future__ import annotations

from collections import deque
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QSoundEffect

from app.core import paths
from app.core.logger import warning
from app.core.settings import SOUND_VOLUME_DEFAULT, SOUND_VOLUME_RANGE


def sound_path(name: object) -> Path | None:
    if (not isinstance(name, str) or not name or "/" in name or "\\" in name
            or Path(name).suffix.lower() != ".wav"):
        return None
    try:
        directory = paths.SOUNDS_DIR.resolve(strict=True)
        path = (directory / name).resolve(strict=True)
        if directory.is_dir() and path.parent == directory and path.is_file():
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def available_sounds() -> list[str]:
    try:
        return sorted((entry.name for entry in paths.SOUNDS_DIR.iterdir()
                       if sound_path(entry.name) is not None), key=str.casefold)
    except OSError:
        return []


class SoundPlayer(QObject):
    failed = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._effect: QSoundEffect | None = None
        self._queue: deque[tuple[Path, int]] = deque()
        self._active = False
        self._started = False

    def play(self, filename: object, volume: object) -> bool:
        path = sound_path(filename)
        if path is None:
            return False
        low, high = SOUND_VOLUME_RANGE
        try:
            level = max(low, min(high, int(volume)))
        except (TypeError, ValueError, OverflowError):
            level = SOUND_VOLUME_DEFAULT
        self._queue.append((path, level))
        self._start_next()
        return True

    def stop(self) -> None:
        self._queue.clear()
        self._active = False
        self._started = False
        if self._effect is not None:
            self._effect.stop()

    def _start_next(self) -> None:
        if self._active or not self._queue:
            return
        path, volume = self._queue.popleft()
        if self._effect is None:
            self._effect = QSoundEffect(self)
            self._effect.statusChanged.connect(self._on_status_changed)
            self._effect.playingChanged.connect(self._on_playing_changed)
        self._active = True
        self._started = False
        self._effect.setVolume(volume / 100)
        self._effect.setSource(QUrl.fromLocalFile(str(path)))
        self._on_status_changed()

    def _on_status_changed(self) -> None:
        if not self._active or self._effect is None:
            return
        status = self._effect.status()
        if status == QSoundEffect.Status.Error:
            filename = self._effect.source().toLocalFile()
            warning("Unable to play notification sound: %s", filename)
            self._finish()
            self.failed.emit(Path(filename).name)
        elif status == QSoundEffect.Status.Ready and not self._started:
            self._started = True
            self._effect.play()
            if not self._effect.isPlaying():
                self._finish()

    def _on_playing_changed(self) -> None:
        if self._active and self._started and not self._effect.isPlaying():
            self._finish()

    def _finish(self) -> None:
        self._active = False
        self._started = False
        QTimer.singleShot(0, self._start_next)
