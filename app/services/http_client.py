"""Async HTTP client: single keep-alive session, timeouts, size caps,
conditional requests via ETag / Last-Modified (TZ 6.8, 15.6, 15.7).

Public hosts are verified before every redirect hop; a resolver wrapper keeps
the check valid for the real connection too (DNS rebinding protection).
"""
from __future__ import annotations

import asyncio
import base64
import ipaddress
import math
import os
import socket
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.resolver import ResolveResult

from app.core import APP_VERSION
from app.core.settings import SETTINGS

USER_AGENT = f"Mozilla/5.0 (compatible; KoalaNews/{APP_VERSION}; RSS reader)"
MAX_USER_AGENT_LEN = 512
MAX_BYTES = 5 * 1024 * 1024          # TZ 15.7: hard cap per response
CONNECT_TIMEOUT = 10
TOTAL_TIMEOUT = 30
MAX_REDIRECTS = 5
CHUNK_SIZE = 64 * 1024
POOL_LIMIT = 20
KEEPALIVE_TIMEOUT = 30
SAFE_HOST_TTL = 60.0
MAX_ATTEMPTS = 3                     # initial try + 2 bounded retries
RETRY_BASE_DELAY = 0.4
RETRY_MAX_DELAY = 4.0
RETRY_STATUSES = frozenset({429, 503})
PROBE_TIMEOUT = 6.0
IMAGE_FETCH_TIMEOUT = 10
ARTICLE_FETCH_TIMEOUT = 15
MAX_MEDIA_BYTES = 512 * 1024 * 1024      # full-download cap for podcast enclosures
MEDIA_FETCH_TIMEOUT = 300                # total deadline, including every redirect


def basic_auth_headers(username: str, password: str) -> dict[str, str]:
    """Return a Basic Authorization header for locally stored feed credentials."""
    login = str(username or "")
    if not login:
        return {}
    token = base64.b64encode(f"{login}:{password or ''}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def origin_of(url: str) -> tuple[str, str, int | None]:
    """Stable request origin used to decide whether credentials may be sent."""
    parts = urlsplit(url)
    return (parts.scheme.lower(), (parts.hostname or "").lower(), parts.port)


def same_origin(left: str, right: str) -> bool:
    return origin_of(left) == origin_of(right)


def _drop_credentials(headers: dict[str, str]) -> None:
    sensitive = {"authorization", "cookie", "proxy-authorization"}
    for name in tuple(headers):
        if name.lower() in sensitive:
            del headers[name]


def _setting_text(key: str) -> str:
    return str(SETTINGS.get(key, "") or "").strip()


def _offline_mode() -> bool:
    return bool(SETTINGS.get("offline_mode", False))


def _user_agent() -> str:
    custom = _setting_text("custom_user_agent")
    if not custom or any(ord(char) < 32 or ord(char) == 127 for char in custom):
        return USER_AGENT
    return custom[:MAX_USER_AGENT_LEN]


def _proxy_config() -> tuple[str | None, str | None]:
    if not bool(SETTINGS.get("proxy_enabled", False)):
        return None, None
    url = _setting_text("proxy_url")
    if _url_host(url) is None:
        return None, None
    username = _setting_text("proxy_username")
    auth = aiohttp.encode_basic_auth(username, _setting_text("proxy_password")) if username else None
    return url, auth


@dataclass
class FetchResult:
    url: str
    status: int = 0
    body: bytes = b""
    etag: str | None = None
    last_modified: str | None = None
    not_modified: bool = False
    error: str | None = None
    headers: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.error is None and 200 <= self.status < 300


@dataclass
class DownloadResult:
    """A completed temporary download; path ownership passes to the caller."""
    url: str
    path: Path | None = None
    status: int = 0
    size: int = 0
    content_type: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.path is not None and 200 <= self.status < 300


def _url_host(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None
                or (parts.port is not None and parts.port < 1)
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)):
            return None
        return parts.hostname
    except ValueError:
        return None


