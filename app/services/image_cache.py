from __future__ import annotations

import asyncio
import hashlib
import os
import stat
import tempfile
from pathlib import Path

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QImageReader

from app.core.fs_utils import is_link
from app.services.http_client import HttpClient, IMAGE_FETCH_TIMEOUT, valid_http_url

MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGE_PIXELS = 8_000_000
MAX_IMAGE_SIDE = 8192
DISPLAY_IMAGE_SIDE = 1280
_MAX_CACHE_BYTES = 5 * 1024 * 1024
_RASTER_FORMATS = {b"png", b"jpeg", b"jpg", b"gif", b"webp", b"bmp", b"ico"}


def safe_image_url(url: str) -> bool:
    """Apply the same URL restrictions as HttpClient before cache IO."""
    return valid_http_url(url)


def _valid_size(width: int, height: int) -> bool:
    return (0 < width <= MAX_IMAGE_SIDE and 0 < height <= MAX_IMAGE_SIDE
            and width * height <= MAX_IMAGE_PIXELS)


def _decode(body: bytes, *, cached: bool = False) -> QImage | None:
    """Only a raster's first frame, with dimensions checked before decoding."""
    buffer = QBuffer()
    buffer.setData(QByteArray(body))
    if not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
        return None
    try:
        reader = QImageReader(buffer)
        reader.setDecideFormatFromContent(True)
        image_format = bytes(reader.format()).lower()
        if image_format not in _RASTER_FORMATS or (cached and image_format != b"png"):
            return None
        size = reader.size()
        if not _valid_size(size.width(), size.height()):
            return None
        if cached and max(size.width(), size.height()) > DISPLAY_IMAGE_SIDE:
            return None
        reader.setAutoTransform(True)
        image = reader.read()
        if image.isNull() or not _valid_size(image.width(), image.height()):
            return None
        if max(image.width(), image.height()) > DISPLAY_IMAGE_SIDE:
            image = image.scaled(
                DISPLAY_IMAGE_SIDE, DISPLAY_IMAGE_SIDE,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        return None if image.isNull() else image
    except (RuntimeError, ValueError):
        return None
    finally:
        buffer.close()


class ImageCache:
    def __init__(self, directory: Path) -> None:
        # abspath is lexical: do not resolve symlinks or touch disk at init.
        self.directory = Path(os.path.abspath(directory))

    def cached_path(self, alias_url: str) -> Path | None:
        if not isinstance(alias_url, str):
            return None
        try:
            name = hashlib.sha256(alias_url.encode("utf-8")).hexdigest() + ".png"
        except UnicodeEncodeError:
            return None
        return self.directory / name

    async def load(self, http: HttpClient, url: str) -> QImage | None:
        return await self.load_aliased(http, url, url)

    async def read_alias(self, alias_url: str) -> QImage | None:
        """Disk-cache read under an alias key without any network traffic."""
        path = self.cached_path(alias_url)
        if path is None:
            return None
        return await asyncio.to_thread(self._read, path.name)

    async def load_aliased(self, http: HttpClient, alias_url: str, image_url: str) -> QImage | None:
        """Fetch ``image_url`` but cache under the stable ``alias_url`` key.

        Used for channel avatars: the real image URL rotates, the feed URL does
        not, so the disk entry survives avatar URL changes.
        """
        path = self.cached_path(alias_url)
        if path is None or not safe_image_url(image_url):
            return None
        image = await asyncio.to_thread(self._read, path.name)
        if image is not None:
            return image
        response = await http.fetch_text(image_url, max_bytes=MAX_IMAGE_BYTES,
                                         timeout=IMAGE_FETCH_TIMEOUT)
        if not response.ok or not isinstance(response.body, bytes):
            return None
        if not response.body or len(response.body) > MAX_IMAGE_BYTES:
            return None
        content_type = next((value for key, value in response.headers.items()
                             if key.lower() == "content-type"), "")
        media_type = content_type.split(";", 1)[0].strip().lower()
        if media_type and (not media_type.startswith("image/") or "svg" in media_type):
            return None
        return await asyncio.to_thread(self._decode_and_store, path.name, response.body)

    def _safe_root(self, *, create: bool = False) -> bool:
        """Reject links/non-directories throughout the lexical directory chain."""
        try:
            for path in (*reversed(self.directory.parents), self.directory):
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    if not create:
                        return False
                    path.mkdir(exist_ok=True)
                    info = path.lstat()
                if is_link(info) or not stat.S_ISDIR(info.st_mode):
                    return False
            return True
        except (OSError, ValueError):
            return False

    def _read(self, name: str) -> QImage | None:
        try:
            if not self._safe_root():
                return None
            path = self.directory / name
            info = path.lstat()
            if (is_link(info) or not stat.S_ISREG(info.st_mode)
                    or not 0 < info.st_size <= _MAX_CACHE_BYTES):
                return None
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            with os.fdopen(os.open(path, flags), "rb") as file:
                opened = os.fstat(file.fileno())
                if (not stat.S_ISREG(opened.st_mode) or is_link(opened)
                        or (info.st_dev, info.st_ino) != (opened.st_dev, opened.st_ino)
                        or not 0 < opened.st_size <= _MAX_CACHE_BYTES
                        or not self._safe_root()):
                    return None
                body = file.read(_MAX_CACHE_BYTES)
                after = os.fstat(file.fileno())
                if len(body) != opened.st_size or after.st_size != opened.st_size:
                    return None
            return _decode(body, cached=True)
        except (OSError, ValueError, RuntimeError):
            return None

    def _decode_and_store(self, name: str, body: bytes) -> QImage | None:
        image = _decode(body)
        if image is not None:
            self._store(name, image)
        return image

    def _store(self, name: str, image: QImage) -> None:
        temporary: Path | None = None
        try:
            if not self._safe_root(create=True):
                return
            target = self.directory / name
            try:
                target.lstat()
            except FileNotFoundError:
                pass
            else:
                # Even invalid existing cache data belongs to the user. Never replace it.
                return
            buffer = QBuffer()
            if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
                return
            try:
                if not image.save(buffer, "PNG"):
                    return
                if not 0 < buffer.size() <= _MAX_CACHE_BYTES:
                    return
                body = bytes(buffer.data())
            finally:
                buffer.close()
            if not self._safe_root():
                return
            with tempfile.NamedTemporaryFile(dir=self.directory, prefix=".image-", delete=False) as file:
                temporary = Path(file.name)
                file.write(body)
                file.flush()
                os.fsync(file.fileno())
            if not self._safe_root():
                return
            # Publishing a hard link never overwrites an existing file or symlink.
            try:
                os.link(temporary, target, follow_symlinks=False)
            except OSError:
                if os.name != "nt":
                    raise
                # FAT32/exFAT have no hard links: on Windows rename keeps the
                # same guarantee - it refuses to replace an existing target.
                os.rename(temporary, target)
                temporary = None
        except (OSError, ValueError, RuntimeError, NotImplementedError):
            pass  # Read-only/unavailable disk cache must not prevent displaying the image.
        finally:
            if temporary is not None and self._safe_root():
                try:
                    temporary.unlink()  # Only remove the temporary file we created.
                except OSError:
                    pass
