"""Portable single-instance guard based on a local Qt socket (no registry)."""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from app.core import APP_ID, logger

SERVER_NAME = f"{APP_ID}.single-instance"
_ACTIVATE = b"activate"
PROBE_TIMEOUT_MS = 1000
PROBE_ATTEMPTS = 2


class SingleInstance(QObject):
    """Keep only one copy of the application running.

    The first process listens on a local named pipe/socket. A later process
    connects, asks the owner to show its window and exits. A stale endpoint
    left by a crashed process is removed before listening.
    """

    activated = Signal()

    def __init__(self, parent=None, server_name: str | None = None) -> None:
        super().__init__(parent)
        self._name = server_name or SERVER_NAME
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_new_connection)
        self._acquired = False
        self._buffer = False
        self._pending = 0

    def acquire(self) -> bool:
        """Return True when this process owns the instance, False if another does."""
        if self._signal_running_instance():
            return False
        # Listen first: removing the endpoint before listening could delete a
        # concurrently starting process's live server.
        if self._server.listen(self._name):
            self._acquired = True
            return True
        # Only after a failed listen can this be a stale endpoint left by a
        # crashed process; probe once more before removing it.
        if self._signal_running_instance():
            return False
        QLocalServer.removeServer(self._name)
        if self._server.listen(self._name):
            self._acquired = True
            return True
        # Another process may have created its server in the race window.
        if self._signal_running_instance():
            self._server.close()
            return False
        logger.warning("Single-instance socket unavailable: %s", self._server.errorString())
        return True  # do not block the app because of a socket problem

    def buffer_activations(self) -> None:
        """Queue activations until a window slot is connected (startup window)."""
        self._buffer = True

    def flush_activations(self) -> None:
        """Replay activations received during startup."""
        self._buffer = False
        while self._pending:
            self._pending -= 1
            self.activated.emit()

    def _signal_running_instance(self, attempts: int = PROBE_ATTEMPTS) -> bool:
        """Probe the owner; retry briefly so a busy first instance is not lost."""
        for attempt in range(attempts):
            probe = QLocalSocket(self)
            probe.connectToServer(self._name)
            if probe.waitForConnected(PROBE_TIMEOUT_MS):
                probe.write(_ACTIVATE)
                probe.flush()
                probe.waitForBytesWritten(PROBE_TIMEOUT_MS)
                probe.disconnectFromServer()
                probe.waitForDisconnected(PROBE_TIMEOUT_MS)
                probe.deleteLater()
                return True
            probe.deleteLater()
        return False

    def _on_new_connection(self) -> None:
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            if socket is None:
                break
            socket.readyRead.connect(lambda sock=socket: self._read(sock))
            socket.disconnected.connect(socket.deleteLater)

    def _read(self, socket: QLocalSocket) -> None:
        data = bytes(socket.readAll())
        if _ACTIVATE in data:
            if self._buffer:
                self._pending += 1
            else:
                self.activated.emit()
        socket.disconnectFromServer()

    def release(self) -> None:
        if not self._acquired:
            return
        self._acquired = False
        self._server.close()
        QLocalServer.removeServer(self._name)