def valid_http_url(url: object) -> bool:
    """True when a URL passes the shared scheme/host/credential/port checks."""
    return isinstance(url, str) and _url_host(url) is not None


def _public_address(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return address.is_global and not (address.is_loopback or address.is_link_local
                                      or address.is_multicast or address.is_reserved
                                      or address.is_unspecified or address.is_private)


_PLAYLIST_SUFFIXES = frozenset({
    ".m3u", ".m3u8", ".mpd", ".pls", ".asx", ".smil", ".ram", ".rm",
    ".wpl", ".xspf", ".url",
})
_PLAYLIST_MEDIA_TYPES = frozenset({
    "application/vnd.apple.mpegurl", "application/x-mpegurl",
    "audio/mpegurl", "audio/x-mpegurl", "application/dash+xml",
    "audio/x-scpls", "application/xspf+xml", "application/smil",
    "application/asx", "video/vnd.rn-realvideo",
})


def _media_suffix(url: str) -> str:
    try:
        suffix = Path(urlsplit(url).path).suffix.lower()
    except ValueError:
        return ".bin"
    return suffix if (suffix.startswith(".") and 2 <= len(suffix) <= 12
                      and suffix[1:].isascii() and suffix[1:].isalnum()) else ".bin"


def _playlist_response(url: str, content_type: str | None, path: Path) -> bool:
    """Reject manifests that could make a local QMediaPlayer fetch more URLs."""
    if _media_suffix(url) in _PLAYLIST_SUFFIXES:
        return True
    media_type = (content_type or "").split(";", 1)[0].strip().lower()
    if media_type in _PLAYLIST_MEDIA_TYPES:
        return True
    with path.open("rb") as source:
        sample = source.read(4096).lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if sample.startswith((b"#extm3u", b"[playlist]", b"<asx", b"<smil", b"<wpl",
                          b"<?xml", b"<mpd")):
        return True
    first_line = sample.splitlines()[0].strip() if sample else b""
    return first_line.startswith((b"http://", b"https://"))


def _unlink_temp(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


async def _resolve_addresses(host: str, port: int | None,
                            family: int = socket.AF_UNSPEC) -> list:
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def resolve() -> None:
        try:
            result = socket.getaddrinfo(host, port, family=family,
                                        type=socket.SOCK_STREAM)
            error = None
        except Exception as exc:
            result = None
            error = exc

        def deliver() -> None:
            if future.done():
                return
            if error is not None:
                future.set_exception(error)
            else:
                future.set_result(result)

        try:
            loop.call_soon_threadsafe(deliver)
        except RuntimeError:
            pass

    threading.Thread(target=resolve, name="koala-dns", daemon=True).start()
    return await future


class _DaemonResolver(aiohttp.abc.AbstractResolver):
    """Resolve DNS without tying worker shutdown to the system resolver."""

    async def resolve(self, host: str, port: int = 0,
                      family: int = socket.AF_INET):
        infos = await _resolve_addresses(host, port, family)
        return [
            ResolveResult(
                hostname=host, host=info[4][0], port=port, family=info[0],
                proto=info[2], flags=info[3])
            for info in infos if info[4]
        ]

    async def close(self) -> None:
        pass


class _PublicResolver(aiohttp.abc.AbstractResolver):
    """Filter DNS answers at connection time, closing the rebinding TOCTOU."""

    def __init__(self, inner: aiohttp.abc.AbstractResolver) -> None:
        self._inner = inner

    async def resolve(self, host: str, port: int = 0,
                      family: int = socket.AF_INET):
        infos = await self._inner.resolve(host, port, family)
        safe = []
        for info in infos:
            # aiohttp resolvers return ResolveResult mappings, not getaddrinfo
            # tuples; accept both shapes so custom resolvers work too.
            address = info["host"] if isinstance(info, dict) else info[4][0]
            if _public_address(address):
                safe.append(info)
        if not safe:
            raise OSError(f"blocked private address for {host}")
        return safe

    async def close(self) -> None:
        await self._inner.close()


class HttpClient:
    """Owned by the asyncio worker thread; one session for the whole app."""

    def __init__(self, *, resolver: aiohttp.abc.AbstractResolver | None = None,
                 allow_private_hosts: bool | None = None) -> None:
        self._session: aiohttp.ClientSession | None = None
        if allow_private_hosts is None:
            allow_private_hosts = os.environ.get("KOALA_ALLOW_PRIVATE_HTTP") == "1"
        self._allow_private_hosts = allow_private_hosts
        self._closed = False
        self._resolver = resolver if (allow_private_hosts or resolver is None) \
            else _PublicResolver(resolver)
        self._lock = asyncio.Lock()
        self._safe_hosts: dict[str, tuple[bool, float]] = {}
        self._safe_lock = asyncio.Lock()
        self._user_agent = _user_agent()
        self._proxy_url, self._proxy_auth = _proxy_config()

    def _request_options(self) -> dict:
        headers = {"Proxy-Authorization": self._proxy_auth} if self._proxy_auth else None
        return {"proxy": self._proxy_url, "proxy_headers": headers}

    async def session(self) -> aiohttp.ClientSession:
        if self._closed:
            raise RuntimeError("HttpClient has been closed")
        async with self._lock:
            if self._session is None or self._session.closed:
                if self._resolver is None:
                    inner = _DaemonResolver()
                    self._resolver = (inner if self._allow_private_hosts
                                      else _PublicResolver(inner))
                connector = aiohttp.TCPConnector(
                    limit=POOL_LIMIT, keepalive_timeout=KEEPALIVE_TIMEOUT,
                    resolver=self._resolver, enable_cleanup_closed=True)
                self._session = aiohttp.ClientSession(
                    connector=connector,
                    headers={"User-Agent": self._user_agent,
                             "Accept": "application/rss+xml, application/atom+xml, "
                                       "application/xml, text/xml, text/html, */*"},
                    timeout=aiohttp.ClientTimeout(total=TOTAL_TIMEOUT,
                                                  connect=CONNECT_TIMEOUT))
            return self._session

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None
        if self._resolver is not None:
            await self._resolver.close()
            self._resolver = None

    async def _url_allowed(self, url: str) -> bool:
        host = _url_host(url)
        if host is None:
            return False
        if self._allow_private_hosts:
            return True
        key = host.lower().rstrip(".")
        now = time.monotonic()
        async with self._safe_lock:
            cached = self._safe_hosts.get(key)
            if cached is not None and now - cached[1] < SAFE_HOST_TTL:
                return cached[0]
        if not _public_address(key):
            async with self._safe_lock:
                self._safe_hosts[key] = (False, now)
            return False
        try:
            infos = await asyncio.wait_for(
                _resolve_addresses(key, None), timeout=CONNECT_TIMEOUT)
        except (OSError, UnicodeError, ValueError, asyncio.TimeoutError):
            return False
        allowed = bool(infos) and all(
            _public_address(info[4][0]) for info in infos if info[4]
        )
        async with self._safe_lock:
            self._safe_hosts[key] = (allowed, now)
        return allowed

    @staticmethod
    def _retry_delay(result: FetchResult | None, attempt: int) -> float:
        if result is not None and result.status in RETRY_STATUSES:
            value = result.headers.get("retry-after", "")
            try:
                return min(max(float(value), 0.0), RETRY_MAX_DELAY)
            except (TypeError, ValueError):
                pass
        return min(RETRY_BASE_DELAY * (2 ** attempt), RETRY_MAX_DELAY)

    async def fetch(self, url: str, *, etag: str | None = None,
                    last_modified: str | None = None,
                    headers: dict | None = None,
                    max_bytes: int = MAX_BYTES,
                    timeout: float = TOTAL_TIMEOUT,
                    follow_redirects: bool = True) -> FetchResult:
        """GET with conditional headers, size cap, retries and safe redirects."""
        if _offline_mode():
            return FetchResult(url=url, error="offline mode")
        request_headers: dict[str, str] = {}
        if headers:
            request_headers.update(headers)
        if etag:
            request_headers["If-None-Match"] = etag
        if last_modified:
            request_headers["If-Modified-Since"] = last_modified

        try:
            async with asyncio.timeout(timeout):
                last_result: FetchResult | None = None
                for attempt in range(MAX_ATTEMPTS):
                    try:
                        result = await self._fetch_once(
                            url, request_headers, max_bytes=max_bytes, timeout=timeout,
                            follow_redirects=follow_redirects)
                        transient = (result.status in RETRY_STATUSES
                                     or (result.error is not None
                                         and any(marker in result.error.lower()
                                                 for marker in ("timeout", "timed out",
                                                                "disconnect"))))
                        if transient and attempt + 1 < MAX_ATTEMPTS:
                            last_result = result
                            await asyncio.sleep(self._retry_delay(result, attempt))
                            continue
                        return result
                    except (aiohttp.ClientConnectorError, aiohttp.ClientOSError,
                            aiohttp.ServerDisconnectedError, ConnectionError) as exc:
                        if attempt + 1 == MAX_ATTEMPTS:
                            return FetchResult(url=url, error=str(exc) or type(exc).__name__)
                        last_result = None
                        await asyncio.sleep(self._retry_delay(last_result, attempt))
                return last_result or FetchResult(url=url, error="request failed")
        except asyncio.TimeoutError:
            return FetchResult(url=url, error="request timed out")

    async def _fetch_once(self, url: str, request_headers: dict[str, str], *,
                          max_bytes: int, timeout: float,
                          follow_redirects: bool) -> FetchResult:
        current = url
        # Redirect handling drops conditional headers from the outgoing copy.
        # fetch() reuses the original dict for retries, so never mutate it.
        headers = dict(request_headers)
        try:
            session = await self.session()
            timeout_cfg = aiohttp.ClientTimeout(total=timeout, connect=CONNECT_TIMEOUT)
            redirects = MAX_REDIRECTS if follow_redirects else 0
            for redirect in range(redirects + 1):
                if not await self._url_allowed(current):
                    return FetchResult(url=current, error="blocked or invalid URL")
                async with session.get(current, headers=headers,
                                       timeout=timeout_cfg,
                                       allow_redirects=False,
                                       **self._request_options()) as resp:
                    result = FetchResult(
                        url=str(resp.url),
                        status=resp.status,
                        etag=resp.headers.get("ETag"),
                        last_modified=resp.headers.get("Last-Modified"),
                        headers={key.lower(): value for key, value in resp.headers.items()},
                    )
                    if (follow_redirects
                            and resp.status in {301, 302, 303, 307, 308}):
                        location = resp.headers.get("Location")
                        if not location:
                            result.error = "invalid redirect"
                            return result
                        if redirect == MAX_REDIRECTS:
                            result.error = "too many redirects"
                            return result
                        next_url = urljoin(str(resp.url), location)
                        if origin_of(next_url) != origin_of(str(resp.url)):
                            _drop_credentials(headers)
                        current = next_url
                        if resp.status in {301, 302, 303}:
                            headers.pop("If-None-Match", None)
                            headers.pop("If-Modified-Since", None)
                        continue
                    if resp.status == 304:
                        result.not_modified = True
                        return result
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in resp.content.iter_chunked(CHUNK_SIZE):
                        size += len(chunk)
                        if size > max_bytes:
                            result.error = "response too large"
                            return result
                        chunks.append(chunk)
                    result.body = b"".join(chunks)
                    return result
            return FetchResult(url=current, error="too many redirects")
        except asyncio.CancelledError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            return FetchResult(url=url, error=str(exc) or type(exc).__name__)

    async def download_to_temp(self, url: str, *, max_bytes: int = MAX_MEDIA_BYTES,
                               timeout: float = MEDIA_FETCH_TIMEOUT) -> DownloadResult:
        """Download media through the normal URL/DNS/redirect/offline policy.

        The response is streamed to a private temporary file instead of being
        buffered in memory. Redirects are manual and validated before every
        hop. The caller owns ``result.path`` only when ``result.ok`` is true;
        every error and cancellation removes the partial file here.
        """
        if _offline_mode():
            return DownloadResult(url=url, error="offline mode")
        try:
            limit = int(max_bytes)
            deadline = float(timeout)
            if limit <= 0 or not math.isfinite(deadline) or deadline <= 0:
                return DownloadResult(url=url, error="invalid download limit")
            # A caller may choose a lower cap, never bypass the media ceilings.
            limit = min(limit, MAX_MEDIA_BYTES)
            deadline = min(deadline, MEDIA_FETCH_TIMEOUT)
        except (TypeError, ValueError, OverflowError):
            return DownloadResult(url=url, error="invalid download limit")

        current = url
        temp_path: Path | None = None
        keep_temp = False
        completed: DownloadResult | None = None
        try:
            async with asyncio.timeout(deadline):
                for redirect in range(MAX_REDIRECTS + 1):
                    if _offline_mode():
                        return DownloadResult(url=current, error="offline mode")
                    if not await self._url_allowed(current):
                        return DownloadResult(url=current, error="blocked or invalid URL")
                    session = await self.session()
                    timeout_cfg = aiohttp.ClientTimeout(total=deadline,
                                                        connect=CONNECT_TIMEOUT)
                    async with session.get(current, allow_redirects=False,
                                           timeout=timeout_cfg,
                                           **self._request_options()) as resp:
                        if resp.status in {301, 302, 303, 307, 308}:
                            location = resp.headers.get("Location")
                            if not location:
                                return DownloadResult(url=str(resp.url),
                                                      status=resp.status,
                                                      error="invalid redirect")
                            if redirect == MAX_REDIRECTS:
                                return DownloadResult(url=str(resp.url),
                                                      status=resp.status,
                                                      error="too many redirects")
                            current = urljoin(str(resp.url), location)
                            continue

                        result = DownloadResult(
                            url=str(resp.url), status=resp.status,
                            content_type=resp.headers.get("Content-Type"),
                        )
                        if not 200 <= resp.status < 300:
                            result.error = f"unexpected HTTP status {resp.status}"
                            return result
                        declared = resp.headers.get("Content-Length")
                        if declared:
                            try:
                                if int(declared) > limit:
                                    result.error = "response too large"
                                    return result
                            except (TypeError, ValueError):
                                pass  # Actual streamed bytes are still capped below.

                        temporary = tempfile.NamedTemporaryFile(
                            prefix="koala_media_", suffix=_media_suffix(current),
                            delete=False,
                        )
                        temp_path = Path(temporary.name)
                        size = 0
                        with temporary:
                            async for chunk in resp.content.iter_chunked(CHUNK_SIZE):
                                if _offline_mode():
                                    result.error = "offline mode"
                                    return result
                                size += len(chunk)
                                if size > limit:
                                    result.error = "response too large"
                                    return result
                                temporary.write(chunk)
                        if _offline_mode():
                            result.error = "offline mode"
                            return result
                        if size == 0:
                            result.error = "empty media response"
                            return result
                        if _playlist_response(current, result.content_type, temp_path):
                            result.error = "playlist media is not supported"
                            return result
                        result.path = temp_path
                        result.size = size
                        completed = result
                        break
            if completed is not None:
                # Context cleanup has finished; only now transfer ownership.
                keep_temp = True
                return completed
            return DownloadResult(url=current, error="too many redirects")
        except asyncio.CancelledError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            return DownloadResult(url=url, error=str(exc) or type(exc).__name__)
        finally:
            if not keep_temp:
                _unlink_temp(temp_path)

    async def post_json(self, url: str, payload: dict, *, headers: dict | None = None,
                        max_bytes: int = MAX_BYTES,
                        timeout: float = TOTAL_TIMEOUT) -> FetchResult:
        """POST a JSON body (platform APIs); same size cap and timeouts."""
        if _offline_mode():
            return FetchResult(url=url, error="offline mode")
        try:
            if not await self._url_allowed(url):
                return FetchResult(url=url, error="blocked or invalid URL")
            session = await self.session()
            timeout_cfg = aiohttp.ClientTimeout(total=timeout, connect=CONNECT_TIMEOUT)
            async with session.post(url, json=payload, headers=headers,
                                    timeout=timeout_cfg,
                                    allow_redirects=False,
                                    **self._request_options()) as resp:
                result = FetchResult(
                    url=str(resp.url),
                    status=resp.status,
                    headers={key.lower(): value for key, value in resp.headers.items()},
                )
                chunks: list[bytes] = []
                size = 0
                async for chunk in resp.content.iter_chunked(CHUNK_SIZE):
                    size += len(chunk)
                    if size > max_bytes:
                        result.error = "response too large"
                        return result
                    chunks.append(chunk)
                result.body = b"".join(chunks)
                return result
        except asyncio.CancelledError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            return FetchResult(url=url, error=str(exc) or type(exc).__name__)

    async def fetch_text(self, url: str, *, max_bytes: int = MAX_BYTES,
                         timeout: float = TOTAL_TIMEOUT,
                         headers: dict | None = None) -> FetchResult:
        """Follow only safe HTTP(S) redirects, without embedded credentials.

        Caller-supplied headers (feed Basic Auth) are used for the initial
        origin only and are dropped if a redirect leaves that origin.
        """
        current = url
        hop_headers = dict(headers) if headers else None
        try:
            async with asyncio.timeout(timeout):
                for redirect in range(MAX_REDIRECTS + 1):
                    if _url_host(current) is None:
                        return FetchResult(url=current, error="invalid article URL")
                    options: dict[str, Any] = {"max_bytes": max_bytes, "timeout": timeout,
                                               "follow_redirects": False}
                    if hop_headers is not None:
                        options["headers"] = hop_headers
                    result = await self.fetch(current, **options)
                    if result.error or result.status not in {301, 302, 303, 307, 308}:
                        return result
                    location = result.headers.get("location")
                    if not location or redirect == MAX_REDIRECTS:
                        return FetchResult(url=current,
                                           error="invalid or excessive article redirects")
                    next_url = urljoin(result.url, location)
                    if hop_headers and not same_origin(result.url, next_url):
                        hop_headers = None
                    current = next_url
        except ValueError:
            return FetchResult(url=current, error="invalid article URL")
        except asyncio.TimeoutError:
            return FetchResult(url=current, error="article request timed out")

    async def reachable(self, timeout: float = PROBE_TIMEOUT) -> bool:
        """Check trusted endpoints concurrently within one probe deadline."""
        if _offline_mode():
            return False
        probe_urls = (
            "https://www.gstatic.com/generate_204",
            "https://www.cloudflare.com/cdn-cgi/trace",
            "https://www.msftconnecttest.com/connecttest.txt",
        )
        timeout_cfg = aiohttp.ClientTimeout(total=timeout)

        async def attempt(session: aiohttp.ClientSession, url: str) -> bool:
            try:
                async with session.head(url, timeout=timeout_cfg,
                                        allow_redirects=False,
                                        **self._request_options()) as resp:
                    return 200 <= resp.status < 300 or 400 <= resp.status < 500
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                return False
            except Exception:
                # A broken resolver must not kill the connectivity monitor.
                return False

        tasks = []
        try:
            async with asyncio.timeout(timeout):
                session = await self.session()
                tasks = [asyncio.create_task(attempt(session, url))
                         for url in probe_urls]
                for result in asyncio.as_completed(tasks):
                    if await result:
                        return True
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            return False
        finally:
            # Await losing requests so their response contexts release connections.
            for task in tasks:
                if not task.done() and not task.cancelling():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return False
