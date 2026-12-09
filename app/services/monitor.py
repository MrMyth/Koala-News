"""Probe connectivity in a dedicated Qt thread with its own asyncio loop."""
from __future__ import annotations

import asyncio
import socket
import threading

from aiohttp.abc import AbstractResolver
from PySide6.QtCore import QThread, Signal

from app.core.logger import exception
from app.services.http_client import HttpClient

CHECK_EVERY = 20
QUICK_RETRY = 8


class _ProbeResolver(AbstractResolver):
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop = None
        self._pending = {}
        self._closed = False

    async def resolve(self, host, port=0, family=socket.AF_INET):
        key = (host, port, family)
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._closed:
                raise OSError("DNS resolver closed")
            future = self._pending.get(key)
            if future is None:
                if len(self._pending) >= 3:
                    raise OSError("DNS probes still pending")
                self._loop = loop
                future = loop.create_future()
                self._pending[key] = future
                # Windows DNS cannot be cancelled; bounded daemon threads must not hold exit open.
                threading.Thread(target=self._lookup, args=(key,), daemon=True,
                                 name="ConnectivityDNS").start()
        addresses, error = await asyncio.shield(future)
        if error is not None:
            raise error
        results = []
        for address_family, _, protocol, _, address in addresses:
            if address_family in (socket.AF_INET, socket.AF_INET6):
                results.append({"hostname": host, "host": address[0], "port": address[1],
                                "family": address_family, "proto": protocol,
                                "flags": socket.AI_NUMERICHOST | socket.AI_NUMERICSERV})
        return results

    def _lookup(self, key) -> None:
        host, port, family = key
        try:
            result = socket.getaddrinfo(host, port, family=family, type=socket.SOCK_STREAM)
            error = None
        except OSError as exc:
            result, error = [], exc
        with self._lock:
            loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._complete, key, result, error)
            except RuntimeError:
                pass  # the loop was closed between the check and the callback

    def _complete(self, key, result, error) -> None:
        with self._lock:
            future = self._pending.pop(key, None)
        if future is not None and not future.done():
            future.set_result((result, error))

    async def close(self) -> None:
        with self._lock:
            self._closed = True
            self._loop = None
            for future in self._pending.values():
                future.cancel()
            self._pending.clear()


class NetMonitor(QThread):
    state_checked = Signal(bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._cancelled = threading.Event()
        self._state_lock = threading.Lock()
        self._check_requested = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task | None = None

    def _post(self, callback) -> None:
        """Schedule on the monitor loop unless it has already been closed."""
        with self._state_lock:
            loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(callback)
            except RuntimeError:
                pass

    def request_check(self) -> None:
        with self._state_lock:
            if self._cancelled.is_set() or self._check_requested:
                return
            self._check_requested = True
        self._post(self._wake_check)

    def _wake_check(self) -> None:
        with self._state_lock:
            # A delayed callback must not wake a probe that already consumed its request.
            if self._check_requested and self._wake is not None:
                self._wake.set()

    def cancel(self) -> None:
        with self._state_lock:
            if self._cancelled.is_set():
                return
            self._cancelled.set()
        self._post(self._cancel_task)

    def _cancel_task(self) -> None:
        task = self._task
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()

    def run(self) -> None:
        try:
            asyncio.run(self._run_monitor())
        except asyncio.CancelledError:
            pass
        except Exception:
            exception("Network monitor failed")

    async def _run_monitor(self) -> None:
        wake = asyncio.Event()
        with self._state_lock:
            self._loop = asyncio.get_running_loop()
            self._wake = wake
        try:
            http = HttpClient(resolver=_ProbeResolver())
            try:
                if self._cancelled.is_set():
                    return
                self._task = asyncio.create_task(self._check_loop(http, wake))
                if self._cancelled.is_set():
                    self._cancel_task()
                try:
                    await self._task
                finally:
                    # Cancel only the probe task, never its owner's HTTP cleanup.
                    self._task = None
            finally:
                await http.close()
        finally:
            # Synchronize with callers before asyncio.run closes the loop.
            with self._state_lock:
                self._loop = None
                self._wake = None

    async def _check_loop(self, http: HttpClient, wake: asyncio.Event) -> None:
        while not self._cancelled.is_set():
            with self._state_lock:
                self._check_requested = False
                wake.clear()
            online = await http.reachable()
            if self._cancelled.is_set():
                return
            self.state_checked.emit(bool(online))
            delay = CHECK_EVERY if online else QUICK_RETRY
            try:
                await asyncio.wait_for(wake.wait(), delay)
            except asyncio.TimeoutError:
                pass
